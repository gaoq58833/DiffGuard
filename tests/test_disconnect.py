"""客户端断连与服务端超时：别让一次没人要的审查跑到底。

两个场景的共同点是「图还没跑完就没人要结果了」。区别在是谁先放弃的：
客户端关标签页（abandoned），还是服务端等到自己的墙钟上限（timeout）。
两者都必须停图、还槽、留一条没有结论的记录。

不起真图：把 run_graph 换成一个睡很久的协程，只验证链路。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from diffguard.app import _watch_client_gone, app

SAMPLE = (Path(__file__).parent / "fixtures" / "sample.patch").read_text(encoding="utf-8")


@asynccontextmanager
async def _client(**service_overrides):
    """lifespan 之后改配置：endpoint 每次请求都从 app.state.settings 读。"""
    async with app.router.lifespan_context(app):
        for key, value in service_overrides.items():
            setattr(app.state.settings.service, key, value)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


async def _hang(*_args, **_kwargs):
    await asyncio.sleep(30)


class _FakeRequest:
    """只实现 is_disconnected：轮询本身值得单独验一次，不必造真连接。"""

    def __init__(self, after: int) -> None:
        self.calls = 0
        self.after = after

    async def is_disconnected(self) -> bool:
        self.calls += 1
        return self.calls >= self.after


def test_watcher_returns_once_connection_is_gone():
    """轮询要在探测到断开的那一轮返回，不能提前也不能一直转。"""

    async def go():
        request = _FakeRequest(after=3)
        await asyncio.wait_for(_watch_client_gone(request, 0.2), timeout=5)
        assert request.calls == 3

    asyncio.run(go())


def test_disconnect_stops_review_and_frees_slot(monkeypatch):
    """客户端走了就停图：否则它跑完还要占槽、烧 token，再存一份没人看的报告。"""

    async def gone_after_a_while(*_args, **_kwargs):
        await asyncio.sleep(0.3)

    monkeypatch.setattr("diffguard.app.run_graph", _hang)
    monkeypatch.setattr("diffguard.app._watch_client_gone", gone_after_a_while)

    async def go():
        async with _client() as client:
            resp = await asyncio.wait_for(
                client.post("/review", json={"diff": SAMPLE, "use_llm": False}),
                timeout=15,
            )
            assert resp.status_code == 499
            assert "断开" in resp.json()["detail"]

            listing = (await client.get("/reviews?limit=20")).json()["items"]
            rows = [r for r in listing if r["status"] == "abandoned"]
            assert rows, "断连的那次没有留下记录"
            assert rows[0]["verdict"] is None

            # 槽位必须还回来：没还的话这一发会排在一条早该结束的任务后面
            async def _quick(*_a, **_k):
                from diffguard.schemas import ReviewReport

                return ReviewReport(verdict="pass")

            monkeypatch.setattr("diffguard.app.run_graph", _quick)
            monkeypatch.setattr("diffguard.app._watch_client_gone", _never_gone)
            again = await asyncio.wait_for(
                client.post("/review", json={"diff": SAMPLE, "use_llm": False}),
                timeout=10,
            )
            assert again.status_code == 200

    asyncio.run(go())


async def _never_gone(*_args, **_kwargs):
    await asyncio.sleep(3600)


def test_timeout_stops_review_and_archives_timeout(monkeypatch):
    """墙钟上限要真的是上限：到点必须停图、还槽、留一条 timeout 记录。"""
    monkeypatch.setattr("diffguard.app.run_graph", _hang)
    # 只验超时链路本身，所以把等待预算压到 0.4 秒；预算怎么算由下一条用例负责
    monkeypatch.setattr("diffguard.app._review_wait_budget", lambda _settings: 0.4)

    async def go():
        async with _client() as client:
            resp = await asyncio.wait_for(
                client.post("/review", json={"diff": SAMPLE, "use_llm": False}),
                timeout=15,
            )
            assert resp.status_code == 504
            assert "超时" in resp.json()["detail"]

            listing = (await client.get("/reviews?limit=20")).json()["items"]
            rows = [r for r in listing if r["status"] == "timeout"]
            assert rows, "超时的那次没有留下记录"
            assert rows[0]["verdict"] is None

    asyncio.run(go())


def test_wait_budget_is_never_shorter_than_the_graph_timeout():
    """外层等整个请求，内层等图本身；外层不能比内层先到点，否则 504 的归属随机。"""
    from types import SimpleNamespace

    from diffguard.app import _review_wait_budget

    settings = SimpleNamespace(
        service=SimpleNamespace(review_timeout_seconds=100.0),
        budget=SimpleNamespace(task_timeout_seconds=300),
    )
    assert _review_wait_budget(settings) == 330.0

    # 用户把服务端等待调大到超过图的上限时，以用户配置为准
    settings.service.review_timeout_seconds = 900.0
    assert _review_wait_budget(settings) == 900.0


def test_health_reports_the_same_budget_the_endpoint_uses():
    """/health 报的数要与真正生效的等待上限一致，前端比自己猜一个更靠谱。"""

    async def go():
        async with _client() as client:
            body = (await client.get("/health")).json()
            from diffguard.app import _review_wait_budget

            assert body["review_timeout_seconds"] == _review_wait_budget(app.state.settings)

    asyncio.run(go())
