"""运行参数集中管理。

优先级：环境变量 > config/models.yaml > 代码默认值。
环境变量命名规则：DIFFGUARD__<SECTION>__<FIELD>，例如
  DIFFGUARD__MODELS__STYLE__NAME=qwen3.8-flash
  DIFFGUARD__BUDGET__PER_AGENT_CONTEXT_TOKENS=6000
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "models.yaml"


class ModelConfig(BaseModel):
    name: str
    temperature: float = 0.0
    max_tokens: int = 2048
    timeout_seconds: int = 60
    # 思考型模型在 function_calling 模式下可能把预算耗在思考上、最终不发起 tool call。
    # 关闭后 plus 的空响应率从"间歇失败"降到 0，延迟也降一半以上。
    enable_thinking: bool = True


class ProviderConfig(BaseModel):
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    api_key_env: str = "DASHSCOPE_API_KEY"

    @property
    def api_key(self) -> str | None:
        return os.getenv(self.api_key_env) or None


class BudgetConfig(BaseModel):
    per_agent_context_tokens: int = 8000
    task_timeout_seconds: int = 300


class ServiceConfig(BaseModel):
    max_concurrent_reviews: int = 4
    # 单次审查的墙钟上限。超过就取消图并回 504，不让一个卡住的模型调用
    # 无限期占着并发槽。前端用同一个数（带缓冲）决定自己等多久。
    review_timeout_seconds: float = Field(default=300.0, gt=0)
    # 客户端断开的探测间隔。关标签页、断网、代理掉线时，服务端不会收到任何
    # 通知；只能定期看一眼连接还在不在，否则图会继续跑完并且白烧 token。
    disconnect_poll_seconds: float = Field(default=2.0, gt=0)


class StoreConfig(BaseModel):
    """LangGraph 长期记忆（Store），落 PostgreSQL。

    与 checkpoint 的区别不是「存哪」而是「存什么」：
      checkpoint  按 thread 存过程，一次审查一条线，跑完就不再变；
      store       不分 thread，存跨审查的事实（例如判定过的误报），
                  下一次审查要读它。

    表由 LangGraph 建（`store`），不自建字段。url 为空时沿用 checkpoint.url
    —— 同一个库、同一个连接串，只是两套表，没必要让部署方配两遍。
    """

    url: str = ""
    auto_setup: bool = True
    pool_size: int = 3
    connect_timeout_seconds: int = 10
    # 指纹快照的进程内缓存秒数。填 0 表示每次审查都重新读库。
    cache_ttl_seconds: float = 30.0


class RuleConfig(BaseModel):
    complexity_threshold: int = 10
    target_line_only: bool = True
    # 构建产物与锁文件不参与规则初筛：压缩过的 bundle 里到处是 SQL、
    # eval、path.join 这类字面量，逐条报出来只会制造误报。
    skip_paths: list[str] = Field(
        default_factory=lambda: [
            "*.min.js",
            "*.min.css",
            "*.map",
            "*-lock.json",
            "*.lock",
            "*/dist/*",
            "*/build/*",
            "*/node_modules/*",
            "*/vendor/*",
            "*/coverage/*",
        ]
    )
    # 单行超过这个长度就当作生成/压缩代码，整个文件跳过。
    # 手写源码极少有 500 字符的行，压缩产物的单行可达数万字符。
    max_line_chars: int = 500


class DatabaseConfig(BaseModel):
    """业务库。默认走本地 SQLite，零配置能跑；Docker 部署时换成 MySQL。

    URL 用 SQLAlchemy 异步方言：
      MySQL      mysql+aiomysql://user:pass@host:3306/diffguard?charset=utf8mb4
      SQLite     sqlite+aiosqlite:///./data/diffguard.db
    置空字符串表示不落库，接口层会自动跳过存档（审查本身照常返回）。
    """

    url: str = "sqlite+aiosqlite:///./data/diffguard.db"
    echo: bool = False
    pool_size: int = 5
    max_overflow: int = 10
    pool_recycle_seconds: int = 1800
    # 启动时建表。单机够用；多副本或需要回滚时应改用迁移工具。
    auto_create: bool = True
    # 是否把 diff 原文一起存下来。关掉只存结论与统计，历史里就看不了代码。
    store_diff: bool = True


class CheckpointConfig(BaseModel):
    """图执行的检查点（过程），落 PostgreSQL。

    和 database 是两套东西，别混：
      database   存「结果」——最终报告，表由 persistence.py 定义；
      checkpoint 存「过程」——每个节点跑完的完整 state，表由 LangGraph 自带
                 schema 建（checkpoints / checkpoint_blobs / checkpoint_writes）。

    url 置空即关闭。要用 libpq 连接串（postgresql://user:pass@host:5432/db），
    不是 SQLAlchemy 的方言串；写了 +asyncpg / +psycopg 也会被剥掉。
    """

    url: str = ""
    # 启动时执行 saver.setup() 建表。已有表时会跳过（幂等）。
    auto_setup: bool = True
    pool_size: int = 5
    # 连不上时的等待上限，避免库没起来时拖住应用启动
    connect_timeout_seconds: int = 10


class VerdictConfig(BaseModel):
    p1_block_threshold: int = 1  # P1 达到该数量才阻断；P0 始终一条即阻断


class Settings(BaseModel):
    provider: ProviderConfig = Field(default_factory=ProviderConfig)
    models: dict[str, ModelConfig]
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    service: ServiceConfig = Field(default_factory=ServiceConfig)
    rules: RuleConfig = Field(default_factory=RuleConfig)
    verdict: VerdictConfig = Field(default_factory=VerdictConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    checkpoint: CheckpointConfig = Field(default_factory=CheckpointConfig)
    store: StoreConfig = Field(default_factory=StoreConfig)

    def model(self, agent: str) -> ModelConfig:
        return self.models[agent]


_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+)$")
_YAML_WORDS = {"true", "false", "yes", "no", "on", "off", "null", "~"}


def _coerce(value: str) -> Any:
    """把环境变量转成合适的类型。

    不能直接交给 yaml.safe_load：DSN 里的 `#`（口令含井号）会被当成注释截断，
    `user:pass@host` 也可能被解析成 dict。所以只对明确的布尔/数字/结构化字面量
    做类型转换，其余一律按原样字符串保留。
    """
    text = value.strip()
    if not text:
        return ""  # 空串是"显式关闭"的写法
    lowered = text.lower()
    if lowered in _YAML_WORDS:
        return yaml.safe_load(lowered)
    if text[0] in "[{":
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError:
            return value
    if _INT_RE.match(text):
        return int(text)
    if _FLOAT_RE.match(text):
        return float(text)
    return value


def _env_overrides() -> dict[str, Any]:
    """把 DIFFGUARD__A__B=value 形式的变量折叠成嵌套 dict。"""
    out: dict[str, Any] = {}
    prefix = "DIFFGUARD__"
    for key, value in os.environ.items():
        if not key.startswith(prefix):
            continue
        path = [p.lower() for p in key[len(prefix) :].split("__") if p]
        if len(path) < 2:
            continue
        cursor = out
        for part in path[:-1]:
            cursor = cursor.setdefault(part, {})
            if not isinstance(cursor, dict):
                break
        else:
            cursor[path[-1]] = _coerce(value)
    return out


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def load_settings(path: str | Path | None = None) -> Settings:
    load_dotenv()
    config_path = Path(path or os.getenv("DIFFGUARD_CONFIG") or DEFAULT_CONFIG_PATH)
    raw: dict[str, Any] = {}
    if config_path.exists():
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    raw = _deep_merge(raw, _env_overrides())
    return Settings.model_validate(raw)
