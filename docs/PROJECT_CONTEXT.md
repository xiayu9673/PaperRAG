# 个人rag知识库 — 项目上下文与开发分支归档

> 本文件用于在项目迁移至 `<项目目录>` 后，快速接续原有对话与各个分支的开发上下文。后续开启新对话时，直接引用 `@docs/PROJECT_CONTEXT.md` 即可恢复完整背景。

---

## 一、项目根目录与关键结构

- **项目根目录**：`<项目目录>`
- **历史来源目录**（已迁出清理）：`<早期开发目录>`、`<项目目录>`
- **核心配置文件**：`config.toml`、`pyproject.toml`、`uv.lock`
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
- **自动化测试**：`tests/test_rag_pipeline.py`、`tests/test_studio_and_v2.py`
- **打包与图标脚本**：`scripts/build_macos_app.py`（生成桌面与 `/Applications/个人rag知识库.app`）、`scripts/build_windows_app.py`（生成 `.ico` 图标、静默后台/Edge 单窗启动器及桌面/自启快捷方式）、`scripts/pack_windows_lite.py`（一键打纯净 Windows 轻量安装包）、`scripts/build_extension_icons.py`、`install.ps1`、`双击安装_Windows.bat`、`.github/workflows/ci.yml`
- **知识库与离线缓存**：`knowledge_base/`（含 `theory/`、`primary/`、`.index/`、`.cache/`）
- **归档文档**：
  - [产品极简设计原则与更新日志规则（迭代必读）](DESIGN_PRINCIPLES.md)
  - [2026-12-08 更新日志（浏览器采集、扩展中心与 Windows 10/11 跨平台适配）](CHANGELOG_2026-12-08.md)
  - [Windows 三阶段测试与验收指南](WINDOWS_TEST_GUIDE.md)
  - [2026-12-06 全天更新日志](CHANGELOG_2026-12-06.md)
  - [初始架构实施计划](implementation_plan.md)
  - [当前阶段交付说明](walkthrough.md)

---

## 二、原始对话与分支开发脉络

本项目的完整功能由以下主对话及分支协作演化而成，所有代码与数据库变更均已汇合至当前工作区：

1. **主对话**：「知识库软件开发」
   - 构建物理双库隔离 RAG 系统（`theory.db` + `primary.db`）与三端共享 MCP。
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

---

## 四、后续 v2 规划与日志维护要求

- **Windows 10 / 11 跨平台适配（已完成 CI + GCP 云机实测，待发版前真机 Win11 十分钟复核）**：已完成跨平台系统抽象层、`RapidOCR ONNX` 离线 OCR、一键安装与 VC++ 自动补装、`IShellLinkW` 中文快捷方式、`pythonw.exe` 无窗口日志重定向，以及 `windows-latest` + `macos-latest` 双矩阵 CI 与 GCP Windows VM 全链路实测。
- **浏览器采集插件（二期）**：在一期知网/PDF/学术元标签基础上，扩展万方、维普、Google Scholar 及网页快照采集。
- **一手资料清洗工作台（v2）**：基于 `src/paper_rag/cleaning.py` 中的 `CleaningPluginProtocol` 与 `studio.db` 的 `cleaning_rules`、`cleaning_proposals` 表，逐步落地 ASR 人名/地名实体校对、公开事实核验与无关寒暄非破坏性折叠（采用“提案—人工审批—派生视图”模式，原件永久只读）。
- **AI 模型扩展与批量摘要（二期）**：在已落地的 DeepSeek / OpenAI 兼容接口基础上，后续接入 Gemini 原生 API、本地 Ollama 离线大模型及多选/子库批量摘要。
- **更新日志规则**：每次生成更新日志须严格遵循 [DESIGN_PRINCIPLES.md](DESIGN_PRINCIPLES.md#L121-L133) 第三节规范，固定包含「待后续更新内容（Roadmap）」并滚动核对上一期未完成事项。
