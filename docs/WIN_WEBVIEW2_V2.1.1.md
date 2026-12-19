# Windows 10/11 原生 WebView2 桌面外壳设计与验收说明（v2.1.1）

> 自 v2.1.1 起，Windows 安装时优先使用 WebView2 桌面窗口，保留 Edge 和 Chrome 兼容方式。

---

## 一、背景与目标

在 `v2.0.0` 中，Windows 通过 `launch_studio_windows.vbs` 启动 `msedge.exe --app=http://127.0.0.1:8765`。虽然能以独立无地址栏窗口打开工作台，但存在三个体验局限：

1. **任务栏图标归属浏览器**：Win11 任务栏与 Alt+Tab 仍显示 Edge/Chrome 图标，固定到任务栏后与普通浏览器窗口混在一起。
2. **无法与 macOS 原生外壳完全对齐**：缺少桌面级的单实例窗口置前、原生下载取消静默处理、`ProcessFailed` 渲染崩溃恢复页，以及快照预览窗与主工作台的独立隔离边界。
3. **重型编译链不可接受**：端用户绝不能被要求安装 Visual Studio、MSVC、.NET SDK、Rust 或 Node。

本版提供独立的 `PaperRAGDesktop.exe` 原生 WebView2 外壳，同时 保留原有 Edge/Chrome `--app=` 兼容降级路径。

---

## 二、架构选型（方案 A vs 方案 B）

| 维度 | 方案 A（选定）：`.NET Framework 4.x csc.exe` + 官方 `Microsoft.Web.WebView2` | 方案 B（弃用）：`pywebview` |
| --- | --- | --- |
| 端用户编译依赖 | **零重型依赖**：复用 Windows 10/11 系统自带 `%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe` | 需在 `pyproject.toml` / `uv.lock` 引入 `pywebview`、`pythonnet`、`clr-loader` |
| 任务栏图标与进程身份 | 独立 `PaperRAGDesktop.exe`（`/target:winexe /win32icon:AppIcon.ico`）+ `SetCurrentProcessExplicitAppUserModelID` + `.lnk` 同步写入 `System.AppUserModel.ID` | 宿主进程仍为 `pythonw.exe`，任务栏固定/任务管理器易回退到 Python 图标 |
| 启动与单实例响应 | 原生 Win32 Named Mutex + `AllowSetForegroundWindow` + `RegisterWindowMessage`，恢复已有窗口 | 需先拉起 Python + CLR bridge（~1–2 秒冷启动） |
| 快照隔离与下载可控性 | 直接调用 `CoreWebView2` 原生 API（`IsInPrivateModeEnabled=true`、`IsScriptEnabled=false`、`DownloadStarting` Deferral、`ProcessFailed`、`--no-proxy-server`） | 高层封装难以精细拦截 InPrivate 独立快照窗、MIME 校验与 `ProcessFailed` 崩溃重建 |
| 供应链安全 | 官方微软签名 NuGet 包 `Microsoft.Web.WebView2 1.0.2903.40`，**固定 `.nupkg` 与 5 个目标 DLL 的 SHA-256 校验** | 间接依赖链较深 |

---

## 三、核心安全与体验对齐矩阵（对齐 `scripts/PaperRAGDesktop.m`）

| 能力 | macOS (`scripts/PaperRAGDesktop.m`) | Windows (`scripts/PaperRAGDesktop.cs`) |
| --- | --- | --- |
| 独立图标与进程标识 | `.app` + `AppIcon.icns` + `CFBundleIdentifier` | `PaperRAGDesktop.exe` 内嵌多分辨率 `AppIcon.ico` + `SetCurrentProcessExplicitAppUserModelID` + `.lnk` `PKEY_AppUserModel_ID` |
| 单实例与置前 | `applicationShouldHandleReopen:` | `Local\PaperRAGDesktop_<hash>` Named Mutex + `AllowSetForegroundWindow` + `RegisterWindowMessage` 置前恢复 |
| 回环与代理绕过 | `curl --noproxy '*'` + `127.0.0.1:<port>` | `HttpWebRequest.Proxy = null` + `AllowAutoRedirect = false` + WebView2 `--no-proxy-server` |
| 多目录隔离校验 | 校验 `/api/health` 的 `ok`、`app == "Paper RAG Studio"`、`config_path`（解析符号链接后完全一致） | 同口径校验，并用 Win32 `GetFinalPathNameByHandle` 规范化长短路径/符号链接/目录联接后不区分大小写精确比对 |
| 冷启动与崩溃恢复 | `loadingFailedWithMessage:` + 「重新连接 / 关闭窗口」 | 暖米宣纸风格加载页与恢复页（WebView2 HTML + WinForms 双层兜底），支持 `ProcessFailed`（含 `BrowserProcessExited` 重建）与中文友好提示（原则 6、8、10） |
| 独立快照预览窗 | `SnapshotView` + `nonPersistentDataStore` + `allowsContentJavaScript = NO` + 单次放行 + 禁下载 + `text/html` 校验 | `SnapshotPreviewForm` + `IsInPrivateModeEnabled = true` + `IsScriptEnabled = false` + 单次精确 URL 放行 + 禁跳回本地 + 禁下载 + `text/html` 校验；外部 `http`/`https` 点击交系统默认浏览器 |
| 主窗外链与下载 | 外部 `http`/`https` 交 `NSWorkspace`；`NSSavePanel` 取消静默；`blob:` 完成后 `URL.revokeObjectURL` | 外部 `http`/`https` 交系统默认浏览器；`DownloadStarting` Deferral + `BeginInvoke` + 原生 `SaveFileDialog`（取消静默，失败友好中文提示）；`blob:` 自动 `URL.revokeObjectURL` |
| 安全重载 | `⌘R` 先验 `/api/health` 再调 `window.prepareStudioReload?.()` | `Ctrl+R` / `F5` 先验 `/api/health` 再调 `window.prepareStudioReload?.()` |
| 关闭释放 | 清理预览窗与启动任务，后台由 LaunchAgent 托管 | 取消启动轮询 `CancellationTokenSource`，关闭所有预览窗，解绑并释放所有 `WebView2`、图标、字体与 `Mutex`，零僵尸桌面进程 |

