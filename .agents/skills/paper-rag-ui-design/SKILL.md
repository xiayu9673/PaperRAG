---
name: paper-rag-ui-design
description: >-
  个人rag知识库（PaperRAG）专属 UI/UX 优化与界面设计工作流。用于对工作台（总览、子库文献表、双库检索台、一手资料清洗三栏工作台、文档详情抽屉、全局检索面板、设置弹窗、通知中心）与浏览器采集插件进行视觉降噪、信息架构梳理、CSS Token 统一、交互精修、窄窗与无障碍体检及零构建前端落地。每当用户要求优化 PaperRAG 界面、重构布局、收敛按钮与控件、审计 UI 一致性或新增前端视图/弹窗时触发。
---

# PaperRAG UI 设计与界面精修工作流

本 Skill 将三类能力熔炼为面向 **PaperRAG（零构建原生 HTML/CSS/JS 桌面学术工作台）** 的可执行界面工程规范：

1. **项目宪法**：严格服从 [DESIGN_PRINCIPLES.md](../../../docs/DESIGN_PRINCIPLES.md) 的 14 条产品极简设计原则与 14 问自检清单。
2. **GitHub 与设计工程社区精华**：吸收 `pbakaus/impeccable`（精准操控动词 + 确定性规则审计）、Vercel Web Interface Guidelines（零悬停字重抖动、`tabular-nums`、显式焦点环、克制边框与层级）、Linear/Raycast/Obsidian/Zotero/Primer（高密度桌面知识库渐进披露、双层环境阴影、语义 Token 单一事实来源）。
3. **三视角分工精髓**（提炼自「UI 设计全栈专家团」，剔除冗余中转仪式与 React/Next.js 错配栈）：以「视觉与减法架构 → 体验与全状态架构 → 零构建前端落地与验证」三阶段把关，要求量化数值、明确「避免清单」、不得擅自偏离已定契约。

---

## 一、美学定位与不可违背的项目铁律

- **视觉气质**：「暖米宣纸 × 学术精工桌面工作台」——沉静、耐读、克制、零营销感。
  - 画布为暖米宣纸（`#f7f5f0` / 侧栏 `#efece4` / 卡片 `#ffffff`），严禁套用深色霓虹渐变、紫色 AI 发光、营销 Hero 横幅或卡片套卡片的「AI 样板间」套路。
  - 三域语义色各司其职：理论文献库 **雾霾钢蓝** `#3b668c`、一手资料库 **暖琥珀** `#b45309`、一手资料清洗 **松石青** `#0f766e`；正常状态不亮红/黄灯。
- **技术硬约束（零构建本地主权）**：
  - 范围：`src/paper_rag/web/{index.html,styles.css,review.css,app.js,review.js}` 与 `browser_extension/popup/*`。
  - 严禁引入 Node 构建链、CSS 框架或外部字体/图标 CDN（保证离线可运行与 16 项无 Node 前端测试通过）。
  - 兼容 macOS 原生 `WKWebView`、Windows 桌面窗与 Chromium/Edge；修改 DOM 前先核对 `tests/browser_*_e2e.py` 与 `tests/test_*frontend*.py` 依赖的 ID/选择器。

---

## 二、六大精准优化模式（按任务选用）

接到 UI 优化请求时，先判断当前需要哪种模式（可组合），避免「随便美化一下」导致越改越乱：

