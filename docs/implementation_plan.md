# 双库学术论文 RAG 知识库与多端共享 MCP 初期实施方案

> 本文记录最初的设计目标。当前功能与联网范围以[使用指南](../USAGE.md)和 [1.1 更新日志](CHANGELOG_2026-12-16_v1.1.0.md)为准。

## Goal Description

构建一套面向学术论文写作的**纯本地、零 API 费用、物理双库隔离的 RAG 知识库系统（`paper-rag`）**，通过标准 **MCP（Model Context Protocol）** 同时接入 **Antigravity**、**Claude Desktop** 与 **Claude Code**，实现三端共享同一底层知识库索引且可并发读取：

1. **全局共享「理论文献库」（`theory_kb`）**：集中存放所有跨论文复用的学术文献（PDF / DOCX / MD / TXT），支持按子目录自动归类 `topic` 主题标签，保留精确页码与章节标题。
2. **按论文项目分区「一手资料库」（`primary_kb`）**：按独立论文项目分区管理田野转录、访谈记录、档案文献、政策文本等一手素材；支持**原位只读挂载外部论文工作区目录**（例如与已安装的 `c-journal-qualitative-writing` 工作区 `02_fieldwork/` 直接对接，无需复制原件），并坚守**原话只读不改写**红线。
3. **纯本地离线检索与隐私保护**：采用轻量级多语言 ONNX 向量模型（`fastembed`）+ 中文分词 BM25（`jieba` + SQLite FTS5）+ RRF 混合检索；建库与检索过程完全在本地运行，一手原始资料绝不上传任何第三方向量化 API。
4. **面向 16GB Apple Silicon Mac 的内存与并发优化**：底层采用双独立 SQLite WAL 数据库（天然支持 Antigravity 与 Claude 同时读取不锁库），向量模型采用**懒加载 + 15 分钟闲置自动释放**机制，空闲进程内存占用 < 50 MB。

---

## User Review Required

> [!IMPORTANT]
> **三端配置文件修改范围说明**
> 方案获批执行时，将会注册同一个本地 `paper-rag` MCP Server 到以下 3 个客户端配置（修改前均会先做备份，且保留原有全部配置项）：
> 1. **Antigravity**：`~/.gemini/config/mcp_config.json`（当前为空文件）
> 2. **Claude Desktop**：`~/Library/Application Support/Claude/claude_desktop_config.json`（仅新增顶层 `mcpServers` 字段，完整保留现有 `coworkUserFilesPath` 与 `preferences`）
> 3. **Claude Code**：通过官方命令 `claude mcp add --scope user paper-rag ...` 注册至用户级配置 `~/.claude.json`
>
> *注：配置完成后，Claude Desktop 需要重启一次以加载新 MCP；Antigravity 与 Claude Code 在新会话中自动生效。*

> [!IMPORTANT]
> **默认存放路径与离线模型首次下载说明**
> - **项目与默认知识库路径**：`<项目目录>`（可在 `config.toml` 中将文档目录指向你习惯的任意本地文件夹，如 `~/Documents/PaperKB`；如希望一开始就将文档目录设在别处，请在审批时告知）。
> - **离线向量模型选择**：默认采用 **`jinaai/jina-embeddings-v2-base-zh`**（FastEmbed 内置 ONNX 模型，约 **640 MB**，支持 **中英双语跨语言检索** 且具备 **8192 token 长上下文**，非常适合长段学术文献与完整访谈问答）。首次初始化需联网下载一次模型到本地缓存，之后永久完全离线运行；若网络直连 HuggingFace 较慢，初始化命令支持通过 `HF_ENDPOINT=https://hf-mirror.com` 加速。若偏好更极致轻量（约 **90 MB**，但英文跨语言能力弱于前者），也可在 `config.toml` 中切换为 `BAAI/bge-small-zh-v1.5`。

> [!NOTE]
> **与现有 `c-journal-qualitative-writing` 写作工作流的配合方式**
> 未来每新开一篇论文工作区（如 `scratch/paper-2026/`），只需运行一条命令（或对话触发）即可把该论文的 `02_fieldwork/` 目录挂载为 `primary_kb` 的一个项目分区（只读索引，不移动也不改动你的原始访谈文件）。

---

## System Architecture