---

## 四、降级策略（保留旧兼容路径）

`scripts/build_windows_app.py` 默认尝试构建原生 WebView2 外壳。以下任一情形均**自动回退**到现有 `scripts/launch_studio_windows.vbs`（Edge/Chrome `--app=`），不中断安装：

1. 显式传入 `--compat-browser`（或在 `install.ps1` 传入 `-CompatBrowser`，或设置 `PAPERRAG_WIN_COMPAT_BROWSER=1`）；
2. 本机未安装 Evergreen WebView2 Runtime（注册表 `{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}` 缺失）；
3. 缺少系统 `.NET Framework 4.x` `csc.exe`；
4. 离线环境下未预先缓存 WebView2 SDK 且无法联网拉取/通过 SHA-256 校验；
5. `csc.exe` 编译失败。

构建完成后会在 `knowledge_base/.cache/win_app/desktop_mode.json` 记录本次生效模式（`native` 或 `compat`），桌面与开始菜单快捷方式及 `install.ps1` 自动启动均严格对齐该模式。

---

运行库检测参照[微软 WebView2 分发说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)。系统未安装运行库时保留浏览器模式，安装器不会强制安装 WebView2。已建成的原生窗口如遇组件初始化失败，可使用恢复面板的「用浏览器打开」。

## 五、改动文件清单

- `scripts/PaperRAGDesktop.cs`：纯 C# 5.0 原生 WebView2 桌面外壳（含无头 `--self-test` 合约测试入口）。
- `scripts/build_windows_app.py`：WebView2 Runtime 与 `csc.exe` 检测、SHA-256 固定校验的 NuGet SDK 缓存提取、原生编译、`.lnk` `AppUserModelID` 写入与自动降级逻辑。
- `install.ps1`：新增 WebView2 Runtime 与原生外壳状态检测、`-CheckOnly` 输出、`-CompatBrowser` 开关以及按模式自动拉起原生外壳或兼容启动器（保持单 UTF-8 BOM、CRLF、无弯引号、PowerShell 5.1 兼容）。
- `scripts/pack_windows_lite.py` & `scripts/check_package.py`：将 `scripts/PaperRAGDesktop.cs` 纳入 Windows 分发包并加入打包完整性门禁。
- `.github/workflows/ci.yml`：在 `windows-latest` 中真实编译 `PaperRAGDesktop.exe` 并运行 `--self-test`，并将 `.cs` 纳入隐私路径扫描。
- `tests/test_windows_desktop.py`：跨平台 C# 5.0 语法/安全契约/SHA-256/降级/打包单测 + Windows 真实编译与 HTTP 夹具健康检查端到端测试。

---

## 六、验收清单

### 自动化验收（CI + 本地）

1. 跨平台 `pytest`：`tests/test_windows_desktop.py` 与全量既有测试全绿。
2. 打包护栏：`pack_windows_lite.py` 产出包包含 `scripts/PaperRAGDesktop.cs` 且不含 `.exe`/`.dll`/`.vbs`/`config.toml`，`install.ps1` 单 UTF-8 BOM + CRLF。
3. GitHub Actions `windows-latest`：
   - `scripts/build_windows_app.py --compile-only` 使用真实 `csc.exe` 编译通过；
   - `PaperRAGDesktop.exe --self-test` 返回退出码 `0` 且输出 `SELF_TEST_OK`；
   - `tests/test_windows_desktop.py::test_windows_native_desktop_compile_and_selftest` 通过真实本地 HTTP `/api/health` 正常/错库/302 重定向与 Named Mutex 验证。

4. 在隔离 Windows 桌面运行 `tests/windows_desktop_smoke.py`。用临时安装路径和合成网页驱动实际程序，验证快捷方式、独立图标、窗口恢复、快照隔离、保存框、兼容模式与配置校验。脚本不随安装包分发。

### Windows 10/11 个人桌面复验

1. **任务栏与图标**：双击桌面「个人rag知识库」快捷方式，确认任务栏与 Alt+Tab 显示 PaperRAG 卷轴图标而非 Edge/Chrome 图标；右键固定到任务栏后关闭再点击，仍正常唤起 `PaperRAGDesktop.exe`。
2. **单实例置前**：窗口已打开或最小化时再次双击桌面图标，直接将原窗口恢复并置前，不重复开启第二窗口。
3. **多目录防连错**：在另一目录占用 8765 端口时启动当前目录外壳，确认展示中文提示「无法确认当前后台连接的是这份知识库…」，停掉旧后台后点「重新连接」即可恢复。
4. **快照预览窗隔离**：在工作台点击「查看采集时的页面」弹出独立「采集时的页面」窗口；确认页面内外部 `https` 链接在系统默认浏览器打开，快照页内尝试跳回 `127.0.0.1:8765` 或触发下载均被静默拦截，关闭快照窗不影响主窗口。
5. **导出与下载**：导出 `.docx`/`.md` 或下载离线网页时弹出系统保存框；点「取消」不弹报错提示；选择路径保存后文件完整可读。
6. **兼容模式降级**：运行 `powershell -File .\install.ps1 -CompatBrowser -NoLaunch`，确认快捷方式回退为 `launch_studio_windows.vbs` 并可正常打开 Edge/Chrome 单窗。
