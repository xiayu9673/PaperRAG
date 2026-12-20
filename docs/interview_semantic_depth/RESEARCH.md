# 跨访谈语义判别 · 可比条件与反例

2026-12-20　｜　[试验规程](PROTOCOL.md) · [实验记录](README.md) · [实施方案](../CROSS_INTERVIEW_SEMANTIC_DEPTH.md)

本次关心一个具体问题。两句原话和补证都能逐字定位，怎样知道它们真的在谈同一人、同一事件、同一份东西或同一种发放口径？下面只列产品公开说明能支持的行为和可检查的开源代码。产品未披露的模型、召回率和误判率保持未知。没有向这些产品上传资料。

## 一、产品具体怎样处理比较

|产品及一手资料|能核对的机制|转成哪种试验|
|---|---|---|
|[MAXQDA Summary Grid](https://www.maxqda.com/blogpost/favorite-features-summary-grid-summary-table) 和 [NVivo Framework Matrix](https://community.lumivero.com/s/article/NVR1Win-Content-notes-framework-matrices)|按个案、主题组织摘要，可回到相应编码段。NVivo 可以切换行、单元格和摘要链接的关联视图。|让两端分别陈述对象、时间、口径，给每一项附原话。不能把一个格子的摘要当作新的独立来源。|
|[ATLAS.ti Hyperlinks](https://manuals.atlasti.com/Mac/en/manual/Hyperlinks/Hyperlinks.html)|研究者为具体引文指定有方向、有语义的关系。|将“分歧线索”和“研究者认定分歧”分别存储。用词相似和邻近都不能取代关系判断。|
|[Dovetail Magic insights](https://dovetail.com/changelog/magic-insight-enhancements/) 和 [Elicit 系统综述](https://elicit.com/solutions/literature-review)|前者把生成的结论连回来源，后者展示筛选条件、理由和支持引文。|测“标签正确但引文不全”和“左右条件写错”，在回放中保留定位。|
|[Relativity aiR Review](https://help.relativity.com/RelativityOne/Content/Relativity/aiR_for_Review/aiR_for_Review_results.htm)|相关性判断附理由、可能反驳和文内引证。|优先检查能推翻当前结论的反例，如已办结、个人持钥匙、只收了复印件。不能将文档相关性直接当争议结论。|
|[Power BI 历史维度](https://learn.microsoft.com/en-us/power-bi/guidance/star-schema/) 和 [AWS Entity Resolution](https://docs.aws.amazon.com/entityresolution/latest/userguide/creating-matching-workflow-rule-based.html)|按有效区间保留人员转区前后的不同记录，按规则组合精确与模糊字段。|比较同名、异地、调动、同一套编号。姓名只能触发候选，时间相隔也不足以证明调任。|
|[dbt 度量](https://docs.getdbt.com/docs/build/measures?version=2) 和 [Cochrane 数据采集](https://www.cochrane.org/authors/handbooks-and-manuals/handbook/current/chapter-05)|前者可声明不能相加的维度，后者要求按组、结果和观察时点采集人数及结果。|将人数、户数、户均、总计、分批、实收五类信息分开。合计一致不证明每一家都一样。|
|[GS1 EPCIS 事件与业务词汇指南](https://www.gs1.org/docs/epc/EPCIS_Guideline.pdf#page=41)|事件记录可以区分地点、拥有方和实际占有方。|检查柜子在哪、谁能打开、原件是否仍能取回及起止时间。仅借用字段区分，不作法律判断。|

## 二、GitHub 实现查到哪一层

下列链接固定到核对过的提交和代码行，逐项复查 GitHub 返回的文件摘要。工程只参考机制，未把第三方服务或库加入 PaperRAG 依赖。

|实现|读到的机制|取舍与边界|
|---|---|---|
|[cn2an](https://github.com/Ailln/cn2an/blob/7c9ba0770b129960d9b6e6c6b2b46c00ec580778/cn2an/cn2an.py#L36-L67)、[quantulum3](https://github.com/nielstron/quantulum3/blob/feb89c306196fd66ef6fb06d0ba06495cdeb96aa/quantulum3/classes.py#L224-L250)|中文数字支持不同解析宽严度，数值对象能留存原词、位置、不确定性。|保留“二三十”“十来”“一提”的原文与区间，禁止把不确定量圆整后判断矛盾。quantulum3 的表示值得借鉴，不能据此假定它会解析中文地方量词。|
|[Pint](https://github.com/hgrecco/pint/blob/bbbb2451b8ffc5d65f6a1ae90f5e2b7ca7aa2703/pint/facets/plain/registry.py#L859-L891)|单位维度不一致时转换失败。|卷、匹、捆、提的换算是本批次的材料事实。无明确折算关系时保留待核。|
|[Splink](https://github.com/moj-analytical-services/splink/blob/9bda9d56f5e234d73a181407f2f402d757a984da/splink/internals/comparison_library.py#L985-L1018)、[日期比较](https://github.com/moj-analytical-services/splink/blob/9bda9d56f5e234d73a181407f2f402d757a984da/splink/internals/comparison_library.py#L692-L724)|姓名与生日分别比较，姓名可有多个近似等级。|不同地点加同名不可直接合并。文字证据仍要指向具体人、任职期和编号制度，不照搬语音编码。|
|[Graphiti](https://github.com/getzep/graphiti/blob/4c32cfe993c1d9ef8f07ffa283b00cb65cec7985/graphiti_core/edges.py#L76-L106)|分开记录事实开始、停止与系统判定失效的时间。|将原话发生时段、适用政策时段、版本作废时间分隔，避免旧证据恢复后自动重启判断。|
|[MAVEN-ERE 标注结构](https://github.com/THU-KEG/MAVEN-ERE/blob/ac81a9711a69f43f55bfbc50b3bb573fd11c64b0/README.md#L47-L103)|共指、时序、子事件有不同的关系。|区分测试、运行、向群众开放、实际销售，并保留否定词的作用范围。阶段不同可以解释年份差异，但活动名称相同不保证是同一轮。|
|[Open Deep Research](https://github.com/langchain-ai/open_deep_research/blob/1b7d2e80db9faa586165c60e09096dbbfd483a64/src/open_deep_research/deep_researcher.py#L245-L256)、[工具调用终止](https://github.com/langchain-ai/open_deep_research/blob/1b7d2e80db9faa586165c60e09096dbbfd483a64/src/open_deep_research/deep_researcher.py#L489-L504)|有明确完成信号与最大调用次数。|缺证只申请一次定向补查。研究者另行预览，限制来源和字符，不能自动扩大授权。|
|[Ragas Faithfulness](https://github.com/vibrantlabsai/ragas/blob/8c63f10d500c44efbf24fdb9e2920de2104c321c/src/ragas/metrics/collections/faithfulness/metric.py#L109-L157)、[FEVER scorer](https://github.com/sheffieldnlp/fever-scorer/blob/4801615100fbf6327f8e99b5dbaefe5dd890e869/src/fever/scorer.py#L26-L46)|前者拆陈述、逐一判断支持性，后者要求标签正确且引用覆盖一组完整证据。|另计缺项端别和类型、过度转人工、缺证硬判。部分证据能够支撑部分条件，不足以自动支撑整个结论。|

## 三、Agent 怎样协作才可核查

1. [Azure 的查询规划](https://learn.microsoft.com/azure/search/search-agentic-retrieval-concept)和 [LangGraph 的取证后评估](https://langchain-ai.github.io/langgraphjs/tutorials/rag/langgraph_agentic_rag/)可将问题拆开并在证据不充分时改写查询。PaperRAG 可只问“另一端的日期到底是申请日还是获批日”。先限定项目、版本、端别和可读范围，不能让查询本身泄露未授权的词条。
2. [SAFE](https://arxiv.org/abs/2403.18802)、[FActScore](https://aclanthology.org/2023.emnlp-main.741/) 和 [VeriScore](https://aclanthology.org/2024.findings-emnlp.552/)分别提供拆分事实、逐项核查和区分可验证性的思路。访谈里“听说、可能、有人问过”与“亲自办理、确实收到”要保留断言强度。外网搜索不适合填补个案原话的空白。
3. [Anthropic 研究系统](https://www.anthropic.com/research/multi-agent-research-system)将引用核对独立处理，[Google Check Grounding](https://docs.cloud.google.com/generative-ai-app-builder/docs/check-grounding?hl=en)将支持度与证据关联。这里用本机已有来源验证校验字面，再验命题的条件。多次重复同一转述不能按多数票形成独立佐证。
4. [EQUATE](https://aclanthology.org/K19-1033/)提供定量推理对照的思路，[MAVEN-ERE](https://aclanthology.org/2022.emnlp-main.60/)支持将事件关系拆开，[AVeriTeC](https://arxiv.org/abs/2305.13117)将问题、证据和判断关联。实验保持主句稳定，只改变能翻转结论的条件，并将读到了、选对了、判对了分开计算。

## 四、现有代码与历史问题

- [初次独立验收](../CROSS_INTERVIEW_P3.md)及[此前 38 个合成对照](../interview_semantics/README.md)显示相似性容易把异地任职和不同环节判成冲突。[五组长稿复核](../interview_semantics/long_review/README.md)中给齐两端补证仍只命中 16/25。新版[远距找回 23/25](../CROSS_INTERVIEW_RETRIEVAL_WORKBENCH.md)测的是候选池。两组数字的分母含义不同。
- [comparison.py](../../src/paper_rag/consistency/comparison.py#L434-L483)已有身份、事件、政策三项检查。实物规则只在初筛使用，量词名单和单位比较有限。[关联后的意见生成](../../src/paper_rag/consistency/ledger.py#L637-L650)直接从排除、缺失、政策风险和时段不重叠映射 N/U/R/T，无法在补证后直接给出 C。缺页校验还可能先被候选过滤挡住。
- [gaps.py](../../src/paper_rag/consistency/gaps.py#L46-L86)已检查保管原副本、双方时段与部分角色信号。[定向复核](../../src/paper_rag/consistency/focused.py#L682-L725)保留原判断和本机分歧。其收缩规则中，助手给 N 而两年不同时可能仍被退回。是否有理由调整，要看“同一事实”和“不同阶段”两组对照。
- 实验固定在独立分支起点 `d14afe8`。只读已提交的合成记录和产品函数，不读主线程未提交的验收样本、不触碰反重力语音目录，不更改原件、选稿、授权、项目隔离、审批、工作台或发布配置。

