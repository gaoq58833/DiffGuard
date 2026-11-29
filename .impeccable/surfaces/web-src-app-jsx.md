---
version: 1
slug: "web-src-app-jsx"
primary_target: "web/src/App.jsx"
related_targets: []
---

# 审查工作台（`/`）

## Scope and mode

Operate。DiffGuard 的唯一前端界面：粘贴或上传一个 unified diff，发起审查，读结论与缺陷清单。不含评测看板、不含账号、不含历史同步。

## Audience, job, action

提交代码的人（含部署后的陌生访问者）在合并前需要两个判断：能不能合、必须先改哪几处。主任务是完成一次审查并读懂结论；次级动作是把勾稽到的引用对回代码原文。成功标准：不用读文档就能发起审查，看完能直接决定改不改。

## Content and constraints

- 输入：diff 文本（粘贴或拖入 `.patch`）、可选 PR 标题；开关：仅规则 / 模型+规则、1 轮 / 3 轮。
- 输出：`verdict`（pass / comment / block）、`issues`（P0–P2）、`suggestions`（P3）、`stats`、`trace`、`summary`、`summary_source`。
- 后端无数据库：当前结果只存在内存与 `localStorage`，刷新后从本地恢复最近一次；不伪造历史列表。
- 必须显式呈现的降级：未配置 Key（自动走规则）、`summary_source=fallback`、专家 `status=error`、HTTP 504 超时、diff 为空或格式非法。
- 单次 4–15 秒；3 轮为三倍 token，界面上要标明代价。

## Chosen direction and memorable moment

审计工作底稿：每条发现都有底稿行号与勾稽标记，可对回代码原文；P3 建议单独成区，不参与定级。记忆点：结论旁的印章式 BLOCK 与贯穿表格的勾稽列（✓ 采纳 / ✗ 撤下）。

## Unresolved

- 部署目标（同域静态托管或独立域名）未定；先按 FastAPI 同域静态托管实现。
- 是否需要多人共享同一次审查结果：未定，暂不做。

## Direction contract

THESIS: 一份可勾稽的审查底稿——每条发现都能顺着引用对回代码原文，而不是一屏要求用户信任的结论卡片。拒绝的默认构图：深色仪表盘 + 卡片堆叠的 AI 审查面板。

OWN-WORLD: 浅灰绿格纸底、墨绿正文、暗红铅笔用于勾稽与 P0；衬线体承担正文与数字，等宽体只用于行号、代码与引用编号；密度来自 1px 横线与字段化表头，不使用卡片。

STORY: 先读到 BLOCK 与一句为什么，再沿 B-01/B-02 的引用跳回对应代码行核对原文，确认每条都有依据，最后才展开 P3 建议。

FIRST VIEWPORT: 顶部深色标题栏（产品名、PR、服务状态、模式与轮次切换、新审查）；左侧 212px 底稿索引（A 结论 / B 缺陷 / C 引用 / D 建议 / E 记录）；右侧一张底稿纸：印章行结论 + 打勾列在左的横线表格，行号与引用编号纵向对齐。

FORM: 第 1 位（掷选指定第 3 位「检测报告」，用户改选第 1 位）；seed:d98064a912d20bbe

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