```mermaid
flowchart TB
    subgraph Clients["多端 AI 写作客户端（原生共享同一 MCP）"]
        AGY["Antigravity\n(Gemini / Claude 模型)"]
        CD["Claude Desktop"]
        CC["Claude Code CLI"]
    end

    subgraph MCP["本地共享 MCP Server (stdio, .venv/bin/paper-rag-mcp)"]
        Tools["学术专用工具集\nsearch_theory / search_primary\nget_chunk_context / read_document_excerpt\nlist_* / sync_knowledge_base / kb_status"]
        Engine["混合检索与增量索引引擎\nFastEmbed ONNX (懒加载+闲置释放)\n+ jieba 中文分词 BM25 + RRF 融合"]
    end

    subgraph Storage["物理隔离双索引（SQLite WAL，多进程并发安全）"]
        TDB[("theory.db\nchunks + fts5 + vectors")]
        PDB[("primary.db\nchunks(按 project 分区) + fts5 + vectors")]
    end

    subgraph Files["本地只读资料目录（支持 Finder 拖放与外部挂载）"]
        TF["knowledge_base/theory/\n按主题建子目录 (PDF/DOCX/MD/TXT)"]
        PF1["knowledge_base/primary/<project>/\n内置一手资料项目目录"]
        PF2["外部论文工作区挂载（只读）\n如 paper_x/02_fieldwork/"]
    end

    AGY -->|stdio MCP| Tools
    CD -->|stdio MCP| Tools
    CC -->|stdio MCP| Tools
    Tools --> Engine
    Engine <-->|WAL 并发读 / 增量写| TDB
    Engine <-->|WAL 并发读 / 增量写| PDB
    TF -.->|SHA-256 增量解析| Engine
    PF1 -.->|SHA-256 增量解析| Engine
    PF2 -.->|只读挂载索引| Engine
```

---

## Proposed Changes

项目整体创建于 `<项目目录>/`，使用本机已安装的 `uv` 与 `Python 3.12` 建立独立 `.venv` 虚拟环境，不污染系统 Python。

### 1. 项目骨架与配置层

#### [NEW] [pyproject.toml](../pyproject.toml)
- Python 要求：`>=3.12`
- 核心依赖（全部轻量、免 PyTorch、免 Docker）：
  - `mcp>=1.6.0`（官方 Python MCP SDK，提供 `FastMCP`）
  - `fastembed>=0.5.0`（ONNX Runtime 离线多语言向量化）
  - `numpy>=2.0.0`（高速余弦相似度矩阵检索，3 万片段 < 5 ms）
  - `pymupdf>=1.25.0`（高质量 PDF 文本提取，支持双栏阅读顺序与精确页码）
  - `python-docx>=1.1.0`（Word `.docx` 段落与表格提取）
  - `jieba>=0.42.1`（中英文混合 BM25 索引与查询分词）
- 入口脚本：
  - `paper-rag-mcp = "paper_rag.mcp_server:main"`（供三端直接以绝对路径拉起，避开 GUI 应用 `PATH` 缺失 `uv` 的坑）
  - `paper-rag = "paper_rag.cli:main"`（终端管理 CLI：`warmup` / `sync` / `search` / `status` / `mount-primary`）

#### [NEW] [config.toml](../config.toml)
集中管理路径、模型与分区挂载，示例结构：

```toml
[paths]
theory_dir = "knowledge_base/theory"
primary_dir = "knowledge_base/primary"
index_dir = "knowledge_base/.index"
model_cache_dir = "knowledge_base/.cache/fastembed"

[embedding]
model_name = "jinaai/jina-embeddings-v2-base-zh"
idle_unload_seconds = 900  # 闲置 15 分钟自动释放内存

[chunking.theory]
chunk_size = 750
chunk_overlap = 120

[chunking.primary]
chunk_size = 550
chunk_overlap = 100

[retrieval]
vector_weight = 0.65
bm25_weight = 0.35
rrf_k = 60

[primary_projects]
# 可在此挂载外部论文工作区的一手目录（只读索引，不复制原件），例如：
# village_2026 = "~/.gemini/antigravity/scratch/paper-village/02_fieldwork"
```

#### [NEW] [src/paper_rag/config.py](../src/paper_rag/config.py)
- 使用 Python 3.12 内置 `tomllib` 解析 `config.toml`，将相对路径自动解析为基于配置文件所在目录的绝对路径；支持通过环境变量 `PAPER_RAG_CONFIG` 覆盖路径。
- 自动合并 `knowledge_base/primary/` 下的直接子目录与 `[primary_projects]` 中的外部挂载路径，统一形成一手项目注册表。

