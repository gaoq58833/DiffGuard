"""启动器：自己挑事件循环，而不是让 uvicorn 替我们挑。

为什么不用 `uvicorn diffguard.app:app` 就完事：uvicorn 0.54 在 Windows 上
直接返回 `asyncio.ProactorEventLoop`（见 uvicorn/loops/asyncio.py），
绕过了事件循环策略——所以 `set_event_loop_policy` 对它无效。而 psycopg 的
异步连接明确拒绝 Proactor，结果是"检查点永远连不上，还只在日志里留一行"。

这里显式给 Selector：Windows 与 Linux 都能连 PG，行为一致。
容器里的 CMD 也走这一个入口，本地怎么跑、线上怎么跑，是同一条命令。

    diffguard-serve --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import argparse
import asyncio
import sys

import uvicorn

APP_PATH = "diffguard.app:app"


def _loop_factory():
    """Windows 用 Selector，其余平台交给默认实现。

    psycopg 在 Windows 上只能在 Selector 里做异步 I/O；Linux 的默认
    Selector 本来就合适，不需要额外指定。
    """
    if sys.platform == "win32":
        return asyncio.SelectorEventLoop
    return asyncio.new_event_loop


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="diffguard-serve", description="启动 DiffGuard 服务")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args(argv)

    config = uvicorn.Config(
        APP_PATH,
        host=args.host,
        port=args.port,
        log_level=args.log_level,
        proxy_headers=True,
    )
    server = uvicorn.Server(config)

    if sys.version_info >= (3, 12):
        asyncio.run(server.serve(), loop_factory=_loop_factory())
    else:
        # 3.11 没有 loop_factory，退回改策略；效果相同
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(server.serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
