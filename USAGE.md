# Paper RAG Studio — 双库学术知识库与桌面工作台使用指南

本系统由 **桌面可视化工作台（`Paper RAG Studio.app`）** 与 **三端共享 MCP（Antigravity / Claude Desktop / Claude Code）** 组成，默认搭载本地离线 **`Qwen3-Embedding-0.6B`（INT8 ONNX，1024 维，32K 上下文，Apache 2.0）** + `jieba` BM25 混合初筛 + 可开关的本地多语言重排器 **`BAAI/bge-reranker-v2-m3-int8`（INT8 ONNX，8K 上下文，Apache 2.0）**，全程零 API 费用。

---

## 一、从桌面打开可视化工作台

直接双击桌面上的 **`Paper RAG Studio.app`**（也同步安装在 `/Applications/Paper RAG Studio.app`，支持 Spotlight 搜索与拖入程序坞）：
- 自动检测并拉起轻量本地后台（`http://127.0.0.1:8765`）；
- 自动以 Chrome 独立无地址栏 App 窗口打开，支持内嵌原版 PDF 浏览与切片透视。

---

## 二、双库与子库结构（与磁盘文件夹 1:1 映射）

- **理论文献库（全局共享）** → `knowledge_base/theory/`
  - 已预置可随时重命名/增删的 4 个理论子库：`01_核心理论`、`02_议题综述`、`03_研究方法`、`04_目标期刊范文`（支持再建二级子库）。
- **一手资料库（按论文项目隔离）** → `knowledge_base/primary/<论文项目名>/`
  - 默认项目 `default`（及界面新建项目时一键套用模板）包含：`01_访谈转录`、`02_田野笔记`、`03_政策与档案`、`04_反例与冲突材料`。
  - **外部只读挂载**：在界面点击一手库旁的 `⛓` 图标（或终端运行 `paper-rag mount-primary`），即可将现有论文工作区的 `02_fieldwork/` 只读挂入，界面严格锁定只读保护原件。

---

## 三、盘点缺口 & 与 AI 双向写作闭环

1. **看缺口**：打开即见「全局盘点总览」，通过空子库红点、目标收集进度条（如 `2 / 10`）、扫描件预警和「缺口待补清单」一眼识别还缺哪些文献和受访者视角。
2. **拖文件 & 打标注**：在任意子库拖拽导入 PDF / Word / Markdown / TXT，点击任意文件呼出右侧详情抽屉，可预览原文/PDF、透视 RAG 切片、维护年份/作者或受访者角色/自由标签/精读状态与清洗状态。
   - **长篇 PDF 自动分批解析**：超过 50 页的 PDF（如两三百页专著、长编年报告）会在后台自动按每批 30 页切割解析（继承跨批章节标题、自动释放 PyMuPDF 内存缓存）、分批向量化再无损合并为同一文档，同时界面同步按钮实时显示 `分批解析 第 X/Y 批`（可在 `config.toml` 的 `[parsing]` 调整阈值与批大小）。
3. **三端 AI 协作**：
   - 写论文时，Antigravity / Claude 可按理论子库、一手子库（如 `04_反例与冲突材料`）、标签、精读状态或清洗状态精准检索；
   - 让 AI 帮你做文献/田野缺口审计时，AI 可读取你的盘点总览（`list_kb_overview`）与待补清单（`list_kb_gaps`），并将新发现的资料缺口通过 `add_kb_gap` 直接写回桌面工作台（标明 `✦ AI 建议`）。

---

## 四、一手资料清洗工作台（v2 预留扩展说明）

在左侧导航栏点击 **「一手资料清洗（v2 预留）」**，可查看各项目的清洗状态分布（`原始未洗 / 待校对 / 已校对 / 已核验`）与已锁定的 6 条学术清洗边界护栏。底层 `studio.db` 已建好 `cleaning_rules`（实体词表）与 `cleaning_proposals`（AI 校对提案与人工审批状态）表，代码层已预留 `src/paper_rag/cleaning.py` 插件接口，后续确定人名/地名/公开事实校对和寒暄过滤策略后，可无缝迭代接入而不破坏现有索引与原始访谈稿。

---

## 五、常用终端命令

```bash
BIN=<你的PaperRAG目录>/.venv/bin/paper-rag   # 例如 ~/Documents/PaperRAG_macOS_Lite

$BIN search --kb theory "制度缝隙"              # 默认按 config.toml 开启 Reranker 精排
$BIN search --kb theory --no-rerank "制度缝隙"  # 单次关闭重排，纯看 RRF 混合初筛
$BIN sync                                      # 手动增量同步双库
$BIN mount-primary rural_2026 /path/02_fieldwork --sync  # 只读挂载外部目录
$BIN studio                                    # 手动在前台启动桌面工作台服务
```
