"""测试统一用临时 SQLite，不碰仓库目录，也不需要 MySQL。

Docker 部署用的是 MySQL；这里只验证同一套 ORM 与仓储逻辑。
"""

import os
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="diffguard-test-"))
os.environ["DIFFGUARD__DATABASE__URL"] = f"sqlite+aiosqlite:///{(_TMP / 'test.db').as_posix()}"


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "runs.db"
