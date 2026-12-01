"""检查点：DSN 归一化、降级、以及真的写到存储里。

真实 PostgreSQL 的那两个用例默认跳过，靠 DIFFGUARD_TEST_PG_URL 打开：
CI 里没有库时不该红，本地有库时又必须验到真表。用内存 saver 顶替的用例
只能证明"接线对了"，证明不了"表建出来了"。
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from diffguard.checkpoint import CheckpointBackend, _serde, normalize_dsn
from diffguard.config import CheckpointConfig, load_settings
from diffguard.graph import build_graph, run_graph

PATCH = (Path(__file__).parent / "fixtures" / "sample.patch").read_text(encoding="utf-8")


def test_normalize_dsn_strips_sqlalchemy_dialect():
    """psycopg 只认 postgresql://，带方言后缀会直接报错，必须剥掉。"""
    cases = {
        "postgresql://u:p@h:5432/db": "postgresql://u:p@h:5432/db",
        "postgresql+asyncpg://u:p@h:5432/db": "postgresql://u:p@h:5432/db",
        "postgresql+psycopg://u:p@h:5432/db": "postgresql://u:p@h:5432/db",
        "postgres://u:p@h:5432/db": "postgresql://u:p@h:5432/db",
        "  postgresql://u:p@h/db  ": "postgresql://u:p@h/db",
        "": "",
    }
    for raw, want in cases.items():
        assert normalize_dsn(raw) == want, raw


def test_backend_stays_off_without_url():
    """不配就等于没有：图照常编译，只是不带检查点。"""
    backend = CheckpointBackend(CheckpointConfig(url=""))
    asyncio.run(backend.start())

    assert backend.enabled is False
    assert backend.saver is None
    assert backend.error is None


def test_backend_degrades_instead_of_raising():
    """库连不上时要降级，不能把应用启动拖死。"""
    backend = CheckpointBackend(
        CheckpointConfig(url="postgresql://u:p@127.0.0.1:1/nope", connect_timeout_seconds=1)
    )
    asyncio.run(backend.start())  # 不抛

    assert backend.enabled is False
    assert backend.error and "Error" in backend.error or backend.error


def test_graph_persists_state_per_thread():
    """给了 thread_id 且挂了 saver，每一步都应留下可回放的快照。"""
    from langgraph.checkpoint.memory import InMemorySaver

    saver = InMemorySaver(serde=_serde())
    settings = load_settings()
    graph = build_graph(settings, use_llm=False, checkpointer=saver)

    report = asyncio.run(
        run_graph(graph, PATCH, "feat: 按 uid 查询用户", settings, thread_id="t-1")
    )
    assert report.verdict.value == "block"

    snap = asyncio.run(graph.aget_state({"configurable": {"thread_id": "t-1"}}))
    assert snap.values["final_verdict"] == "block"
    assert snap.next == ()  # 已跑到 END，没有待执行节点
    # 注意这是**超步**不是节点数：三个专家并行跑在同一个超步里，
    # 所以 7 个节点只留 5 个检查点（parse / scan / supervisor / experts / aggregate）
    assert snap.metadata["step"] == 5
    assert snap.values["steps"] == 7  # 我们自己数的节点计数，与超步不同口径


def test_threads_do_not_share_state():
    """两个线程互不可见，否则并发请求会互相覆盖。"""
    from langgraph.checkpoint.memory import InMemorySaver

    saver = InMemorySaver(serde=_serde())
    settings = load_settings()
    graph = build_graph(settings, use_llm=False, checkpointer=saver)

    asyncio.run(run_graph(graph, PATCH, "a", settings, thread_id="alpha"))

    untouched = asyncio.run(graph.aget_state({"configurable": {"thread_id": "beta"}}))
    assert untouched.values == {}
    assert untouched.next == ()


def test_health_reports_checkpoint_separately():
    """/health 要把"过程库"和"结果库"分开报，两者可能一个通一个不通。"""
    from fastapi.testclient import TestClient

    from diffguard.app import app

    with TestClient(app) as client:
        body = client.get("/health").json()

    assert "checkpoint" in body
    assert body["checkpoint"]["enabled"] is False  # 测试环境没配 PG
    assert body["checkpoint"]["error"] is None


