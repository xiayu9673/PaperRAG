# PaperRAG v2.3.0 第九阶段 · 交换与协作验收

2026 年 12 月 20 日　[操作指南](../../../USAGE.md#交换与协作) · [合成往返脚本](verify_exchange.py) · [实际计数](results.json) · [专项测试](../../../tests/test_qualitative_exchange.py)

## 一、交换文件的范围

按 REFI-QDA 的 [Codebook 实施说明](https://www.qdasoftware.org/codebook-implementation-files) 和 [Project 实施说明](https://www.qdasoftware.org/project-implementation-files) 开发导入和导出。结构校验使用 OpenQDA 所存的 [Codebook.xsd](https://github.com/openqda/refi-tools/blob/fc0ff927ff8aa2a9d50fa80e03a688722f7ea528/docs/schemas/codebook/v1.0/Codebook.xsd) 和 [Project.xsd](https://github.com/openqda/refi-tools/blob/fc0ff927ff8aa2a9d50fa80e03a688722f7ea528/docs/schemas/project/v1.0/Project.xsd)，均为 1.0。XSD 用于离线验收。工作台日常导入检查支持的结构、引用和位置，不请求在线验证服务。

| 对象 | 本阶段支持 | 需要留意 |
|---|---|---|
| QDC | 名称、层级、规范标识、说明、颜色和是否允许赋码 | 名称相同不能自动视为同一概念。非标准标识另配编号。分组不能直接赋码。集合不导入。 |
| 码本附加信息 | 明确选择后在说明中附带纳入与排除条件、示例和正式或暂定状态 | 其他软件可能当普通文字展示或删改。默认不带示例。未识别状态的编码按暂定处理。 |
| QDPX 来源 | 项目文件、内置 UTF-8 或带标记的 UTF-16 文本、行内文本、PDF 的内置文字表示 | 不读取外部网址和路径。PDF 图像坐标、原页面、音视频时间轴及富文本排版不随文字交换。 |
| 文本选区与赋码 | 文本位置、同句多码和有效选文。支持带连续正文的跨行选文。 | 单条最多 16000 字。原作者身份和原软件的审批历史不转入。同一选区的同一码不重复记次。 |
| 案例 | 可选案例代号或名称与选文关联。来自整份来源的案例关联只落实到已有选文。 | 导入后需核实案例关系。案例属性、原始变量、项目备忘与机制图需另存原生备份。 |
| 共享方式 | 默认仅所选原句拼接，必要时明确选择整份解析正文。 | 拼接后以交换副本中的位置为准，不能按原文页码、重叠距离或跨句间隔解释。原始文件、用户配置和录音不在交换文件内。 |

[REFI-QDA 规范 1.5 第十节](https://openqda.github.io/refi-tools/docs/standard/REFI-QDA-1-5.pdf)用 Unicode 字符位置描述文本选区。实际工具对结束位置的处理需要核验，例如 [QualCoder 的读取代码](https://github.com/ccbogel/QualCoder/blob/38bc4e9a9f02d13e36671b077d0af73e0f612ed8/src/qualcoder/refi.py#L1712-L1739)按切片读取。为此提供按码点和按 UTF-16 计数、末位计入或不计入四种设置。默认按码点计数且末位不计入。请用目标软件先做一小份往返。

## 二、实际验证

- 四个虚构村庄和一个旁证案例。导出 QDPX 到独立项目，导入后 5 个编码、4 份文本、5 个案例、12 条选文、16 次赋码。逐条对照原句与名称集合，矩阵合计仍为 12 条不同摘录、4 份资料和 16 次赋码。案例以代号交换。
- 另外把 QDC 导入空白项目并重新导出，逐层核对编码标识、父子关系、定义和可选字段。读取 OpenQDA 的 [44 个编码公开样例](https://github.com/openqda/refi-tools/blob/fc0ff927ff8aa2a9d50fa80e03a688722f7ea528/tools/python/qdc_converter/example_codebook.qdc)，转换非标准编号后重导出。四份生成文件的 XML 均通过对应 XSD 校验。
- 合成测试在扩展汉字、组合音标、混合换行及同句重复的材料里确定第二处选文。四种位置设置均验证回查。另验多行行内文本、PDF 文本表示、整份来源向选文的案例关联、错误路径、文档类型声明、缺失正文、同名冲突、旧预览拒绝和中断回滚。未扩展到不受支持的格式。
- 只有自己的往返、公开码本和规范结构通过验证。没有使用商业客户端或第三方应用执行整套互导，未获得 REFI 组织认证。QDPX 不能替代原生备份。

## 三、多人编码及跨项目比较

[浏览器验收](../../../tests/browser_exchange_e2e.py)实际下载两份不同席位的 HTML，分别在断网浏览器环境中打开。第一位只选择重复语句的第二处、下载并重新载入草稿，第二位选择整句。两页都没有 HTTP 或 HTTPS 请求。终稿交回后先看进度，再揭盲，区分相同编码的不同范围，逐项人工采纳。另以三席位、长清单、存疑答案、重复终稿、篡改绑定、码本变化、版本恢复与撤回测试保护机制。

正式结果以人工裁决为准。未揭盲时工作台不提供逐人答案。离线文件及备份没有加密，文件持有者可能检查其内容，软件不能保证组织者或编码者实际保持独立。模拟试验并未开展大规模真人双标，不能得出研究者信度、误差率或节时结论。

跨项目验收分别允许一侧查看原句、另一侧只看统计。验证代号、逐项目分母、关联同一原句时去重、明确映射、旧结果失效、撤销、超时和换库后权限清理。CSV 只列统计和维度，不包含原句。未对各项目来源做跨库身份识别。

## 四、离线复算

在开发依赖已安装的独立工作树中，把上述两个 XSD 和公开样例放入同一临时目录，文件名为 Codebook.xsd、Project.xsd、example_codebook.qdc。执行以下命令。脚本用临时合成库和本机测试客户端检查，重写同目录 results.json，不向外发送研究材料。

```sh
PYTHONPATH=src:. .venv/bin/python -B docs/qualitative_v23/interchange/verify_exchange.py dist/q23/phase9
```
