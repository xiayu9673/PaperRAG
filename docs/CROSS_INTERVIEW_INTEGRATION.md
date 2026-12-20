# 跨访谈语义判别 · 主线协议对齐与集成方案

2026-12-20　｜　[侧栏交接](HANDOFF_SEMANTIC_DEPTH_ANTIGRAVITY.md) · [侧栏七类方案](CROSS_INTERVIEW_SEMANTIC_DEPTH.md) · [独立盲题评测](interview_semantic_depth/blind_v2/REPORT.md)

## 一、分支拓扑与无冲突产品提交边界

- **共同祖先**：`d14afe8`（R3 修正版）。
- **主线程 `codex/local-studio-v2.0.0`（`9f73815`）**：相对 `d14afe8` 共变更 88 份文档与实验归档，**未修改 `src/` 与 `tests/` 下的任何产品代码**。
- **侧栏分支 `codex/semantic-depth-7`**：将所有产品代码与自动化测试严格隔离在独立提交中（不含实验题库依赖，不触及语音转录分支 `codex/qwen-asr-v2.2.x`）：
  1. `6a76d9d`：单句坐标追踪（`facts.py`）、七类比较规则（`measures.py`、`semantics.py`）、显式可选逐项复核（`fact_review.py`）与双入口界面/离线回放。
  2. `b6d732f`：抽出无写库副作用的纯末步判别（`decision.py`），修复 K09/X16.1/X16.2/E1c 与 D1 四类条件，前端及离线回放分别展示明确反证、规则未识别与真实缺证，补齐 M1a/J1c/E1a/P1a/J20a/E20a 等 19 项保护测试。
  3. `f2bb465` + `76fc4a2`：补齐授权段内后置自纠/除外截断拦截（`fact_review.py`）、`checks` 标签一致性校验、下一步人工/补查/复核建议（无自动模型调用），以及 `blind_v2` 暴露的 4 项安全边界修复。

## 二、`focus-2 + facts-1` 与主线拟议 `focus-3` 协议对齐表

为避免同时维护两套并行定向协议并破坏历史回放，建议主线集成直接以 **`protocol="focus-2"` + 显式可选 `fact_protocol="facts-1"`** 作为 D2 落地方案，待真实客户端有效回执率验证后再评估是否需要新增 `focus-3`。

| 主线 `c59d30e` D2 设计项 | 当前 `focus-2 + facts-1` 落地状态 | 边界与协商项 |
|---|---|---|
| 保留 `cited-1` 与旧 `focus-2` 回放 | **已完成**。`decision.py` 独立封装 `evaluate_cited` 与 `evaluate_focused_legacy`，主线 `9f73815` 八组离线回放全部通过。 | 不改写历史回执或旧版导出包。 |
| 逐项条件与引文映射（`conditions` / `evidence`） | **已完成**。`checks: [[purpose, state, codes]]` 强制覆盖 `L`、`R` 和全部 `used`，补证同侧校验，且禁止 `C/T/R` 仅给 `distinct`。 | 保持 `used <= 2`（允许同侧两条），不扩大外发范围。 |
| 关键引文截断否定/更正/例外拦截 | **已完成**。`focused.quote` 拦截前置否定/限定/数字截断；`fact_review.inspect` 在同一授权段内拦截问句、后置自纠及后置复用/例外/缺页截断。 | 严禁读取未授权相邻段。 |
| 明确反证 / 规则未识别 / 真实缺证三态分离 | **已完成**。`decision.evaluate_focused_facts` 输出 `confirmed / unparsed / missing / blocked / counterevidence`，前端「判断回放」与离线 HTML 分别展示。 | 绝不把 `unparsed` 归入「有反证」；缺件绝不放行定论。 |
| 争议定向复核与防盲目换模型 | **已完成人工可控入口**。输出纯建议 `next_action`（反证建议 `peer_review`，缺证建议 `gather_evidence`，未识别建议 `human_verify`）；独立复核不传入首判意见；预览在存在缺件时明示「先补查、不要仅靠换助手定论」。 | **严禁自动触发第二模型调用或自动投票**。 |
| 细粒度 `reason_code` 与 `person / appointment / event / applicability` 嵌套对象 | **暂留协商**。当前靠 `checks` + 本机 `facts.analyze` 独立核验，减少小模型结构化 JSON 失效率。 | 建议在真实客户端回执率实测后，决定是否以 `facts-2` 或 `focus-3` 增量扩展。 |
| 双工作台共用入口与脱敏隔离 | **已完成**。「一手资料清洗」与「研究证据」共用 `consistency.js`；代号稿复核离线导出自动剔除 `fact_review / condition_summary / fact_outcome`。 | 保持隐私单向隔离，不写回身份映射。 |

## 三、受控集成步骤（待用户批准后在独立集成分支执行）

1. **前置核查**（在获准的集成分支上，基于 `9f73815` 或最新主线）：
   ```sh
   git merge-base --is-ancestor d14afe8 HEAD
   git diff --stat d14afe8..HEAD -- src tests
   ```
2. **仅移植产品与测试提交**（不覆盖主线已完成的 R3 文档、主线工作日志与 `docs/interview_decision/`）：
   ```sh
   git cherry-pick 6a76d9d b6d732f f2bb465 76fc4a2
   ```
3. **文档按块合入**：保留主线 `CHANGELOG_2026-12-20_v2.2.0.md` 与 `USAGE.md` 中的 R3 验收记录和未交终稿待办，只追加本轮语义判别条目。
4. **集成后必跑门禁**：
   - 全量 `pytest` + `tests/test_consistency*.py` + `tests/test_release_copy.py`
   - 主线 `docs.interview_decision.{score,followup,faults,review,counter,original,compare,audit}` 八组离线回放
   - `audit_ui_css.py` + `node --check src/paper_rag/web/consistency.js` + 双套 Chrome 浏览器 E2E
   - 新冻结一版未见盲题集（`blind_v3`）并获准后执行真实客户端、Windows 与跨机迁移验收。

## 四、隔离干跑集成验证结果

本轮在不修改主分支、不创建工作树的前提下，通过 `git archive 9f73815` 提取主线代码至临时目录，并将 `d14afe8..HEAD` 的 `src/` 与 `tests/` 产品补丁干跑应用到 `9f73815` 上：
- **补丁应用**：`git apply --check` **零冲突通过**（14 个文件）。
- **主线 8 组离线回放 + 全部 184 项一致性与文案测试**：在合并后的临时目录中**全部通过**，证明主线文档/试验基线与本分支产品代码完全兼容。
