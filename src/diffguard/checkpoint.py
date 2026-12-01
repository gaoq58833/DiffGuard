"""图的检查点后端：把每个节点跑完之后的完整状态落 PostgreSQL。

这里存的是**过程**，不是结果：
- 过程（本模块）：每步的 state 快照，可回放、可看某一步的中间结论；
- 结果（persistence.py）：最终报告一行，给它一张自己的业务表。

表由 LangGraph 自带 schema 创建（checkpoints / checkpoint_blobs /
checkpoint_writes / checkpoint_migrations），不自建字段：升级 LangGraph
时表结构跟着它的迁移走，减少一处需要对齐的东西。

和业务库一样是**附加能力**：PG 连不上就退化成不带检查点，审查照常返回。
"""

from __future__ import annotations

import logging
from typing import Any

from .config import CheckpointConfig

log = logging.getLogger("diffguard.checkpoint")


def normalize_dsn(url: str) -> str:
    """把 SQLAlchemy 风格的串收敛成 libpq 能认的。

    psycopg 只认 postgresql://，带上 +asyncpg / +psycopg 会直接报错；
    而配置文件里很容易顺手写成 SQLAlchemy 的方言形式，这里统一剥掉。
    postgres:// 是 Heroku 那类老写法的历史遗留，psycopg 也认，统一换掉更稳。
    """
    dsn = url.strip()
    for prefix in ("postgresql+asyncpg://", "postgresql+psycopg://", "postgresql+"):
        if dsn.startswith(prefix):
            dsn = "postgresql://" + dsn[len(prefix) :]
            break
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://") :]
    return dsn


def _serde():
    """显式声明状态里会出现哪些自定义类型。

    不声明也能跑，但每读一次检查点都会刷一串 "unregistered type" 警告，
    而且 LangGraph 明说未来版本会直接拒绝。状态里的 Issue / FileDiff 都是
    本项目的类型，我们自己知道它们是安全的，直接列出比逐个字符串拼名字可靠。
    """
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

    from .schemas import ExpertResult, Issue, Severity, TraceEvent
    from .tools.diff import FileDiff, Hunk, HunkLine

    return JsonPlusSerializer().with_msgpack_allowlist(
        [FileDiff, Hunk, HunkLine, Issue, Severity, TraceEvent, ExpertResult]
    )


class CheckpointBackend:
    """持有连接池与 saver；start/stop 与 Archive 同构，便于 lifespan 里并排写。"""

    def __init__(self, config: CheckpointConfig) -> None:
        self._config = config
        self._pool: Any = None
        self._saver: Any = None
        self.error: str | None = None

    @property
    def enabled(self) -> bool:
        return self._saver is not None

    @property
    def saver(self):
        """编译图时用；未启用返回 None，图就不带检查点。"""
        return self._saver

    async def start(self) -> None:
        """建池、建表。失败只记录，不抛——检查点不该挡住启动。"""
        dsn = normalize_dsn(self._config.url)
        if not dsn:
            return
        try:
            # asyncpg 版的 saver 要求 autocommit 与 dict 行工厂，
            # 缺一个会在第一次写入时报出很难懂的序列化错误。
            from psycopg.rows import dict_row
            from psycopg_pool import AsyncConnectionPool

            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            pool = AsyncConnectionPool(
                conninfo=dsn,
                min_size=1,
                max_size=max(1, self._config.pool_size),
                open=False,
                timeout=self._config.connect_timeout_seconds,
                kwargs={
                    "autocommit": True,
                    "prepare_threshold": 0,
                    "row_factory": dict_row,
                },
            )
            await pool.open(wait=True, timeout=self._config.connect_timeout_seconds)

            saver = AsyncPostgresSaver(pool, serde=_serde())
            if self._config.auto_setup:
                # 幂等：表已在就跳过，缺迁移会补
                await saver.setup()
            else:
                # 不建表也得确认表真的在，否则"启动成功"是假的，
                # 要到第一次审查写入时才炸
                await self._assert_ready(pool)

            self._pool, self._saver = pool, saver
            log.info("检查点已启用（PostgreSQL）")
        except Exception as exc:  # 外部依赖边界，降级而不是让服务起不来
            self.error = f"{type(exc).__name__}: {exc}"
            await self.stop()
            log.warning("检查点不可用，本次进程不记录过程状态：%s", self.error)

    async def stop(self) -> None:
        self._saver = None
        if self._pool is not None:
            try:
                await self._pool.close()
            finally:
                self._pool = None

    @staticmethod
    async def _assert_ready(pool) -> None:
        async with pool.connection() as conn:
            await conn.execute("SELECT 1 FROM checkpoints LIMIT 1")
