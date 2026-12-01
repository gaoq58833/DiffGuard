"""主动取消：接口语义、并发槽释放、取消也留存档。

不起真图：把 run_graph 换成一个睡很久的协程。要验证的是取消链路本身
（任务登记 → cancel → 级联 → 槽位释放 → 归档），不是审查质量。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from diffguard.app import app
from diffguard.schemas import ReviewReport

SAMPLE = (Path(__file__).parent / "fixtures" / "sample.patch").read_text(encoding="utf-8")
REQUEST_ID = "ab" * 16  # 32 位十六进制，符合服务端的 id 格式


@asynccontextmanager
async def _client():
    """带上 lifespan：存档、信号量、图都在启动阶段准备好。"""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


async def _hang(*_args, **_kwargs):
    await asyncio.sleep(30)


async def _quick(*_args, **_kwargs):
    return ReviewReport(verdict="pass")


def test_cancel_unknown_id_is_not_an_error():
    """没找到任务不算失败：取消晚了一步和 id 写错，客户端要做的事一样。"""

    async def go():
        async with _client() as client:
            resp = await client.post("/review/deadbeefdeadbeef/cancel")

        assert resp.status_code == 200
        assert resp.json()["cancelled"] is False

    asyncio.run(go())


def test_cancel_stops_running_review_and_frees_slot(monkeypatch):
    """取消要真的停下来，并且把并发槽还回去。

    槽位是这条用例的重点：如果 signal 没被取消、或槽位不在任务内部，
    第二次请求会排在一个早就该结束的审查后面，接口看起来「卡住了」。
    """
    monkeypatch.setattr("diffguard.app.run_graph", _hang)

    async def go():
        async with _client() as client:
            reviewing = asyncio.create_task(
                client.post(
                    "/review",
                    json={"diff": SAMPLE, "use_llm": False},
                    headers={"x-review-request": REQUEST_ID},
                )
            )
            await asyncio.sleep(0.3)

            cancelled = await client.post(f"/review/{REQUEST_ID}/cancel")
            assert cancelled.json() == {"cancelled": True, "stopped": True}

            stopped = await reviewing
            assert stopped.status_code == 409
            assert "取消" in stopped.json()["detail"]

            # 换回秒回的图：如果槽位没释放，这一发会一直等到超时
            monkeypatch.setattr("diffguard.app.run_graph", _quick)
            again = await asyncio.wait_for(
                client.post("/review", json={"diff": SAMPLE, "use_llm": False}),
                timeout=10,
            )
            assert again.status_code == 200

    asyncio.run(go())


def test_cancelled_review_is_archived_without_verdict(monkeypatch):
    """取消也要留一条记录，但不能伪造结论。

    存档里出现「已取消却写着放行」，比没有记录更坏：历史列表会让人以为审过了。
    """
    monkeypatch.setattr("diffguard.app.run_graph", _hang)

    async def go():
        async with _client() as client:
            reviewing = asyncio.create_task(
                client.post(
                    "/review",
                    json={"diff": SAMPLE, "use_llm": False, "pr_title": "取消留痕"},
                    headers={"x-review-request": REQUEST_ID},
                )
            )
            await asyncio.sleep(0.3)
            await client.post(f"/review/{REQUEST_ID}/cancel")
            await reviewing

            listing = (await client.get("/reviews?limit=20")).json()["items"]
            rows = [r for r in listing if r["status"] == "cancelled"]
            assert rows, "取消的那次没有留下记录"
            row = rows[0]
            assert row["verdict"] is None
            assert row["issues"] == 0
            assert row["p0"] == 0

            record = (await client.get(f"/reviews/{row['id']}")).json()
            assert record["report"] is None
            assert record["meta"]["status"] == "cancelled"

    asyncio.run(go())
