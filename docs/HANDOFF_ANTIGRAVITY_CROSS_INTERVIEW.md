# PaperRAG 跨访谈判别开发交接 · Antigravity

2026 年 12 月 20 日晚，上海时间。**本分支的选型已确定，接手后直接做 D0、D1。** 用户要求按[《跨访谈证据齐备后的语义判别与误退修正方案》](CROSS_INTERVIEW_DECISION.md)继续开发。该文是本任务的实施依据。本次交接只整理任务和验证基线，D0 至 D4 尚未落入产品。

## 给反重力的开工指令

> 在本机打开 `/Users/summer/PaperRAG`，阅读 `docs/HANDOFF_ANTIGRAVITY_CROSS_INTERVIEW.md` 和 `docs/CROSS_INTERVIEW_DECISION.md`，在现有 `codex/local-studio-v2.0.0` 分支继续开发。先核对工作树并复算基线，直接实现 D0、D1。先把末步判别从写账本中分离出来，保留原始意见、逐条件依据和改判原因，再依次解决人物身份、独立任次与调任、事件阶段、政策范围和例外。用冻结回执和虚构材料做新旧对照。保留现有授权、出处、版本失效、撤回、人工判断和历史回放。分阶段汇报改动、实测和未解决问题，更新本分支工作日志。不要覆盖并行改动、读取或外发真实研究材料、启动收费虚拟机、重启日常服务、推送或发布。

## 从哪里接手

|项目|交接时状态|
|---|---|
|本机与分支|在 Antigravity 中打开**现有本机目录**。分支名沿用旧版本号。最新研究成果只在本地，重新克隆公开仓库拿不到这套基线。|
|运行版|`v2.2.0`，已启用 R3 修正版 `d14afe8`。本机健康接口 `http://127.0.0.1:8765/api/health` 已核对。版本号本身不能证明某项新功能已启用。|
|验收与选型|`ea36e7e` 记录 R3 验收，`c59d30e` 保存调研、实验与本轮方案。两者之间没有改动产品代码。交接文档提交会位于其后。|
|共享工作区|交接前已有改动的 [工作日志](CHANGELOG_2026-12-20_v2.2.0.md) 和 [设计原则](DESIGN_PRINCIPLES.md)，另有未跟踪的 `docs/HANDOFF_2026-12-20.md`、`docs/archive_20261208/`。上午的主对话交接记录停在 v2.1.2。本任务按这里的晚间状态和实际代码接续。|

先执行以下只读检查。若已有后续提交，核对差异后继续，保留当前进度。只暂存自己的改动。工作日志有并行编辑时按块暂存，不批量提交、回退或清理别人的文件。

```sh
cd /Users/summer/PaperRAG
git status --short --branch
git log -6 --oneline
git diff --stat c59d30e -- src tests scripts pyproject.toml uv.lock
git diff -- docs/CHANGELOG_2026-12-20_v2.2.0.md
```

**本机隔离**　日常后台使用这个目录，网页资源也可能直接从工作树读取。测试用临时资料库和隔离端口，新增前端控件须识别后台能力。保留原有入口，避免开发过程影响日常核对。当前无需访问 `config.toml` 中的凭据、知识库正文、历史盲标或私有映射。

## 已经确定的产品行为

1. **默认本机核对。** 研究者授权后，助手独立阅读允许的原话与补证。本机核对来源、区间、版本、权限和结论依赖的条件。有疑点时才建议定向复核，研究者决定是否追加和是否采纳。
2. **区分三种情况。** 规则没有识别出条件时注明本机未核实。关键前提确实缺失时指出先查哪一端。有效证据相互冲突时并列展示双方原话和理由。网络失败单列为未完成，不能用它推断缺证。
3. **保持人工决定独立。** N 表示两说可并存或当前条款不适用，T 表示同次事件时间差异，C 表示同一事实的相反叙述，R 仅提示规定与执行差异，U 表示待核。继续保留异写、机构等旧提示。助手意见不自动改稿、不合并身份、不写入研究证据。
4. **硬检查不能让步。** 跨项目、超出核准范围、失效版本、错引、重复或伪造编号、必要依据未提交或未完整引用、关键截断与超额均不能放行。允许同侧两条，仍最多引用两条补证。可见段不自动成为必引段。代号稿授权不能借原稿或身份表补全关系。
5. **先做指定原话对。** 保留 `cited-1`、`focus-2` 和旧版 JSON、HTML 回放。拟议的 `focus-3` 属于 D2。批量发现、扩大引用额度、向量缓存和转写工作沿用各自待办。

## 第一批开发清单

### D0　先解释系统为什么改判

