# 跨访谈一致性检查 · 调研和试验依据

2026-12-20　｜　[本机工作日志](../CHANGELOG_2026-12-20_v2.2.0.md)　｜　[已有评测引擎](../REVIEW_EVAL_ENGINE.md)

这项工作的分析单位是一对可回查的陈述。研究者要分清是否在说同一对象、是否在谈同一件事、差别体现在哪些字句，以及是否需要核实。把“人名写法不同”和“两个见证人的说法不一致”放进同一个纠错队列，会鼓励误合并和抹平分歧。

## 1　产品能帮研究者完成哪一步

以下依据产品公开说明核对可见操作与输出。没有试用付费账户，不推测厂商的内部算法或准确率。

| 产品与一手说明 | 可核对的做法 | 对本次试验的启发与边界 |
|---|---|---|
| [MAXQDA 定性比较](https://www.maxqda.com/help/compare-cases-and-groups/qualitative-data-coded-data?view=full) · [AI Chat](https://www.maxqda.com/help/ai-assist/ai-chat) | 在片段矩阵按案例或组对读编码材料，也能就一组选定片段询问不一致 | 同时保留从问题找材料和从原话发现分歧两条路。只读已编码材料会遗漏未编码片段 |
| [NVivo 14 Windows 框架矩阵](https://community.lumivero.com/s/article/NV14Win-Content-notes-framework-matrices?language=en_US) | 行、单元格和摘要链接可在关联视图中回查编码引文 | 概括、出处、研究者判断分开。矩阵空白不能解释为否认 |
| [ATLAS.ti 引文链接](https://manuals.atlasti.com/Win/en/manual/Hyperlinks/HyperlinksCreating.html) · [文档比较](https://manuals.atlasti.com/Mac/en/manual/CodeDocumentTable/CodeDocumentTable.html) | 可以命名、查看、追溯两条引文之间的关系，也能按文档组比较编码 | 两条证据间持久化关系，保留方向与用户命名。出现共现不等于两端相互矛盾 |
| [Dedoose 分组描述属性](https://helpdesk.dedoose.com/hc/en-us/articles/22436643224461-Code-by-Descriptor-Chart) | 按描述属性拆分编码片段频次 | 先核对村组、对象和统计范围。不同人群的结果不自动算冲突 |
| [Dovetail 工作区](https://docs.dovetail.com/help/what-is-dovetail) · [MCP 连接](https://docs.dovetail.com/integrations/mcp-server) | 聚合多来源反馈，让输出能追溯到材料，支持助手访问 | 可借鉴来源回查。田野稿须限制到明确选中的稿件，不能沿用整工作区授权 |
| [Google 笔记本来源与引文](https://support.google.com/gemininotebook/answer/16179559?hl=en) | 可指定问答来源、从引文回到片段 | 选稿和引文跳转应是共同底线。一个回答带引文不能证明没有漏查其他访谈 |
| [OpenRefine 聚类](https://openrefine.org/docs/technical-reference/clustering-in-depth) · [实体核对](https://openrefine.org/docs/manual/reconciling/) | 字符相似聚类和外部实体匹配分开处理 | 拼音近、编辑距离小、同一简称只构成候选。现实人名和地名不交公网对齐 |
| [Aeon Timeline 事件与关系](https://help.aeontimeline.com/article/20-key-concepts) | 人物、地点通过角色与事件关联 | 先分开活动主体、事件和参与身份，再比较时间。宣布、试行、拨付、到账可能各有日期 |

这些产品分别解决取材、对读、定位和整理。没有从上述文档得到足以证明某个产品能自动确认哪位受访者说得对的依据。

## 2　GitHub 源码核对

逐一读取下列实现，链接锁定到查阅时的提交与具体位置。只借鉴机制，本次未把这些项目打包进 PaperRAG。

| 代码与位置 | 可复用的机制 | 在访谈中的约束 |
|---|---|---|
| [Taguette Highlight](https://github.com/remram44/taguette/blob/0ead4901a78d5ad9716d2c1fa646da5b73d2341a/taguette/database/models.py#L592-L620) | 引文记录依附文档并保存左右边界 | 另存原件摘要、确认版编号和发言段，同句出现两次不得靠首次命中回填 |
| [QualCoder 矩阵](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/src/qualcoder/report_codes.py#L3512-L3548) · [回查上下文](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/src/qualcoder/report_codes.py#L3412-L3429) | 按文件、案例和编码整理发现，保留上下文入口 | 先做成对核对，内部记录允许以后进入证据矩阵 |
| [dedupe 分块索引](https://github.com/dedupeio/dedupe/blob/3f61e79102910bd355e920a2df7e44c14c9cb247/dedupe/blocking.py#L36-L98) · [Splink 组合筛选](https://github.com/moj-analytical-services/splink/blob/9bda9d56f5e234d73a181407f2f402d757a984da/splink/internals/blocking_rule_library.py#L139-L197)及[相似度比较](https://github.com/moj-analytical-services/splink/blob/9bda9d56f5e234d73a181407f2f402d757a984da/splink/internals/comparison_library.py#L41-L92) | 先用不同检索条件缩减要比的记录，再计算相似程度 | 一条规则漏掉的对，后面的模型无法补救。单独量候选召回、送审量及同名误并 |
| [GLiNER 实体预测](https://github.com/urchade/GLiNER/blob/75b9d53dc3e0a5c448faf9fc18c7eb38cd3a08f7/gliner/model.py#L3342-L3390) | 对标签集合输出实体跨度 | 可在大库中另测人、地、机构候选。实体识别正确仍不能确认跨访谈同一身份，本轮不新增模型依赖 |
| [Microsoft GraphRAG 陈述抽取](https://github.com/microsoft/graphrag/blob/9f837908c0cac04e3673f52db5f64800ac1cadb9/packages/graphrag/graphrag/prompts/index/extract_claims.py#L15-L27) · [来源单元](https://github.com/microsoft/graphrag/blob/9f837908c0cac04e3673f52db5f64800ac1cadb9/docs/index/outputs.md#L48-L66) | 显式保留主体、客体、关系、日期和依据 | 多保留“谁说的、说的是谁、听说还是亲历”。不把记录时间当成执行日期，不提前把陈述压缩为唯一事实 |
| [Graphiti 关系去重和冲突](https://github.com/getzep/graphiti/blob/4c32cfe993c1d9ef8f07ffa283b00cb65cec7985/graphiti_core/prompts/dedupe_edges.py#L25-L62) · [时间失效处理](https://github.com/getzep/graphiti/blob/4c32cfe993c1d9ef8f07ffa283b00cb65cec7985/graphiti_core/utils/maintenance/edge_operations.py#L771-L843) | 区分重复、矛盾和时间有效区间 | 旧说法可成为历史材料，禁止用后访自动使早期口述失效 |
| [OpenAI Agents SDK 工具输入输出约束](https://github.com/openai/openai-agents-python/blob/b8b429e430d56c197226cf22c2b541f41e01981f/src/agents/tool_guardrails.py#L20-L91) · [人工介入](https://openai.github.io/openai-agents-python/human_in_the_loop/) | 工具调用前后检查，敏感动作中断待批 | 工具权限和写稿权限分离。模型只返回限定编号和判断 |
| [Google ADK 工作流](https://github.com/google/adk-python/blob/0a39bd4e642f0cb7ba9eca7706fb624653e002a5/src/google/adk/workflow/_workflow.py#L76-L126) · [旧并行执行器](https://github.com/google/adk-python/blob/0a39bd4e642f0cb7ba9eca7706fb624653e002a5/src/google/adk/agents/parallel_agent.py#L172-L226) | 将并行分支与回放状态显式记录。源码已经标注旧类的弃用状态 | 保留分组隔离和状态合并的思想，不把旧执行器作为依赖 |
| [LangGraph 状态存取](https://github.com/langchain-ai/langgraph/blob/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/libs/checkpoint/langgraph/checkpoint/base/__init__.py#L269-L354) · [持久化](https://docs.langchain.com/oss/python/langgraph/persistence) | 分开保存检查点和阶段写入 | 恢复时核对版本、作用域与回执。重试不等于再次授权 |

## 3　前沿 Agent 可验证的分工

- [Anthropic 的工作流与自主工具选择](https://www.anthropic.com/research/building-effective-agents)和[多 Agent 研究实践](https://www.anthropic.com/research/multi-agent-research-system)提示，可以把自主选材、独立核查和引用校验拆开，并观察任务开销。模型能自行找出隐含的比较对象，也可能遗漏未主动检索的段落。
- [Antigravity 非交互协议](https://antigravity.google/docs/cli/headless/)及[权限](https://antigravity.google/docs/permissions/?tab=cli)提供按轮交付、收件与用量记录的方式。沿用本机已验证的 [Codex 和 Antigravity 文本适配器](../../src/paper_rag/review_eval/transport.py)。试验只给限定在单个合成项目内的只读查询。工具执行由本机代理，客户端不直接打开资料库、终端或网页。
- [NATCONFQA](https://aclanthology.org/2025.uncertainlp-main.13/)把多答案与具体冲突对分开考查。[跨文档事件共指研究](https://aclanthology.org/2024.lrec-main.523/)关注跨文档语篇和语义信息。[事件时间抽取](https://aclanthology.org/Q18-1006/)和[时间线联合推断](https://aclanthology.org/D12-1062/)提示时间需要结合事件及上下文。借鉴评价单位，不把这些论文分数迁移到中文田野材料。
- 必须区分三种实验职责。原生组自行找对、判关系。Agent 组自行选取要对读的原话，收到相应证据后独立复核。协作组由本机提出比较对象，交同一模型独立判读。对三组都执行相同的身份、引文和版本检查。协作路径可只交付入选的片段。实际开销要计入重复片段和提示成本。

## 4　与 PaperRAG 现有结构对接

| 已有实现 | 本次要验证或遵守的边界 |
|---|---|
| [ReviewCore.published](../../src/paper_rag/review_core.py#L254) · [ReviewIndex](../../src/paper_rag/review_index.py#L176) | 当前确认稿与原稿回退分开，显式指定的确认版撤回后不能偷换成原始稿 |
| [effective_terms](../../src/paper_rag/review_rules.py#L110) · [PolicyLibrary](../../src/paper_rag/review_policy.py#L27) | 单篇词表覆盖项目词表。项目政策检索按范围先过滤再取结果。存在本地参考不代表获准发送 |
| [LocalEmbedder](../../src/paper_rag/embedder.py#L344) · [ReviewJobs](../../src/paper_rag/review_jobs.py#L417) | 原生组实际使用本地向量及专名规则。现有清洗任务可借鉴预览、批次和取消；检查两端关系需独立协议 |
| [Source.selection / resolve](../../src/paper_rag/evidence_resolver.py#L209) · [证据表](../../src/paper_rag/evidence_store.py#L27) | 每端按文档版本、单元、码点与原串定位。临时疑点和研究者正式保存的证据分开 |
| [评测事件](../../src/paper_rag/review_eval/service.py) · [回放](../../src/paper_rag/review_eval/report.py) | 复用不可覆盖的意见与重试原则，不能把单稿原文对候选的改错得分当成两份访谈的分歧得分 |

**待试验决定**　哪些类别适合直接用本机规则提示，哪些需要语境判断？原生候选会漏掉多少关键分歧？让模型自主补找是否值得额外的外发和时间？证据不足时如何留给研究者，避免“先合并再找依据”？