---

### 2. 文档解析与双策略学术切片引擎

#### [NEW] [src/paper_rag/parsers.py](../src/paper_rag/parsers.py)
统一解析 `.pdf`、`.docx`、`.md`、`.markdown`、`.txt`，返回带强溯源定位的结构化单元列表（`ParsedUnit`：文本、页码/行号范围、章节标题）：
- **PDF 解析（`pymupdf`）**：逐页使用 `page.get_text("blocks", sort=True)` 还原双栏论文正常阅读顺序；提取 PDF 元数据（标题/作者）；**内置扫描件检测**——若某 PDF 多页含大图但文本少于 20 字，自动记录警告提醒用户该文件为扫描图片 PDF（需 OCR），杜绝静默入库空切片。
- **DOCX 解析（`python-docx`）**：按文档自然顺序提取标题、正文段落与表格文本（Markdown 表格形式），记录段落编号与所属标题。
- **Markdown / TXT 解析**：保留精确起止行号（`L12-L45`）与标题层级（`# / ## / ###`），**对一手资料绝不改写、绝不润色任何标点与原话**。

#### [NEW] [src/paper_rag/chunker.py](../src/paper_rag/chunker.py)
区分两类知识的学术切片策略：
- **理论文献切片（`chunk_theory`）**：适度修复 PDF 英文行尾断词连字符（`-\n`），优先按章节 → 自然段 → 中英文句末标点切分，保留精确 `page_start`–`page_end` 与 `section` 路径，每片约 750 字符（重叠 120 字符）。
- **一手资料切片（`chunk_primary`）**：**原话零篡改模式**；优先识别访谈对话轮次（如 `访谈员：`、`受访者：`、`Q:`、`A:`、`[00:12:30]`）与自然段落边界切分，避免将同一受访者发言腰斩；记录精确行号或页码，每片约 550 字符（重叠 100 字符）。

---

### 3. 本地离线向量化与双库混合检索存储

#### [NEW] [src/paper_rag/embedder.py](../src/paper_rag/embedder.py)
- 封装 `fastembed.TextEmbedding`，实现：
  1. **懒加载（Lazy Init）**：MCP Server 启动时不加载模型（启动耗时 < 0.3s，不触发客户端超时），首次检索或同步时才加载。
  2. **stdout 绝对隔离保护**：加载模型与推理期间临时将 Python `sys.stdout` 导向 `sys.stderr`，禁用进度条，确保**绝无任何杂音污染 MCP `stdio` JSON-RPC 通道**。
  3. **闲置自动释放**：后台守护定时器监测 `last_used_at`，超过 `idle_unload_seconds`（默认 900 秒）后释放 ONNX Session 并 `gc.collect()`，大幅降低 16GB MacBook Air 多端同时开启时的常驻内存。

#### [NEW] [src/paper_rag/store.py](../src/paper_rag/store.py)
物理隔离两个 SQLite WAL 数据库：`theory.db` 与 `primary.db`，每库包含 4 张核心表：
- `meta`：记录 `kb_type`、`embedding_model`、`embedding_dim`、`schema_version`（若更换向量模型，自动校验维度一致性防止混用）。
- `documents`：`doc_id`、`source_path`、`relative_path`、`file_hash`（SHA-256）、`file_mtime`、`title`、`topic`（理论库子目录标签）/ `project`（一手库项目名）、`page_count`、`chunk_count`、`warnings`、`indexed_at`。
- `chunks`：`chunk_id`、`doc_id`、`chunk_index`、`content`（原始未改写全文）、`section`、`location`（如 `p.12-13` 或 `L45-L68`）、`embedding`（归一化 `float32` BLOB）。
- `chunks_fts`（FTS5 虚拟表）：存储经 `jieba.cut_for_search` 分词后的中英检索词流，支持原生 `bm25()` 排序。

