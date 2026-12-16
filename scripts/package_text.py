"""User-facing text shared by macOS and Windows distribution archives."""

from paper_rag import __version__


STARTER_THEORY_README = """# 理论文献库

在此整理可跨课题复用的论文、专著章节和阅读笔记。支持 PDF、DOCX、Markdown 和 TXT。文件夹对应子库，可在工作台按子库筛选。

直接在磁盘上增删或修改文件后，请在工作台点「立即增量同步双库」。只有同步成功的内容才会出现在检索结果中。网页快照的 Markdown 和 HTML 请一起保留。

本说明和隐藏文件不会进入检索结果。
"""

STARTER_PRIMARY_README = """# 一手资料库

每个项目使用一个独立文件夹。访谈转录、田野笔记、政策与档案等可在项目下分子库整理。检索时选定项目可缩小范围，跨库检索可能返回多个项目的资料。

已有独立目录可用「只读挂载外部目录」，文件留在原处。不要重复挂载同一目录或互相包含的目录。

本地检索和本地离线 OCR 在电脑上处理。生成 AI 摘要会发送题录和正文节选，云端 OXR 会上传整份 PDF，接入的 AI 助手可读取查询结果。处理一手资料前请核对授权。
"""


def package_guide(platform: str, *, full: bool) -> str:
    """Render the correct directory, launcher and upgrade advice for each ZIP."""
    mac = platform == "macOS"
    folder = f"PaperRAG_{platform}_{'Full' if full else 'Lite'}"
    launcher = "双击安装.command" if mac else "双击安装_Windows.bat"
    shortcut = "⌘K" if mac else "Ctrl+K"
    edition = "完整离线版（Full）" if full else "轻量版（Lite）"
    models = (
        "Full 内置约 1.1 GB 的本地检索模型，校验通过后跳过模型下载。已有模型时，升级也可选 Lite。"
        if full else
        "Lite 会复用已有模型。缺少时需联网下载约 1.1 GB 的检索模型，首次安装也可选内置模型的 Full。"
    )
    system = (
        "可使用 Chrome 或 Edge。若暂不使用本地离线 OCR，可按安装提示输入 s 跳过命令行开发者工具。"
        if mac else
        "Windows 10 / 11 推荐使用已有的 Edge。安装向导会准备本地 OCR，若需补装微软运行库，请核对发布者。"
    )
    recovery = "重新检查" if mac else "重试"
    cleanup = (
        "如需卸载，请先备份资料和配置，停用对应的登录后台，再移除桌面和「应用程序」中的快捷应用。"
        if mac else
        "如需卸载，请先备份资料和配置，停止本程序的后台，再移除桌面、开始菜单和启动文件夹中的快捷方式。"
    )
    return f"""个人rag知识库 v{__version__} · {platform} {edition}

一、先选安装方式

{models}
首次安装仍可能需要联网准备运行环境。安装时间取决于电脑和网络。
{system}

首次安装
1. 完整解压，将 {folder} 放在长期保留的位置。
2. 在文件夹中打开「{launcher}」。安装完成后双击桌面「个人rag知识库」即可使用。

从旧版升级
1. 等后台任务结束，关闭工作台窗口，备份 config.toml 和 knowledge_base，另行备份自定义资料目录。
2. 将 {folder} 里的内容合并到原安装目录，保留原配置、资料、索引和模型。请勿整夹替换。
3. 在原目录运行「{launcher}」。只有缺少 config.toml 时才从 config.example.toml 创建配置。
4. 用过 Chrome 或 Edge 插件的用户，请在每个浏览器的扩展管理页点「重新加载」。新版直接连接本机，无需配对码。

二、先试一份公开资料

1. 选中可写子库，拖入 PDF、DOCX、Markdown 或 TXT。等同步成功后，打开「文献与资料检索」，点「查看原文」核对高亮和上下文，可「复制原文及出处」。PDF 在摘录中高亮，请对照原页。{shortcut} 可打开全局检索。
2. 点「Zotero / RIS」可选整个导出文件夹。点「切分长 PDF」可录入原书印刷页码。已有田野资料目录可用「只读挂载外部目录」。
3. 打开「扩展与设置 → 浏览器文献采集」，从显示的 browser_extension 目录加载插件。在知网、万方、维普或 Google Scholar 核对题录并保存可用的 PDF。检索列表请先选一篇。
4. 在新闻、公告正文页点「保存网页快照」。同步后可检索正文，在资料详情回看或下载离线网页。联网补图会请求图片网站。
5. 在总览或子库记录缺口，补齐后勾选。遇到导入中断，先核对任务中的已保存和未完成项目，再重试。

6. 从「一手资料清洗」打开 Word、TXT 或 Markdown，关联本机录音。先试项目词表和本机检查。忠实校对稿确认后用于工作台检索和摘要，易读整理稿供阅读，原始转录稿保留。

三、哪些内容会离开本机

本地检索和本地离线 OCR 在本机处理。云端 SoMark OXR 会上传整份 PDF，逐页识别及重试可能增加费用。
「AI 模型接口」可选 DeepSeek、Google Gemini、Anthropic Claude 或 OpenAI 兼容服务。
单篇和批量 AI 摘要会发送题录和正文节选。批量任务默认跳过已有摘要。缺口诊断使用选题、题录、标签和已有缺口标题。默认附上已有 AI 摘要，手写备注需另行勾选。全面诊断必要时分批汇总，快速诊断只抽样请求一次。请先核对模型、服务地址、请求次数和费用。中断可重试未完成的步骤。
访谈清洗选外部 API 时先保存模型单价。选智能助手时使用清洗专用 MCP，按实际可用性启动或复制指令。两者均分批发送获准的访谈全文和选中的词条，录音留在本机。可随时停止后续请求，助手用量以客户端反馈为准。
从工作台启动 Codex 可选模型和思考强度。可选「自动识别待核验事实」，无需手填关键词。校对后到「执行记录」勾选、编辑候选。另行确认后才启动独立联网核验。请勿填写个人信息。在「一手资料清洗 → 执行记录」核对进度、助手用量和来源。
「MCP 接入」中的指令默认请求 12 个工具，手动配置默认只读，含 10 个工具。只读模式仍可返回资料原文。

四、遇到问题

若后台尚未就绪，请在启动窗口点「{recovery}」。移动了安装文件夹时，请在新位置重新运行安装程序。
{cleanup}
删除安装目录也会删除里面的资料。请确认备份可用，求助时不要发送密钥、配置文件或资料原文。
详细步骤见同目录的《安装与体验指南.md》、USAGE.md 和 browser_extension/README.md。
"""
