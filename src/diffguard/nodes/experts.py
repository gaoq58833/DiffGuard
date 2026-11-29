"""专家层：安全 / 规范 / 性能三个单职责 Agent。

三者共享同一骨架，只在系统提示、判定边界与上下文筛选上不同。
关键约束：
- Agent 是纯函数，只返回增量（issues / trace / steps），不持有状态；
- 只返回结构化字段，不返回自由长文；
- 每条发现必须带代码原文（evidence），对不上本次新增行就丢弃；
- 没有 API Key 时优雅降级为 skipped，保证骨架离线可跑。
"""

from __future__ import annotations

import json
import re
import time

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field, field_validator

from ..config import Settings
from ..models import ModelFactory
from ..prompts import load_prompt
from ..schemas import ExpertResult, Issue, Severity, TraceEvent
from ..state import PRReviewState
from ..tools.diff import FileDiff
from ..tools.redact import redact_secrets
from ..tools.rules import LINE_RULES

_EXTRA_RULE_IDS = {
    "SEC_SQL_INJECTION",
    "PERF_LOOP_IN_QUERY",
    "PERF_BLOCKING_IO_IN_ASYNC",
    "STY_COMPLEX_FUNC",
}
KNOWN_RULE_IDS = {r.rule_id for r in LINE_RULES} | _EXTRA_RULE_IDS
_RULE_ID_RE = re.compile(r"^[A-Z][A-Z0-9_]{3,}$")

EXPERT_CATEGORY = {"security": "security", "style": "style", "perf": "perf"}
_PROMPT_FILE = {"security": "security.md", "style": "style.md", "perf": "perf.md"}
_MAX_LINES_PER_FILE = 200


class ExpertFinding(BaseModel):
    """模型侧输出。字段固定，规则打分器可直接读取。"""

    rule_id: str = Field(
        description="规则标识；只能复用候选清单中出现过的标识，否则用 <类别>_LLM_FINDING"
    )
    file: str
    line: int
    severity: Severity
    message: str
    evidence: str = Field(
        default="",
        description="问题所在行的代码原文，逐字摘自 Diff（不含行号与 +/- 标记），不超过 160 字符",
    )
    suggestion: str = ""
    confidence: float = 0.6


class ExpertResponse(BaseModel):
    findings: list[ExpertFinding] = Field(default_factory=list)
    summary: str = ""

    @field_validator("findings", mode="before")
    @classmethod
    def _coerce_findings(cls, value):
        """部分模型（如 flash）会把 findings 写成 JSON 字符串而非数组。

        这是真实发生过的失败：qwen3.8-flash 返回 '\n[{"rule_id": ...}]'，
        直接交给 pydantic 会抛 list_type 校验错误，整条分支降级为 error。
        这里先尝试解一层字符串，解不出就当作空列表，不打断流水线。
        """
        if isinstance(value, dict):
            inner = value.get("findings", [])
            return inner if isinstance(inner, list) else []
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return []
        if isinstance(parsed, dict):
            parsed = parsed.get("findings", [])
        return parsed if isinstance(parsed, list) else []


