# 个人rag知识库 v2.3.2 · Apple Silicon 提速、批量离线 OCR 与全站界面精修

2026 年 12 月 21 日 · v2.3.1 正式发布后的性能、入库效率与界面一致性升级版。[正式版 v2.3.2](https://github.com/xiayu9673/PaperRAG/releases/tag/v2.3.2) · [v2.3.1 更新记录](CHANGELOG_2026-12-21_v2.3.1.md) · [使用指南](../USAGE.md)

> **v2.3.2 发布重点。** 本版整合三项高感知体验升级：解除 macOS LaunchAgent 后台能效核限速并调优 Apple Silicon ONNX 线程（本地向量化实测提速约 4.5–5 倍、零向量漂移）；新增短纯扫描件同步自动本地离线 OCR（识别不足自动回退「需检查」并建议云端 OXR）与面向大部头扫描书的「批量离线 OCR」排队工作流；统一全站 158 处单行下拉框外观与等高对齐，同步完善「增量同步双库」防重合并、顶部待检查跨库分布与轮切、政策与档案「无需清洗」筛选展示及 8 处过长输入框占位文案。

## 一、新功能与核心能力升级

- **macOS Apple Silicon 本地向量化与离线引擎 4.5–5× 提速**：
  - 将 `scripts/build_macos_app.py` 生成的 LaunchAgent 配置项 `"ProcessType"` 从 `"Background"` 升级为 `"Interactive"`，解除 `launchd` 在 Apple Silicon（M1–M4）上将后台进程压制到能效核节流态（`PRI = 4T`）的限制，本地向量化、BGE 精排、PDF 解析与离线 OCR 均可调用性能大核（P-cores）。
  - 在 `src/paper_rag/embedder.py` 新增 `_recommended_onnx_threads()`，在 macOS `arm64` 下按物理核心数自适应配置 `intra_op_num_threads = min(8, max(4, cpus - 2))`（如 10 核 M4 为 8 线程，固定预留 2 核不卡顿）并设 `inter_op_num_threads = 1`，与既有索引向量 100% 逐位一致（零漂移）；Windows / Linux / Intel Mac 保持 `0` 由 ONNX Runtime 自动识别物理核心。
- **短纯扫描 PDF 同步自动本地离线 OCR（带质量校验与 OXR 回退）**：在 `[parsing]` 配置与增量同步流程中默认开启安全阈值自动识别（可写目录、总页数 `≤ 30` 页且扫描页占比 `≥ 80%`，支持通过 `auto_local_ocr_enabled` / `auto_local_ocr_max_pages` 调节）：同步时自动调用本机免费离线 OCR 生成 `.ocr.md` 并当场入库可检索；若识别失败或页均有效字数不足（默认 `< 20` 字/页），自动清理空/无效 `.ocr.md`、保留「需检查」提醒并明确建议改用云端 OXR 深度解析。
- **批量本地离线 OCR 排队工作流**：新增 `LocalOcrBatch` 与 `POST /api/ocr/batch`、`POST /api/ocr/batch/{task_id}/cancel`，面向几十至数百页的大部头扫描专著与村志提供一键勾选排队、逐份串行离线识别与即时入库；通知中心实时展示页级进度并支持「停止后续识别」，只读外挂目录严格拒绝写盘（403）。
- **新增「无需清洗」前端筛选选项**：在一手资料列表的清洗状态下拉框中新增「无需清洗」项，方便集中查看「政策与档案」、田野笔记、会议纪要等非访谈清洗流程材料，底层数据库与「权威参考」核对契约保持不变。
- **延续 v2.3 完整质性分析与云端语音转写能力**：保留十阶段质性分析工作台、研究证据、单稿清洗质量评测、跨访谈七类语义判别、本机半自动脱敏、阿里云千问 / 腾讯云语音识别 / 豆包 2.0 实测转写及本机钥匙串 / Windows DPAPI 安全凭据持久化、SRT / VTT / JSON 字幕与「打点校准」、扫描件「定位影印页」、知网 / 万方 / 维普 / Google Scholar 批量采集（每批最多 20 篇）、全面诊断与快速诊断（默认附上已有 AI 摘要，手写备注按需勾选）、「复制原文及出处」、左下角「通知中心」、Claude Code / DeepSeek Harness 等助手接入（支持 `edition="confirmed"`），以及 macOS 原生应用与 Windows 10 / 11 WebView2 原生窗口（支持 `-CompatBrowser` 切换 Edge / Chrome 兼容模式）。

## 二、界面与交互精简

- **全站 158 处单行 `<select>` 外观与等高统一**：在 `styles.css` 落地全局 `select:not([multiple]):not([size])` 统一规则（`-webkit-appearance: none; appearance: none;` + 自定义单向箭头），并清理 8 份 CSS 中覆盖下拉箭头的 `background:` 简写；锁定文献表工具栏 `.table-toolbar` 与弹窗表单 `.modal-form` 输入框及下拉框精确等高 `34px`，彻底消除 macOS 下「全部清洗状态」「上级编码」「归入问题或论点」等下拉框矮一截的问题。
- **顶部「需检查」横幅显示跨库分布并支持轮切**：当理论库与一手项目同时存在待检查资料时，顶部横幅直接标出各库分布（如 `（理论库 3 · 江村 21）`），并在待检查筛选态再次点击「查看需检查的资料」时自动轮切到下一个含待检查文件的库/项目。
- **按需浮现的「批量离线 OCR」与「政策与档案」状态减噪**：文献表工具栏仅在当前可写范围存在待识别扫描 PDF 时浮现 `批量离线 OCR（N）` 按钮，平时零占位；「政策与档案」及其下级目录在列表中统一以中性灰展示「无需清洗」，避免扫描件同时出现红黄告警与绿色「已核验」的歧义。
- **导入位置栏留白与 8 处过长占位文案精简**：为 `#primary-upload-target` 增加 `10px` 底部间距，不再紧贴下方虚线导入框；精简文献表筛选框（`筛选标题、作者、标签…`）、快速记缺口框、双库检索框、`⌘K` 全局检索、项目重命名、AI 模型名及千问业务空间等 8 处易截断 `placeholder`，完整示例收进悬浮提示。

## 三、稳定性与问题修复

- **「增量同步双库」前后端同范围防重合并**：修复上传向量化期间重复点击侧栏/横幅同步按钮或刷新后再点导致通知中心堆积多张「增量同步双库 · 排队等待中」卡片的问题；后端 `api_sync` 按 `(kb, project, force)` 单飞合并并返回 `already_running: true`，前端 `runSync` 结合本地活跃集合与服务端 `state.tasks.active` 防重提示，且避免 `renderSyncBanner()` 刷新覆盖忙碌按钮文案。
- **实测排除两项 ONNX 伪优化并在源码留档**：在 Apple M4 + `onnxruntime 1.32.0` 实测确认，对 `Qwen3-Embedding-0.6B-ONNX`（INT8）启用 `CoreMLExecutionProvider` 会因 0 维空 KV Cache 张量直接崩溃，而跨片段长度分桶不仅对均匀分块提速微弱还会因动态激活量化导致向量偏移（余弦相似度降至 `0.9608–0.9820`），均已在 `embedder.py` 明确规避与注释说明。
- **全链路自动化回归补齐**：新增 macOS `ProcessType == "Interactive"`、多平台 ONNX 线程数、并发同范围同步合并、短扫描件自动本地 OCR（成功 / 低质量回退 OXR / 超页跳过）、批量离线 OCR 队列与只读拦截、顶部横幅跨库轮切、以及政策档案「无需清洗」筛选等自动化测试。

## 四、快速验收清单

- [x] **Apple Silicon 实机提速与零漂移验收**：本机重载 `LaunchAgents` 后优先级由 `PRI = 4T` 升至 `PRI = 31`、8 线程满速运行，同批真实分块向量与旧库最大分量差 `0.00e+00`。
- [x] **批量离线 OCR 真实长书验收**：本机对「江村」20 本扫描 PDF（含百页以上专著）一键排队执行本地离线 OCR，实时逐本入库、通知中心进度正常且无并发冲突。
- [x] **全站多视口 UI 验收**：在 `1440×900`、`1200×820`、`940×820` 核验 `#primary-upload-target` 间距 `10px`、工具栏与弹窗表单 `34px` 等高对齐、全站筛选与输入框零截断，17 份 CSS 静态审计全绿。
- [x] **离线全量回归与打包自检**：全量 pytest 离线回归、`node --check`、`install.sh` / `install.ps1` 检查以及 macOS / Windows 升级包清单核验全部通过。

## 五、待后续更新内容（Roadmap）

- [ ] **Windows 10 / 11 实机长期复测**：持续跟进 Windows DPAPI 凭据读写、RapidOCR 批量识别性能、WebView2 与 Edge / Chrome 回退及升级迁移体验。
- [ ] **混合型图文 PDF 按页补扫**：探索对「已有清晰文字层但夹杂少量扫描附件页」的 PDF 仅补识别无文字页并与原文字层融合，进一步减少整本重扫成本。
