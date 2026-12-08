# 实战测试与监控记录：《邓州市志（1990~2000）》卷七（农业）切分入库全流程

> **测试时间**：2026-12-06 11:00–11:06（CST）  
> **测试原则**：全程只读处理原始地方志，不修改 `src/paper_rag/*` 源码，真实调用 `Paper RAG Studio` HTTP API、CLI 与 SoMark OXR 接口并记录耗时、内存、状态码、日志与异常，用于定位真实场景下的问题与后续优化项。

---

## 一、原始文献样本画像与切分核验

| 项目 | 实测数据 |
| :--- | :--- |
| **原始文件** | `~/Desktop/<本地参考书目>/12776900_邓州市志__1990_2000_p839.pdf` |
| **文件体量 / 页数** | `87.98 MB`，共 `947` 页（`PDF 1.5`，`Pdg2Pic / FreePic2Pdf_Lib - v3.02` 生成） |
| **文字层检测** | 抽检多页均为 **0 字符（纯扫描图片 PDF）**，无任何可提取文本层 |
| **内嵌目录书签** | `1,223` 条；其中与「农业」相关的有效卷目为 **`卷七 农业`** |
| **书签偏移核查（重要发现）** | 内嵌书签将 `[229] 卷七 农业` 标在 **PDF 第 311 页**、将 `[321] 卷八 乡镇企业` 标在 **PDF 第 361 页**；逐页渲染核对后发现：PDF **p.309（原书 p.201）** 为「卷七 农业」扉页（套种示范田照片），**p.310（原书 p.202）** 为卷七**卷首总述**（含 1990–2000 年农业总产值、粮食产量、五大支柱产业、农民人均纯收入等核心宏观数据）；同理 **p.359–360** 为卷八扉页与总述。 |
| **最终精确切分范围** | **PDF p.309–358**（0-based `308..357`，共 **50 页**，对应原书印刷页码 **p.201–250**） |
| **切分产物与耗时** | `<临时输出目录>/邓州市志_1990-2000_卷七_农业_p201-250.pdf`；切分耗时 **`40.7 ms`**，输出 **`4.00 MB`（4,199,517 字节）**，保留并重映射 `94` 条目录书签（含补齐扉页与卷首总述 2 条）。 |

---

## 二、全流程监控数据表

