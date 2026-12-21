# 个人rag知识库 v2.3.x · Apple Silicon 提速、同步防重与批量/自动离线 OCR（开发日志）

2026 年 12 月 21 日 · v2.3.1 正式发布后的性能与入库体验优化（本地开发中，尚未对外发布，沿用 v2.3.1 程序版本号）。[上一正式版 v2.3.1](CHANGELOG_2026-12-21_v2.3.1.md) · [使用指南](../USAGE.md)

> **本轮优化重点。** 解除 macOS LaunchAgent 后台能效核限速并调优 Apple Silicon ONNX 线程（实测本地向量化提速 4.5–5 倍、零向量漂移）；为「增量同步双库」增加前后端同范围防重合并；修补顶部「需检查」横幅的跨库分布提示与多库轮切跳转；新增**短纯扫描 PDF 自动本地离线 OCR（识别不足自动回退需检查并建议云端 OXR）**与面向大部头扫描书的**「批量离线 OCR」排队工作流**。

## 一、新功能与核心能力升级

- **解除 macOS LaunchAgent 后台能效核限速（4× 核心提速）**：将 `scripts/build_macos_app.py` 生成的 LaunchAgent 配置项 `"ProcessType"` 从 `"Background"` 调整为 `"Interactive"`。在 Apple Silicon（M1–M4）上，本地工作台后台的向量化、BGE 本地精排、PDF 解析与离线 OCR 不再被 `launchd` 强制压制到 `PRI = 4T` 节流态，可直接调用性能大核（P-cores）与全速 I/O。
- **Apple Silicon ONNX 线程自适应调优（额外 +13% 提速，零向量漂移）**：在 `src/paper_rag/embedder.py` 新增 `_recommended_onnx_threads()`，在 macOS `arm64`（无超线程）下按物理核心数自动配置 `intra_op_num_threads = min(8, max(4, cpus - 2))`（如 10 核 M4 为 8 线程、8 核 M1/M2/M3 为 6 线程，固定预留 2 核避免前台卡顿），并统一设置 `inter_op_num_threads = 1`；在 Windows / Linux / Intel Mac 上返回 `0`，保持 ONNX Runtime 原生对物理核心的自动识别，避免超线程抖动。
- **短纯扫描件同步自动本地离线 OCR（带质量校验与 OXR 回退）**：在 `config.py`（`[parsing]`）与 `indexer.py` 新增默认开启的安全阈值自动识别（可写目录、页数 `≤ 30` 页且扫描页占比 `≥ 80%`、`auto_local_ocr_enabled` / `auto_local_ocr_max_pages` 可配置）：同步时自动调用本机免费离线 OCR 生成 `.ocr.md` 并当场入库；若识别失败或页均有效字数不足（默认 `< 20` 字/页），自动清理无效 `.ocr.md`、保留「需检查」提醒并明确建议改用云端 OXR 深度解析，避免静默失真或误伤长书/混合图文 PDF。
- **批量本地离线 OCR 队列（面向大部头扫描件）**：新增 `LocalOcrBatch` 与 `POST /api/ocr/batch`、`POST /api/ocr/batch/{task_id}/cancel`，逐份串行执行本机离线识别、质量校验与增量入库，每完成一份即时可检索，支持通知中心实时页级进度与「停止后续识别」，只读外挂目录严格拒绝写盘（403）。

## 二、界面与交互精简

- **顶部「需检查」横幅显示跨库分布并支持轮切**：当理论库与多个一手项目同时存在待检查资料时，顶部横幅直接标明各库数量分布（如 `（理论库 3 · 江村 21）`），消除“总数与当前子库数量不一致”的困惑；已在「仅看需检查的资料」筛选态再次点击「查看需检查的资料」时，自动轮切到下一处待检查库/项目。
- **按需浮现的「批量离线 OCR」入口**：文献表工具栏仅在当前可写范围存在待识别扫描 PDF 时显示 `批量离线 OCR（N）`，平时保持零占位；弹窗支持全选、只选当前筛选与清空，展示总页数估算与本机引擎说明，提交后直达通知中心查看进度。

