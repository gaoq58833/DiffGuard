import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diffguard.app import app
from diffguard.config import DatabaseConfig
from diffguard.persistence import ReviewArchive
from diffguard.schemas import Issue, ReviewReport, Severity, Verdict

PATCH = (Path(__file__).parent / "fixtures" / "sample.patch").read_text(encoding="utf-8")


def _report(verdict: Verdict = Verdict.BLOCK, issues: int = 2) -> ReviewReport:
    items = [
        Issue(
            rule_id=f"SEC_TEST_{i}",
            category="security",
            severity=Severity.P0 if i == 0 else Severity.P2,
            file="app/db.py",
            start_line=4 + i,
            message="以字符串拼接构造 SQL。",
            suggestion="改用参数化查询。",
            source="rule",
            evidence='cursor.execute(f"select * from t where id={uid}")',
        )
        for i in range(issues)
    ]
    return ReviewReport(
        verdict=verdict,
        issues=items,
        suggestions=[],
        stats={"p0": 1, "p1": 0, "p2": issues - 1, "final_issues": issues, "steps": 7},
        summary="规则命中 2 条。",
        summary_source="fallback",
    )


def _archive(tmp_path, name: str = "runs.db", **kwargs) -> ReviewArchive:
    return ReviewArchive(
        DatabaseConfig(url=f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}", **kwargs)
    )


def test_archive_roundtrip(tmp_path):
    async def main():
        archive = _archive(tmp_path)
        await archive.start()
        try:
            run_id = await archive.save(
                _report(),
                diff=PATCH,
                pr_title="feat: 按 uid 查询用户",
                use_llm=False,
                rounds=1,
                duration_ms=42,
                models={"security": "qwen-plus"},
            )
            assert len(run_id) == 32

            record = await archive.get(run_id)
            assert record is not None
            assert record["meta"]["pr_title"] == "feat: 按 uid 查询用户"
            assert record["meta"]["verdict"] == "block"
            assert record["meta"]["models"] == {"security": "qwen-plus"}
            assert record["meta"]["diff_sha256"]
            assert record["report"]["issues"][0]["rule_id"] == "SEC_TEST_0"
            assert record["diff"] == PATCH

            listed = await archive.list()
            assert listed[0]["id"] == run_id
            assert listed[0]["issues"] == 2
            assert listed[0]["p0"] == 1
            assert listed[0]["at"].endswith("Z")
            # 列表不带报告全文
            assert "report" not in listed[0]
        finally:
            await archive.stop()

    asyncio.run(main())


def test_archive_orders_by_time_desc(tmp_path):
    async def main():
        archive = _archive(tmp_path)
        await archive.start()
        try:
            ids = []
            for i in range(3):
                ids.append(
                    await archive.save(
                        _report(),
                        diff=PATCH,
                        pr_title=f"第 {i} 次",
                        use_llm=False,
                        rounds=1,
                        duration_ms=i,
                    )
                )
            listed = await archive.list(limit=10)
            assert [r["id"] for r in listed] == list(reversed(ids))
            assert len(await archive.list(limit=2)) == 2
            assert [r["id"] for r in await archive.list(limit=2, offset=2)] == [ids[0]]
        finally:
            await archive.stop()

    asyncio.run(main())


def test_archive_missing_id_returns_none(tmp_path):
    async def main():
        archive = _archive(tmp_path)
        await archive.start()
        try:
            assert await archive.get("0" * 32) is None
        finally:
            await archive.stop()

    asyncio.run(main())


def test_archive_can_skip_diff(tmp_path):
    async def main():
        archive = _archive(tmp_path, store_diff=False)
        await archive.start()
        try:
            run_id = await archive.save(
                _report(), diff=PATCH, pr_title="", use_llm=False, rounds=1, duration_ms=1
            )
            record = await archive.get(run_id)
            assert record["diff"] is None
            assert record["meta"]["diff_bytes"] > 0
        finally:
            await archive.stop()

    asyncio.run(main())


def test_archive_disabled_when_url_empty(tmp_path):
    async def main():
        archive = ReviewArchive(DatabaseConfig(url=""))
        await archive.start()
        assert archive.enabled is False
        await archive.stop()

    asyncio.run(main())


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "DIFFGUARD__DATABASE__URL", f"sqlite+aiosqlite:///{(tmp_path / 'api.db').as_posix()}"
    )
    return tmp_path


def test_review_is_archived_and_listable(isolated_db):
    with TestClient(app) as client:
        created = client.post(
            "/review", json={"diff": PATCH, "pr_title": "feat: 按 uid 查询用户", "use_llm": False}
        )
        assert created.status_code == 200
        run_id = created.headers.get("x-review-id")
        assert run_id and len(run_id) == 32

        listed = client.get("/reviews?limit=5")
        assert listed.status_code == 200
        body = listed.json()
        assert body["items"][0]["id"] == run_id
        assert body["items"][0]["verdict"] == "block"

        one = client.get(f"/reviews/{run_id}")
        assert one.status_code == 200
        detail = one.json()
        assert detail["report"]["verdict"] == "block"
        assert detail["diff"] == PATCH
        assert {i["rule_id"] for i in detail["report"]["issues"]} >= {"SEC_SQL_INJECTION"}

        missing = client.get("/reviews/" + "0" * 32)
        assert missing.status_code == 404


def test_health_reports_archive(isolated_db):
    with TestClient(app) as client:
        body = client.get("/health").json()
    assert body["archive"]["enabled"] is True
    assert "api.db" in body["archive"]["dsn"]


def test_reviews_503_when_db_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("DIFFGUARD__DATABASE__URL", "")
    with TestClient(app) as client:
        assert client.get("/reviews").status_code == 503
        # 不落库也要能审查
        ok = client.post("/review", json={"diff": PATCH, "use_llm": False})
        assert ok.status_code == 200
        assert ok.headers.get("x-review-id") is None
