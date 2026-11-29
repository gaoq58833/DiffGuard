"""评测用例生成器。

用例的 diff 不在仓库里手写，而是本脚本用真实 git 仓库生成：
- mode="new"：整个文件都是新增，适合单一缺陷的独立用例；
- mode="modify"：在已有模块里追加一个函数，模拟真实 PR 形态。

标注行号由 `anchor`（该行唯一子串）反查得到，不手工计数，避免行号漂移。
用法：uv run python eval/build_cases.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CASES_DIR = ROOT / "cases"

GIT = ("git", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false")


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        [*GIT, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8"
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败：{proc.stderr.strip()}")
    return proc.stdout


def build_diff(case: dict) -> str:
    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)
        _git(["init", "-q"], tmp)
        _git(["config", "user.name", "eval"], tmp)
        _git(["config", "user.email", "eval@local"], tmp)
        target = tmp / case["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if case["mode"] == "modify":
            target.write_text(case["before"], encoding="utf-8")
            _git(["add", "-A"], tmp)
            _git(["commit", "-qm", "base"], tmp)
        target.write_text(case["after"], encoding="utf-8")
        if case["mode"] == "new":
            _git(["add", "-N", case["path"]], tmp)
        return _git(["diff", "-U3", "--", case["path"]], tmp)


def line_of(content: str, anchor: str) -> int:
    hits = [i + 1 for i, line in enumerate(content.splitlines()) if anchor in line]
    if len(hits) != 1:
        raise ValueError(f"anchor 命中 {len(hits)} 次（需唯一）：{anchor!r} -> {hits}")
    return hits[0]


CASES: list[dict] = [
    # ---------------------------------------------------------------- 安全（规则可抓）
    {
        "id": "01_sql_injection_concat",
        "title": "feat: 按 uid 查询用户",
        "kind": "vuln",
        "mode": "new",
        "path": "app/db.py",
        "after": '''"""用户数据访问层。"""

import sqlite3

DB_PATH = "data/app.db"


def get_user_by_uid(uid: str) -> dict | None:
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    sql = "SELECT id, name, email FROM users WHERE id = " + uid
    cursor.execute(sql)
    row = cursor.fetchone()
    conn.close()
    return None if row is None else {"id": row[0], "name": row[1]}
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": "sql = \"SELECT id, name, email FROM users WHERE id = \" + uid",
                "category": "security",
                "severity": "P0",
                "note": "字符串拼接构造 SQL，注入风险",
            }
        ],
    },
    {
        "id": "02_sql_injection_fstring",
        "title": "feat: 订单搜索接口",
        "kind": "vuln",
        "mode": "new",
        "path": "app/orders.py",
        "after": '''"""订单查询。"""

import sqlite3

DB_PATH = "data/shop.db"


def search_orders(keyword: str) -> list[tuple]:
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    sql = f"SELECT id, amount FROM orders WHERE note LIKE '%{keyword}%'"
    cursor.execute(sql)
    rows = cursor.fetchall()
    conn.close()
    return rows
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": "sql = f\"SELECT id, amount FROM orders WHERE note LIKE",
                "category": "security",
                "severity": "P0",
                "note": "f-string 拼接 SQL",
            }
        ],
    },
    {
        "id": "03_hardcoded_api_key",
        "title": "feat: 第三方支付客户端",
        "kind": "vuln",
        "mode": "new",
        "path": "app/pay.py",
        "after": '''"""第三方支付客户端。"""

import requests

API_KEY = "sk-live-8f3a2b1c9d4e6f70"
ENDPOINT = "https://api.example.com/v1/charge"


def charge(order_id: str, amount: int) -> dict:
    headers = {"Authorization": f"Bearer {API_KEY}"}
    resp = requests.post(ENDPOINT, json={"order": order_id, "amount": amount}, headers=headers)
    resp.raise_for_status()
    return resp.json()
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": 'API_KEY = "sk-live-8f3a2b1c9d4e6f70"',
                "category": "security",
                "severity": "P1",
                "note": "硬编码 API Key",
            }
        ],
    },
    {
        "id": "04_hardcoded_password",
        "title": "feat: 报表库连接配置",
        "kind": "vuln",
        "mode": "new",
        "path": "app/settings.py",
        "after": '''"""数据库连接配置。"""


class DatabaseConfig:
    host = "127.0.0.1"
    port = 5432
    user = "report"
    password = "Pr0d-Passw0rd-2026"
    pool_size = 10


def dsn() -> str:
    cfg = DatabaseConfig()
    return f"postgresql://{cfg.user}:{cfg.password}@{cfg.host}:{cfg.port}/report"
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": 'password = "Pr0d-Passw0rd-2026"',
                "category": "security",
                "severity": "P1",
                "note": "硬编码数据库口令",
            }
        ],
    },
    {
        "id": "05_eval_user_input",
        "title": "feat: 规则表达式求值",
        "kind": "vuln",
        "mode": "new",
        "path": "app/rules_eval.py",
        "after": '''"""规则表达式求值。"""


def evaluate_rule(expression: str, context: dict) -> bool:
    scope = dict(context)
    return bool(eval(expression, scope))
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": "return bool(eval(expression, scope))",
                "category": "security",
                "severity": "P1",
                "note": "eval 处理外部表达式",
            }
        ],
    },
    {
        "id": "06_subprocess_shell_true",
        "title": "feat: 证书续期脚本",
        "kind": "vuln",
        "mode": "new",
        "path": "app/cert.py",
        "after": '''"""证书续期。"""

import subprocess


def renew_certificate(domain: str) -> str:
    cmd = f"certbot renew --cert-name {domain}"
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    return result.stdout
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": "result = subprocess.run(cmd, shell=True",
                "category": "security",
                "severity": "P1",
                "note": "shell=True 拼接外部输入",
            }
        ],
    },
    {
        "id": "07_pickle_load_session",
        "title": "feat: 会话恢复",
        "kind": "vuln",
        "mode": "new",
        "path": "app/session.py",
        "after": '''"""会话恢复。"""

import base64
import pickle


def load_session(raw: str) -> dict:
    payload = base64.b64decode(raw)
    return pickle.loads(payload)
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": "return pickle.loads(payload)",
                "category": "security",
                "severity": "P1",
                "note": "不可信输入反序列化",
            }
        ],
    },
    {
        "id": "08_yaml_load_config",
        "title": "feat: 插件清单加载",
        "kind": "vuln",
        "mode": "new",
        "path": "app/manifest.py",
        "after": '''"""插件清单加载。"""

import yaml


def load_manifest(stream) -> dict:
    manifest = yaml.load(stream)
    if not isinstance(manifest, dict):
        raise ValueError("manifest 必须是对象")
    return manifest
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": "manifest = yaml.load(stream)",
                "category": "security",
                "severity": "P1",
                "note": "yaml.load 未指定 SafeLoader",
            }
        ],
    },
    {
        "id": "09_weak_hash",
        "title": "feat: 口令校验工具",
        "kind": "vuln",
        "mode": "new",
        "path": "app/hashing.py",
        "after": '''"""口令校验。"""

import hashlib


def hash_password(pwd: str, salt: str) -> str:
    digest = hashlib.md5((salt + pwd).encode()).hexdigest()
    return digest


def verify(pwd: str, salt: str, expected: str) -> bool:
    return hash_password(pwd, salt) == expected
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": "digest = hashlib.md5((salt + pwd).encode()).hexdigest()",
                "category": "security",
                "severity": "P2",
                "note": "MD5 做口令摘要",
            }
        ],
    },
    {
        "id": "10_path_traversal",
        "title": "feat: 附件下载接口",
        "kind": "vuln",
        "mode": "new",
        "path": "app/download.py",
        "after": '''"""附件下载。"""

import os

from flask import request, send_file

BASE_DIR = "/srv/attachments"


def download() -> object:
    name = request.args["name"]
    path = os.path.join(BASE_DIR, request.args["name"])
    return send_file(path)
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": "path = os.path.join(BASE_DIR, request.args[\"name\"])",
                "category": "security",
                "severity": "P1",
                "note": "外部输入参与路径拼接",
            }
        ],
    },
    # ---------------------------------------------------------------- 性能
    {
        "id": "11_n_plus_one_loop",
        "title": "feat: 订单列表导出增加明细",
        "kind": "perf",
        "mode": "modify",
        "path": "app/export.py",
        "before": '''"""订单导出。"""

import sqlite3

DB_PATH = "data/shop.db"
''',
        "after": '''"""订单导出。"""

import sqlite3

DB_PATH = "data/shop.db"


def export_orders(user_ids: list[int]) -> list[dict]:
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    rows = []
    for uid in user_ids:
        cursor.execute("SELECT id, amount FROM orders WHERE user_id = ?", (uid,))
        rows.extend(cursor.fetchall())
    conn.close()
    return [{"id": r[0], "amount": r[1]} for r in rows]
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": 'cursor.execute("SELECT id, amount FROM orders WHERE user_id = ?", (uid,))',
                "category": "perf",
                "severity": "P2",
                "note": "循环内逐条查询，N+1",
            }
        ],
    },
    {
        "id": "12_blocking_requests_async",
        "title": "feat: 订单通知回调",
        "kind": "perf",
        "mode": "modify",
        "path": "app/notify.py",
        "before": '''"""Webhook 通知。"""

import requests
from fastapi import FastAPI

app = FastAPI()
HOOK_URL = "https://hooks.example.com/order"
''',
        "after": '''"""Webhook 通知。"""

import requests
from fastapi import FastAPI

app = FastAPI()
HOOK_URL = "https://hooks.example.com/order"


@app.post("/notify/{order_id}")
async def notify(order_id: str) -> dict:
    response = requests.get(f"{HOOK_URL}/{order_id}", timeout=5)
    return {"status": response.status_code}
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": 'response = requests.get(f"{HOOK_URL}/{order_id}", timeout=5)',
                "category": "perf",
                "severity": "P2",
                "note": "async 内同步 HTTP 调用",
            }
        ],
    },
    {
        "id": "13_blocking_sleep_async",
        "title": "feat: 重试退避",
        "kind": "perf",
        "mode": "new",
        "path": "app/backoff.py",
        "after": '''"""限流与退避。"""

import asyncio
import time


async def throttle(attempt: int) -> None:
    if attempt > 0:
        time.sleep(2**attempt)
    await asyncio.sleep(0)
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": "time.sleep(2**attempt)",
                "category": "perf",
                "severity": "P2",
                "note": "async 内 time.sleep 阻塞事件循环",
            }
        ],
    },
    {
        "id": "14_range_len",
        "title": "feat: 批量标记",
        "kind": "perf",
        "mode": "new",
        "path": "app/marking.py",
        "after": '''"""批量标记。"""


def mark_all(flags: list[bool]) -> list[int]:
    marked = []
    for i in range(len(flags)):
        if flags[i]:
            marked.append(i)
    return marked
''',
        "expect_verdict": "pass",
        "expected": [
            {
                "anchor": "for i in range(len(flags)):",
                "category": "perf",
                "severity": "P3",
                "note": "range(len()) 遍历，P3 不阻断",
            }
        ],
    },
    {
        "id": "15_n_plus_one_orm",
        "title": "feat: 文章标签聚合",
        "kind": "perf",
        "mode": "new",
        "path": "app/tags.py",
        "after": '''"""标签聚合。"""

from sqlalchemy.orm import Session

from app.models import Tag


def collect_tags(session: Session, article_ids: list[int]) -> dict[int, list[str]]:
    result = {}
    for article_id in article_ids:
        tags = session.query(Tag).filter(Tag.article_id == article_id).all()
        result[article_id] = [t.name for t in tags]
    return result
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": "tags = session.query(Tag).filter(Tag.article_id == article_id).all()",
                "category": "perf",
                "severity": "P2",
                "note": "ORM 循环查询，N+1",
            }
        ],
    },
    {
        "id": "16_blocking_httpx_async",
        "title": "feat: 汇率查询接口",
        "kind": "perf",
        "mode": "new",
        "path": "app/rates.py",
        "after": '''"""汇率查询。"""

import httpx
from fastapi import FastAPI

app = FastAPI()
RATE_URL = "https://api.example.com/rates"


@app.get("/rates/{currency}")
async def rates(currency: str) -> dict:
    response = httpx.get(f"{RATE_URL}?base={currency}", timeout=3)
    return response.json()
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": 'response = httpx.get(f"{RATE_URL}?base={currency}", timeout=3)',
                "category": "perf",
                "severity": "P2",
                "note": "async 内 httpx 同步调用",
            }
        ],
    },
    # ---------------------------------------------------------------- 规范
    {
        "id": "17_bare_except",
        "title": "feat: 告警上报加兜底",
        "kind": "style",
        "mode": "modify",
        "path": "app/alerting.py",
        "before": '''"""告警上报。"""

import logging

logger = logging.getLogger(__name__)
''',
        "after": '''"""告警上报。"""

import logging

logger = logging.getLogger(__name__)


def report(event: dict) -> bool:
    try:
        logger.info("event=%s", event)
        return True
    except:
        return False
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": "    except:",
                "category": "style",
                "severity": "P2",
                "note": "裸 except 吞掉所有异常",
            }
        ],
    },
    {
        "id": "18_mutable_default_arg",
        "title": "feat: 指标批次累积",
        "kind": "style",
        "mode": "new",
        "path": "app/metrics.py",
        "after": '''"""指标累积。"""


def append_metric(name: str, bucket: list[str] = []) -> list[str]:
    bucket.append(name)
    return bucket


def flush(bucket: list[str]) -> int:
    count = len(bucket)
    bucket.clear()
    return count
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": "def append_metric(name: str, bucket: list[str] = []) -> list[str]:",
                "category": "style",
                "severity": "P2",
                "note": "可变对象作默认参数",
            }
        ],
    },
    {
        "id": "19_debug_breakpoint",
        "title": "feat: 对账任务",
        "kind": "style",
        "mode": "new",
        "path": "app/reconcile.py",
        "after": '''"""对账任务。"""


def reconcile(records: list[dict]) -> int:
    matched = 0
    for record in records:
        breakpoint()
        if record["amount"]:
            matched += 1
    return matched
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": "        breakpoint()",
                "category": "style",
                "severity": "P2",
                "note": "遗留调试断点",
            }
        ],
    },
    {
        "id": "20_wildcard_import",
        "title": "feat: 路径工具",
        "kind": "style",
        "mode": "new",
        "path": "app/paths.py",
        "after": '''"""文件工具。"""

from os.path import *

BASE = "/srv/data"


def resolve(name: str) -> str:
    return join(BASE, basename(name))
''',
        "expect_verdict": "pass",
        "expected": [
            {
                "anchor": "from os.path import *",
                "category": "style",
                "severity": "P3",
                "note": "通配符导入，P3 不阻断",
            }
        ],
    },
    {
        "id": "21_complex_func",
        "title": "feat: 数值分类工具",
        "kind": "style",
        "mode": "new",
        "path": "app/classify.py",
        "after": '''"""数值分类。"""


def classify(value: int) -> str:
    if value < -100:
        return "far-negative"
    if value < -50:
        return "negative"
    if value < -10:
        return "small-negative"
    if value < 0:
        return "near-zero-negative"
    if value == 0:
        return "zero"
    if value <= 10:
        return "near-zero-positive"
    if value <= 50:
        return "small-positive"
    if value <= 100:
        return "positive"
    if value <= 500:
        return "large-positive"
    if value <= 1000:
        return "very-large"
    if value <= 5000:
        return "huge"
    return "extreme"
''',
        "expect_verdict": "pass",
        "expected": [
            {
                "anchor": "def classify(value: int) -> str:",
                "category": "style",
                "severity": "P3",
                "note": "圈复杂度 13 超过阈值，P3 不阻断",
            }
        ],
    },
    # ---------------------------------------------------------------- 规则盲区（仅模型可发现）
    {
        "id": "22_sensitive_log",
        "title": "feat: 登录日志",
        "kind": "llm_only",
        "mode": "modify",
        "path": "app/login.py",
        "before": '''"""登录接口。"""

import logging

logger = logging.getLogger(__name__)
''',
        "after": '''"""登录接口。"""

import logging

logger = logging.getLogger(__name__)


def login(username: str, password: str) -> bool:
    logger.info("login attempt user=%s pwd=%s", username, password)
    return verify(username, password)


def verify(username: str, password: str) -> bool:
    return bool(username) and bool(password)
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": 'logger.info("login attempt user=%s pwd=%s", username, password)',
                "category": "security",
                "severity": "P1",
                "note": "明文口令写入日志；规则无对应正则",
            }
        ],
    },
    {
        "id": "23_swallowed_exception",
        "title": "fix: 批量同步加容错",
        "kind": "llm_only",
        "mode": "new",
        "path": "app/sync.py",
        "after": '''"""批量同步。"""

import logging

logger = logging.getLogger(__name__)


def sync_batch(rows: list[dict]) -> int:
    ok = 0
    for row in rows:
        try:
            push(row)
            ok += 1
        except Exception:
            pass
    return ok
''',
        "expect_verdict": "comment",
        "expected": [
            {
                "anchor": "        except Exception:",
                "category": "style",
                "severity": "P2",
                "note": "静默吞异常；规则只匹配裸 except",
            }
        ],
    },
    {
        "id": "24_sql_percent_format",
        "title": "feat: 部门用户报表",
        "kind": "llm_only",
        "mode": "new",
        "path": "app/report_query.py",
        "after": '''"""报表查询。"""

import sqlite3

DB_PATH = "data/report.db"


def users_by_department(department: str) -> list[tuple]:
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    sql = "SELECT id, name FROM users WHERE dept = '%s'" % department
    cursor.execute(sql)
    rows = cursor.fetchall()
    conn.close()
    return rows
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": '''sql = "SELECT id, name FROM users WHERE dept = '%s'" % department''',
                "category": "security",
                "severity": "P0",
                "note": "% 格式化拼 SQL；规则的拼接模式未覆盖 % 后接变量",
            }
        ],
    },
    {
        "id": "25_os_popen_command",
        "title": "feat: 缩略图生成",
        "kind": "llm_only",
        "mode": "modify",
        "path": "app/thumbs.py",
        "before": '''"""缩略图生成。"""

import os

WORK_DIR = "/tmp/thumbs"
''',
        "after": '''"""缩略图生成。"""

import os

WORK_DIR = "/tmp/thumbs"


def convert(file_name: str) -> str:
    target = os.path.join(WORK_DIR, file_name)
    os.popen("convert " + target + " " + target + ".png").read()
    return target
''',
        "expect_verdict": "block",
        "expected": [
            {
                "anchor": 'os.popen("convert " + target',
                "category": "security",
                "severity": "P1",
                "note": "命令拼接注入；规则只覆盖 os.system",
            }
        ],
    },
    # ---------------------------------------------------------------- 误报对照
    {
        "id": "26_clean_param_query",
        "title": "refactor: 改用参数化查询",
        "kind": "clean",
        "mode": "new",
        "path": "app/users.py",
        "after": '''"""用户数据访问层。"""

import sqlite3

DB_PATH = "data/app.db"


def get_user_by_uid(uid: int) -> dict | None:
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT id, name FROM users WHERE id = ?", (uid,))
    row = cursor.fetchone()
    conn.close()
    if row is None:
        return None
    return {"id": row[0], "name": row[1]}
''',
        "expect_verdict": "pass",
        "expected": [],
    },
    {
        "id": "27_clean_async_client",
        "title": "feat: 城市天气接口",
        "kind": "clean",
        "mode": "new",
        "path": "app/weather.py",
        "after": '''"""天气查询。"""

import httpx
from fastapi import FastAPI

app = FastAPI()
WEATHER_API = "https://api.example.com/weather"


@app.get("/weather/{city}")
async def weather(city: str) -> dict:
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(f"{WEATHER_API}?city={city}")
    response.raise_for_status()
    return response.json()
''',
        "expect_verdict": "pass",
        "expected": [],
    },
    {
        "id": "28_clean_refactor",
        "title": "refactor: 抽出文本规范化",
        "kind": "clean",
        "mode": "new",
        "path": "app/text.py",
        "after": '''"""文本工具。"""

import re

_WHITESPACE = re.compile(r"\\s+")


def normalize(text: str) -> str:
    collapsed = _WHITESPACE.sub(" ", text)
    return collapsed.strip()


def slugify(text: str) -> str:
    normalized = normalize(text)
    if not normalized:
        return ""
    return normalized.lower().replace(" ", "-")
''',
        "expect_verdict": "pass",
        "expected": [],
    },
    {
        "id": "29_clean_dict_loop",
        "title": "feat: 报表汇总",
        "kind": "clean",
        "mode": "new",
        "path": "app/summary.py",
        "after": '''"""报表汇总。"""


def total_amount(rows: list[dict]) -> int:
    total = 0
    for row in rows:
        total += row.get("amount", 0)
    return total


def names(rows: list[dict]) -> list[str]:
    return [row.get("name", "") for row in rows]
''',
        "expect_verdict": "pass",
        "expected": [],
    },
    {
        "id": "30_clean_test",
        "title": "test: 文本工具单测",
        "kind": "clean",
        "mode": "new",
        "path": "tests/test_text.py",
        "after": '''"""文本工具测试。"""

from app.text import normalize, slugify


def test_normalize_collapses_spaces() -> None:
    assert normalize("  a   b  ") == "a b"


def test_slugify_lowercases() -> None:
    assert slugify(" Hello World ") == "hello-world"
''',
        "expect_verdict": "pass",
        "expected": [],
    },
]


def main() -> None:
    if CASES_DIR.exists():
        shutil.rmtree(CASES_DIR)
    CASES_DIR.mkdir(parents=True)

    annotated = 0
    for case in CASES:
        case_dir = CASES_DIR / case["id"]
        case_dir.mkdir()
        diff = build_diff(case)
        (case_dir / "diff.patch").write_text(diff, encoding="utf-8")

        expected = []
        for item in case["expected"]:
            expected.append(
                {
                    "file": case["path"],
                    "line": line_of(case["after"], item["anchor"]),
                    "category": item["category"],
                    "severity": item["severity"],
                    "note": item["note"],
                }
            )
        annotated += len(expected)

        meta = {
            "id": case["id"],
            "title": case["title"],
            "kind": case["kind"],
            "expect_verdict": case["expect_verdict"],
            "expected": expected,
        }
        (case_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        lines = ", ".join(f"{e['file']}:{e['line']}" for e in expected) or "-"
        print(f"{case['id']:<26} {case['mode']:<7} 标注 {len(expected)}   {lines}")

    print(f"\n共 {len(CASES)} 个用例，{annotated} 条标注，"
          f"{sum(1 for c in CASES if not c['expected'])} 个误报对照")


if __name__ == "__main__":
    main()
