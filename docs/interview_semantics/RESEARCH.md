# 先确认两句话在比较什么

2026-12-20 · [实验规程](PROTOCOL.md) · [失败样例](../CROSS_INTERVIEW_P3.md) · [原有调研](../interview_consistency/RESEARCH.md)

这轮先追问三个具体问题。姓名相同、任职单位不同，能否认定是同一个人？同一工程说了两年，两个年份分别落在哪一步？一条规定能否管到这位受访者所说的那笔业务？考察的单位是一对有出处的陈述。没有亲自登录商用产品，以下只报告公开说明可核对的操作。源码按 GitHub 文件取回，再按提交复读并核对内容。没有复制产品代码或引入运行依赖。

## 一、主流产品怎样处理这些边界

| 工具与公开依据 | 可以核对的实现 | 适合在访谈里借用的做法与限制 |
|---|---|---|
| [NVivo 个案](https://community.lumivero.com/s/article/NVR1Win-Content-cases-cases)和[分类属性](https://community.lumivero.com/s/article/NVR1Win-Content-classifications-about-classifications?language=en_US) | 把分析对象建为个案，按属性描述和比较个案或文件 | 访谈稿、发言人、被谈论的人分开。同一人可跨稿出现，一个受访者也能在一句中谈两个人。 |
| [MAXQDA 片段矩阵](https://www.maxqda.com/help/mixed-methods/segment-matrix?view=full) | 按案例或分组变量并排查看同一代码的原段 | 同时展示单位、批次、年份的原话。不同组的差异可以是研究发现。 |
| [ATLAS.ti 引文关系](https://manuals.atlasti.com/Win/en/manual/Hyperlinks/HyperlinksCreating.html) | 用户指定源引文、目标引文和有名称的关系，可以跳回引文 | 同名排除、后续解释、阶段不同都应留依据。政策指向行为时，保持方向，不能按左右栏猜。 |
| [OpenRefine 实体核对](https://openrefine.org/docs/manual/reconciling/) | 可增加属性约束，展示候选，允许只处理当前单元格 | 姓名只提出候选。研究者确认一处，不扩散到项目中所有同名对象。 |
| [Senzing 结果审查](https://senzing.com/docs/tutorials/eda/eda_snapshot/)和[个体回查](https://senzing.com/docs/tutorials/eda/eda_basic_exploration/) | 单列可能匹配、歧义及相关特征 | 证据不足应能单独回查。例如“先后在两个单位工作”仍可能是同一人。 |
| [AWS Entity Resolution 传递匹配](https://docs.aws.amazon.com/entityresolution/latest/userguide/transitive-matching.html) | 区分分层匹配和通过中间记录连到已有组的做法，明确讨论过度匹配 | 访谈只保留可复验的逐对关联。即使甲与乙、乙与丙共享字段，也不自动归为一人。 |
| [Aeon Timeline 对象与角色](https://help.aeontimeline.com/article/20-key-concepts)、[日期精度](https://help.aeontimeline.com/article/45-representing-dates-and-durations) | 关联事件、角色和不同精度的起止日期 | 区分年、月、具体日与时间段。“2021 年”和“2021 年 11 月”可以并存。 |
| [Microsoft Power Automate 流程挖掘](https://learn.microsoft.com/en-us/power-automate/process-mining-processes-and-data) | 区分同一流程实例、具体活动、活动开始与结束时间 | 一个项目下可能有多个合同、动作和钱款流向。先核对批次和收款方，再比较日期。 |
| [Camunda 决策表输入](https://docs.camunda.io/docs/components/modeler/dmn/decision-table-input/)和[命中规则](https://docs.camunda.io/docs/components/modeler/dmn/decision-table-hit-policy/) | 输入逐列判定，可以要求唯一匹配，也可收集多条结果 | 主条款、补充条款和适用范围都要保留。两份文件同时命中，仍需核对版本、优先级和例外。 |
| [Oracle Intelligent Advisor 时间推理](https://docs.oracle.com/en/cloud/saas/intelligent-advisor/using-policy-modeling/Content/Guides/Use_Intelligent_Advisor/Use_Policy_Modeling/Temporal_reasoning/Temporal_reasoning.htm)和[触发日期](https://docs.oracle.com/en/cloud/saas/intelligent-advisor/using-policy-modeling/Content/Guides/Use_Intelligent_Advisor/Use_Policy_Modeling/Work_with_rules/Handle_rule_change/Use_trigger_dates.htm) | 用指定业务日期判断规则变化对属性的影响 | 区分申请日、受理日、发放日、条款生效日与访谈日。缺触发日期应提示查档。 |

这些说明支持交互与分工选择，没有一家文档能代替中文田野材料的准确率实验。

## 二、可复核的 GitHub 实现

| 实现及代码位置 | 读到的机制 | 在 PaperRAG 中怎样限制 |
|---|---|---|
| Splink [空值层](https://github.com/moj-analytical-services/splink/blob/9bda9d56f5e234d73a181407f2f402d757a984da/splink/internals/comparison_level_library.py#L88-L105)、[精确匹配与词频](https://github.com/moj-analytical-services/splink/blob/9bda9d56f5e234d73a181407f2f402d757a984da/splink/internals/comparison_level_library.py#L236-L257) | 缺失值单独处理，完全匹配可引入频率调整。[方法说明](https://moj-analytical-services.github.io/splink/topic_guides/comparisons/term-frequency.html)讨论常见值的证据权重 | 同名仍要核对机构、时点和独立身份线索。几份访谈不足以校准可靠的人口姓名频率。 |
| Graphiti [对象消歧](https://github.com/getzep/graphiti/blob/4c32cfe993c1d9ef8f07ffa283b00cb65cec7985/graphiti_core/prompts/dedupe_nodes.py#L65-L85)、[事实关系](https://github.com/getzep/graphiti/blob/4c32cfe993c1d9ef8f07ffa283b00cb65cec7985/graphiti_core/prompts/dedupe_edges.py#L39-L60) | 明确分开相似与同一，按两件事能否并存检查冲突，提醒保留限定语及进展 | 将“能否同时为真”放进判读。保留每位叙述者的证词，不让新说法自动废止旧说法。 |
| [PM4Py 活动顺序与时间边界](https://github.com/process-intelligence-solutions/pm4py/blob/035cf45457d4b6f66d0324111a2350a6fd52ae06/pm4py/algo/filtering/pandas/ltl/ltl_checker.py#L116-L159) | 先按同一实例关联，再按活动位置和时间间隔筛选 | 文中出现顺序可能是倒叙，只能比较陈述对应的事件时间。 |
| Microsoft Recognizers-Text [日期区间](https://github.com/microsoft/Recognizers-Text/blob/da7edcff59f669b2a460ab9d400e36298f0d658e/Patterns/Chinese/Chinese-DateTime.yaml#L175-L186)和[中文相对年](https://github.com/microsoft/Recognizers-Text/blob/da7edcff59f669b2a460ab9d400e36298f0d658e/Patterns/Chinese/Chinese-DateTime.yaml#L597-L612) | 分开表示年份、日期段与相对时间词 | 解析时保存原词和锚点。缺访谈日期，不允许拿系统今天代入。 |
| OpenFisca [参数取值时点](https://github.com/openfisca/openfisca-core/blob/294e98684ecadd0764e1a35ca55abb7116e5932f/openfisca_core/parameters/parameter.py#L214-L218)、[变量截止日和公式](https://github.com/openfisca/openfisca-core/blob/294e98684ecadd0764e1a35ca55abb7116e5932f/openfisca_core/variables/variable.py#L384-L431) | 按给定时点查参数，公式受适用期限制 | 可借用确定有效版本的结构。文件发布日期和实施日不同，入库日期不能代替实施日。 |
| Drools/KIE [匹配行](https://github.com/kiegroup/drools/blob/9ff1a5a2ec3990b94b814b6afc5d6c45b9feda3c/kie-dmn/kie-dmn-feel/src/main/java/org/kie/dmn/feel/runtime/decisiontables/DecisionTableImpl.java#L256-L272)与[汇总命中结果](https://github.com/kiegroup/drools/blob/9ff1a5a2ec3990b94b814b6afc5d6c45b9feda3c/kie-dmn/kie-dmn-feel/src/main/java/org/kie/dmn/feel/runtime/decisiontables/DecisionTableImpl.java#L97-L124) | 先收集符合输入的规则，再按命中策略输出 | 对关键适用字段增加“未知”，并保留多条证据。自然语言政策不直接编译成行政裁定。 |
| Google LangExtract [对齐状态](https://github.com/google/langextract/blob/0c2cd083f42a4ea5a38fdf6b135eca5e405cc271/langextract/resolver.py#L195-L220)与[字符位置](https://github.com/google/langextract/blob/0c2cd083f42a4ea5a38fdf6b135eca5e405cc271/langextract/resolver.py#L738-L751) | 标出精确、部分、模糊等对齐状态 | 近似检索能找候选。正式引用仍由原稿连续字串、角色和版次核验。 |
| OpenAI Agents SDK [输入检查执行次序](https://github.com/openai/openai-agents-python/blob/b8b429e430d56c197226cf22c2b541f41e01981f/src/agents/guardrail.py#L82-L111) | 可先执行检查，也可与模型并行，触发条件会阻断执行 | 范围、脱敏与预算都必须先于发送完成。 |
| Google ADK [受限循环和退出](https://github.com/google/adk-python/blob/0a39bd4e642f0cb7ba9eca7706fb624653e002a5/src/google/adk/agents/loop_agent.py#L96-L131) | 循环有次数和退出条件，可以从状态恢复 | 允许一次有目标的回读。授权不足、材料无关或读完仍不能确定时停止。 |
| LangGraph [中断和恢复](https://github.com/langchain-ai/langgraph/blob/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/libs/langgraph/langgraph/types.py#L977-L1003) | 恢复会重新执行所在节点，节点前部的副作用可能重复 | 在授权、请求、回执、转存之间分别记账，恢复前查已有回执，不重复收费或重复转存。 |

## 三、Agent 研究对实验设计的影响

- **相关上下文。** [跨文档事件身份的密集标注](https://aclanthology.org/2021.conll-1.39/)讨论事件只有部分相同的情形。[ACL 2025 的跨文档共指研究](https://aclanthology.org/2025.acl-long.1134/)把挑选有助于衔接指称的文字单独处理。由此构造主句不变、补证改变的三联组，并追加相邻段与指定材料的对照。
- **缺证与例外。** [ContractNLI](https://aclanthology.org/2021.findings-emnlp.164/)将支持、矛盾、未提及和依据位置一起评价。[冲突长上下文研究](https://aclanthology.org/2025.emnlp-main.1742/)提示顺序和重复可能影响回答。[多答案冲突评测](https://aclanthology.org/2025.uncertainlp-main.13/)也将识别具体冲突对单列。因此单列未决、刻意调换左右顺序，并把漏选与判错分开。
- **低开销路径与按需补证。** [Anthropic 工作流与 Agent 分工](https://www.anthropic.com/research/building-effective-agents)、[LangGraph 路由与评估循环](https://docs.langchain.com/oss/python/langgraph/workflows-agents)和 [ADK 循环](https://google.github.io/adk-docs/agents/workflow-agents/loop-agents/)支持把固定检查、选择材料、回读和停止拆开检验。每一步只能读取本机列出的材料编号。测试比较直接判读、全范围小批补证、目录选读和结构化回执的实际收益。
- **过程和结果都验。** [OpenAI 工作流评测](https://developers.openai.com/api/docs/guides/agent-evals)与 [Anthropic 评测实践](https://www.anthropic.com/research/demystifying-evals-for-ai-agents)强调把失败变成可重复的试验。单独计入引文定位、格式失败、重复请求、错误线索和人审工作量。没有用第二个模型作真值，也没有向第三方上传运行轨迹。

这些方法只作为待检验的设计依据。试验中的 Codex 与反重力都是通过 PaperRAG 的无工具文本通道调用，由本机程序分配取证范围和独立复核任务。未安装或执行以上开源框架。
