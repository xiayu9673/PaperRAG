# 质性分析工作台｜源码核对、数据设计与迁移

[产品方案](README.md) · [方法和竞品依据](RESEARCH.md) · [模型任务与验收](AGENTS_AND_EVALUATION.md) · [隔离实验](lab/verify_design.py)

## 第九阶段实施记录 · 2026 年 12 月 20 日

| 模块 | 本机职责 | 边界与恢复 |
|---|---|---|
| [文本交换](../../src/paper_rag/qualitative/refi.py) | 读写 REFI-QDA Codebook 1.0 与 Project 1.0 的文本子集。按导入方式换算字符位置，内置文本保留换行。 | 拒绝实体声明、目录穿越、重复成员和外部文本路径。XML 限 8 MB，单份文本限 6 MB 和 200 万字，解压总量限 64 MB，交换文件限 24 MB。只在内存读取受支持的成员，忽略的对象计入差异。 |
| [预览与导入](../../src/paper_rag/qualitative/exchange.py) | 根据当前项目和码本重算冲突与层级。按标识和规则复用，或另建编码。跨段选文以新建的 .refi.txt 文件为位置基准。 | 确认必须对应相同文件、项目、库代次和版本。写入失败时数据库回滚并清理本次新文件。禁止在外部挂载目录创建副本。原文件与已知定义不被覆盖。 |
| [独立轮次](../../src/paper_rag/qualitative/panel.py) | 固定问句、原句位置、版本与码本。逐席位交付[单文件离线页](../../src/paper_rag/qualitative/coding_packet.html)，按码点回收多选区和理由。 | 终稿逐份核对、完整收齐后方可揭盲。回交原判和研究者裁决分开。撤回时检查后续变动。页面和备份未加密，不能证明真人身份。 |
| [临时对读](../../src/paper_rag/qualitative/cross.py) | 用户勾选 2 至 6 个项目，按手动对应的维度分别复算已有矩阵。统计与原句权限分开，案例名另行选择。 | 比较只在当前页面和临时授权期内使用，最长 15 分钟，明细和下载重核结果。资料版本发生变化时拒绝旧结果。没有写入跨项目复制关系或扩大助手范围。 |

备份新增 qa_refi_codes、qa_refi_imports、qa_panels、qa_panel_votes、qa_panel_decisions。新增记录存在时写 PaperRAG/11。旧版格式继续按对应清单读取。恢复不继承临时授权。未揭盲的回交和研究者理由可能敏感，应限制备份文件访问。

[兼容性与复算](interchange/REPORT.md) · [业务回归](../../tests/test_qualitative_exchange.py) · [浏览器回归](../../tests/browser_exchange_e2e.py) · [原生窗口](../../tests/test_macos_qualitative.py)

## 第八阶段实施记录 · 2026 年 12 月 20 日

| 模块 | 责任 | 回查和保护 |
|---|---|---|
| [组合查询](../../src/paper_rag/qualitative/explore.py) | 本机利用案例、现有码及已确认旧称、属性、时期和常见中文句式提出条件。人工改选后由服务端核实项目归属、查看方式及统计单位。 | 草案不读取原件。用户确认后凭当前项目、资料库代次及版本对应的预览执行。保存条件不保存问句或原文副本。重用必须再次确认。 |
| [矩阵](../../src/paper_rag/qualitative/comparison.py) | 原句、正文块、整份文档和整个案例分开排除。按文档排除同时考虑同版其他摘录，包括未归入当前案例的赋码。 | 无通读记录或排除编码待核时不作整份资料未见处理。原句筛选、子码归并和去重按手动矩阵口径执行。 |
| [图形与明细](../../src/paper_rag/web/explore.js) | 同一矩阵切换条形、热力、原句、事件和编码共现。近义词、共现和格内交集可以起草关系。 | 数值回查同一单元格。事件须关联到命中原句。共现要求实际赋码不同，同句跨案去重。图表下载前复查来源和结果。 |
| [关系记录](../../src/paper_rag/qualitative/diagrams.py)和[绘图](../../src/paper_rag/web/diagrams.js) | 保存节点名称、类型和版次，每条关系单独保存作用、方向、判断、条件和原句。可自拟概念。 | 节点、原件或关联记录变化时保留历史，阻止旧图导出。关系与依据可进入快照和三种文字导出。SVG 本机生成，用户文字仅作文本。 |

有通读记录、保存的查询、关系图、扩展查询条件或助手查询建议时按 PaperRAG/10 备份。旧式查询及旧备份仍按原有规则读取。解除挂载清理本地记录，外部原件不变。

[24 条查询复算](exploration/REPORT.md) · [业务与恢复回归](../../tests/test_qualitative_explore.py) · [浏览器操作与图形下载](../../tests/browser_explore_e2e.py) · [原生窗口](../../tests/test_macos_qualitative.py)

## 第七阶段实施记录 · 2026 年 12 月 20 日

