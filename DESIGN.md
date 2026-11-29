---
name: DiffGuard 审查工作底稿
description: 一份可勾稽的多 Agent 代码审查底稿 —— 每条发现都能对回代码原文
colors:
  sheet: "#e7e9dd"
  leaf: "#f7f8f1"
  leaf-raised: "#fbfcf6"
  ink: "#1d2a22"
  ink-soft: "#3a463c"
  rule: "#bcc2ac"
  rule-strong: "#8b9479"
  accent-ink-green: "#1c5c4a"
  pencil-red: "#a8342a"
  severity-p1: "#8f5216"
  severity-p2: "#5f5c1f"
  muted: "#5f6a5b"
  status-ok: "#6fae8f"
  status-warn: "#d9a521"
typography:
  display:
    fontFamily: "Spectral, Songti SC, SimSun, Source Han Serif SC, Noto Serif CJK SC, Georgia, serif"
    fontSize: "22px"
    fontWeight: 600
    lineHeight: 1.3
  body:
    fontFamily: "Spectral, Songti SC, SimSun, Source Han Serif SC, Noto Serif CJK SC, Georgia, serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.6
  prose:
    fontFamily: "Spectral, Songti SC, SimSun, Source Han Serif SC, Noto Serif CJK SC, Georgia, serif"
    fontSize: "14.5px"
    fontWeight: 400
    lineHeight: 1.62
  cell:
    fontFamily: "Spectral, Songti SC, SimSun, Source Han Serif SC, Noto Serif CJK SC, Georgia, serif"
    fontSize: "13.5px"
    fontWeight: 400
    lineHeight: 1.6
  label:
    fontFamily: "\"Courier Prime\", \"Courier New\", ui-monospace, monospace"
    fontSize: "10.5px"
    fontWeight: 400
    lineHeight: 1.5
    letterSpacing: "0.08em"
  code:
    fontFamily: "\"JetBrains Mono\", \"Cascadia Mono\", Consolas, ui-monospace, monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.7
rounded:
  none: "0"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
  xxl: "40px"
components:
  button-primary:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.leaf-raised}"
    typography: "{typography.body}"
    rounded: "{rounded.none}"
    padding: "7px 16px"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.ink-soft}"
    typography: "{typography.body}"
    rounded: "{rounded.none}"
    padding: "7px 12px"
  segment-button:
    backgroundColor: "transparent"
    textColor: "{colors.muted}"
    typography: "{typography.label}"
    rounded: "{rounded.none}"
    padding: "5px 10px"
  segment-button-active:
    backgroundColor: "{colors.leaf-raised}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.none}"
    padding: "5px 10px"
---

# Design System: DiffGuard 审查工作底稿

## Overview

**Creative North Star: "The Tick-and-Tie Desk"（勾稽底稿）**

界面是一件审计工具，不是一块仪表盘。整个屏幕是一张铺开的格纸底稿：左侧是 A–E 的底稿索引，右侧是唯一的一张纸。纸上有标题、有时间戳、有印章式的结论，其余全部是 1px 横线切出来的字段行 —— 编号、行号、等级、明细、来源，纵向对齐，像有人在上面逐格填过。

密度来自线，不来自卡片。全站没有圆角、没有投影、没有悬浮容器；层次靠纸色深浅（`--sheet` 纸底 → `--leaf` 纸面 → `--leaf-raised` 更亮的行块）与线宽（1px `--rule` / 1px `--rule-strong`）区分，不靠阴影。这套规则由 PRODUCT.md 的定位决定：DiffGuard 的卖点是"规则与 LLM 并集 + evidence 锚定"，界面必须让用户能逐条对回代码原文，所以界面本身就必须长得像能勾稽的东西。

配色克制到只有三支笔：墨绿写字、暗红勾稽与 P0、两点藏青与褐绿只做 P1/P2 标记。体量上，衬线体承担一切正文与数字，等宽体只出现在行号、引用编号、文件名、代码与字段标签上 —— 谁在"记数据"，谁用等宽，这条分界在整站不破例。

