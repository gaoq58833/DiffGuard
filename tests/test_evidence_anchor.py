"""引用锚定：evidence 必须指向真实存在的新增行。

设计意图是把“防编造”从提示词里的劝说，变成代码里可判定的失败：
模型无法凭想象写出一行并不存在的代码，所以抄不出原文就等于没有证据。
"""

from __future__ import annotations

from diffguard.nodes.experts import ExpertFinding, _locate
from diffguard.nodes.aggregate import split_by_severity
from diffguard.schemas import Issue
from diffguard.tools.diff import parse_diff

DIFF = """diff --git a/app/db.py b/app/db.py
--- a/app/db.py
+++ b/app/db.py
@@ -1,3 +1,5 @@
 import sqlite3
+def get(uid):
+    return db.execute("SELECT * FROM t WHERE id=" + uid)
+
 x = 1
"""


def _files():
    return parse_diff(DIFF)


def _finding(line: int = 3, evidence: str = 'return db.execute("SELECT * FROM t WHERE id=" + uid)') -> ExpertFinding:
    return ExpertFinding(
        rule_id="SEC_LLM_FINDING",
        file="app/db.py",
        line=line,
        severity="P1",
        message="拼接 SQL",
        evidence=evidence,
    )


def test_exact_evidence_is_anchored():
    line, reason = _locate(_finding(), _files())

    assert line == 3
    assert reason == ""


def test_evidence_tolerates_backticks_and_spacing():
    finding = _finding(evidence='  `return db.execute( "SELECT * FROM t WHERE id=" + uid)`  ')

    line, reason = _locate(finding, _files())

    assert (line, reason) == (3, "")


def test_fabricated_evidence_is_dropped():
    finding = _finding(evidence='return db.execute("SELECT * FROM users WHERE email=%s", email)')

    line, reason = _locate(finding, _files())

    assert line is None
    assert reason == "unanchored"


def test_too_short_evidence_is_dropped():
    line, reason = _locate(_finding(evidence="x = 1"), _files())

    assert line is None
    assert reason == "unanchored"


def test_wrong_file_is_dropped():
    finding = _finding()
    finding.file = "app/other.py"

    line, reason = _locate(finding, _files())

    assert line is None
    assert reason == "unanchored"


def test_evidence_wins_over_drifted_line_number():
    """模型数错行很常见，代码原文不会错：以 evidence 为准。"""
    line, reason = _locate(_finding(line=6), _files())

    assert (line, reason) == (3, "")


def test_huge_line_drift_is_dropped():
    """行号偏得离谱，说明这条位置信息整体不可信。"""
    line, reason = _locate(_finding(line=40), _files())

    assert line is None
    assert reason == "drift"


def test_p3_goes_to_suggestions_channel():
    findings = [
        Issue(rule_id="SEC_SQL_INJECTION", category="security", severity="P1", file="a.py", start_line=1, message="m"),
        Issue(rule_id="STY_LLM_FINDING", category="style", severity="P3", file="a.py", start_line=2, message="m"),
    ]

    defects, suggestions = split_by_severity(findings)

    assert [i.rule_id for i in defects] == ["SEC_SQL_INJECTION"]
    assert [i.rule_id for i in suggestions] == ["STY_LLM_FINDING"]
