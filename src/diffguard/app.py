"""FastAPI 服务层。

图在 lifespan 里编译一次并复用；每次请求只新建状态，不重建模型与拓扑。
并发由信号量限流，避免一批请求同时打满模型 API。
"""

from __future__ import annotations

import asyncio
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import load_settings
from .graph import build_graph, run_graph
from .rounds import merge_reports
from .schemas import ReviewReport

WEB_DIR = Path(__file__).parent / "web"

# 自托管的 woff2 在部分 Windows 上不在 mimetypes 表里，会被当成
# application/octet-stream 发出去；显式登记，避免浏览器拒绝加载字体。
mimetypes.add_type("font/woff2", ".woff2")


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

# 开发模式下界面跑在 Vite（5173），接口在 8000，需要放行这两个源；
# 生产由同一个进程托管静态文件，不走跨域。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["content-type"],
)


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


if WEB_DIR.is_dir():
    # 放在所有接口之后挂载：/review、/health 先匹配，其余交给前端。
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="ui")
else:

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def ui_missing() -> str:
        return (
            "<h1>前端尚未构建</h1>"
            "<p>在仓库根目录执行：<code>cd web &amp;&amp; npm install &amp;&amp; npm run build</code>，"
            "然后重启服务。开发时也可用 <code>npm run dev</code>（5173 端口，代理到 8000）。</p>"
        )
