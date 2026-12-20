# 研究证据管理工作台调研

2026-12-20 ｜ [开发方案](EVIDENCE_WORKBENCH.md) · [交互样例](EVIDENCE_DEMO.html) · [当期工作日志](CHANGELOG_2026-12-19_v2.1.2.md)

**一个判断怎样经得起回查？** 访谈乙说“补材料又跑了两趟。”如果论点是“设点后，所有人最多跑一次”，这段话可能构成反例。如果论点改成“设点后，村民平均跑得更少”，个人经历不足以判断均值。两个判断共用一处原话，研究者需要分别写理由，随时回看“跑到哪里”“办的什么事”“是在设点之前还是之后”。

本次围绕这个合成案例，查阅九款产品的官方手册、更新记录和开发者说明共 46 个页面，逐项核对六个 GitHub 仓库的 14 处实现或回归用例，再用 PaperRAG 的隔离测试库检验定位方式。未登录个人账号、导入真实田野材料或实测九款客户端。下表记录有资料支持的**代表性做法**，未列出的能力不作缺失判断。产品文档能说明操作和已知限制，不能证明内部表结构或不同版本间的兼容性。

## 一、用同一条原话比较九种工作方式

逐项追问五件事。最小记录是什么？怎样回到来源？如何复用和比较？解释写在哪里？写作或换机时能带走什么？每一行的依据和版本见下文相应产品。

| 产品 | 记录与回查 | 复用与比较 | 解释及输出 | PaperRAG 首先借鉴 |
|---|---|---|---|---|
| Zotero | 附件标注，跳原页或书目 | 跨文献检索标注 | 评论、笔记、带引文插入 | 区分书目、原句、出处 |
| Obsidian | PDF 选区链接、笔记块 | 嵌入与反链 | 上下文写在笔记，Markdown 可读 | 从摘录反查用途 |
| Logseq | 可引用的块或节点 | 多处引用，属性查询 | 块上下文，结构化备份 | 稳定身份与迁移回归 |
| Heptabase | 带来源的高亮卡 | 白板并排、嵌入笔记 | 卡片注释，文本导出和备份 | 一次摘录，多处使用 |
| MarginNote 4 | 摘录卡与原页互跳 | 同一卡片进入多个视图 | 个人注释、提纲导出 | 每个视图共用核验结果 |
| LiquidText | 分别定位的选区 | 多份文档并读，连到同一批注 | 工作区、线性文稿、项目包 | 一条判断下保留多处独立出处 |
| MAXQDA | 已编码片段与原文 | 激活文档和编码，逐格读原文 | 片段评论、备忘、摘要报告 | 分开看材料与归纳 |
| NVivo | 编码引用、文件、个案 | 矩阵下钻和重跑查询 | 注释、备忘、有限项目交换 | 说明统计单位与筛选范围 |
| ATLAS.ti | 可先独立存在的摘录 | 后编码，摘录间有向链接 | 摘录评论、独立备忘、报告 | 先摘录，后判断用途 |

## 二、文献管理和双向链接

### Zotero · 从文献条目找到原句，从原句回到文献

