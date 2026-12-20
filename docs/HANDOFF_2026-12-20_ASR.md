# PaperRAG v2.2.x 语音转录分支交接

交接日期为 2026 年 12 月 20 日。适用于本机独立工作树 `codex/qwen-asr-v2.2.x`，功能代码截止 `54eb564`。程序版本号仍为 `2.2.0`。

**暂停点**　第一阶段 Flash 分片转写与「扩展与设置 → 语音转录」已完成。第二阶段 Filetrans 的两份草稿已随交接文档提交到本地分支，尚未接通。用户要求加入设置入口后暂停。收到继续开发的指示后，从第 4 节开始。**邓州实录测试单独暂缓**，没有新的授权时只用合成录音和模拟服务。日常安装版尚未更新，未对外发布。

## 1. 先找到正确的工作树

同一台 Mac 上优先打开下列目录。先确认分支和未提交改动，再决定接手方式。

```bash
cd "$HOME/.codex/worktrees/paperrag-asr-v2.2.x/PaperRAG"
git status --short --branch
git log -4 --oneline
git worktree list
git diff --stat 0fed105..54eb564
git ls-files --stage -- dist/asr/phase2-draft/ dist/asr/trial.py dist/试用录音转写.command
```

| 提交 | 用途 |
|---|---|
| `0fed105` | 语音分支起点，与当时的本机开发分支和 v2.3.0 集成分支共同的基线 |
| `eca947c` | 第一阶段转写、时间码、通知中心、回听、测试及说明 |
| `54eb564` | 千问设置入口、会话密钥、浏览器测试和暂停计划 |
| 本文所在交接提交 | 文档、两份独立草稿、macOS 启动器及其 Python 入口。接手时请使用包含本次交接提交的本地分支。 |

`~/PaperRAG` 和 `codex/integrated-v2.3.0` 等工作树由其他会话维护。不要在它们上面切换分支、覆盖变更或重启日常后台。将来集成时重新检查 `web_server.py`、`web/review.js`、打包检查、工作流和文档的并行变更。交接时没有合并，也没有授权推送、打标签或发布。

