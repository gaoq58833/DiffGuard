"""多轮合并的规则测试：并集只给 P0/P1，多数票约束 P2/P3。"""

from __future__ import annotations

from diffguard.rounds import merge_reports, merge_rounds
from diffguard.schemas import Issue, ReviewReport, Severity, Verdict


def _issue(line: int, severity: Severity, *, source: str = "llm", rule_id: str = "STY_LLM_FINDING"):
    return Issue(
        rule_id=rule_id,
        category="security" if severity.rank <= 1 else "style",
        severity=severity,
        file="app/db.py",
        start_line=line,
        message=f"line {line}",
        source=source,  # type: ignore[arg-type]
    )


def _report(*issues: Issue) -> ReviewReport:
    findings = [i for i in issues if i.severity is not Severity.P3]
    suggestions = [i for i in issues if i.severity is Severity.P3]
    return ReviewReport(verdict=Verdict.COMMENT, issues=findings, suggestions=suggestions)


def test_single_round_is_passthrough():
    report = _report(_issue(10, Severity.P2))
    assert [i.start_line for i in merge_rounds([report])] == [10]


def test_p0_kept_even_if_only_one_round_reports_it():
    """P0 求并集：漏放代价太高，一票即保留。"""
    reports = [
        _report(_issue(10, Severity.P0, rule_id="SEC_SQL_INJECTION")),
        _report(),
        _report(),
    ]
    kept = merge_rounds(reports)
    assert [i.start_line for i in kept] == [10]


def test_p2_needs_majority():
    one_and_two = [_report(_issue(10, Severity.P2)), _report(_issue(10, Severity.P2)), _report()]
    assert [i.start_line for i in merge_rounds(one_and_two)] == [10]

    only_once = [_report(_issue(10, Severity.P2)), _report(), _report()]
    assert merge_rounds(only_once) == []


def test_p3_two_of_three_survives_one_does_not():
    two_rounds = [_report(_issue(10, Severity.P3)), _report(_issue(10, Severity.P3)), _report()]
    assert [i.start_line for i in merge_rounds(two_rounds)] == [10]

    one_round = [_report(_issue(10, Severity.P3)), _report(), _report()]
    assert merge_rounds(one_round) == []


def test_rule_issues_never_dropped():
    """规则输出确定，每轮都一样；即使只出现在一轮也必须保留。"""
    reports = [_report(_issue(10, Severity.P2, source="rule", rule_id="PERF_LOOP_IN_QUERY")), _report(), _report()]
    assert [i.start_line for i in merge_rounds(reports)] == [10]


def test_union_keeps_everything():
    reports = [_report(_issue(10, Severity.P3)), _report(_issue(20, Severity.P3)), _report()]
    kept = merge_rounds(reports, strategy="union")
    assert sorted(i.start_line for i in kept) == [10, 20]


def test_same_line_different_category_are_separate_votes():
    """同一行上安全和规范是两条问题，不能被合并成一条。"""
    reports = [
        _report(_issue(10, Severity.P2)),
        _report(_issue(10, Severity.P2)),
        _report(_issue(10, Severity.P2)),
    ]
    reports[0].issues[0].category = "security"
    reports[1].issues[0].category = "style"
    reports[2].issues[0].category = "style"
    kept = merge_rounds(reports)
    assert len(kept) == 1
    assert kept[0].category == "style"  # 2/3 过线，security 只有 1/3


def test_merge_reports_recomputes_verdict():
    reports = [
        _report(_issue(10, Severity.P1, rule_id="SEC_HARDCODED_SECRET")),
        _report(_issue(10, Severity.P1, rule_id="SEC_HARDCODED_SECRET")),
        _report(_issue(10, Severity.P1, rule_id="SEC_HARDCODED_SECRET")),
    ]
    merged = merge_reports(reports, p1_block_threshold=1)
    assert merged.verdict is Verdict.BLOCK
    assert len(merged.issues) == 1


def test_merge_reports_splits_suggestions():
    reports = [_report(_issue(10, Severity.P2), _issue(11, Severity.P3))] * 3
    merged = merge_reports(reports)
    assert len(merged.issues) == 1
    assert len(merged.suggestions) == 1
    assert merged.verdict is Verdict.COMMENT
