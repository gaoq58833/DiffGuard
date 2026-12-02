"""审查记录的落库层。

只做一件事：把一次审查的结果写进业务库，并能按时间倒序列出、按 id 取回。
刻意不进入审查链路 —— CLI 与 MCP 不 import 这个模块，接口层写库失败也不影响
审查结果返回，存档是附加能力而不是前置条件。

跨方言的取舍：
- 主键用 32 位 uuid hex，不用自增，方便分库与幂等重放；
- diff 用 Text 并在 MySQL 上换成 LONGTEXT（TEXT 只有 64KB，一段稍大的 patch 就溢出）；
- 时间只存 UTC 的 naive datetime，MySQL 的 DATETIME 没有时区，读出来统一按 UTC 解释。
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, inspect, select, text
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .config import DatabaseConfig
from .schemas import ReviewReport

MAX_TITLE = 200
MAX_ERROR = 500


class Base(DeclarativeBase):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ReviewRun(Base):
    """一次审查的存档。

    报告全文进 JSON 列，统计值另外拍平成列：列表页只查标量列即可，
    不必把每条 JSON 都读出来再解析。
    """

    __tablename__ = "review_runs"
    __table_args__ = (
        Index("ix_review_runs_created_at", "created_at"),
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"},
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    pr_title: Mapped[str] = mapped_column(String(MAX_TITLE), default="", nullable=False)
    # completed | cancelled：取消的那次没有结论，但确实发生过，也要留痕
    status: Mapped[str] = mapped_column(String(16), default="completed", nullable=False)
    verdict: Mapped[str | None] = mapped_column(String(16), default=None)
    use_llm: Mapped[bool] = mapped_column(default=True, nullable=False)
    rounds: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    issue_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    p0: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    p1: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    p2: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    suggestion_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    diff_sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    diff_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    models: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    report: Mapped[dict[str, Any]] = mapped_column(JSON)
    diff_text: Mapped[str | None] = mapped_column(
        Text().with_variant(mysql.LONGTEXT(), "mysql"), default=None
    )
    error: Mapped[str | None] = mapped_column(String(MAX_ERROR), default=None)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


class ReviewArchive:
    """业务库的门面。一个应用一个实例，挂在 app.state 上。"""

    def __init__(self, config: DatabaseConfig) -> None:
        self._config = config
        self._engine: AsyncEngine | None = None
        self._session: async_sessionmaker[AsyncSession] | None = None

    # ── 生命周期 ────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._engine is not None

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise RuntimeError("业务库未初始化")
        return self._engine

    async def start(self) -> None:
        """建引擎、建表。连不上就抛出来，由调用方决定是继续跑还是拒绝启动。

        失败时把引擎清掉：这样 enabled 为 False，接口直接回 503，
        而不是每个请求都去试一个连不上的库、再各自超时。
        """
        url = self._config.url.strip()
        if not url:
            return
        if url.startswith("sqlite"):
            self._prepare_sqlite_dir(url)
        options: dict[str, Any] = {"echo": self._config.echo, "pool_pre_ping": True}
        if not url.startswith("sqlite"):
            options.update(
                pool_size=self._config.pool_size,
                max_overflow=self._config.max_overflow,
                pool_recycle=self._config.pool_recycle_seconds,
            )
        self._engine = create_async_engine(url, **options)
        self._session = async_sessionmaker(self._engine, expire_on_commit=False)
        try:
            if self._config.auto_create:
                async with self._engine.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                    await conn.run_sync(self._add_missing_columns)
            else:
                # 不建表也要确认能连通，否则启动时的"成功"是假的
                async with self._engine.connect() as conn:
                    await conn.execute(select(1))
        except Exception:
            await self.stop()
            raise

    @staticmethod
    def _add_missing_columns(sync_conn) -> None:
        """create_all 只建新表，不给老表补列。status 是后加的，这里补一次。

        为什么用 ALTER 而不是删表重建：表里是用户的历史审查，删了就没了。
        默认值必须给，否则已有的行没法满足 NOT NULL。
        """
        inspector = inspect(sync_conn)
        if "review_runs" not in inspector.get_table_names():
            return
        columns = {c["name"] for c in inspector.get_columns("review_runs")}
        if "status" not in columns:
            sync_conn.execute(
                text(
                    "ALTER TABLE review_runs "
                    "ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'completed'"
                )
            )

    async def stop(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session = None

    @staticmethod
    def _prepare_sqlite_dir(url: str) -> None:
        prefix = "sqlite+aiosqlite:///"
        if not url.startswith(prefix):
            return
        raw = url[len(prefix) :].split("?")[0]
        if not raw or raw.startswith(":memory:"):
            return
        Path(raw).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    def _sessions(self) -> async_sessionmaker[AsyncSession]:
        if self._session is None:
            raise RuntimeError("业务库未初始化")
        return self._session

    # ── 写入 ────────────────────────────────────────────────

    async def save(
        self,
        report: ReviewReport,
        *,
        diff: str,
        pr_title: str,
        use_llm: bool,
        rounds: int,
        duration_ms: int,
        models: dict[str, str] | None = None,
        error: str | None = None,
    ) -> str:
        run_id = uuid.uuid4().hex
        payload = report.model_dump(mode="json")
        stats = report.stats or {}
        raw = diff.encode("utf-8")
        row = ReviewRun(
            id=run_id,
            pr_title=(pr_title or "")[:MAX_TITLE],
            status="completed",
            verdict=report.verdict.value,
            use_llm=use_llm,
            rounds=rounds,
            issue_count=len(report.issues),
            p0=int(stats.get("p0", 0)),
            p1=int(stats.get("p1", 0)),
            p2=int(stats.get("p2", 0)),
            suggestion_count=len(report.suggestions),
            duration_ms=duration_ms,
            diff_sha256=hashlib.sha256(raw).hexdigest(),
            diff_bytes=len(raw),
            models=dict(models or {}),
            report=payload,
            diff_text=diff if self._config.store_diff else None,
            error=(error or None),
        )
        return await self._insert(row)

    async def save_aborted(
        self,
        *,
        status: str,
        diff: str,
        pr_title: str,
        use_llm: bool,
        rounds: int,
        duration_ms: int,
        models: dict[str, str] | None = None,
        error: str | None = None,
    ) -> str:
        """没跑完的审查也要留痕：没有结论，但确实跑过。

        status 区分三种没跑完的来由（cancelled 用户点的、abandoned 客户端断了、
        timeout 服务端放弃的），排查时一眼能看出是谁的问题。报告存空对象、
        verdict 存 NULL，不伪造一份 pass——存档里出现「已取消却写着放行」，
        比没有记录更坏。
        """
        raw = diff.encode("utf-8")
        row = ReviewRun(
            id=uuid.uuid4().hex,
            pr_title=(pr_title or "")[:MAX_TITLE],
            status=status,
            verdict=None,
            use_llm=use_llm,
            rounds=rounds,
            issue_count=0,
            p0=0,
            p1=0,
            p2=0,
            suggestion_count=0,
            duration_ms=duration_ms,
            diff_sha256=hashlib.sha256(raw).hexdigest(),
            diff_bytes=len(raw),
            models=dict(models or {}),
            report={},
            diff_text=diff if self._config.store_diff else None,
            error=(error or None),
        )
        return await self._insert(row)

    async def _insert(self, row: ReviewRun) -> str:
        async with self._sessions()() as session:
            session.add(row)
            await session.commit()
        return row.id

    # ── 读取 ────────────────────────────────────────────────

    async def list(self, limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
        """只取标量列：列表页不需要报告全文。"""
        stmt = (
            select(
                ReviewRun.id,
                ReviewRun.created_at,
                ReviewRun.pr_title,
                ReviewRun.status,
                ReviewRun.verdict,
                ReviewRun.issue_count,
                ReviewRun.p0,
                ReviewRun.p1,
                ReviewRun.p2,
                ReviewRun.suggestion_count,
                ReviewRun.duration_ms,
                ReviewRun.use_llm,
                ReviewRun.rounds,
            )
            .order_by(ReviewRun.created_at.desc(), ReviewRun.id.desc())
            .limit(limit)
            .offset(offset)
        )
        async with self._sessions()() as session:
            rows = (await session.execute(stmt)).all()
        return [
            {
                "id": r.id,
                "at": _iso(r.created_at),
                "pr_title": r.pr_title,
                "status": r.status,
                "verdict": r.verdict,
                "issues": r.issue_count,
                "p0": r.p0,
                "p1": r.p1,
                "p2": r.p2,
                "suggestions": r.suggestion_count,
                "duration_ms": r.duration_ms,
                "use_llm": r.use_llm,
                "rounds": r.rounds,
            }
            for r in rows
        ]

    async def get(self, run_id: str) -> dict[str, Any] | None:
        async with self._sessions()() as session:
            row = await session.get(ReviewRun, run_id)
        if row is None:
            return None
        return {
            "meta": {
                "id": row.id,
                "at": _iso(row.created_at),
                "pr_title": row.pr_title,
                "status": row.status,
                "verdict": row.verdict,
                "use_llm": row.use_llm,
                "rounds": row.rounds,
                "duration_ms": row.duration_ms,
                "diff_sha256": row.diff_sha256,
                "diff_bytes": row.diff_bytes,
                "models": row.models or {},
                "error": row.error,
            },
            # 取消的那次没有结论：返回 null 而不是 {}，让调用方一眼看出「这里没有报告」
            "report": row.report if row.status == "completed" else None,
            "diff": row.diff_text,
        }