## 三、稳定性与问题修复

- **实测排除两项高风险“伪优化”并在源码留档防踩坑**：
  - **禁止对 `Qwen3-Embedding-0.6B-ONNX`（INT8）挂载 `CoreMLExecutionProvider`**：在 Apple M4 + `onnxruntime 1.32.0` 实测中，CoreML 仅支持全图 2228 节点中的 656 个（29.4%）并切分为 141 个碎片分区，且首次推理直接因 0 维空 KV Cache 张量报错崩溃（`Input (past_key_values.0.key) ... runtime shape ({1,8,0,128}) has zero elements. This is not supported by the CoreML EP.`），不会自动回退 CPU。
  - **不引入跨片段长度分桶（Length Bucketing）**：`theory.db` 分块集中在 714–750 字（分桶最多省约 2.8% 填充），实测几乎无加速；同时 `model_int8.onnx` 使用整批动态激活量化（`DynamicQuantizeLinear`），打乱同批成员会使同一条文本的向量余弦相似度偏移至 `0.9608–0.9820`（最大分量差 `0.052`），破坏与已入库向量的空间一致性。
  - **不盲目锁死 `intra_op_num_threads = 4`**：M4 实测（16 条真实分块，batch=8，正常优先级）下 `intra=4` 耗时 `6.72s`，反而慢于默认 `intra=0`（`6.36s`）；设 `intra=8` 降至 `5.53s`（且 `max_abs = 0.00e+00` 逐位一致），对比旧 `ProcessType=Background` 态（`1.5–1.6s/条`、同场争抢态 `49.96s`）实现约 4.5–5 倍实测提速。
- **「增量同步双库」前后端同范围防重合并**：修复上传向量化期间多次点击侧栏/横幅同步按钮或刷新后再点导致通知中心堆积多条「增量同步双库 · 排队等待中」卡片的问题；后端 `api_sync` 按 `(kb, project, force)` 单飞合并并返回 `already_running: true`，前端 `runSync` 结合本地活跃范围集合与服务端 `state.tasks.active` 防重提示，且避免 `renderSyncBanner()` 刷新覆盖忙碌中按钮文案。
- **补齐自动化回归测试**：覆盖 macOS `ProcessType == "Interactive"`、多平台 ONNX 线程计算、同范围并发同步合并、短扫描件自动本地 OCR（成功/低质量回退 OXR/超页数跳过）、批量离线 OCR 接口与只读拦截，以及顶部横幅分布与多库轮切。

## 四、快速验收清单

- [x] **LaunchAgent 调度核验**：本机重载 `LaunchAgents` 后，后台进程优先级由 `PRI = 4T` 升至 `PRI = 31`，8 个 ONNX 计算线程满速运行（CPU 利用率 ~774%，留 2 核不卡顿），增量同步自动跳过已入库文档并高速续跑。
- [x] **零向量漂移核验**：同批真实分块对比默认线程与 `intra=8, inter=1`，最大分量差 `0.00e+00`、余弦相似度 `1.000000`，`LocalEmbedder` 冒烟输出 `1024` 维单位向量。
- [x] **同步防重与离线 OCR 自动化验收**：`plutil -lint`、`node --check`、UI CSS 静态审计与 91 项后端/前端/文档回归测试全部通过。

## 五、待后续更新内容（Roadmap）

- [ ] **随下个补丁版（如 v2.3.2）统一发版**：合并 Windows 10/11 实机复测结果后，统一更新版本号并构建 macOS / Windows 四套安装包。
- [ ] **验证老用户升级覆盖 LaunchAgent 流程**：确认通过新版安装脚本升级的 macOS 老用户会自动将既有 `Background` plist 平滑覆盖为 `Interactive`。
