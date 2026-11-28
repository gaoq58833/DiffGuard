"""评测入口：在标注集上量化审查链路的表现。

用法：
    uv run python eval/run_eval.py              # LLM 链路 + 规则基线
    uv run python eval/run_eval.py --llm-only   # 只跑 LLM
    uv run python eval/run_eval.py --rules-only # 只跑规则

指标口径：
- 召回：标注的预期问题中，被最终报告以「同文件 + 行号 ±2 + 同类别」命中的比例
- 精确：命中数 / (命中数 + 未匹配的报告数)；未匹配即误报代理
- 结论一致：verdict 与 meta.expect_verdict 相同
- 幻觉率：被 _is_grounded 丢弃的条数 / 模型产出的总条数
- 降级率：三个专家中 status=error 的比例
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from datetime import datetime
from pathlib import Path

from diffguard.config import load_settings
from diffguard.graph import review

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases"
RESULTS = ROOT / "results"
LINE_TOLERANCE = 2

_ISSUES_RE = re.compile(r"issues=(\d+)")
_DROPPED_RE = re.compile(r"dropped_ungrounded=(\d+)")


def load_cases() -> list[dict]:
    cases = []
    for d in sorted(CASES.iterdir()):
        if not d.is_dir():
            continue
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        meta["diff"] = (d / "diff.patch").read_text(encoding="utf-8")
        cases.append(meta)
    return cases


def _matches(exp: dict, issues: list) -> bool:
    return any(
        i.file == exp["file"]
        and abs(i.start_line - exp["line"]) <= LINE_TOLERANCE
        and i.category == exp["category"]
        for i in issues
    )


def score(case: dict, report) -> dict:
    issues = report.issues
    expected = case.get("expected", [])

    hits = [e for e in expected if _matches(e, issues)]
    unmatched = [i for i in issues if not any(_matches(e, [i]) for e in expected)]

    llm_issues = dropped = 0
    errors = 0
    for t in report.trace:
        if m := _ISSUES_RE.search(t.detail):
            llm_issues += int(m.group(1))
        if m := _DROPPED_RE.search(t.detail):
            dropped += int(m.group(1))
        if t.kind == "error" and t.node in ("security", "style", "perf"):
            errors += 1

    return {
        "id": case["id"],
        "kind": case.get("kind", ""),
        "expect": case["expect_verdict"],
        "actual": report.verdict.value,
        "verdict_ok": report.verdict.value == case["expect_verdict"],
        "expected_n": len(expected),
        "hits": len(hits),
        "reported_n": len(issues),
        "unmatched": [
            {"rule_id": i.rule_id, "file": i.file, "line": i.start_line, "severity": i.severity.value}
            for i in unmatched
        ],
        "llm_issues": llm_issues,
        "dropped": dropped,
        "expert_errors": errors,
        "summary_source": report.summary_source,
        "latency_ms": case["_latency_ms"],
    }


async def run_one(case: dict, use_llm: bool, settings) -> dict:
    t0 = time.perf_counter()
    try:
        report = await review(case["diff"], case["title"], settings, use_llm=use_llm)
    except Exception as exc:  # 单个用例失败不中断整轮评测
        return {
            "id": case["id"],
            "error": f"{type(exc).__name__}: {exc}",
            "_latency_ms": int((time.perf_counter() - t0) * 1000),
        }
    case["_latency_ms"] = int((time.perf_counter() - t0) * 1000)
    return score(case, report)


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if "error" not in r]
    expected_total = sum(r["expected_n"] for r in ok)
    hits = sum(r["hits"] for r in ok)
    reported = sum(r["reported_n"] for r in ok)
    unmatched = sum(len(r["unmatched"]) for r in ok)
    llm_total = sum(r["llm_issues"] for r in ok)
    dropped = sum(r["dropped"] for r in ok)
    errors = sum(r["expert_errors"] for r in ok)
    n = len(ok) or 1

    return {
        "cases": len(rows),
        "errors": len(rows) - len(ok),
        "recall": round(hits / expected_total, 3) if expected_total else None,
        "precision": round(hits / (hits + unmatched), 3) if (hits + unmatched) else None,
        "verdict_accuracy": round(sum(r["verdict_ok"] for r in ok) / n, 3),
        "hallucination_rate": round(dropped / (llm_total + dropped), 3) if (llm_total + dropped) else 0.0,
        "expert_error_rate": round(errors / (n * 3), 3),
        "avg_latency_ms": int(sum(r["latency_ms"] for r in ok) / n),
        "expected_total": expected_total,
        "hits": hits,
        "reported": reported,
        "unmatched": unmatched,
    }


def print_table(title: str, rows: list[dict], s: dict) -> None:
    print(f"\n=== {title} ===")
    print(f"{'case':<20}{'kind':<10}{'期望':<9}{'实际':<9}{'命中':<7}{'报告':<6}{'延迟':>8}")
    for r in rows:
        if "error" in r:
            print(f"{r['id']:<20}{'ERROR':<10}{r['error'][:44]}")
            continue
        print(
            f"{r['id']:<20}{r['kind']:<10}{r['expect']:<9}{r['actual']:<9}"
            f"{str(r['hits']) + '/' + str(r['expected_n']):<7}"
            f"{r['reported_n']:<6}{r['latency_ms'] / 1000:>7.1f}s"
        )
        if not r["verdict_ok"]:
            print(f"{'':<20}↳ 结论不一致")
        if r["unmatched"]:
            print(f"{'':<20}↳ 未匹配: {r['unmatched']}")

    print("\n-- 汇总 --")
    for k in (
        "recall",
        "precision",
        "verdict_accuracy",
        "hallucination_rate",
        "expert_error_rate",
        "avg_latency_ms",
    ):
        print(f"{k:<20}{s[k]}")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm-only", action="store_true")
    ap.add_argument("--rules-only", action="store_true")
    args = ap.parse_args()

    settings = load_settings()
    if not settings.provider.api_key:
        raise SystemExit("DASHSCOPE_API_KEY 未配置，无法评测 LLM 链路")
    cases = load_cases()

    modes = []
    if not args.rules_only:
        modes.append(("LLM 链路", True))
    if not args.llm_only:
        modes.append(("规则基线", False))

    payload = {"time": datetime.now().isoformat(timespec="seconds"), "runs": {}}
    for label, use_llm in modes:
        rows = []
        for case in cases:
            r = await run_one(case, use_llm, settings)
            rows.append(r)
            print(f"  {label} · {case['id']} 完成，{r.get('latency_ms', r.get('_latency_ms', 0)) / 1000:.1f}s", flush=True)
        s = summarize(rows)
        payload["runs"][label] = {"summary": s, "cases": rows}
        print_table(label, rows, s)

    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")


if __name__ == "__main__":
    asyncio.run(main())
