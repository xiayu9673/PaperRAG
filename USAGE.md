# Paper RAG Studio — 双库学术知识库与桌面工作台使用指南

本系统提供 **桌面工作台** 和 **标准 MCP 服务**，支持兼容 MCP 的客户端。默认使用本地 `Qwen3-Embedding-0.6B` 向量模型、`jieba` BM25 混合检索和可开关的 `BAAI/bge-reranker-v2-m3-int8` 本地精排。基础检索无需外部 API。

---

## 一、从桌面打开可视化工作台

双击桌面的「个人rag知识库」快捷方式。Windows 使用 Edge 或 Chrome 打开独立窗口，macOS 也可从「应用程序」启动。后台地址为 `http://127.0.0.1:8765`。

---

## 二、双库与子库结构（与磁盘文件夹 1:1 映射）

- **理论文献库（全局共享）** → `knowledge_base/theory/`
  - 已预置可随时重命名/增删的 4 个理论子库：`01_核心理论`、`02_议题综述`、`03_研究方法`、`04_目标期刊范文`（支持再建二级子库）。
- **一手资料库（按论文项目隔离）** → `knowledge_base/primary/<论文项目名>/`
  - 默认项目 `default`（及界面新建项目时一键套用模板）包含：`01_访谈转录`、`02_田野笔记`、`03_政策与档案`、`04_反例与冲突材料`。
  - **外部只读挂载**：在界面一手资料库标题栏点击「⋯ → 只读挂载外部目录」（或终端运行 `paper-rag mount-primary`），即可将现有论文工作区的 `02_fieldwork/` 只读挂入，界面严格锁定只读保护原件。

---

## 三、盘点缺口 & 与 AI 双向写作闭环

1. **看缺口**：在「全局盘点总览」查看理论文献、一手资料和待补缺口。需要识别的扫描件会在文献列表中提示。
2. **拖文件 & 打标注**：在任意子库拖拽导入 PDF / Word / Markdown / TXT，点击任意文件呼出右侧详情抽屉，可预览原文/PDF、透视 RAG 切片、维护年份/作者或受访者角色、自由标签与一手资料清洗状态。
   - **长篇 PDF 自动分批解析**：超过 50 页的 PDF（如两三百页专著、长编年报告）会在后台自动按每批 30 页切割解析（继承跨批章节标题、自动释放 PyMuPDF 内存缓存）、分批向量化再无损合并为同一文档，同时界面同步按钮实时显示 `分批解析 第 X/Y 批`（可在 `config.toml` 的 `[parsing]` 调整阈值与批大小）。
3. **通过 MCP 协作**
   - 兼容 MCP 的客户端可按理论子库、一手项目与子库、标签和一手资料清洗状态检索。
   - 让 AI 帮你做文献/田野缺口审计时，AI 可读取你的盘点总览（`list_kb_overview`）与待补清单（`list_kb_gaps`），并将新发现的资料缺口通过 `add_kb_gap` 直接写回桌面工作台（标明 `✦ AI 建议`）。

---

## 四、一手资料清洗工作台（v2 预留扩展说明）

一手资料详情目前支持维护清洗状态。独立清洗工作台、实体校对和提案审批仍在后续计划中，侧栏暂时隐藏该入口。

---

## 五、常用终端命令

### macOS / Linux（bash / zsh）

```bash
BIN=<你的PaperRAG目录>/.venv/bin/paper-rag   # 例如 ~/Documents/PaperRAG_macOS_Lite/.venv/bin/paper-rag

$BIN search --kb theory "制度缝隙"              # 默认按 config.toml 开启 Reranker 精排
$BIN search --kb theory --no-rerank "制度缝隙"  # 单次关闭重排，纯看 RRF 混合初筛
$BIN sync                                      # 手动增量同步双库
$BIN mount-primary rural_2026 /path/02_fieldwork --sync  # 只读挂载外部目录
$BIN studio                                    # 手动在前台启动桌面工作台服务
```

### Windows（PowerShell）

```powershell
$BIN = "<你的PaperRAG目录>\.venv\Scripts\paper-rag.exe"  # 例如 D:\PaperRAG\.venv\Scripts\paper-rag.exe

& $BIN search --kb theory "制度缝隙"                      # 默认按 config.toml 开启 Reranker 精排
& $BIN search --kb theory --no-rerank "制度缝隙"          # 单次关闭重排，纯看 RRF 混合初筛
& $BIN sync                                               # 手动增量同步双库
& $BIN mount-primary rural_2026 D:\Projects\02_fieldwork --sync  # 只读挂载外部目录
& $BIN studio                                             # 手动在前台启动桌面工作台服务
```
