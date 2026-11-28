"""ExpertResponse 的输入容错。

真实故障：qwen3.8-flash 把 findings 写成 JSON 字符串而非数组，
pydantic 直接抛 list_type 校验错误，整条专家分支降级为 error。
"""

from __future__ import annotations

from diffguard.nodes.experts import ExpertResponse


def _finding(rule_id: str = "SEC_LLM_FINDING") -> dict:
    return {
        "rule_id": rule_id,
        "file": "app/db.py",
        "line": 4,
        "severity": "P1",
        "message": "问题",
    }


def test_json_string_is_parsed():
    payload = f'[{{"rule_id": "SEC_LLM_FINDING", "file": "app/db.py", "line": 4, "severity": "P1", "message": "问题"}}]'
    resp = ExpertResponse.model_validate({"findings": payload, "summary": "s"})

    assert len(resp.findings) == 1
    assert resp.findings[0].severity.value == "P1"


def test_json_string_with_leading_newline():
    payload = "\n" + str([_finding()]).replace("'", '"')
    resp = ExpertResponse.model_validate({"findings": payload})

    assert len(resp.findings) == 1


def test_dict_wrapper_is_unwrapped():
    resp = ExpertResponse.model_validate({"findings": {"findings": [_finding()]}})

    assert len(resp.findings) == 1


def test_broken_json_becomes_empty():
    resp = ExpertResponse.model_validate({"findings": "[{not json"})

    assert resp.findings == []


def test_plain_list_still_works():
    resp = ExpertResponse.model_validate({"findings": [_finding("SEC_SQL_INJECTION")]})

    assert resp.findings[0].rule_id == "SEC_SQL_INJECTION"