def test_review_survives_broken_checkpoint_db():
    """检查点库连不上时，审查必须照常返回，且不给一个查不到的线程号。"""
    from fastapi.testclient import TestClient

    os.environ["DIFFGUARD__CHECKPOINT__URL"] = "postgresql://u:p@127.0.0.1:1/nope"
    os.environ["DIFFGUARD__CHECKPOINT__CONNECT_TIMEOUT_SECONDS"] = "1"
    try:
        from diffguard.app import app

        with TestClient(app) as client:
            health = client.get("/health").json()
            resp = client.post("/review", json={"diff": PATCH, "use_llm": False})
    finally:
        os.environ.pop("DIFFGUARD__CHECKPOINT__URL", None)
        os.environ.pop("DIFFGUARD__CHECKPOINT__CONNECT_TIMEOUT_SECONDS", None)

    assert health["checkpoint"]["enabled"] is False
    assert health["checkpoint"]["error"]
    assert resp.status_code == 200
    assert "X-Checkpoint-Thread" not in resp.headers


# ── 以下两个用例要真的 PostgreSQL ──────────────────────────────

PG_URL = os.environ.get("DIFFGUARD_TEST_PG_URL", "")
pg_only = pytest.mark.skipif(not PG_URL, reason="未设置 DIFFGUARD_TEST_PG_URL")


def _selector_loop() -> None:
    """psycopg 异步连接不接受 Windows 默认的 ProactorEventLoop，测试里显式换掉。

    应用侧是在 app 模块导入时按配置换的；测试里 app 可能已被别的用例导入，
    导入期的钩子不会再跑一次，所以这里自己设。
    """
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pg_only
def test_real_pg_writes_langgraph_tables():
    """用 LangGraph 自带的表，不自建 schema；跑完能按 thread 查到记录。"""
    import psycopg

    _selector_loop()
    backend = CheckpointBackend(CheckpointConfig(url=PG_URL, connect_timeout_seconds=5))

    async def run():
        await backend.start()
        assert backend.enabled, backend.error
        graph = build_graph(load_settings(), use_llm=False, checkpointer=backend.saver)
        await run_graph(graph, PATCH, "pg 落盘测试", load_settings(), thread_id="pg-check-1")
        snap = await graph.aget_state({"configurable": {"thread_id": "pg-check-1"}})
        await backend.stop()
        return snap

    snap = asyncio.run(run())
    assert snap.values["final_verdict"] == "block"

    with psycopg.connect(normalize_dsn(PG_URL)) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "select tablename from pg_tables where schemaname = 'public'"
            ).fetchall()
        }
        rows = conn.execute(
            "select count(*) from checkpoints where thread_id = %s", ("pg-check-1",)
        ).fetchone()[0]

    assert {"checkpoints", "checkpoint_blobs", "checkpoint_writes"} <= tables
    assert rows >= 7  # 每个节点一步


@pg_only
def test_real_pg_review_endpoint_sets_thread_header():
    """HTTP 这条路：响应头带回线程号，库里能查到同一条线程。"""
    import psycopg
    from fastapi.testclient import TestClient

    _selector_loop()
    os.environ["DIFFGUARD__CHECKPOINT__URL"] = PG_URL
    try:
        from diffguard.app import app

        with TestClient(app) as client:
            resp = client.post("/review", json={"diff": PATCH, "use_llm": False})
            assert resp.status_code == 200, resp.text
            thread = resp.headers.get("X-Checkpoint-Thread")
            assert thread, resp.headers.keys()
            health = client.get("/health").json()
            assert health["checkpoint"]["enabled"] is True

        with psycopg.connect(normalize_dsn(PG_URL)) as conn:
            count = conn.execute(
                "select count(*) from checkpoints where thread_id = %s", (thread,)
            ).fetchone()[0]
        assert count >= 7
    finally:
        os.environ.pop("DIFFGUARD__CHECKPOINT__URL", None)