读者在 PDF 上划线、写评论，把一条标注拖入笔记，也可选中多篇文献，将标注汇入独立笔记。笔记里有两个去向。点摘录可回看附件原页，点引文可打开书目条目。内置阅读器的标注另存于数据库，导出副本时可嵌入 PDF。外部阅读器未必支持跳页，外部改动页面顺序还可能造成错位。[阅读器与笔记](https://www.zotero.org/support/pdf_reader) · [标注存储与导出](https://www.zotero.org/support/kb/annotations_in_database)

[Zotero 8](https://www.zotero.org/blog/zotero-8/) 允许跨附件检索标注，区分划线文字和评论。[9 版](https://www.zotero.org/blog/zotero-9/) 的文字处理插件可直接把选中的标注连同动态引文插入文稿。[10 版](https://www.zotero.org/blog/zotero-10/) 允许选择返回文献或标注。例如，指定作者后只看其著作中某一颜色的划线，也可以从划线反查有哪些著作。导出 [Markdown 笔记](https://www.zotero.org/blog/zotero-6/)可携带回链。

**对 PaperRAG 的启发**　从资料详情查“摘过哪些句子”，从证据查“原文在哪里”，即使跨资料筛选也要保留每条出处。复制原句时将研究者评论单独列出。先沿用已有页码核验，避免把成功打开页面当作已核对引文。

### Obsidian · 区分原件位置、笔记段落和引用处

在[桌面版内置 PDF 阅读器](https://obsidian.md/help/pdf)选中文字，既能复制带页码与选区链接的引句，也能只复制链接。移动端没有这两项操作，内置阅读器也不直接在 PDF 上添加批注。研究者可以给摘录所在的笔记段落加上块标识，用 `[[摘录#^e01]]` 跳到该段，或用 `![[摘录#^e01]]` 在多个主题下显示同一段，嵌入内容会随来源变化。[内部链接](https://obsidian.md/help/links) · [嵌入文件](https://obsidian.md/help/embeds)

[反向链接](https://obsidian.md/help/plugins/backlinks)按当前笔记列出明确链接和仅提到笔记名的段落，可展开上下文。原始笔记是[本地 Markdown 文件](https://obsidian.md/help/data-storage)，可另导出 PDF。块引用属于专用语法，在其他编辑器里可能失效。

**对 PaperRAG 的启发**　从一条摘录反查“在哪些论点中用过、各自如何解释”。把人工建立的关联和可能相关的命中分开。引文保留采集时的原句和来源版本，原件变化后提示复核。导出时写出可读出处，链接失效仍能查找。

### Logseq · 一条摘录可以在多处引用

[早期文件版的官方博客示例](https://blog.logseq.com/citation-needed-how-to-use-logseqs-zotero-integration/)中，打开附件、划线后可在标注页找到带页码的块引用。把同一引用贴到不同页面，仍能跳回原 PDF 高亮处。文件版用 `((…))` 引用块。按[数据库版变更说明](https://github.com/logseq/docs/blob/master/db-version-changes.md)，文件版已分至独立仓库，数据库版统一以 `[[…]]` 引用页面和块，标注默认显示在附件块下。

[数据库版手册](https://github.com/logseq/docs/blob/master/db-version.md)将 PDF 标注作为带专用标签的节点，可跨文件集中查看、增加属性并反查引用。导出标准 Markdown 会遗漏属性等信息，可另导出 SQLite 及附件包。[桌面 2.0.2 测试版](https://github.com/logseq/logseq/releases/tag/2.0.2)修复过迁移时标注身份与顺序的保留问题，[2.0.3 测试版](https://github.com/logseq/logseq/releases/tag/2.0.3)修复过从引用跳回高亮的问题。两套版本需要分别看待。

**对 PaperRAG 的启发**　为摘录分配独立编号，多个论点引用同一编号，各自保留分析。移除一次引用应保留其他引用。将换机还原、重建索引后能否找到同一段原文列为验收项，分别检验可读导出与完整恢复。

## 三、跨文档阅读和比较

### Heptabase · 一条摘录可以进入多个讨论场景

**从阅读到复用。** 在桌面端把 PDF 拖入卡片库，打开 PDF 卡片，选中文字或框出图表区域，生成独立的高亮卡。选中文字后可以直接添注，也可以放到白板上。整理同一问题时，可将多篇文献的高亮卡并排，或复制卡片链接，嵌入一篇综述笔记。这样既能保留阅读时的摘录，也能在笔记中另写解释。[PDF 与高亮卡](https://wiki.heptabase.com/pdf-annotation) · [高亮快捷操作](https://wiki.heptabase.com/keyboard-shortcuts)

**定位和迁移。** 官方在 v1.76.1 记录了从公开白板的高亮定位到来源 PDF 的能力。移动端可打开部分指向 PDF 页的链接，具体位置失效时可能只打开所在卡片。桌面端和网页端可导出 Markdown，其他工具未必能还原关系、布局和元数据。完整备份另含 `All-Data.json`。[版本记录](https://wiki.heptabase.com/changelog/page/2) · [链接支持范围](https://support.heptabase.com/en/articles/11176386-use-deep-links) · [数据可携带性](https://support.heptabase.com/en/articles/10364279-business-sustainability-and-data-portability)

**PaperRAG 取舍。** 先允许保存一段材料，之后再将它用于多个研究问题。复用时引用同一条记录，每次使用都有自己的解释。回跳若只能打开文档，明确显示“未定位到原句”。首版限于可核对的连续文字，图表框选要等到能保存页内区域并可靠重画后再开放。

### MarginNote 4 · 摘录和提纲共用一条记录

**从选段到写作。** 以 macOS 和 iPadOS 的研究流程为例，摘录一段 PDF 后，卡片保留原文、出处、标题和个人注释。阅读页高亮、导图节点和复习卡呈现同一个对象，改动随之体现在其他视图。一个笔记本可以纳入多篇 PDF，按论点组织来自不同文献的节点。选择节点可回到相应页面的高亮处，原页与节点之间可以双向定位。[卡片与三种视图](https://www.marginnote.com/en/features/card-axis/) · [跨文献综述流程](https://www.marginnote.com/en/scenarios/research.html)

**迁移边界。** 官方列出 Markdown、OPML 等提纲导出方式，并介绍了用 Markdown 携带页码回链的做法。各格式和目标编辑器能保留哪些关系，仍需逐项验证。文档未说明原 PDF 被替换后如何重新定位。

**PaperRAG 取舍。** 原文抽屉、研究问题下的证据列表和写作导出都读取同一摘录及其当前核验结果。撤销某句的影印页核验，所有视图和后续导出都应停止标示“人工已核实”。允许研究者改标题和解释，保留当时选取的原话。暂缓导图编辑和间隔复习。

### LiquidText · 一条分析意见可以同时指向多处原文

**从并读到核对。** 项目中并列显示文档和工作区。可把不同材料里的摘录拖到一起，分组、写批注或连线。一个评论能指向相隔多页的多个选区。点按摘录能回看原文，在原文处也能找到对应摘录或评论。核查两段看似矛盾的陈述时，研究者能分别回看各自的限定条件。[多选区批注和双向定位](https://www.liquidtext.net/features) · [跨文档连接](https://www.liquidtext.net/liquidtextadeeperdive)

**平台和输出。** 官方覆盖 iPadOS、Windows、macOS。Mac 版说明把多文档项目等列为付费功能。导出 PDF 可包含文档与工作区，Word 将笔记和摘录按顺序排成文稿，完整项目另有专用文件。官方未说明 Word 中能否操作所有原始连线。[官方平台说明](https://www.liquidtext.net/) · [Mac 版功能及导出说明](https://apps.apple.com/gb/app/liquidtext/id922765270?platform=mac)

**PaperRAG 取舍。** 例如将政策文件里的“必须公示”和访谈中的“我没看到公示”放在同一问题下，分别保留页码和发言段。研究者可以写下“未看到能否说明未执行？”，再查时间、地点和适用对象。两段各自核验，禁止拼接成一条连续引文。首版用分组列表和原文抽屉实现对照，关闭后返回原筛选和阅读位置。

**三款产品合起来能检验一个具体设计。** 假设同一段访谈同时用于“政策传达”和“居民参与”两个问题。在前者下写“没有收到通知”，在后者下写“这段话无法说明是否参会”。第一步，从原文选一次，两处都能找到该摘录。第二步，从任一问题回到发言前后文，可看出它还在哪些问题中被使用。第三步，移除一处关联，另一处解释及原文锚点保持不变。最后，在写作导出中勾选附带判断理由，分别列出摘录、出处和研究者的判断，恢复备份后仍可查到保留的关联，已移除的关联不会重新出现。这个过程能分别检验复用、双向定位、独立解释和迁移能力，无需先开发自由画布。

## 四、质性编码、备忘和反例比较

以下依据官方桌面手册，MAXQDA 采用在线帮助，NVivo 采用 15 Windows 版，ATLAS.ti 采用 26 Windows 版。未实测客户端，也不推定其他版本功能相同。用一个虚构的田野问题比较三者。村里设了代办点，是否就减少了村民往返乡镇的次数？有人说只跑了一趟，也有人说补材料又去两趟。要区分两段话涉及的村、事项和时间，研究者还得回看提问方式。

### MAXQDA 把跨文档检索与逐格概括连起来

研究者在文档中选中回答，拖到“代办”或“补材料”等编码上。可以在原话旁写“此处指替家属办理”的文内备忘，也可以给一次具体编码写评论。激活一批文档和编码后，Retrieved Segments 汇齐符合条件的片段，显示来源、位置、编码。点出处或编码条，原文窗口就会高亮对应段落。[选段编码](https://www.maxqda.com/help/coding/how-to-code) · [备忘的附着位置](https://www.maxqda.com/help/memos/opening-and-editing-memos) · [检索与回看](https://www.maxqda.com/help/segment-retrieval/the-retrieved-segments-window?view=full)

先用[编码矩阵](https://www.maxqda.com/help/visual-tools/code-matrix-browser-visualizing-codes-per-document)看“补材料”集中在哪几组。列可换成文档、文档组或焦点小组的发言人，所选单元的原段还能并排读。若同一村的两名发言人经历截然不同，按村合并的总量会掩盖差异，改按发言人就有机会发现反例。

在 Summary Grid 中选择“访谈甲 × 补材料”，研究者一边看该格的原话，一边写自己的概括，再换到访谈乙比较。即使该格没有已编码片段，仍可写摘要。撰写报告时可将摘要与原段并排列入 Word，也可选带出处复制，附上文档名及段号或行号。[摘要网格](https://www.maxqda.com/help/summarizing/creating-and-editing-summaries) · [对照报告](https://www.maxqda.com/help/report-and-export/reports-summaries-coded-segments) · [复制与导出](https://www.maxqda.com/help/segment-retrieval/print-export-retrieved-segments)

**给 PaperRAG 的取舍**　先让筛选后的每条摘录能原位查看上下文，写在一组材料上的解释单独保存。只有备忘的分组应显示零条原文，允许写“下次追问是否代为补件”。完整四窗布局和编码权重可后置。

### NVivo 区分研究对象、主题和编码引用

一份座谈记录可能有多人发言，同一人也可能接受多次访谈。研究者把选段分别编到主题和个案，给个案记录属性。局部注释跟着选区，分析备忘可以链接到文件或编码。打开编码后，在引用列表中展开上下文或点文件链接回到来源。仅查看上下文与实际扩大编码范围是两个操作。[手工编码](https://community.lumivero.com/s/article/NV15Win-Content-coding-coding-techniques?language=en_US) · [个案与备忘](https://community.lumivero.com/s/article/NV15Win-Content-tutorials-tutorial-02-organize?language=en_US) · [编码引用与计数](https://community.lumivero.com/s/article/NV15Win-Content-nodes-review-references-in-a-node?language=en_US)

以村别属性分行，以“少跑”“仍需往返”分列，双击交叉格读命中的材料。可以保存查询条件供重跑，也可以保存某次结果。同段共现和相邻出现要分开查。例如，“去镇上”和“补材料”相邻，可能分属提问者和回答者，先读前后轮对话再判断。[矩阵查询](https://community.lumivero.com/s/article/NV15Win-Content-queries-matrix-coding-query?language=en_US)

两名编码者标同一段话可能计为两条引用。对带时间的转录稿，仅编码某行首句，软件也可能按整行时长计算覆盖率。由此得到的分钟数不宜当作逐字引语的精确时长。[不同媒介的计数规则](https://community.lumivero.com/s/article/NV15Win-Content-nodes-review-references-in-a-node?language=en_US)

导出 REFI-QDA 项目包时，包内含资料文件，查询和编码矩阵不会随包迁移，PDF 文本编码引用会转入备忘。[项目交换限制](https://community.lumivero.com/s/article/NV15Win-Content-projects-teamwork-refi-qda-standard)

**给 PaperRAG 的取舍**　分别列去重来源数与摘录数，不从文件数推算人数。空格只代表当前范围没有匹配记录，不能据此确认某村从未发生过补件。先支持点开分组读原话，个案属性表与跨软件交换另做验证。录音只有整行时间时，回放入口应明确标注“所在行”，避免传达逐字对时的假象。写作摘录导出与含原件的备份分开。

### ATLAS.ti 让摘录先于编码存在

研究者可将文字或 PDF 选区直接存为自由摘录，先命名、写评论，日后再编码。独立备忘可链接多条摘录，从备忘反查所有关联材料，也能在摘录管理器中双击回到原文。[自由摘录](https://manuals.atlasti.com/Win/en/manual/Quotations/QuotationsTextCreating.html) · [应用编码](https://manuals.atlasti.com/Win/en/manual/Codes/CodingData.html) · [备忘链接](https://manuals.atlasti.com/Win/en/manual/Memos/MemosWorkingWith.html) · [回看出处](https://manuals.atlasti.com/Win/en/manual/Quotations/QuotationsWorkingWith.html)

研究者指定起点、终点和关系，将两条跨文档摘录连接起来，可以标明解释、支持或矛盾。[查询工具](https://manuals.atlasti.com/Win/en/manual/Querying/QueryTool.html)按编码组合或邻近条件筛出摘录。查询报告可以只列摘录编号、名称、定位和文档名，也可带出原文、编码、备忘及链接。[跨文档关系](https://manuals.atlasti.com/Win/en/manual/Hyperlinks/HyperlinksCreating.html) · [报告内容](https://manuals.atlasti.com/Win/en/manual/Querying/QueryToolReports.html)

**给 PaperRAG 的取舍**　允许先保存摘录，之后再归类。两位村民的经历可以同时成立，无须强行把两条原话连成“相互矛盾”。以“补材料又跑了两趟。”为例，确认是设点后、同一事项且确实往返乡镇，才构成“所有人最多跑一次”的反例，仍不足以判断平均往返次数的变化。把用途和理由记在摘录与具体论点的关联上，换论点时可另作判断。先做这种关系的双向查看，暂缓通用关系编辑器。

还要区别两种删除动作。按[摘录管理手册](https://manuals.atlasti.com/Win/en/manual/Quotations/QuotationsWorkingWith.html)，删除摘录保留源材料，但会移除其编码、备忘链接及其他关联。PaperRAG 应提供“从当前论点移除”，只解除这一处引用。删除整条摘录前则列出受影响的论点，避免整理一个章节时破坏其他章节的依据。

## 五、从 GitHub 源码核对六个实现问题

以下链接固定到本次阅读的提交与行号。对照数据结构、处理分支和测试断言，不在 PaperRAG 中引入这些应用的代码或运行时。PDF++ 是第三方插件，不能用它的实现推断 Obsidian 内部结构。Logseq 的迁移用例说明预期行为，本次没有执行这些上游项目。

| 实现问题 | 读到的代码或测试 | 对本项目的具体影响 |
|---|---|---|
| 能只存一条“第 12 页”吗？ | Zotero 的 [itemAnnotations](https://github.com/zotero/zotero/blob/9e1d5e2d007f93de84d0184bf74512cff7602cb9/resource/schema/userdata.sql#L229-L246) 分存父条目、摘录、评论、页标、位置、顺序。[笔记序列化](https://github.com/zotero/zotero/blob/9e1d5e2d007f93de84d0184bf74512cff7602cb9/chrome/content/zotero/xpcom/editorInstance.js#L1718-L1756) 带上附件 URI、标注键、页标和位置。 | 原书页用于引用，PDF 页用于跳转，页内选区定位原句。每一项都允许如实缺失，不把批次起点当作原书页。 |
| 文本移位时如何找回？ | Hypothesis 的 [HTML 定位](https://github.com/hypothesis/client/blob/1c9d82c8beed244d42cb2f685ae17fdf4824ad70/src/annotator/anchoring/html.ts#L42-L112) 先试范围和位置并比对原句，再按文字查找。[PDF 定位](https://github.com/hypothesis/client/blob/1c9d82c8beed244d42cb2f685ae17fdf4824ad70/src/annotator/anchoring/pdf.ts#L426-L521) 另处理空白、页内文字和前后文。 | 同版本先核精确范围，失效时用原句和两侧文字找候选。版次变化、模糊匹配或多处命中都交给研究者。能显示高亮不代表人工核过页码。 |
| 能否把浏览器选区直接存成出处？ | Obsidian PDF++ 的 [选区转链接参数](https://github.com/RyotaUshio/obsidian-pdf-plus/blob/6a3218b9c506076b405438489e614bc9e22b833b/src/lib/copy-link.ts#L21-L58) 读取页号、文字层节点序号和节点内偏移，[生成笔记链接](https://github.com/RyotaUshio/obsidian-pdf-plus/blob/6a3218b9c506076b405438489e614bc9e22b833b/src/lib/copy-link.ts#L78-L109)。 | 这些坐标依赖阅读器文字层。PaperRAG 同时使用原生 PDF 预览和文字摘录，先从可重建的文字窗口摘取，保留回页能力，不承诺跨 WebView 重画 PDF 内高亮。 |
| 一句多用需要复制原句吗？ | Taguette 的 [Highlight 与 Tag](https://github.com/remram44/taguette/blob/0ead4901a78d5ad9716d2c1fa646da5b73d2341a/taguette/database/models.py#L592-L655) 用关联表连接，标签在项目内唯一。[位置约定](https://github.com/remram44/taguette/blob/0ead4901a78d5ad9716d2c1fa646da5b73d2341a/ARCHITECTURE.md#L25-L29) 按去除标签后的 UTF-8 字节计量，[重叠测试](https://github.com/remram44/taguette/blob/0ead4901a78d5ad9716d2c1fa646da5b73d2341a/tests.py#L266-L333) 覆盖嵌套和非 ASCII。 | 采用多对多关系，额外保存每次使用的判断和理由。位置单位跟本项目 Python、JS 的实际转换约定走，不能直接照搬字节偏移。 |
| 怎样区分重复保存、重复使用和不同个案？ | QualCoder 的 [mark](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/src/qualcoder/code_text.py#L5324-L5359) 将窗口偏移还原到文件，按编码、文件、位置、操作者查重，并保留选文与备忘。[报告选项](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/src/qualcoder/report_codes.py#L191-L201) 分列按个案及按文件的矩阵。 | 摘录先按来源版本和选区去重，再按问题或论点去重关联。显式统计资料、摘录和用途，避免将发言数推成受访者数。 |
| 改名、换机怎样保住关联？ | Logseq 的 [引用解析](https://github.com/logseq/logseq/blob/e7967480bbf88cdfa227030739e30b50f2e293a0/src/main/frontend/util/ref.cljs#L13-L34) 支持 UUID 和标题，[改名测试](https://github.com/logseq/logseq/blob/e7967480bbf88cdfa227030739e30b50f2e293a0/cli-e2e/scripts/page_rename.py#L34-L59) 验证实体和反向引用。[迁移用例](https://github.com/logseq/logseq/blob/e7967480bbf88cdfa227030739e30b50f2e293a0/docs/og_import_graph_cases.md#L75-L94) 区分外部文件、Windows 地址与缺失资产。 | 持久编号与显示标题、路径分开。受控移动更新路径，缺件单列，不因同名就绑定。换机只重建本机坐标，不能复用原机器的绝对路径。 |

[W3C Web Annotation §4.2.4–4.2.5](https://www.w3.org/TR/annotation-model/#text-quote-selector)提供了可复用的原句、前后缀和位置选择器。PaperRAG 采用 Unicode 码点和左闭右开区间，另加项目、版本、行段或页、校对稿发言段和影印核验约束。标准允许把多重匹配视为多处目标，本方案要求逐字引文定位到**唯一**出处。这里仅借用选择器概念，不承诺完整标准互通。

## 六、在 PaperRAG 隔离副本里做的定位实验

**实验问题**　能否把一次检索的 `doc_id + chunk_index + chunk_id` 直接存为证据的永久地址？检查 [索引写入](../src/paper_rag/store.py) 和 [命中原文校验](../src/paper_rag/reading.py) 后，用 2026-12-20 本机 v2.1.2 工作树快照做了如下对照。快照基于 `56beb50`，包含当时尚未提交的检索调整。没有改在用索引。

- 在理论库和一手资料原稿库各建四个独立临时库。复用 [测试配置](../tests/test_rag_pipeline.py) 和 [假模型](../tests/test_speed_citations.py)。每份 TXT 写六段，每段 180 字，段间一个空行。每段以“第 n 段。”开头，仅第三段紧接“当年的工程款由村里先垫付。”，用“甲”补齐至 179 字，以句号收尾。理论库按 240 字切分、重叠 40 字，一手库按 200 字切分、重叠 40 字。
- 用精确短语查找该句，保存原定位参数。分别做下表的变动后，以相同参数请求 `/api/file/preview`，另直接看原序号对应的新片段，再重新检索并用新参数打开。序号从 0 起，行号从 1 起。两个库观察结果一致，表中编号只代表本次样本。

| 操作 | 片段数 | 原序号 2 的内容 | 原句的新位置（序号 / 片段 ID / 行） | 旧定位请求 | 新定位请求 |
|---|---:|---|---|---|---|
| 不改内容，增量同步 | 6 | 第 3 段 | 2 / 3 / L5 | 200 | 200 |
| 不改内容，强制重建 | 6 | 第 3 段 | 2 / 9 / L5 | 400 | 200 |
| 文件开头插入第 0 段，再同步 | 7 | 第 2 段 | 3 / 10 / L7 | 400 | 200 |
| 原件不变，改为 400 字无重叠重切 | 3 | 第 5 段起 | 1 / 8 / L5–L7 | 400 | 200 |

**结论**　8 组实验中，文档 ID 始终为 1。6 次旧请求已失效，现有保护全部拒绝，未发生错误跳转。重查后 8 次都能打开原句。永久只存片段序号会错指，固化整组旧参数又会丢失可用入口。因此保留现有拒绝逻辑，新增独立摘录编号和按版本重定位的步骤。该实验没有覆盖 PDF、OCR 或新版定位器。

另在同一隔离副本运行 [原文阅读](../tests/test_diagnosis_reading.py)、[精排和核验](../tests/test_speed_citations.py)、[备份还原](../tests/test_backup.py)、[确认稿 MCP](../tests/test_mcp_confirmed_edition.py) 四组既有测试，35 项通过。此结果仅说明可复用的现有能力，v2.2.0 验收需另做。

## 七、方案取舍

| 候选路线 | 在合成案例中能完成什么 | 仍有的缺口或成本 | 决定 |
|---|---|---|---|
| 沿用文档标签和备注 | 找出“补材料”相关文档 | 同一文档中多段原话各有不同出处，一条文档备注无法独立撤销其中一段的用途 | 保留文档级标注，另存选段 |
| 以截图、笔记或画布为入口 | 并排阅读和连线方便 | 截图与复制出来的笔记很难随确认稿撤回或页码修改同步变化，画布还需另做导航和跨平台交互 | 借用并读和回跳，延后画布 |
| 先建完整编码体系 | 支持层级统计、个案属性和复杂查询 | 首版同时交付码本、层级调整和统计，会挤占出处核验与写作输出的开发时间 | 先有自由摘录和轻量主题，层级编码留后续 |
| 项目内的一份摘录，独立记录每个用途 | 同句可支持一个论点、限制另一论点，撤回核验后所有使用处一起更新 | 需要稳定定位、关联约束与统一输出检查 | **选用**，先做最易出错的定位和生命周期 |

落实到 [v2.2.0 开发方案](EVIDENCE_WORKBENCH.md)，首先验证“换版后不会错引”，再开放“同一条材料为什么在两个论点下判断不同”。[交互样例](EVIDENCE_DEMO.html)用合成材料演示后一项和核验撤销，不能代替真实文件往返验收。