| 模式 | 目标 | 适用场景 |
|---|---|---|
| **`audit`** | 量化体检，按 **P0（阻塞/违背原则/对比度不及格）→ P3（微精修）** 分级列清单 | 优化前摸底、合并前验收 |
| **`critique`** | 按 14 原则 × Nielsen 10 启发式评估信息架构与操作阻力，找出最高杠杆改动 | 功能膨胀、用户觉得「乱/不好找」 |
| **`quieter`** | **做减法**：砍同义标签、收敛按钮墙、合并多余分割线、隐藏低频项进 `⋯` 或设置 | 工具栏拥挤、卡片噪音高、告警泛滥 |
| **`layout`** | 重排主次空间、三栏/抽屉/弹窗比例、渐进披露与 `850/940/1024/1360px` 窄窗适配 | 清洗页挤占、总览/检索栏过重、弹窗溢出 |
| **`typeset`** | 收敛字号阶梯、强化中文长文行高与列宽、`tabular-nums` 对齐数字、消除 hover 抖动 | 表格/卡片层级模糊、字号散乱、数字跳动 |
| **`polish`** | 光学对齐、1px 细线与双层环境阴影、140–220ms 阻尼过渡、键盘焦点环、滚动条隐形 | 视觉已收敛后的临门一脚质感升级 |

---

## 三、三阶段执行工作流（默认单代理串行把关；整站重构可分阶段确认）

### Phase 0：确定性基线体检（先量再改）

动手改任何一行 CSS/HTML 前，必须先运行静态审计脚本并查阅目标文件：

```bash
python3 .agents/skills/paper-rag-ui-design/scripts/audit_ui_css.py
```

同步通读 [DESIGN_PRINCIPLES.md](../../../docs/DESIGN_PRINCIPLES.md)，确认本次改动涉及的视图、弹窗和现有 Playwright 回归钩子。

### Phase 1：视觉与减法架构（Visual & Restraint Lens）

按 [references/design-tokens-and-craft.md](./references/design-tokens-and-craft.md) 产出简明的**视觉变更契约**（必须含具体数值与「避免清单」，不写空洞形容词）：

1. **先做减法**：逐条对照原则 1（一事一表）、3（告警克制）、4（首屏聚焦）、5（相邻区隔 ≤ 1 条线），列明本次**删除/合并/折叠**哪些控件或装饰。
2. **Token 统一**：新增或修改的所有颜色、字号、圆角、阴影、层级一律引用 `:root` 语义变量；顺手清理改动区域内的硬编码十六进制色值（重点消灭 `styles.css` 与 `review.css` 各自为政的散落色值）。
3. **排印收敛**：把字号严格收敛到 5 级阶梯（`12 / 13 / 14 / 16 / 20–22px`，微辅助提示偶用 `11px`），所有计数、年份、页码、计时器、用量、进度加 `font-variant-numeric: tabular-nums`；严禁 hover/active 时改变 `font-weight` 引起布局抖动。
4. **对比度门禁**：正文与次要/弱化文字在 `#f7f5f0` / `#efece4` / `#ffffff` 上须满足 WCAG AA `≥ 4.5:1`，边框与交互控件 `≥ 3:1`。

### Phase 2：体验与全状态架构（UX & State Lens）

按 [references/ux-audit-and-workbench-patterns.md](./references/ux-audit-and-workbench-patterns.md) 补齐信息架构与边界态设计：

1. **渐进披露分层**：
   - 首屏常驻：只留高频核心操作与真实内容；每个视图/卡片头部至多 **1 个主 CTA（`btn-primary`）**。
   - 行内/段内操作：像清洗页发言段一样，次要操作在 hover / focus-within 时浮现（触屏 `@media (hover: none)` 常显）。
   - 低频与破坏性操作：统一收进 `⋯` 菜单或「扩展与设置」弹窗，不把工具栏铺成按钮墙。
2. **七态完整性检查**：凡涉及交互改动，必须明确并验收以下全部状态——**空态、加载/实时进度态、部分完成态、可行动报错态（原则 10）、只读外部挂载态（原则 8）、窄窗态（850px / 940px 宽 & 820px 矮屏）、纯键盘焦点态**。
3. **无障碍与防错**：
   - 状态绝不只靠颜色区分，必须配明确中文文案或图标语义。
   - 弹窗/抽屉/检索面板须支持 `Esc` 关闭、明确 `:focus-visible` 焦点环、关闭后归还焦点、内部可滚且禁止横向溢出；**多页签弹窗须锁定统一宽高并预留稳定滚动条槽（`scrollbar-gutter: stable`），确保切换任意页签时弹窗外框、页签栏与底栏坐标零跳动**。
   - 外连 AI、删除内部项目与移除外部只读挂载的安全边界必须在视觉上清晰区隔，不可弱化确认步骤。

