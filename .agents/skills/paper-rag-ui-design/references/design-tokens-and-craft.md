# PaperRAG 视觉 Token 契约与设计工程精修规范

> 单一事实来源（`DESIGN.md` 风格契约）：供 `src/paper_rag/web/styles.css`、`src/paper_rag/web/review.css` 与 `browser_extension/popup/popup.css` 统一对齐，彻底终结「两套样式文件 + 60+ 散落硬编码色值 + 15 种零碎字号」的视觉漂移。

---

## 一、色彩与表面层次（暖米宣纸 × 三域语义色）

### 1.1 中性表面阶梯（用底色差替代多余边框）

| Token | 色值 | 用途 | 规则 |
|---|---|---|---|
| `--bg-canvas` | `#f7f5f0` | 主工作区画布底色 | 暖米宣纸底，长时阅读不刺眼 |
| `--bg-sidebar` | `#efece4` | 左侧导航栏 / 轻量辅助区 | 与主画布仅隔 1 条 `--border-hairline` |
| `--bg-surface` | `#ffffff` | 卡片、表格容器、弹窗、抽屉正文 | 承载高密度文字与交互控件 |
| `--bg-subtle` | `#f3f0e8` | 悬停底、表头、只读区块、次级输入底 | 严禁自创 `#faf9f6` / `#fcfbf8` 等近似杂色 |
| `--bg-hover` | `rgba(28, 25, 23, 0.055)` | 幽灵按钮/列表行/菜单项悬停 | 透明叠层，兼容任意浅色表面 |
| `--bg-active` | `rgba(28, 25, 23, 0.10)` | 按下态 | 保持触感反馈 |

### 1.2 线条与层次（原则 5：相邻区隔 ≤ 1 条）

| Token | 色值 | 用途 |
|---|---|---|
| `--border-hairline` | `rgba(28, 25, 23, 0.06)` | 侧栏分界、表行分隔、极轻内部分区 |
| `--border` | `rgba(28, 25, 23, 0.10)` | 卡片外沿、输入框、默认按钮边界 |
| `--border-strong` | `rgba(28, 25, 23, 0.18)` | 悬停边框、滚动条滑块、聚焦前过渡 |

> **边框精修规则**：避免卡片内再套带边框的子卡片；若需分组，优先用 `16px–20px` 留白或 `--bg-subtle` 底色差区隔，相邻两个区域之间最多出现 **1 条** 1px 线。

### 1.3 墨色层级与 WCAG AA 对比度门禁

| Token | 推荐值 | 在 `#ffffff` 对比度 | 在 `#f7f5f0` 对比度 | 在 `#efece4` 对比度 | 用途 |
|---|---|---|---|---|---|
| `--ink` | `#1c1917` | 17.49 : 1 (AAA) | 16.05 : 1 (AAA) | 14.81 : 1 (AAA) | 标题、正文、表格主列 |
| `--ink-secondary` | `#57534e` | 7.63 : 1 (AAA) | 7.00 : 1 (AAA) | 6.46 : 1 (AA+) | 副标题、次级标签、导航图标 |
| `--ink-muted` | `#6b655f` *(建议由 `#78716c` 微加深)* | 5.75 : 1 (AA) | 5.28 : 1 (AA) | 4.87 : 1 (AA) | 元数据、页码、时间戳、占位提示 |

> **关键发现**：现版 `--ink-muted: #78716c` 在 `--bg-sidebar: #efece4` 上对比度为 **4.06 : 1**、在 `--bg-canvas: #f7f5f0` 上为 **4.40 : 1**（均低于 WCAG AA 4.5:1 门槛）。微调至 `#6b655f` 可在保持暖灰气质的同时让三层背景全部稳过 WCAG AA 4.5:1。

### 1.4 三域语义色与状态色（克制使用）