先读[产品设计原则及 13 问自检](DESIGN_PRINCIPLES.md)、[语音工作日志与第二至第五阶段待办](CHANGELOG_2026-12-20_v2.2.x_ASR.md)和[录音转写使用指南](../USAGE.md#录音转写)。如需调整界面，本机设计规范位于 `~/PaperRAG/.agents/skills/paper-rag-ui-design/SKILL.md`。及时同步软件文案、工作日志、README、使用和安装指南、打包与发布说明模板。

## 2. 当前可以怎样使用

- macOS 试用入口为 [试用录音转写.command](../dist/试用录音转写.command)，由它调用 [trial.py](../dist/asr/trial.py)。新检出的工作树需先在根目录用 `uv sync --frozen --group dev` 创建 `.venv`，并按需准备本地模型缓存。双击会用随机回环端口打开隔离试用库，直接进入「扩展与设置 → 语音转录」。在启动终端按 Control + C 可停止这次试用。试用资料在 `dist/asr-trial/`，请勿当作可随意删除的构建缓存。
- 在设置页填千问北京地域的业务空间 ID 和 API Key，点「保存到本次后台」。可清除或点「去录音转写」。保存只做本机检查，无法证明模型权限或余额可用。重启后台或切换资料库后会清除设置。也可在确认页为单次任务填写密钥，或使用后台环境变量 `DASHSCOPE_WORKSPACE_ID`、`DASHSCOPE_API_KEY`。不要读取、打印或提交个人密钥。
- 在可写项目的「一手资料清洗 → 录音转写」选一份 MP3、M4A 或 WAV，核对保存子库、录音范围、服务、请求次数和费用。首次点击「确认发送并转写」会实际外发整份录音的分片，可能计费。「关联录音」只在本机回听。已有的清洗、助手和评测授权不覆盖音频。
- 上限 4 小时、512 MB。macOS 使用系统音频转换，分片最长 220 秒，优先在停顿附近切开。默认保留方言。Flash 选择区分说话人时方言设置失效，各片独立编号，不推断跨片身份。
- 通知中心可停止后续请求。续转须重新选同一录音并确认剩余范围。全部片段已保存时可只在本机重新成稿。同步失败应保留文件并显示处理办法。打开新稿可点击原句、跟随原音和循环回听。刷新后需重新关联录音。
- 新稿为可检索的原始机器稿。人工确认忠实校对稿后才切换研究版本。不得把不同模型的共同判断直接当作受访者原话。

## 3. 代码入口与必须保留的行为

| 位置 | 从哪里读起 |
|---|---|
| [后台服务](../src/paper_rag/transcription/service.py) | `Draft.preview/checkpoint/transcript` 与 `Transcriptions._prepare/_start/_run/_save`。核对项目、文件、草稿版本和单次确认。`_configure/_key/switch` 管理本次后台密钥。 |
| [音频处理](../src/paper_rag/transcription/audio.py) | `prepare`、`_cuts`、`Recording.clip`。临时转换成 16 kHz 单声道 PCM，按采样区间切分，用绝对位置换算毫秒。 |
| [千问 Flash](../src/paper_rag/transcription/qwen.py) | `recognize`、`_messages`、`_pieces`。处理普通和流式返回，累计文字不能重复拼接。固定词时间与原句不符时保留句级定位，只有整片位置则显式提示。 |
| [工作台路由](../src/paper_rag/web_server.py) | `POST /api/transcription/{action}` 复用当前资料库标识 `X-PaperRAG-Library`。保留本机请求限制、切库、项目占用、进程退出与任务清理处理。 |
| [设置与转写](../src/paper_rag/web/transcription.js) · [样式](../src/paper_rag/web/transcription.css) · [界面](../src/paper_rag/web/index.html) · [通知中心](../src/paper_rag/web/app.js) | `settings`、`open`、`confirmPlan`、`snapshot`、`action`。任务结果按项目、路径和稿件摘要值匹配会话内原录音。 |
| [原稿解析](../src/paper_rag/review_text.py) · [版本校验](../src/paper_rag/review_core.py) · [播放器](../src/paper_rag/web/review.js) | `parse_transcript_json`、`source_digest`、`restoreAudio`、`playTurn`、`followTurn`。沿用现有清洗记录、时间校准与原音播放器。 |
| [打包检查](../scripts/check_package.py) · [安装说明](../scripts/package_text.py) · [回归流程](../.github/workflows/ci.yml) | 新增模块时检查打包文件清单和浏览器用例，核对[发布说明模板](../.github/workflows/release.yml)。 |

现有接口按 `settings/configure`、`list`、`preview`、`cancel-preview`、`start`、`stop`、`discard` 分工。预览在 15 分钟后过期，启动要有确认和有效预览。外部只读挂载和「政策与档案」不能作为目标。改名、移除、换库与运行中任务需要互斥。

未完成结果写在项目下 `.paper-rag-transcription/<任务标识>.pending`，含访谈文字，不随标准备份迁移。正式 JSON 含 `sentences`、毫秒时间、说话人、定位精度和 `source`。当前保存分片原文、用量等必要字段，没有完整保存厂商原始响应。原音由用户保管。不要将密钥、音频、带签名地址或调试响应写进普通日志、索引或安装包。

## 4. 第二阶段从这里接手

**草稿已随本地分支保存。** 下表中的两份草稿与第 2 节的两个启动文件均已由 Git 跟踪，沿用原路径。`dist/` 的其他文件仍由忽略规则保护。试用资料、配置、模型缓存、本地测试辅助脚本和报告没有提交。不要清空整个 `dist/` 或把它整体加入 Git。此分支尚未推送，单独从 GitHub 克隆无法取得本次交接。

| 独立草稿 | 进度和缺口 |
|---|---|
| [audio.py](../dist/asr/phase2-draft/audio.py) | 以第一阶段模块为底稿，尝试生成整段单声道 WAV，并在临时上传体积超限时转为 AAC。先用 `diff -u src/paper_rag/transcription/audio.py dist/asr/phase2-draft/audio.py` 审阅差异。长音频的磁盘峰值、时长漂移和跨平台转换尚未验收。 |
| [filetrans.py](../dist/asr/phase2-draft/filetrans.py) | 草拟临时上传、提交、轮询、结果下载及解析。它依赖包内 `qwen` 和当前 `Draft` 尚未提供的 `remote`、`speaker_count`、`stop_event`。没有接入路由、按钮、保存流程或回归套件，不能直接运行。 |

建议按下面顺序恢复。先用合成材料验证，保留现有 Flash 路径。

1. **先定义任务如何恢复。** 扩展 `_identity`、`_prior`、`Draft.checkpoint`、`_list` 和预览检查，兼容旧 Flash 进度。把模型、业务空间、音频身份、项目、子库、方言偏好及说话人数纳入复核。现有 `_preview` 在解码前就检查 512 MB，新增模式需同时核对入口、解码和最终上传三处限制。
2. **先测最容易重复计费的中断。** 提交前记录“正在提交”。收到任务编号先落盘再查询。断网或重启后只查询原任务。提交结果不明时禁止自动重发。区分停止上传、暂停本机查询、云端实际取消，停止查询后不能承诺云端停止或免单。查询成功还要核对文件子任务、音轨、原始时长和文字覆盖。
3. **接通整段模型。** 候选为 `qwen-audio-3.1-asr-flash-filetrans`。对照[长录音接口](https://help.aliyun.com/zh/model-studio/qwen-audio-asr-filetrans-http-api)、[临时上传](https://help.aliyun.com/zh/model-studio/get-temporary-file-url/)、[音频规格](https://help.aliyun.com/zh/model-studio/non-realtime-speech-recognition-user-guide)与[北京地域价格](https://help.aliyun.com/zh/model-studio/model-pricing)复核当时规则。草稿按模型 12 小时、2 GB，临时上传 1 GB、有效 48 小时，结果下载地址有效 24 小时设计。这些是不同环节的限制。确认前说明临时存储与模型接收范围。上传和下载不得携带模型密钥。
4. **再接界面和回听。** 整段说话人分离需单声道，超过两小时注意失败风险。验证保留方言与分离能否同时生效。复用时间码、原稿和原音回听，标明无法定位的部分。以同一录音对比两种模式，避免未经确认覆盖旧稿或重复计入研究资料。
5. **真实对比继续暂缓。** 前次网页盲评仅 1 人评完 21 段中的前 6 段，允许多选，千问入选 5 次。它解释了选型，无法证明正式 API 的错误率。待用户另行授权后才用同一段 10 分钟邓州录音核对方言、短答、否定、自我修正、说话人、跨片衔接和费用。

## 5. 验收证据与复跑

以下是交接前已有记录，本次整理文档没有重新执行转写或整套回归。

| 版本 | 已有结果 |
|---|---|
| `eca947c` | macOS 全量 547 项通过，跳过 1 项 Windows 专用测试。含 18 项转写测试。另有 12 组 Edge 浏览器回归、Chrome 转写专项、原生 WKWebView 回听、16 项无 Node 前端复验和 macOS Lite / Full 临时打包检查。 |
| `54eb564` | 设置入口追加验证。转写、日志和说明检查合计 27 项通过，Edge 测试覆盖设置直达、保存、带入、清除与四种窗口宽度。网页转写用模拟响应。没有在此提交上重跑全部 547 项。 |
| 尚无结果 | Filetrans 整体流程、千问正式接口真实转写及账单、邓州录音新一轮实测、该分支 Windows 验收。 |

当前 Mac 的本地证据在 `dist/asr/` 下，可核对 `all.log`、`settings-unit.log`、`browser-res`、`webkit.log`、`packages.log` 和 `settings-audit.log`。测试入口为[后台专项](../tests/test_transcription.py)和[浏览器专项](../tests/browser_transcription_e2e.py)。以下命令在本工作树根目录运行，使用现有虚拟环境、合成数据和模拟千问响应。

```bash
export PYTHONPATH="$PWD/src:$PWD"
export PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1
unset PAPER_RAG_CONFIG DASHSCOPE_API_KEY DASHSCOPE_WORKSPACE_ID
.venv/bin/python -B -m pytest -q tests/test_transcription.py tests/test_release_copy.py \
  tests/test_p2_ops_and_docs.py::test_p2_24_docs_consistency_and_changelog_compliance
PYTHONPATH="$PWD/dist/asr/ui:$PYTHONPATH" QA_BROWSER=msedge \
  .venv/bin/python -B dist/asr/browser.py tests.browser_transcription_e2e
.venv/bin/python -B -m pytest -q
```

`dist/asr/browser.py` 是这台 Mac 的本地辅助脚本。换机器后可按仓库回归流程准备 Playwright 和 Chromium，运行 `python -m tests.browser_transcription_e2e`。完整离线回归还需准备模型缓存。试用版启动检查可运行 `./dist/试用录音转写.command --check`，它会在试用目录准备配置和测试项目。若试用已打开，请保留用户当前窗口。

## 6. 后续路线

- **第三阶段**　获准的项目热词、批量与文件夹导入、局部重新识别、费用和用量核对。
- **第四阶段**　按需授权混元 Hy ASR 3.0 和豆包录音文件识别 2.0 核验存疑时段。按时间与说话人对照。助手只读获准的差异文字和必要上下文，研究者回听后决定，禁止按模型票数自动改稿。
- **第五阶段**　获准的真实田野材料评测、macOS 与 Windows 集成回归、备份迁移、原件与隐私保护、安装包核验。大规模双人标注等功能稳定后再做。发布单独安排。