- [ ] 先写特征测试。用 M1a、J1c、E1a、P1a 固定旧行为，用 J20a、E20a 固定不能无依据放行的边界。选择一组有效回执，确保新旧路径收到同样的原话、引用和来源属性。
- [ ] 从 [定向复核绑定](../src/paper_rag/consistency/focused.py#L682) 与 [旧目录绑定](../src/paper_rag/consistency/service.py#L259) 提取不写库的末步判别函数。保留旧路径的回放能力。不同协议对助手建议的采纳方式原本就有差异，不要顺带改写。
- [ ] 让判别结果区分助手原判、逐项本机判断、支持位置、有效反证、缺项及优先查问端、改判原因和最终提示。继续使用 [追加事件账本](../src/paper_rag/consistency/ledger.py#L90)，绑定项目、批次、原话对、材料版次、核准副本及补证和缺项修订。历史缺字段标为未记录，不反推旧答案。
- [ ] 同步核对 [落库复验](../src/paper_rag/consistency/service.py#L168)、[历史依赖](../src/paper_rag/consistency/focused.py#L763)、[缺证与撤回](../src/paper_rag/consistency/gaps.py#L230) 和 [离线校验](../src/paper_rag/consistency/offline.py#L24)。在途变更拒绝旧回执，撤回按实际依赖失效，重新关联不恢复旧结论。导出不得带出未授权片段、备注或映射。

**D0 完成标志**　同一回执可以在临时库中复现旧结果，能说清哪项检查改变了状态。新增记录重开、失效、撤回及离线回放均可验证。新逻辑尚未通过验收时保留旧行为。

### D1　分开判定四类条件

|代码与顺序|实现目标|优先正反例|
|---|---|---|
|[人物](../src/paper_rag/consistency/comparison.py#L136)|区分发言人和被谈论者。编号须有发号范围、有效期和复用检查。把反问、传闻、更正和明确断言分开。|M1a 已明确异人，日期不同不应再否决。M2c 编号复用不能合人。M3b 反问不能当断言。|
|[任次](../src/paper_rag/consistency/comparison.py#L192)|身份、单位沿革、岗位、任期、调动与“首次”的范围分别建证。两地独立任命可以并存，同时保留身份未定。|J1a 分任不证明异人。J1c 同人调任不等于同一次就职。J20a 两块店牌不足以证明两份任命。|
|[阶段和时间](../src/paper_rag/consistency/comparison.py#L192)|先核实项目、批次、动作、对象与收款端，再比较日期。两端有明确依据才可断言阶段不同。|E1a 联调和载客可并存。E1b 同一动作异时应保留分歧。E20a 门头颜色无法说明“启用”含义。|
|[条款](../src/paper_rag/consistency/comparison.py#L294)|以来源类型确定哪侧是政策。逐项检查有效版本、对象、地点、触发日、具体义务与例外要件。|R3 的 09、12 条款都在右边。周日免缴须核对办理日。“无免签例外”明确否定例外。P11 免购票不免登记。|

**D1 完成标志**　[汇总判断](../src/paper_rag/consistency/comparison.py#L434)能返回逐条件原字和理由，旧规则的日期信号不再一律把 N 变成 U。角色与原话同时换位时结论不漂移。只改变关键否定、任次、阶段或例外时结果有可解释的变化。分别报告可判误退、缺证定论、身份误合并和错用政策，不能靠增加 U 或放宽所有拦截改善分数。

## 实验依据与可复制的基线

先开[离线逐题回放](interview_decision/report.html)，选择“旧规则误退”，点路线名查看引文。再看[实验报告](interview_decision/README.md)、[R3 验收](CROSS_INTERVIEW_R3.md)与[调研来源](interview_decision/RESEARCH.md)。题目全部虚构，不能换算成真实质量指标。

- 主试 48 个版本。原生规则原型综合通过 31 个，Codex 直接读 45 个，附本机线索协作 43 个。同一份直接意见经现行末步后通过 33 个，33 个可判版本中新增 12 次误退。
- 30 份故意配错结论、但引用位置有效的回执，旧规则漏放 9 份，轻量检查漏放 28 份。实验目录的 [rules.py](interview_decision/rules.py) 只供对照，不能直接移入生产。
- [R3 五道旧题](interview_decision/original.json)重读时，完整选段 5/5、限定节选 4/5 符合预设标签且引齐所需依据。01 的节选缺左侧联调说明，应回检索补查。另有隐含缺证 J20a、E20a 被直接助手误放，且第二接收方在两题均无有效回执。不能将超时计作纠错成功。

在改代码前运行以下命令。使用归档回执和临时库，无需登录模型。交接时第一组 90 项通过，第二组全部离线复算通过。

```sh
cd /Users/summer/PaperRAG
(
set -e
export PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1
.venv/bin/python -m pytest -q --disable-warnings --tb=short \
  tests/test_consistency.py tests/test_consistency_support.py \
  tests/test_consistency_retrieval.py tests/test_consistency_r3.py tests/test_release_copy.py
for part in score followup faults review counter original compare audit
do
  .venv/bin/python -m "docs.interview_decision.$part"
done
)
```

[回放适配器](interview_decision/replay.py)会调用当前工作树里的真实判别代码。改动后若旧分数不同，先比较逐题差异，保留基线和旧版回放。不要用 `--store` 覆盖归档，不要用 `--fictional` 或 `--fictional-codex` 代替离线复算。新题、预设答案与新结果另存，避免按旧题编号或参考答案写规则。

## 后续交付与授权边界

- **D2**　按[协议设计](CROSS_INTERVIEW_DECISION.md#L76)接入独立判读、条件引证和有界补查。每个接收方单独预览。首次判断不给其他助手的意见。确有争议时另行授权一次独立复核，仍有分歧或超时转人工。反重力是本次开发环境，使用它开发不等于授权它读取真实访谈。
- **D3**　[清洗与研究证据共用入口](../src/paper_rag/web/consistency.js)展示条件、分歧和回跳。按[设计原则](DESIGN_PRINCIPLES.md)与[项目 UI 技能](../.agents/skills/paper-rag-ui-design/SKILL.md)核对交互，复验[原有流程](../tests/browser_consistency_e2e.py)和[补证流程](../tests/browser_consistency_retrieval_e2e.py)。
- **D4**　先冻结未参与调试的新题，再做真实产品路径的双平台、迁移、隔离、授权、版本与撤回验收。已确认错引、越权或无依据定论应阻止启用。上次 Windows 开机额度已结束，真实访谈和新增外发均须另按用户授权执行。双人标注与真实质量待办继续保留。
- **本分支只在本地推进。** 这轮未要求更新日常应用、上传公开分支、合并、打标签或发布。开发交付时列明提交、通过和未通过项、仍需人工裁决的案例，以及下一阶段任务。
