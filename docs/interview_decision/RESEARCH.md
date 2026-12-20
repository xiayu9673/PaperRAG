# 证据齐备后的判别方法调研

2026-12-20　｜　[预设规程](PROTOCOL.md) · [源码取阅清单](sources.json) · [R3 验收](../CROSS_INTERVIEW_R3.md)

研究问题是两条来源已经定位后，哪些条件使它们可比，哪一句原话足以排除分歧，何时仍须待核。先查产品公开文档与论文，再查看开源代码，最后将能验证的设计写入对照。产品表只列能从文档确认的行为，未对商业产品实机跑中文访谈，也不推断私有算法。链接按访问时页面和源码路径记录，代码清单另存取阅文件的 Git blob SHA。分支页面此后可能更新。

## 一、产品怎样保存事实和比较关系

|产品和出处|文档能证实的能力|对本轮问题的用处及限制|
|---|---|---|
|[MAXQDA Summary Grid](https://www.maxqda.com/help/summarizing/creating-and-editing-summaries)|摘要保留回到已编码原始片段的联系。|同一事项可以按受访者并排看。每个判别理由应能返回具体说法，不能只保存摘要。|
|[NVivo 个案](https://community.lumivero.com/s/article/NVR1Win-Content-cases-cases)与[框架矩阵](https://community.lumivero.com/s/article/NV14Win-Content-notes-framework-matrices?language=en_US)|个案有属性。矩阵中的摘要链接受行个案编码范围约束。|把发言人、被谈论的人和任命记录分开索引。个案名称相同仍不能证明身份。|
|[ATLAS.ti 共现表](https://manuals.atlasti.com/Win/en/manual/CodeCooccurrence/CodeCoOccurrenceTable.html)|同一引文或有交叠的引文可形成编码共现。|共现适合寻找可能有关的段，无法据此断言同一人、同一次动作。|
|[Dovetail 上下文问答引证](https://dovetail.com/changelog/citations-for-contextual-chat/)|问答可带回源链接。|结果页把“助手引用了什么”与“研究者采用什么”分开呈现。链接正确仍需核实上下文。|
|[Casefleet 事实与出处](https://support.casefleet.com/en/articles/9595939-facts-and-citations-explained)|把事件、陈述等事实记录与连接事实和来源的引证分别管理。|一次任命可有多份凭据。一条访谈亦可能回忆两次任命。先辨认候选事实再挂证据。|
|[Palantir Foundry 关系建模](https://www.palantir.com/docs/foundry/ontology/ontology-structural-guidance)|带日期、角色或状态的关系可用对象承载。|把甲在某地任某职的经历作为单独记录。人可以是同一人，任职有两段。无需把整套图平台引入个人库。|
|[Senzing 消歧说明](https://senzing.com/wp-content/uploads/Senzing-Entity-Centric-Learning_043024.pdf#page=4)|同等匹配多个实体时保留歧义，避免任意归并。|多人重名、编号跨机构复用时保留身份未定。若两次职务各自独立，可以先判两说可并存。|
|[Camunda DMN 命中策略](https://docs.camunda.io/docs/8.8/components/modeler/dmn/decision-table-hit-policy/)|决策表明确区分应命中一条和可能命中多条。|先列命中的条文和例外，避免第一处关键词具有否决权。不能凭规则排列次序决定政策效力。|

**对问题的直接启发。** 一条跨访谈对读至少要分别保存“说的是谁”“说的是哪次经历”“哪一步活动”“哪条约束实际适用”，以及每一项对应的原字。人物身份未定不必然妨碍排除不同岗位的时间冲突。已知是同一人也不能据此把调任前后两次报到合并。

## 二、GitHub 实现审读

下表的代码按实际文件查看。只比较可移植的处理机制。本轮没有安装这些项目、调用其托管服务或拿它们的论文指标作为 PaperRAG 分数。

|项目、定位|实际机制|迁移决定|
|---|---|---|
|[Splink 名字比较](https://github.com/moj-analytical-services/splink/blob/main/splink/internals/comparison_library.py#L985-L1024)|空值、精确相等、不同相似度区间等分层。|借用“没有信息”和“明确不同”的区分。姓名相似度只用于候选，英文姓名阈值不移植。|
|[dedupe 训练样本](https://github.com/dedupeio/dedupe/blob/main/dedupe/api.py#L1235-L1275)及[分群阈值](https://github.com/dedupeio/dedupe/blob/main/dedupe/api.py#L151-L191)|可取出不确定记录对并标注匹配、不同，再按分数分群。|将高分但履历不明的记录交人工，分离学习样本和验收题。对本库少量未裁决样本暂不训练自动合并器。|
|[Graphiti 边属性](https://github.com/getzep/graphiti/blob/main/graphiti_core/edges.py)及[关系处理](https://github.com/getzep/graphiti/blob/main/graphiti_core/utils/maintenance/edge_operations.py#L478-L501)|关系有来源和有效时间字段，可记录失效关系与新关系的对应。|区分访谈日期、所述任期、政策有效期、文稿修订。后一段任职不抹掉前一段。原话矛盾要留两条，不能把较晚的陈述当成事实更新。|
|[Stanford CoreNLP 时间注解](https://github.com/stanfordnlp/CoreNLP/blob/main/src/edu/stanford/nlp/time/TimeAnnotator.java#L26-L49)|相对时间可按显式文档日期解析。|只从相应访谈提供的可靠日期解析“去年”。缺时保留相对表达，不能用文件修改日补齐。|
|[MAVEN-ERE 数据结构](https://github.com/THU-KEG/MAVEN-ERE/blob/main/README.md#L5-L67)及[论文](https://aclanthology.org/2022.emnlp-main.60/)|事件共指、时间、因果及子事件分开标注。|试车和载客可属于同一项目而是不同步骤。同日发生也未必指同一次动作。|
|[HanLP 能力入口](https://github.com/hankcs/HanLP/blob/doc-zh/README.md#L44-L52)|列出中文语义角色与指代消解组件。|可作为将来本机提取候选的对照。跨轮次省略、方言和口误仍需原话验证。本轮没有将外部 NLP API 接入主资料。|
|[Catala 例外表示](https://github.com/CatalaLang/catala/blob/master/compiler/desugared/ast.ml#L123-L136)及[定义文档](https://book.catala-lang.org/en/5-4-definitions-exceptions.html)|例外可以指向明确标签或指定规则。|“周日免缴”应绑定到那条缴费义务，“无免签例外”是对例外存在性的否定。仅出现“例外”两个字无法判缺证。|
|[Open Policy Agent 未定义值](https://github.com/open-policy-agent/opa/blob/main/docs/docs/policy-language.md#L80-L104)与[Cedar 策略计算](https://github.com/cedar-policy/cedar/blob/main/cedar-policy-core/src/authorizer.rs#L101-L146)|前者显式区分未定义，后者分开收集允许、禁止、残留条件及错误。|档案没给出资格不等于明确不合格。研究工具只提示差异，不能照搬权限系统的默认拒绝或自动裁决。|
|[WiCE 数据格式](https://github.com/ryokamoi/wice/blob/main/README.md#L42-L82)及[论文](https://aclanthology.org/2023.emnlp-main.470/)|将大陈述拆成可验证的子陈述并关联最小证据。|给身份和任次分别计分。只答出“可以并存”仍可能把两个人误认成一个人。|

## 三、前沿 Agent 方案与评测

- [Anthropic 研究系统](https://www.anthropic.com/research/multi-agent-research-system)将资料收集、报告和引用定位分开。已经选定材料时，可直接使用本机的原字定位器，保留模型对语义关系的判断。[Claude 引用接口](https://platform.claude.com/docs/en/build-with-claude/citations)一类位置数据适合校验来源和区间，但不能单凭位置正确推断语义成立。
- [OpenAI 结构化输出](https://developers.openai.com/api/docs/guides/structured-outputs)约束返回格式，仍可能产生事实错误。[Agents SDK 的输出检查](https://github.com/openai/openai-agents-python/blob/main/src/agents/guardrail.py#L125-L173)支持记录检查结果和拦截信号。[流程评估](https://developers.openai.com/api/docs/guides/agent-evals)提供分步评估思路。因此保留原始输出、解析、原字校验和末次调整四层。这里只保存虚构回执，日常原文无需上传到云端评估平台。
- [Google ADK LoopAgent](https://google.github.io/adk-docs/agents/workflow-agents/loop-agents/)需要定义停止条件。[LangGraph 中断](https://github.com/langchain-ai/langgraph/blob/main/libs/langgraph/langgraph/types.py#L976-L1010)恢复时会重新进入节点，[官方文档](https://docs.langchain.com/oss/python/langgraph/interrupts)强调中断之前的副作用应能安全重做。对 PaperRAG，补查或请第二方都要单独预览和授权，旧答复仅作历史，一次已确认请求不能在恢复时自动重发。
- [ContractNLI](https://aclanthology.org/2021.findings-emnlp.164/)把支持、矛盾、材料未提及和证据区间一起评估。[选择性分类](https://proceedings.neurips.cc/paper/2017/hash/4a8423d5e91fda00bb7e46540e2b0cf1-Abstract.html)要求同时考虑系统愿意回答的比例和答错风险。因此将可判误退与缺证定论分开报告。只增加待核比例不能视为质量提升。

这些机制产生了三条可检验的路线。纯本机按条件提取和有限规则判别，单个助手直接从原字生成可核对的意见，协作模式另提供本机字面线索并在回执后做针对性检查。以同一条原始回执重放旧、新两种末步检查，可以将“助手本身错了”与“已有正确判断被挡回”区分开。
