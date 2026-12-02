"""误报记忆：指纹身份、汇总层过滤、接口契约，以及真库的端到端闭环。

真 PostgreSQL 的用例默认跳过，靠 DIFFGUARD_TEST_PG_URL 打开——理由同
test_checkpoint：假 store 只能证明接线对了，证明不了表建出来了、下次真的不报了。
"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from diffguard.app import app
from diffguard.config import load_settings
from diffguard.falsepositives import fingerprint, line_index, split_muted
from diffguard.nodes.aggregate import make_aggregate
from diffguard.schemas import Issue, Severity
from diffguard.tools.diff import FileDiff, Hunk, HunkLine, parse_diff

SAMPLE = (Path(__file__).parent / "fixtures" / "sample.patch").read_text(encoding="utf-8")


def _issue(rule_id: str, path: str, line: int, severity: Severity = Severity.P1) -> Issue:
    return Issue(
        rule_id=rule_id,
        category="security",
        severity=severity,
        file=path,
        start_line=line,
        message=f"{rule_id} 命中了 {path}:{line}",
    )


def _one_line_file(path: str, code: str, lineno: int = 1) -> FileDiff:
    return FileDiff(
        path=path,
        hunks=[
            Hunk(
                header="@@ -1,1 +1,1 @@",
                lines=[HunkLine("+", code, None, lineno)],
            )
        ],
    )


# ── 指纹：什么算「同一条误报」 ─────────────────────────────


def test_fingerprint_ignores_position_but_not_content():
    """同一行代码挪了位置还是同一条误报；内容改了就必须重报。"""
    a = fingerprint("SQL_INJECT", "app/db.py", 'cursor.execute(f"select {x}")', 10)
    b = fingerprint("SQL_INJECT", "app/db.py", '  cursor.execute(f"select {x}")  ', 88)
    assert a == b, "缩进与行号不该改变身份"

    changed = fingerprint("SQL_INJECT", "app/db.py", "cursor.execute('select 1')", 10)
    assert a != changed, "代码改过就不是同一条误报了"


def test_fingerprint_separates_rule_and_file():
    base = fingerprint("R1", "a.py", "x = 1", 1)
    assert base != fingerprint("R2", "a.py", "x = 1", 1), "不同规则不能共用一个身份"
    assert base != fingerprint("R1", "b.py", "x = 1", 1), "不同文件不能共用一个身份"


def test_fingerprint_falls_back_to_line_number():
    """拿不到行内容时（模型报在 hunk 之外）退回行号，粒度粗但能用。"""
    assert fingerprint("R1", "a.py", None, 7) != fingerprint("R1", "a.py", None, 8)
    assert fingerprint("R1", "a.py", "   ", 7) == fingerprint("R1", "a.py", None, 7)


# ── 过滤：纯函数部分 ─────────────────────────────────────


def test_line_index_maps_new_lineno_to_code():
    files = [_one_line_file("a.py", "print(1)", 3)]
    assert line_index(files) == {("a.py", 3): "print(1)"}


def test_split_muted_keeps_unknown_and_drops_known():
    files = [_one_line_file("a.py", "print(1)")]
    index = line_index(files)
    known = {fingerprint("R1", "a.py", "print(1)", 1)}
    kept, muted = split_muted(
        [_issue("R1", "a.py", 1), _issue("R2", "a.py", 1)], index, known
    )
    assert [i.rule_id for i in muted] == ["R1"]
    assert [i.rule_id for i in kept] == ["R2"]


def test_split_muted_with_empty_known_returns_everything():
    files = [_one_line_file("a.py", "print(1)")]
    kept, muted = split_muted([_issue("R1", "a.py", 1)], line_index(files), set())
    assert len(kept) == 1 and not muted


# ── 汇总节点：过滤真的接上了 ─────────────────────────────


class _FakeStore:
    """只实现汇总节点用到的那一个方法。"""

    enabled = True
    error = None

    def __init__(self, known=()) -> None:
        self._known = set(known)

    async def snapshot(self, *, force: bool = False) -> set[str]:
        return set(self._known)


class _BrokenStore:
    enabled = True
    error = None

    async def snapshot(self, *, force: bool = False) -> set[str]:
        raise RuntimeError("库挂了")


def _aggregate_with(store, issues, files):
    node = make_aggregate(load_settings(), None, store)
    return asyncio.run(node({"issues": issues, "files": files, "steps": 0}))


def test_aggregate_drops_known_false_positive():
    files = [_one_line_file("a.py", "print(1)")]
    known = {fingerprint("R1", "a.py", "print(1)", 1)}
    out = _aggregate_with(
        _FakeStore(known), [_issue("R1", "a.py", 1), _issue("R2", "a.py", 1)], files
    )

    assert [i.rule_id for i in out["final_issues"]] == ["R2"]
    assert out["stats"]["muted_false_positives"] == 1
    assert out["stats"]["raw_issues"] == 2, "raw_issues 记的是过滤前的条数"
    assert any(e.kind == "skip" and "误报记忆" in e.detail for e in out["trace"]), (
        "跳过要留痕，静默少报比多报更难排查"
    )


def test_aggregate_without_store_keeps_everything():
    files = [_one_line_file("a.py", "print(1)")]
    out = _aggregate_with(None, [_issue("R1", "a.py", 1)], files)
    assert len(out["final_issues"]) == 1
    assert out["stats"]["muted_false_positives"] == 0


def test_aggregate_survives_broken_store():
    """读不到误报记录时宁可多报，也不能少报。"""
    files = [_one_line_file("a.py", "print(1)")]
    out = _aggregate_with(_BrokenStore(), [_issue("R1", "a.py", 1)], files)
    assert len(out["final_issues"]) == 1


# ── 接口契约 ─────────────────────────────────────────────


class _RecordStore(_FakeStore):
    """接口层要的四个方法都实现，用来验证「记下 → 列出 → 撤销」。"""

    def __init__(self) -> None:
        super().__init__()
        self.rows: dict[str, dict] = {}

    async def record(self, *, rule_id, path, line_text, start_line, message="", note=""):
        key = fingerprint(rule_id, path, line_text, start_line)
        self.rows[key] = {
            "key": key,
            "rule_id": rule_id,
            "file": path,
            "line_text": line_text or "",
            "start_line": start_line or 0,
            "message": message,
            "note": note,
        }
        return key

    async def forget(self, key: str) -> bool:
        return self.rows.pop(key, None) is not None

    async def items(self, limit: int = 200) -> list[dict]:
        return list(self.rows.values())[:limit]


@asynccontextmanager
async def _client():
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


class _DisabledStore:
    enabled = False
    error = "未配置连接串"

    async def snapshot(self, *, force: bool = False) -> set[str]:
        return set()


def test_mark_false_positive_is_503_when_store_disabled():
    """没配库时要说「没启用」，不能假装成功——假装成功等于让用户以为记住了。"""

    async def go():
        async with _client() as client:
            app.state.false_positives = _DisabledStore()
            resp = await client.post("/reviews/any/issues/0/false-positive", json={})
        assert resp.status_code == 503
        assert "未启用" in resp.json()["detail"]

    asyncio.run(go())


def test_mark_false_positive_records_lists_and_forgets():
    store = _RecordStore()

    async def go():
        async with _client() as client:
            app.state.false_positives = store
            reviewed = await client.post(
                "/review",
                json={"diff": SAMPLE, "use_llm": False, "pr_title": "误报接口"},
            )
            assert reviewed.status_code == 200
            run_id = reviewed.headers["x-review-id"]
            first = reviewed.json()["issues"][0]

            ok = await client.post(
                f"/reviews/{run_id}/issues/0/false-positive", json={"note": "内部工具，输入可信"}
            )
            assert ok.status_code == 200
            body = ok.json()
            assert body["rule_id"] == first["rule_id"]
            assert body["file"] == first["file"]
            assert body["key"] in store.rows

            out_of_range = await client.post(
                f"/reviews/{run_id}/issues/999/false-positive", json={}
            )
            assert out_of_range.status_code == 404

            missing = await client.post("/reviews/nope/issues/0/false-positive", json={})
            assert missing.status_code == 404

            listed = (await client.get("/false-positives")).json()["items"]
            assert [row["key"] for row in listed] == [body["key"]]

            deleted = (await client.delete(f"/false-positives/{body['key']}")).json()
            assert deleted["deleted"] is True
            again = (await client.get("/false-positives")).json()["items"]
            assert again == []

    asyncio.run(go())


# ── 真库端到端：标记之后，下一次审查真的不报了 ──────────


PG_URL = os.environ.get("DIFFGUARD_TEST_PG_URL", "")
pg_only = pytest.mark.skipif(not PG_URL, reason="未设置 DIFFGUARD_TEST_PG_URL")


def _selector_loop() -> None:
    """psycopg 异步连接不接受 Windows 默认的 ProactorEventLoop。"""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pg_only
def test_real_pg_false_positive_filters_next_review():
    """完整闭环：跑一次 → 记一条 → 再跑少了它 → 撤销 → 又回来了。"""
    from diffguard.config import StoreConfig
    from diffguard.falsepositives import FalsePositiveStore
    from diffguard.graph import build_graph, run_graph

    _selector_loop()

    async def go():
        store = FalsePositiveStore(StoreConfig(url=PG_URL, connect_timeout_seconds=5))
        await store.start()
        assert store.enabled, store.error
        try:
            settings = load_settings()
            graph = build_graph(settings, use_llm=False, fp_store=store)

            first = await run_graph(graph, SAMPLE, "", settings)
            assert first.issues, "样本 diff 应该能跑出问题，否则这条用例没有意义"
            target = first.issues[0]
            line_text = line_index(parse_diff(SAMPLE)).get(
                (target.file, target.start_line)
            )
            key = await store.record(
                rule_id=target.rule_id,
                path=target.file,
                line_text=line_text,
                start_line=target.start_line,
                note="端到端用例",
            )

            second = await run_graph(graph, SAMPLE, "", settings)
            assert all(
                not (i.rule_id == target.rule_id and i.file == target.file)
                for i in second.issues
            ), "标过的误报又出现了"
            assert second.stats.get("muted_false_positives", 0) >= 1

            assert await store.forget(key) is True
            third = await run_graph(graph, SAMPLE, "", settings)
            assert any(
                i.rule_id == target.rule_id and i.file == target.file
                for i in third.issues
            ), "撤销之后应该重新报出来"
        finally:
            await store.stop()

    asyncio.run(go())
