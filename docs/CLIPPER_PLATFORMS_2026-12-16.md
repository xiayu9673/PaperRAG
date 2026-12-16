# PaperRAG 浏览器文献采集适配记录

2026 年 12 月 16 日 · v1.1.0 三站适配与验证范围

## 本次范围

万方、维普与 Google Scholar 已加入本地采集。保留原有知网、PDF 标签页、网页快照和普通学术元标签页。安装方式与各站使用说明见[采集插件指南](../browser_extension/README.md)。

打开插件后，列表如有多篇文献，需先选择一篇。每次只提交当前选中的题录，切换文献后会重新填充表单。可修改作者、出处、卷、期、页码、DOI 和摘要等字段。检索片段会记录在笔记中。插件没有新增浏览器站点权限。

## 页面核对与测试边界

| 平台 | 公开页面检查 | 本机隔离测试 |
| --- | --- | --- |
| 万方 | 访问期刊详情、检索列表时，站点要求真人验证，未进入真实题录。参考[公开的页面字段映射](https://github.com/l0o0/translators_CN/blob/master/Wanfang%20Data.js)设计识别规则。 | 测试期刊、学位、会议、检索列表、PDF 与验证页。仍需在获准访问的环境复验真实页面。 |
| 维普 | 核对了[期刊目录](https://www.cqvip.com/journal/85375X/85375X/2026)、[中文期刊服务平台详情](https://qikan.cqvip.com/Qikan/Article/Detail?id=7109164886)及[新版检索列表](https://www.cqvip.com/search?k=%E7%8E%B0%E4%BB%A3%E6%B1%89%E8%AF%AD)。新版官网个别单篇链接转回首页。 | 测试新版和经典版样本、作者与机构区分、目录选篇、摘要、动态下载提示和临时签名过滤。 |
| Google Scholar | 核对了[搜索结果](https://scholar.google.com/scholar?q=Governing+the+Commons+Ostrom)、[作者主页](https://scholar.google.com/citations?user=RKN66-kAAAAJ)及单篇引用详情。 | 测试多条结果切换、无链接引用、PDF 与 HTML 区分、片段标注、作者主页、详情和入库检索。 |

浏览器端到端测试采用临时 Chromium 用户配置和模拟站点，实际加载本地扩展与工作台，使用临时知识库。未使用用户的校园账号，未验证付费文献下载、真实验证码或各校 WebVPN。

## 验收记录

- 首轮适配在本机完成。后续[双平台回归](https://github.com/xiayu9673/PaperRAG/actions/runs/49772029952)在 macOS 和 Windows Server 上分别运行了三站模拟页面、文献保存及离线快照回看。
- [浏览器端到端测试](../tests/browser_clipper_e2e.py)及[三站样本](../tests/clipper_academic_cases.py)通过。验证题录与 PDF 保存、只提交选中条目、搜索片段与完整摘要分开记录，以及原有快照保存、检索和离线回看。
- 升级工作台后，需要在使用过的每个浏览器的扩展管理页重新加载插件。请在正文页检查「已连接」，扩展商店与浏览器设置页不能采集。