| 功能 | 来源和判断 | 失效与恢复 |
|---|---|---|
| [研究论证](../../src/paper_rag/qualitative/arguments.py) | 项目内命题包含若干具体判断，每项单独保存范围、理由、缺口和证据角色。保留备忘、解释版次或矩阵格的计算依据。 | 新增、编辑、归档和恢复都生成新版本。回看和导出重新核实原件、确认稿和影印页。删除摘录保留旧判断并显示待核，失效材料不再进入新引文。 |
| [定向复核](../../src/paper_rag/qualitative/focus.py) | 按可核收的完整原始段组织，以初次交付位置选取、重新编号。保留分片顺序，避免只交付半段。从原任务或研究判断进入，主句与补证分别计数。 | 选择不等于授权。预览后原范围版本变化则拒绝提交。复用专用 MCP 的短期会话、逐片回执与恢复逻辑。新任务的版本、候选和批准独立保留。 |
| [证据矩阵](../../src/paper_rag/qualitative/comparison.py) | 默认同一摘录。扩展交集先按同案例、版本、关系和有效赋码筛选，再按段落、文档或区间判断。区间采用左闭右开，多个条件需共享非空区间。 | 条件侧另列，不重复计入主列。把条件侧赋码和依据版次带入格内概括、关联判断和快照的复算。旧查询沿用原有键。 |
| [概念排序](../../src/paper_rag/qualitative/nearby.py) | 保留原 80 组候选范围。区分可能同义、上下位、相关及相反表述，差异提醒不代替人审。 | 无模型时继续按文字查找，可用关系筛选和自行挑选。[重放报告](verification/REPORT.md)同时报告前 10、前 20 和完整窗口。 |

新增 qa_arguments 和 qa_argument_items。新论证、定向复核、命题核验或扩展交集记录按 PaperRAG/9 备份。其他项目内容按已有最低兼容格式写入。支持旧备份，恢复后原授权不复用。新增人工补引保存在研究者的采纳记录里，助手原始回交保持不变。

专项入口包括[服务与迁移回归](../../tests/test_qualitative_arguments.py)、[浏览器操作](../../tests/browser_arguments_e2e.py)、[漏引补证](../../tests/browser_insights_e2e.py)和[原生窗口](../../tests/test_macos_qualitative.py)。

## 第六阶段实施记录 · 2026 年 12 月 20 日

[整理与复核入口](../../src/paper_rag/web/curation.js)嵌在项目码本和任务详情里。工作台的整理、计数和审批均由本机控制。独立助手仍只获得显式授权的范围和项目码，不能操作码本或读取复核理由。整理记录不进入浏览器持久存储。

| 环节 | 内部规则 | 失败与恢复 |
|---|---|---|
| [候选查找](../../src/paper_rag/qualitative/nearby.py) | 候选来自活动项目码，或从所选任务回执按名称与定义共同分组。名称、前 220 字定义、汉字片段和共用选区提供查找线索。候选只取前 80 对，手选可查全部。 | 语义查找只接受本机已有 Qwen3 缓存。分块比较向量，计算时释放记录库锁，返回前复核项目版本。模型缺失或损坏回退文字匹配。 |
| [批量整理](../../src/paper_rag/qualitative/curation.py) | 先在保存点试算并回滚。提交复核项目、版本、操作和影响摘要，整次事务要么全部成功，要么全部撤销。合并沿用旧码版本、重合判断与转入待核机制。 | 父子关系错误、同级重名或版本过期不写入。撤销时按逆序检查版本和后来建立或解除的对应，保留之后单独确认的判断。 |
| 名称对应 | 限本项目，采用去除两端空白、Unicode NFC 和大小写折叠后的名称与完整定义共同识别。检索用的宽松匹配不能代替精确对应。绑定到目标码版本。 | 改版或停用后不再预选。旧称可以反查项目码，助手原始提案和人工采纳记录保持分离。 |
| [一致性复核](../../src/paper_rag/qualitative/agreement.py) | 根据资料库、相对路径、文字版次、来源版本、正文单元和起止位置匹配两轮选区。合并任务内长段分片，按片段在原文中的实际位置比较全部赋码。分开报告同名、严格一致和归一后的一致。 | 需要完整回交和有效依据。人工对照只用选区内当前的有效码，未赋码不作否定。两侧顺序规范化，反转显示时对调决定，依据改变须复核。 |
| 记录与备份 | 新增 qa_arrangements、qa_aliases、qa_reconciliations。对照结果按两任务、位置和复核版次留存。删除任一任务清理相关对照，不移除研究者已确认的项目对应。 | 有整理或复核记录才写 PaperRAG/8。保留早期格式读取，备份恢复校验版本、操作摘要、名称对应和复核序列。解除项目挂载清理本机相关记录，不动外部原件。 |

[评测及复算](curation/REPORT.md)沿用第五阶段已冻结回答。混排与重跑的原始名称复算和前一阶段对齐。测试中模拟的名称对应只验证计数和审批隔离。组合测试从 [后端](../../tests/test_qualitative_curation.py)、[浏览器](../../tests/browser_curation_e2e.py)及 [macOS 原生窗口](../../tests/test_macos_qualitative.py)进入。

## 第五阶段实施记录 · 2026 年 12 月 20 日

