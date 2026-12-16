# Paper RAG Studio 早期交付记录

> 本文保留初期 macOS 原型的功能和验收记录。当前双平台安装、插件直连、检索和助手权限请看[安装指南](../安装与体验指南.md)、[使用指南](../USAGE.md)及 [1.1 更新日志](CHANGELOG_2026-12-16_v1.1.0.md)。

已完成 **Paper RAG Studio（macOS 桌面独立应用 + 本地可视化工作台）** 构建、**双库子库层级与缺口盘点闭环**升级、**一手资料清洗 v2 扩展预留架构**落地，以及 **Antigravity / Claude Desktop / Claude Code** 三端 12 工具 MCP 同步升级。

---

## 一、桌面应用与三库解耦架构

### 1. macOS 桌面快捷应用（双入口）
- 已生成带定制 Retina 双库图标（`.icns`）的 macOS 应用包：
  - 桌面快捷方式：`~/Desktop/Paper RAG Studio.app`
  - 应用程序入口：`/Applications/Paper RAG Studio.app`（支持 Spotlight 搜索与固定到程序坞）
- 双击自动检测并拉起轻量本地后台（`http://127.0.0.1:8765`），并以 **Chrome 独立无地址栏 App 窗口**打开（自动兜底 Edge / Safari），原生支持内嵌 PDF 浏览。

### 2. 三库解耦数据存储（重建索引绝不丢盘点数据）
- `knowledge_base/.index/theory.db`：理论文献库向量 + BM25 索引（支持一/二级理论子库）
- `knowledge_base/.index/primary.db`：一手资料库向量 + BM25 索引（已无损迁移新增 `sub_kb` 一手子库字段）
- `knowledge_base/.index/studio.db`（新增持久化库）：独立保存 `sub_kb_settings`（子库收集目标与说明）、`gap_items`（人工 + AI 协作待补缺口清单）、`doc_annotations`（年份/日期、作者或受访者角色、标签、精读状态、清洗状态与备注），以及为后续 v2 预留的 **`cleaning_rules`** 与 **`cleaning_proposals`** 两张清洗扩展表。

---

## 二、核心新增与升级文件

| 组件 | 路径 | 核心能力 |
| :--- | :--- | :--- |
| 离线向量与重排引擎 | [src/paper_rag/embedder.py](../src/paper_rag/embedder.py) / [src/paper_rag/reranker.py](../src/paper_rag/reranker.py) | 向量：`Qwen/Qwen3-Embedding-0.6B`（INT8 ONNX，1024 维，32K 上下文）；重排：可开关的 `BAAI/bge-reranker-v2-m3-int8`（INT8 ONNX，8K 上下文，Apache 2.0），双模型均支持懒加载与 15 分钟闲置释放内存。 |
| 持久化状态库 | [src/paper_rag/studio_db.py](../src/paper_rag/studio_db.py) | 子库目标配置（默认不设目标数，无数量上限）、缺口清单 CRUD、文档标注、v2 清洗规则与提案预留表。 |
| 清洗扩展骨架 | [src/paper_rag/cleaning.py](../src/paper_rag/cleaning.py) | 锁定 6 条学术清洗边界护栏，定义 `CleaningPluginProtocol` 插件接口与 3 大规划模块（ASR 实体校对 / 公开事实核验 / 无关寒暄非破坏性折叠）。 |
| 双库索引与实时盘点 | [src/paper_rag/store.py](../src/paper_rag/store.py) / [src/paper_rag/indexer.py](../src/paper_rag/indexer.py) / [src/paper_rag/parsers.py](../src/paper_rag/parsers.py) | 新增 `sub_kb` 过滤、标签/精读/清洗状态过滤、实时磁盘 + 索引融合盘点视图、社科模板初始化，以及 **>50 页长 PDF 自动按 30 页分批解析、分批向量化再无损合并**（跨批继承章节标题 + 释放 PyMuPDF C 缓存 + 累计扫描页预警）。 |
| 按需深度解析插件 | [src/paper_rag/oxr_client.py](../src/paper_rag/oxr_client.py) | SoMark OXR 按需深度解析插件（面向村志、古籍、复杂表格与扫描件 PDF；严格手动触发、绝不自动上传，按 20 页自动切批解析并生成带页码溯源的 `.oxr.md` 派生文件，保持原 PDF 只读）。 |
| 12 工具共享 MCP | [src/paper_rag/mcp_server.py](../src/paper_rag/mcp_server.py) | `search_theory` / `search_primary` 增强子库与标签过滤；新增 `list_kb_overview`、`list_kb_gaps`、`add_kb_gap`（AI 发现缺口直接写回桌面清单，标为 `AI 建议`）。 |
| 本地 Web API | [src/paper_rag/web_server.py](../src/paper_rag/web_server.py) | 仅绑定 `127.0.0.1`；含路径越界拦截、外部挂载只读护栏（HTTP 403）、macOS 废纸篓安全删除、PDF 原生内嵌流、混合检索与清洗预留 API。 |
| 桌面工作台前端 | [index.html](../src/paper_rag/web/index.html) / [styles.css](../src/paper_rag/web/styles.css) / [app.js](../src/paper_rag/web/app.js) | 纯离线零 CDN；含全局覆盖度总览、左侧双库/子库树、目标进度条与缺口清单、拖拽上传归类、侧滑 PDF/切片详情抽屉、混合检索测试台、清洗工作台预留页。 |
| macOS 打包脚本 | [scripts/build_macos_app.py](../scripts/build_macos_app.py) | 生成 Retina `.icns` 图标并安装 `.app` 至桌面与 `/Applications`。 |

---

## 三、预置社科子知识库模板（均可自由改名/增删）

- **理论文献库**：`01_核心理论`、`02_议题综述`、`03_研究方法`、`04_目标期刊范文`
- **一手资料库（`default` 及新建项目一键模板）**：`01_访谈转录`、`02_田野笔记`、`03_政策与档案`、`04_反例与冲突材料`

---

## 四、验证结果

| 验证项目 | 结果 |
| :--- | :--- |
| 全量离线自动化测试 (`HF_HUB_OFFLINE=1 .venv/bin/pytest -v`) | **10/10 全部通过（7.30s）**：覆盖 `Qwen3-Embedding-0.6B`（1024 维）中英跨语言检索、`BAAI/bge-reranker-v2-m3-int8` 离线开关与精度重排、**75 页长 PDF 自动分 3 批解析/向量化/跨批章节继承与无损合并**、双库隔离/多进程 WAL，以及 Web API 开关/上传/PDF 原版流/标注/移动/废纸篓删除/外部只读 403/路径越界 403/清洗扩展接口/12 工具 MCP 双向缺口协作。 |
| 真实 `paper-rag-studio` 后台 HTTP 冒烟验证 | **通过**：`/api/overview` 确认向量模型为 `Qwen/Qwen3-Embedding-0.6B`、重排器为 `BAAI/bge-reranker-v2-m3-int8`（`enabled: true`）、长 PDF 分批配置为 `50页阈值 / 30页每批`，且 `/api/sync/progress` 正常响应。 |
| `.app` 启动脚本语法检查 + Claude Code MCP 健康检查 | **通过**：双入口启动脚本 `bash -n` 无语法错误；`claude mcp list` 实时返回 `paper-rag - ✔ Connected`。 |