**核心并发与检索机制**：
- **多进程并发安全**：启用 `PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=10000;`。Antigravity、Claude Desktop、Claude Code 三个独立进程可随时并发查询；通过 `PRAGMA data_version` 感知其他进程的增量写入并自动刷新内存向量矩阵缓存，绝不出现脏缓存或锁库报错。
- **混合检索（Hybrid RRF）**：
  1. 向量路：`numpy` 归一化矩阵点积（支持先按 `project` / `topic` / `doc_filter` 做 SQL 过滤，再计算余弦相似度）；
  2. 词法路：`jieba` 分词转义构造安全 FTS5 查询 + `bm25()` 评分（自动屏蔽 `-`、`:`、`"` 等 FTS5 语法冲突字符，确保搜 `A-03` 或 `"制度缝隙"` 稳定命中）；
  3. 融合路：使用 Reciprocal Rank Fusion（RRF）融合两路排名；同时支持 `mode="semantic"` / `"keyword"` 及 `exact_phrase` 逐字精准子串过滤（便于一手资料按原话片段或受访者代号精确反查）。

#### [NEW] [src/paper_rag/indexer.py](../src/paper_rag/indexer.py)
- 增量同步引擎（`sync_theory` / `sync_primary`）：
  - 对比磁盘文件清单与 `documents` 表中的 `file_hash`：未变动文件直接跳过（毫秒级）；新增/修改文件重新解析切片与向量化并在单个事务中原子替换；磁盘已删除文件自动清理索引记录。
  - **绝对只读保证**：同步引擎对源文件仅执行只读打开，绝不重命名、移动或修改任何理论文献或一手资料原件。

---

### 4. MCP Server、CLI 工具与多端接入

#### [NEW] [src/paper_rag/mcp_server.py](../src/paper_rag/mcp_server.py)
基于官方 `FastMCP("paper-rag")` 实现以下 9 个面向论文写作的专属工具：

| 工具名 | 作用域 | 核心能力与学术防呆设计 |
| :--- | :--- | :--- |
| `search_theory` | 理论文献库 | 按语义+关键词混合检索理论文献，支持 `topic`（子目录主题）筛选与 `exact_phrase` 精确匹配；返回标题、主题、路径、页码、章节与段落文本。 |
| `search_primary` | 一手资料库 | 按 `project`（论文项目分区）检索一手资料，支持 `doc_filter`（如按受访者文件名过滤）与 `exact_phrase`；每条结果显式标注 `[一手原话·只读溯源]` 与行号/页码，提醒大模型严禁改写原话。 |
| `get_chunk_context` | 双库通用 | 传入 `kb`（`theory`/`primary`）、`doc_id`、`chunk_index` 与 `window`（默认前后各 2 片），展开完整前后文，**彻底防止 RAG 断章取义**。 |
| `read_document_excerpt` | 双库通用 | 按切片序号分页顺序读取某篇核心文献或某份完整访谈记录的原文片段。 |
| `list_theory_sources` | 理论文献库 | 查看已入库理论文献清单（支持按 `topic` 与关键词过滤），便于大模型先摸清“库里有哪些文献”。 |
| `list_primary_projects` | 一手资料库 | 列出全部论文项目分区、对应磁盘目录及文件/切片统计。 |
| `list_primary_sources` | 一手资料库 | 列出指定论文项目下所有一手资料文件清单（含扫描件警告提示）。 |
| `sync_knowledge_base` | 双库管理 | 在对话中直接触发增量同步（支持只同步 `theory`、只同步 `primary` 或指定单个 `project`），并返回新增/更新/删除/警告明细。 |
| `kb_status` | 系统状态 | 返回双库统计、当前向量模型、缓存加载状态与目录路径。 |

#### [NEW] [src/paper_rag/cli.py](../src/paper_rag/cli.py)
提供终端管理命令，方便批量入库或脱离大模型排查：
- `paper-rag warmup`：预下载并验证本地 ONNX 模型（支持 `HF_ENDPOINT` 镜像参数）。
- `paper-rag sync [--kb all|theory|primary] [--project NAME] [--force]`：手动执行增量同步并输出清晰进度统计。
- `paper-rag search --kb theory|primary [--project NAME] "查询词"`：本地命令行直接测试检索效果与打分。
- `paper-rag mount-primary <project_name> <dir_path>`：将外部论文目录的一手资料文件夹一键写入 `config.toml` 挂载区。
- `paper-rag status`：打印双库状态与三端接入路径检查。

