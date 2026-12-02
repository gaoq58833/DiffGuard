"""误报记忆：把用户判定过的误报存进 LangGraph Store，下次同类命中不再报。

这是三层持久化里唯一「跨审查」的一层，别和另外两层混：

| 层 | 模块 | 存什么 | 生命周期 |
| --- | --- | --- | --- |
| 过程 | `checkpoint.py` | 每次审查的 state 快照，按 thread 隔离 | 一次审查 |
| 事实 | 本模块 | 这套代码里哪些告警是噪音 | 永久，除非手动撤销 |
| 结果 | `persistence.py` | 最终报告一行 | 一次审查 |

为什么用 Store 而不是自建表：namespace/key/value 的读写、建表、将来接向量索引
都是它已经解决的。表由 LangGraph 建（`store`），不自建字段，理由同 checkpoint。

定位是**附加能力**：Store 连不上就退化成「不过滤」，审查照常返回。
绝不能因为查不到误报记录，让用户连报告都拿不到。
"""

from __future__ import annotations

import hashlib
import logging
import time
from contextlib import AsyncExitStack
from typing import Any

from .checkpoint import normalize_dsn
from .config import StoreConfig
from .schemas import Issue
from .tools.diff import FileDiff

log = logging.getLogger("diffguard.falsepositive")

# 单命名空间。当前产品没有「仓库」维度（请求里只有 diff 与标题），
# 所以误报是全局生效的；将来加 repo 字段时改前缀即可。
FP_NAMESPACE = ("false_positive",)

# 一次最多拉多少条。误报是人工点出来的，正常量级是几十条；
# 上限只是防止有人刷到几十万条把内存打满。
MAX_ITEMS = 2000


def _normalize(text: str) -> str:
    """把一行代码压成稳定形态：空白折叠、去首尾。

    缩进变化、行尾空格、制表符换成空格，都不该让「同一条误报」失效。
    """
    return " ".join(text.split())


def fingerprint(
    rule_id: str,
    path: str,
    line_text: str | None = None,
    start_line: int | None = None,
) -> str:
    """一条误报的身份。

    有行内容时按「规则 + 文件 + 归一化代码」算：
    - 同一行代码在文件里挪了位置，仍然算同一个误报（重构不该让它复活）；
    - 代码改过就不再算——改动之后可能真的成了问题，必须重报。

    拿不到行内容（模型报在 hunk 之外，或存档里没留 diff）时退回
    「规则 + 文件 + 行号」。这个粒度更粗，只对「这一行」有效，
    但好过记不住。
    """
    if line_text is not None and line_text.strip():
        basis = f"{rule_id}\x00{path}\x00{_normalize(line_text)}"
    else:
        basis = f"{rule_id}\x00{path}\x00L{start_line or 0}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


def line_index(files: list[FileDiff] | None) -> dict[tuple[str, int], str]:
    """(文件, 新文件行号) -> 该行代码。

    指纹要用到「被报的那一行到底写了什么」，而 Issue 里只有行号；
    行内容在解析结果里，顺手建个索引，比每条 issue 再遍历一遍便宜。
    """
    index: dict[tuple[str, int], str] = {}
    for fd in files or []:
        for hunk in fd.hunks:
            for line in hunk.lines:
                if line.new_lineno is not None:
                    index[(fd.path, line.new_lineno)] = line.text
    return index


def split_muted(
    issues: list[Issue],
    index: dict[tuple[str, int], str],
    known: set[str],
) -> tuple[list[Issue], list[Issue]]:
    """按已记录的指纹把 issue 分成（保留, 被抑制）。

    纯函数：不碰存储，便于直接断言。known 为空时原样返回，
    调用方不必先判断「有没有误报记录」。
    """
    if not known:
        return list(issues), []
    kept: list[Issue] = []
    muted: list[Issue] = []
    for issue in issues:
        key = fingerprint(
            issue.rule_id,
            issue.file,
            index.get((issue.file, issue.start_line)),
            issue.start_line,
        )
        (muted if key in known else kept).append(issue)
    return kept, muted


