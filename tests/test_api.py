from pathlib import Path

from fastapi.testclient import TestClient

from diffguard.app import app

PATCH = (Path(__file__).parent / "fixtures" / "sample.patch").read_text(encoding="utf-8")


def test_health_reports_model_map():
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert set(body["models"]) >= {"security", "style", "perf"}
    assert body["max_concurrent_reviews"] >= 1


def test_review_endpoint_rule_only():
    with TestClient(app) as client:
        response = client.post(
            "/review",
            json={"diff": PATCH, "pr_title": "feat: 按 uid 查询用户", "use_llm": False},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["verdict"] == "block"
    assert {i["rule_id"] for i in body["issues"]} >= {
        "SEC_SQL_INJECTION",
        "SEC_HARDCODED_SECRET",
        "SEC_EVAL_EXEC",
    }


def test_review_endpoint_rejects_empty_diff():
    with TestClient(app) as client:
        response = client.post("/review", json={"diff": ""})

    assert response.status_code == 422


def test_review_endpoint_rejects_source_file_instead_of_diff():
    """源码原文不是 diff：不拦就会得到「0 缺陷 = 通过」的假结论。"""
    with TestClient(app) as client:
        response = client.post(
            "/review",
            json={"diff": "def f(x):\n    return x + 1\n", "use_llm": False},
        )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "unified diff" in detail
    assert "不是源码文件" in detail


def test_review_endpoint_rejects_binary_only_diff():
    binary = (
        "diff --git a/logo.png b/logo.png\n"
        "index 1111111..2222222 100644\n"
        "Binary files a/logo.png and b/logo.png differ\n"
    )
    with TestClient(app) as client:
        response = client.post("/review", json={"diff": binary, "use_llm": False})

    assert response.status_code == 422
    assert "二进制" in response.json()["detail"]



def test_review_endpoint_rejects_oversized_diff():
    """超过 1 MB 先拒再算：解析超长文本本身就要几秒 CPU，值不得先算一遍。"""
    padding = "a" * 1_100_000
    big = (
        "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n"
        "@@ -1 +1 @@\n" + padding + "\n"
    )
    with TestClient(app) as client:
        response = client.post("/review", json={"diff": big, "use_llm": False})

    assert response.status_code == 413
    detail = response.json()["detail"]
    assert "1 MB 上限" in detail
    assert "git diff --" in detail


def test_review_endpoint_rejects_body_over_hard_limit():
    """请求体超过上限时在 ASGI 层就断开，不把它解码成字符串。"""
    padding = "a" * 2_000_000
    big = (
        "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n"
        "@@ -1 +1 @@\n" + padding + "\n"
    )
    with TestClient(app) as client:
        response = client.post("/review", json={"diff": big, "use_llm": False})

    assert response.status_code == 413


def test_review_endpoint_accepts_diff_just_under_limit():
    """上限是 1 MB，不是 100 KB：略小一点的合法 diff 必须照收。"""
    padding = "a" * 600_000
    diff = (
        "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n"
        "@@ -1 +1 @@\n+" + padding + "\n"
    )
    with TestClient(app) as client:
        response = client.post("/review", json={"diff": diff, "use_llm": False})

    assert response.status_code == 200
