# 质性分析工作台｜产品与社会科学方法调研

2026 年 12 月 20 日　[回到开发方案](README.md) · [开源实现核对](ENGINEERING.md) · [Agent 方案和评测](AGENTS_AND_EVALUATION.md) · [离线样例](demo.html)

## 一、先问一项真实研究会遇到的问题

**村里设了代办点，村民实际少跑了几趟？** 以下均为合成材料。把同一组材料放到不同软件的公开工作流程中推演，可以看出它们分别适合回答什么。

- 规定写着“材料齐全的，原则上一次办结”。这能说明制度目标，不能证明村民只出门一次。
- 一位受访者说“我没再去镇里，后来是村干部替我送的”。对村民是少跑腿，对干部可能是工作量增加。同一原句可以有两个码。
- 另一位说“第一回去说少了章，补齐以后我又跑了两趟”。对“人人最多跑一次”可能构成反例。对“平均往返减少”仍需前后可比样本。
- 两个村共用一份文件。一次访谈有三名发言人，一人也可能被回访三次。文档数、引文数、受访者数、案例数和事件数不能互换。

**建议的主线**是让研究者从一句现场材料开始，能够沿着“原句 → 编码 → 案例 → 比较 → 反证 → 回到原句”检查自己的解释。对比表保留研究者的概括和证据入口，计数按需展开。把材料是否可靠、主题是否贴切、论点是否成立分开判断。

### 范围和证据等级

以下覆盖 **20 个产品、工具或研究原型**，按所解决的问题取样，包含桌面、云服务、开源软件和研究系统。AI 功能与通用产品有重叠，同一产品只计一次。选择标准是与中文田野工作流的关联、能查到原始说明或代码、能够体现不同设计取舍。未按市场份额排名。

- 产品操作取自所链接的官方手册、厂商页面或项目说明。版本不同、账号权益不同的功能分开记录。部分动态帮助页使用公开检索摘要核对。未登录商业账号做同料横评，不据网页宣称推断准确率或内部架构。
- 开源部分另按提交和行号检查实现。未把仓库的自报性能当成 PaperRAG 的性能。原型和归档项目作为特定技术路径的参考。
- 方法论文用于确定哪些解释可以成立。模型研究说明具体任务中的现象。合成试验仅检查程序行为。没有使用侧栏真实访谈、外部付费请求或研究者登录凭据。

## 二、主流桌面与协作软件

