# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

React + Vite（用户选定）。后端 FastAPI 已存在，前端构建产物由 FastAPI 静态托管，部署目标未确定。

## Users

提交或评审代码的人：写完一段改动后，需要一个明确的“能不能合”和“必须先改哪几处”。主要是单人使用，但会部署给其他人访问，因此要能承受陌生输入与同时访问。

## Product Purpose

把一段 unified diff 变成三档结论（pass / comment / block）和一份可执行的问题清单。成功意味着：结论可直接用于合并决策，清单里每一条都能定位到具体代码行并给出改法。

## Positioning

确定性规则与 LLM 的并集，而不是二选一：规则命中不会被模型推翻，模型只能补充规则盲区。定级完全由代码计算，模型不参与。模型每条发现必须引用本次新增行的代码原文（evidence），对不上即丢弃——这让“模型有没有真的看过这段代码”变成可验证的事实，而不是信任声明。

## Operating Context

- 输入是 unified diff（粘贴或上传 .patch），可附带 PR 标题。
- 可选只跑规则（不消耗 token，毫秒级）或走 LLM 链路（单次约 7 秒），可选 1 轮或 3 轮投票。
- 部署后由 FastAPI 提供 `/review`、`/health`；并发受服务端信号量限制。
- 后端无数据库，不保存任何审查记录，刷新即丢；历史只能由前端自己保留。
- 未配置 API Key 时链路自动降级为纯规则，界面必须如实反映，不能让用户误以为是模型结果。

## Capabilities and Constraints

已确认的接口：`POST /review` 接受 `diff`、`pr_title`、`use_llm`、`rounds`（1 或 3），返回 `verdict`、`issues`（P0–P2）、`suggestions`（P3）、`stats`、`trace`、`summary`、`summary_source`。`GET /health` 返回模型名与是否启用 LLM。

约束：单次审查 4–15 秒；3 轮是三倍 token；审查超时返回 504；diff 为空或格式非法会报错。界面不提供后端不存在的能力（无账号、无历史同步、无仓库连接）。

## Evidence on Hand

仓库内 30 个评测用例（`eval/cases/`）、指标基线（`eval/results/baseline.json`）、README 中的实测结论与限制说明。没有真实用户、客户或线上流量数据，界面不得编造这类证据。

## Product Principles

1. 结论先行：用户第一眼要知道能不能合，再决定是否细看。
2. 每条问题都要落到“哪一行、什么问题、怎么改”，不接受无法定位的建议。
3. 缺陷与建议分层：P3 不参与定级，就必须在视觉上与缺陷分开，不能混成一张长列表。
4. 不确定就说出来：规则链路、降级、超时、部分专家失败，都要在界面上如实标注。
5. 不为演示编造数据：所有示例内容标明是示例。

## Accessibility & Inclusion

键盘可完成粘贴 diff、发起审查、浏览结果；颜色不单独承载严重度信息（同时用文字标签）；正文对比度满足 WCAG AA。
