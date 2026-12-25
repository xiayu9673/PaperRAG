# 个人rag知识库 · 2026 年 12 月 24 日一手资料四级证据优先级检索加权

2026 年 12 月 24 日 · 本次在 [v2.5.0 正式版](CHANGELOG_2026-12-23_v2.5.0.md) 基础上，本机落地**一手资料四级证据优先级检索加权**（`03_政策与档案` > `02_田野笔记` > 已 AI 清洗的访谈转录 > 未清洗的访谈转录），全程不改写原始文件、严格保持理论文献库与一手资料库物理隔离，并支持在 `config.toml` 中热重载调整或开关。

## 一、新功能与核心能力升级

- **一手资料四级证据层级自动识别**：
  - **第一优先级（政策与档案，默认权重 `1.15`）**：自动识别 `03_政策与档案`（含子目录及去掉数字前缀的 `政策与档案` 目录，复用 `is_policy_path`）。
  - **第二优先级（田野笔记，默认权重 `1.08`）**：新增 `is_fieldnotes_path` 判定 `02_田野笔记`（含子目录及去掉数字前缀的 `田野笔记` 目录）。
  - **第三优先级（已 AI 清洗的访谈转录，默认权重 `1.03`）**：综合识别已发布至确认校对索引的校对稿（`review_version` 非空）、人工/系统标记为 `cleaned` 或 `verified` 的文档，以及存在已批准（`approved`）且未撤回清洗提案的活跃访谈文档（新增 `StudioStore.cleaned_primary_keys()`）。
  - **第四优先级（未清洗的访谈转录及其他未分类一手资料，默认权重 `1.00`）**：保持基准权重。
- **精排与非精排双路径统一生效、有界加权不淹没高相关证据**：
  - 在 `src/paper_rag/ranking.py` 新增 `primary_source_tier`、`primary_priority_weight`、`weighted_score` 与 `rank_primary_hits`，并在 `combine`、`finish_weak` 中接入优先级乘数。
  - **精排路径（`_apply_rerank`）**：保留原始 BGE `rerank_score` 不被篡改（确保弱召回判定阈值校准不受影响），在最终排序阶段按加权分排序；统一覆盖 Web 工作台（单库与双库检索）、通用 MCP `search_primary` 与 CLI。
  - **非精排路径（`search_primary(..., rerank=False)`）**：启用优先级时适度拓宽初筛候选池并应用同套四级权重；纯语义模式基于连续余弦相似度 `vector_score` 施加有界权重，避免平坦的 RRF 排名差导致低相关高权重文档压过精准匹配；`kb == "theory"` 的理论文献权重恒为 `1.00`，完全不受一手目录命名影响。
- **配置化与热重载支持**：
  - 在 `src/paper_rag/config.py` 新增 `PrimaryPriorityConfig` 并挂载至 `RetrievalConfig.primary_priority`，在 `config.example.toml` 与本机 `config.toml` 中新增 `[retrieval.primary_priority]` 配置节，依托 `DualKnowledgeEngine.reload_config_if_changed()` 自动热重载生效。

## 二、界面与交互精简

- **检索结果零界面噪音**：四级证据优先级加权作为底层排序增强静默运行，不在检索卡片或筛选栏新增开发术语、权重数字或额外开关，保持原有简洁阅读视图。

## 三、稳定性与问题修复

- **修复双库联合精排初筛阶段提前截断候补池的问题**：当 `search_primary` 携带 `reserve` / `followups` 作为双库精排初筛被调用时，不再提前扩批再截断 `hits[:top_k]`，保证弱召回二次追查与候补池完整传入 `_apply_rerank`。
- **修复非精排纯语义检索中平坦 RRF 排名差被优先级放大的问题**：`rank_primary_hits` 在纯语义模式下改用真实连续相似度 `vector_score` 参与加权，确保高相关下级证据不会被低相关上级材料盲目压制。
- **修复轻量检索评测器 `RankingRunner` 无 `config` 属性的兼容性问题**：`_apply_rerank` 对 `config` 与 `studio_store` 改为安全可选读取。

## 四、快速验收清单

- [x] **单元测试与端到端检索验证**：`tests/test_primary_priority.py`（6 项）覆盖四级分类与理论库隔离、`combine()` 有界加权、非精排 `rank_primary_hits()` 与 `finish_weak()`、`config.toml` 热重载配置解析、`StudioStore.cleaned_primary_keys()` 及精排/非精排端到端验证。
- [x] **全量离线回归门禁**：`tests/test_focused_recall.py`、`tests/test_release_audit.py`、`tests/test_retrieval_eval.py`、`tests/test_p2_ops_and_docs.py` 及全量离线 `pytest` 全部通过。
- [x] **原则 11 文案核对**：本次为本机检索排序能力增强，软件内界面入口与默认交互未变更，无需修改界面文案；待正式并入下一公开版本时再同步写入 `README.md` 与 `USAGE.md`。

## 五、待后续更新内容（Roadmap）

- [ ] **公开版本说明整合**：在下一正式版本发布时，将一手资料四级证据优先级加权说明合并入发布日志与使用指南。
- [ ] **结合真实田野检索日志持续校准权重**：在后续江村等真实课题检索中观察 `1.15 / 1.08 / 1.03 / 1.00` 乘数在长文档与短访谈混合场景下的实际排序表现。
