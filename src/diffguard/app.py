"""FastAPI 服务层。

图在 lifespan 里编译一次并复用；每次请求只新建状态，不重建模型与拓扑。
并发由信号量限流，避免一批请求同时打满模型 API。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from .config import load_settings
from .graph import build_graph, run_graph
from .rounds import merge_reports
from .schemas import ReviewReport


class ReviewRequest(BaseModel):
    diff: str = Field(min_length=1, description="unified diff 文本")
    pr_title: str = ""
    use_llm: bool = True
    rounds: int = Field(
        default=1,
        ge=1,
        le=3,
        description="LLM 轮次。>1 时并行多轮，P0/P1 取并集、P2/P3 取多数票；只提稳定性",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    app.state.settings = settings
    app.state.graph_llm = build_graph(settings, use_llm=True)
    app.state.graph_rules = build_graph(settings, use_llm=False)
    app.state.slots = asyncio.Semaphore(settings.service.max_concurrent_reviews)
    yield


app = FastAPI(title="DiffGuard", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health(request: Request) -> dict:
    settings = request.app.state.settings
    return {
        "status": "ok",
        "llm_enabled": bool(settings.provider.api_key),
        "models": {agent: cfg.name for agent, cfg in settings.models.items()},
        "max_concurrent_reviews": settings.service.max_concurrent_reviews,
    }


@app.post("/review", response_model=ReviewReport)
async def create_review(payload: ReviewRequest, request: Request) -> ReviewReport:
    settings = request.app.state.settings
    use_llm = payload.use_llm and bool(settings.provider.api_key)
    graph = request.app.state.graph_llm if use_llm else request.app.state.graph_rules
    rounds = payload.rounds if use_llm else 1  # 规则链路确定，多跑没有意义
    try:
        async with request.app.state.slots:
            if rounds <= 1:
                return await run_graph(graph, payload.diff, payload.pr_title, settings)
            reports = await asyncio.gather(
                *[
                    run_graph(graph, payload.diff, payload.pr_title, settings)
                    for _ in range(rounds)
                ]
            )
            return merge_reports(
                list(reports),
                strategy="majority",
                p1_block_threshold=settings.verdict.p1_block_threshold,
            )
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="审查超时") from exc
