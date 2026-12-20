# 反重力开发交接 · 跨访谈七类语义判别

2026-12-20　｜　[操作说明](../USAGE.md#逐项事实与语义复核独立开发分支) · [本侧栏方案](CROSS_INTERVIEW_SEMANTIC_DEPTH.md) · [前期实验](interview_semantic_depth/README.md) · [开发题逐项结果](interview_semantic_depth/implementation.json)

**请在 Antigravity 打开 `/Users/summer/.codex/worktrees/paperrag-semantic-depth/PaperRAG`，分支 `codex/semantic-depth-7`。** 这里已有可运行代码。主目录、语音转录工作树、公开仓库均不是这份交接的工作目录。重新克隆拿不到本地提交。

## 给反重力的开工指令

> 先读本分支的 `docs/HANDOFF_SEMANTIC_DEPTH_ANTIGRAVITY.md`，核对目录、分支和未提交改动。保留产品提交 `6a76d9d`。先复算并补独立反例，检查 K09、X16.1、X16.2 及新旧协议边界，再对照本地 `9f73815` 的主线交接和 `c59d30e` 的语义判别方案，提取无写库副作用的末步判别函数。优先解决可判误退和关键前提缺件仍被放行，分别展示反证、规则未识别和真实缺证。不要修改主目录或语音分支，不要启动日常应用、发送真实材料、开收费虚拟机、推送、合并或发布。

## 两份交接怎样衔接

|位置|基线与进度|衔接办法|
|---|---|---|
|本工作树|从 `d14afe8` 分出。方案与原型至 `5829864`，产品和测试单独提交为 `6a76d9d3b1384df5e4699af1eeaa7f8980ee1c60`。|本侧栏 D0、D1 和 D2 首版在此，继续开发前先做兼容验证。|
|主线程|截至本次核对，`ea36e7e` 记录 R3，`c59d30e` 固定四类语义实验，`9f73815` 写出主线交接。三个提交相对 `d14afe8` 未改产品代码。|主线文档的“尚未落入产品”只描述主分支。主线 D0 至 D4 的范围和本侧栏 D0 至 D3 不完全重合。主线程的新规程和题库均保留。|
|语音分支|独立工作树 `codex/qwen-asr-v2.2.x`。|继续由原任务维护。这里只读 PaperRAG 已冻结原话、说话人和版次。不搬动音频、识别结果或身份表。|

在侧栏工作树执行以下只读检查。已有较新代码时先比较，不要重置。

```sh
cd /Users/summer/.codex/worktrees/paperrag-semantic-depth/PaperRAG
git status --short --branch
git log -8 --oneline
git show --stat 6a76d9d
git diff --stat d14afe8..codex/local-studio-v2.0.0 -- src tests
git show 9f73815:docs/HANDOFF_ANTIGRAVITY_CROSS_INTERVIEW.md
git show c59d30e:docs/CROSS_INTERVIEW_DECISION.md
```

如需在另一条已获准的集成分支复用产品代码，先核查 `git merge-base --is-ancestor 6a76d9d HEAD` 与相关文件差异。在没有等价实现时，单独移植上述产品提交即可取得八个后端文件、两个页面资源及两份测试。产品提交没有实验题库依赖。侧栏的研究记录、工作日志和用户指南与主线单独对照，保留主线已经完成的 R3 与所有未交终稿待办，不整份覆盖。此处没有执行集成操作。

## 代码地图

|入口|已完成的行为|注意事项|
|---|---|---|
|[facts.py](../src/paper_rag/consistency/facts.py) · [ledger.py](../src/paper_rag/consistency/ledger.py#L435)|按已选主引和有效关联项切分原话，标注问句、回答、否定、转述、假设、语气待辨和条款。每处有来源、版次、Unicode 区间和依赖。|仅对当前一对按需计算。主引过期直接拒绝。已撤补证和失效补证只给状态，不能重新参与现行计算。|
|[measures.py](../src/paper_rag/consistency/measures.py) · [semantics.py](../src/paper_rag/consistency/semantics.py)|比较实物单位、按户或按人及合计、全称与个体反例、政策时效和例外、事件阶段、同名转岗、原件控制。保留数量算式与需补查的端别。|这是与原流程并列的本机建议。未按新规则改写批量发现、旧意见或研究者裁决。口语省略、同音变化、无锚点的相对时间仍需人工核查。|
|[fact_review.py](../src/paper_rag/consistency/fact_review.py) · [decision.py](../src/paper_rag/consistency/decision.py) · [focused.py](../src/paper_rag/consistency/focused.py) · [service.py](../src/paper_rag/consistency/service.py)|指定原话对可另选逐项回执。末步判别拆入无写库副作用的 `decision.py`，分别评估旧 `cited-1`、旧 `focus-2` 和 `focus-2 + facts-1`。区分本机核实一致、规则未识别、真实缺证和明确反证。|保留旧 `cited-1` 和 `focus-2` 行为与回放兼容。`facts-1` 不再把普通解析失败归入「有反证」，也不放行缺少关键前提的定论。未改为主线拟议的 `focus-3`，无自动追加调用。|
|[offline.py](../src/paper_rag/consistency/offline.py)|有效关联或人工判断可带当时的条件和单句坐标。离线检查引用依赖、位置、版次绑定和回放摘要。|排除撤回和未选依赖。代号稿及未采纳建议不向离线副本追加助手条件细节。回放仍可能含原文。|
|[consistency.js](../src/paper_rag/web/consistency.js) · [consistency.css](../src/paper_rag/web/consistency.css)|一手资料清洗和研究证据共用「逐项事实与依据」。可定位单句、按端补查、记为缺证、定向复核和查看「判断回放」。|根据后台能力显示，沿用原始操作和焦点返回。没有新导航页。强调状态用文字，折叠区采用现有色板、13 至 14 像素、8 至 12 像素间距。|

### 调用契约

- `POST /api/consistency/facts` 复用库请求头和 `project / space_id / generation / run_id / pair_id / basis_revision / gap_revision`。返回 `version / clauses / checks / explicit / retired / blocked / kind / reason`。同一路径附 `fact_id` 重新核验并返回该句的 `anchor / proof / side`。不接收调用方自填的事实正文。
- `clauses[].key` 绑定批次、原话对、端别、关联 ID、来源版次、原文区间及规则版本。每个条件有 `facts` 与 `depends`。在至多十二条有效关联时按逆序试去除一条，只有能重算出相同条件、原因、状态与算式时才移除依赖。保留一组可重现依据，不穷举所有替代组合。更多关联保守保留全部。研究者明选的依赖、必核条件独立保留。
- 逐项模式要求回执额外包含 `checks`，每行给条件、状态和本轮证据号。只允许 `matched / distinct / missing`。L、R 及全部 used 号必须覆盖，补证须和所属端同列，不准借用未引用或别对的编号。仍只允许零至两条补证，同侧两条可用。助手申请补查后仍需用户预览，限定同接收方、型号、条件、端别、原文或代号稿范围。切换协议、版本或范围须重新预览。
- 新的逐项回执在传输给助手的短引上做并列检查。原有本机出处和合规检查保持。新模式下明确的单独问句或确定意见相冲突时保留待核。只对照可见证据，不能以项目私有笔记补足未知条件。没有修改自动采纳、证据转存、词表或身份关系。

## 开发回归与尚存风险

[数据](interview_semantic_depth/implementation.json)及[复算程序](interview_semantic_depth/implementation_check.py)比较已知题在**直接给定指定补证**时的本机标签，排除两道超出两条的题。各组不合并。原参考提供的补证有时只有一条或为空。这里不计检索、助手引用准确率、人工裁决或实际田野资料质量。

|开发回归|原本机分支|逐项建议（6a76d9d）|本轮续开发|可判仍待核|此前正确却退回|
|---|---:|---:|---:|---:|---|
|七类变体|17/42|42/42|42/42|0|无|
|历史远距题|16/25|23/25|24/25|1|无|
|前期主试合规版本|30/62|48/62|60/62|2|无|
|后编隐含指代|4/16|10/16|14/16|2|无|
|原先的 36 题留出组|17/36|20/36|30/36|6|无（K09 已修）|

这些题现在均参与过开发排错。将它们作为回归题，不再称为未见题。所有上述组中，本版没有在预设 U 的题目上给出确定意见（0 误放、0 退化、277 对左右互换 100% 对称）。这不保证新访谈不会误判。历史主试的原生、Agent 与协作三路线请另看[实验报告](interview_semantic_depth/README.md)。

**本轮已完成交接清单三处优先项：**

1. **K09 费用跨端归属与反例防护**：在 `semantics.py` 新增 `_fee_explained`，区分来源端与所解释的事实端，要求同一唯一金额、排他归属措辞、无混杂费用、无否定且物品对象一致，方采纳政策侧补证对行为端费用的说明。已补 5 组独立反例（同额违约金、混杂材料费、金额不等、否定归属、不同表具）以及多人同船未拆单防误报测试（`Cb/C4` 保持 U，`Ca/C4` 核验乘积后判 N）。
2. **X16.1 季节批次与 X16.2 相对时间锚点**：在 `measures.py` 接入共享季节批次核验与冲突季节拦截（X16.1、Ba/B1 判 N；无共享批次或跨季保持 U），并接入访谈日期锚定检查（X16.2 无访谈日期时保持 U 并精确指向缺日期端；同年度锚定时判 C；跨年度锚定时拦截误判 C）。
3. **主线方案协调（纯末步判别与四态区分）**：新增无写库副作用的 [decision.py](../src/paper_rag/consistency/decision.py)，从 `focused.bind` 与 `service.bind` 拆出末步判别。在 [test_consistency_decision.py](../tests/test_consistency_decision.py) 用 M1a、J1c、E1a、P1a 固定旧路径误退与 `facts-1` 放行/反证边界，用 J20a、E20a、E1c、M20a、P20a、P21b 固定缺证不放行边界。同步修复 `E1c` 无答间接问句误判 N 的缺口，前端「判断回放」与离线 HTML 分别展示明确反证、规则未识别和真实缺证。主线 `9f73815` 八组离线回放全部通过，D1 对应四套合成题（96 题）达 `main 48/48`、`silent 16/16`、`reserve 14/16`、`challenge 13/16`（0 误放、0 错判、0 缺证落入未识别）。

**后续待协调项**：见[主线协议对齐与集成方案](CROSS_INTERVIEW_INTEGRATION.md)与[84 组 / 252 版本盲题评测报告](interview_semantic_depth/blind_v2/REPORT.md)。产品提交 `6a76d9d`、`b6d732f`、`f2bb465`、`76fc4a2` 已在临时目录干跑验证可零冲突合入主线 `9f73815` 并通过 184 项测试与 8 组主线离线回放；`blind_v2` 已完成首轮盲评并修复其暴露的 4 处安全边界（现转为已拆封回归集），正式启用前仍须新冻结 `blind_v3` 并另行获准后开展真实客户端、Windows、跨机迁移、真实长稿与人工双标验收。

## 复验与交付

这棵工作树有独立虚拟环境。安装时需安装项目本身，MCP 子进程不能只依赖调用者的 PYTHONPATH。运行以下命令只触及合成测试和隔离环境，选用本机已有模型缓存。若没有本机 Qwen3 与 BGE 权重，两项模型测试会跳过。

```sh
cd /Users/summer/.codex/worktrees/paperrag-semantic-depth/PaperRAG
uv sync --offline --frozen --python 3.12
export HF_HUB_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
.venv/bin/python -m pytest -q --tb=short tests/test_consistency*.py tests/test_release_copy.py
.venv/bin/python -m docs.interview_semantic_depth.implementation_check --verify
.venv/bin/python -m pytest -q --disable-warnings --tb=short -rs
.venv/bin/python .agents/skills/paper-rag-ui-design/scripts/audit_ui_css.py
node --check src/paper_rag/web/consistency.js
```

[新增专项](../tests/test_consistency_depth.py)覆盖 69 项。[浏览器脚本](../tests/browser_consistency_retrieval_e2e.py)使用虚构材料、隔离端口和模拟服务。实测 Chrome、Edge 四档窗口，旧跨访谈、清洗、研究证据及脱敏流程在 Chrome 回归。另以同机临时库执行完整与轻量备份的生成、恢复、回查、撤回及回滚。没有启用日常应用、重启后台或改动语音工作树。

**尚未验收的项目**包括新协议的真实客户端有效回执率、独立新题、Windows、真正的跨设备迁移、真实长稿质量及人工双标。上次启动私有 Windows 的授权已结束。本次只开发，未触碰真实访谈、映射或录音，没有外发任何材料。将来在 Antigravity 中开发并不授权它读取真实材料。

### 跨工作树兼容性核对

在本工作树的临时目录只提取 `9f73815` 的合成实验记录，运行时加载当前侧栏的 Python 代码。原有八组离线回放逐组通过。这说明旧回放行为保持，不能据此认为主线 D0 至 D4 的全部要求已完成。

```sh
cd /Users/summer/.codex/worktrees/paperrag-semantic-depth/PaperRAG
(
  set -e
  lab="$PWD"
  mkdir -p "$lab/dist"
  scratch=$(mktemp -d "$lab/dist/replay.XXXXXXXX")
  git archive 9f73815 docs/interview_decision docs/interview_retrieval/r3 docs/CROSS_INTERVIEW_DECISION.md | tar -x -C "$scratch"
  cd "$scratch"
  export PYTHONPATH="$scratch:$lab:$lab/src" PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1
  for m in score followup faults review counter original compare audit
  do
    "$lab/.venv/bin/python" -m "docs.interview_decision.$m"
  done
)
```

本轮没有运行外发模式，没有写回主线记录。若新的研究分支已变动，先逐题确认输入范围和输出差异。请分开报告证据是否给齐、已引用的条件、规则意见和人工判断。

### 交接时的最终验证

产品提交 `6a76d9d` 在独立 macOS 环境全量通过 **632 项**，另有 1 项需要 Windows .NET Framework 编译器。包含 69 个新增专项和两项真实本机离线模型测试。Chrome、Edge 新流程覆盖 1360、1024、940、850 四档宽度，旧入口及同机备份恢复回归通过，静态检查未新增 P0 至 P3 问题。

[逐项事实与依据截图](interview_semantic_depth/facts-ui.png) · [窄窗判断回放截图](interview_semantic_depth/review-ui.png)。两张图均来自虚构材料和隔离项目。
