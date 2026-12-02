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
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .checkpoint import CheckpointBackend
from .config import load_settings
from .falsepositives import FalsePositiveStore, line_index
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

    # 误报记忆与检查点共用一个库（连接串为空时自动继承），但表与生命周期都不同：
    # checkpoint 每次审查写 7 行且会过期，store 只存人工判定的误报。
    fps = FalsePositiveStore(settings.store, fallback_url=settings.checkpoint.url)
    app.state.false_positives = fps
    await fps.start()

    app.state.graph_llm = build_graph(
        settings, use_llm=True, checkpointer=checkpoints.saver, fp_store=fps
    )
    app.state.graph_rules = build_graph(
        settings, use_llm=False, checkpointer=checkpoints.saver, fp_store=fps
    )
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
        await fps.stop()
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
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["content-type"],
    expose_headers=["X-Review-Id", "X-Checkpoint-Thread"],
)


@app.get("/health")
async def health(request: Request) -> dict:
    settings = request.app.state.settings
    archive = getattr(request.app.state, "archive", None)
    checkpoints = getattr(request.app.state, "checkpoints", None)
    fps = getattr(request.app.state, "false_positives", None)
    return {
        "status": "ok",
        "llm_enabled": bool(settings.provider.api_key),
        "models": {agent: cfg.name for agent, cfg in settings.models.items()},
        "max_concurrent_reviews": settings.service.max_concurrent_reviews,
        # 前端按这个数决定自己等多久：客户端先于服务端放弃，就永远看不到 504，
        # 只会看到一条「连不上」，还会把一件仍在跑的任务丢在服务端。
        "review_timeout_seconds": _review_wait_budget(settings),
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
        # 与 checkpoint 分开报：一个存过程、一个存跨审查的误报，可能一个通一个不通
        "false_positive": {
            "enabled": bool(fps and fps.enabled),
            "dsn": _mask_dsn(settings.store.url or settings.checkpoint.url),
            "error": getattr(fps, "error", None),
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


def _review_wait_budget(settings) -> float:
    """一次请求最多等多久（秒），含排队时间。

    图内部还有一层 `budget.task_timeout_seconds`，只算图本身的运行时间。
    外层必须明显大于内层，否则两个 300 秒同时到点，谁先赢是随机的，
    504 的文案也就跟着随机。这里给内层留 30 秒的排队与序列化余量。
    """
    return max(
        float(settings.service.review_timeout_seconds),
        float(settings.budget.task_timeout_seconds) + 30.0,
    )


async def _archive_aborted(
    request: Request,
    *,
    status: str,
    diff: str,
    pr_title: str,
    use_llm: bool,
    rounds: int,
    duration_ms: int,
    error: str | None = None,
) -> str | None:
    """没跑完的审查也要留一条记录：没有结论，但确实跑过、确实烧了 token。

    status 标明来由（cancelled / abandoned / timeout）。不写的话，历史列表
    看起来像是「什么都没发生」，而实际上并发槽被占过、模型可能已经计费。
    存档失败同样只记日志。
    """
    archive = getattr(request.app.state, "archive", None)
    if archive is None or not archive.enabled:
        return None
    try:
        return await archive.save_aborted(
            status=status,
            diff=diff,
            pr_title=pr_title,
            use_llm=use_llm,
            rounds=rounds,
            duration_ms=duration_ms,
            models={a: c.name for a, c in request.app.state.settings.models.items()},
            error=error,
        )
    except Exception as exc:
        log.warning("中断记录存档失败：%s: %s", type(exc).__name__, exc)
        return None


async def _watch_client_gone(request: Request, interval: float) -> None:
    """等到客户端断开再返回。

    `is_disconnected()` 只是非阻塞地看一眼 receive 队列里有没有 http.disconnect；
    请求体此刻已经解析完，队列里不会再有别的消息，所以轮询不会吃掉数据。
    uvicorn 在连接丢失时会把这条消息推进来，这是唯一能知道「人已经走了」的途径
    ——浏览器关闭标签页不会给服务端发任何东西。
    """
    # 轮询间隔为 0 会变成忙循环，白烧一个核；下限给 0.2 秒。
    interval = max(0.2, interval)
    warned = False
    while True:
        await asyncio.sleep(interval)
        try:
            if await request.is_disconnected():
                return
        except Exception:  # noqa: BLE001
            # 探测坏了就退化成「没有这层保护」，让审查照常跑完。
            # 反过来（把探测异常当成断开）会误停一次正常的审查，代价大得多。
            if not warned:
                log.warning("断连探测失败，本次审查改为无保护运行", exc_info=True)
                warned = True


async def _stop_task(task: asyncio.Task, *, timeout: float = 5.0) -> bool:
    """取消一个任务并等它真的停下。

    刻意不 await 取返回值：被取消的任务会把 CancelledError 抛给调用方，
    而这里只关心「停下没有」。
    """
    if not task.done():
        task.cancel()
    await asyncio.wait({task}, timeout=timeout)
    return task.done()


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

    # 同时盯三件事：图跑完、客户端断开、服务端自己的墙钟上限。
    # 只等 task 的写法在用户关掉标签页之后就是盲跑——没人接收结果，
    # 并发槽和 token 照付，历史里还会多一条没人看过的报告。
    watcher = asyncio.create_task(
        _watch_client_gone(request, settings.service.disconnect_poll_seconds)
    )
    client_gone = False
    try:
        done, _ = await asyncio.wait(
            {task, watcher},
            timeout=_review_wait_budget(settings),
            return_when=asyncio.FIRST_COMPLETED,
        )
        client_gone = watcher in done
    finally:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher

    if task not in done:
        # 图还在跑，但已经没人要这个结果了：先停图，再如实记一条「没跑完」。
        stopped = await _stop_task(task)
        elapsed = int((time.perf_counter() - started) * 1000)
        reason = "客户端断开" if client_gone else "服务端超时"
        status = "abandoned" if client_gone else "timeout"
        await _archive_aborted(
            request,
            status=status,
            diff=payload.diff,
            pr_title=payload.pr_title,
            use_llm=use_llm,
            rounds=rounds,
            duration_ms=elapsed,
            error=f"{reason}，图未跑完即停止（stopped={stopped}）",
        )
        log.info(
            "审查中断 request_id=%s 原因=%s 用时=%dms", request_id, status, elapsed
        )
        if client_gone:
            # 499 是 nginx 的「客户端主动断开」，非标准但语义准确；响应多半发不出去
            raise HTTPException(
                status_code=499, detail="客户端已断开，这次审查已停止，没有结论。"
            )
        raise HTTPException(
            status_code=504,
            detail=(
                f"审查超时：服务端等了 {_review_wait_budget(settings):.0f} 秒仍未跑完，已停止。"
                "可以只跑规则，或把 diff 缩到单个文件再试。"
            ),
        )

    try:
        report = await task
    except TimeoutError:
        # 图内部还有一层 asyncio.timeout（budget.task_timeout_seconds）。
        # 那一层到期时 task 是「带异常正常结束」，不是被取消，所以必须单独接住；
        # 漏掉它就会被 FastAPI 当成 500，用户看到「服务器错误」而不是「超时」。
        elapsed = int((time.perf_counter() - started) * 1000)
        await _archive_aborted(
            request,
            status="timeout",
            diff=payload.diff,
            pr_title=payload.pr_title,
            use_llm=use_llm,
            rounds=rounds,
            duration_ms=elapsed,
            error=f"图内超时（budget.task_timeout_seconds={settings.budget.task_timeout_seconds}s）",
        )
        raise HTTPException(
            status_code=504,
            detail=(
                f"审查超时：单次图的运行上限是 {settings.budget.task_timeout_seconds} 秒。"
                "可以只跑规则，或把 diff 缩到单个文件再试。"
            ),
        ) from None
    except asyncio.CancelledError:
        # task.cancelled() 为真才是我们主动取消的；否则是外层被取消（如进程退出），
        # 那种情况不该写一条「用户取消」的记录，也不该伪装成 409。
        if not task.cancelled():
            raise
        elapsed = int((time.perf_counter() - started) * 1000)
        await _archive_aborted(
            request,
            status="cancelled",
            diff=payload.diff,
            pr_title=payload.pr_title,
            use_llm=use_llm,
            rounds=rounds,
            duration_ms=elapsed,
            error="用户主动停止",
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


class FalsePositiveNote(BaseModel):
    note: str = Field(default="", max_length=200, description="为什么判定这是误报")


def _require_false_positives(request: Request) -> FalsePositiveStore:
    """误报记忆是可选能力，没配库时明确说「没启用」，不要假装成功。"""
    fps = getattr(request.app.state, "false_positives", None)
    if fps is None or not fps.enabled:
        detail = getattr(fps, "error", None) if fps else None
        hint = "配置 DIFFGUARD__CHECKPOINT__URL（或 DIFFGUARD__STORE__URL）后重启服务。"
        raise HTTPException(
            status_code=503,
            detail=f"误报记忆未启用。{hint}" + (f" 连接错误：{detail}" if detail else ""),
        )
    return fps


@app.post("/reviews/{run_id}/issues/{index}/false-positive")
async def record_false_positive(
    run_id: str,
    index: int,
    request: Request,
    payload: FalsePositiveNote | None = None,
) -> dict:
    """把某次审查里的第 index 条缺陷记为误报，下次同类命中不再报。

    按 index 定位而不是让客户端直接传规则名与行号：字段从存档里取，
    客户端伪造不了位置；错位最多是「标错了另一条」，不会凭空造出一条规则。
    """
    fps = _require_false_positives(request)
    archive = _require_archive(request)
    record = await archive.get(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="没有这条审查记录，无法定位要标记的问题。")
    report = record.get("report") or {}
    issues = report.get("issues") or []
    if not 0 <= index < len(issues):
        raise HTTPException(
            status_code=404,
            detail=f"这条记录只有 {len(issues)} 条缺陷，第 {index + 1} 条不存在。",
        )
    issue = issues[index]

    # 指纹要用被报的那一行的代码原文，所以得回到 diff 里取；存档没留 diff
    # （store_diff=false）时退回按行号记，粒度粗一点但照样生效。
    diff_text = record.get("diff") or ""
    files = await asyncio.to_thread(parse_diff, diff_text) if diff_text else []
    line_text = line_index(files).get((issue["file"], issue["start_line"]))

    key = await fps.record(
        rule_id=issue["rule_id"],
        path=issue["file"],
        line_text=line_text,
        start_line=issue["start_line"],
        message=issue.get("message", ""),
        note=payload.note if payload else "",
    )
    log.info(
        "已记下误报 key=%s rule=%s %s:%s",
        key,
        issue["rule_id"],
        issue["file"],
        issue["start_line"],
    )
    return {
        "key": key,
        "rule_id": issue["rule_id"],
        "file": issue["file"],
        "start_line": issue["start_line"],
        "line_text": line_text or "",
        "note": payload.note if payload else "",
    }


@app.get("/false-positives")
async def list_false_positives(request: Request, limit: int = 200) -> dict:
    """列出已记录的误报。新的在前，用于排查「为什么这条不报了」。"""
    fps = _require_false_positives(request)
    return {"items": await fps.items(limit=limit)}


@app.delete("/false-positives/{key}")
async def delete_false_positive(key: str, request: Request) -> dict:
    """撤销一条误报：下次审查它会重新出现。"""
    fps = _require_false_positives(request)
    return {"deleted": await fps.forget(key)}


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
