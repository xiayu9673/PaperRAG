# 个人rag知识库 — 项目上下文与开发分支归档

> 本文件归档项目结构与开发脉络，便于新的开发会话快速接续上下文。后续开启新对话时，直接引用 `@docs/PROJECT_CONTEXT.md` 即可恢复完整背景。

---

## 一、项目根目录与关键结构

当前正式版为 [v2.0.0](https://github.com/xiayu9673/PaperRAG/releases/tag/v2.0.0)，包含 [v1.1.1](CHANGELOG_2026-12-16_v1.1.1.md) 的检索和诊断改进。[本版记录](CHANGELOG_2026-12-16_v2.0.0.md)、[安装与升级](../安装与体验指南.md)、[使用指南](../USAGE.md)和[采集说明](../browser_extension/README.md)标明适用范围。较早的更新日志保留当期行为。

- **项目根目录**：`<项目目录>`
- **历史来源目录**：早期开发目录与迁移前目录均已迁出清理
- **核心配置文件**：`config.toml`、`config.example.toml`、`pyproject.toml`、`uv.lock`、`.gitattributes`
- **核心源码**：`src/paper_rag/`
  - `embedder.py`：`Qwen/Qwen3-Embedding-0.6B`（INT8 ONNX，1024 维，32K 上下文，懒加载 + 15 分钟闲置释放）
  - `reranker.py`：`BAAI/bge-reranker-v2-m3-int8`（INT8 ONNX，8K 上下文，可开关，懒加载 + 15 分钟闲置释放）
  - `parsers.py`、`chunker.py` 按页码标记切分 OCR 和 OXR 派生稿，保留原书页、PDF 页与行号。多页合并结果保留范围。默认长 PDF 从 50 页起分批，每批 30 页。
  - `pdf_tools.py` / `ris_importer.py`：整本地方志/专著目录读取与无损页码切分导入；Zotero/RIS 整夹批量导入与元数据自动写入
  - `oxr_client.py` / `local_ocr.py`：SoMark OXR 按需深度解析（<=8MB 自动切批、HTTP 413 拆批重试）与跨平台纯离线 OCR（macOS Apple Vision；Windows RapidOCR ONNX + WinRT OCR 兜底）
  - `platform_utils.py`：跨平台 OS 抽象层（资源管理器/Finder、回收站/废纸篓、原生文件夹选择器、Windows 文件锁重试、下载目录识别与 UTF-8 控制台）
  - `clipper.py`、`web_snapshot.py` 与 `browser_extension/` 支持知网、万方、维普、Google Scholar、PDF、学术元标签和可离线回看的静态网页。四个平台可逐篇编辑或批量采集，每批最多 20 篇。按安装目录核对插件来源，无需配对码。补齐公开图片需用户主动选择。
  - `llm_client.py` 支持 Gemini 和 Anthropic 原生接口、DeepSeek 与 OpenAI 兼容接口。`summary_batch.py` 处理选择范围、跳过策略、并发上限、取消与汇总。单篇及批量结果写入 `studio.db`，不改写原件。
  - `store.py` / `indexer.py`：双库 SQLite WAL + FTS5（`jieba`）+ 向量 RRF 混合检索与增量同步
  - `gap_diagnosis.py` 负责本地预览、全面诊断、快速抽样、停止和断点重试。`reading.py` 核对检索结果与源文件，按需返回命中处前后文。
  - 点左下角「通知中心」查看任务进度和操作提示。清洗完成提示约 3 秒后收起，仍可展开用量明细。普通完成消息可一并清理，需处理的消息单独关闭。
  - `studio_db.py`：持久化 `sub_kb_settings`、`gap_items`、`doc_annotations`、`ai_reports` 与清洗工作台的文稿、版本、进度和词表 `cleaning_rules` / `cleaning_proposals`
  - `review_core.py`、`review_text.py` 和 `review_rules.py` 处理原稿版本、发言段、词条、逐条审批与重定位。`review_index.py` 单独保存可重建的工作台确认稿索引。`review_export.py` 生成 Word 或 Markdown。
  - `review_text.py` 区分发言内容中的时间和录音定位标记。旧稿如受影响需研究者确认重新解析，旧的校对记录保留。单篇移除时由 `studio_db.py` 将校对历史、单稿词条及标注保存在本机 `review_trash` 表中，按项目、路径和内容摘要匹配恢复。删除整个项目会清理归档。
  - `review_index.py` 在检索前排除已被校对稿替代的原稿，跨索引统一候选排名，按设置重叠切分长发言。缺口诊断的项目范围以实际入选题录为准，保存前复核项目及目录身份。
  - `review_edits.py` 处理人工直接修正、同项目逐字匹配、确认与成组撤销。预览绑定原件和已有校对状态，原件或决定变化时拒绝提交。保存只改工作台草稿，逐稿确认后才更新研究索引。
  - 清洗词表按当前访谈、本项目、全局通用的顺序匹配。普通旧词条仍属本项目，发言人代号仅限本稿。全局词条保存在独立规则类型中，不携带来源项目和访谈路径。清洗模型接收全局词条需要单独勾选。
  - `review_jobs.py` 管理全文授权、费率、断点、跨段检查和按项目保存的执行记录。直接启动 Codex 时可指定模型和思考强度。
  - `review_policy.py` 先在本项目「政策与档案」中筛选可用依据，核对文件版本，将识别稿关联回原始 PDF。工作台本地参考与向助手或 API 发送档案摘录分开授权。
  - 清洗页和一手资料库通过 `materials.py` 在本机给出导入建议。确认前只预览，按文件核对项目与内容后再保存类型和子库。`doc_annotations.material_kind` 为空的旧记录继续兼容。同项目访谈归类由 `web_server.py` 协调文件、索引与校对记录的路径变更，保留文档编号和既有进度。
  - `review_web.py` 在通读中收集、合并定位到原文的候选关键词。校对后等待逐项审核，用户另行确认后才启动独立联网会话。只发送选定并确认的公开关键词，不接入清洗工具。政府及国际组织的来源链接需与网页工具记录匹配，核验结果只供人工核对。
  - `review_agent.py` 和 `review_mcp.py` 对接清洗助手。`paper-rag-review` 单独提供 7 个工具，不能批准建议或访问未授权的其他项目。`web/review.js` 仅在浏览器端播放录音。
  - `mcp_server.py` 提供 12 个工具。「MCP 接入」上方的自然语言指令默认请求完整模式，附加本机路径需主动勾选。下方手动配置默认折叠，模板默认通过 `PAPER_RAG_MCP_READ_ONLY=1` 关闭增量同步和写入缺口，保留 10 个查询工具。只读模式仍会返回原文。
  - `web_server.py` 和 `web/` 提供本地工作台。扩展与设置含浏览器文献采集、AI 模型接口、检索精排和 MCP 接入。
- **自动化测试**：`tests/test_rag_pipeline.py`、`tests/test_studio_and_v2.py`、`tests/test_model_cache.py`、`tests/test_p1_*.py`、`tests/test_p2_*.py`、`tests/test_opt_*.py`、`tests/test_audit_repairs.py`、`tests/browser_*_e2e.py`、`tests/test_release_copy.py`
- **打包与发布脚本**：`scripts/build_macos_app.py`（生成桌面与 `/Applications` 或 `~/Applications` 下的 `个人rag知识库.app` 及含 Homebrew 路径的 LaunchAgent）、`scripts/build_windows_app.py`（生成 `.ico` 图标、静默后台/Edge 单窗启动器及桌面/自启快捷方式，兼容 OneDrive 桌面）、`scripts/pack_macos_lite.py`（一键打纯净 macOS Lite / Full 完整离线安装包）、`scripts/pack_windows_lite.py`（一键打纯净 Windows Lite / Full 完整离线安装包）、`scripts/build_extension_icons.py`、`install.sh`、`install.ps1`、`双击安装.command`、`双击安装_Windows.bat`、`.github/workflows/ci.yml`（含双平台打包完整性、权限/编码与零隐私泄露护栏）、`.github/workflows/release.yml`（推送 `v*` 标签自动校验版本一致性、跑全量测试并同步 GitHub Releases 双平台 Full + Lite 安装包）
- **知识库与离线缓存**：`knowledge_base/`（含 `theory/`、`primary/`、`.index/`、`.cache/`）
- **归档文档**：
  - [产品极简设计原则与更新日志规则（迭代必读）](DESIGN_PRINCIPLES.md)
  - [v2.0.0 发布记录](CHANGELOG_2026-12-16_v2.0.0.md) · [批量采集验证](../tests/clipper_batch_cases.py) · [静默窗口验证](../tests/macos_window_lifecycle.m)
  - [v1.1.0 发布记录](CHANGELOG_2026-12-16_v1.1.0.md) · [三站采集验收](CLIPPER_PLATFORMS_2026-12-16.md)
  - [工作台与检索验证](../tests/browser_research_e2e.py) · [错误提示与恢复](../tests/browser_feedback_e2e.py) · [浏览器采集验证](../tests/browser_clipper_e2e.py)
  - [v1.0.4 发布记录](CHANGELOG_2026-12-16.md)
  - [2026-12-12 更新日志（v1.0.3 全面质量加固、Full/Lite 完整离线版发布与 8 项体验工程优化）](CHANGELOG_2026-12-12.md)
  - [2026-12-11 更新日志（v1.0.1 维护更新与 GitHub Releases 自动出包）](CHANGELOG_2026-12-11.md)
  - [2026-12-09 更新日志（v1.0.0 首个正式版本、主线合并与安全加固）](CHANGELOG_2026-12-09.md)
  - [2026-12-08 更新日志（浏览器采集、扩展中心与 Windows 10/11 跨平台适配）](CHANGELOG_2026-12-08.md)
  - [Windows 三阶段测试与验收指南](WINDOWS_TEST_GUIDE.md)
  - [2026-12-06 全天更新日志](CHANGELOG_2026-12-06.md)
  - [开源许可证（MIT）](../LICENSE)
  - [GitHub Releases 自动化出包与同步流水线](../.github/workflows/release.yml)
  - [初始架构实施计划](implementation_plan.md)
  - [早期交付记录](walkthrough.md)

---

## 二、版本与开发脉络

1. 初期版本建立独立的理论库和一手资料库，提供桌面工作台、MCP 服务、资料标注、缺口清单、分批解析和文字识别。
2. v1.0 系列加入 Windows 桌面安装、Full 与 Lite 两种安装包、覆盖升级配置保护和离线网页快照。v1.0.4 的配对流程仅适用于该旧版。
3. v1.1.0 采用插件本机目录直连，扩展到万方、维普和 Google Scholar。新增批量摘要、原生模型接口、地方志印刷页码、MCP 接入指令与手动配置。缺口清单不再分优先级。
4. [审计修复回归](https://github.com/xiayu9673/PaperRAG/actions/runs/49772029952)验证了挂载冲突、原件与识别稿保护、检索及错误恢复。发版时以最终提交的[双平台运行记录](https://github.com/xiayu9673/PaperRAG/actions/workflows/ci.yml)为准。

---

## 三、核心架构与安全护栏（后续开发务必遵守）

1. **资料与标注分开存储。** `theory.db` 和 `primary.db` 存放检索索引，`studio.db` 保留子库配置、缺口清单、标注与清洗状态。重建检索索引保留标注。
2. **区分内部项目和只读挂载。** 内部文件按用户指令移动或删除。只读挂载不改动外部原件，解除挂载会清理本机对应项目的检索与关联记录。拒绝目录重叠、同名挂载及通过链接误操作原件。
3. **说明外发范围。** 检索、精排和本地 OCR 在本机处理。云端 OXR 上传整份 PDF。AI 摘要发送题录和正文节选，缺口诊断会发送选题、题录、标签和入选范围内的缺口标题及所属子库，默认附上已有摘要，手写备注需另行勾选。分批汇总使用已有分析结果。需要联网的补图由用户勾选。
4. **引用先核对。** 检索时明确项目和子库范围。核对上下文、印刷页码和 PDF 页码，保留受访者原话。只读工具可以返回原文，不能代替外发授权。
5. **本地接口与密钥**　限制本地 Host 与跨站写入。切换模型服务或接口地址时重新填写密钥。请勿将本机配置、项目路径、个人资料和索引加入发布包。MCP 模板仅供本机使用。

---

## 四、后续规划与日志维护要求

- **Windows 10 / 11 跨平台适配与回归**：Windows 11 真机验收修复已于 `v1.0.0` 并入主线，覆盖升级自动重启旧后台已于 `v1.0.1` 修复，Full（内置约 1.1 GB 离线模型）/ Lite 双版本自动发布、Windows 安装向导第 4 步最多 3 次下载尝试与 PowerShell 语法/三平台全绿 CI 已于 `v1.0.2` / `v1.0.3` 发布；待补充 Windows 10、整机重启自启、全新系统依赖补装以及安全加固在 Windows 真机上的回归。
- **全面功能测试与优化审计（已随 `v1.0.2` / `v1.0.3` 正式发布）**：7 项 P0 严重缺陷、25 项 P1 缺陷、24 项 P2 边界/体验缺陷与 8 项体验与工程优化（含对齐《产品极简设计原则》的「文献与资料检索」统一、加载反馈、增量同步/长 PDF 衔接优化、MCP 分页、LaunchAgent PATH 与双平台 CI 打包护栏）已全部落地并随 `v1.0.3` 同步发布至 GitHub Releases。
- **浏览器采集**　已完成[三站适配](CLIPPER_PLATFORMS_2026-12-16.md)与快照补图。仍需在有权访问的环境复验万方真实题录、高校 WebVPN、验证码下载及受限图片反馈。
- **一手资料清洗**　v2.0.0 已接入本机规则、全文模型校对和助手领取。按照真实环境记录账号接入、额度和专家评估，后续扩展字幕、无时码对齐与通用 MCP 版本选择。
- **AI 与 MCP**　Gemini、Anthropic、批量摘要及 MCP 配置复制已纳入 v1.1.0。保留 OpenAI 兼容接口、本地检索、精排和 OCR。真实模型账号、价格及服务端限制应在有授权的环境另行验证。
- **产品自检与更新日志**　每次更新后按[产品设计原则](DESIGN_PRINCIPLES.md)的 11 问自检，特别检查失败提示和重试流程。将变更记入当期日志，逐项核对软件内文案与 GitHub 说明，记录已修正、无需改动或待同步的内容。按[第三节规范](DESIGN_PRINCIPLES.md#三更新日志编写与维护规则)保留「待后续更新内容（Roadmap）」并滚动核对上一期未完成事项。
