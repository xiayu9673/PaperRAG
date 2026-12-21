# 个人rag知识库 v2.3.x · Apple Silicon 本地向量化与后台调度提速（开发日志）

2026 年 12 月 21 日 · v2.3.1 正式发布后的首个性能专项优化（本地开发中，尚未对外发布，沿用 v2.3.1 程序版本号）。[上一正式版 v2.3.1](CHANGELOG_2026-12-21_v2.3.1.md) · [使用指南](../USAGE.md)

> **本轮优化重点。** 定位并修复 macOS LaunchAgent 长期使用 `ProcessType = Background` 导致 Apple Silicon 后台服务被系统锁死在能效核（`PRI = 4T`）的性能瓶颈，并补充面向 Apple Silicon 的 ONNX Runtime 线程自适应调优；实测大批量入库向量化速度提升约 4.5–5 倍，且向量与已建索引 100% 逐位一致（零漂移）。

## 一、新功能与核心能力升级

- **解除 macOS LaunchAgent 后台能效核限速（4× 核心提速）**：将 `scripts/build_macos_app.py` 生成的 LaunchAgent 配置项 `"ProcessType"` 从 `"Background"` 调整为 `"Interactive"`。在 Apple Silicon（M1–M4）上，本地工作台后台的向量化、BGE 本地精排、PDF 解析与离线 OCR 不再被 `launchd` 强制压制到 `PRI = 4T` 节流态，可直接调用性能大核（P-cores）与全速 I/O。
- **Apple Silicon ONNX 线程自适应调优（额外 +13% 提速，零向量漂移）**：在 `src/paper_rag/embedder.py` 新增 `_recommended_onnx_threads()`，在 macOS `arm64`（无超线程）下按物理核心数自动配置 `intra_op_num_threads = min(8, max(4, cpus - 2))`（如 10 核 M4 为 8 线程、8 核 M1/M2/M3 为 6 线程，固定预留 2 核避免前台卡顿），并统一设置 `inter_op_num_threads = 1`；在 Windows / Linux / Intel Mac 上返回 `0`，保持 ONNX Runtime 原生对物理核心的自动识别，避免超线程抖动。

## 二、界面与交互精简

- 本次属于纯底层调度与推理性能调优，界面、按钮、设置项及索引数据结构保持完全不变；升级后旧索引可直接沿用，无需清空或强制重建。

## 三、稳定性与问题修复

- **实测排除两项高风险“伪优化”并在源码留档防踩坑**：
  - **禁止对 `Qwen3-Embedding-0.6B-ONNX`（INT8）挂载 `CoreMLExecutionProvider`**：在 Apple M4 + `onnxruntime 1.32.0` 实测中，CoreML 仅支持全图 2228 节点中的 656 个（29.4%）并切分为 141 个碎片分区，且首次推理直接因 0 维空 KV Cache 张量报错崩溃（`Input (past_key_values.0.key) ... runtime shape ({1,8,0,128}) has zero elements. This is not supported by the CoreML EP.`），不会自动回退 CPU。
  - **不引入跨片段长度分桶（Length Bucketing）**：`theory.db` 分块集中在 714–750 字（分桶最多省约 2.8% 填充），实测几乎无加速；同时 `model_int8.onnx` 使用整批动态激活量化（`DynamicQuantizeLinear`），打乱同批成员会使同一条文本的向量余弦相似度偏移至 `0.9608–0.9820`（最大分量差 `0.052`），破坏与已入库向量的空间一致性。
  - **不盲目锁死 `intra_op_num_threads = 4`**：M4 实测（16 条真实分块，batch=8，正常优先级）下 `intra=4` 耗时 `6.72s`，反而慢于默认 `intra=0`（`6.36s`）；设 `intra=8` 降至 `5.53s`（且 `max_abs = 0.00e+00` 逐位一致），对比旧 `ProcessType=Background` 态（`1.5–1.6s/条`、同场争抢态 `49.96s`）实现约 4.5–5 倍实测提速。
- **补齐自动化回归测试**：在 `tests/test_opt_ops.py` 断言 macOS LaunchAgent 必须写入 `ProcessType == "Interactive"`；在 `tests/test_model_cache.py` 新增 `test_recommended_onnx_threads_apple_silicon_and_other_platforms` 覆盖 Apple Silicon 多核心档位与 Windows / Linux / Intel Mac 路径。

## 四、快速验收清单

- [x] **LaunchAgent 调度核验**：本机重载 `LaunchAgents` 后，后台进程优先级由 `PRI = 4T` 升至 `PRI = 31`，8 个 ONNX 计算线程满速运行（CPU 利用率 ~774%，留 2 核不卡顿），增量同步自动跳过已入库文档并高速续跑。
- [x] **零向量漂移核验**：同批真实分块对比默认线程与 `intra=8, inter=1`，最大分量差 `0.00e+00`、余弦相似度 `1.000000`，`LocalEmbedder` 冒烟输出 `1024` 维单位向量。
- [x] **离线回归门禁**：`plutil -lint`、`test_model_cache.py`、`test_opt_ops.py`、`test_feedback.py`、`test_p2_ops_and_docs.py` 与 `test_release_copy.py` 全部通过。

## 五、待后续更新内容（Roadmap）

- [ ] **随下个补丁版（如 v2.3.2）统一发版**：合并 Windows 10/11 实机复测结果后，统一更新版本号并构建 macOS / Windows 四套安装包。
- [ ] **验证老用户升级覆盖 LaunchAgent 流程**：确认通过新版安装脚本升级的 macOS 老用户会自动将既有 `Background` plist 平滑覆盖为 `Interactive`。
