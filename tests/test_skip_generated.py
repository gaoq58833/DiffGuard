"""构建产物不参与规则初筛。

压缩后的 bundle 里到处是 SQL、eval、path.join 这类字面量，逐条报出来只会
制造误报。实测：把某个提交的 diff（含 `src/diffguard/web/assets/*.js`）喂进去，
规则在 bundle 上报了一条 P0 SQL 注入与一条 P1 命令执行。
"""

from pathlib import Path

from diffguard.config import load_settings
from diffguard.nodes.pipeline import _scan_files
from diffguard.tools.diff import parse_diff

SAMPLE = (Path(__file__).parent / "fixtures" / "sample.patch").read_text(encoding="utf-8")

# 单行远长于阈值 —— 模拟 Vite/webpack 的压缩产物
MINIFIED = (
    "diff --git a/src/diffguard/web/assets/index-abc.js b/src/diffguard/web/assets/index-abc.js\n"
    "--- a/src/diffguard/web/assets/index-abc.js\n"
    "+++ b/src/diffguard/web/assets/index-abc.js\n"
    "@@ -0,0 +1 @@\n"
    '+var q="select * from users where id="+input;eval(q);'
    + "var padding=1;" * 60
    + "\n"
)

LOCKFILE = (
    "diff --git a/uv.lock b/uv.lock\n"
    "--- a/uv.lock\n"
    "+++ b/uv.lock\n"
    "@@ -1,2 +1,2 @@\n"
    '-password = "hunter2hunter2"\n'
    '+api_key = "abcdef1234567890"\n'
)


def _scan(text):
    settings = load_settings()
    return _scan_files(parse_diff(text), settings)


def test_minified_bundle_is_skipped():
    issues, skipped = _scan(MINIFIED)
    assert issues == []
    assert skipped and "minified" in skipped[0]


def test_lockfile_is_skipped():
    issues, skipped = _scan(LOCKFILE)
    assert issues == []
    assert skipped and "build-artifact" in skipped[0]


def test_source_files_are_still_scanned():
    issues, skipped = _scan(SAMPLE)
    assert skipped == []
    assert {i.rule_id for i in issues} >= {"SEC_SQL_INJECTION", "SEC_HARDCODED_SECRET"}


def test_long_line_threshold_is_configurable():
    settings = load_settings()
    settings.rules.max_line_chars = 10_000  # 放宽后这条压缩行又会被扫
    issues, skipped = _scan_files(parse_diff(MINIFIED), settings)
    assert skipped == []
    assert issues


def test_report_says_which_files_were_skipped():
    """跳过必须写在报告里：沉默跳过会被读成「什么都没查出来」。"""
    from fastapi.testclient import TestClient

    from diffguard.app import app

    with TestClient(app) as client:
        response = client.post("/review", json={"diff": MINIFIED, "use_llm": False})

    assert response.status_code == 200
    body = response.json()
    assert body["verdict"] == "pass"
    assert body["issues"] == []
    assert body["skipped_files"] and "minified" in body["skipped_files"][0]
