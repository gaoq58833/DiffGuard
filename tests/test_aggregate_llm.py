"""汇总节点的 LLM 评语路径。

全部走测试替身：没有 HTTP 请求，不需要 DASHSCOPE_API_KEY。
覆盖四件事——评语被采纳、与结论相反的评语被丢弃、
调用失败/空响应降级、以及任何情况下 final_verdict 都不受模型影响。
"""

from __future__ import annotations

import asyncio

import pytest

from diffguard.config import load_settings
from diffguard.nodes.aggregate import make_aggregate
from diffguard.report import decide_verdict
from diffguard.schemas import Issue, Severity


class _StubResponse:
    def __init__(self, content):
        self.content = content


class _StubLLM:
    """只兑现 aggregate 需要的 ainvoke(messages) 协议，不碰网络。"""

    def __init__(self, content: str = "", exc: Exception | None = None):
        self.content = content
        self.exc = exc
        self.seen = None

    async def ainvoke(self, messages):
        self.seen = messages
        if self.exc is not None:
            raise self.exc
        return _StubResponse(self.content)


class _StubFactory:
    def __init__(self, llm):
        self.llm = llm
        self.calls: list[str] = []

    def get(self, agent):
        self.calls.append(agent)
        return self.llm


def _issue(severity: Severity = Severity.P0, **overrides) -> Issue:
    data = {
        "rule_id": "SEC_SQL_INJECTION",
        "category": "security",
        "severity": severity,
        "file": "app/db.py",
        "start_line": 4,
        "message": "SQL 语句以拼接方式构造后执行。",
        "source": "rule",
    }
    data.update(overrides)
    return Issue(**data)


def _run(issues, factory=None) -> dict:
    node = make_aggregate(load_settings(), factory)
    return asyncio.run(node({"issues": issues, "steps": 0}))


def test_llm_summary_is_adopted():
    text = "本次改动引入了 SQL 注入风险，必须先修 app/db.py:4 的拼接查询。"
    llm = _StubLLM(content=text)
    out = _run([_issue()], _StubFactory(llm))

    assert out["summary"] == text
    assert out["summary_source"] == "llm"
    assert out["final_verdict"] == "block"
    # 送进模型的第一句就已经是系统结论，模型没有定级权
    assert "系统判定结论：阻断" in llm.seen[1].content


@pytest.mark.parametrize(
    "text",
    [
        "整体风险可控，建议直接合并。",
        "这些问题不影响运行，可以放行。",
        "改动无风险，无需修改。",
        "代码质量不错，已通过审查。",
    ],
)
def test_release_wording_is_rejected_when_block(text):
    out = _run([_issue()], _StubFactory(_StubLLM(content=text)))

    assert out["summary_source"] == "fallback_rejected"
    assert out["summary"] != text
    assert "审查结论：阻断" in out["summary"]
    # 结论不受影响，且降级原因留在 trace 里
    assert out["final_verdict"] == "block"
    assert any(e.kind == "error" and "相反的表述" in e.detail for e in out["trace"])


def test_negated_release_wording_is_not_rejected():
    text = "存在 P0 注入风险，不建议直接合并，请先改成参数化查询。"
    out = _run([_issue()], _StubFactory(_StubLLM(content=text)))

    assert out["summary_source"] == "llm"
    assert out["summary"] == text


def test_pass_verdict_rejects_block_wording():
    out = _run([], _StubFactory(_StubLLM(content="必须修复后才能合并。")))

    assert out["final_verdict"] == "pass"
    assert out["summary_source"] == "fallback_rejected"


def test_llm_failure_falls_back():
    out = _run([_issue()], _StubFactory(_StubLLM(exc=TimeoutError("timeout"))))

    assert out["summary_source"] == "fallback"
    assert out["summary"].startswith("审查结论：阻断")
    assert out["final_verdict"] == "block"
    assert any("TimeoutError" in e.detail for e in out["trace"])


def test_empty_content_falls_back():
    out = _run([_issue()], _StubFactory(_StubLLM(content="   ")))

    assert out["summary_source"] == "fallback"
    assert out["summary"].startswith("审查结论：阻断")


def test_no_factory_uses_fallback():
    out = _run([_issue()])

    assert out["summary_source"] == "fallback"
    assert out["summary"].startswith("审查结论：阻断")
    assert any("未配置模型" in e.detail for e in out["trace"])


@pytest.mark.parametrize(
    "issues,expected",
    [
        ([], "pass"),
        ([_issue(Severity.P2, rule_id="SEC_WEAK_HASH")], "comment"),
        ([_issue()], "block"),
    ],
)
def test_verdict_always_matches_code_decision(issues, expected):
    llm = _StubLLM(content="本次改动集中在数据访问层，建议关注输入校验。")
    out = _run(issues, _StubFactory(llm))

    assert out["final_verdict"] == expected
    # 同一份最终问题集，代码算出的结论必须与返回值一致
    assert out["final_verdict"] == decide_verdict(out["final_issues"]).value