#### [NEW] [knowledge_base/theory/_README.md](../knowledge_base/theory/_README.md) & [knowledge_base/primary/_README.md](../knowledge_base/primary/_README.md)
放置极简放入说明（前缀 `_` 的说明文件默认跳过索引），并在根目录提供 [USAGE.md](../USAGE.md) 说明日常放文件、多项目切换与三端使用方式。

---

### 5. 三端 MCP 注册与写作引用规则

#### [MODIFY] `~/.gemini/config/mcp_config.json`（Antigravity 全局配置）
写入 `paper-rag` stdio MCP 配置，指向 `.venv/bin/paper-rag-mcp` 绝对路径。

#### [MODIFY] `~/Library/Application Support/Claude/claude_desktop_config.json`（Claude Desktop 配置）
先备份为 `claude_desktop_config.json.bak`，再无损合并 `mcpServers.paper-rag` 节点。

#### [MODIFY] `~/.claude.json`（Claude Code 用户级配置）
执行 `claude mcp add --scope user paper-rag ...` 官方命令注册，避免手改复杂状态字段。

#### [NEW] `~/.gemini/config/rules/paper-rag-writing.md`（Antigravity 按需触发规则）
创建 `trigger: model_decision` 规则文件：当用户要求检索知识库或引用文献/一手资料写作时，自动提醒 Antigravity：
1. 查理论文献必调 `search_theory`，查实证/访谈/档案必调 `search_primary` 并限定 `project`，严禁混源；
2. 凡需直接引用或长段转述，先调 `get_chunk_context` 展开上下文核实语境；
3. 引用一手资料原话时**一字不改**并保留出处定位；
4. 若未检索到相关证据，如实声明并标 `[待补文献/待核一手]`，严禁编造。

---

## Verification Plan

### Automated Tests

在 `<项目目录>/tests/test_rag_pipeline.py` 中编写并执行完整 `pytest` 自动化测试套件：

```bash
cd <项目目录> && .venv/bin/pytest -v
```

测试覆盖点（全部使用临时目录构造中英文 PDF、DOCX、Markdown 合成测试语料，不污染真实知识库）：
1. **双库物理隔离验证**：向 `theory/` 放入中英文理论 PDF 与笔记，向 `primary/project_a/` 与 `primary/project_b/` 放入两套不同访谈稿；验证 `search_theory` 绝不返回一手资料，`search_primary(project="project_a")` 绝不串出 `project_b` 或理论文献。
2. **多格式解析与页码/扫描件检测**：验证生成的多页 PDF 精确保留页码、DOCX 正确提取正文与表格、空白图片 PDF 正确输出扫描件警告。
3. **中英文混合检索与精准词法命中**：验证中文概念跨语言检索英文文献（向量路）、专有受访者编号（如 `A-03`）与精确中文原话片段检索（BM25 + `exact_phrase`）。
4. **上下文展开与原话保真**：验证 `get_chunk_context` 返回连续前后文，且一手资料切片文本与原文逐字完全一致。
5. **增量同步与删除清理**：新增、修改、删除文件后重新 `sync`，验证 SHA-256 跳过未变文件、更新已改文件、彻底清除已删文件切片。
6. **多进程 SQLite WAL 并发读写**：启动两个独立子进程（模拟 Antigravity 与 Claude 同时在线），一个并发高频查询、另一个触发 `sync` 写入，验证零 `database is locked` 错误且读进程通过 `PRAGMA data_version` 立即看到新入库文档。
7. **MCP Stdio 协议端到端握手验证**：以真实子进程方式通过 MCP Python Client 连接 `.venv/bin/paper-rag-mcp`，验证 `stdout` 无任何非 JSON-RPC 杂音、`list_tools` 列出全部工具并成功执行 `kb_status` / `search_theory` / `search_primary`。

### Client Integration & Manual Verification

1. **Claude Code 连通性验证**：运行 `claude mcp list` 确认 `paper-rag` 状态为已连接/健康。
2. **Antigravity 验证**：在右侧/菜单 **Additional Options (...) > MCP Servers** 确认 `paper-rag` 已出现且工具列表完整；放 1 篇示例理论 PDF 与 1 份示例访谈稿，直接对话测试“先同步知识库，再分别从理论库和一手库检索并展开上下文”。
3. **Claude Desktop 验证**：重启 Claude Desktop 后，在输入框工具图标中确认可见 `paper-rag` 的 9 个工具，发起一次检索测试验证与 Antigravity 读取到完全一致的索引结果。
