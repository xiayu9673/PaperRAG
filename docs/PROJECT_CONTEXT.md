# 个人rag知识库 — 项目上下文与开发分支归档

> 本文件归档项目结构与开发脉络，便于新的开发会话快速接续上下文。后续开启新对话时，直接引用 `@docs/PROJECT_CONTEXT.md` 即可恢复完整背景。

---

## 一、项目根目录与关键结构

- **项目根目录**：`<项目目录>`
- **历史来源目录**：早期开发目录与迁移前目录均已迁出清理
- **核心配置文件**：`config.toml`、`config.example.toml`、`pyproject.toml`、`uv.lock`、`.gitattributes`
- **核心源码**：`src/paper_rag/`
  - `embedder.py`：`Qwen/Qwen3-Embedding-0.6B`（INT8 ONNX，1024 维，32K 上下文，懒加载 + 15 分钟闲置释放）
  - `reranker.py`：`BAAI/bge-reranker-v2-m3-int8`（INT8 ONNX，8K 上下文，可开关，懒加载 + 15 分钟闲置释放）
  - `parsers.py` / `chunker.py`：支持 PDF / DOCX / MD / TXT；>50 页长 PDF 自动按 30 页分批解析、分批向量化再无损合并
  - `pdf_tools.py` / `ris_importer.py`：整本地方志/专著目录读取与无损页码切分导入；Zotero/RIS 整夹批量导入与元数据自动写入
  - `oxr_client.py` / `local_ocr.py`：SoMark OXR 按需深度解析（<=8MB 自动切批、HTTP 413 拆批重试）与跨平台纯离线 OCR（macOS Apple Vision；Windows RapidOCR ONNX + WinRT OCR 兜底）
  - `platform_utils.py`：跨平台 OS 抽象层（资源管理器/Finder、回收站/废纸篓、原生文件夹选择器、Windows 文件锁重试、下载目录识别与 UTF-8 控制台）
  - `clipper.py` & `browser_extension/`：Chrome / Edge 浏览器文献采集插件与本地接收引擎（知网含 WebVPN、PDF 标签页、标准学术元标签网页，支持下载目录接管后自动移入废纸篓）
  - `llm_client.py`：可选 DeepSeek 官方 / OpenAI 兼容接口（按需单篇摘要 + 元数据级缺口诊断与写作建议）
  - `store.py` / `indexer.py`：双库 SQLite WAL + FTS5（`jieba`）+ 向量 RRF 混合检索与增量同步
  - `studio_db.py`：持久化 `sub_kb_settings`、`gap_items`、`doc_annotations`、`ai_reports` 与 v2 预留表 `cleaning_rules` / `cleaning_proposals`
  - `cleaning.py`：一手资料清洗扩展骨架（6 条学术清洗边界护栏与 `CleaningPluginProtocol`）
  - `mcp_server.py`：12 个学术写作 MCP 工具（通过标准 MCP 协议面向各类主流 AI Agent 共享）
  - `web_server.py` & `web/`：Paper RAG Studio 本地工作台（`127.0.0.1:8765`，含「扩展与设置」三标签统一中心）
- **自动化测试**：`tests/test_rag_pipeline.py`、`tests/test_studio_and_v2.py`、`tests/test_model_cache.py`、`tests/test_p1_*.py`、`tests/test_p2_*.py`、`tests/test_opt_*.py`
- **打包与发布脚本**：`scripts/build_macos_app.py`（生成桌面与 `/Applications` 或 `~/Applications` 下的 `个人rag知识库.app` 及含 Homebrew 路径的 LaunchAgent）、`scripts/build_windows_app.py`（生成 `.ico` 图标、静默后台/Edge 单窗启动器及桌面/自启快捷方式，兼容 OneDrive 桌面）、`scripts/pack_macos_lite.py`（一键打纯净 macOS Lite / Full 完整离线安装包）、`scripts/pack_windows_lite.py`（一键打纯净 Windows Lite / Full 完整离线安装包）、`scripts/build_extension_icons.py`、`install.sh`、`install.ps1`、`双击安装.command`、`双击安装_Windows.bat`、`.github/workflows/ci.yml`（含双平台打包完整性、权限/编码与零隐私泄露护栏）、`.github/workflows/release.yml`（推送 `v*` 标签自动校验版本一致性、跑全量测试并同步 GitHub Releases 双平台 Full + Lite 安装包）
- **知识库与离线缓存**：`knowledge_base/`（含 `theory/`、`primary/`、`.index/`、`.cache/`）
- **归档文档**：
  - [产品极简设计原则与更新日志规则（迭代必读）](DESIGN_PRINCIPLES.md)
  - [2026-12-12 更新日志（v1.0.3 全面质量加固、Full/Lite 完整离线版发布与 8 项体验工程优化）](CHANGELOG_2026-12-12.md)
  - [2026-12-11 更新日志（v1.0.1 维护更新与 GitHub Releases 自动出包）](CHANGELOG_2026-12-11.md)
  - [2026-12-09 更新日志（v1.0.0 首个正式版本、主线合并与安全加固）](CHANGELOG_2026-12-09.md)
  - [2026-12-08 更新日志（浏览器采集、扩展中心与 Windows 10/11 跨平台适配）](CHANGELOG_2026-12-08.md)
  - [Windows 三阶段测试与验收指南](WINDOWS_TEST_GUIDE.md)
  - [2026-12-06 全天更新日志](CHANGELOG_2026-12-06.md)
  - [开源许可证（MIT）](../LICENSE)
  - [GitHub Releases 自动化出包与同步流水线](../.github/workflows/release.yml)
  - [初始架构实施计划](implementation_plan.md)
  - [当前阶段交付说明](walkthrough.md)