| 域/状态 | 主色 Token | 柔底 Token | 悬停/深色 Token | 使用范围 |
|---|---|---|---|---|
| 理论文献库 | `--theory: #3b668c` | `--theory-soft: #edf3f8` | `--theory-strong: #2f5475` | 理论库标识、链接、主聚焦环、理论侧主 CTA |
| 一手资料库 | `--primary: #b45309` | `--primary-soft: #fef3c7` | `--primary-strong: #92400e` | 一手库标识、发言人名、只读/待同步温和提示 |
| 一手资料清洗 | `--cleaning: #0f766e` | `--cleaning-soft: #edf7f5` | `--cleaning-strong: #115d58` | 清洗工作台入口、校对采纳、音频进度条、清洗主 CTA |
| 成功 | `--success: #047857` | `--success-soft: #ecfdf5` | — | 仅用于瞬态完成反馈（3s 退场），正常列表不常驻绿灯 |
| 警告 | `--warn: #b45309` | `--warn-soft: #fffbeb` | — | 仅在需要用户行动时浮现（原则 3） |
| 危险/删除 | `--danger: #be123c` | `--danger-soft: #fff1f2` | `--danger-strong: #9f1239` | 仅用于不可逆删除、失败报错与原文删改对比 |
| 高亮匹配 | `--mark-bg: #fde68a` | — | — | 检索命中高亮、清洗差异定位（替代 `#f9df9c` / `#ffe5a4` 杂色） |

---

## 二、排印系统（把 15 种零碎字号收敛为 5 级标尺）

### 2.1 字体栈（零外部 CDN，纯本地系统字体）

```css
--font-sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
--font-serif: "Songti SC", "STSong", "Noto Serif SC", Georgia, serif; /* 仅用于长篇原文/引文摘录阅读模式，不混用于普通按钮 */
--font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; /* 仅用于时间码、快捷键、文件路径与 MCP 配置代码 */
```

### 2.2 严格 5 级字号阶梯

> 当前 `styles.css` 存在 15 种字号（`10 / 10.5 / 11 / 11.5 / 12 / 12.5 / 13 / 13.5 / 14 / 14.5 / 15 / 15.5 / 16 / 22 / 26px`）。优化时必须向以下 Token 收敛：

| Token | 尺寸 | 行高 | 字重 | 用途 |
|---|---|---|---|---|
| `--text-xs` | `12px` | `1.45` | `400 / 500` | 表头、元数据、时间码、快捷键提示、辅助说明（仅极少数角标/kbd 允许 `11px`，**绝不低于 `11px`**） |
| `--text-sm` | `13px` | `1.5` | `400 / 500 / 600` | 侧栏树、紧凑按钮、下拉框、表格正文、通知卡片 |
| `--text-base` | `14px` | `1.6` | `400 / 500 / 600` | 默认正文、表单输入、弹窗正文、检索摘要 |
| `--text-reading` | `15px` | `1.85` | `400` | 清洗工作台发言段、抽屉全文预览、引文对照（长文行宽控制在 `<= 68ch` 或舒适阅读栏宽） |
| `--text-title` | `16px` | `1.4` | `600` | 卡片 `<h2>`、弹窗标题、抽屉标题 |
| `--text-page` | `20px` | `1.3` | `700` | 页面主 `<h1>`（紧致字距 `-0.015em`）；总览 KPI 大数字单独用 `24px` + `tabular-nums` |

### 2.3 排印铁律（Vercel + Design Engineering Craft）

1. **数字一律等宽对齐**：所有文献计数、子库数量、页码、年份、批次数（`4/103`）、录音计时器、Token 统计必须加 `font-variant-numeric: tabular-nums;`。
2. **严禁悬停/选中时改字重造成跳动**：导航项、Tab、按钮在 `:hover` 时**不得**把 `font-weight: 400` 变成 `600`；若选中态需要加粗，优先用颜色/底色/左侧色条区分，或用 `text-shadow` / 固定宽占位避免相邻控件位移。
3. **中文混排呼吸感**：中文长文（访谈正文、AI 摘要、报错说明）行高 `1.75–1.9`，段落间距 `8–12px`；所有可能出现长文件名/英文 DOI/URL 的容器必须加 `min-width: 0; overflow-wrap: anywhere;`。

---

## 三、间距、控件高度、阴影、层级与动效标尺

### 3.1 间距与控件高度（高密度学术工作台）

