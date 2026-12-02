"""图编排：固定拓扑 + 动态并行派发。

START -> parse_diff -> static_scan -> supervisor
                                        ├─(并行) security_agent ─┐
                                        ├─(并行) style_agent    ─┼-> aggregate -> END
                                        └─(并行) perf_agent     ─┘
候选为空时 supervisor 直接收敛到 aggregate。

入口是 async 的：三个专家以 asyncio 任务并发，等待模型返回时不占用线程。
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from .config import Settings, load_settings
from .models import ModelFactory
from .nodes.aggregate import make_aggregate
from .nodes.experts import make_expert_node
from .nodes.pipeline import make_static_scan, parse_diff_node, route_experts, supervisor_node
from .schemas import ReviewReport, Verdict
from .rounds import merge_reports
from .state import PRReviewState

EXPERT_AGENTS = ("security", "style", "perf")
EXPERT_NODES = tuple(f"{agent}_agent" for agent in EXPERT_AGENTS)


def build_graph(
    settings: Settings, *, use_llm: bool = True, checkpointer=None, fp_store=None
):
    """编译一次、复用。

    fp_store 是误报记忆（LangGraph Store）。传 None 时汇总节点不做过滤，
    规则链路与模型链路都一样——过滤发生在汇总，不在各路扫描里，
    否则同一份误报会被两支专家重复报出来。
    """
    factory = ModelFactory(settings) if use_llm else None

    graph = StateGraph(PRReviewState)
    graph.add_node("parse_diff", parse_diff_node)
    graph.add_node("static_scan", make_static_scan(settings))
    graph.add_node("supervisor", supervisor_node)
    for agent in EXPERT_AGENTS:
        graph.add_node(f"{agent}_agent", make_expert_node(agent, settings, factory))
    graph.add_node("aggregate", make_aggregate(settings, factory, fp_store))

    graph.add_edge(START, "parse_diff")
    graph.add_edge("parse_diff", "static_scan")
    graph.add_edge("static_scan", "supervisor")
    graph.add_conditional_edges(
        "supervisor",
        route_experts,
        [*EXPERT_NODES, "aggregate"],
    )
    for node in EXPERT_NODES:
        graph.add_edge(node, "aggregate")
    graph.add_edge("aggregate", END)

    return graph.compile(checkpointer=checkpointer)


def _initial_state(diff_text: str, pr_title: str) -> dict:
    return {
        "pr_title": pr_title,
        "diff": diff_text,
        "issues": [],
        "trace": [],
        "expert_results": [],
        "steps": 0,
    }


async def run_graph(
    model_graph,
    diff_text: str,
    pr_title: str = "",
    settings: Settings | None = None,
    thread_id: str | None = None,
) -> ReviewReport:
    """在已编译的图上跑一次审查。服务层复用同一张图，不必每次请求重建。

    thread_id 是检查点的行标识：给了才会把每步 state 落到外部存储。
    没配检查点时传了也无害——图不认识这个键，只是白传。
    """
    settings = settings or load_settings()
    config: dict[str, Any] = {"recursion_limit": 50}
    if thread_id:
        config["configurable"] = {"thread_id": thread_id}
    async with asyncio.timeout(settings.budget.task_timeout_seconds):
        state = await model_graph.ainvoke(_initial_state(diff_text, pr_title), config=config)
    return ReviewReport(
        verdict=Verdict(state.get("final_verdict", "pass")),
        issues=state.get("final_issues", []),
        suggestions=state.get("final_suggestions", []),
        stats=state.get("stats", {}),
        trace=state.get("trace", []),
        summary=state.get("summary", ""),
        summary_source=state.get("summary_source", "fallback"),
        skipped_files=state.get("skipped_files", []),
    )


async def review(
    diff_text: str,
    pr_title: str = "",
    settings: Settings | None = None,
    use_llm: bool = True,
    rounds: int = 1,
    checkpointer=None,
    fp_store=None,
) -> ReviewReport:
    """入口。rounds>1 时并行跑多轮并按位置投票合并。

    多轮的定位是**稳定性**，不是提准确率：实测三分之二的条目每轮都会复现，
    投票只能改变边界判断，因此默认仍是单轮，多轮作为可选项。
    规则链路本身确定，忽略 rounds。

    每次调用给一个独立的 thread_id：多轮并行时三条线各写各的，
    否则三个协程会往同一条检查点记录上叠，状态互相覆盖。
    """
    settings = settings or load_settings()
    graph = build_graph(
        settings, use_llm=use_llm, checkpointer=checkpointer, fp_store=fp_store
    )
    run_id = uuid4().hex
    if rounds <= 1 or not use_llm:
        return await run_graph(graph, diff_text, pr_title, settings, thread_id=run_id)
    reports = await asyncio.gather(
        *[
            run_graph(graph, diff_text, pr_title, settings, thread_id=f"{run_id}-r{i}")
            for i in range(rounds)
        ]
    )
    return merge_reports(
        list(reports),
        strategy="majority",
        p1_block_threshold=settings.verdict.p1_block_threshold,
    )