class FalsePositiveStore:
    """持有 Store 与指纹快照；start/stop 与 Archive、CheckpointBackend 同构。"""

    def __init__(self, config: StoreConfig, *, fallback_url: str = "") -> None:
        self._config = config
        self._fallback_url = fallback_url
        self._stack: AsyncExitStack | None = None
        self._store: Any = None
        self.error: str | None = None
        # 指纹快照：一次审查只读一次库，几十条 issue 逐条查是最坏的写法
        self._cache: set[str] = set()
        self._cached_at = 0.0

    @property
    def enabled(self) -> bool:
        return self._store is not None

    def _dsn(self) -> str:
        return normalize_dsn(self._config.url or self._fallback_url)

    async def start(self) -> None:
        """建池、建表。失败只记录，不抛——误报记忆不该挡住启动。"""
        dsn = self._dsn()
        if not dsn:
            return
        try:
            from langgraph.store.postgres.aio import AsyncPostgresStore

            stack = AsyncExitStack()
            store = await stack.enter_async_context(
                AsyncPostgresStore.from_conn_string(
                    dsn,
                    pool_config={
                        "min_size": 1,
                        "max_size": max(1, self._config.pool_size),
                    },
                )
            )
            if self._config.auto_setup:
                # 幂等：表已在就跳过，缺列会补
                await store.setup()
            self._stack, self._store = stack, store
            log.info("误报记忆已启用（PostgreSQL store）")
        except Exception as exc:  # 外部依赖边界，降级而不是让服务起不来
            self.error = f"{type(exc).__name__}: {exc}"
            await self.stop()
            log.warning("误报记忆不可用，本次进程不做过往误报过滤：%s", self.error)

    async def stop(self) -> None:
        self._store = None
        self._cache.clear()
        self._cached_at = 0.0
        if self._stack is not None:
            stack, self._stack = self._stack, None
            try:
                await stack.aclose()
            except Exception as exc:  # 关连接失败不影响退出
                log.warning("关闭误报记忆连接失败：%s: %s", type(exc).__name__, exc)

    async def snapshot(self, *, force: bool = False) -> set[str]:
        """全部误报指纹。

        带 TTL 的进程内缓存：误报是人工低频操作，30 秒的延迟不值得为它
        每次审查都打一次库。读失败等同于「没有记录」，不抛。
        """
        if not self.enabled:
            return set()
        ttl = max(0.0, float(self._config.cache_ttl_seconds))
        now = time.monotonic()
        if not force and self._cached_at and (now - self._cached_at) < ttl:
            return set(self._cache)
        try:
            items = await self._store.asearch(FP_NAMESPACE, limit=MAX_ITEMS)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            log.warning("读取误报记忆失败，本次审查不过滤：%s", self.error)
            return set()
        self._cache = {item.key for item in items if getattr(item, "key", None)}
        self._cached_at = now
        return set(self._cache)

    async def record(
        self,
        *,
        rule_id: str,
        path: str,
        line_text: str | None,
        start_line: int | None,
        message: str = "",
        note: str = "",
    ) -> str:
        """写入一条误报，返回它的指纹（即 Store 的 key）。

        同一指纹重复标记只更新内容，不产生第二条：key 相同就是同一个误报。
        """
        if not self.enabled:
            raise RuntimeError("误报记忆未启用")
        key = fingerprint(rule_id, path, line_text, start_line)
        value = {
            "rule_id": rule_id,
            "file": path,
            "line_text": (line_text or "")[:400],
            "start_line": start_line or 0,
            "message": (message or "")[:400],
            "note": (note or "")[:200],
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        await self._store.aput(FP_NAMESPACE, key, value)
        # 只有缓存已经建立时才补进去；否则会造出一个「只含这一条」的假快照
        if self._cached_at:
            self._cache.add(key)
        return key

    async def forget(self, key: str) -> bool:
        """撤销一条误报。返回 False 表示本来就没有。"""
        if not self.enabled:
            return False
        before = await self._store.aget(FP_NAMESPACE, key)
        if before is None:
            return False
        await self._store.adelete(FP_NAMESPACE, key)
        self._cache.discard(key)
        return True

    async def items(self, limit: int = MAX_ITEMS) -> list[dict]:
        """列出已记录的误报，新的在前。用于管理页与排查。"""
        if not self.enabled:
            return []
        found = await self._store.asearch(
            FP_NAMESPACE, limit=max(1, min(limit, MAX_ITEMS))
        )
        rows = [
            {
                "key": item.key,
                **(item.value or {}),
            }
            for item in found
        ]
        rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        return rows
