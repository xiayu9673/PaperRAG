# 跨访谈补证的分配、远距找回和缺口提示 · 方法调研

2026-12-20　｜　[实验规程](PROTOCOL.md) · [结果与复算](README.md) · [优化方案](../CROSS_INTERVIEW_RETRIEVAL.md)

本轮只讨论一对原话已定位之后的补证。产品依据公开说明，源码按 GitHub 固定提交核对，研究论文用于提出假设。没有使用商业平台处理访谈，没有把供应商或论文成绩移作 PaperRAG 的验收结果。

## 一、主流产品把哪一步交给谁

|可核对的产品行为|对本次问题的启发|容易误用的地方|
|---|---|---|
|[MAXQDA 复杂检索](https://www.maxqda.com/help/segment-retrieval/complex-retrieval-functions)支持指定距离、前后关系并选择返回其中一组或两组片段。|问的是谁、哪个阶段，先看问题和紧随其后的澄清。用“距主句几段”解释来源，允许在本机调节。|窗口只检验靠近关系。相邻采访者提出的问题不能充当受访者的肯定回答。|
|[NVivo 15 文本查找](https://community.lumivero.com/s/article/NV15Win-Content-queries-text-search-query)可扩大命中文字周围的编码范围，并与编码查询组合。|把查找用的短命中、理解用的上下文、最终引用的原字分别保存。|扩大上下文不能默认扩大实际对外发送范围。|
|[ATLAS.ti 查询工具](https://manuals.atlasti.com/Win/en/manual/Querying/QueryTool.html)与[邻近示例](https://manuals.atlasti.com/Mac/en/manual/Querying/QueryToolExampleProximityQuery.html)用代码或代码组作操作数，按布尔与位置条件回到引文。|把左右主引分别绑定到其声称要解释的片段。保留研究者手工选段与反例。|共现、邻近、语义相似均不足以直接推出事实分歧。|
|[Google 的笔记本问答](https://support.google.com/gemininotebook/answer/16179559)可从引用跳回语境。[Elicit 全文筛选](https://support.elicit.com/en/articles/14759157-full-text-screening-in-elicit-systematic-reviews)单列全文不可用的处理方式。|把找不到文字、未获得全文和已读但无法回答分开。每个提示都应有可执行的回查入口。|访谈中没有谈及某条件不能被当成否认。不得泄露未选段本身的信息。|
|[Qdrant 分组查询](https://qdrant.tech/course/beginners/module-6/grouping/)限制单个文档贡献的候选；[Elasticsearch 多样化检索](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/retrievers/diversify-retriever)可控制近似内容的重复程度。|先为两端留候选位置，再按是否补充了不同条件分配有限的正文名额。|固定最后的答案每侧一条，会丢失同一条款的有效期和例外、同一访谈的对象和计量口径。|
|[Elastic RRF](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/retrievers/rrf-retriever)按名次合并不同来源的列表，[Cohere 重排实践](https://docs.cohere.com/docs/reranking-best-practices)强调切分和截断。|正文和条件可分开搜。保留原始名次与每一路增量，长条款另行定位。|不同检索器的原始分值不可直接共用。不能把同一段被重复找回当成两份独立证据。|

## 二、固定版本的开源实现

|GitHub 入口|实际机制|本次采用或排除|
|---|---|---|
|Haystack [SentenceWindowRetriever](https://github.com/deepset-ai/haystack/blob/fc840b52459c78ea3964767feb70983746b3843f/haystack/components/retrievers/sentence_window_retriever.py#L264-L314)、[窗口过滤](https://github.com/deepset-ai/haystack/blob/fc840b52459c78ea3964767feb70983746b3843f/haystack/components/retrievers/sentence_window_retriever.py#L331-L362)|按同一来源的片段位置取邻域，再组装上下文。|近邻保留为一条独立通道。段落未选时不跨缺口拼接连续原话。|
|LlamaIndex [前后文节点](https://github.com/run-llama/llama_index/blob/7735c135639c38700e7382420c993ac47a341cd2/llama-index-core/llama_index/core/postprocessor/node.py#L149-L186)、[自动选择方向](https://github.com/run-llama/llama_index/blob/7735c135639c38700e7382420c993ac47a341cd2/llama-index-core/llama_index/core/postprocessor/node.py#L269-L312)|沿节点关系扩展，允许选择前文、后文等检索方向。|问题、答句、后文自我更正可按方向分别找；先检查可见范围再读文字。|
|[LlamaIndex 查询融合](https://github.com/run-llama/llama_index/blob/7735c135639c38700e7382420c993ac47a341cd2/llama-index-core/llama_index/core/retrievers/fusion_retriever.py#L113-L143)与 [Haystack DocumentJoiner](https://github.com/deepset-ai/haystack/blob/fc840b52459c78ea3964767feb70983746b3843f/haystack/components/joiners/document_joiner.py#L168-L211)|多路结果按名次或得分并合去重。|在已选同稿做词面、向量、两端交叉短语、邻段的联合候选集。倒数排名常数沿用前次实验的 10，未照搬上游默认值。|
|[LangChain MMR](https://github.com/langchain-ai/langchain/blob/e05f625e5719bd82eb82e92790ee0fc2005caef4/libs/core/langchain_core/vectorstores/utils.py#L112-L164)与 [Qdrant 分组参数](https://github.com/qdrant/qdrant/blob/f3b7a4fba9f7876d436d11018c106e1f2f14e926/lib/collection/src/grouping/group_by.rs#L37-L67)|在相关性之外惩罚与已选条目过于相似的候选。分组可以独立指定组数及组内条数。|测试两端各三条与全局六条竞争，选完一条后重新评估其余条目的增量。否定、数字、阶段不同的相似句要保留。|
|[Haystack 长上下文排序](https://github.com/deepset-ai/haystack/blob/fc840b52459c78ea3964767feb70983746b3843f/haystack/components/rankers/lost_in_the_middle.py#L111-L139)|将高排名材料安排到列表两端。|候选展示顺序可能改变判读。本轮短名单以固定随机顺序发送，不提供名次暗示，后续需专门检验顺序稳定性。|
|[LlamaIndex 引用切片](https://github.com/run-llama/llama_index/blob/7735c135639c38700e7382420c993ac47a341cd2/llama-index-core/llama_index/core/query_engine/citation_query_engine.py#L322-L358)|引文从检索节点另切为更小范围。|可按句提供原字和回看入口，记录原始片段与切片之间的坐标。长条款截掉例外时必须待核。|
|[LangGraph Agentic RAG 示例](https://github.com/langchain-ai/langgraph/blob/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/examples/rag/langgraph_agentic_rag.ipynb#L235-L291)与[重写](https://github.com/langchain-ai/langgraph/blob/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/examples/rag/langgraph_agentic_rag.ipynb#L316-L348)|判断文档是否相关，再决定回答或改写查询。|把改写限制为一轮；测试助手仅从主句拟词能否胜过本机初筛。相关性通过后仍需独立检查充分性。|
|[Open Deep Research 调度器](https://github.com/langchain-ai/open_deep_research/blob/1b7d2e80db9faa586165c60e09096dbbfd483a64/src/open_deep_research/deep_researcher.py#L235-L272)与 [GraphRAG DRIFT](https://github.com/microsoft/graphrag/blob/9f837908c0cac04e3673f52db5f64800ac1cadb9/packages/graphrag/graphrag/query/structured_search/drift_search/search.py#L223-L267)|前者限制迭代次数及完成状态，后者按深度推进追问。|让助手列出想补的条件，服务端按授权限制次数和范围。首版无需常驻知识图谱或无界代理。|
|[HotpotQA 支持事实评分](https://github.com/hotpotqa/hotpot/blob/3635853403a8735609ee997664e1528f4480762a/hotpot_evaluate_v1.py#L61-L81)及[联合评分](https://github.com/hotpotqa/hotpot/blob/3635853403a8735609ee997664e1528f4480762a/hotpot_evaluate_v1.py#L103-L122)|独立核对支持事实集合，再把答案和依据组合计分。|本轮记录候选覆盖、引用集合、标签、缺口端与缺口种类。取舍由访谈任务定义，未复刻原榜单分数。|

## 三、前沿 Agent 方案与判据

|可核对的方案|带入实验的设计|风险控制|
|---|---|---|
|[Anthropic 上下文检索](https://www.anthropic.com/research/contextual-retrieval)|为独立片段补足所属文档和简短语境，再做词面、语义检索与重排。|上下文不能从未选段借用。对真实访谈不能后台调用模型为整稿生成标题。自动摘要只作检索线索。|
|[OpenAI 文件检索](https://developers.openai.com/api/docs/guides/tools-file-search)、[检索指南](https://developers.openai.com/api/docs/guides/retrieval)|分开控制返回数量、过滤、分数阈值及是否回传搜索结果。|客户端答案附有引用不保证已经记录真实候选。产品要留本地接收、提交、引用记录。|
|[Azure AI Search 的查询记录](https://learn.microsoft.com/en-us/azure/search/agentic-retrieval-how-to-retrieve)与 [DRIFT Search](https://microsoft.github.io/graphrag/query/drift_search/)|拆成独立子查询、合并、追问，保留每次查询的范围和实际返回。|检索词本身也可能暴露个人信息。真实项目只允许获准文字，不跨库自动找人。|
|[Anthropic 研究系统](https://www.anthropic.com/research/multi-agent-research-system)与 [LangChain Deep Agents 的 RAG 流程](https://docs.langchain.com/oss/python/deepagents/rag)|分开执行计划、检索、引用核对。让助手看全文、拟词后取证、或在本机名单中选择，分别记投入与收益。|本次实现用限制工具的新会话和程序化检索器，没有开放终端、浏览器或多代理委派，不把更多回合视为自动提升。|
|[Google 的上下文充分性研究](https://research.google/pubs/sufficient-context-a-new-lens-on-retrieval-augmented-generation-systems-2/)和 [S2G-RAG](https://aclanthology.org/2026.acl-long.1185/)|相关与足以回答分开。缺口明确为哪一侧、哪项条件，允许无证据返回。比较撤去同一条后结论有没有收回。|“没有找到”“不在已授权范围”“候选内容不够”“两条预算不够”“客户端未响应”对研究者意味着不同的下一步。|
|[Lost in the Middle](https://aclanthology.org/2024.tacl-1.9/)与[多跳任务的事实依据诊断](https://aclanthology.org/2026.emnlp-main.834/)|同时记录证据未入候选池、入池未选、选齐后仍判错；另加长项目完整阅读压力测试。|不能事先假定全文一定失败，也不能由短名单节省文字便推断其效果相同。|

## 四、在 PaperRAG 上需要实际区分的四条路径

1. **已有自动带入。** [Reader.options](../../src/paper_rag/consistency/review.py#L123) 从已授权池检查左右前后各两段。访谈中的一般事件最多看相邻一段。按“是否必要、距离、左右序、前后序”排，直接模式只留前两条。同距时左侧可能抢占。过长的必要项及被截去的必要项会触发阻断。用途线索不等于个案必要条件。
2. **研究者手选。** [support.suggestions](../../src/paper_rag/consistency/support.py#L226) 在各自稿件已选范围内按三字重合、用途和距离提示，最后合并取六。与发送给助手的候选目录使用两段不同逻辑。远距解释不重复实体全名时容易漏掉。不能把手选列表覆盖计作助手已经读取。
3. **目录选读及缺证。** [目录构造和回执](../../src/paper_rag/consistency/review.py#L300) 的选读阶段交编号、所属端和用途，最终复核才有补证文字。现有 [缺证处理](../../src/paper_rag/consistency/review.py#L408) 会在已知必要项未引用或受阻时降为待核。缺项根本没被发现时，模型仍可能说可并存或确定分歧。本次协作实验直接给已获准的六段正文，披露范围大于只看用途，不能无提示替换老协议。
4. **判读、定位和撤销。** [comparison.assess](../../src/paper_rag/consistency/comparison.py#L434) 检查主体、事件、条款，[本机补证判断](../../src/paper_rag/consistency/ledger.py#L483)没有独立输出 C 的路径。取齐实物数量证据仍可能待核。[原文复验](../../src/paper_rag/consistency/scope.py#L305)、[补证证明](../../src/paper_rag/consistency/support.py#L101)、[执行记录](../../src/paper_rag/consistency/service.py#L132)继续承担来源、版本和操作追溯。切勿把自动候选转为已确认关联。

**调研边界。** 前三节是产品手册、开源实现与论文的证据，第四节为当前软件走读。候选排序、带入预算和模型选择取决于[本轮实测](README.md)，上述来源没有直接给出适合中文田野访谈的参数。