---

## 二、原始对话与分支开发脉络

本项目的完整功能由以下主对话及分支协作演化而成，所有代码与数据库变更均已汇合至当前工作区：

1. **主对话**：「知识库软件开发」
   - 构建物理双库隔离 RAG 系统（`theory.db` + `primary.db`）与标准 MCP 服务。
   - `/grill-me` 设计并落地 **Paper RAG Studio** 桌面可视化工作台（`studio.db`、双库/子库层级、目标进度条与人工/AI 协作缺口清单、macOS `.app` 快捷应用）。
   - 取消子库默认上限（目标数默认设为 `0`，无数量上限），将向量引擎升级为 `Qwen/Qwen3-Embedding-0.6B`（1024 维），并加上可开关的 `BAAI/bge-reranker-v2-m3-int8` 本地重排器。
2. **分支对话 1（从主对话 step 236 分叉）**：「重排器对比与 SoMark OXR 集成」
   - 对比 `Qwen3-Embedding-0.6B` 单独使用与搭配 Reranker 的差异。
   - 按方式 2 集成 **SoMark OXR 按需深度解析插件**（`oxr_client.py` + `config.toml` `[oxr]`），用于按需解析村志、古籍、复杂表格与扫描件 PDF，自动按 20 页切批并生成带页码溯源的 `.oxr.md`。
3. **分支对话 2（从主对话 step 331 分叉）**：「超 50 页长 PDF 自动分批解析」
   - 实现长篇 PDF 自动分批切割解析（`long_pdf_threshold_pages = 50`、`pdf_batch_pages = 30`）、分批向量化与跨批章节标题继承、PyMuPDF 内存释放与前端同步批进度提示。
4. **辅助子会话**：「内置浏览器实时调试」
   - 在内置浏览器中打开 `http://127.0.0.1:8765/` 协助核对与交互细节调整。

---

## 三、核心架构与安全护栏（后续开发务必遵守）

1. **三库解耦存储**：`theory.db`（理论文献）、`primary.db`（按项目隔离的一手资料）、`studio.db`（子库配置、缺口清单、标注与清洗元数据）物理分离；重建索引绝不丢失盘点与标注数据。
2. **原话零改写与只读边界**：对 `primary_kb` 原始访谈/档案绝不自动改写或移动；通过 `[primary_projects]` 挂载的外部论文工作区目录在 Studio 中严格锁定只读（写/删请求返回 HTTP 403）。
3. **纯本地离线优先**：向量检索与 Reranker 均运行于本地 ONNX Runtime；`HF_HUB_OFFLINE=1` 下可全离线运行；OXR 仅在用户显式手动触发时调用。
4. **全局写作规范规则**：Antigravity 全局规则位于 `~/.gemini/config/rules/paper-rag-writing.md`，约束大模型区分理论/一手库、展开上下文后再引用、以及缺口双向写入（`list_kb_overview` / `list_kb_gaps` / `add_kb_gap`）。
5. **本地接口安全与开源脱敏护栏**：Web 后端仅接受 loopback `Host`（防 DNS 重绑定），对非 `/api/clipper/*` 写操作拦截异源 `Origin`，`/api/settings/llm/test` 仅对已保存 `base_url` 复用已保存 API Key；仓库文档统一使用 `<项目目录>` 等通用占位，严禁写入本机真实用户名或私有绝对路径。

---

## 四、后续 v2 规划与日志维护要求

- **Windows 10 / 11 跨平台适配与回归**：Windows 11 真机验收修复已于 `v1.0.0` 并入主线，覆盖升级自动重启旧后台已于 `v1.0.1` 修复，Full（内置约 1.1 GB 离线模型）/ Lite 双版本自动发布、安装向导第 4 步 3 次断点续传重试与 PowerShell 语法/三平台全绿 CI 已于 `v1.0.2` / `v1.0.3` 发布；待补充 Windows 10、整机重启自启、全新系统依赖补装以及安全加固在 Windows 真机上的回归。
- **全面功能测试与优化审计（已随 `v1.0.2` / `v1.0.3` 正式发布）**：7 项 P0 严重缺陷、25 项 P1 缺陷、24 项 P2 边界/体验缺陷与 8 项体验与工程优化（含对齐《产品极简设计原则》的「文献与资料检索」统一、加载反馈、增量同步/长 PDF 衔接优化、MCP 分页、LaunchAgent PATH 与双平台 CI 打包护栏）已全部落地并随 `v1.0.3` 同步发布至 GitHub Releases。
- **浏览器采集插件（二期）**：在一期知网/PDF/学术元标签基础上，扩展万方、维普、Google Scholar 及网页快照采集。
- **一手资料清洗工作台（v2）**：基于 `src/paper_rag/cleaning.py` 中的 `CleaningPluginProtocol` 与 `studio.db` 的 `cleaning_rules`、`cleaning_proposals` 表，逐步落地 ASR 人名/地名实体校对、公开事实核验与无关寒暄非破坏性折叠（采用“提案—人工审批—派生视图”模式，原件永久只读）。
- **AI 模型扩展与批量摘要（二期）**：在已落地的 DeepSeek / OpenAI 兼容接口基础上，后续接入 Gemini 原生 API、本地 Ollama 离线大模型及多选/子库批量摘要。
- **更新日志规则**：每次生成更新日志须严格遵循 [DESIGN_PRINCIPLES.md](DESIGN_PRINCIPLES.md#L121-L133) 第三节规范，固定包含「待后续更新内容（Roadmap）」并滚动核对上一期未完成事项。
