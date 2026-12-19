# 个人rag知识库 — Bug 排查与修复参考手册（实战沉淀）

> **沉淀范围**：综合自 2026-12-08 至 2026-12-12 共 5 轮真实排雷与加固（Windows 10/11 云机与真机适配、v1.0.0 开源前安全审查、v1.0.1 跨 Agent 验收与自动发包、v1.0.2 全面 64 项深度功能审计全量修复、v1.0.3 三平台 CI 与 PowerShell/Node 22/Python 3.12.x 排雷）。
>
> **使用方式**：遇到异常先查「一、症状速查表」定位根因类别；写新功能或修 Bug 前对照「二、七大高频陷阱」防踩旧坑；提交前运行「三、一键自检命令」与「四、测试地图」验证零回归。

---

## 一、按症状快速定位（故障速查表）

| 看到的症状 | 最可能根因 | 对应章节 | 优先检查文件 |
| --- | --- | --- | --- |
| Windows 双击安装直接报 `Unexpected token` / 中文乱码 | `install.ps1` 含中文弯引号 `“”`、缺失或重复 UTF-8 BOM、非 CRLF 换行 | [类别 6](#类别-6双平台安装脚本打包与升级陷阱) | `install.ps1`、`tests/test_p2_ops_and_docs.py` |
| 本机 `127.0.0.1:8765` 启动成功却提示连不上 / 代理拒绝 | 系统 HTTP 代理劫持回环地址，探活未绕过代理 | [类别 6](#类别-6双平台安装脚本打包与升级陷阱) | `install.ps1`、`install.sh`、`scripts/build_windows_app.py` |
| 覆盖升级后界面/接口还是旧版本号，或端口被占 | 旧后台进程未被精准停止，或未按 `config_path` + `version` 校验归属 | [类别 6](#类别-6双平台安装脚本打包与升级陷阱) | `install.sh`、`install.ps1` |
| Windows Lite 安装卡第 4 步模型下载超时 | 直连 Hugging Face 慢/Xet 通道卡顿，缺少超时与镜像回退重试 | [类别 6](#类别-6双平台安装脚本打包与升级陷阱) | `install.ps1`、`.github/workflows/release.yml` |
| macOS 含重音/特殊中文文件名按名称或标签搜不到 | macOS 磁盘文件名 NFD 与查询串 NFC 编码不一致 | [类别 1](#类别-1路径编码与文件系统跨平台陷阱) | `src/paper_rag/indexer.py`、`src/paper_rag/store.py` |
| 重命名子库后兄弟子库标注被篡改，或改大小写报 409 | SQL `LIKE` 未转义 `_` / `%`；APFS/NTFS 大小写不敏感未用 `samefile` | [类别 1](#类别-1路径编码与文件系统跨平台陷阱) / [类别 2](#类别-2sqlite索引与数据一致性陷阱) | `src/paper_rag/studio_db.py`、`src/paper_rag/store.py`、`src/paper_rag/web_server.py` |
| 数百篇文献按标签/清洗状态检索崩溃 | SQL 拼巨型 `OR` 链超过 SQLite 表达式树深度上限 1000 | [类别 2](#类别-2sqlite索引与数据一致性陷阱) | `src/paper_rag/store.py`、`src/paper_rag/indexer.py` |
| 某次写入报错后，后续所有入库/同步全部失败 | SQLite 写事务异常未 `rollback()`，残留 `in_transaction=True` 毒化长连接 | [类别 2](#类别-2sqlite索引与数据一致性陷阱) | `src/paper_rag/store.py` |
| 外接硬盘/网盘断开后点同步，已建索引全被清空 | `sync_primary` 把临时离线目录误判为文件全删 | [类别 2](#类别-2sqlite索引与数据一致性陷阱) | `src/paper_rag/indexer.py` |
| 保存配置后 `TOMLDecodeError` 或相邻配置节消失 | 未转义换行/反斜杠、节头正则不兼容行尾注释、并发写未加锁 | [类别 3](#类别-3配置文件toml与并发竞态陷阱) | `src/paper_rag/config.py` |
| 快切子库旧列表覆写新页，或关抽屉后突然重新弹出 | 异步 `fetch` 乱序返回未校验递增请求序号 `reqSeq` | [类别 5](#类别-5前端交互与-chromeedge-mv3-扩展陷阱) | `src/paper_rag/web/app.js` |
| 浏览器插件直存知网 PDF 失败，或误接管无关本地下载 | MV3 SW 跨站 `fetch` 被 CORS 拦截；下载接管缺 `startTime` / 来源域校验 | [类别 5](#类别-5前端交互与-chromeedge-mv3-扩展陷阱) | `browser_extension/background/service_worker.js`、`popup/popup.js` |
| 本地测试全绿，GitHub Actions（Ubuntu/macOS/Windows）红了 | Node 22 挂起/只读 `navigator`、Python 3.12 小版本 `HTMLParser` 差异、CRLF 字节数、非 macOS 跑 `install.sh` | [类别 7](#类别-7跨平台测试与-ci-环境陷阱本地绿云端红) | `tests/test_*_frontend*.py`、`src/paper_rag/oxr_client.py`、`tests/test_opt_backend.py` |

---

## 二、七大高频 Bug 类型与血泪案例库

### 类别 1：路径、编码与文件系统跨平台陷阱

1. **符号链接越界读取与污染源目录（P0-01 / P1-06 / P2-07）**
   - **坑点**：扫描件派生 `.oxr.md` / `.ocr.md`、RIS 相对附件 `../` 或符号链接项目若只检查入口路径而不检查 `resolve()`，会读出知识库外任意本地文件（甚至外发给第三方 LLM）；对符号链接 PDF 做 OCR/OXR 若写入 `resolved.parent` 会污染外部只读目录。
   - **铁律**：
     - 读取任何派生文本或附件前，强制校验 `is_path_within(cand.resolve(), root.resolve())`；
     - 派生 `.ocr.md` / `.oxr.md` 始终写回**符号链接所在目录**（`entry.parent`），不写回目标源目录；
     - 遍历目录做去重或扫描时对坏符号链接捕获 `(OSError, ValueError)`。

2. **macOS Unicode NFD vs NFC 文件名失配（P1-04）**
   - **坑点**：macOS 文件系统常以 NFD 存储含重音或特定 Unicode 字符的文件名，而用户搜索词与标签是 NFC，导致精确过滤 0 命中。
   - **铁律**：入库索引的逻辑路径键、文件名与查询过滤词统一做 `unicodedata.normalize("NFC", ...)`，仅在打开磁盘文件时保留真实 `source_path`。

3. **APFS / NTFS 大小写不敏感与 Windows 文件名禁区（P1-12 / P1-13 / P2-12 / P2-14）**
   - **坑点**：
     - 在 macOS (APFS) / Windows (NTFS) 上将 `notes` 改为 `Notes` 时，`dst.exists()` 为 `True` 会误报 409 冲突；
     - Windows 禁止文件名含 `:*?"<>|` 或保留设备名（`CON`、`PRN`、`AUX`、`NUL`、`COM1-9`、`LPT1-9`）；
     - Windows `explorer /select,<path>` 路径含逗号时必须带引号整体传参；OneDrive 接管桌面时 `~/Desktop` 不是真实桌面。
   - **铁律**：
     - 重命名判重先判断 `os.path.samefile(src, dst)`，若为同一文件改大小写则放行并同步保留新叶名大小写；
     - 上传/切分文件名统一走 `_safe_filename()` 过滤非法字符并给保留设备名加前缀，用独占打开（`O_CREAT | O_EXCL`）防并发覆写；
     - Windows 桌面路径通过 `SHGetKnownFolderPath(FOLDERID_Desktop)` 读取，失败再回退 `Path.home() / "Desktop"`。

4. **Windows 文件锁与 UTF-16 / CRLF 差异（12-08 / P2-02 / P2-10 / v1.0.3）**
   - **坑点**：Windows 刚关闭的文件可能短暂被杀软/索引器占用导致 `PermissionError`；Windows 导出的 `.ris` / `.txt` 常见 UTF-16 编码；`Path.write_text()` 在 Windows 自动将 `\n` 转 `\r\n` 导致 `st_size` 变大。
   - **铁律**：删除/移动文件经 `platform_utils` 短暂重试；文本与 RIS 解析自动探测 UTF-8-sig / UTF-16 / GB18030；精确字节断言或脚本写入显式用 `write_bytes()` / `newline="\n"`。

---

### 类别 2：SQLite、索引与数据一致性陷阱

1. **SQL `LIKE` 通配符 `_` / `%` 误伤兄弟子库（P0-03 / P2-03）**
   - **坑点**：本项目默认子库名普遍带下划线（如 `01_核心理论`）。SQLite 中 `LIKE '01_A/%'` 的 `_` 会匹配任意单字符，重命名 `01_A` 时直接把 `01XA/` 下的文献标注误改写！
   - **铁律**：前缀匹配优先用 `substr(col, 1, ?) = ?`；必须用 `LIKE` 时强制加 `ESCAPE '\'` 并先转义 `\`、`%`、`_`。

2. **SQLite 写事务缺异常回滚毒化长连接（P0-05）**
   - **坑点**：手动 `BEGIN IMMEDIATE` 后若中间抛 `IntegrityError` 且未 `rollback()`，该长连接会永久停留在 `in_transaction == True`，此后所有写操作全报 `cannot start a transaction within a transaction`。
   - **铁律**：所有写操作统一走 `_write_tx()` 上下文管理器：`BEGIN IMMEDIATE` → 成功 `commit()` → 任意异常必 `rollback()`。

3. **SQL 表达式深度超 1000 崩库（P0-06）**
   - **坑点**：按标签/清洗状态过滤时，把 `allowed_doc_keys` 拼成 `col = ? OR col = ? ...` 会在约 334 篇 PDF（约 1000+ 扩展键）时触发 `OperationalError: Expression tree is too large (maximum depth 1000)`。
   - **铁律**：多值过滤改用单参数 `json_each(?)`（将 key 列表序列化为 JSON 数组传入，与目标表 `JOIN` 或 `IN (SELECT value FROM json_each(?))`）。

4. **三库同步一致与外部离线保护（P0-07 / P1-02 / P1-12 / P2-06 / P2-13 / OPT-02）**
   - **坑点**：
     - 外部挂载目录暂时离线（移动硬盘拔出/网盘未挂载）时，`sync_primary` 若不做离线记录会把已有索引当孤儿全删；
     - 重命名子库只改磁盘和 `studio.db` 却忘更新 `theory.db` / `primary.db`，导致检索链接 404；
     - 删文件/删空子库后残留 `studio.db` 标注与缺口；
     - 仅 `mtime` 变动（云盘同步）但 `file_hash` 没变，若不轻量刷新 `file_mtime` 会永久显示「待同步」；
     - 更换向量模型后向量维度变化，若静默吞掉维度不匹配会返回 0 结果且无提示。
   - **铁律**：
     - `sync_primary` 记录 `unavailable_projects`，孤儿清理显式跳过离线项目；
     - 子库/项目改名或删除必须联动更新磁盘 + 检索库 + `studio.db`（并全程持对应库同步锁）；
     - 向量维度不匹配时显式抛可读中文告警提示重新同步。

---

### 类别 3：配置文件（TOML）与并发竞态陷阱

1. **手写 TOML 更新极易损毁配置（P0-02 / P1-14 / 12-09）**
   - **坑点**：
     - 字符串含 `\n` / `\r` 或 Windows 反斜杠 `\` 未转义会写出非法 TOML；
     - 节头正则不兼容行尾注释（`[llm] # comment`）或前导缩进，会重复写节或静默吞掉下一整个 `[oxr]` 节；
     - 多线程同时保存配置（如并发挂载多个外部目录）无锁直接覆盖写，实测 6 线程并发仅保留 3/6。
   - **铁律**：
     - 所有 `config.toml` 写入函数统一持模块级 `RLock`；
     - 字符串经 `_escape_toml_str()` 转义并拒绝非法控制字符；
     - 写回前在内存中用 `tomllib.loads()` 预校验语法，再通过「同目录临时文件 + `os.replace()`」原子替换。

2. **热重载指纹与同秒修改漏检（OPT-03）**
   - **坑点**：仅比较 `int(st_mtime)` 或浮点秒在同秒连续修改配置时会漏检。
   - **铁律**：热重载指纹统一采用 `(st_mtime_ns, st_size)` 元组。

3. **并发任务、废纸篓碰撞与全局 `stdout` 污染（P0-04 / P1-09 / P1-15 / P1-16）**
   - **坑点**：
     - 同秒删除多份同名文件用 `{stem}_{ts}{suffix}` 会覆盖废纸篓旧文件；
     - 长任务路由遇到客户端断开（`CancelledError`）若无 `finally` 清理，会在 `TaskTracker._active` 留下永不消失的僵尸进度条；
     - 多线程并发加载本地模型时直接改 `sys.stdout` 互相踩踏；
     - 浏览器剪藏并发导入同一 PDF 存在去重 TOCTOU 竞态。
   - **铁律**：
     - 废纸篓命名循环递增 `{stem}_{ts}_{i}{suffix}` 至不存在；macOS `osascript` 超时平滑回退 `~/.Trash`；
     - 所有长任务路由强制 `try ... finally` 清理 `TaskTracker` 并在重名 `X-Task-Id` 时追加唯一后缀；
     - `sys.stdout` 重定向使用全局引用计数锁；剪藏入库按目标目录加锁序列化去重。

---

### 类别 4：本地 Web 安全防线与外部 API 边界

1. **本地服务并非天然安全（12-09 / P1-10 / P1-11 / P1-17 / OPT-03）**
   - **坑点**：
     - 不校验 `Host` 会遭受 DNS 重绑定攻击（恶意网页把域名解析到 `127.0.0.1:8765`）；不校验 `Origin` 会让任意打开的网页静默发 `POST` 删除/挂载本地文件；
     - 宽松校验 `Host` 时 `127.0.0.1:notaport` 绕过，或漏放行 IPv6 `[::1]`；
     - 修改 LLM `base_url` 但 API Key 留空时，若静默沿用旧 Key 会把用户的密钥发往第三方恶意地址；
     - `/api/file/raw` 未拦截隐藏文件（`.env`）或非支持后缀、缺 `X-Content-Type-Options: nosniff`。
   - **铁律**：
     - 严格正则校验 loopback `Host`（含 `localhost`、`127.0.0.1`、`[::1]` 及合法端口）；非剪藏写接口一律要求同源 `Origin`；`reveal-extension` 仅限工作台同源；剪藏接口支持可选 `PAPER_RAG_CLIPPER_TOKEN`；
     - 更换 `base_url` 时强制拒绝沿用旧 Key；
     - 外部只读挂载目录在接口入口最前端即返回 HTTP `403`（不先读文件体或建临时文件）；
     - 坏参数统一返回 HTTP `400` 清晰中文提示，不裸抛 `500`。

2. **外部 AI / OXR 接口防御（P1-07 / P2-08 / P2-11 / v1.0.3）**
   - **坑点**：
     - LLM 返回多段代码块、未闭合 `<think>` 推理标签或 `null` 字段（`str(None)` 变成 `"None"`）；
     - 异常信息里夹带原始 API Key；
     - Nginx 413/502 返回巨型 HTML 报错页，用正则去标签触发二次回溯（ReDoS），且 **Python 3.12.10 与 3.12.12+ 的 `HTMLParser.close()` 对未闭合 `<div ...` 行为不同**（旧小版本会把它当正文吐出）。
   - **铁律**：
     - JSON 提取用 `raw_decode`，字段用 `val or ""`，异常文本必过 `_redact_secret()`；
     - HTML 错误清洗用单遍线性 `HTMLParser`（限长 8192），且在 `close()` 前显式丢弃 `^<[A-Za-z/!?]` 开头的未闭合标签尾片（保留 `a < b` 等数学不等式）；
     - OXR 遇 5xx 有限次退避重试，大 PDF 按 `<= 8 MB` 预切批并在 413 时对半拆批。

---

### 类别 5：前端交互与 Chrome/Edge MV3 扩展陷阱

1. **前端异步竞态、模态层级与转义（P1-21 / P1-22 / P2-16 / P2-17 / OPT-05 / OPT-06）**
   - **坑点**：
     - 快速切子库或开关抽屉时，早发晚到的响应会覆写当前列表，或让已关闭抽屉「幽灵重开」；
     - 抽屉上叠加确认弹窗时按 `Esc` 同时关掉弹窗和抽屉；
     - 把已 `esc()` 的字符串赋给 `textContent` 会渲染出字面 `&amp;`；
     - 任务坞失败卡片与已完成卡片混用标题，且关闭按钮漏写 `dismissed` 导致永远清不掉；
     - 超长无空格文件名撑破 Grid/表格宽度；SSE 断连固定短间隔狂刷后台。
   - **铁律**：
     - 列表刷新、抽屉打开、全文检索全部绑定递增请求序号（`browserReqSeq` / `drawerReqSeq` / `searchReqSeq`），响应回来先比序号再渲染；
     - `Esc` 按最顶层模态 → 抽屉分级关闭；`textContent` 传纯文本、`innerHTML` 必经 `esc()`；
     - `.app-shell` 使用 `280px minmax(0, 1fr)` + `overflow-wrap: anywhere`；SSE 用指数退避重连 + `visibilitychange` 后台降频。

2. **Chrome / Edge MV3 浏览器扩展特坑（P1-18 / P1-19 / P1-20 / P2-19 / P2-20）**
   - **坑点**：
     - MV3 Service Worker 直接跨站 `fetch(pdfUrl, { credentials: "include" })` 会被 CORS / SameSite 拦截；
     - MV3 Service Worker 随时休眠，`setTimeout` 不可靠；
     - 下载接管模式若不校验 `startTime` 和来源域名，会把用户同期下载的无关 PDF 误导入知识库并移进废纸篓；
     - 知网部分页面 `#pdfDown` 是 `javascript:void(0)` 按钮、顶部 `.top-tip` 首位是「网络首发」、验证码页在 `verify.cnki.net`；内置 PDF 查看器页调用 `executeScript` 会直接抛错。
   - **铁律**：
     - 同源 PDF 优先在当前标签页通过 `chrome.scripting.executeScript` 拉取，跨源公开 PDF 以 `credentials: "omit"` 兜底；
     - 全部延时清理改用 `chrome.alarms`（`manifest.json` 声明 `"alarms"` 权限）；
     - 下载接管严格核验 `startTime >= armedAt - 2000ms` 且来源域名匹配（兼容高校 WebVPN），入库成功后再清 `HANDOVER_KEY`；
     - 所有 `fetch` 强制带超时（`AbortSignal.timeout`）；弹窗按 OS 动态显示「废纸篓」或「回收站」。

---

### 类别 6：双平台安装脚本、打包与升级陷阱

1. **Windows PowerShell 脚本两大杀手（12-08 / v1.0.3）**
   - **杀手 1：Unicode 中文弯引号 `“”` `‘’`**
     - PowerShell 语法解析器把 `“`（U+201C）、`”`（U+201D）视同 ASCII 双引号 `"`！字符串里写 `"点击“是”"` 会直接导致整份 `install.ps1` 语法崩溃（`Unexpected token`）！
     - **铁律**：`install.ps1` 中绝不使用任何中文/英文弯引号，统一用直角引号 `「」` 或反引号转义，并用单元测试永久拦截 `("\u201c", "\u201d", "\u2018", "\u2019", "\u201e", "\u201f")`。
   - **杀手 2：UTF-8 BOM 缺失或双写**
     - Windows PowerShell 5.1 要求含中文的 `.ps1` 必须带 **恰好 1 个** UTF-8 BOM（`\xef\xbb\xbf`）；无 BOM 会乱码解析错，双 BOM（`\xef\xbb\xbf\xef\xbb\xbf`）会导致第 1 行 `param(` 报错。
     - **铁律**：每次改动 `install.ps1` 后必须检查前 6 字节为 `b'\xef\xbb\xbfpar'`，并配合 `.gitattributes` 锁定 `*.ps1 text eol=crlf`、`*.bat text eol=crlf`、`*.sh text eol=lf`。

2. **代理劫持回环健康检查（P1-25 / 本机实测）**
   - **坑点**：用户电脑开了科学上网/系统 HTTP 代理后，访问 `http://127.0.0.1:8765/api/health` 会被代理拒绝（`Direct IP access is not allowed`）或超时，导致启动器误判后台未启动。
   - **铁律**：
     - PowerShell 用 `[System.Net.WebRequest]::Create(...)` + `$req.Proxy = $null`（不直接用容易吃代理的 `Invoke-RestMethod`）；
     - Windows VBS 启动器在 `http.open` 前写 `http.setProxy 1`；
     - macOS 脚本 Python 探活用 `urllib.request.ProxyHandler({})`；终端手动调试统一用 `curl --noproxy '*'`。

3. **升级重启、权限降级与弱网模型下载（v1.0.1 / P1-24 / P1-25 / v1.0.2）**
   - **坑点**：
     - 覆盖升级时不重启旧后台导致一直跑旧版；按子串 `.Contains(root)` 杀进程会误杀 `PaperRAG2` 等兄弟目录；
     - macOS 标准账户对 `/Applications` 无写权限中断安装；LaunchAgent 默认 `PATH` 不含 `/opt/homebrew/bin`；
     - Windows 用户从 GitHub 下载轻量包后，第 4 步拉取 1.1 GB 模型极易超时失败长达半小时。
   - **铁律**：
     - 启动前核验 `/api/health` 的 `config_path` 与 `version`，版本不符时按路径边界正则精准停止本项目旧进程（含 `paper-rag-studio.exe` 与 IPv6 `::1`）；
     - macOS 无 `/Applications` 写权限自动降级 `~/Applications`，LaunchAgent 写入 Homebrew PATH；
     - Release 同时提供 **Full（内置约 1.1 GB 经校验离线模型，解压 1~2 分钟装完）** 与 **Lite（约 433 KB，升级专用）**；Lite 联网拉取设 `HF_HUB_DOWNLOAD_TIMEOUT=120`、`HF_HUB_DISABLE_XET=1`，支持 3 次断点续传并自动回退 `https://hf-mirror.com`。

4. **干净检出打包缺文件与隐私泄露风险（P1-23 / OPT-08）**
   - **坑点**：`config.toml` 与 `knowledge_base/` 在 `.gitignore` 中，本地打包看着正常，但 CI 干净检出打包会静默丢失 `config.toml` 与入门 `_README.md`；公开 MIT 仓库若漏脱敏会泄露个人路径或 API Key。
   - **铁律**：仓库提交脱敏 `config.example.toml`；打包脚本始终写入内置脱敏模板并只收录白名单模型文件；CI 每次实跑双平台打包并自动断言：必含 `config.toml`/`LICENSE`/最新 `CHANGELOG_*.md`，零 `.venv/`/`.git/`/`.vbs`/个人路径/个人文献，macOS 脚本 `0o755` + LF，Windows `.bat` CRLF + `.ps1` 单 BOM。

---

### 类别 7：跨平台测试与 CI 环境陷阱（本地绿、云端红）

1. **JS 引擎差异：本机 macOS `jsc` vs 云端 Node.js 22+（v1.0.2 CI）**
   - **坑点**：本机未装 Node 时前端测试走 macOS `jsc`，而 GitHub Actions 三平台均预装 Node 22+：
     - `service_worker.js` 调用 `AbortSignal.timeout(60000)` 会在 Node 中注册真实 60 秒定时器，若异步 wrapper 结束未调用 `process.exit(0)`，测试会在 20 秒 subprocess 超时处直接挂死；
     - Node 21+/22+ 中 `globalThis.navigator`（以及新版 Node 的 `localStorage`）为**只读 getter**，直接 `globalThis.navigator = ...` 会抛 `TypeError: Cannot set property navigator of #<Object> which has only a getter`。
   - **铁律**：所有 JS 测试 harness 的 Node 分支必须以 `.then(() => process.exit(0))` 立即收尾，所有全局对象注入统一通过 `Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true })`。

2. **不同 OS 与 Python 小版本差异（v1.0.2 / v1.0.3 CI）**
   - **坑点**：
     - `install.sh` 仅支持 Darwin（非 macOS 返回退出码 1），在 Ubuntu/Windows 跑 `--check-only` 必挂；
     - Windows 跑 POSIX `bash` 子进程（带 `:` PATH、chmod、`S_IXUSR`）或无特权 `os.symlink` 必挂；
     - Windows `write_text()` 转 CRLF 导致 `st_size != len(text.encode())`；
     - 测试文件里硬编码旧版本号（`"1.0.1"`）、旧日志名（`"CHANGELOG_2026-12-11.md"`）或字面用户名，发版或隐私扫描立刻翻车。
   - **铁律**：
     - OS 专属测试显式按 `sys.platform` 分流；目录符号链接传 `target_is_directory=True` 并容错 `OSError`；
     - 测试版本号与日志名动态读取 `paper_rag.__version__` 与 `sorted(docs.glob("CHANGELOG_*.md"))[-1]`；
     - 隐私测试用正则 `r"/Users/[A-Za-z0-9._-]+"` 拦截任意用户名，测试代码自身绝不出现真实用户名。

3. **版本门禁与 GitHub 不可变 Release 标签（v1.0.2 → v1.0.3）**
   - **坑点**：`release.yml` 强制校验 `tag` == `pyproject.toml` == `src/paper_rag/__init__.py` == `browser_extension/manifest.json`；一旦某个 tag 在 GitHub 成功发布了 Release，GitHub 会锁定该 tag 禁止强推覆盖（`GH013`）。
   - **铁律**：打新 tag 前先确认 `Cross-Platform CI` 在 `main` 上已全绿通过，再统一更新 3 处版本号 + `uv lock --offline` 并推 tag；若已发布 Release 发现缺陷，直接切下一个补丁号（如 `v1.0.2` → `v1.0.3`）。

---

## 三、高效「找 Bug + 修 Bug」五步工作法与一键自检命令

### 五步工作法
1. **分域盘点 + 动态复现（杜绝脑补误报）**：大范围排雷按「核心引擎与工具 / Web 后端与安全 / 前端与扩展 / 安装打包与文档」四域拆分，每条疑似问题必须在独立临时目录跑通最小复现脚本才定级（12-11 审计通过独立复核剔除了 10 项误报，节省大量无效返工）。
2. **先写失败用例，再改实现**：每一个 P0/P1/P2/热修都对应一条可离线运行的 `pytest` 回归测试，确保修完不再复发。
3. **三端差异前置扫描**：改完代码后专门过一遍 4 个高频跨平台点——Windows（路径/编码/弯引号/BOM/CRLF/文件锁）、macOS（NFD/APFS/权限/LaunchAgent PATH）、Node 22（只读 global/定时器）、Python 3.12 小版本。
4. **隐私与干净检出模拟**：发版前务必模拟「无 `config.toml`、无 `knowledge_base/`、无联网（`HF_HUB_OFFLINE=1`）」的干净环境验证。
5. **先看 CI 全绿，再打 Release 标签**：保证 `Cross-Platform CI`（含 Windows PowerShell `ParseFile` 语法校验）全绿后再推 `v*` 标签触发 `Release Packages`。

### 提交 / 发版前一键自检命令（可直接复制执行）

```bash
cd <项目目录>

# 1. 锁文件与三处版本号一致性 + install.ps1 单 BOM / 无弯引号 + install.sh 语法
uv lock --offline --check && bash -n install.sh && .venv/bin/python - <<'PY'
import json, re, subprocess, tomllib
from pathlib import Path

# install.ps1 single UTF-8 BOM & zero curly quotes
raw = Path("install.ps1").read_bytes()
assert raw[:6].startswith(b"\xef\xbb\xbf") and not raw[:6].startswith(b"\xef\xbb\xbf\xef\xbb\xbf"), f"Bad BOM: {raw[:6]!r}"
ps_text = raw.decode("utf-8-sig")
for ch in ("\u201c", "\u201d", "\u2018", "\u2019", "\u201e", "\u201f"):
    assert ch not in ps_text, f"Curly quote {ch!r} in install.ps1!"

# Version alignment across 3 manifests
v_py = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
v_init = re.search(r'^__version__\s*=\s*"([^"]+)"', Path("src/paper_rag/__init__.py").read_text(encoding="utf-8"), re.M).group(1)
v_ext = json.loads(Path("browser_extension/manifest.json").read_text(encoding="utf-8"))["version"]
assert v_py == v_init == v_ext, f"Version mismatch: {v_py}, {v_init}, {v_ext}"

# Privacy & forbidden file scan across all tracked/non-ignored files
files = subprocess.check_output(["git", "ls-files", "--cached", "--others", "--exclude-standard"], text=True).splitlines()
for f in files:
    assert f != "config.toml" and not f.startswith("knowledge_base/"), f"Forbidden file: {f}"
    p = Path(f)
    if p.is_file() and p.suffix.lower() not in {".png", ".jpg", ".jpeg", ".ico", ".icns", ".zip", ".pdf", ".woff2"}:
        txt = p.read_text(encoding="utf-8", errors="ignore")
        assert not re.search(r"sk-[A-Za-z0-9]{20,}", txt), f"Possible API key in {f}"
        if f not in {"tests/test_p1_ops_and_packaging.py", "tests/test_p1_frontend_and_ext.py"}:
            m = re.search(r"/Users/(?!你的用户名\b)[A-Za-z0-9._-]+/", txt)
            assert not m, f"Personal macOS path {m.group(0)} in {f}"
print(f"All static/privacy/BOM/version guards OK (version={v_py}, files={len(files)})")
PY

# 2. 全量离线自动化回归测试
HF_HUB_OFFLINE=1 .venv/bin/pytest -q

# 3. 本机服务活体与安全防线探针（macOS，绕过系统代理）
curl --noproxy '*' -sS http://127.0.0.1:8765/api/health
curl --noproxy '*' -sS -o /dev/null -w 'Host-403=%{http_code}\n' -H 'Host: evil.example' http://127.0.0.1:8765/api/health
curl --noproxy '*' -sS -o /dev/null -w 'Origin-403=%{http_code}\n' -X POST -H 'Origin: https://evil.example' http://127.0.0.1:8765/api/sync
```

---

## 四、自动化测试套件地图（精准定向回归）

改完某一模块后，先定向跑对应测试文件（2~5 秒），再跑全量 `pytest -q`（约 15 秒）：

| 修改模块 | 优先定向运行的测试文件 | 重点覆盖的防护网 |
| --- | --- | --- |
| 切分 / 解析 / 索引 / 检索 / MCP / CLI / RIS / PDF / OCR / OXR / LLM | `tests/test_rag_pipeline.py`、`tests/test_p1_core.py`、`tests/test_p2_core.py`、`tests/test_opt_backend.py` | 句末空白保留、NFD/NFC、SQL 事务回滚、`json_each` 大库筛选、外部挂载离线保护、OXR 线性 HTML 清洗、MCP 分页、长 PDF 跨批衔接、向量维度告警 |
| Web API / 安全中间件 / `config.toml` / `studio.db` / 剪藏 / `platform_utils` | `tests/test_studio_and_v2.py`、`tests/test_p1_web_security.py`、`tests/test_p2_web.py`、`tests/test_opt_backend.py` | `Host`/`Origin`/IPv6 防线、符号链接隔离、TOML 转义与并发锁、子库重命名三库联动、`LIKE` 通配符隔离、只读挂载 403、热重载指纹、长任务取消清理 |
| 工作台前端 `app.js` / `index.html` / `styles.css` 与浏览器采集插件 | `tests/test_p1_frontend_and_ext.py`、`tests/test_p2_frontend_and_ext.py`、`tests/test_opt_frontend.py` | 异步竞态 `reqSeq`、任务坞失败清除、`⌘K` 搜作者、分级 `Esc`、MV3 同源拉取与 `chrome.alarms`、下载接管防误劫持、极简文案与 0 缺口中性灰徽章 |
| 模型缓存校验 | `tests/test_model_cache.py` | 残缺/截断模型识别、离线校验逻辑 |
| 双平台安装脚本 / 启动器 / 打包 / CI / Release / 用户文档 | `tests/test_p1_ops_and_packaging.py`、`tests/test_p2_ops_and_docs.py`、`tests/test_opt_ops.py` | `install.sh` 语法与非 TTY 回退、`install.ps1` 单 BOM/无弯引号/3 次重试/TLS 1.2/代理绕过、Full & Lite 干净检出打包、LaunchAgent PATH、版本一致性门禁、日志规范与零隐私泄露 |