| 产品与依据 | 观察到的工作方式 | 放入代办点案例应如何设计 | 代价或边界 |
|---|---|---|---|
| 1 · NVivo | [Windows 14 框架矩阵](https://community.lumivero.com/s/article/NV14Win-Content-notes-framework-matrices?language=en_US)在案例与编码的交点写概括，关联编码材料。[编码矩阵](https://community.lumivero.com/s/article/NV14Win-Content-nodes-node-matrices?language=en_US)可显示不同量。[案例分类](https://community.lumivero.com/s/article/NVR1Win-Content-concepts-strategies-organize-demographic-data)记录属性。 | 一列放是否需要补件，一行放一个村。研究者写出“窗口减少了交件路程，但补件仍需本人”，每句挂出处。 | 自动摘取或引文计数单列，不能代替研究者的格内概括。文档来源与案例身份分开。 |
| 2 · MAXQDA | [Code Matrix Browser](https://www.maxqda.com/help/visual-tools/code-matrix-browser-visualizing-codes-per-document)可按文档计一次或看有无，收起子码时计算方式有差异。[Summary Grid](https://www.maxqda.com/help/summarizing/creating-and-editing-summaries)把研究者概括链接到原段。[Summary Tables](https://www.maxqda.com/help/summarizing/summary-tables)支持后续比较。 | 同一句同时编码“村民少跑”“干部代送”。点击父码时明确是两次标注、一条摘录，还是一份材料。 | 需要切换口径、展开分子明细，不能让收起树形目录本身改变统计定义。 |
| 3 · ATLAS.ti | [Code-Document Table](https://manuals.atlasti.com/Win/en/manual/CodeDocumentTable/CodeDocumentTable.html)区分编码次数和引文数。[共现表](https://manuals.atlasti.com/Mac/en/manual/CodeCooccurrence/CodeCoOccurrenceTable.html)区分共现事件和引文本身。 | 比较“补件”与“本人往返”是在同句、部分重叠还是同一访谈的不同位置出现。 | 不同共现定义结果不同。用户须看到具体配对和位置。共同出现不能证明先后顺序或因果。 |
| 4 · Dedoose | [Code by Descriptor](https://helpdesk.dedoose.com/hc/en-us/articles/22436643224461-Code-by-Descriptor-Chart)按属性组显示编码材料，支持原始频数、比例与归一化。[协作比较](https://helpdesk.dedoose.com/hc/en-us/articles/12905367765133-Collaborative-Code-and-Compare)可回看不同研究者的标注。 | 先区分近镇、远镇案例，再按材料来源对读。显示各组访谈覆盖情况。 | 归一化需要明确且可比较的分母。便利抽样下不默认向总体推断。 |
| 5 · QDA Miner | [案例变量、序列及时间位置检索](https://provalisresearch.com/products/qualitative-data-analysis-software/qda-miner-features/)支持变量筛选、编码关系和事件图。[Coding Review](https://provalisresearch.com/Help/QDAMiner/coding-review.htm)可针对已有的某一次赋码复查。 | 比较制度出台、第一次代送、出现补件、规则修订等事件。改码后只送审受影响的标注。 | 录音第几分钟与事件发生日期是两种时间。只复查已编码材料会遗漏未编码内容。 |
| 6 · Quirkos | [桌面操作指南](https://www.quirkos.com/learn-qualitative/step-by-step-instructions.html)通过选文拖入气泡赋码，气泡大小反馈使用量，支持来源属性和重叠查看。 | 把最近用过的编码放在选文旁，点一下即可复用。保留键盘路径。 | 数量大的主题容易抢走注意力。单条重要反例也应当容易找到，不用面积表示理论重要性。 |
| 7 · f4 | [分析模式](https://www.audiotranskription.de/en/online-manual/4-analysis-mode/)支持就地记录备忘、概括、分布及引文列表。 | 回听后直接记“此处‘没跑’只指当事人”，在比较页区分原话与分析。 | 不要求为了记一个疑问先建整套码本。 |
| 8 · Transana | [资料组织](https://www.transana.com/tutorial/org-structure/)区分文本引文、影音片段等分析单元。[Keyword Maps](https://www.transana.com/tutorial/keyword-maps/)把编码对应到媒体时间或文本位置。 | 访谈谈到先代送后补件时，能回听每次说法出现的位置并对照提问者。 | 回放位置适合检查叙述上下文，不能直接用来重建事件顺序。 |

**取舍。** PaperRAG 最值得采用的是 NVivo 和 MAXQDA 的可回查概括、ATLAS.ti 的计数区分、Dedoose 的案例属性以及 f4 的随手备忘。将比较视图与矩阵数字放在同一页，默认读文字，切换数字时保留研究问题和筛选范围。

## 三、开源、历史实现和文本分析参照

| 工具与依据 | 有用设计 | 对 PaperRAG 的决定 |
|---|---|---|
| 9 · Taguette | [入门手册](https://www.taguette.org/getting-started.html)展示高亮、多标签、点分层级和标签合并。[项目说明](https://www.taguette.org/about.html)涉及导出。 | 学习其选中即标的低门槛。内部用稳定编号和父子关系，以免改名破坏层级。 |
| 10 · QualCoder | [项目说明](https://github.com/ccbogel/qualcoder)覆盖多类媒体。[AI 辅助编码手册](https://github.com/ccbogel/QualCoder/wiki/4.2.-AI-Assisted-Coding/847344c7fa8f83b72bff37ff745d2b1c7101fb35)允许按描述探索，也可按已有编码备忘查找，回到具体位置再选择。 | 将“按已有码本检查”和“开放发现概念”做成不同任务。候选选区可以调整，保留原建议。 |
| 11 · CATMA | [手工标注](https://catma.de/how-to/tutorials/manual-annotation/)与[词汇表](https://catma.de/how-to/glossary/)区分标签集、标注集合和属性。 | 编码定义、某次应用、作者意见分别保存。角色、时间等属性可以附着于某次使用。 |
| 12 · RQDA | [项目说明](https://rqda.r-forge.r-project.org/index.html)与[案例关联代码](https://github.com/cran/RQDA/blob/0eb1bf2fb023b4a9ef66255c06d0f513df88ee83/R/CaseFun.R#L43-L68)展示案例与文件的映射。[CRAN 归档记录](https://cran.r-project.org/web/packages/RQDA/index.html)说明历史维护限制。 | 借鉴可查询的关系结构。项目数据保持可导出，避免把研究记录锁定在某个运行环境内。 |
| 13 · KH Coder | 日本项目的[编码规则与检索](https://khcoder.net/scr_docs.html)允许把条件写成可重跑的规则文件，[用词上下文](https://khcoder.net/scr_words_kwic.html)用于回查。 | 把“规则找到的候选”“研究者确认的概念”“模型推测的解释”分开。中文同义词和词表可帮助找遗漏，不能替代逐段判断。 |

## 四、AI 编码和研究辅助工具

| 工具与依据 | AI 参与的环节 | 保留的人工判断与设计取舍 |
|---|---|---|
| 14 · Delve | [AI 助手](https://delvetool.com/features-ai)提供第二视角和应用既有码本的能力。 | 可选择先独立编码，再打开助手意见，减少首个建议对研究者的影响。 |
| 15 · Dovetail | [Magic highlight](https://dovetail.com/changelog/magic-highlight/)提供候选高亮，用户接受或拒绝。[AI Projects](https://dovetail.com/product/ai-projects/)把发现与媒体时刻关联。 | 把定位原话、建议编码、写比较意见拆开。摘要要能回到逐字材料。 |
| 16 · Looppanel | [分析说明](https://help.looppanel.com/en/articles/8099624-how-to-analyze-data-on-looppanel)按提纲问题或主题聚合，AI 标签和发现附文字、影音依据。 | 提问本身可作为访谈情境。研究者改写主题不应改掉原问法和回答范围。 |
| 17 · CoLoop | [分析格](https://docs.coloop.ai/docs/analysis/analysis-grids)按参与者或自定义组比较。[引文搜索说明](https://docs.coloop.ai/docs/analysis/quote-finding-chat)明确区分找引文和完整数据集分析。 | 检索出的十段可做探索。要声称已比较全部案例，须有独立的材料清单和未覆盖说明。 |
| 18 · Thematic | [主题编辑器](https://help.getthematic.com/article/214-themes-editor-ai-suggestions)检查既有主题结构与尚未打标的反馈，提出可采纳或忽略的调整。 | 专设“哪些材料还解释不了”检查。高频归并前保留低频、边界与反例，提供合并影响预览。 |
| 19 · CollabCoder | [研究原型](https://gaojie058.github.io/CollabCoder/)将独立开放编码、讨论分歧、组织码本分成三阶段。 | 在独立轮隐藏他人和模型答案，讨论时再显示理由。不同解释可以共存。首版不需要多人在线服务器。 |
| 20 · LLooM | [研究系统](https://stanfordhci.github.io/lloom/about/)从文本归纳自然语言概念，[工作流程](https://stanfordhci.github.io/lloom/about/get-started)支持指导概念发现。 | Agent 生成可检验的定义、正例与边界，再回原段检查。频率很低的概念进入“少见但可能重要”，不得自动清除。 |

### 同一位研究者的三种 AI 委托

| 委托 | 产品参照 | 合格回交 | 最容易出错的地方 |
|---|---|---|---|
| “这段还可能怎么理解？” | [MAXQDA 新代码建议](https://www.maxqda.com/help/ai-assist/ai-coding/ai-new-codes-suggestions)、[NVivo 子码建议](https://lumivero.com/resources/blog/3-updates-in-nvivo-that-will-improve-your-research-workflow/) | 一到数个暂定概念、原话、分析理由、不应使用该码的例子 | 把当前提问原样重复为主题，把一句话直接推成普遍机制 |
| “按我给的定义再找同类材料。” | [MAXQDA 对已编码段落应用码本](https://www.maxqda.com/help/ai-assist/ai-coding/ai-coding-segments)、[QualCoder 内容分析提示](https://github.com/ccbogel/QualCoder/wiki/4.2.-AI-Assisted-Coding/847344c7fa8f83b72bff37ff745d2b1c7101fb35) | 每个指定单元交回命中、无适用码、依据不足或缺上下文，并标定位依据 | 只找正例，规避否定、转述、讽刺和中途改口 |
| “找出能动摇这个论点的材料。” | [ATLAS.ti 问题导向编码](https://manuals.atlasti.com/Win/en/manual/SearchAndCode/IntentionalAICoding.html)、[NVivo AI Cloud 的 AURA 对话与批准操作](https://community.lumivero.com/s/article/NVivo-AI-Cloud-AURA-Chat-Your-Conversational-Research-Assistant)、[QDA Miner 编码复查](https://provalisresearch.com/Help/QDAMiner/coding-review.htm) | 竞争解释、同题反例和缺口清单，分清直接证据与待核线索 | 模型沿原论点寻找支持，或把不同事项、不同时间的经历判作矛盾 |

上表最后一列是本项目预防的风险。最后一行是结合多种设计形成的任务建议，不能据此推定各厂商均已自动实现反例审计。

## 五、研究方法怎样影响软件默认值

同一份访谈可以有不同分析路径。首次选句无需选择学派。启动批量工作、计算指标或整理结果时，才提示使用哪种研究方法及相应限制。

| 方法与依据 | 研究者需要的操作 | 应阻止的错误推断 |
|---|---|---|
| 持续比较与扎根理论。[Chun Tie、Birks 与 Francis](https://journals.sagepub.com/doi/full/10.1177/2050312118822927) | 用受访者用语记初始码。对照另一个人、另一段时间的相似与差异，写概念备忘、提出下次访谈要补的材料。开放、聚焦、范畴之间可以回退。 | 不强制每项研究走固定三级树。已有编码数量、模型重复建议或词频不能证明理论饱和。 |
| 反思性主题分析。[Braun 与 Clarke 的方法问答](https://www.thematicanalysis.net/faqs/)及[审稿指南](https://www.thematicanalysis.net/editor-checklist/) | 研究者可保留个人立场、不同读法和主题演化。要求主题草稿写明组织这些材料的中心含义。AI 可作为质疑者。 | 不能把“经费、人员、技术”等提纲标题直接等同于解释性主题。默认不以一致率、κ 或多数票裁定主题正确。 |
| 有明确规则的团队编码。[MacQueen 等的码本设计](https://qualquant.org/wp-content/uploads/text/MacQueen%20et%20al%201998.pdf#page=1)与[O’Connor 和 Joffe 的讨论](https://discovery.ucl.ac.uk/id/eprint/10091273/) | 记录名称、简短定义、纳入条件、排除条件、正例和反例。先冻结评测单元和码本版次，独立标注，保留原判断，再讨论边界。 | 一致性是指定条件下的诊断。切分不一致要先评边界。只有独立、同单位、同规则的判断才适合比较。 |
| 框架法。[Gale 等，2013](https://pure-oai.bham.ac.uk/ws/files/16708327/Gale_Using_framework_method_BMC_Medical_Research_Methodology_2013.pdf#page=6) | 先熟悉材料，再编码、形成分析框架、回填、按案例与码写概括。允许横读一个村、纵读同一机制，单格保留支持和反例。 | 一格不应只有频数。空格可能尚未检查，未提及与明确否认必须分开。 |
| 结构化、聚焦式案例比较。[George 与 Bennett，第 3 章](https://indiachinainstitute.org/wp-content/uploads/2017/05/4C-How-to-Do-Case-Studies-George-Bennett-2005.pdf#page=1) | 固定同一组分析问题、案例单位、观察窗口和可比条件，允许保留案例特有材料。比较实施前后还要记录政策实际执行点。 | 问题不同、观察期不一致、来源结构悬殊的两个案例不能直接排出高低。 |
| 过程追踪。[Collier，2011](https://polisci.berkeley.edu/sites/default/files/people/u3827/Understanding%20Process%20Tracing.pdf#page=1) | 记录事件、时间区间、行动主体、可观察推论、竞争解释、证据和不确定性。允许出现“若该机制成立，本应出现何种记录”的备忘。 | 时间在先或统计共现均不能单独证明机制。访谈时间、事件时间、政策发布日期、实施日分别保存。 |
| 反例与材料互证。[Mays 与 Pope](https://faculty.washington.edu/jelmore/articles_online/Mays-QualResHC-Assess_qual.pdf#page=3) | 在论点旁主动查找相反、限定和缺失的证据。保留口述、档案、观察记录的出处与依赖关系。 | 两份转述同一公告的文件不等于两个独立观察。分歧也可能揭示制度与执行的距离。 |

### 为什么建议先做好“案例 × 编码”的可回查概括

1. **同码不同义。** “不用去镇里”可能是网上办成，也可能是请家人代办。读原话、前后文和补件记录，才能区分“负担减少”与“负担转移”。
2. **同事多方讲。** 村民、干部和代办台账可以共同描述一次送件。允许研究者显式链接同一事件。界面同时呈现材料数和事件数，并注明事件合并由谁确认。
3. **空白有四种以上。** 未访及、已检查未发现、明确否认、不适用分别记录。明确否认本身需要证据。只有研究者确认已检查的范围，才显示“已查未见”。无资料时显示“暂无材料”。
4. **反例随主张变化。** 对“人人只跑一次”有反例，不代表对“平均次数下降”有相同反例。编码描述材料，支持与反例沿用 v2.2 的论点用途。一个反例可以改变理论边界，不应被多数票或低频阈值过滤。
5. **研究者的解释有版本。** 码本从“少跑腿”划分成“本人少跑”和“代办转移”后，旧结论仍可回看。新矩阵显示哪些摘录还未按新定义复核。

## 六、单模型、复核和多模型讨论分别解决什么

### 证据强度和可迁移范围

| 依据 | 实际任务与发现 | 本项目采用的决策 |
|---|---|---|
| [Xiao 等，以专家码本辅助演绎编码](https://arxiv.org/abs/2304.10548) | 在提问行为任务上，给定码本和提示可取得不同程度的专家一致。任务定义具体，结果依赖于码本。 | 先把定义、纳入排除条件和易混码讲清，再比较不同助手。 |
| [Borchers 等，表 1，预印本](https://arxiv.org/abs/2507.11198) | 数学辅导对话、8 个编码、6 种模型。逐个比较论文汇总表中的单 Agent 和讨论共识，5 种模型对人工标签的一致率下降，1 种仅上升 0.1 个百分点。研究还区分是否更容易达成共识。 | 不默认用多个扮演不同角色的助手投票。该试验也不能直接回答“不同厂商模型独立复核中文访谈”的收益。 |
| [Dunivin 等，二阶段批评，预印本](https://arxiv.org/abs/2601.09905) | 软件项目评议邮件、6 个编码。先审计初判中的过度包含，再让第二阶段按具体误判条件复查正例。文中报告了不同幅度的 F1 改善。 | 有已知误判模式时做定向批评。只复看正例仍会漏掉从未提议的类别，需另抽无建议单元。 |
| [Kim 与 Mitchell，多 Agent 分歧研究，预印本](https://arxiv.org/abs/2609.11109) | 比较不同数据和码本下的讨论，结果随码本长度、文本相似度、分歧情况变化。未解决的争议与结果的关系不能简化为“越一致越正确”。 | 将分歧保留给研究者，提供“暂不裁决”与回查入口，保留修订原因。 |
| [Senger 等，逐码失效审计，预印本](https://arxiv.org/abs/2610.35179)、[Tai 与 Li，码本审计，预印本](https://arxiv.org/abs/2611.08846) | 总体分数可掩盖类别差异和跨域波动。低分可能来自模型、码本定义或参照本身。 | 单列低频码、反例、时间错配和身份混用。每项失败回到原句做归因，在新来源上复验修订。 |
| [Liu 等，盲审验证，预印本](https://arxiv.org/abs/2607.28890) | 在教育消息数据上比较与人工的一致性和匿名专家的两两选择，两条评价路线出现差异。 | 固定规则任务可比照独立参照。开放解释另做匿名对读，考察贴近原话、解释力与反证，允许“都不充分”。 |
| [大模型参与质性研究的范围综述](https://pubmed.ncbi.nlm.nih.gov/42298426/) | 该综述汇集不同分析环节、研究设计与报告方式，指出非英语证据及系统比较的局限。 | 真实中文田野、方言、代称、转述和含混时间须有自己的验收材料。发表结果不能替代本地验证。 |

**结论。** 现有证据支持把“独立发现”“按规则复查”“查负例”设计成不同任务。首轮先给研究者独立判断空间。需要第二意见时，再按风险和抽样授权。讨论能帮助暴露定义含混之处，但不能由程序自动把共识写为事实。

本项目 v2.2.x 的清洗评测已经有逐段回执、主评与定向复核、双人盲标和独立回放能力。转写清洗关注“原话有无被损伤”，质性编码还要讨论“研究者如何解释它”。只复用前者的审计机制。清洗时的高分与模型顺序不能移作编码准确率。本轮没有在 PaperRAG 上开展真实模型胜负测试，设计见[同料对照试验](AGENTS_AND_EVALUATION.md)。

## 七、互操作和选择代价

- [REFI-QDA Codebook](https://www.qdasoftware.org/refi-qda-codebook)与[实施文件](https://www.qdasoftware.org/codebook-implementation-files)定义码本交换和 XML 模式。首步用 QDC 验证层级、标识、说明及中英文字符，保留 PaperRAG 原生附加字段和差异清单。
- [REFI-QDA Project](https://www.qdasoftware.org/project)与[实施文件](https://www.qdasoftware.org/project-implementation-files)覆盖来源、编码、选择等项目对象。QDPX 适合跨软件迁移。[MAXQDA 的实现说明](https://www.maxqda.com/help-mx22/reports/export-and-import-refi-qda-projects)明确列出交换限制。不同程序对 PDF、媒体和偏移的处理要逐一验证。
- 与其只生成一个可解压文件，验收时更应检查导回后同一段是否仍指向同一句，角色、语境和码本版本是否被误读。原生备份、程序间交换、写作导出用途不同。共享包默认不含原录音、身份映射、私密备忘或助手凭据。
- 早期不引入重型服务器、特定客户端依赖或仅为画图的常驻进程。优先保证可在一步操作中添加编码，可在展开后完成来源、比较和复核的专业工作。专业能力按证据质量与真实需求验收，资源占用和学习成本另行测量。