- [综合建议](../../src/paper_rag/qualitative/insights.py) 复用授权范围和逐批有效回执。合并检查覆盖、具体片段、案例归属、连续原句、重复位置和是否跨越授权轮次。分区隔离与核验失败均保持逐片结果。注意程序只检查结构与位置，不能证明论证充分。
- [审批界面](../../src/paper_rag/web/insights.js) 分开显示综合与逐片判断，逐条核对来源和解释边界。用户明确采纳后将经核验的摘录与案例关联到独立分析备忘。撤回只归档未被另行修改的备忘，研究者修改过的内容保留。
- 有综合任务才用 `PaperRAG/7`，兼容早期格式。无此目标的普通任务保持 `PaperRAG/6`。备份保留模型原建议、人工决定及关联历史，恢复不继承授权。支持对综合建议及其证据编号做离线校验。
- [实测报告](evaluation/REPORT.md)分别说明 24 次受控调用、回放、4 条直接 MCP 联调样本和局限。复现步骤见报告末节。常规测试不启动真实模型。[自动化](../../tests/test_qualitative_insights.py) · [界面](../../tests/browser_insights_e2e.py) · [冻结记录复算](../../tests/test_qualitative_panel.py)

## 第四阶段实施记录 · 2026 年 12 月 20 日

