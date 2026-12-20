# 访谈匿名化与脱敏的产品及实现调研

2026-12-20 · PaperRAG 本地研究记录　｜　[实验协议](PROTOCOL.md)　[结果与方案](../INTERVIEW_PRIVACY_PLAN.md)

调研的单位是操作和数据的去向。产品部分核对公开手册与产品说明，开源部分对照固定提交的实现，论文部分用于提出可反驳的假设。没有登录商业产品上传材料，也没有把供应商宣传的指标当作实测。只在本机运行两套中文模型、PaperRAG 相关代码及实验脚本，两个现有 Agent 客户端只读独立的虚构测试包。

## 一、先分清三种决定

|研究者的决定|可借鉴的操作|需要在 PaperRAG 验证的风险|
|---|---|---|
|哪一处有风险|[MAXQDA 匿名项目副本](https://www.maxqda.com/help/report-and-export/save-project-anonymized?view=normal)用所选代码及子代码定位敏感文字，允许显示代码名，范围限于文本文档。其 [AI Assist 数据清单](https://www.maxqda.com/help/ai-assist/what-data-is-sent-to-large-language-models)还列出了有些操作会传文档名、代码名。|提供手选范围和分类。研究主题编码与隐私标记分开。正文处理完仍要检查标题、文件名、代码名、批注和附带上下文。|
|怎样保留研究意义|[Qualiservice 的 QualiAnon](https://www.qualiservice.org/en/the-helpdesk/tools.html)允许为同一信息设置多级概括。[UK Data Service 文本指南](https://ukdataservice.ac.uk/learning-hub/data-producer-support/preparing-data-for-sharing-and-reuse/anonymising-data-and-protecting-participants/anonymisationfortextdata/)把叙事、职业、地点的组合风险与过度匿名放在一起讨论。|保留“乡镇工作人员”有时比删去整句更有用。稀有经历需回看整段或整组，单独遮盖姓名不足以阻止辨认。|
|谁来拍板|[Dovetail 的建议与自动遮蔽](https://dovetail.com/changelog/automatic-redaction/)在项目中允许先看转录候选，另描述了媒体、摘录及引用联动。|优先逐处确认。音视频、摘要、引文、截图是独立泄露面。没有做过真实媒体处理时明确标为未覆盖。|
|什么时候开始|[Dedoose 访谈准备](https://helpdesk.dedoose.com/hc/en-us/articles/12904679163405-Interview-Data-Preparation)讨论文件命名、参与者编号及导入前准备。[ATLAS.ti 访谈格式指南](https://atlasti.com/guides/interview-analysis-guide/transcription-formatting)讨论化名与发言人标识，属方法建议。|在导入、整理和发送 AI 三个位置提醒。讨论方法的网页不足以证明存在自动识别器。|
|说话者是不是被提到的人|[NVivo 15 转录导入](https://community.lumivero.com/s/article/NV15Win-Content-files-import-audio-video-transcripts?language=en_US)与[按发言人等结构编码](https://community.lumivero.com/s/article/NV15Win-Content-coding-automatic-coding-techniques)区分转录结构及正文。|发言人、正文提及的第三人及录音时间分别处理。“受访者 1”只是稿内标签，不能用来跨访谈连人。|
|同名是否同人|[OpenRefine 的实体核对](https://openrefine.org/docs/manual/reconciling/)区分仅匹配当前格和扩展到同字面其他格，保留人工判断。[Tonic Textual](https://docs.tonic.ai/textual/dataset-configure-redaction/textual-datasets-select-handling-type)对给定值可产生一致替代。|“替换这一处”“关联已确认的同一人”分开。用 V 对照检验把字符串一致误当成人物一致的后果。|
|如何划定作用域|[Google Sensitive Data Protection](https://docs.cloud.google.com/sensitive-data-protection/docs/pseudonymization)说明结构化转换可用上下文限定一致性，多种变换的可逆性不同。|项目决定代号作用域。跨项目同名不共用实体或查询键。结构化字段的一致变换本身不能消解访谈别称。|
|怎样处理长度、原件及副本|[Azure 对话 PII](https://learn.microsoft.com/en-us/azure/ai-services/language-service/personally-identifiable-information/how-to-call-for-conversations)支持保长掩码等策略。[Amazon Transcribe 的输出选项](https://docs.aws.amazon.com/transcribe/latest/APIReference/API_ContentRedaction.html)把仅输出遮盖稿、同时输出两份稿分开。|可读代号会改变长度，需要原文与副本两套坐标。交付包从允许内容新建，避免把两种稿件放在同一下载包内。|

本文称可回查身份表的产物为“代号稿”或“脱敏副本”。[ICO 对关联风险的说明](https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/data-sharing/anonymisation/how-do-we-ensure-anonymisation-is-effective/)提示，能与其他信息相连时仍可指向个人。对外匿名性还取决于接收者知识、用途和其他材料，工作台不签发匿名性证明。

## 二、GitHub 固定版本走读

以下链接定位实际读过的代码或测试定义。借用结构、失败模式和评测思路。无第三方代码、权重或开源产品运行环境并入 PaperRAG。

|开源实现|可核对的机制|本轮取舍或实验对应|
|---|---|---|
|QualiAnon [Replacement](https://github.com/pangaea-data-publisher/qualianon/blob/152df31c594e02395d8ae2cd87ce89acc0728fc2/src/main/java/org/qualiservice/qualianon/model/project/Replacement.java#L16-L38)、[labels](https://github.com/pangaea-data-publisher/qualianon/blob/152df31c594e02395d8ae2cd87ce89acc0728fc2/src/main/java/org/qualiservice/qualianon/model/project/Replacement.java#L56-L87)、[按 UUID 查找](https://github.com/pangaea-data-publisher/qualianon/blob/152df31c594e02395d8ae2cd87ce89acc0728fc2/src/main/java/org/qualiservice/qualianon/model/project/ReplacementCollection.java#L47-L62)|替代对象有独立身份和多层标签，集合按内部 ID 检索。|内部实体、显示代号、一次出现各用单独标识，改显示名不改出处。|
|Presidio [识别](https://github.com/data-privacy-stack/presidio/blob/70af1e0af126d5d3931008395b79d380afd168a2/presidio-analyzer/presidio_analyzer/analyzer_engine.py#L316-L345)、[匿名化](https://github.com/data-privacy-stack/presidio/blob/70af1e0af126d5d3931008395b79d380afd168a2/presidio-anonymizer/presidio_anonymizer/anonymizer_engine.py#L90-L110)|识别侧处理上下文、重复及阈值，替换侧处理冲突和空格合并。|N 先合并候选范围再替换。生产设计需要保留全部原始候选，跨人重叠交给人工。|
|[OpenAI Privacy Filter 结果对象](https://github.com/openai/privacy-filter/blob/f7f00ca7fb869683eb732c010299d901457f19c3/opf/_api.py#L34-L62)及[替换实现](https://github.com/openai/privacy-filter/blob/f7f00ca7fb869683eb732c010299d901457f19c3/opf/_api.py#L117-L145)|结构化结果同时可带原文、片段和遮盖稿。[模型介绍](https://openai.com/index/introducing-openai-privacy-filter/)说明其为开放权重的分类模型。|未来可做离线比较项。本轮未运行此模型。禁止直接序列化完整检测结果发给外部服务或日志。|
|LegalMask [保护法规](https://github.com/RayBagel/LegalMask/blob/e68a79dafaac8f96402e603abb3fa6eb0095f4b1/core/processor.py#L50-L60)及[按姓分派](https://github.com/RayBagel/LegalMask/blob/e68a79dafaac8f96402e603abb3fa6eb0095f4b1/core/processor.py#L108-L116)|先保护法规引用，案件内为姓氏分配代号。|给研究事实设置反例。同姓、同字、同岗位仅作为检索提示，访谈中不直接推广案件的映射假设。|
|Splink [缺值](https://github.com/moj-analytical-services/splink/blob/9bda9d56f5e234d73a181407f2f402d757a984da/splink/internals/comparison_level_library.py#L88-L105)、[相等及频率](https://github.com/moj-analytical-services/splink/blob/9bda9d56f5e234d73a181407f2f402d757a984da/splink/internals/comparison_level_library.py#L236-L257)|缺失和相等是不同证据，精确匹配可调整词频。|未知职业或单位不增加同人把握。常见姓氏、通称权重应低，未在此小集估计概率。|
|[Graphiti 消歧提示](https://github.com/getzep/graphiti/blob/4c32cfe993c1d9ef8f07ffa283b00cb65cec7985/graphiti_core/prompts/dedupe_nodes.py#L65-L85)|要求指向同一现实对象，明确区分关联与重复。|把判断改写成可复查的两处关系，允许“暂无法判断”。提示词不能代替本地的禁止合并约束。|
|[LangChain PII 中间件](https://github.com/langchain-ai/langchain/blob/e05f625e5719bd82eb82e92790ee0fc2005caef4/libs/langchain_v1/langchain/agents/middleware/pii.py#L663-L680)|输入、输出、工具返回各有开关，支持阻断和其他替换。|逐渠道测试。输入处理对工具回读、调试日志和二次补证没有天然约束。|
|[OpenAI Agents SDK](https://github.com/openai/openai-agents-python/blob/b8b429e430d56c197226cf22c2b541f41e01981f/src/agents/guardrail.py#L82-L111)|输入检查可与首个模型请求并行，也能选择阻塞执行。|在序列化和建立外部请求前完成阻断检查，不能指望请求发起后再撤回。|
|[TAB 评测实现](https://github.com/NorskRegnesentral/text-anonymization-benchmark/blob/558e09e26d6b36f5f78440074e6a233946d98bd9/evaluation.py#L140-L174)、[Presidio Research 的跨度计分](https://github.com/data-privacy-stack/presidio-research/blob/6056700e15ec12c8b366e415bb61e958f01ed167/docs/span_evaluation.md#L93-L105)|前者统计实体全部提及，后者区分标注与预测范围和交并比。|完整保护按每处及每人分别统计。部分命中只用于诊断，余字仍可能有辨识性。|

本机实验运行 [PII Engineer 中文 NER](https://huggingface.co/pii-engineer/PII-Engineer-Chinese-NER-v1.0) 和 [Xenova 中文 NER](https://huggingface.co/Xenova/bert-base-chinese-ner) 的既有 ONNX 文件。取前者的人名、电话、证号、住址、出生日期和后者的人名、机构、位置、设施等标签，叠加中文数字与称呼等规则。运行时和文件校验值见 [models.json](models.json)。模型卡、量化版本、标签、离线依赖和分发权利还需逐项核验，尤其是转换模型及其[上游](https://huggingface.co/ckiplab/bert-base-chinese-ner)。实验可运行不等于应用可以分发。

## 三、Agent 可以看到什么、决定什么

|路线或依据|本轮可检验的假设|不会据此推断的结论|
|---|---|---|
|全项目一次读取及[结构化输出](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=chat)|A 在能读到人称、经历、转折和时间的情况下能否补足跨行关联。只交回逐处引用和代号，本地解释并核对。|客户端返回 JSON 不等于事实正确。单次受限任务不代表长时自主 Agent 或任意模型。|
|先在本机替换的 [Anonymous-by-Construction](https://arxiv.org/abs/2603.17217) 与可逆代理 [Veil-Then-Reveal](https://arxiv.org/abs/2610.22800)，均为预印本|C 保留语境、替换已知跨度，由模型补漏和连人。既算最终副本，也算模型第一眼能看到什么。|识别器漏项能穿过先行遮罩。不会把恢复表交给模型，也不把论文数据当作中文访谈效果。|
|[上下文充分性研究](https://arxiv.org/abs/2604.06409)，预印本|D 只给每处编号、同值组、职业线索组、相邻关系，不给姓名或句子。检查仅凭结构能保留多少身份判断力。|未发送正文仍可能暴露结构、关系和出现次数，不免除逐接收方授权。|
|[阻塞式检查及交接](https://openai.github.io/openai-agents-python/guardrails/)与[工作流安全](https://developers.openai.com/api/docs/guides/agent-builder-safety)|隔离工具，先固定可见范围，输出限于范围内片段。每次主动取证、扩窗、换模型都按新增披露看待。|没有运行开放工具、文件搜索、外网检索或真实身份推断。|
|[TAB](https://aclanthology.org/2022.cl-4.19/)、[Tau-Eval](https://aclanthology.org/2025.emnlp-demos.16/)、[适应任务的匿名化](https://aclanthology.org/2026.findings-acl.401/)及[身份去重基准 BPID](https://aclanthology.org/2024.emnlp-industry.40/)|隐私、语义效用、身份关联分别测。金额、否定、政策名、公众人物和时间等列为本任务保护项。|英文法律语料或结构化身份数据的成绩不能移用到田野访谈。这里的代号对计分是自定义，未复刻整套基准。|

## 四、对照实验能回答的问题

实验仅替换发现与关联决策，统一使用本机按原文位置计分。V 与 N 分离“全局替换”和“按线索试连”，C 与 D 检查可见上下文的作用，A 给出本批完整语境下的一次观测。三种 Agent 请求都禁止工具，主客户端相同。D 还少了补漏能力，不能把 C 与 D 的全部差异归因于正文数量。用另一客户端复查两个共享外号项目，检验结论是否依赖某个回答。已知风险与仍需实证的部分见[开发方案](../INTERVIEW_PRIVACY_PLAN.md)。
