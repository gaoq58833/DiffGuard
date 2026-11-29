"""评测入口：在标注集上量化审查链路的表现。

用法：
    uv run python eval/run_eval.py              # LLM 链路 + 规则基线
    uv run python eval/run_eval.py --llm-only   # 只跑 LLM
    uv run python eval/run_eval.py --rules-only # 只跑规则
    uv run python eval/run_eval.py --rounds 3   # 三轮并行，另出「并集 / 多数票」两个口径

指标口径（双轨），对外只报这五项：
- 召回率：标注的预期问题中，被最终报告（缺陷 + 建议）以「同文件 + 行号 ±2 + 同类别」
  命中的比例。建议也计入召回，否则把问题降级成 P3 就会白丢一次命中。
- 结论准确率：每个用例只落一个三档结论（block / comment / pass），与
  meta.expect_verdict 相同即算一次。分母是用例数，不是标注条数。
- 缺陷准确率（主指标）：报告里 P0~P2 的条数中，能对上标注的比例。纯报告侧口径，
  分子分母同源，重复报告不会凭空消失；P3 建议不进这个分母。
- 幻觉率：被引用锚定拦下的条数 / 模型产出的总条数（evidence 对不上新增行即拦下）。
- 建议占比：P3 条数 / 报告总数，衡量报告有多吵，不参与前四项。
工程指标另列：降级率（三个专家中 status=error 的比例）、平均耗时。
JSON 里另存历史口径 precision（命中 / (命中 + 未匹配)），仅供旧快照对比，不打印。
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
from diffguard.rounds import merge_reports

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
        meta["diff"] = (d / "patch.diff" if (d / "patch.diff").exists() else d / "diff.patch").read_text(
            encoding="utf-8"
        )
        cases.append(meta)
    return cases


def _matches(exp: dict, issues: list) -> bool:
    """标注视角：这条预期是否被某条报告命中。"""
    return any(
        i.file == exp["file"]
        and abs(i.start_line - exp["line"]) <= LINE_TOLERANCE
        and i.category == exp["category"]
        for i in issues
    )


def _issue_matched(issue, expected: list[dict]) -> bool:
    """报告视角：这条报告是否能对上任意一条标注。"""
    return any(
        issue.file == e["file"]
        and abs(issue.start_line - e["line"]) <= LINE_TOLERANCE
        and issue.category == e["category"]
        for e in expected
    )


def score(case: dict, report, latency_ms: int, round_ms: int | None = None) -> dict:
    findings = report.issues  # P0~P2
    suggestions = report.suggestions  # P3
    everything = [*findings, *suggestions]
    expected = case.get("expected", [])

    # 召回在“缺陷 + 建议”的并集上算：分层是为了展示，不该改变覆盖率
    hits = [e for e in expected if _matches(e, everything)]
    unmatched = [i for i in everything if not _issue_matched(i, expected)]

    defect_matched = [i for i in findings if _issue_matched(i, expected)]
    # 缺陷侧未匹配：需要人工裁定“是真的漏标，还是模型判断错了”
    defect_unmatched = [i for i in findings if not _issue_matched(i, expected)]
    suggestion_unmatched = [i for i in suggestions if not _issue_matched(i, expected)]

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
        "defect_n": len(findings),
        "defect_matched": len(defect_matched),
        "suggestion_n": len(suggestions),
        "reported_n": len(everything),
        "unmatched": [
            {
                "rule_id": i.rule_id,
                "file": i.file,
                "line": i.start_line,
                "severity": i.severity.value,
                "channel": "defect",
            }
            for i in defect_unmatched
        ]
        + [
            {
                "rule_id": i.rule_id,
                "file": i.file,
                "line": i.start_line,
                "severity": i.severity.value,
                "channel": "suggestion",
            }
            for i in suggestion_unmatched
        ],
        "llm_issues": llm_issues,
        "dropped": dropped,
        "expert_errors": errors,
        "summary_source": report.summary_source,
        "latency_ms": latency_ms,
        # 三轮口径下是单轮实际耗时（并发下测得，略高于独立运行），
        # 单轮口径下与 latency_ms 相同
        "round_latency_ms": latency_ms if round_ms is None else round_ms,
    }


async def run_rounds(
    case: dict, use_llm: bool, settings, rounds: int
) -> tuple[list, int, list[int], str | None]:
    """并行跑 rounds 轮，返回 (报告列表, 墙钟耗时, 每轮各自耗时, 错误信息)。

    轮次并行是为了让延迟只加一次；串行三轮会把 7 s 叠加成 20 s。
    并发压力由 asyncio 天然限制在每个用例的轮数内，不会 30 个用例一起打。

    单独回传「每轮各自耗时」是因为墙钟耗时不能当作单轮延迟用：
    三种口径（第 1 轮 / 并集 / 多数票）共享同一次三轮运行，
    若都填墙钟，单轮与三轮的耗时会显示成同一个数，掩盖并发带来的劣化。
    """
    started = time.perf_counter()
    round_ms: list[int] = []

    async def _timed() -> object:
        t0 = time.perf_counter()
        try:
            return await review(case["diff"], case["title"], settings, use_llm=use_llm)
        finally:
            round_ms.append(int((time.perf_counter() - t0) * 1000))

    results = await asyncio.gather(*[_timed() for _ in range(rounds)], return_exceptions=True)
    latency = int((time.perf_counter() - started) * 1000)
    reports = []
    for item in results:
        if isinstance(item, Exception):  # 单个用例失败不中断整轮评测
            return [], latency, round_ms, f"{type(item).__name__}: {item}"
        reports.append(item)
    return reports, latency, round_ms, None


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if "error" not in r]
    expected_total = sum(r["expected_n"] for r in ok)
    hits = sum(r["hits"] for r in ok)
    reported = sum(r["reported_n"] for r in ok)
    unmatched = sum(len(r["unmatched"]) for r in ok)
    defect_n = sum(r["defect_n"] for r in ok)
    defect_matched = sum(r["defect_matched"] for r in ok)
    suggestion_n = sum(r["suggestion_n"] for r in ok)
    llm_total = sum(r["llm_issues"] for r in ok)
    dropped = sum(r["dropped"] for r in ok)
    errors = sum(r["expert_errors"] for r in ok)
    n = len(ok) or 1

    return {
        "cases": len(rows),
        "errors": len(rows) - len(ok),
        "recall": round(hits / expected_total, 3) if expected_total else None,
        # 主指标：只看 P0~P2，纯报告侧口径
        "defect_precision": round(defect_matched / defect_n, 3) if defect_n else None,
        "defect_reported": defect_n,
        "defect_matched": defect_matched,
        "defect_unmatched": defect_n - defect_matched,
        # 建议通道：不进主指标，单独观测
        "suggestions": suggestion_n,
        "suggestion_ratio": round(suggestion_n / reported, 3) if reported else 0.0,
        # 历史口径，保留用于和旧快照对比
        "precision": round(hits / (hits + unmatched), 3) if (hits + unmatched) else None,
        "verdict_accuracy": round(sum(r["verdict_ok"] for r in ok) / n, 3),
        "hallucination_rate": round(dropped / (llm_total + dropped), 3) if (llm_total + dropped) else 0.0,
        "expert_error_rate": round(errors / (n * 3), 3),
        "avg_latency_ms": int(sum(r["latency_ms"] for r in ok) / n),
        # 单轮实际耗时：三轮口径下取各轮平均，用于和墙钟对比并发劣化
        "avg_round_latency_ms": int(
            sum(r.get("round_latency_ms", r["latency_ms"]) for r in ok) / n
        ),
        "expected_total": expected_total,
        "hits": hits,
        "reported": reported,
        "unmatched": unmatched,
    }


def print_table(title: str, rows: list[dict], s: dict) -> None:
    print(f"\n=== {title} ===")
    print(f"{'case':<20}{'kind':<10}{'期望':<9}{'实际':<9}{'命中':<7}{'缺陷':<7}{'建议':<6}{'延迟':>8}")
    for r in rows:
        if "error" in r:
            print(f"{r['id']:<20}{'ERROR':<10}{r['error'][:44]}")
            continue
        print(
            f"{r['id']:<20}{r['kind']:<10}{r['expect']:<9}{r['actual']:<9}"
            f"{str(r['hits']) + '/' + str(r['expected_n']):<7}"
            f"{str(r['defect_matched']) + '/' + str(r['defect_n']):<7}"
            f"{r['suggestion_n']:<6}{r['latency_ms'] / 1000:>7.1f}s"
        )
        if not r["verdict_ok"]:
            print(f"{'':<20}↳ 结论不一致")
        if r["unmatched"]:
            print(f"{'':<20}↳ 未匹配: {r['unmatched']}")

    print("\n-- 汇总 --")
    for label, key in (
        ("召回率", "recall"),
        ("结论准确率", "verdict_accuracy"),
        ("缺陷准确率", "defect_precision"),
        ("幻觉率", "hallucination_rate"),
        ("建议占比", "suggestion_ratio"),
    ):
        print(f"{label}：{s[key]}")
    print("-- 工程指标 --")
    print(f"降级率：{s['expert_error_rate']}")
    print(f"平均耗时：{s['avg_latency_ms']} ms")
    print(
        f"明细：缺陷 {s['defect_matched']}/{s['defect_reported']}"
        f"（未匹配 {s['defect_unmatched']}）  建议 {s['suggestions']} 条  报告合计 {s['reported']}"
    )


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm-only", action="store_true")
    ap.add_argument("--rules-only", action="store_true")
    ap.add_argument(
        "--rounds",
        type=int,
        choices=(1, 3),
        default=1,
        help="LLM 轮次。3 轮会同时产出「第 1 轮」「并集」「多数票」三种口径用于对比",
    )
    args = ap.parse_args()

    settings = load_settings()
    if not settings.provider.api_key:
        raise SystemExit("DASHSCOPE_API_KEY 未配置，无法评测 LLM 链路")
    cases = load_cases()

    llm_labels = (
        ["LLM 链路"] if args.rounds == 1 else ["LLM 第1轮", "3轮并集", "3轮多数票"]
    )
    order: list[str] = []
    if not args.rules_only:
        order.extend(llm_labels)
    if not args.llm_only:
        order.append("规则基线")

    rows: dict[str, list[dict]] = {label: [] for label in order}
    threshold = settings.verdict.p1_block_threshold

    for case in cases:
        if not args.rules_only:
            reports, latency, round_ms, error = await run_rounds(
                case, True, settings, args.rounds
            )
            # 单轮参考耗时：三轮取各轮平均，单轮即墙钟本身
            per_round = int(sum(round_ms) / len(round_ms)) if round_ms else latency
            if error:
                for label in llm_labels:
                    rows[label].append(
                        {"id": case["id"], "error": error, "latency_ms": latency}
                    )
            elif args.rounds == 1:
                rows["LLM 链路"].append(score(case, reports[0], latency))
            else:
                rows["LLM 第1轮"].append(score(case, reports[0], latency, per_round))
                rows["3轮并集"].append(
                    score(
                        case,
                        merge_reports(
                            reports, strategy="union", p1_block_threshold=threshold
                        ),
                        latency,
                        per_round,
                    )
                )
                rows["3轮多数票"].append(
                    score(
                        case,
                        merge_reports(
                            reports, strategy="majority", p1_block_threshold=threshold
                        ),
                        latency,
                        per_round,
                    )
                )
        if not args.llm_only:
            reports, latency, round_ms, error = await run_rounds(case, False, settings, 1)
            if error:
                rows["规则基线"].append(
                    {"id": case["id"], "error": error, "latency_ms": latency}
                )
            else:
                rows["规则基线"].append(score(case, reports[0], latency))
        print(f"  {case['id']} 完成 {latency / 1000:.1f}s", flush=True)

    payload = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "rounds": args.rounds,
        "runs": {},
    }
    for label in order:
        s = summarize(rows[label])
        payload["runs"][label] = {"summary": s, "cases": rows[label]}
        print_table(label, rows[label], s)

    if args.rounds > 1:
        print("\n=== 轮次对比 ===")
        print(
            f"{'口径':<12}{'召回率':<10}{'结论准确':<10}{'缺陷准确':<10}"
            f"{'幻觉率':<10}{'建议占比':<10}{'单轮':>8}{'墙钟':>8}"
        )
        for label in order:
            s = payload["runs"][label]["summary"]
            print(
                f"{label:<12}{str(s['recall']):<10}{str(s['verdict_accuracy']):<10}"
                f"{str(s['defect_precision']):<10}{str(s['hallucination_rate']):<10}"
                f"{str(s['suggestion_ratio']):<10}"
                f"{s['avg_round_latency_ms'] / 1000:>7.1f}s"
                f"{s['avg_latency_ms'] / 1000:>7.1f}s"
            )
        print("单轮=一轮自身耗时（并发下测得）；墙钟=该口径实际等待时间")

    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")


if __name__ == "__main__":
    asyncio.run(main())
