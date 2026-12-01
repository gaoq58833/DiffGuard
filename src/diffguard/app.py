"""FastAPI 服务层。

图在 lifespan 里编译一次并复用；每次请求只新建状态，不重建模型与拓扑。
并发由信号量限流，避免一批请求同时打满模型 API。

审查记录写进业务库（SQLAlchemy 异步 + MySQL/SQLite）。存档是附加能力：
库连不上只记一条告警，审查结果照常返回。
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .checkpoint import CheckpointBackend
from .config import load_settings
from .graph import build_graph, run_graph
from .persistence import ReviewArchive
from .rounds import merge_reports
from .schemas import ReviewReport
from .tools.diff import parse_diff

WEB_DIR = Path(__file__).parent / "web"

# 一份 diff 的上限。前端选文件时也在同一个数上拦，但前端只是礼貌：
# 绕过它（curl、直接粘贴、拖拽）就没人管了，所以这里必须有自己的一道。
MAX_DIFF_BYTES = 1_000_000
# 请求体上限比 diff 上限放宽一点，留给 JSON 包装、标题与转义后的膨胀。
MAX_BODY_BYTES = 1_400_000

# 自托管的 woff2 在部分 Windows 上不在 mimetypes 表里，会被当成
# application/octet-stream 发出去；显式登记，避免浏览器拒绝加载字体。
mimetypes.add_type("font/woff2", ".woff2")

# 正在跑的审查：request_id -> task。取消接口按这个表找任务。
# 单进程内存表，够用且没有额外依赖；代价是多副本时取消请求落到别的实例就找不到
# （那时候需要 Redis 或库里的取消标记）。当前部署就是单进程 4 槽，先按单副本做。
_RUNNING: dict[str, asyncio.Task] = {}
# 只接受 16~32 位十六进制：request_id 由客户端生成，不收任意字符串，
# 否则一个脚本可以用长键把这张表撑大。
_REQUEST_ID_RE = re.compile(r"^[0-9a-f]{16,32}$")

log = logging.getLogger("diffguard.app")


def _mask_dsn(url: str) -> str:
    """健康检查里回显数据库地址，但抹掉口令。"""
    if "@" not in url or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    cred, host = rest.split("@", 1)
    user = cred.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}"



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

    # 检查点要在编译图之前就绪：saver 是 compile 的参数，不是运行时参数
    checkpoints = CheckpointBackend(settings.checkpoint)
    app.state.checkpoints = checkpoints
    await checkpoints.start()

    app.state.graph_llm = build_graph(settings, use_llm=True, checkpointer=checkpoints.saver)
    app.state.graph_rules = build_graph(settings, use_llm=False, checkpointer=checkpoints.saver)
    app.state.slots = asyncio.Semaphore(settings.service.max_concurrent_reviews)

    archive = ReviewArchive(settings.database)
    app.state.archive = archive
    app.state.archive_error = None
    try:
        await archive.start()
        if archive.enabled:
            log.info("业务库已连接：%s", _mask_dsn(settings.database.url))
    except Exception as exc:  # 库挂了不该拦住审查
        app.state.archive_error = f"{type(exc).__name__}: {exc}"
        log.warning("业务库连接失败，本次进程不存档：%s", app.state.archive_error)

    try:
        yield
    finally:
        await archive.stop()
        await checkpoints.stop()


# 前端选文件、前端粘贴、后端 413 三处共用同一句，避免同一个限制有三种说法。
TOO_LARGE_DETAIL = (
    "这份 diff 超过 1 MB 上限（1,000,000 字节）。"
    "请您只挑要审的文件再发：git diff -- app/db.py > changes.patch，"
    "或分几次审查。整仓 diff 塞进来，模型也只能看前几个文件，结论不可信。"
)


class BodyLimitMiddleware:
    """请求体超过上限就回 413，不把 body 读进内存。

    只认 Content-Length（客户端自报，可能是假的），所以它只是第一道粗筛；
    精确判定在 /review 里对 utf-8 字节数做。两者故意都留着：
    没有粗筛，50 MB 的 JSON 会先被解码成字符串吃掉几百 MB 内存。
    """

    def __init__(self, app, limit: int) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw = dict(scope["headers"]).get(b"content-length", b"")
        if raw.isdigit() and int(raw) > self.limit:
            body = json.dumps({"detail": TOO_LARGE_DETAIL}, ensure_ascii=False).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 413,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode()),
                        (b"connection", b"close"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


# 启动入口是 `diffguard-serve`，不是 `uvicorn diffguard.app:app`：
# uvicorn 0.54 在 Windows 上硬编码返回 ProactorEventLoop（绕过事件循环策略），
# 而 psycopg 的异步连接不接受 Proactor，检查点会永远连不上。serve.py 里显式
# 给 Selector，两个平台行为一致。容器里的 CMD 也走同一个入口。
app = FastAPI(title="DiffGuard", version="0.1.0", lifespan=lifespan)

# 先加、后被 CORS 包在外层：413 也要带跨域头，否则开发模式（5173 调 8000）
# 里浏览器只会报网络错误，用户看不到「太大了」这句人话。
app.add_middleware(BodyLimitMiddleware, limit=MAX_BODY_BYTES)

# 开发模式下界面跑在 Vite（5173），接口在 8000，需要放行这两个源；
# 生产由同一个进程托管静态文件，不走跨域。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["content-type"],
    expose_headers=["X-Review-Id", "X-Checkpoint-Thread"],
)


@app.get("/health")
async def health(request: Request) -> dict:
    settings = request.app.state.settings
    archive = getattr(request.app.state, "archive", None)
    checkpoints = getattr(request.app.state, "checkpoints", None)
    return {
        "status": "ok",
        "llm_enabled": bool(settings.provider.api_key),
        "models": {agent: cfg.name for agent, cfg in settings.models.items()},
        "max_concurrent_reviews": settings.service.max_concurrent_reviews,
        "archive": {
            "enabled": bool(archive and archive.enabled),
            "dsn": _mask_dsn(settings.database.url),
            "error": getattr(request.app.state, "archive_error", None),
        },
        # 与 archive 分开报：一个是结果落库，一个是过程落库，可能一个通一个不通
        "checkpoint": {
            "enabled": bool(checkpoints and checkpoints.enabled),
            "dsn": _mask_dsn(settings.checkpoint.url),
            "error": getattr(checkpoints, "error", None),
        },
    }


async def _archive(
    request: Request,
    report: ReviewReport,
    *,
    diff: str,
    pr_title: str,
    use_llm: bool,
    rounds: int,
    duration_ms: int,
) -> str | None:
    """写库失败只记日志，不影响已经算出来的结果。"""
    archive = getattr(request.app.state, "archive", None)
    if archive is None or not archive.enabled:
        return None
    try:
        return await archive.save(
            report,
            diff=diff,
            pr_title=pr_title,
            use_llm=use_llm,
            rounds=rounds,
            duration_ms=duration_ms,
            models={a: c.name for a, c in request.app.state.settings.models.items()},
        )
    except Exception as exc:
        log.warning("审查结果存档失败：%s: %s", type(exc).__name__, exc)
        return None


async def _archive_cancelled(
    request: Request,
    *,
    diff: str,
    pr_title: str,
    use_llm: bool,
    rounds: int,
    duration_ms: int,
) -> str | None:
    """取消也要留一条记录：没有结论，但确实跑过、确实烧了 token。

    不写的话，历史列表看起来像是「什么都没发生」，而实际上并发槽被占过、
    模型可能已经计费。存档失败同样只记日志。
    """
    archive = getattr(request.app.state, "archive", None)
    if archive is None or not archive.enabled:
        return None
    try:
        return await archive.save_cancelled(
            diff=diff,
            pr_title=pr_title,
            use_llm=use_llm,
            rounds=rounds,
            duration_ms=duration_ms,
            models={a: c.name for a, c in request.app.state.settings.models.items()},
        )
    except Exception as exc:
        log.warning("取消记录存档失败：%s: %s", type(exc).__name__, exc)
        return None


@app.post("/review", response_model=ReviewReport)
async def create_review(
    payload: ReviewRequest, request: Request, response: Response
) -> ReviewReport:
    settings = request.app.state.settings
    use_llm = payload.use_llm and bool(settings.provider.api_key)
    graph = request.app.state.graph_llm if use_llm else request.app.state.graph_rules
    rounds = payload.rounds if use_llm else 1  # 规则链路确定，多跑没有意义
    started = time.perf_counter()

    # 大小判定放在解析之前：解析一份超长文本本身就要几秒 CPU，先拒再算。
    size = len(payload.diff.encode("utf-8"))
    if size > MAX_DIFF_BYTES:
        raise HTTPException(status_code=413, detail=TOO_LARGE_DETAIL)

    # 非 diff 输入不能放行：解析出 0 个文件时下游只会得到「0 缺陷 = 通过」，
    # 把「源码文件贴进来」误判成「代码没问题」。这是最坏的一种错法，必须拦。
    files = await asyncio.to_thread(parse_diff, payload.diff)
    if not files:
        raise HTTPException(
            status_code=422,
            detail=(
                "内容不像 unified diff：找不到 diff --git / --- / +++ / @@ 这几类行。"
                "这里要的是 git diff 的输出（git diff > changes.patch），不是源码文件本身。"
            ),
        )
    if not any(f.hunks for f in files):
        raise HTTPException(
            status_code=422,
            detail="这批变更只有二进制文件或纯重命名，没有可审的代码行。",
        )
    # 客户端自带 request_id，取消接口才找得到这次任务；没有就自己生成一个，
    # 老客户端（不带这个头）仍然可用，只是没法主动取消。
    request_id = request.headers.get("X-Review-Request", "")
    if not _REQUEST_ID_RE.match(request_id):
        request_id = uuid4().hex

    # 每次请求一条独立的检查点线程；多轮时各轮再分叉，避免三条线写同一条记录
    thread_id = uuid4().hex

    async def execute() -> ReviewReport:
        """把「占槽 + 跑图」整体做成一个 task。

        信号量必须在这层里面：取消发生时连同槽位一起释放，
        否则取消掉的审查会一直占着并发额度等它自己跑完。
        """
        async with request.app.state.slots:
            if rounds <= 1:
                return await run_graph(
                    graph, payload.diff, payload.pr_title, settings, thread_id=thread_id
                )
            reports = await asyncio.gather(
                *[
                    run_graph(
                        graph,
                        payload.diff,
                        payload.pr_title,
                        settings,
                        thread_id=f"{thread_id}-r{i}",
                    )
                    for i in range(rounds)
                ]
            )
            return merge_reports(
                list(reports),
                strategy="majority",
                p1_block_threshold=settings.verdict.p1_block_threshold,
            )

    task = asyncio.create_task(execute())
    _RUNNING[request_id] = task
    task.add_done_callback(lambda _t: _RUNNING.pop(request_id, None))
    try:
        report = await task
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="审查超时") from exc
    except asyncio.CancelledError:
        # task.cancelled() 为真才是我们主动取消的；否则是外层被取消（如进程退出），
        # 那种情况不该写一条「用户取消」的记录，也不该伪装成 409。
        if not task.cancelled():
            raise
        elapsed = int((time.perf_counter() - started) * 1000)
        await _archive_cancelled(
            request,
            diff=payload.diff,
            pr_title=payload.pr_title,
            use_llm=use_llm,
            rounds=rounds,
            duration_ms=elapsed,
        )
        log.info("审查已取消 request_id=%s 用时=%dms", request_id, elapsed)
        raise HTTPException(
            status_code=409, detail="这次审查已被取消，没有结论。"
        ) from None

    run_id = await _archive(
        request,
        report,
        diff=payload.diff,
        pr_title=payload.pr_title,
        use_llm=use_llm,
        rounds=rounds,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    if run_id:
        response.headers["X-Review-Id"] = run_id
    # 只有真正落盘时才回这个头：没有检查点却给个线程号，会让人以为能去库里查
    if request.app.state.checkpoints.enabled:
        response.headers["X-Checkpoint-Thread"] = thread_id
    return report


@app.post("/review/{request_id}/cancel")
async def cancel_review(request_id: str) -> dict:
    """按 request_id 取消一次正在跑的审查。

    找不到或已经跑完都回 200 + cancelled=false：前端不必区分「id 写错了」和
    「取消晚了一步」，两种情况它要做的事都一样——继续显示结果。
    """
    task = _RUNNING.get(request_id)
    if task is None or task.done():
        return {"cancelled": False, "reason": "not_running"}

    task.cancel()
    # 用 wait 而不是 await task：直接 await 一个已取消的任务会把 CancelledError
    # 抛进这个取消接口自己身上，可能导致连响应都发不出去。
    await asyncio.wait({task}, timeout=5)
    return {"cancelled": True, "stopped": task.done()}


@app.get("/reviews")
async def list_reviews(request: Request, limit: int = 20, offset: int = 0) -> dict:
    archive = _require_archive(request)
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    items = await archive.list(limit=limit, offset=offset)
    return {"items": items, "limit": limit, "offset": offset}


@app.get("/reviews/{run_id}")
async def get_review(run_id: str, request: Request) -> dict:
    archive = _require_archive(request)
    record = await archive.get(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="没有这条审查记录")
    return record


def _require_archive(request: Request):
    archive = getattr(request.app.state, "archive", None)
    if archive is None or not archive.enabled:
        detail = getattr(request.app.state, "archive_error", None)
        raise HTTPException(
            status_code=503,
            detail=f"业务库未启用，无法读取历史记录。{detail}" if detail else "业务库未启用，无法读取历史记录。",
        )
    return archive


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