| 阶段 | 执行动作 / 接口 | 状态 / 结果 | 耗时 | 服务端 RSS 内存 (`PID 70850`) | 关键观测与日志 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **0. 基线** | 启动后空闲态 | 正常在线 | — | `57,312 KB`（`55.97 MB` / `0.3%`） | `studio.log` 初始 `0` 行 |
| **1. 建项目** | `POST /api/project/create` (`邓州调研`) | `HTTP 200` | `1.5 ms` | — | 创建 `knowledge_base/primary/邓州调研` 及 4 个预置子库 |
| **2. 上传与初同步** | `POST /api/file/upload`（`sub_kb=03_政策与档案`, `auto_sync=true`） | `HTTP 200` | `26.5 ms` | `88,016 KB`（`85.95 MB` / `0.5%`） | `added_count=1`, `doc_id=1`, `chunk_count=0`, `batched_files=[]`；正确触发扫描件告警：`检测到 50/50 页疑似扫描图片无文字层，建议 OCR 处理后再重新同步。` |
| **3. 预览与原文件流** | `GET /api/files` / `/api/file/preview` / `/api/file/raw` | `HTTP 200` | `< 5 ms` | — | 原版 PDF 流返回 `4,199,517` 字节（`application/pdf`），`has_warning=true` |
| **4. Studio OXR 接口** | `POST /api/file/oxr-parse`（`batch_pages=20`） | **`HTTP 400`** | `0.02 s` | `93,776 KB`（`91.58 MB` / `0.6%`） | 返回 `{"error": "[Errno 2] No such file or directory"}`，**`studio.log` 未写入任何报错堆栈** |
| **5. 直接调用 OXR 引擎** | `parse_pdf_with_oxr(pdf, cfg.oxr, batch_pages=20)` | 成功返回（3 批），**但正文提取为空** | `~21 s`（3 批） | 独立进程运行 | 产出 `.oxr.md` 仅 `341` 字符，3 个批次均落入 `<!-- OXR 未识别到文本内容 -->` |
| **6. 原始 OXR 响应探测** | 单页直连 `https://free-oxr.somark.cn/api/v1/parse/sync`（原书 p.202、p.250） | `HTTP 200`, `code=0`, `任务成功` | p.202: `1,607 ms`；p.250: `1,148 ms` | — | **定位根因**：真实返回结构为 `data.result.outputs.markdown`，而 `oxr_client.py` 未覆盖该层级；实际识别准确率极高（数字、人地名、比值全部准确） |
| **7. 再同步 `.oxr.md`** | `POST /api/sync` (`project="邓州调研"`) | `HTTP 200` | `1,173.2 ms` | — | 将 341 字符空占位 `.oxr.md` 索引为 `doc_id=2, chunk_count=1` |
| **8. 文档标注（首次）** | `PUT /api/annotations`（误传 `rel_path`） | **`HTTP 400`** | `0.7 ms` | — | 返回 `缺少 relative_path`（与预览/OXR 接口字段名不一致） |
| **9. 文档标注（修正）** | `PUT /api/annotations`（传 `relative_path` 与 `read_status="skimmed"`） | `HTTP 200` | `< 5 ms` | — | 写入成功，但 `read_status` **静默回退为 `"unread"`**（未报错提示有效枚举值） |
| **10. 检索与重排冷/热态** | `POST /api/search`（`rerank=true` vs `false`） | `HTTP 200` | 冷加载 `924.4 ms`；热重排 `151.4 ms`；关重排 `35.9 ms` | **`1,744,896 KB`（约 `1.66 GB` / `10.4%`）** | `Qwen3-Embedding-0.6B` + `bge-reranker-v2-m3-int8` 双模型常驻后占约 1.66 GB（15 分钟闲置后自动卸载） |

---

## 三、SoMark OXR 识别精度抽检（与原扫描图逐字对照）

通过直接读取 `https://free-oxr.somark.cn/api/v1/parse/sync` 返回的 `data.result.outputs.markdown`，对照第 202 页（PDF p.310）与第 250 页（PDF p.358）原始扫描图进行核验：

1. **原书 p.202（卷七 卷首总述，耗时 `1,607 ms`）**：
   - `414634 万元`、`101290 万元`、`54838 万公斤`、`61806 万公斤`、`12.7%`、`81.4:1.14:16.64:0.42`、`69.78:0.79:28.94:0.49`、`1989.39 元`、`41.59 万头`、`94 万亩`、`135500 万公斤`、`139500 万元` **全部 100% 准确还原**。
2. **原书 p.250（第七章 水利·引丹刁河灌区·管理与水费征收，耗时 `1,148 ms`）**：
   - `10.8 万亩`、`6.5 万亩`、`28 亿立方米`、`900 多万亩次`、`300000 万公斤`、`250000 万元`、`9.75 万人`、`1.76 万头`、`陶岔、下洼、郝桥`、`878.3万元，年均79.8万元` **全部 100% 准确还原**，层级标题 `# 二、管理` 与 `(一)~(四)` 结构清晰。

> **结论**：SoMark OXR 对民国/当代铅印扫描地方志的版面还原与数字识别精度非常优秀、单页延迟仅 1.1–1.6 秒，**唯一阻碍其生效的是 `oxr_client.py` 的 JSON 取值路径与服务端环境变量污染**。

---

## 四、发现的问题清单（按优先级分级）

### P0（阻塞核心功能，必须优先修复）

