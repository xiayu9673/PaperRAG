# PaperRAG v2.2.x 语音转录分支交接

交接日期为 2026 年 12 月 20 日。适用于本机独立工作树 `codex/qwen-asr-v2.2.x`，功能代码截止 `54eb564`。程序版本号仍为 `2.2.0`。

**当前状态**　第一至第四阶段全部功能，以及第五阶段本机离线数据保护加固回归与 macOS Lite / Full 临时安装包核验均已在本分支完成并通过验证，本分支已就绪待合并。「邓州 10 分钟访谈录音及多口音真实田野访谈的云端实测与账单核对（千问 Flash / Filetrans / 混元 / 豆包）」已列入主日志与语音工作日志待办事项，Windows 真机验收与正式发布仍另行安排。当前未调用真实云端接口，未操作其他工作树，未推送 GitHub 或对外发布。

## 1. 先找到正确的工作树

同一台 Mac 上优先打开下列目录。先确认分支和未提交改动，再决定接手方式。

```bash
cd "$HOME/.codex/worktrees/paperrag-asr-v2.2.x/PaperRAG"
git status --short --branch
git log -4 --oneline
git worktree list
git diff --stat 0fed105..54eb564
git ls-files --stage -- dist/asr/trial.py dist/试用录音转写.command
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
| [后台服务](../src/paper_rag/transcription/service.py) · [费用台账](../src/paper_rag/transcription/ledger.py) | `Draft` / `SegmentDraft` / `BatchDraft` 与 `Transcriptions` 管理单份、批量/整夹、局部重转和会话密钥；`ledger.py` 在 `.paper-rag-transcription/usage.ledger` 按模型和录音汇总预计/回报费用与重复请求风险。 |
| [音频处理](../src/paper_rag/transcription/audio.py) | `prepare`、`_cuts`、`Recording.clip`。临时转换成 16 kHz 单声道 PCM，按采样区间切分，用绝对位置换算毫秒。 |
| [千问 Flash](../src/paper_rag/transcription/qwen.py) · [千问 Filetrans](../src/paper_rag/transcription/filetrans.py) · [混元 3.0](../src/paper_rag/transcription/hunyuan.py) · [豆包 2.0](../src/paper_rag/transcription/doubao.py) · [交叉核验](../src/paper_rag/transcription/crosscheck.py) | Flash/Filetrans 负责主转写；混元（TC3 签名）与豆包（Flash 接口）独立授权核验存疑片段；`crosscheck.py` 保留无标点原话、按时间/发言人对齐、区分标点与实质分歧，并仅向助手发送获准差异原句（禁止多数票自动改稿）。 |
| [工作台路由](../src/paper_rag/web_server.py) | `POST /api/transcription/{action}` 复用当前资料库标识 `X-PaperRAG-Library`。保留本机请求限制、切库、项目占用、进程退出与任务清理处理。 |
| [设置与转写](../src/paper_rag/web/transcription.js) · [样式](../src/paper_rag/web/transcription.css) · [界面](../src/paper_rag/web/index.html) · [通知中心](../src/paper_rag/web/app.js) | `settings`、`open`、`confirmPlan`、`snapshot`、`action`。任务结果按项目、路径和稿件摘要值匹配会话内原录音。 |
| [原稿解析](../src/paper_rag/review_text.py) · [版本校验](../src/paper_rag/review_core.py) · [播放器](../src/paper_rag/web/review.js) | `parse_transcript_json`、`source_digest`、`restoreAudio`、`playTurn`、`followTurn`。沿用现有清洗记录、时间校准与原音播放器。 |
| [打包检查](../scripts/check_package.py) · [安装说明](../scripts/package_text.py) · [回归流程](../.github/workflows/ci.yml) | 新增模块时检查打包文件清单和浏览器用例，核对[发布说明模板](../.github/workflows/release.yml)。 |

现有接口按 `settings/configure`、`list`、`preview`、`cancel-preview`、`start`、`stop`、`discard` 分工。预览在 15 分钟后过期，启动要有确认和有效预览。外部只读挂载和「政策与档案」不能作为目标。改名、移除、换库与运行中任务需要互斥。

未完成结果写在项目下 `.paper-rag-transcription/<任务标识>.pending`，含访谈文字，不随标准备份迁移。正式 JSON 含 `sentences`、毫秒时间、说话人、定位精度和 `source`。当前保存分片原文、用量等必要字段，没有完整保存厂商原始响应。原音由用户保管。不要将密钥、音频、带签名地址或调试响应写进普通日志、索引或安装包。

## 4. 第二阶段落地记录与后续接手点

第二阶段 Filetrans 整段转写已正式落地至 [audio.py](../src/paper_rag/transcription/audio.py)、[filetrans.py](../src/paper_rag/transcription/filetrans.py)、[service.py](../src/paper_rag/transcription/service.py)、[review_text.py](../src/paper_rag/review_text.py)、[review.js](../src/paper_rag/web/review.js) 与 [transcription.js](../src/paper_rag/web/transcription.js)，原独立草稿目录 `dist/asr/phase2-draft/` 已移除。核心行为如下：

1. **任务身份与恢复**：`_identity` 纳入项目、录音指纹、边界、模式、模型、业务空间、预计说话人数与子库，向下兼容旧 Flash `.pending`。入口/解码/上传三处分别校验 `512 MB / 4 小时`（Flash）与 `2 GB / 12 小时 / 1 GB 临时上传`（Filetrans）；超 1 GB 整段 WAV 直接压缩为 48 kbps 单声道 AAC，避免双倍磁盘峰值。
2. **防重复计费状态机**：提交前落盘 `uncertain`，明确拒收（`400/401/403`）退回 `ready`，网络/超时/5xx 等不明响应锁定 `uncertain` 禁止自动重发；收到 `task_id` 后落盘 `submitted`，断网或重启后可通过 `resume-preview` 免重传直接续查原任务；区分停止上传、暂停本机查询（不承诺云端停止或免单）与放弃进度。
3. **时间码与同录音对比**：整段结果校验单文件子任务成功、单音轨、时长偏差 ≤ 1500 ms 与文字覆盖一致；个别缺失可靠时间码的句子保留原文并标为 `unlocated`，在回听页显式提示「未返回可靠时间码，请回听核对」。预览阶段扫描同项目已有转录稿的 `audio_sha256`，提示另存新稿不覆盖旧稿、避免重复计入研究资料。
4. **待授权实测（暂缓）**：待用户另行授权后，才用同一段 10 分钟邓州录音实测验证千问正式接口（含 `getPolicy` 在子业务空间下的实际域名行为、同时启用 `keep_dialect` 与 `diarization_enabled` 的真实方言效果、说话人边界、短答/否定/改口及实际账单）。

## 5. 验收证据与复跑

以下是交接前已有记录，本次整理文档没有重新执行转写或整套回归。

| 版本 | 已有结果 |
|---|---|
| `eca947c` | macOS 全量 547 项通过，跳过 1 项 Windows 专用测试。含 18 项转写测试。另有 12 组 Edge 浏览器回归、Chrome 转写专项、原生 WKWebView 回听、16 项无 Node 前端复验和 macOS Lite / Full 临时打包检查。 |
| `54eb564` | 设置入口追加验证。转写、日志和说明检查合计 27 项通过，Edge 测试覆盖设置直达、保存、带入、清除与四种窗口宽度。网页转写用模拟响应。没有在此提交上重跑全部 547 项。 |
| 第二阶段（`4d1f5cf`） | macOS 全量离线回归 560 项通过、1 项跳过（含 31 项转写专项），Edge 浏览器 E2E、UI 静态审计与试用启动器 `--check` 全部通过。 |
| 第三阶段（`f455389`） | macOS 全量离线回归 564 项通过、1 项跳过（含 35 项转写专项），Edge 浏览器 E2E、UI 静态审计与试用启动器 `--check` 全部通过。 |
| 第四阶段（`2d90362`） | macOS 全量离线回归 568 项通过、1 项跳过（含 39 项转写专项），Edge 浏览器 E2E、UI 静态审计与试用启动器 `--check` 全部通过。 |
| 第五阶段离线加固与打包（当前工作区） | macOS 全量离线回归 573 项通过、1 项跳过（含 44 项转写专项：新增弱网轮询重试、完整备份隔离、凭证撤销与切库清空、只读挂载全接口拒绝、运行中批量锁定项目改名/移除、临时目录零残留）；macOS Lite（157 项、1.07 MB）与 Full（169 项、830.47 MB）临时安装包通过 `check_package.py` 与隐私脱敏核验。 |
| 尚无结果 | 千问/混元/豆包正式接口真实转写及账单、邓州录音与真实田野材料评测、该分支 Windows 验收与正式发布。 |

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

- **第五阶段**　获准的真实田野材料评测、macOS 与 Windows 集成回归、备份迁移、原件与隐私保护、安装包核验。大规模双人标注等功能稳定后再做。发布单独安排。
