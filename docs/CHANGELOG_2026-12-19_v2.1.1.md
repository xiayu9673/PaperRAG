# 个人rag知识库 v2.1.1 · Windows 原生桌面窗口

2026 年 12 月 19 日 · [下载 v2.1.1](https://github.com/xiayu9673/PaperRAG/releases/tag/v2.1.1) · [安装与升级](../安装与体验指南.md) · [使用指南](../USAGE.md) · [上一版](CHANGELOG_2026-12-19_v2.1.0.md)

## 一、新功能与核心能力升级

- **Windows 原生窗口**　Windows 10 / 11 安装时优先使用 WebView2。桌面和开始菜单快捷方式指向同一应用，使用 PaperRAG 图标。再次启动同一安装目录的程序会唤回现有窗口。
- **保留浏览器兼容模式**　缺少运行库、编译组件不可用、Windows 窗口组件未通过校验或构建失败时，改用 Edge 或 Chrome。要固定使用兼容模式，请关闭工作台，在安装目录运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -CompatBrowser`。再次运行 `双击安装_Windows.bat` 会重新检测原生窗口，两种方式使用同一份配置和知识库。
- **查看与保存**　从工作台打开网页快照时，单独显示采集时的静态页面。请回主窗口下载存档。导出文稿时可在系统保存框选择位置，取消后可重新导出。

## 二、界面与交互精简

- 安装向导会说明生效的窗口方式。原生窗口遇到连接问题可点「重新连接」或「关闭窗口」。如果原生组件初始化失败，且兼容启动器可用，还可点「用浏览器打开」。
- 重新载入前请保存正在编辑的内容。原生窗口支持 Ctrl+R 和 F5。关闭窗口不会删除已保存资料，也不会卸载后台。
- Chrome 和 Edge 插件继续独立加载。知网、万方、维普和 Google Scholar 仍支持每批最多 20 篇，采集流程不变。

## 三、稳定性与问题修复

- 启动时核对本机服务和配置文件，防止误入其他安装目录的知识库。原生预览窗口限制二次导航、子框架、脚本和下载。
- 修复 Windows 导出命名遇到冒号时丢失前半段名称的问题，处理非法字符及保留设备名。更新时遇到无法替换的旧程序会改用兼容模式。
- 安装时按需下载指定版本的微软 WebView2 组件，核对下载包及提取文件。Full 内置检索模型，首次安装仍可能需要联网。压缩包不附带本机生成的启动器、用户资料、配置或浏览器数据。

## 四、快速验收清单

1. 在隔离的 Windows 环境中编译桌面程序，检查快捷方式、图标、单实例、错误配置、预览隔离、取消与实际保存，以及兼容模式切换。个人电脑上的任务栏固定、重登和不同显示缩放请按 [Windows 验收指南](WINDOWS_TEST_GUIDE.md) 复验。
2. macOS、Windows 运行离线回归、六组浏览器流程和安装包检查。上版 SRT、VTT、转写 JSON、打点校准、定位影印页、Claude Code、DeepSeek Harness 与通用 MCP 的 `edition="confirmed"` 继续保留。
3. 复验「通知中心」、全文检索和「复制原文及出处」。AI 缺口诊断保留全面诊断与快速诊断，默认附上已有 AI 摘要，手写备注需主动选择。
4. 核对工作台启动提示、采集插件说明、README、使用和安装指南、四种安装包上手说明和发布页。[双平台测试记录](https://github.com/xiayu9673/PaperRAG/actions/workflows/ci.yml)

### Windows 专项与双平台结果

- 本次在已发布的 v2.1.0 基础上整合 Windows WebView2 分支。首轮 Windows 自检发现冒号导致导出名称被截断，已修复并增加保留名和非法字符用例。快照限制首次存档加载，阻止额外页面、子框架及脚本。保存测试改为真实按钮点击与系统文件名输入，核对指定路径及字节内容。
- [最终提交 0733166](https://github.com/xiayu9673/PaperRAG/commit/07331660a8c9c2085920e32834994fde307b7ce1) 通过[联合回归](https://github.com/xiayu9673/PaperRAG/actions/runs/50501586284)。[Windows](https://github.com/xiayu9673/PaperRAG/actions/runs/50501586284/job/155825928492) 387 项通过、跳过 3 项 macOS 专属测试。[macOS](https://github.com/xiayu9673/PaperRAG/actions/runs/50501586284/job/155825928666) 390 项通过、跳过 1 项 Windows 专属测试，另通过 16 项无 Node 前端测试。两端均完成六组 Chromium 场景与安装包检查。
- Windows Server 2025 托管桌面检测到 WebView2 158.0.4370.61。系统编译器和实际运行库启动了原生窗口。核对桌面和开始菜单快捷方式、应用标识和图标、重复启动恢复、预览隔离、保存框取消及中文目录写入，验证错库拒绝、正常浏览器启动、从原生切回浏览器与配置保留。解压 Lite 包执行两种模式预检、首次初始化和再次初始化。未在个人 Windows 10 / 11 电脑手工固定任务栏、注销重登或检查多屏缩放。
- [合并后的主分支回归](https://github.com/xiayu9673/PaperRAG/actions/runs/50502341007) 再次通过，Windows 桌面专项与六组 Chromium 流程正常。
- 本机 macOS 运行 390 项通过、1 项 Windows 专属测试跳过，六组 Edge 流程通过。备份配置、四个数据库、桌面程序和相关文件后更新并重启，核对已保存的资料、校对记录、词表、标注、任务及索引保持一致。使用合成数据，不调用外部付费模型。
- 2026 年 12 月 19 日 23 时 05 分，[正式构建](https://github.com/xiayu9673/PaperRAG/actions/runs/50502341048) 发布 macOS 与 Windows 的 Full 和 Lite 四个包。GitHub 标记为最新版，main、标签与验收提交一致。两个 Lite 包完整下载并检查 SHA-256、程序与文案。Full 包在发布任务中完整校验，另从公开下载入口核对远程压缩目录、通用文件校验值和两个模型。Windows 包包含原生窗口构建源码，不附带个人电脑上生成的启动程序、浏览器资料或知识库。
- 核对 GitHub 仓库简介，原有双平台和四站采集说明仍适用。工作台功能入口保持一致，安装提示、升级指南、README、使用指南、插件说明、发布页和 Windows 安装包说明已同步更新。

| 安装包 | 文件大小（字节） | GitHub 提供的 SHA-256 |
| --- | ---: | --- |
| [PaperRAG_v2.1.1_macOS_Full.zip](https://github.com/xiayu9673/PaperRAG/releases/download/v2.1.1/PaperRAG_v2.1.1_macOS_Full.zip) | 870,409,560 | `8e5d8e0287a920ec8526d16e23a35d6cfe9fc8bf3609b7a9790179d2200ec010` |
| [PaperRAG_v2.1.1_macOS_Lite.zip](https://github.com/xiayu9673/PaperRAG/releases/download/v2.1.1/PaperRAG_v2.1.1_macOS_Lite.zip) | 722,168 | `119ab78543d52953f4bb50fbc8bb3e6fb4cf218f9eb995e7d554acd0dac6760f` |
| [PaperRAG_v2.1.1_Windows_Full.zip](https://github.com/xiayu9673/PaperRAG/releases/download/v2.1.1/PaperRAG_v2.1.1_Windows_Full.zip) | 870,533,596 | `a3826e39deae077eafbe7c7c87a146912c4550427779de9901924a21421270ca` |
| [PaperRAG_v2.1.1_Windows_Lite.zip](https://github.com/xiayu9673/PaperRAG/releases/download/v2.1.1/PaperRAG_v2.1.1_Windows_Lite.zip) | 741,234 | `72cabe4df1498ccddacf00f0226bdfd240c9fe347e13a3fab57a9ac2414795cc` |

## 五、待后续更新内容（Roadmap）

- 在更多 Windows 10 / 11 个人电脑上复验任务栏固定、高分屏、多用户和开机自启，继续跟踪弱网安装及本地文字识别。
- 延续 2.1 的工作计划，使用获准的脱敏样本评估助手校对质量、费用和节时，复验校园网与受限下载。评估精排提速和跨重启复用影印页识别缓存。
- 暂缓自动声纹识别、自动判定事实并改稿和自训转写模型。