def _estimate_tokens(text: str) -> int:
    # 粗估：代码约 3 字符 / token
    return max(1, len(text) // 3)


def _render_file(fd: FileDiff) -> str:
    lines = [f"### {fd.path} ({fd.language})"]
    count = 0
    for hunk in fd.hunks:
        lines.append(hunk.header)
        for ln in hunk.lines:
            if count >= _MAX_LINES_PER_FILE:
                lines.append("... (truncated)")
                return "\n".join(lines)
            no = ln.new_lineno if ln.new_lineno is not None else ln.old_lineno
            lines.append(f"{no:>5} {ln.kind} {ln.text}")
            count += 1
    return "\n".join(lines)


def build_context(state: PRReviewState, agent: str, budget: int) -> tuple[str, list[str]]:
    """只给当前 Diff 的代码块与同维度静态候选，不给整仓上下文。"""
    category = EXPERT_CATEGORY[agent]
    files = [f for f in state.get("files", []) if f.hunks and not f.is_binary and not f.is_deleted]
    hinted = {i.file for i in state.get("candidates", []) if i.category == category}
    ordered = sorted(files, key=lambda f: (f.path not in hinted, f.path))

    blocks: list[str] = []
    dropped: list[str] = []
    used = 0
    for fd in ordered:
        block = _render_file(fd)
        cost = _estimate_tokens(block)
        if blocks and used + cost > budget:
            dropped.append(fd.path)
            continue
        blocks.append(block)
        used += cost

    candidates = [c for c in state.get("candidates", []) if c.category == category]
    if candidates:
        rendered = "\n".join(
            f"- {c.rule_id} {c.location} [{c.severity.value}] {c.message}" for c in candidates[:20]
        )
        blocks.append("### 静态初筛候选（仅供参考，需你确认或否定）\n" + rendered)

    header = f"PR 标题：{state.get('pr_title', '')}\n\n"
    return header + "\n\n".join(blocks), dropped


_CATEGORY_PREFIX = {"security": "SEC", "style": "STY", "perf": "PERF"}
_ALLOWED_PREFIXES = set(_CATEGORY_PREFIX.values())
# 模型可以标注跨维度发现（security 专家报了一条规范问题），也可以给规则表里
# 没有、但语义清楚的名字（SEC_SSRF）。只要求前缀落在三个维度内——否则会出现
# ERR_LLM_FINDING 这类自创名称，格式合法却无所指，纯噪音。
_ALLOWED_LLM_IDS = {f"{p}_LLM_FINDING" for p in _ALLOWED_PREFIXES}


def _resolve_rule_id(finding: ExpertFinding, category: str, candidates: list[Issue]) -> str:
    """规则标识只能来自本次候选，或“三维度前缀 + 合法格式”的模型自有标识。

    去重按 (文件, 行号) 归并，不看这个标识；它只决定报告里显示成什么，
    并防止模型给一个规则从未报过的位置挂上规则名（伪造来源）。
    """
    fallback = f"{_CATEGORY_PREFIX.get(category, 'GEN')}_LLM_FINDING"
    raw = (finding.rule_id or "").strip().upper()
    if raw in KNOWN_RULE_IDS:
        return raw if any(c.rule_id == raw for c in candidates) else fallback
    if raw in _ALLOWED_LLM_IDS:
        return raw
    if _RULE_ID_RE.match(raw) and raw.split("_")[0] in _ALLOWED_PREFIXES:
        return raw
    return fallback


_WS_RE = re.compile(r"\s+")

# evidence 至少要这么长才算“指向了某行代码”。太短的片段（如 "return"）
# 会同时命中几十行，等于没有证据。
_MIN_EVIDENCE_CHARS = 6
# evidence 定位到的行与模型自报行号的最大距离。超过说明行号是猜的。
_MAX_LINE_DRIFT = 5


def _norm(text: str) -> str:
    """归一化：去掉空白与 diff 标记，只比较代码内容本身。

    模型抄原文时常带反引号、行首 +、行尾注释，这些都不该影响判定。
    """
    return _WS_RE.sub("", text).strip("`*\"'").lstrip("+-").strip("`*\"'")


def _anchor_line(finding: ExpertFinding, target: FileDiff) -> int | None:
    """用 evidence 在新增行里定位真实行号；定位不到返回 None。

    双向包含是为了容忍模型截断（只抄了前半句）或补全（顺手带上下一句）。
    命中多行时取离自报行号最近的那条，避免挂到同名的其他分支上。
    """
    evidence = _norm(finding.evidence)
    if len(evidence) < _MIN_EVIDENCE_CHARS:
        return None
    best: tuple[int, int] | None = None
    for ln in target.added_lines:
        if ln.new_lineno is None:
            continue
        text = _norm(ln.text)
        if not text:
            continue
        if evidence in text or text in evidence:
            drift = abs(ln.new_lineno - finding.line)
            if best is None or drift < best[0]:
                best = (drift, ln.new_lineno)
    return best[1] if best else None


def _locate(finding: ExpertFinding, files: list[FileDiff]) -> tuple[int | None, str]:
    """返回 (锚定行号, 丢弃原因)；成功时原因为空串。

    三条判据，任一不成立就丢弃：
    1. 文件必须出现在本次 diff 里；
    2. evidence 必须能对上一条新增行——这是防编造的主闸门，
       模型无法凭想象写出一行并不存在的代码；
    3. 锚定行与自报行号的距离不超过 _MAX_LINE_DRIFT，否则视为乱报行号。
    行号以 evidence 为准：模型数错行很常见，代码原文不会错。
    """
    target = next((f for f in files if f.path == finding.file), None)
    if target is None or not target.added_lines:
        return None, "unanchored"
    line = _anchor_line(finding, target)
    if line is None:
        return None, "unanchored"
    if abs(line - finding.line) > _MAX_LINE_DRIFT:
        return None, "drift"
    return line, ""


def make_expert_node(agent: str, settings: Settings, factory: ModelFactory | None):
    category = EXPERT_CATEGORY[agent]
    prompt_name = _PROMPT_FILE[agent]

    async def expert_node(state: PRReviewState) -> dict:
        started = time.perf_counter()
        llm = factory.get(agent) if factory else None
        if llm is None:
            note = "DASHSCOPE_API_KEY 未配置，跳过模型审查（仅规则模式）"
            return {
                "expert_results": [ExpertResult(agent=agent, status="skipped", note=note)],
                "trace": [TraceEvent(node=agent, kind="skip", detail=note)],
                "steps": 1,
            }

        context, dropped = build_context(state, agent, settings.budget.per_agent_context_tokens)
        safe_context, redacted = redact_secrets(context)

        try:
            structured = llm.with_structured_output(ExpertResponse, method="function_calling")
            response = await structured.ainvoke(
                [SystemMessage(content=load_prompt(prompt_name)), HumanMessage(content=safe_context)]
            )
        except Exception as exc:  # 外部服务边界，失败降级而不是打断整条流水线
            return {
                "expert_results": [
                    ExpertResult(agent=agent, status="error", note=f"{type(exc).__name__}: {exc}")
                ],
                "trace": [TraceEvent(node=agent, kind="error", detail=str(exc)[:200])],
                "steps": 1,
            }

        if response is None:  # 模型未发起 tool call 时，结构化解析会返回 None
            elapsed = int((time.perf_counter() - started) * 1000)
            note = "模型未返回结构化结果（空响应）"
            return {
                "expert_results": [ExpertResult(agent=agent, status="error", note=note)],
                "trace": [
                    TraceEvent(
                        node=agent,
                        kind="error",
                        detail=f"{note} model={settings.model(agent).name}",
                        elapsed_ms=elapsed,
                    )
                ],
                "steps": 1,
            }

        files = state.get("files", [])
        candidates = [i for i in state.get("candidates", []) if i.category == category]
        issues: list[Issue] = []
        dropped_unanchored = dropped_drift = 0
        for finding in response.findings:
            line, reason = _locate(finding, files)
            if line is None:
                if reason == "drift":
                    dropped_drift += 1
                else:
                    dropped_unanchored += 1
                continue
            issues.append(
                Issue(
                    rule_id=_resolve_rule_id(finding, category, candidates),
                    category=category,  # type: ignore[arg-type]
                    severity=finding.severity,
                    file=finding.file,
                    start_line=max(line, 1),
                    message=finding.message,
                    suggestion=finding.suggestion,
                    confidence=finding.confidence,
                    source="llm",
                    evidence=finding.evidence[:200] or None,
                )
            )

        elapsed = int((time.perf_counter() - started) * 1000)
        detail = (
            f"issues={len(issues)} dropped_ungrounded={dropped_unanchored + dropped_drift} "
            f"unanchored={dropped_unanchored} drift={dropped_drift} "
            f"redacted={redacted} model={settings.model(agent).name}"
        )
        if dropped:
            detail += f" truncated_files={dropped[:3]}"
        return {
            "issues": issues,
            "expert_results": [
                ExpertResult(agent=agent, status="ok", issue_count=len(issues), note=response.summary[:200])
            ],
            "trace": [
                TraceEvent(node=agent, kind="llm", tool=f"llm:{agent}", detail=detail, elapsed_ms=elapsed)
            ],
            "steps": 1,
        }

    return expert_node