### Phase 3：零构建前端落地与双重验证（Vanilla Engineering & Verification Lens）

1. **代码卫生**：
   - 显式声明过渡属性（如 `transition: background-color 160ms cubic-bezier(0.22, 1, 0.36, 1), border-color 160ms ease`），**严禁 `transition: all`**。
   - 尊重 `@media (prefers-reduced-motion: reduce)`。
   - 优先使用原生 CSS Grid / Flex / `clamp()` / `:has()` / `min(100%, ...)`，避免用 JS 测量尺寸引发回流抖动；避免出现嵌套双滚动条。
   - 不滥用 `!important`；`review.css` 与 `styles.css` 共用 `:root` Token 与层级变量（`--z-*`）。
   - 不随意更改 `index.html` 中已被测试或 `app.js` / `review.js` 绑定的元素 ID；若必须调整结构，同步核对 JS 事件绑定与测试断言。
2. **四重验收门禁（缺一不可）**：
   - **静态审计复跑**：再次运行 `python3 .agents/skills/paper-rag-ui-design/scripts/audit_ui_css.py`，确认零新增 P0/P1 违规，硬编码与字号债务净减少。
   - **自动化回归**：运行前端与相关测试（如 `.venv/bin/pytest tests/test_p1_frontend_and_ext.py tests/test_p2_frontend_and_ext.py tests/test_opt_frontend.py tests/test_feedback.py`；涉及关键流程时跑对应 `tests/browser_*_e2e.py`）。
   - **多视口真实渲染核查**：在真实浏览器或 Playwright 中核查 `1360×900`、`1024×820`、`940×820`、`850×760` 视口——确认左侧栏在 `820px` 高时零滚动全显、无横向溢出、弹窗按钮不掉出屏幕、左下角双入口等宽且字全显。
   - **原则 11 与 14 问终审**：逐条过完 `docs/DESIGN_PRINCIPLES.md` 的 14 问清单；若改动了按钮名称、入口位置或默认行为，同步核对软件内文案、工作日志与 README/使用指南。

---

## 四、绝对禁止的 Anti-Slop 红线

- ❌ 禁止把营销页思维（Hero 大横幅、装饰性眉标 Eyebrow、无交互胶囊标签墙、序号前缀 `01/02`、假状态点）带入学术工作台。
- ❌ 禁止为了「好看」暴露底层工程词（如 `studio.db`、`RRF 0.0156`、`Chunk #12`、`.oxr.md`、`SQLite`）。
- ❌ 禁止卡片套卡片、双分割线堆叠、在主导航栏放未实现功能的空壳占位。
- ❌ 禁止引入外部 Google Fonts / CDN 图标库 / 前端打包工具。
- ❌ 禁止把 `transition: all` 或 hover 改 `font-weight` 写进样式表，或让多页签弹窗仅锁宽度不锁高度导致切页骤缩跳动。
- ❌ 禁止只改桌面宽屏 `1440px` 而不验 `850px / 940px` 窄窗与 `820px` 矮屏。

---

## 五、按需查阅的参考文档

- 视觉 Token 契约、对比度校验表、字号/间距/阴影/层级标尺与 `styles.css + review.css` 收敛清单：[references/design-tokens-and-craft.md](./references/design-tokens-and-craft.md)
- 13 原则 × Nielsen 启发式映射、PaperRAG 各视图与工作台逐项减法/重构蓝图、七态矩阵与无障碍清单：[references/ux-audit-and-workbench-patterns.md](./references/ux-audit-and-workbench-patterns.md)
- 确定性 CSS/HTML 静态审计脚本：[scripts/audit_ui_css.py](./scripts/audit_ui_css.py)
