"""多轮审查结果的按位置合并。

为什么要按严重度分开：

- 单轮误报分两类。**随机抖动**是模型这轮看岔了、下轮不复现，多数票能消掉；
  **系统性偏差**是同一提示词导致的固定误判（例如把“连接没用 with”一律判 P2），
  每轮都会复现，投票消不掉。所以多轮的收益要实测，不能假设。
- 两类问题的代价不对称。P0/P1 漏放的代价（数据泄露、线上事故）远高于多报一次
  （开发者看两眼），因此这两档取并集：任意一轮报了就算。
- P2/P3 摇摆说明判断本身不稳，取多数票：至少 ceil(n/2) 轮报了才进报告。

规则命中是确定性输出，每轮完全一致，直接保留一条，不参与投票。
"""

from __future__ import annotations

from .schemas import Issue, ReviewReport, Severity

# 取并集：只要出现过就保留，不看票数。
_UNION_SEVERITIES = {Severity.P0, Severity.P1}

# 同一位置合并时挑哪一条：规则来源优先，其次级别更高，再次置信度更高。
# 严重度用 -rank 排序，让 P0（rank 0）排在 P3 前面。
def _pick_rank(issue: Issue) -> tuple[bool, int, float]:
    return (issue.source == "rule", -issue.severity.rank, issue.confidence)


def _vote_key(issue: Issue) -> tuple[str, int, str]:
    """投票单元：文件 + 行号 + 类别。

    不用 (file, line) 单键，是因为同一行可能同时有安全和规范问题；
    合并成一条会丢掉其中一个类别，评测按类别匹配时就会误判为漏报。
    """
    return (issue.file, issue.start_line, issue.category)


def merge_rounds(
    reports: list[ReviewReport], *, strategy: str = "majority"
) -> list[Issue]:
    """把多轮审查的 issues 合并成一份。

    strategy="majority" 时 P2/P3 需要多数轮次支持；"union" 时全部保留，
    用于对照“只取并集”会让报告变多吵。
    """
    if not reports:
        return []
    if len(reports) == 1:
        return [*reports[0].issues, *reports[0].suggestions]

    slots: dict[tuple[str, int, str], dict] = {}
    for index, report in enumerate(reports):
        # 汇总节点已把 P3 分流到 suggestions，投票必须两条通道一起看，
        # 否则建议会在合并时被整批丢掉。
        for issue in [*report.issues, *report.suggestions]:
            key = _vote_key(issue)
            slot = slots.get(key)
            if slot is None:
                slots[key] = {
                    "rounds": {index},
                    "issue": issue,
                    "rule": issue.source == "rule",
                }
                continue
            slot["rounds"].add(index)
            slot["rule"] = slot["rule"] or issue.source == "rule"
            slot["issue"] = max(slot["issue"], issue, key=_pick_rank)

    need = 1 if strategy == "union" else len(reports) // 2 + 1
    kept = [
        slot["issue"]
        for slot in slots.values()
        if slot["rule"]
        or slot["issue"].severity in _UNION_SEVERITIES
        or len(slot["rounds"]) >= need
    ]
    return sorted(kept, key=lambda i: (i.severity.rank, i.file, i.start_line))


def merge_reports(
    reports: list[ReviewReport],
    *,
    strategy: str = "majority",
    p1_block_threshold: int = 1,
) -> ReviewReport:
    """合并多轮报告，并重新计算定级与两条通道。"""
    from .nodes.aggregate import split_by_severity
    from .report import decide_verdict

    merged = merge_rounds(reports, strategy=strategy)
    findings, suggestions = split_by_severity(merged)
    raw = sum(len(r.issues) + len(r.suggestions) for r in reports)
    return ReviewReport(
        verdict=decide_verdict(findings, p1_block_threshold=p1_block_threshold),
        issues=findings,
        suggestions=suggestions,
        # 与 aggregate 的 stats 保持同一套键，报告渲染才不会显示成 0。
        stats={
            "raw_issues": raw,
            "deduped_issues": raw - len(merged),
            "suppressed_llm": sum(r.stats.get("suppressed_llm", 0) for r in reports),
            "final_issues": len(findings),
            "suggestions": len(suggestions),
            "p0": sum(1 for i in findings if i.severity is Severity.P0),
            "p1": sum(1 for i in findings if i.severity is Severity.P1),
            "p2": sum(1 for i in findings if i.severity is Severity.P2),
            "steps": sum(r.stats.get("steps", 0) for r in reports),
            "rounds": len(reports),
        },
        # trace 逐轮拼接：幻觉率是“每次生成”的比例，分子分母同步放大，
        # 合并后的比率仍然有意义。
        trace=[event for report in reports for event in report.trace],
        summary=reports[0].summary,
        summary_source=reports[0].summary_source,
        # 同一份 diff 各轮的跳过结果相同，取第一轮即可。
        skipped_files=reports[0].skipped_files,
    )