**Key Characteristics:**
- 一张纸、一条索引栏，没有任何浮层结构
- 全直角（`border-radius: 0`），全站仅一处阴影，且是 inset 描边而非投影
- 层次靠纸色三级与 1px 线，不靠 elevation
- 衬线正文 + 等宽数据，字体分工即信息分工
- 暗红只用于两件事：勾稽勾选与 P0/BLOCK

## Colors

一张浅灰绿格纸上的四支笔：墨绿、暗红、两个严重度标记色。

### Primary
- **Ink Green — Accent(#1c5c4a)**: 唯一的强调色。用于链接式的「查看原文」、焦点环 `outline`、以及新增代码行的淡淡底色 `rgba(28,92,74,0.055)`。它从不填满任何大块区域。
- **Pencil Red — Critical(#a8342a)**: 暗红铅笔。只出现在勾稽勾选（勾与悬停方框）、P0 等级、BLOCK 印章、以及被定位代码行的 inset 描边。它是"这一条我要盯住"的信号色，不是装饰色。

### Secondary
- **Burnt Umber — P1(#8f5216)**: P1 等级的字色。刻意压到 4.5:1 以上的对比度，不用亮橙 —— 亮橙会和铅笔红抢注意力。
- **Field Olive — P2(#5f5c1f)**: P2 等级字色，比 P1 更沉，形成 P0 → P1 → P2 的注意力递减。

### Neutral
- **Sheet(#e7e9dd)**: 页面底色，格纸本身。body 上用 `repeating-linear-gradient` 每 24px 画一条 1px `rgba(29,42,34,0.05)` 横线，与 `--lh: 24px` 同一韵律。
- **Leaf(#f7f8f1)**: 纸面。所有表格与区块的背景，比 Sheet 亮一档。
- **Leaf Raised(#fbfcf6)**: 再亮一档，用于悬停行、分段控件选中态、输入框内部。
- **Ink(#1d2a22)**: 正文墨色。**Ink Soft(#3a463c)**: 次级正文。**Muted(#5f6a5b)**: 标签、行号、元信息。
- **Rule(#bcc2ac)**: 行内分隔线。**Rule Strong(#8b9479)**: 区块边框与表头下沿。

### Status
- **Status OK(#6fae8f) / Status Warn(#d9a521)**: 只用于标题栏那个 6px 服务状态点。深色栏上纸面配色对比度不够，所以这两个颜色只此一处，不得扩散到纸面区块。

### Named Rules
**The Two Pens Rule.** 暗红只标"待勾稽"与"最严重"，墨绿只标"可跳转"与"焦点"。任何第三种用途出现前，先证明它不能被这两支笔之一表达。

**The No Fill Rule.** 强调色不做整块填充。最大面积使用是 `rgba()` 8% 的 wash，且只落在单行、单元格或印章内部。

## Typography

**Display Font:** Spectral 400（自托管 latin + latin-ext woff2；500/600 由 CDN 提供）
**Body Font:** 同 Display —— 全站共用一套衬线栈，靠字号与字重分层；中文由 Songti SC / SimSun / Source Han Serif SC 接手
**Label/Mono Font:** Courier Prime（后备 Courier New / ui-monospace）；代码另用 JetBrains Mono（后备 Cascadia Mono / Consolas）

**Character:** 一套衬线体从标题一路管到表格正文，读起来像在读一份被人认真写过的底稿；等宽体像行号栏一样只出现在边缘位置，提醒你这些是可以核对的数据。

字体策略是"拉丁自托管、中文走系统、其余走 CDN"：`spectral-400-latin*.woff2` 体积小（约 27 KB），自托管后内网与离线部署首屏不会退化到默认字体；中文字体动辄数 MB，交给本机已有的宋体族，比任何 webfont 方案都快。`@font-face` 一律 `font-display: swap`，缺字重时由浏览器合成，不引入第二次排版阻塞。

### Hierarchy
- **Display** (600, 22px, 1.3): 底稿标题「审查底稿」。全站最大字号仅此一处，印章是唯一的例外（21px 但用等宽 + 描边，属于图形而非文字层级）。
- **Prose** (400, 14.5px, 1.62): 结论文摘要。桌面端 3 行截断 + 展开全文，行宽上限 66ch。
- **Body** (400, 14px, 1.6): 输入框、建议正文、记录值。
- **Cell** (400, 13.5px, 1.6): 缺陷明细列。改法用 13px + `--muted` 降一档，读起来是同一句的补充而非新条目。
- **Label** (400, 10.5px, letter-spacing 0.08em): 字段标签、表头、来源、时间戳。等宽体，不用大写变换 —— 中文与 PR 标题被 `text-transform: uppercase` 会毁掉。
- **Code** (400, 12px, 1.7): 代码行，行号列 10.5px 等宽。

### Named Rules
**The Mono-Means-Data Rule.** 等宽体只用于此行号、引用编号（B-01）、文件名、字段标签、代码。任何正文句子都不许用等宽体。

**The No Uppercase Rule.** 不使用 `text-transform: uppercase`。中文标题、PR 描述、commit message 一旦变大写就无法阅读，标签的大小写一致性靠等宽体 + 字距而不是变换。

## Layout

桌面端是 `212px 索引栏 | minmax(0,1fr) 底稿纸` 的两列 grid，索引栏 `position: sticky` 常驻。纸面内容宽度上限 1080px，内边距 `18px 16px 40px`（窄屏）/ 更大留白（宽屏）。密度由 `--lh: 24px` 决定，表格行 `padding: 9px 12px`，区块间距以 24px 为基本步长，最小间隔 4px。

三档断点：
- **≤1100px**：索引栏收到 180px，印章行由三列变两列，统计块折到下一行。
- **≤860px**：索引栏变成顶部横向滚动的标签条；标题栏 `flex-wrap` 换行，PR 名独占一行；两栏字段标签折成上下；来源列先隐藏（`display: none`）。
- **≤640px**：缺陷表整体退化成记录块 —— `thead` 隐藏，每行变成 `26px | 1fr | auto` 的三列 grid，区域划分 `勾选+编号+等级 → 明细 → 来源`，边框由行分隔线改为每条一个方框（直角），来源以「来源 规则 security」的形式回到块底。

表单是横向的字段行：左侧 10.5px 等宽标签占固定列，右侧是输入区，中间一条竖线。这个"标签在左、内容在右、用线分栏"的模式在整站复用了四次（PR 标题、diff 粘贴、记录、字段组），它是底稿感的来源之一。

## Elevation & Depth

**无阴影。** 全站只有一处 `box-shadow`，是 `inset 0 0 0 1px rgba(168,52,42,0.28)` —— 用来给"从缺陷跳转过来时高亮的那一行代码"描一圈铅笔框，本质是描边而非投影。

深度靠三件事表达：纸色三级（Sheet → Leaf → Leaf Raised）、线宽两档（Rule / Rule Strong）、以及贴顶元素（标题栏 `sticky top: 0`、表头 `sticky top: 56px`）在滚动时压住内容。索引栏不使用阴影，用 `border-right: 1px solid var(--rule-strong)` 划界。

### Named Rules
**The Flat Paper Rule.** 任何组件都不许加投影。需要"浮起来"时，把背景换成更亮一档的 Leaf Raised，或加一条 1px Rule Strong 的边。

## Shapes

**全直角。** 没有 `border-radius`，没有圆角药丸，没有圆形徽标。所有容器、输入框、按钮、勾选框都是 0 圆角方框。勾选框是 11×11 的 1px 方框，勾选后画一条 1.7px 描边的手绘感对勾（SVG path，圆头圆角线帽）。

印章是一个 21px 等宽的方框，`border: 2px solid` + `inset` 描边，内部放 BLOCK / PASS / WARN 短词。它是全站唯一"图形化"的元素，也是唯一的记忆点。

分隔线语言：横向 1px 实线划行，虚线 `dashed` 只用于记录块内部的分段（来源区之上）。

## Components

### Buttons
- **Shape:** 直角（`0`），1px 实线边框或纯文字
- **Primary:** `--ink` 底 + `--leaf-raised` 字，`padding: 7px 16px`，12px 衬线。全站只有一个（发起审查 / 新审查）。
- **Ghost:** 透明底 + `--ink-soft` 字 + `--rule-strong` 边，11.5px，`padding: 7px 12px`，用于「选文件」「载入示例」「查看原文」。
- **Hover / Focus:** hover 只改边框色与背景 wash（`--accent-wash` / `--pencil-wash`），位移与放大一律不做；`:focus-visible` 是 `2px solid --accent` + `2px` offset，全站统一。
- **Disabled / Busy:** 降低不透明度到 0.5，光标 `progress`，不改变尺寸。

### Segments (模式与轮次)
- **Style:** 一组 0 圆角按钮嵌在 1px 边框里，选中项背景 `--leaf-raised` + 墨色字，未选中为 `--muted`。10.5px 等宽。
- **State:** `aria-pressed` 表达选中，不使用颜色以外的手段（不加勾、不加粗体）。

### Cards / Containers
- **Corner Style:** 直角
- **Background:** `--leaf`（区块）或 `--leaf-raised`（悬停/输入区）
- **Shadow Strategy:** 无（见 Elevation）
- **Border:** `1px solid --rule-strong` 为区块外框，`1px solid --rule` 为内部行分隔
- **Internal Padding:** 区块 `12px`–`16px`，表格单元 `9px 12px`

### Inputs / Fields
- **Style:** 透明或 `--leaf-raised` 底，无边框（靠字段行的分栏线定义边界），14px 衬线，`caret-color: --accent`
- **Focus:** 容器加 `--rule-strong` 边 + `:focus-visible` outline，不做发光
- **Error:** 文案用 `--pencil` 色，出现在字段下方，不改变输入框边框

### Navigation (底稿索引 A–E)
- **Style:** 左侧窄栏，每项是 `字母 | 名称 | 计数` 三列，10.5px 等宽字母 + 13.5px 衬线名称，项间 1px 横线
- **Default / Hover / Active:** 默认为 `--muted`；当前项左侧 2px `--accent` 竖条 + 墨色字（`aria-current="page"`）
- **Mobile:** 变成顶部横向滚动条，字母与名称并排，计数隐藏，`scrollbar-width: thin`

### Findings Table (signature)
五列：勾稽（52px）/ 底稿行（104px）/ 等级（56px）/ 明细与改法（弹性）/ 来源（96px）。表头 10.5px 等宽 + `white-space: nowrap`，`position: sticky; top: 56px`。**勾稽列是这套设计的核心**：每行一个可点的 11×11 方框，`aria-pressed` 表达状态，勾选集合按报告时间戳存 `localStorage`，区块标题旁实时显示「已核对 n/m」。勾选不是为了完成任务，是为了让用户在合上前确认自己看过每一条。

### Seal (signature)
印章 21px 等宽短词（BLOCK / PASS / WARN），2px 描边 + inset 描边形成双线，颜色随结论切换 `--pencil` / `--accent` / `--p1`。它是首屏唯一的"图形"，也是 PRODUCT.md 承诺的"先看到能不能合"。

## Do's and Don'ts

### Do:
- **Do** 用 1px 线（`--rule` / `--rule-strong`）组织一切分组；线是这套系统的主要结构。
- **Do** 让每条发现都带可点的引用编号（B-01）与真实行号，能对回代码原文 —— 这是产品承诺，也是视觉结构。
- **Do** 在 640px 以下把表格变成记录块，并保留「来源 规则 security」这一行；来源归因在窄屏不许丢。
- **Do** 把等宽体限制在行号、编号、文件名、字段标签、代码上。
- **Do** 用 `aria-pressed` / `aria-current` 表达状态，颜色只是第二重信号。
- **Do** 保持印章文字与结论一一对应：`block` / `pass` / `warn` 三态，不加第四种。

### Don't:
- **Don't** 加圆角。全站 `border-radius` 恒为 0。
- **Don't** 加投影或玻璃模糊。需要层次就换纸色或加线，不做 elevation。
- **Don't** 用 `text-transform: uppercase`；中文与 PR 标题会被毁掉。
- **Don't** 用渐变文字、glyph/emoji 当图标、或圆角框左侧色条这类"卡片化"手段。
- **Don't** 在 heading 上方加 kicker / eyebrow 小标签。
- **Don't** 用强调色填充大块区域；最大是 8% 的 wash，落在单行或单格。
- **Don't** 把勾稽做成装饰性对勾；它必须是可切换、可持久化、有计数的真实状态。
