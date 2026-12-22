# 个人rag知识库 v2.4.0 · Zotero 风格全屏阅读器、阅读笔记与桌面阅读体验升级

2026 年 12 月 22 日 · v2.3.2 正式发布后的深度阅读体验与桌面端交互升级版。[正式版 v2.4.0](https://github.com/xiayu9673/PaperRAG/releases/tag/v2.4.0) · [v2.3.2 更新记录](CHANGELOG_2026-12-21_v2.3.2.md) · [使用指南](../USAGE.md)

> **v2.4.0 发布重点。** 本版围绕「文献与一手长文本沉浸式精读」完成全链路升级：内置 100% 本地离线的 Mozilla `PDF.js` 阅读引擎与统一全屏精读模式，彻底移除系统原生 PDF 底部 4 枚半透明浮层与无效下载键；PDF 与 Word / Markdown / TXT / OCR 全文均补齐目录大纲、`⌘F` 页内高亮查找与划词直出「保存摘录 / 编码」；右侧详情栏新增自动保存的「阅读笔记」与一键折叠按钮；同步落地全局省略号悬停展开全文、不受 WebKit 缺陷影响的默认隐形覆盖滚动条，以及 macOS 绿灯原生全屏 / Windows 最大化启动。

## 一、新功能与核心能力升级

- **100% 离线 Mozilla `PDF.js` 内核与 Zotero 风格 PDF 阅读器**：
  - 在 `src/paper_rag/web/vendor/pdfjs/` 打包 Mozilla `pdfjs-dist@4.10.38` 离线构建（含中文 `cmaps/*.bcmap` 与 `standard_fonts/`，零外部 CDN、零构建步骤），`web_server.py` 显式注册 `.mjs → application/javascript` 并注入缓存破坏版本号，`scripts/check_package.py` 纳入发版包完整性校验。
  - 彻底替代 `<iframe src="...pdf">`，消除 macOS `WKWebView` 底部 4 枚半透明悬浮按钮与失效下载按钮；顶部工具栏统一集成目录大纲、缩放（全屏默认 `150%`，`适合宽度` 上限收敛于 `150%` 防止宽屏过度放大）、**Zotero 风格页码显示与输入跳转**（含印刷页标签时同步显示逻辑页与物理页），以及 `⌘F` 页内半透明暖金高亮查找与上下跳转。
  - 支持页面虚拟化按需渲染、远页画布显存回收，以及损坏/加密 PDF 可行动中文兜底卡片（支持「用系统打开」或回退原生预览）；划词可直接触发「保存摘录 / 编码」，影印页核对联动精确跳页。
- **Word / Markdown / TXT / OCR 全文与文本切片全屏能力对齐**：
  - 后端 `/api/file/preview` 新增 `preview_outline` 字段，自动提取 Word Heading 样式标题与精确字符偏移；前端融合 Word 标题、Markdown `#` 标题、中文章节（`一、…` / `（一）…` / `第X章`）、田野调研编年日期（如 `2026-07-22`）及访谈人标记（如 `◆ 姚富坤`）与文本切片卡片，在全屏左侧提供可折叠目录大纲与零 DOM 污染平滑跳转。
  - 补齐 `🔍` 页内关键词查找（`⌘F` 呼出、暖金高亮、命中计数、上/下一处跳转、`Esc` 关闭即无损还原原文纯文本）与 `⌘+ / ⌘- / ⌘0` 快捷字号调节；精炼超 12 万字长文档提示横幅文案。
- **独立持久化「阅读笔记」区（支持 `+ p.N` 页码插桩与备份兼容）**：
  - 在 `studio_db.py`、`web_server.py` 与 `backup.py` 新增 `doc_annotations.reading_note` 字段（自动平滑迁移，旧版备份向后兼容，新版完整/轻量备份自动保留）；全屏右侧「保存标注」下方原空白区域改造为全高「阅读笔记」编辑区，支持失焦/停顿 1 秒自动保存、`⌘S` 立即保存及 PDF 阅读态一键 `+ p.当前页` 插入页码标记。
- **全局省略号悬停展开全文**：
  - 在 `app.js` 与 `styles.css` 新增轻量级事件委托浮层 `#global-overflow-popover`，软件内任意被省略号截断的标题、路径、目录条目、子库名或表格文案，鼠标悬停约 `110ms` 后自动弹出暖纸浮层显示完整原文，移开、滚动或点击即复原，并暂存原生 `title` 防止双重提示叠加。
- **桌面应用默认全屏启动**：
  - macOS（`scripts/PaperRAGDesktop.m`）首次启动后自动触发 `[self.window toggleFullScreen:nil]` 进入 macOS 绿灯独立全屏空间（保留「窗口 → 进入全屏 `⌃⌘F`」，退出绿灯全屏后还原为居中 `1360×880` 窗口）；Windows（`scripts/PaperRAGDesktop.cs`）主窗口默认以 `FormWindowState.Maximized` 最大化启动。
- **延续 v2.3 全系列核心能力**：保留 Apple Silicon 本地向量化提速与批量/自动本地离线 OCR、十阶段质性分析工作台、研究证据、单稿清洗质量评测、跨访谈七类语义判别、本机半自动脱敏、阿里云千问 / 腾讯云语音识别 / 豆包 2.0 实测转写及本机钥匙串 / Windows DPAPI 安全凭据持久化、SRT / VTT / JSON 字幕与「打点校准」、扫描件「定位影印页」、知网 / 万方 / 维普 / Google Scholar 批量采集（每批最多 20 篇）、全面诊断与快速诊断（默认附上已有 AI 摘要，手写备注按需勾选）、「复制原文及出处」、左下角「通知中心」、Claude Code / DeepSeek Harness 等助手接入（支持 `edition="confirmed"`），以及 macOS 原生应用与 Windows 10 / 11 WebView2 原生窗口（支持 `-CompatBrowser` 切换 Edge / Chrome 兼容模式）。

## 二、界面与交互精简

- **全屏入口就近收敛与防误触**：移除普通抽屉顶栏原有「系统打开 / 宽屏 / 全屏阅读」并排入口，将 PDF 的「全屏阅读」放至中部 `🔍` 查找按钮右侧（`🔍` 相应左移），将 Word / 文本 / 切片的「全屏阅读」放至标签栏「编码」按钮右侧（「保存摘录」与「编码」相应左移，三者等高齐平）；全屏右侧详情栏把 `✦ 生成 AI 摘要` 下移第二行防止双击误触，并在原右上角新增快捷折叠侧栏按钮（`#btn-inspector-collapse`）。
- **全屏 `Esc` 分层退出与 3 秒轻提示**：进入全屏自动聚焦阅读区并在左上角弹出「按 `Esc` 退出全屏阅读」轻提示（3 秒后自动淡出）；按下 `Esc` 按「关闭页内查找栏 → 退出全屏返回抽屉 → 关闭抽屉」三层优雅退场。
- **根级无意义滚动条清理与 WebKit 兼容隐形覆盖滚动条**：将 `html, body` 与 `.doc-drawer` 锁定 `overflow: hidden` 且主框架改用 `height: 100%`，根除普通抽屉与全屏最右侧的通高原生滚动条；为 PDF 与 Word/文本全屏阅读区接入轻量 DOM 覆盖滚动条（`.pr-vscroll`），绕过 Apple WebKit 动态切换 `::-webkit-scrollbar-thumb` 不重绘的引擎限制，实现真正的「静止默认隐形、滚动或悬停右缘即现、支持滑块拖拽与点击跳转」。

## 三、稳定性与回归验证

- **全链路自动化回归与发版门禁**：补齐 `tests/test_opt_frontend.py`（PDF/Word 工具栏布局、`Esc` 三层退场、左上角 3 秒提示、侧栏快捷折叠、文本大纲/查找、隐形滚动条与桌面全屏启动）、`tests/test_p1_web_security.py` / `tests/test_p2_web.py`（`.mjs` MIME 与 `reading_note` 持久化/兼容）及 `tests/macos_window_lifecycle.m`、`tests/test_macos_qualitative.py` 原生窗口测试。
- **全套实机与多场景验收**：
  - [x] **PDF 真实长文献实机验收**：91 页扫描 OCR 文献与 84 页带图范文全屏 `150%` 渲染、页码跳转、`⌘F` 暖金高亮、划词摘录、阅读笔记 `+ p.N` 自动保存均正常。
  - [x] **Word 12 万字田野编年实机验收**：自动生成 85 条日期与访谈人可跳转目录、页内查找「费孝通」（`1 / 62`）与 `Esc` 无损还原纯文本、DOM 隐形滚动条滚动显现与 1 秒自动淡隐均 0 报错。
  - [x] **CSS 静态审计、本机 `.app` 重签与四包校验**：`audit_ui_css.py` 0 问题、全量 pytest 回归通过、`/Applications/个人rag知识库.app` 严格签名通过、macOS / Windows Full & Lite 升级包清单校验通过。

## 四、待后续更新内容（Roadmap）

- [ ] **Windows 10 / 11 实机长期复测**：持续跟进 Windows 最大化原生窗口启动、阅读器滚动条拖拽、WebView2 与 Edge / Chrome 回退及升级迁移体验。
- [ ] **混合型图文 PDF 按页补扫**：探索对「已有清晰文字层但夹杂少量扫描附件页」的 PDF 仅补识别无文字页并与原文字层融合，进一步减少整本重扫成本。
