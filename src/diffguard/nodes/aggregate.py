"""汇总层：去重、等级归序、给出确定性结论，并生成给用户看的评论。

结论（verdict）由代码计算，保证可复现；评论文字（summary）交给模型生成，
模型失败或不可用时降级为代码拼出的固定摘要，不影响结论。
"""

from __future__ import annotations

import logging
import time

from langchain_core.messages import HumanMessage, SystemMessage

from ..config import Settings
from ..falsepositives import line_index, split_muted
from ..models import ModelFactory
from ..prompts import load_prompt
from ..report import decide_verdict
from ..schemas import Issue, Severity, TraceEvent, Verdict
from ..state import PRReviewState

log = logging.getLogger("diffguard.nodes.aggregate")


def dedupe(issues: list[Issue]) -> list[Issue]:
    """同一位置（文件 + 起始行）只保留一条问题，规则命中优先。

    两级收敛：
    1. 规则之间按 文件 + 行 + rule_id 区分——同一行上不同规则各自成立，都留；
    2. 模型发现落在规则已命中的那一行上时整条丢弃；模型之间同位置取置信度高的。

    为什么按位置而不是按 rule_id 比对：模型确实会复用候选的规则名（同类别 + 同行
    时实测稳定复用），但 build_context 只喂本类别的候选，跨维度的 id 模型根本看不到
    ——同一行的 requests.get 会被 perf 规则报成 PERF_BLOCKING_IO_IN_ASYNC，而 security
    / style 专家在同一行只能写 *_LLM_FINDING，一个位置算出三个键，按 rule_id 去重全留。
    再加上键里含行号，复用成功但行号偏一行也照样撞不上。位置的可靠性不依赖任何约定。
    代价是模型若真在同一行发现了规则漏掉的另一个问题，这条会被吞掉；这是有意的
    取舍——模型只拿到 diff 片段，在同一行上复述已有问题的概率远高于发现新问题。
    被吞掉的条数记进 stats.suppressed_llm，不静默丢失。
    """
    final, _ = _dedupe_with_stats(issues)
    return final


def _dedupe_with_stats(issues: list[Issue]) -> tuple[list[Issue], int]:
    """返回（去重结果, 因位置被规则覆盖而丢弃的模型发现条数）。"""
    rules: dict[tuple[str, int, str], Issue] = {}
    for issue in issues:
        if issue.source != "rule":
            continue
        current = rules.get(issue.dedup_key)
        if current is None or issue.confidence > current.confidence:
            rules[issue.dedup_key] = issue

    covered = {issue.location_key for issue in rules.values()}

    llm_best: dict[tuple[str, int], Issue] = {}
    suppressed = 0
    for issue in issues:
        if issue.source == "rule":
            continue
        if issue.location_key in covered:
            suppressed += 1
            continue
        current = llm_best.get(issue.location_key)
        if current is None or issue.confidence > current.confidence:
            llm_best[issue.location_key] = issue

    merged = [*rules.values(), *llm_best.values()]
    merged.sort(key=lambda i: (i.severity.rank, i.file, i.start_line))
    return merged, suppressed


def _fallback_summary(verdict_label: str, issues: list[Issue]) -> str:
    if not issues:
        return f"审查结论：{verdict_label}。本次未发现需要处理的问题。"
    top = issues[0]
    return (
        f"审查结论：{verdict_label}。共发现 {len(issues)} 条问题，"
        f"建议优先处理 {top.location} 的 {top.rule_id}（{top.severity.value}）。"
    )


def _render_for_summary(verdict_label: str, issues: list[Issue]) -> str:
    lines = [f"系统判定结论：{verdict_label}", f"最终问题数：{len(issues)}", ""]
    for i in issues[:30]:
        lines.append(
            f"- [{i.severity.value}] {i.rule_id} {i.location}（{i.category}）"
            f"{i.message} 建议：{i.suggestion or '-'}"
        )
    return "\n".join(lines)


def split_by_severity(issues: list[Issue]) -> tuple[list[Issue], list[Issue]]:
    """按“是否影响合并”切成缺陷与建议两条通道。

    P0~P2 是必须处理的缺陷，进主列表、参与定级、参与精确率；
    P3 是可选的优化建议，单独成列，不参与定级也不参与缺陷精确率——
    命名、注释这类问题的对错取决于团队约定，混进缺陷分母会让指标失真，
    也会激励模型为了避责而少说话。
    """
    findings = [i for i in issues if i.severity is not Severity.P3]
    suggestions = [i for i in issues if i.severity is Severity.P3]
    return findings, suggestions


# 评语一致性护栏：模型只负责解释，不得反向表态。
# 词表刻意保守——只收明确的表态短语，不做语义猜测；并做一层否定豁免，
# "不建议直接合并" 前面有 "不"，不判为冲突。
_RELEASE_PHRASES = (
    "建议直接合并",
    "可以直接合并",
    "可以合并",
    "建议合并",
    "建议直接上线",
    "可以直接上线",
    "建议放行",
    "可以放行",
    "无需修改",
    "无需处理",
    "不存在风险",
    "无风险",
    "风险可控",
    "通过审查",
)
_BLOCK_PHRASES = (
    "建议阻断",
    "必须阻断",
    "存在严重风险",
    "必须修复后才能合并",
    "不可合并",
    "不能合并",
    "禁止合并",
)
_NEGATIONS = frozenset("不别勿没")