1. **`oxr_client.py` 漏配 SoMark OXR 真实 JSON 路径，导致识别结果全量丢失**
   - **代码位置**：[src/paper_rag/oxr_client.py](../src/paper_rag/oxr_client.py#L41-L65) (`_extract_markdown_from_payload`)
   - **现象**：接口实际返回 `payload["data"]["result"]["outputs"]["markdown"]`，但代码只检查了 `data.outputs.markdown`、`data.markdown`、`outputs.markdown`、`result.markdown` 等路径，导致 50 页全部提取为空字符串并写入占位注释 `<!-- OXR 未识别到文本内容 -->`。
   - **连带风险**：当所有批次均未提取到任何文本时，当前仍会覆盖写入一个 341 字节的 `.oxr.md` 占位文件；`sync` 会将该空文件索引入库（`doc_id=2`），在检索时仅凭标题相似度产生**假阳性命中**（实测 `vector_score=0.7279`、`rerank_score=0.3606`）。

2. **后台服务继承失效的 `SSL_CERT_FILE` / 代理环境变量导致 OXR 请求瞬间失败**
   - **代码位置**：[src/paper_rag/oxr_client.py](../src/paper_rag/oxr_client.py#L76)、[src/paper_rag/web_server.py](../src/paper_rag/web_server.py#L834-L886)
   - **现象**：当 `paper-rag-studio` 由外部工具/终端启动并继承了临时 `SSL_CERT_FILE`（该临时文件在原会话结束后被删除），`httpx.Client()` 初始化时会直接抛出 `[Errno 2] No such file or directory`（`0.02s` 返回 `HTTP 400`）。
   - **建议**：在 `oxr_client.py` 与 `web_server.py` 启动阶段检测 `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` 指向的文件若不存在则安全忽略或回退系统/certifi 默认证书，同时为 `api_file_oxr_parse` 增加详细异常日志。

---

### P1（影响可用性、溯源精度与数据一致性）

3. **OXR 页码标签颗粒度过粗且未关联原书印刷页码**
   - **代码位置**：[src/paper_rag/oxr_client.py](../src/paper_rag/oxr_client.py#L148-L152)
   - **现象**：当前仅按切批区间生成 `## [原文页码 p.1-20]` 标题，20 页共用同一个位置标记；且对切出来的分卷 PDF（如本例原书 `p.201-250`），缺乏 `page_offset`（印刷页码偏移），学术引用时仍需人工换算。
   - **建议**：提供可选「逐页或每 5 页切分 / 原书起始印刷页码偏移（`printed_page_offset`）」配置，或在 `oxr_client.py` 内按批内页数更细粒度标注页码（`[原书 p.202 | PDF p.2]`）。

4. **OXR 同步调用阻塞 HTTP 请求，缺少前端实时进度反馈**
   - **代码位置**：[src/paper_rag/web_server.py](../src/paper_rag/web_server.py#L851-L869)
   - **现象**：`/api/file/oxr-parse` 在单次 HTTP 请求内串行跑完所有批次后再触发 `sync`，不更新 `/api/sync/progress`；遇到 150–300 页古籍/方志时，前端长时间无批次进度且有超时风险。

5. **已成功生成 `.oxr.md` 后，原扫描 PDF 在总览中仍持续算作 1 个文件 + 1 条警告**
   - **代码位置**：[src/paper_rag/indexer.py](../src/paper_rag/indexer.py#L735-L815)
   - **现象**：扫描件走 OXR 派生出 `.oxr.md` 后，`03_政策与档案` 下 `file_count` 变为 `2`，且总览始终提示 `warning_count: 1`（原 PDF 的无文字层警告），容易误导用户以为尚未处理。建议当同级存在有效非空 `.oxr.md` 时，将原扫描 PDF 的状态展示为「已派生 OXR 文本（原件只读保留）」并消除待处理红点警告。

6. **API 参数命名不一致与无效枚举静默回退**
   - **代码位置**：[src/paper_rag/web_server.py](../src/paper_rag/web_server.py#L497)、[src/paper_rag/studio_db.py](../src/paper_rag/studio_db.py#L17)
   - **现象**：
     - 预览/下载/OXR 接口使用 `rel_path`，唯独 `/api/annotations` 使用 `relative_path`；
     - `PUT /api/annotations` 传入不在 `VALID_READ_STATUSES` 中的 `"skimmed"` 时不报错而是静默回退为 `"unread"`；
     - `POST /api/search` 控制重排的参数名为 `rerank`，前端/外部调用若按语义传入 `use_reranker` 会被静默忽略。

7. **长 PDF 分批阈值边界 `>` 与直觉 `>=` 不一致**
   - **代码位置**：[src/paper_rag/indexer.py](../src/paper_rag/indexer.py#L248)
   - **现象**：`config.toml` 配置 `long_pdf_threshold_pages = 50`，代码判断为 `> threshold`，导致本次恰好 50 页的卷七 PDF 走单批解析而非分批流程（`51` 页才触发）。

8. **纯扫描件缺少「纯本地离线 OCR 兜底」（尤其是涉及敏感田野档案时）**
   - **机器实测**：当前 Mac 已原生内置 `/usr/bin/swift` + Apple `Vision` 框架（`VNRecognizeTextRequest`，支持本地中英文识别且零网络外传），而 `tesseract` / `ocrmypdf` 未安装。增加一个可选的 macOS Vision 本地 OCR 引擎后，即便涉密访谈扫描件不适合上传第三方 OXR 服务，也可在纯离线状态下完成高精度文字提取。

---

### P2（体验提升与高规模健壮性）

9. **缺少内置「PDF 按目录/页码范围切分」工具（含书签偏移提醒）**
   - 地方志普遍存在整书数百页且「书签页码跳过扉页与卷首总述」的问题（本例即漏掉 p.309 扉页与 p.310 卷首总述）。在 Studio 上传区或独立工具中增加「查看 PDF 目录并按页码范围切分导入（支持多包含扉页/总述偏移校正）」功能，可大幅降低人工处理 80–500 MB 整本扫描志书的门槛。

10. **大文件上传整包缓存在内存 & `studio.log` 异常观测不足**
    - **代码位置**：[src/paper_rag/web_server.py](../src/paper_rag/web_server.py#L394)
    - `await item.read()` 会把整份上传文件完整读入内存后再写盘，上传数百 MB PDF 时存在内存尖峰；建议改为流式分块落盘。同时建议为后端捕获的 `HTTP 400/500` 异常统一写入 `studio.log`，方便排查故障。

---

## 五、推荐优化实施顺序（供决策）

1. **第一优先级（立竿见影修复本次实战暴露的问题）**：
   - 修复 `oxr_client.py` 中的 `data.result.outputs.markdown` 提取路径，并在全空响应时拒绝覆盖/拒绝生成空占位 `.oxr.md`（直接抛出明确提示，避免假阳性入库）；
   - 修复失效 `SSL_CERT_FILE` 兜底与 `studio.log` 错误日志记录；
   - 同步清理当前 `邓州调研/03_政策与档案/` 下那份 341 字符占位 `.oxr.md`，重跑 OXR 解析与同步，即可立刻获得**全套 50 页邓州农业志的可检索文本库**。
2. **第二优先级（提升地方志/档案工作流体验）**：
   - 为 OXR 增加逐批进度写入 `/api/sync/progress`、支持原书印刷页码偏移标签、以及派生 `.oxr.md` 后自动消除原扫描 PDF 的红点警告；
   - 统一 `/api/annotations` 的 `rel_path` 兼容与无效枚举校验提示。
3. **第三优先级（进阶扩展）**：
   - 新增「PDF 目录切章 & 印刷页码映射」导入助手；
   - 接入基于 macOS 原生 `Vision` 框架的纯离线 OCR 备选通道（与 SoMark OXR 并列可选）。

---

## 六、全量优化实施与复测验收结果

> **实施完成时间**：2026-12-06 11:18（CST）

### 1. 本轮落地代码改动清单

| 级别 | 改进项 | 修改/新增文件 | 核心效果 |
| :--- | :--- | :--- | :--- |
| **P0** | 修复 SoMark OXR `data.result.outputs.markdown` 取值与空输出拒写 | [oxr_client.py](../src/paper_rag/oxr_client.py) | 精准提取 OXR 正文；若全部批次返回空文本则直接报错，绝不写入占位 `.oxr.md` 污染检索。 |
| **P0** | 失效 `SSL_CERT_FILE` 兜底与 `studio.log` 异常日志 | [oxr_client.py](../src/paper_rag/oxr_client.py) / [web_server.py](../src/paper_rag/web_server.py) | 当临时证书路径失效时自动回退 `certifi` 证书链，并为 HTTP 400/500 统一写入 `studio.log` 堆栈。 |
| **P1** | 接入纯离线 macOS Vision OCR 引擎（`.ocr.md`） | [local_ocr.py](../src/paper_rag/local_ocr.py) / [app.js](../src/paper_rag/web/app.js) | 基于本机 `/usr/bin/swiftc` + Apple `Vision` (`zh-Hans/zh-Hant/en-US`) 全离线逐页识别，涉密访谈扫描件零外传。 |
| **P1** | 原书印刷页码偏移（`printed_page_start`）与实时进度推送 | [oxr_client.py](../src/paper_rag/oxr_client.py) / [web_server.py](../src/paper_rag/web_server.py) / [app.js](../src/paper_rag/web/app.js) | 派生文本直接标注 `[原书页码 p.201-210 \| PDF p.1-10]`；`/api/sync/progress` 实时返回 `stage`（`oxr`/`ocr`/`sync`）与当前批次。 |
| **P1** | 有效派生稿自动消除原扫描 PDF 红点警告 & `>=50` 页分批边界修正 | [indexer.py](../src/paper_rag/indexer.py) / [web_server.py](../src/paper_rag/web_server.py) | 存在非空 `.oxr.md`/`.ocr.md` 时自动抑制原扫描 PDF 冗余告警；50 页起即触发分批向量化。 |
| **P1** | API 参数兼容与枚举校验 | [web_server.py](../src/paper_rag/web_server.py) | `/api/annotations` 兼容 `rel_path` 且对非法 `read_status`/`clean_status` 返回 HTTP 400；`/api/search` 兼容 `use_reranker`。 |
| **P2** | 内置「切分长 PDF / 地方志导入」工具 & 1 MB 流式上传 | [pdf_tools.py](../src/paper_rag/pdf_tools.py) / [web_server.py](../src/paper_rag/web_server.py) / [index.html](../src/paper_rag/web/index.html) / [app.js](../src/paper_rag/web/app.js) | 支持读入本地路径或上传大 PDF、预览目录与书签偏移提醒、按页码范围切分并重映射书签直接入库。 |

### 2. 优化后复测实测数据

| 验证项 | 实测结果 |
| :--- | :--- |
| **全量离线自动化测试** (`HF_HUB_OFFLINE=1 .venv/bin/pytest -v`) | **12/12 全部通过（8.24 s）**：新增覆盖 OXR `data.result.outputs.markdown` 解析与空输出拒写、失效 `SSL_CERT_FILE` 兜底、本地离线 OCR 与告警消重、PDF 目录检查与切分导入、`>=50` 页分批、API 校验一致性。 |
| **50 页《邓州市志·卷七》真实 OXR 全量解析 + 同步** | **`HTTP 200`（总耗时 `152.32 s`）**：分 `5` 批（每批 10 页，实时进度 `1/5`→`5/5`），成功识别并生成 [邓州市志_1990-2000_卷七_农业_p201-250.oxr.md](../knowledge_base/primary/邓州调研/03_政策与档案/邓州市志_1990-2000_卷七_农业_p201-250.oxr.md)（`54,793` 字符），入库 **`151` 个切片**；`邓州调研` 的 `warning_count` 由 `1` 清零为 **`0`**。 |
| **实测混合检索 & 表格还原质量** | 检索 `"1990年至2000年邓州农业总产值与五大支柱产业"` 精准命中 `414634 万元`（`rerank_score=0.9975`）；检索 `"引丹刁河灌区 水费征收"` 精准命中水费征收与管理局沿革；检索 `"烟叶 棉花 蔬菜 种植面积"` 精准命中 **`1990～2000年烟叶种植情况一览表`（完整 HTML `<table>`）**（`rerank_score=0.9666`）。 |
| **macOS Vision 离线 OCR 两页实测（p.202–203）** | 首次含 `swiftc -O` 编译耗时 **`18.71 s`**，识别 `2/2` 页共 `2,038` 字符，核心统计数字与段意准确，适合作为涉密扫描件的纯离线方案；公开地方志（含表格）仍首选 SoMark OXR。 |
| **Claude Code MCP 健康检查** | `claude mcp list` 返回 `paper-rag - ✔ Connected`。 |