```css
--space-1: 4px;
--space-2: 8px;
--space-3: 12px;
--space-4: 16px;
--space-5: 20px;
--space-6: 24px;

--control-xs: 26px;  /* 行内微操作、抽屉顶部操作 */
--control-sm: 30px;  /* 工具栏筛选器、紧凑按钮、左侧栏树节点 */
--control-md: 34px;  /* 标准按钮、主输入框、弹窗表单 */

--radius-sm: 6px;
--radius-md: 10px;
--radius-lg: 14px;
```

### 3.2 双层环境阴影（柔和贴纸质感，拒绝浮夸黑影）

```css
/* 轻量控件/选中胶囊 */
--shadow-sm: 0 1px 2px rgba(28, 25, 23, 0.06), 0 0 0 1px rgba(28, 25, 23, 0.04);
/* 主工作区卡片（接触影 + 环境漫射影） */
--shadow-card: 0 1px 2px rgba(28, 25, 23, 0.045), 0 4px 14px rgba(28, 25, 23, 0.03);
/* 浮层、菜单、通知中心 */
--shadow-popover: 0 4px 12px rgba(28, 25, 23, 0.08), 0 12px 28px rgba(28, 25, 23, 0.08);
/* 模态框、全局检索面板、抽屉 */
--shadow-modal: 0 8px 20px rgba(28, 25, 23, 0.10), 0 24px 48px rgba(28, 25, 23, 0.14);
```

### 3.3 统一 Z-Index 层级表（终结散落数字）

```css
--z-sticky: 10;           /* 吸顶表头、固定阅读栏头 */
--z-subpanel: 20;         /* 清洗页窄窗浮出访谈列表、行内浮选编辑条 */
--z-popover: 40;          /* 侧栏项目 ⋯ 菜单、下拉浮层 */
--z-drawer-backdrop: 50;  /* 文档详情抽屉遮罩 */
--z-drawer: 55;           /* 文档详情抽屉 */
--z-notification: 60;     /* 通知中心面板 */
--z-modal: 70;            /* 通用模态弹窗 */
--z-palette: 80;          /* ⌘K 全局检索面板（最高交互层） */
```

### 3.4 动效与焦点环

- **速度与曲线**：`--ease-out: cubic-bezier(0.22, 1, 0.36, 1);`，时长控制在 `140ms`（微交互/按钮/悬停）至 `200ms`（抽屉/弹窗显隐）。
- **显式属性**：只对 `background-color`, `border-color`, `color`, `opacity`, `transform` 做过渡，**绝不写 `transition: all`**。
- **减少动效兼容**：全站保留全局降级规则：
  ```css
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
      animation-duration: 0.01ms !important;
      animation-iteration-count: 1 !important;
      transition-duration: 0.01ms !important;
      scroll-behavior: auto !important;
    }
  }
  ```
- **统一焦点环**：所有可聚焦控件统一使用 `:focus-visible { outline: 2px solid var(--theory); outline-offset: 2px; }`（清洗页内用 `var(--cleaning)`），鼠标点击不出现丑陋黑框，键盘 Tab 清晰可辨。

---

## 四、`styles.css` 与 `review.css` 历史债务收敛清单

在后续迭代中，每次触碰相关区域时顺手完成以下收敛：

1. **消灭 `review.css` 硬编码色值**：
   - `#fcfbf8` / `#faf9f6` → `var(--bg-subtle)` 或 `var(--bg-canvas)`
   - `#e6f1ec` / `#f1f7f4` / `#e9f5f0` → `var(--cleaning-soft)`
   - `#134f45` / `#115d58` → `var(--cleaning-strong)`
   - `#8d4433`（校对删除原词）→ `var(--danger)` 或新增 `--diff-del: #9a3412`
   - `#f9df9c` / `#ffe5a4` → `var(--mark-bg)`
2. **清理 `styles.css` 遗留死代码**：核查 `/* Cleaning Workbench (v2 Reserved) */`（约 1702 行附近）等早期 v2 占位样式是否已被 `review.css` 取代，确认无引用后删除。
3. **统一滚动条策略**：复用同一套隐形轨道 + 悬停/滚动显形规则，避免 `styles.css` 与 `review.css` 出现两套不同粗细和颜色的滚动条。
4. **同步浏览器扩展弹窗**：`browser_extension/popup/popup.css` 与主工作台共享同一套暖米底色、三域色与对比度标准（`--ink-muted` 同步加深）。