def _first_conflict(text: str, phrases: tuple[str, ...]) -> str | None:
    """返回首个未被否定的冲突短语；"不建议合并" 这类表述不算冲突。"""
    for phrase in phrases:
        start = 0
        while True:
            idx = text.find(phrase, start)
            if idx == -1:
                break
            head = text[:idx].rstrip()
            if not head or head[-1] not in _NEGATIONS:
                return phrase
            start = idx + 1
    return None


def _conflict_with(verdict: Verdict, text: str) -> str | None:
    """block 时不许说放行，pass 时不许说阻断；comment 是中间态，不做词表检查。"""
    if verdict is Verdict.BLOCK:
        return _first_conflict(text, _RELEASE_PHRASES)
    if verdict is Verdict.PASS:
        return _first_conflict(text, _BLOCK_PHRASES)
    return None


async def _drop_known_false_positives(
    issues: list[Issue],
    files,
    store,
) -> tuple[list[Issue], list[Issue]]:
    """按误报记忆剔除已知噪音，返回（保留, 被抑制）。

    放在去重之前：误报不该参与定级，也不该占「本次发现 N 条」的名额。
    存储不可用时等同于没有记录——宁可多报，也不能因为查不到历史就少报。
    """
    if store is None or not issues:
        return list(issues), []
    try:
        known = await store.snapshot()
    except Exception as exc:  # 存储是附加能力，读失败不拖垮汇总
        log.warning("读取误报记忆失败，本次不过滤：%s: %s", type(exc).__name__, exc)
        return list(issues), []
    if not known:
        return list(issues), []
    return split_muted(issues, line_index(files), known)


def make_aggregate(settings: Settings, factory: ModelFactory | None, fp_store=None):
    async def aggregate_node(state: PRReviewState) -> dict:
        started = time.perf_counter()
        raw_all = state.get("issues", [])
        raw, muted = await _drop_known_false_positives(
            raw_all, state.get("files", []), fp_store
        )
        merged, suppressed = _dedupe_with_stats(raw)
        findings, suggestions = split_by_severity(merged)
        verdict = decide_verdict(
            findings, p1_block_threshold=settings.verdict.p1_block_threshold
        )
        summary = _fallback_summary(verdict.label, findings)
        source = "fallback"
        note = "未配置模型，评语由代码生成"
        note_kind = "skip"

        llm = factory.get("aggregate") if factory else None
        if llm is not None:
            try:
                response = await llm.ainvoke(
                    [
                        SystemMessage(content=load_prompt("aggregate.md")),
                        HumanMessage(content=_render_for_summary(verdict.label, findings)),
                    ]
                )
            except Exception as exc:  # 摘要失败不影响结论，降级为代码摘要
                note = f"模型调用失败（{type(exc).__name__}），评语降级为代码摘要"
                note_kind = "error"
            else:
                content = getattr(response, "content", "")
                text = content.strip() if isinstance(content, str) else ""
                conflict = _conflict_with(verdict, text) if text else None
                if not text:
                    note = "模型返回空评语，改用代码摘要"
                    note_kind = "error"
                elif conflict:
                    source = "fallback_rejected"
                    note = f"模型评语含与结论相反的表述（{conflict}），已丢弃改用代码摘要"
                    note_kind = "error"
                else:
                    summary, source, note = text, "llm", ""

        elapsed = int((time.perf_counter() - started) * 1000)
        stats = {
            "raw_issues": len(raw_all),
            "muted_false_positives": len(muted),
            "deduped_issues": len(raw) - len(merged),
            "suppressed_llm": suppressed,
            "final_issues": len(findings),
            "suggestions": len(suggestions),
            "p0": sum(1 for i in findings if i.severity.value == "P0"),
            "p1": sum(1 for i in findings if i.severity.value == "P1"),
            "p2": sum(1 for i in findings if i.severity.value == "P2"),
            "steps": state.get("steps", 0) + 1,  # 含汇总节点自身
        }
        trace = [
            TraceEvent(
                node="aggregate",
                kind="aggregate",
                detail=(
                    f"verdict={verdict.value} findings={len(findings)} "
                    f"suggestions={len(suggestions)} stats={stats} summary_source={source}"
                ),
                elapsed_ms=elapsed,
            )
        ]
        if note:
            trace.append(TraceEvent(node="aggregate", kind=note_kind, detail=note))
        # 被误报记忆挡掉的条目要留痕：静默少报比多报更难排查
        if muted:
            preview = "、".join(f"{i.rule_id}@{i.location}" for i in muted[:5])
            trace.append(
                TraceEvent(
                    node="aggregate",
                    kind="skip",
                    detail=(
                        f"按误报记忆跳过 {len(muted)} 条：{preview}"
                        + ("…" if len(muted) > 5 else "")
                    ),
                )
            )

        return {
            "final_issues": findings,
            "final_suggestions": suggestions,
            "final_verdict": verdict.value,
            "summary": summary,
            "summary_source": source,
            "stats": stats,
            "trace": trace,
            "skipped_files": state.get("skipped_files", []),
            "steps": 1,
        }

    return aggregate_node