- [专用 MCP](../../src/paper_rag/qualitative_mcp.py) 是独立的本机标准输入输出进程，只访问指定端口的回环服务，不打开研究库。工作台的[授权控制](../../src/paper_rag/qualitative/analysis.py)只在内存中保管一次性连接码和会话。旧工作台授权不会迁移到新进程。不得给分析工具附加审批或管理接口。
- [范围与原句核验](../../src/paper_rag/qualitative/analysis_scope.py) 以摘录或当前一手资料项目的文字正文为范围。冻结材料版本、坐标、纳入项、规则及分组关系。一般每片不超过 2400 个字符，每批最多 8 片、合计约 4800 字。已核验的影印页引文保持完整。长段按片提交、按原段统计。只取用户授权的额外上下文，全文任务未采纳前不创建研究摘录。
- [批次核收和人工判断](../../src/paper_rag/qualitative/analysis_ledger.py) 分开记录交付、核收、候选与历次研究者决定。以任务和批次唯一性、请求编号与内容一致性去重。助手不得修改原件、创建正式赋码或批准自己的候选。采纳在同一事务中重新核对原话、复用或创建摘录并写入授权范围内的项目码本。人工改选的目标码独立校验。并发回交不会冲掉无关候选的审批。撤销时核对原赋码是否已另行修改。
- 有任务时完整和轻量备份采用 `PaperRAG/6`，兼容读入既有格式。检查授权轮次、回执和人工历史，恢复后没有活跃会话。备份含研究者选择的原句、建议与任务记录，未加密。手动删除摘录时仍会保留助手曾回交的引文，彻底清理要同步删除相应任务。解除挂载或删除项目时按项目清除。
- [接入说明](../../USAGE.md#ai-辅助分析) · [协议与边界](AGENTS_AND_EVALUATION.md) · [端到端测试](../../tests/browser_analysis_e2e.py)。本阶段仅建立可信交付、覆盖与决策流程，不据此评定模型编码质量。

## 第三阶段实施记录 · 2026 年 12 月 20 日

- [事件与解释](../../src/paper_rag/qualitative/process.py) 使用独立的项目记录和修订历史。以原句编号和已核验版本关联证据，删除原句解除当前链接，判断和历史编号保留。年、年月、日和区间只在内部用于排序、重叠与分歧校验，显示和导出保持原精度。前置关系禁止成环，时间顺序不自动变成因果解释。
- [成果与快照](../../src/paper_rag/qualitative/findings.py) 复用矩阵选择、证据来源和项目变更序列。模型与通用 MCP 未增加读取范围。先在本机生成预览，再依同一条件重新核对来源、分组和版本。已撤稿、失效依据和依赖旧版事件的判断不直接进入新输出。已有快照复算不一致时只显示对照，重新预览后可另存。
- 快照保留当时选定的研究者文字、条件、计数、版本和出处编号，不另存引文全文。研究者自行录入的原话、案例名称和参与者仍可能敏感。按版本独立保存完整及轻量备份，有事件、解释或快照时写 `PaperRAG/5`，旧源码不能读取。没有新增记录时维持原有格式选择。恢复时校验版本连续性、关系、引用编号和快照完整性。
- [三种导出](../../src/paper_rag/qualitative/export.py) 共用一份已核对的分析记录。Word 和 Markdown 分组输出宽矩阵，口径列、原句出处及排除项可回查。CSV 使用带字节顺序标记的 UTF-8 编码、字段引号和公式防护。三种文件默认不含引文全文或私人备忘。用户主动选择事件、解释时会带上手写的判断和标题，案例代号不构成完整脱敏。
- [专项测试](../../tests/test_qualitative_findings.py) · [浏览器下载回归](../../tests/browser_findings_e2e.py) · [原生 WebKit 下载回归](../../tests/test_macos_qualitative.py) · [操作说明](../../USAGE.md#质性分析工作台)

## 第二阶段实施记录 · 2026 年 12 月 20 日

- [案例与研究备忘](../../src/paper_rag/qualitative/research.py) 沿用项目、资料库及变更序列。案例有类型、观察期、属性及对应时间和依据。关联限定在当前项目中已明确选择的摘录，不自动给今后新材料归类。私人备忘、案例与摘录相互回查。修订保存旧版。删除原句后，历史中的编号只能提示缺失，不会复活原话。
- [证据矩阵](../../src/paper_rag/qualitative/comparison.py) 先按条件筛案例，再按资料分组核验选区、版本和影印页。只按当前有效赋码算数。父子码和跨案例共用的材料通过摘录编号、来源编号、摘录与码的组合分别去重。论点用途只筛选，不增加赋码。当前交集指同一条摘录。点开格子可核对未计入项，条件和统计口径互相独立。
- 格内概括保存其条件、所属案例、编码和依据集合。保存时服务端重算并比对，禁止旧窗口将解释绑定到变化后的材料。原件在工作台外变化后，打开矩阵、重新核对、查看具体原句或保存时才检查，没有常驻扫描任务。
- 有案例或研究备忘才使用 `PaperRAG/4`。只有码本仍写 `PaperRAG/3`。只有研究证据继续写 `PaperRAG/2`。读入旧包后新增表为空，完整和轻量恢复都在切换前核对版本及关联。与 v2.2.x 整合前再次核对格式号、表清单和删除语义。
- 本机保存属性依据和研究备忘、核对关系以及计算矩阵。后续可由助手提出新的比较维度、反例和解释，但不能推断身份后自动并案，也不能直接写入研究者已确认的概括。当前既有 MCP、写作预览和模型请求不自动加入这些记录。
- [后端回归](../../tests/test_qualitative_comparison.py) · [浏览器回归](../../tests/browser_comparison_e2e.py) · [原生 WebKit](../../tests/test_macos_qualitative.py) · [操作说明](../../USAGE.md#质性分析工作台)

## 第一阶段实施记录 · 2026 年 12 月 20 日

- 本分支已在 [qualitative](../../src/paper_rag/qualitative/__init__.py) 建立项目码本、版本快照、当前赋码和操作历史。由 [Book](../../src/paper_rag/qualitative/codes.py) 维护树、同层名称唯一性、规则版本和合并撤销。当前以单研究者手工工作稿为范围。暂定与正式是码的状态，逐句复核是关系的状态。案例、独立轮次、多人身份、模型回执和分析快照尚未接入。
- [服务入口](../../src/paper_rag/qualitative/service.py) 复用受保护的 `/api/evidence/qa/`，以相同的项目、库标识和变更序列核对请求。选区和赋码写入同一事务。复用来源解析与证据编号。清洗工作台提供选区位置时，核对整段一致后才采用重复词偏移。列表按 50 条分页，打开或输出时核实原件。原句数按摘录标识去重，资料数按证据来源标识去重。记录数含待复核历史，不作为可引文数。
- 有码本时两类备份写 `PaperRAG/3`，无码时保留 `PaperRAG/2`。可还原前两版格式。合并前检查 v2.2.x 的表与格式号变更、项目身份、脱敏映射、导出授权及旧包恢复。禁止在日常库中做迁移实验。
- 本机代码和手工判断即可解决定位、层级、计数和历史保护。助手擅长提出另一种读法，后续通过独立任务授权和专用回执接入。当前未新增模型请求或 MCP 可读字段。[测试](../../tests/test_qualitative.py) · [浏览器](../../tests/browser_qualitative_e2e.py) · [原生 WebKit](../../tests/test_macos_qualitative.py) · [开发日志](../CHANGELOG_2026-12-20_v2.3.0.md)

以下为开发前的调研基线和分期设想。已实施部分以上述记录为准。未在个人知识库执行建表或迁移。

## 一、GitHub 等平台的实现路径

下列代码链接固定到本轮查阅的提交。只阅读和比较实现，没有执行第三方仓库的安装程序、复制源码或引入依赖。论文描述的实验与仓库当前提交可能有版本差异。

| 仓库及已核对位置 | 具体实现 | PaperRAG 如何取舍 |
|---|---|---|
| Taguette · [选区与多标签](https://github.com/remram44/taguette/blob/0ead4901a78d5ad9716d2c1fa646da5b73d2341a/taguette/database/models.py#L592-L606)、[合并](https://github.com/remram44/taguette/blob/0ead4901a78d5ad9716d2c1fa646da5b73d2341a/taguette/web/api.py#L403-L445) | 高亮记录保存文档、起止位置、片段，以关联表挂多个标签。合并先核对两者归属，消除目标已有的关联，再迁移剩余关联。 | 复用现有摘录编号，不复制原句。预览合并后同时有码 A、B 的摘录数量，保留原决策和可撤回的变更记录。 |
| QualCoder · [选区写库](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/src/qualcoder/code_text.py#L5322-L5359)、[案例关联](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/src/qualcoder/case_file_manager.py#L211-L229)、[模型可见的码范围](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/src/qualcoder/ai_search_dialog.py#L752-L773) | 把局部选区换算为全文位置，保存选中文字、人员与备忘。案例可关联文本范围。模型输入可按树选择，备忘为可选项。 | 浏览器高亮跨节点时先还原同一个正文块的偏移。焦点小组按发言段指定案例。只向模型交付获准的码定义，私人备忘默认关闭。 |
| CATMA · [标签实例](https://github.com/forTEXT/catma/blob/35593cf7b2379d46e2986f3c5e9e78aba61b211a/src/main/java/de/catma/tag/TagInstance.java#L40-L47) | 实例有自己的编号、标签定义编号、属性、作者和时间。 | 赋码有独立身份，某次人工解释不能写回全局码定义。 |
| RQDA · [整份文件与案例关联](https://github.com/cran/RQDA/blob/0eb1bf2fb023b4a9ef66255c06d0f513df88ee83/R/CaseFun.R#L43-L68) | 多文件加入案例时检查已有关系，保存起止范围。 | 整稿归属可作为录入建议，跨村访谈和多人访谈允许逐段指定。先给归属影响预览。 |
| Hypothesis · [多种选择器重新定位](https://github.com/hypothesis/client/blob/1c9d82c8beed244d42cb2f685ae17fdf4824ad70/src/annotator/anchoring/html.ts#L36-L111) | 位置与文字引文联合使用，取得范围后再比对原句。 | 保持 PaperRAG 更严格的版本校验。重切同一文件可尝试唯一重定位，版本变化或多处匹配需要人工处理。 |
| Label Studio · [预测转换为标注](https://github.com/HumanSignal/label-studio/blob/a773baa200e38cd2cb1b6e0e95ffc6dd50fd2067/label_studio/data_manager/actions/predictions_to_annotations.py#L15-L53) | 可按模型版本选预测，写入标注时记录来源预测。 | 在提议和人工决定之间保留父记录。人工修订另存，禁止按批次“完成”自动落正式码。 |
| LLooM · [提取片段](https://github.com/michelle123lam/lloom/blob/8252533ab6018bea89c1e33e31c0f8fb6a07a707/text_lloom/src/text_lloom/concept_induction.py#L129-L144)、[归纳](https://github.com/michelle123lam/lloom/blob/8252533ab6018bea89c1e33e31c0f8fb6a07a707/text_lloom/src/text_lloom/concept_induction.py#L303-L321)、[逐项分数与高亮](https://github.com/michelle123lam/lloom/blob/8252533ab6018bea89c1e33e31c0f8fb6a07a707/text_lloom/src/text_lloom/concept_induction.py#L664-L697)、[概念筛选](https://github.com/michelle123lam/lloom/blob/8252533ab6018bea89c1e33e31c0f8fb6a07a707/text_lloom/src/text_lloom/concept_induction.py#L799-L827) | 分步抽取、聚合和打分，保留材料编号、概念提示和依据。其 refine 函数可按覆盖比例去掉很常见或极少见概念。 | Agent 提出命名、边界与合并候选。抽取、摘要和高亮都不替代原件。禁止自动淘汰低频反例，不假定所有运行都会调用 refine。 |
| AICoE · [按访谈缓存阶段结果](https://github.com/retkowski/aicoe/blob/7079f5c79c5bebca81bbb04adf320271c749aad6/aicoe/pipeline.py#L205-L226)、[整合结果解析](https://github.com/retkowski/aicoe/blob/7079f5c79c5bebca81bbb04adf320271c749aad6/aicoe/stages/code_consolidation.py#L78-L100) | 读取已有输出可跳过重跑。约定输出结构后提取码名。 | 使用任务清单、输入版本、码本版次和有效回执核对完成度。只看文件存在或输出标签完整会错用旧例。 |
| TACIT · [一致性分析](https://github.com/NYCU-FUN-TECH-LAB/TACIT/blob/3788f91de2bebffb09faef089574a630498d1485/src/bench_agreement.py#L70-L98) | 对齐参照和模型使用的分析单元，比较两侧有无编码。 | 单列未回交、明确无适用码和人类认为漏码的三种情况。对外报告每个码的分母，不只报汇总。 |
| Borchers 等的实验仓库 · [同单元配对](https://github.com/conradborchers/llm-ta-consensus/blob/9062c8aebb2a6272ff21d8a3eab0cdab82237dd3/analytics.R#L27-L63) | 对照单 Agent 与讨论结果是否和人工判断一致，识别由对转错、由错转对。 | 采用配对变化表，另报两边都错、都漏、弃判。按访谈或案例做重抽样，避免同一份访谈的许多段被视为独立样本。 |
| REFI-QDA TypeScript 实现 · [导出前检查](https://github.com/sky-loom/refi-qda/blob/4e2f3b955dc4896d8e6efa38ae13d59c44409f65/src/export/validators.ts#L17-L76)。另见 QualCoder 的[换行回归](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/tests/test_refi_qualcoder_line_endings.py#L136-L158) | 对象标识、来源和引用分别检查。不同工具处理 BOM、CRLF 和行首空白的方式会改变选区。 | 导入先检查再预览，保留原字符和偏移映射。往返时必须核对选中文字，不能只检查压缩包和模式是否有效。 |
| LangGraph · [暂停与恢复](https://github.com/langchain-ai/langgraph/blob/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/libs/langgraph/langgraph/types.py#L976-L1006) | 恢复可能从节点开头重新运行，节点内的副作用会再执行。 | 本机事务保存回执，重复提交幂等。无需为此引入完整编排框架。 |
| Codex TypeScript SDK · [输出模式与线程事件](https://github.com/openai/codex/blob/da12e6345b41db623b20b8b1256df4de1f6aa61c/sdk/typescript/src/thread.ts#L66-L111) | 有输出结构、线程标识和完成事件。 | 客户端事件用于进度和用量。真正确认完成由本地逐段核收决定，不依赖客户端的长会话。 |
| Claude Agent SDK · [工具配置示例](https://github.com/anthropics/claude-agent-sdk-python/blob/a1ee24436e8d3e16ef8ae070d48df18142621372/examples/mcp_calculator.py#L143-L169) | 通过 MCP 服务和允许的工具列表组织可调用能力。 | 预先允许调用与阻止其他能力要分开设计。由服务端限制项目、字段、范围和用途，同步收紧客户端其他工具。 |
| MCP Python SDK · [结构化结果契约](https://github.com/modelcontextprotocol/python-sdk/blob/cd8cbdc11b0e4cde4e893850a42bc91c776c012b/docs/servers/structured-output.md#L7-L52) | 区分可读消息与结构化返回值。 | 按 PaperRAG 实际锁定的 SDK 能力做兼容检测，文本和结构化两种返回都必须同样最小化。 |

**复用边界。** 已核对 [Taguette 项目元数据](https://github.com/remram44/taguette/blob/0ead4901a78d5ad9716d2c1fa646da5b73d2341a/pyproject.toml#L1-L9)、[LLooM 许可](https://github.com/michelle123lam/lloom/blob/8252533ab6018bea89c1e33e31c0f8fb6a07a707/LICENSE#L1-L10)、[RQDA 元数据](https://github.com/cran/RQDA/blob/0eb1bf2fb023b4a9ef66255c06d0f513df88ee83/DESCRIPTION#L12-L16)、[QualCoder 文件头](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/src/qualcoder/code_text.py#L4-L15)、[CATMA 文件头](https://github.com/forTEXT/catma/blob/35593cf7b2379d46e2986f3c5e9e78aba61b211a/src/main/java/de/catma/tag/TagInstance.java#L2-L15)、[AICoE 许可](https://github.com/retkowski/aicoe/blob/7079f5c79c5bebca81bbb04adf320271c749aad6/LICENSE#L1-L8)、[TACIT 许可](https://github.com/NYCU-FUN-TECH-LAB/TACIT/blob/3788f91de2bebffb09faef089574a630498d1485/LICENSE.txt#L1-L8)和[交换库许可](https://github.com/sky-loom/refi-qda/blob/4e2f3b955dc4896d8e6efa38ae13d59c44409f65/LICENSE#L1-L8)。许可条款不同，表中按思想独立实现。若以后引入实际依赖，再锁定版本核对分发与署名要求。未把技术调研等同于许可审查。

## 二、基于 76cf73b 的 PaperRAG 现状

| 现有路径 | 可以沿用 | 具体缺口 |
|---|---|---|
| [evidence_store.py](../../src/paper_rag/evidence_store.py) 的 SCHEMA、Records.save、topic、use | 项目空间、代次、序列号、来源、原句、主题词、问题和论点、用途及冲突。save 对同一版本同一选区返回原记录。 | themes_json 是平面主题，topics 是问题及一层论点。二者都不适合直接充当带定义和历史的层级码本。复用旧摘录时仍须显式添加新赋码。 |
| [evidence_resolver.py](../../src/paper_rag/evidence_resolver.py) 的 Source.selection、proof、resolve 及 Resolver.verify | 同一连续正文块、Unicode 码点、版本、选区与上下文、确认稿发言段、已核扫描原句。 | 同一处跨版本要逐项复核。不能将索引行号、模型复述或浏览器 DOM 片段直接存成永久位置。未核扫描件可留为研究线索，正式输出另行受限。 |
| [evidence_routes.py](../../src/paper_rag/evidence_routes.py) 的 prepare/save、writing、bridge 与 [evidence_output.py](../../src/paper_rag/evidence_output.py) | 服务端签发选区凭据，核对后才写入。输出前再次核实，私人理由按需包含。 | 分析预览还要绑定码本、案例和筛选口径，补入计数明细和失效提示。不能把全部编码和备忘自动附进现有证据连接。 |
| [evidence_mcp.py](../../src/paper_rag/evidence_mcp.py)、[review_mcp.py](../../src/paper_rag/review_mcp.py)、[review_jobs.py](../../src/paper_rag/review_jobs.py) | 证据只读连接、授权范围、任务领取、分批、交回校验和停止。 | 新增专用质性分析服务。旧证据权限不赋予写提议的权限，清洗领取码也不允许访问质性任务。 |
| [review_eval/service.py](../../src/paper_rag/review_eval/service.py)、[judge.py](../../src/paper_rag/review_eval/judge.py)、[transport.py](../../src/paper_rag/review_eval/transport.py) | 主评、复核、隔离输入、逐批校验、停止与模型用量。当前 Antigravity 盲评明确禁用工具及 MCP。 | 复用任务观念与测试习惯。清洗只判原话有无改坏，质性编码容许多解。不能为质性功能放宽既有盲评权限。 |
| [backup.py](../../src/paper_rag/backup.py)、[studio_db.py](../../src/paper_rag/studio_db.py)、[web_server.py](../../src/paper_rag/web_server.py) | v1/v2 白名单、隔离还原、挂载保护、工作台切库门禁。 | 这是与 v2.2.x 的合并敏感区。评测记录的迁移规则须以整合时的清单为准，不能默认侧栏评测表已经包含在备份内。 |

**代码组织建议。** 先在独立目录开发 `qualitative/` 下的 store、matrix、events、output、tasks、adapters 和测试，前端独立 `qualitative.js/.css`。准备集成时再统一接入服务端路由、侧栏、备份、打包白名单和双平台测试。保留原有通用 MCP、清洗 MCP 及只读证据 MCP 的行为。先比较共同祖先以后的实际改动，再逐项整合共享文件。

## 三、存储模型建议

### 一条原句，三类关系

- **出处**回答“说了什么，从哪里来”。保存沿用 `evidence_items` 的原始位置。已保存的相同选区再标第二个码，共用一个 item。不同来源说出相同文字，保留不同 item。部分重叠的两个选区不自动合并。
- **赋码**回答“这段体现什么”。码定义决定适用范围。研究者可以把同一句赋给多个码，可以拒绝、撤销，或者留下“还需对照”的判断。
- **用途**回答“它怎样影响某个论点”。沿用 `evidence_uses`。一处原话在不同论点下可以分别构成支持和反例。用途变动不应改变编码数量。

所有业务表以 `space_id` 为边界，主键和外键都带空间。每个工作区用独立的逻辑编号和修订序列。新表名为建议，先冻结行为和唯一性，再决定物理拆分。

| 记录组 | 最小持久字段和约束 |
|---|---|
| `qa_codes / qa_code_revisions` | 稳定编号、父码、名称、定义、纳入与排除条件、示例、状态、修订人、时间。树防环，同层同名提示。改定义生成新版，受影响的赋码标为待复核。仅改显示名不修改既有判断。 |
| `qa_assignments / qa_actions` | 摘录编号、码编号及定义版、研究者、轮次、状态、依据、来源建议号。工作稿同一句同一码同轮同人唯一。独立轮次各自保存，正式视图只取当前已采纳关系。操作记录追加，撤销写补偿记录。 |
| `qa_cases / qa_attributes / qa_case_links` | 案例类型、代号、单位层次、属性值、有效时段、依据。整份材料可指定默认归属，展开成经确认的摘录关联。多人、多案例同段允许多个归属。区分直接经历、被提及、对照材料。 |
| `qa_memos / qa_memo_links` | 分析、方法、反思、格内概括等类型，正文、版本、作者、可见性。可连接多个摘录或案例。格内概括绑定筛选条件与依据集合，依据变化提示重看。 |
| `qa_events / qa_event_claims` | 独立事件号、时间起止、精度与原始说法、主体、地点、出处和研究者判断。多条陈述指向同一事件。不同日期并列，不擅自取平均。可另存事件间“先于、促成、存在争议”的待核主张。 |
| `qa_views / qa_snapshots` | 比较问题、纳入范围、码树和案例版本、计数口径、过滤、生成日期、排除数、贡献明细或可重建的关系版本。复跑时显示与旧快照的差异。 |
| `qa_runs / qa_units / qa_receipts / qa_proposals / qa_decisions` | 锁定任务、单元及范围、阶段、送达与回交、短理由和证据、版本、人工决定。助手不能写正式关系。授权凭据另存于短时会话，不写入持久研究记录。 |

**移动和删除。** 资料在项目内改名或移动沿用现有来源身份，赋码不跟路径字符串走。外部替换、失联、撤稿、扫描核验撤销等触发重新核查。旧原句在研究者本机有明确的历史标识，失效时禁止继续作为正式引文输出。删除摘录前预览赋码、用途、案例、事件、备忘和快照影响。只删一个码或关联不能删除摘录。彻底移除项目须清理关联记录、辅助缓存和历史正文，不能因保留操作记录而暗中保留敏感文字。只读挂载的原目录不写入、不改名、不删除。

**合并和拆分。** 合并前列出独有、交集和待核数量，保留旧编号别名、码本版本和原始理由。撤销后还原原关联集。拆分先建候选子码与逐句待分配队列，未决项不自动转入两个子码。改动期间的旧 AI 回执不能直接套用新码本。

## 四、矩阵、时间和组合查询

1. **固定研究范围。** 一次一个项目。案例类型、观察期、问题、来源版本、筛选、是否包含子码均显式保存。跨案例在项目内实施。跨项目联邦比较需要新的逐项目授权、代号对照和防泄露方案。首轮不提供无条件跨库拼接。
2. **先取有效关系。** 递归取父码与子码集合，按当前已确认关系筛选。按用途筛选时用 `EXISTS`。先对 `(案例, 摘录, 编码)` 去重，再聚合，禁止把用途、事件和案例联表后的行数直接显示为证据数。反例和限定是论点维度，未判不得默认为支持。
3. **读数与查证同源。** 默认每格的数是 `COUNT(DISTINCT item_id)`。可切换唯一资料数、已确认的赋码次数、有无及人工概括。点击数字使用同一筛选快照和相同的去重键。多案例共用政策可以在每格计一次，全局去重只算一条。总数单独算，不能逐格相加。来源数按原材料身份归并，不将 OCR、原始稿和确认稿作为独立资料。原稿与确认稿有对应关系时，默认每一来源选一个分析版本，显式对照两版时分列。
4. **区分研究记录与正式可引用集合。** 已确认编码的历史数、待核出处数和可引用数分开。列表先显示本机记录及上次核查时间。未重验不得宣称仍可引用。按需核验时同一来源一轮只读取一次。展示已核、未完成和失效项。导出、MCP 和正式快照在生成前重新走 Resolver 和版本检查。旧预览有变动就退回重审。
5. **定义交集。** 多码并列时可选同一摘录、同一发言段、同一文档、同一案例或选区重叠。重叠要求同版同一文本坐标，`max(start) < min(stop)`。相邻不算重叠。双向配对规范化后按对去重，输出标明“对”与“条”的区别。排除条件必须明确是排除某段还是整个案例。
6. **不把时间顺序偷换成因果。** 原话“去年雨季”保留原文和推定依据，可标“年份未定”。按区间显示交叠，未知单列。访谈采集日、录音秒数、网页快照采集日都不自动作为事件日期。竞争解释分别关联支持、反例和仍需查证的档案。

### 在隔离库复核上述设计

从本工作树根目录，用已按项目锁文件装好依赖的独立 Python 执行。脚本只生成合成文件和临时 SQLite 库。浏览器样例另见 [demo.html](demo.html)。

~~~sh
.venv/bin/python docs/qualitative_v23/lab/verify_design.py
~~~

| 探针 | 实际观察 | 能证明到哪里 |
|---|---|---|
| 同句多码、多论点 | A 村两条原句来自一份文件。第一句两码两用途，第二句一码。直接联表得 5 行，按定义为 **3 次赋码、2 条摘录、1 份资料**。B 村待审不计，批准后由 1 条变 2 条。 | 使用现有工作台的真实保存和用途接口，编码与案例表是实验表。 |
| 两个项目、重启、重建、原件变更 | 相同选区重复保存返回同一编号。另一项目查详情被拒，跨项目赋码外键拦截。重开引擎并强制重建，4 条都有效。只替换 B 村文件一处，两条 B 村摘录均待核，A 村两条仍有效，旧复制被拒。 | 验证现有原件级失效边界。未测试所有 PDF、OCR 或匿名化版本组合。 |
| 停止后换助手 | 首个模拟领取者领取 4 条，仅有效回交 2 条。关闭连接重开后第二个只领剩余 2 条。重复回执不增计，五种冲突或无效批次拒收，最终 4 条有回执、0 条自动批准。 | 小型模拟账本，仅证明控制条件可实现。没有调用真实 API 或 Agent。 |
| 资源开销 | 本机 SQLite 3.54.1 内存库，100 案例、24 个子码、1 万条、3 万次赋码。一次父码统计 100 行，首次 23.7 ms，随后 30 次中位数 23.6 ms、P95 25.2 ms。 | 一次合成聚合，无原件核验、磁盘、网络、界面和跨平台开销。不能视为正式工作台响应时间。 |

实验在审批前保留一条仅有待审建议的摘录。没有命中只能说明当前范围内缺少已确认编码。未访及、已查未见、明确否认和不适用必须由不同事实支撑。

### 服务端接入草案

- 浏览器通过新的 `/api/qualitative/` 路由调用。沿用工作库标识、空间、项目代次、记录版本和本机请求来源检查。在切库门禁、项目删除、移动和撤销核验的互斥范围内登记新增操作。长模型请求在事务外执行，回交与批准前再核范围和版本。
- `prepare` 复用现有原句准备流程。`assign` 接受已有摘录编号或短时选区凭据、码编号及定义版。需要先建摘录时共用一个写事务，失败全部回滚，重复请求返回原结果。不得先调用会自行提交的两条 HTTP 写接口。
- `codes/preview` 与 `codes/commit` 分开处理改定义、移动、合并和拆分。`matrix` 返回口径、过滤、已核与待核数和快照号。`cell` 仅接受同快照的格子和分页游标，关系已经改变时提示“这组材料有新变化，刷新后再比较”。
- `events` 支持时间范围和来源冲突。`output/preview` 与 `output/render` 共用一套检查。后台任务只通过专用连接进入，外部客户端不能直接调用研究者的批准、删除或导出入口。
- 新增分析关系时，不将其自动并入旧的自动摘要、缺口诊断、检索索引、清洗评测或通用 MCP。界面切项目时取消旧请求、清空上个项目详情与悬停预览，再装入新空间。

## 五、迁移、导出与性能预算

- 新增分析数据后建议另设备份格式版次。基线当前写 `PaperRAG/2`，整合时确认 v2.2.x 最终占用的格式号。保留旧版白名单和字段映射，先在隔离目录试还原，旧包导入后新增表为空。新包缺少必要表、跨项目引用、断链或父子环均拒绝切库。迁移后的授权全部失效，外部目录重新绑定。
- 完整和轻量备份都应保留已确认研究成果与出处、码本历史、备忘、案例、冲突、人工选择和可恢复的任务进度。临时令牌、客户端日志、模型密钥与匿名身份对照不放入通用导出。原始模型响应默认不长期保留，审计保存最少的结构化理由、目标编号、模型信息与检查结果。额外原始回放单独预览并导出。轻量包仍可能包含敏感原话。
- 本机 DOCX、Markdown 可选按案例、码或论点编排。CSV 另列口径、行列范围、去重键、待核数与覆盖情况，文本字段防表格公式误执行。研究者先预览明确是否包含原话、案例标识、备注。跨工具先验证 QDC 码本，再验证 QDPX 子集。XML 禁用外部实体，解包按白名单、路径和大小校验。用中文、扩展汉字、组合字符、CRLF、重复选文及跨页材料验证往返。无法无损表达的内容列出损失清单，不自动略去。
- 性能建议门槛为普通本机预热后 30 次常用筛选与首屏矩阵 P95 不超过 300 ms，另测 10 万摘录、30 万赋码的内存峰值、冷启动、迁移与回退。超过阈值先做索引、范围分页、失效缓存和可取消后台核验。初次启动无需加载模型，复杂图按需构建。这些数值是建议的验收目标。
