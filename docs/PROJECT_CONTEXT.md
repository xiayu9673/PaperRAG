# 个人rag知识库 — 项目上下文与开发分支归档

> 本文件归档项目结构与开发脉络，便于新的开发会话快速接续上下文。后续开启新对话时，直接引用 `@docs/PROJECT_CONTEXT.md` 即可恢复完整背景。

---

## 一、项目根目录与关键结构

当前正式版为 [v2.1.1](https://github.com/xiayu9673/PaperRAG/releases/tag/v2.1.1)。[本版记录](CHANGELOG_2026-12-19_v2.1.1.md) · [安装与升级](../安装与体验指南.md) · [使用指南](../USAGE.md)

> **[v2.3.0 测试分支](CHANGELOG_2026-12-20_v2.3.0.md)**　本机整合版沿用单稿评测、跨访谈核对和半自动脱敏，接入质性分析工作台十个阶段。见[矩阵性能、交互走查与合成研究验收](qualitative_v23/closing/REPORT.md)。工作台提供研究步骤、继续上次、连续编码、待审导航和可停止的矩阵核查。沿用原句和权限、手工编码及层级码本。接入案例与属性、研究备忘、跨案例证据矩阵、事件时间线、竞争性解释、分析快照与三格式导出。新增[AI 辅助分析](../USAGE.md#ai-辅助分析)，独立 MCP 按任务授权，分片回执与人工审批分存。新增概念归纳、跨案例解释和反例专查，[实测与限制](qualitative_v23/evaluation/REPORT.md)区分合成材料、真实模型和人工复核。已接入码本批量整理、近义名称与项目码对应和按原文位置的复核。码本整理记录用 PaperRAG/8 备份。研究论证、定向复核和扩展交集已在本分支接入，新增记录用 PaperRAG/9。详见[核验评测](qualitative_v23/verification/REPORT.md)。已接入[自然语言组合查询、图表、概念与机制图](../USAGE.md#组合查询图表与机制图)，新增记录按 PaperRAG/10 备份。已接入[QDC、QDPX 文本交换、多人独立编码与跨项目比较](../USAGE.md#交换与协作)。新增记录使用 PaperRAG/11，兼容范围见[验收报告](qualitative_v23/interchange/REPORT.md)。[回放评测](qualitative_v23/curation/REPORT.md)区分原始与归一计数。遵循最新 13 条产品原则，在独立工作树中开发，合并前对齐 v2.2.x 的资料版本、授权与备份清单。[操作](../USAGE.md#质性分析工作台) · [技术范围](qualitative_v23/ENGINEERING.md)

- **项目根目录**：`<项目目录>`
- **历史来源目录**：早期开发目录与迁移前目录均已迁出清理
- **核心配置文件**：`config.toml`、`config.example.toml`、`pyproject.toml`、`uv.lock`、`.gitattributes`
- **核心源码**：`src/paper_rag/`
  - `embedder.py`：`Qwen/Qwen3-Embedding-0.6B`（INT8 ONNX，1024 维，32K 上下文，懒加载 + 15 分钟闲置释放）
  - `reranker.py`：`BAAI/bge-reranker-v2-m3-int8`（INT8 ONNX，8K 上下文，可开关，懒加载 + 15 分钟闲置释放）
  - `parsers.py`、`chunker.py` 按页码标记切分 OCR 和 OXR 派生稿，保留原书页、PDF 页与行号。多页合并结果保留范围。默认长 PDF 从 50 页起分批，每批 30 页。
  - `pdf_tools.py` / `ris_importer.py`：整本地方志/专著目录读取与无损页码切分导入；Zotero/RIS 整夹批量导入与元数据自动写入
  - `oxr_client.py` / `local_ocr.py`：SoMark OXR 按需深度解析（<=8MB 自动切批、HTTP 413 拆批重试）、跨平台纯离线 OCR（macOS Apple Vision；Windows RapidOCR ONNX + WinRT OCR 兜底），以及扫描件批次范围的本机离线单页定位（`locate_batch_page` + `POST /api/file/locate-page`，按 5 页小批 150 DPI 识别 + 检索词与片段双字重合消歧 + 工作台按 PDF 指纹、页码和识别参数持久化最多 5000 页匹配文字，兼容只读挂载，无法命中时如实回退批次起始页）
  - `backup.py`、`web/backup.js` 负责离线备份与迁移。工作台空闲时导出白名单数据表、原件清单和校验值，定期轻量备份默认关闭。恢复到新目录，目标机自建表结构并重写内部索引路径。只在校验完成后切换配置，保留上一个库。通用 MCP 旧连接需重连。详见[使用指南](../USAGE.md#数据备份与迁移)。
  - `platform_utils.py`：跨平台 OS 抽象层（资源管理器/Finder、回收站/废纸篓、原生文件夹选择器、Windows 文件锁重试、下载目录识别与 UTF-8 控制台）
  - `clipper.py`、`web_snapshot.py` 与 `browser_extension/` 支持知网、万方、维普、Google Scholar、PDF、学术元标签和可离线回看的静态网页。四个平台可逐篇编辑或批量采集，每批最多 20 篇。按安装目录核对插件来源，无需配对码。补齐公开图片需用户主动选择。
  - `llm_client.py` 支持 Gemini 和 Anthropic 原生接口、DeepSeek 与 OpenAI 兼容接口。`summary_batch.py` 处理选择范围、跳过策略、并发上限、取消与汇总。单篇及批量结果写入 `studio.db`，不改写原件。
  - `store.py` / `indexer.py`：双库 SQLite WAL + FTS5（`jieba`）+ 向量 RRF 混合检索与增量同步
  - `gap_diagnosis.py` 负责本地预览、全面诊断、快速抽样、停止和断点重试。`reading.py` 核对检索结果与源文件，按需返回命中处前后文。
  - 点左下角「通知中心」查看任务进度和操作提示。清洗完成提示约 3 秒后收起，仍可展开用量明细。普通完成消息可一并清理，需处理的消息单独关闭。
  - `studio_db.py`：持久化 `sub_kb_settings`、`gap_items`、`doc_annotations`、`ai_reports` 与清洗工作台的文稿、版本、进度和词表 `cleaning_rules` / `cleaning_proposals`
  - `review_core.py`、`review_text.py` 和 `review_rules.py` 处理原稿版本、发言段、词条、逐条审批与重定位。`review_index.py` 单独保存可重建的工作台确认稿索引。`review_export.py` 生成 Word 或 Markdown。
  - `review_text.py` 支持 DOCX、TXT、Markdown、SRT、VTT 及常见转写 JSON（Whisper / WhisperX、通义听悟、飞书妙记、讯飞听见与标准分段数组），区分发言内容中的时间和录音定位标记；目录扫描自动忽略普通非转录 JSON。无时间码段落在浏览器端按字数与已校准锚点估算回听位置，支持一键「打点校准」与「清除校准」，估算值不写入引用出处。旧稿如受影响需研究者确认重新解析，旧的校对记录保留。单篇移除时由 `studio_db.py` 将校对历史、单稿词条及标注保存在本机 `review_trash` 表中，按项目、路径和内容摘要匹配恢复。删除整个项目会清理归档。
  - `review_index.py` 在检索前排除已被校对稿替代的原稿，跨索引统一候选排名，按设置重叠切分长发言。缺口诊断的项目范围以实际入选题录为准，保存前复核项目及目录身份。
  - `review_edits.py` 处理人工直接修正、同项目逐字匹配、确认与成组撤销。预览绑定原件和已有校对状态，原件或决定变化时拒绝提交。保存只改工作台草稿，逐稿确认后才更新研究索引。
  - 清洗词表按当前访谈、本项目、全局通用的顺序匹配。普通旧词条仍属本项目，发言人代号仅限本稿。全局词条保存在独立规则类型中，不携带来源项目和访谈路径。清洗模型接收全局词条需要单独勾选。
  - `review_jobs.py` 管理全文授权、费率、断点、跨段检查和按项目保存的执行记录。直接启动 Codex 时可指定模型和思考强度。
  - `review_policy.py` 先在本项目「政策与档案」中筛选可用依据，核对文件版本，将识别稿关联回原始 PDF。工作台本地参考与向助手或 API 发送档案摘录分开授权。
  - 清洗页和一手资料库通过 `materials.py` 在本机给出导入建议。确认前只预览，按文件核对项目与内容后再保存类型和子库。`doc_annotations.material_kind` 为空的旧记录继续兼容。同项目访谈归类由 `web_server.py` 协调文件、索引与校对记录的路径变更，保留文档编号和既有进度。
  - `review_web.py` 在通读中收集、合并定位到原文的候选关键词。校对后等待逐项审核，用户另行确认后才启动独立联网会话。只发送选定并确认的公开关键词，不接入清洗工具。政府及国际组织的来源链接需与网页工具记录匹配，核验结果只供人工核对。
  - `review_agent.py` 和 `review_mcp.py` 对接清洗助手，支持 Codex、Claude Code、Antigravity、WorkBuddy、DeepSeek Harness、Trae、Qwen Code、Kimi Code、Cursor 及其他标准 MCP 智能助手（其中 Codex / Claude Code / Antigravity 支持隔离权限的命令行直连，DeepSeek Harness 提供专属 `@deepseek-ai/dsh-mcp-client` YAML 配置）。`paper-rag-review` 单独提供 7 个工具，不能批准建议或访问未授权的其他项目。`web/review.js` 仅在浏览器端播放录音。
  - `mcp_server.py` 提供 12 个工具。「MCP 接入」上方的自然语言指令默认请求完整模式，附加本机路径需主动勾选。下方手动配置默认折叠，模板默认通过 `PAPER_RAG_MCP_READ_ONLY=1` 关闭增量同步和写入缺口，保留 10 个查询工具。只读模式仍会返回原文。`search_primary`、`get_chunk_context`、`read_document_excerpt` 默认读取原始资料（`edition="original"`），支持显式传入 `edition="confirmed"`（及 `review_version`）读取人工已确认且未过期的忠实校对稿，`list_primary_sources` 同步返回确认校对稿元信息与过期状态。
  - `web_server.py` 和 `web/` 提供本地工作台。扩展与设置含浏览器文献采集、AI 模型接口、检索精排和 MCP 接入。2026-12-19 完成检索页单行筛选、卡片单入口「查看原文」、抽屉顶栏 `✦ 生成 AI 摘要` / 同行双栏元数据瘦身、标签栏右侧 `← 返回命中原文`、派生后缀收敛为「识别全文」，以及切换检索库/项目/子库/版本/模式时的自动刷新与 `AbortController` / `searchReqSeq` 防过期覆写。
- **自动化测试**：`tests/test_rag_pipeline.py`、`tests/test_studio_and_v2.py`、`tests/test_model_cache.py`、`tests/test_p1_*.py`、`tests/test_p2_*.py`、`tests/test_opt_*.py`、`tests/test_audit_repairs.py`、`tests/test_transcript_formats_and_alignment.py`、`tests/test_mcp_confirmed_edition.py`、`tests/test_citation_pages.py`、`tests/test_review_*.py`、`tests/browser_*_e2e.py`、`tests/test_release_copy.py`
- **打包与发布脚本**：`scripts/build_macos_app.py`（生成桌面与 `/Applications` 或 `~/Applications` 下的 `个人rag知识库.app` 及含 Homebrew 路径的 LaunchAgent）、`scripts/build_windows_app.py`（构建 WebView2 原生窗口、Edge/Chrome 兼容启动器、桌面及开始菜单快捷方式和独立的后台自启项，兼容 OneDrive 桌面）、`scripts/pack_macos_lite.py`（一键打纯净 macOS Lite / Full 完整离线安装包）、`scripts/pack_windows_lite.py`（一键打纯净 Windows Lite / Full 完整离线安装包）、`scripts/build_extension_icons.py`、`install.sh`、`install.ps1`、`双击安装.command`、`双击安装_Windows.bat`、`.github/workflows/ci.yml`（含双平台打包完整性、权限/编码与零隐私泄露护栏）、`.github/workflows/release.yml`（推送 `v*` 标签自动校验版本一致性、跑全量测试并同步 GitHub Releases 双平台 Full + Lite 安装包）
- **知识库与离线缓存**：`knowledge_base/`（含 `theory/`、`primary/`、`.index/`、`.cache/`）
- **归档文档**：
  - [产品极简设计原则与更新日志规则（迭代必读）](DESIGN_PRINCIPLES.md)
  - [v2.1.1 Windows 原生窗口](CHANGELOG_2026-12-19_v2.1.1.md) · [WebView2 设计和验收](WIN_WEBVIEW2_V2.1.1.md) · [真实桌面测试](../tests/windows_desktop_smoke.py)
  - [v2.1.0 更新与验收](CHANGELOG_2026-12-19_v2.1.0.md) · [转录与回听测试](../tests/test_transcript_formats_and_alignment.py) · [工作台联合验收](../tests/browser_v21_e2e.py)
  - [Bug 排查与修复参考手册（实战沉淀）](BUGFIX_REFERENCE.md)
  - [2026-12-19 更新日志（扩展转录格式、无时间码录音对齐、通用 MCP 显式校对稿读取、10 助手生态、批次单页定位与界面精简）](CHANGELOG_2026-12-19.md)
  - [2026-12-18 更新日志（工作台界面与视觉统一更新）](CHANGELOG_2026-12-18.md)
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

## 四、当前归档基线与后续规划

- **v2.3.0 本机整合**　沿用原始转录、确认稿和已有摘录，保留同一项目的原句位置和授权边界。脱敏副本单独处理，常规备份不迁移私有映射及两项评测回放。新一轮[跨访谈补证方案](CROSS_INTERVIEW_RETRIEVAL.md)待开发。Windows 留到发布前统一复验。

- **跨访谈一致性检查（S0 至 S3 技术复验通过，已更新本机，真实质量待核，尚未发布）**　[调研](interview_consistency/RESEARCH.md) · [对照实验](interview_consistency/README.md) · [实施和回归](CROSS_INTERVIEW_PLAN.md) · [使用说明](../USAGE.md#跨访谈核对)。清洗页与研究证据共用同项目核对记录。本机选稿、两端定位、版本复验、离线回放可独立使用。Agent 取证和逐对复核另行授权，人工判断后还需单独确认才能转存研究证据。[P3 验收](CROSS_INTERVIEW_P3.md)已完成私有双平台与六份完整长稿技术检查。[语义判别实验](interview_semantics/README.md)已完成，[优化方案](CROSS_INTERVIEW_SEMANTICS.md)的 [S0 至 S3](CROSS_INTERVIEW_SUPPORT.md)已接入开发版，支持补证关联、独立失效、三类可比性、定向复核和摘录反查。v2 回放默认不含补证，v1 仍可只读核验。[五项偏差长稿复核](interview_semantics/long_review/README.md)只用虚构材料。人工双标与真实质量验收待两份独立终稿均交回后继续。不得沿用单稿评测的真实资料授权。

- **访谈稿清洗质量评测（已更新本机，尚未正式发布）**　[评测引擎与离线复算](REVIEW_EVAL_ENGINE.md) · [正式方案](REVIEW_WORKBENCH_PLAN.md) · [评测规程](REVIEW_EVALUATION.md) · [架构实测](REVIEW_ARCHITECTURE_EXPERIMENT.md) · [使用说明](../USAGE.md#访谈稿清洗质量评测本地开发版)。技术验收已通过，开发版沿用 2.2.0，评测不自动审批、改写或进入检索。六组脱敏访谈的两家盲评已封存。人工双标和真实质量验收暂缓，收到 A、B 两份独立终稿后再核对、裁决和计分。[工作日志和待办](CHANGELOG_2026-12-20_v2.2.0.md#五待后续更新内容roadmap)中的下一项开发任务为跨访谈一致性检查。

- **[v2.2.0 研究证据管理工作台](CHANGELOG_2026-12-20_v2.2.0.md)（已更新本机，尚未发布）**　[方案与验收](EVIDENCE_WORKBENCH.md) · [产品及源码调研](EVIDENCE_RESEARCH.md) · [独立交互样例](EVIDENCE_DEMO.html) · [已接入工作台的操作说明](../USAGE.md#研究证据工作台v220-本地开发中)。`evidence_store.py` 管理 Studio 六表及项目内关系，`evidence_resolver.py` 重读原件与确认版本，`evidence_routes.py` 处理本机操作和授权，`evidence_output.py` 统一出口，`evidence_mcp.py` 提供独立只读连接。新包格式 `PaperRAG/2`，可读旧包。独立候选 39581f0 的[双平台验收](https://github.com/xiayu9673/PaperRAG/actions/runs/50569393811)和两种合成备份双向交换均通过。本机已更新，保留升级前副本。下一阶段先建立获准的脱敏访谈评测集，再做跨访谈一致性与本机半自动脱敏。
- **[v2.1.2 测试分支](CHANGELOG_2026-12-19_v2.1.2.md)**　ranking.py 管理完整片段评分、问题分段与低频词补查。store.py 只在既定范围内提供候选，校对稿继续通过 ReviewIndex 过滤。短期复用问题向量和相同批次的精排分数。[本机检索评测](RETRIEVAL_EVALUATION.md)可复核证据排名。scan_pages.py 管理影印页缓存和按原句保存的独立核验记录。核验记录需匹配两份源文件内容和原片段。
- **v2.1.1**　Windows 优先使用 WebView2 原生窗口，支持自动回退和 -CompatBrowser 手动选择。安装向导、桌面和开始菜单读取相同的模式选择。
- **v2.1.0**　发布界面精修、字幕与转写 JSON、无时间码回听与打点校准、MCP 确认稿读取、助手接入与批次影印页定位。两平台测试覆盖工作台和浏览器采集，真实机构权限与付费账号另行验收。
- **真实科研压测与跨平台复验**：在获准脱敏田野样本上实测 Claude Code / Codex / DeepSeek Harness 清洗效果与 Token 消耗；在论文写作流中联调通用 MCP `edition="confirmed"` 与原文对照；补充 Windows 10 / 11 真机安装、开机自启、RapidOCR 批次单页定位、校园 WebVPN、万方真实题录与验证码下载复验。
- **下一阶段轻量性能与体验优化**　扩大跨语种和长文精排质量评测，按实机反馈微调全局检索面板（`⌘K`）、通知中心与批量导入弹窗排版。
- **历史里程碑参考**：`v1.0.0` 至 `v1.0.3`（含 `v1.0.2` 质量加固）完成 Windows 11 验收、64 项深度审计修复与 Full/Lite 自动发布；`v1.1.0` 完成三站直连采集、原生模型接口与 MCP 接入；`v2.0.0` 完成一手资料清洗工作台。
- **产品自检与更新日志**　每次更新后按[产品设计原则](DESIGN_PRINCIPLES.md)的自检清单，特别检查失败提示和重试流程。将变更记入当期日志，逐项核对软件内文案与 GitHub 说明，记录已修正、无需改动或待同步的内容。按[第三节规范](DESIGN_PRINCIPLES.md#三更新日志编写与维护规则)保留「待后续更新内容（Roadmap）」并滚动核对上一期未完成事项。
