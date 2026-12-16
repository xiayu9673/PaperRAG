"""Build clean, privacy-safe macOS distribution ZIPs (Lite or Full with offline models)."""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_ROOT = "PaperRAG_macOS_Lite"
FULL_ARCHIVE_ROOT = "PaperRAG_macOS_Full"

_SRC_DIR = PROJECT_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from paper_rag.model_cache import default_cache_status  # noqa: E402

DEFAULT_CONFIG_TOML = """# paper-rag 全局配置文件
# 相对路径均以本配置文件所在目录为基准；也可填写任意绝对路径（支持 ~）。

[paths]
theory_dir = "knowledge_base/theory"
primary_dir = "knowledge_base/primary"
index_dir = "knowledge_base/.index"
model_cache_dir = "knowledge_base/.cache"

[embedding]
model_name = "Qwen/Qwen3-Embedding-0.6B"
idle_unload_seconds = 900

[chunking.theory]
chunk_size = 750
chunk_overlap = 120

[chunking.primary]
chunk_size = 550
chunk_overlap = 100

[retrieval]
vector_weight = 0.65
bm25_weight = 0.35
rrf_k = 60

[reranker]
enabled = true
model_name = "BAAI/bge-reranker-v2-m3-int8"
candidate_multiplier = 3
idle_unload_seconds = 900

[parsing]
long_pdf_threshold_pages = 50
pdf_batch_pages = 30

[oxr]
base_url = "https://free-oxr.somark.cn"
api_key = ""
batch_pages = 20
timeout_seconds = 180

[llm]
provider = "deepseek"
base_url = "https://api.deepseek.com/v1"
api_key = ""
model = "deepseek-chat"
timeout_seconds = 120

[primary_projects]
# 可在此挂载外部论文工作区的一手资料目录（只读索引，不复制也不修改原文件）。
# 示例：
# village_2026 = "/Users/你的用户名/Documents/paper-village/02_fieldwork"
"""

STARTER_THEORY_README = """# 理论文献库（Global Theory Literature KB）

将跨论文复用的理论文献、学术论文、专著章节、文献笔记放入本目录（支持 `.pdf`、`.docx`、`.md`、`.markdown`、`.txt`）。

- **自动主题标签**：你可以在本目录下按领域/流派建立子文件夹（如 `制度理论/`、`基层治理/`、`研究方法/`），子文件夹路径会自动记录为 `topic` 标签，检索时可按主题筛选。
- **增量同步**：放入或删除文件后，在 Antigravity / Claude 对话中说“同步一下理论知识库”，或在终端执行 `paper-rag sync --kb theory`。
- **说明文件忽略**：说明文件（`_README.md`、`README.md`）以及隐藏文件、Word 临时锁文件（`~$*`）不会进入索引。
"""

STARTER_PRIMARY_README = """# 一手资料库（Project-Scoped Primary Sources KB）

本目录按**论文项目分区**存放田野转录稿、访谈记录、档案文献、政策原文、田野笔记等一手素材（支持 `.pdf`、`.docx`、`.md`、`.markdown`、`.txt`）。

- **每个子目录 = 一个独立的论文项目分区**：例如 `primary/default/`、`primary/paper_village_2026/`。写作某篇论文时，大模型只检索对应 `project` 下的素材，绝不跨论文串库。
- **支持挂载外部论文工作区**：若你在别处创建了论文工作区，无需复制访谈稿，可在桌面软件或命令行只读挂载索引，原始文件永久保持原位不被改动。
- **原话只读保护**：入库索引严格保留原始文本，不做改写或润色。
"""

README_MAC_TEST_TXT = """================================================================
  个人rag知识库 (Paper RAG Studio) — macOS 轻量版（Lite）上手指南
================================================================

本压缩包为正式发行轻量版（Lite），仅包含纯净程序源码与一键安装向导（不含任何个人知识库、
API 密钥或本地缓存），适合已有离线模型缓存的老用户覆盖升级，或希望按需联网拉取模型的用户。
※ 首次安装且希望 1~2 分钟开箱即用的研究者，建议优先选择内置离线模型的「完整离线版（Full）」。

一、安装前准备（必看）
1. 先把压缩包【完整解压】，再将解压出的 PaperRAG_macOS_Lite 文件夹移至常驻目录
   （推荐：~/Documents/PaperRAG_macOS_Lite）。安装后软件会持续从该目录运行，
   请勿留在「下载」临时目录，也不要事后随意移动或删除。
2. 保持联网：首次在全新目录安装会自动准备 uv、Python 3.12 运行环境、依赖及约 1.1 GB 本地离线 AI 模型
   （自动适配国内 hf-mirror.com 镜像，装完后基础检索与管理即可完全离线运行）。
   ※ 若是覆盖升级已有目录，安装程序会自动复用原有 knowledge_base 资料、索引与模型缓存。
3. 建议预留 ≥ 3 GB 磁盘空间；Apple Silicon（M 系列）体验最佳，Intel Mac 同样支持。

二、一键安装步骤
1. 打开文件夹，双击【双击安装.command】。
2. 如果 macOS 提示「无法打开 / 无法验证开发者」：
   - 方法 A：右键（或 Control + 点按）【双击安装.command】→ 选择「打开」→ 再点「打开」；
   - 方法 B（macOS 15 及以上若方法 A 无效）：打开「系统设置 → 隐私与安全性」，
     在页面下方找到被拦截的「双击安装.command」，点击【仍要打开】并输入开机密码；
   - 方法 C（终端）：打开「终端」，执行下面命令（路径替换为你的实际位置）：
       cd ~/Documents/PaperRAG_macOS_Lite && xattr -dr com.apple.quarantine . && ./install.sh
3. 若系统弹出「安装 Xcode 命令行开发者工具」窗口，点【安装】即可（用于本地离线 OCR；不需要也可跳过）。
4. 全程无需手动输入其他命令，等待约 3~10 分钟（主要取决于模型下载速度）。
   完成后桌面与「应用程序」（或 ~/Applications）会出现【个人rag知识库.app】并自动打开独立工作台窗口。

三、快速上手指南
[1] 启动工作台：双击【个人rag知识库.app】，独立窗口进入本地中文知识库工作台；
[2] 导入文献与资料：将 PDF / DOCX / Markdown / TXT 拖入左侧「理论文献库」或「一手资料库」，
    系统自动完成增量同步与语义+关键词混合索引；
[3] 检索与原文定位：切到「文献与资料检索」（或按 ⌘K）输入研究关键词，点击命中片段即可定位原书页码与上下文；
[4] 目录管理与只读挂载：支持在 Finder 打开子库、安全删除移入废纸篓，以及对外部论文工作区执行
    「只读挂载」（不复制、不改写原始田野/访谈文件）；
[5] 浏览器一键采集（可选）：在 Chrome / Edge 打开「扩展程序 → 开发者模式 → 加载已解压的扩展程序」，
    选择本目录下 browser_extension 文件夹。升级后请重新加载插件。
    打开知网、万方、维普或 Google Scholar 后，点击工具栏中的插件。检索页可逐篇选择，
    核对题录后保存可用的 PDF 或题录卡。浏览新闻或公告时可点「保存网页快照」，
    在资料详情中查看或下载当时的静态网页。
更多进阶用法（MCP 接入 AI 助手、Zotero/RIS 整夹导入、扫描件 OCR/OXR、按需 AI 摘要）见同目录《安装与体验指南.md》与 USAGE.md。

四、常见问题排查
- 安装中断或报错：请保留终端窗口中以 ✕ 开头的红色报错行以便定位；
- 软件无法打开或提示连接失败：请查看 ~/Library/Logs/paper-rag-studio.log
  （在 Finder 中按 ⌘⇧G 粘贴该路径）以及 本目录/knowledge_base/.index/studio.log。

五、升级与卸载
- 升级时请合并新旧目录的内容，保留原目录的 config.toml 和 knowledge_base，切勿整夹替换。
  在原目录双击【双击安装.command】。安装器仅在缺少 config.toml 时从 config.example.toml 创建配置。
- 完全卸载：
  1. 在终端执行：launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/local.*.paper-rag-studio.plist
     随后删除 ~/Library/LaunchAgents/ 下对应的 local.<用户名>.paper-rag-studio.plist；
  2. 删除桌面及「应用程序」（或 ~/Applications）中的「个人rag知识库.app」；
  3. 备份个人资料后，删除整个 PaperRAG_macOS_Lite 文件夹（其中 knowledge_base 存放着你导入的文献与资料）。
"""

README_MAC_FULL_TXT = """================================================================
  个人rag知识库 (Paper RAG Studio) — macOS 完整离线版（Full）上手指南
================================================================

本压缩包为正式发行完整离线版（Full，推荐首次安装），已内置约 1.1 GB 经完整性校验的双本地离线 AI 模型
（Qwen3-Embedding-0.6B INT8 + BGE-Reranker-v2-m3 INT8），不含任何个人知识库、API 密钥或本地缓存。
※ 后续版本增量升级时，老用户也可选用体积更小的「轻量版（Lite）」复用本机已有模型缓存。

一、安装前准备（必看）
1. 先把压缩包【完整解压】，再将解压出的 PaperRAG_macOS_Full 文件夹移至常驻目录
   （推荐：~/Documents/PaperRAG_macOS_Full）。安装后软件会持续从该目录运行，
   请勿留在「下载」临时目录，也不要事后随意移动或删除。
2. 首次安装仅需准备 Python 3.12 与轻量运行时依赖，安装向导会自动校验内置模型并跳过 1.1 GB 联网下载，
   全程约 1~2 分钟即可装完并完全离线运行。
3. 建议预留 ≥ 3 GB 磁盘空间；Apple Silicon（M 系列）体验最佳，Intel Mac 同样支持。

二、一键安装步骤
1. 打开文件夹，双击【双击安装.command】。
2. 如果 macOS 提示「无法打开 / 无法验证开发者」：
   - 方法 A：右键（或 Control + 点按）【双击安装.command】→ 选择「打开」→ 再点「打开」；
   - 方法 B（macOS 15 及以上若方法 A 无效）：打开「系统设置 → 隐私与安全性」，
     在页面下方找到被拦截的「双击安装.command」，点击【仍要打开】并输入开机密码；
   - 方法 C（终端）：打开「终端」，执行下面命令（路径替换为你的实际位置）：
       cd ~/Documents/PaperRAG_macOS_Full && xattr -dr com.apple.quarantine . && ./install.sh
3. 若系统弹出「安装 Xcode 命令行开发者工具」窗口，点【安装】即可（用于本地离线 OCR；不需要也可按提示输入 s 跳过）。
4. 等待约 1~2 分钟完成后，桌面与「应用程序」（或 ~/Applications）会出现【个人rag知识库.app】并自动打开独立工作台窗口。

三、快速上手指南
[1] 启动工作台：双击【个人rag知识库.app】，独立窗口进入本地中文知识库工作台；
[2] 导入文献与资料：将 PDF / DOCX / Markdown / TXT 拖入左侧「理论文献库」或「一手资料库」，
    系统自动完成增量同步与语义+关键词混合索引；
[3] 检索与原文定位：切到「文献与资料检索」（或按 ⌘K）输入研究关键词，点击命中片段即可定位原书页码与上下文；
[4] 目录管理与只读挂载：支持在 Finder 打开子库、安全删除移入废纸篓，以及对外部论文工作区执行
    「只读挂载」（不复制、不改写原始田野/访谈文件）；
[5] 浏览器一键采集（可选）：在 Chrome / Edge 打开「扩展程序 → 开发者模式 → 加载已解压的扩展程序」，
    选择本目录下 browser_extension 文件夹。升级后请重新加载插件。
    打开知网、万方、维普或 Google Scholar 后，点击工具栏中的插件。检索页可逐篇选择，
    核对题录后保存可用的 PDF 或题录卡。浏览新闻或公告时可点「保存网页快照」，
    在资料详情中查看或下载当时的静态网页。
更多进阶用法（MCP 接入 AI 助手、Zotero/RIS 整夹导入、扫描件 OCR/OXR、按需 AI 摘要）见同目录《安装与体验指南.md》与 USAGE.md。

四、常见问题排查
- 安装中断或报错：请保留终端窗口中以 ✕ 开头的红色报错行以便定位；
- 软件无法打开或提示连接失败：请查看 ~/Library/Logs/paper-rag-studio.log
  （在 Finder 中按 ⌘⇧G 粘贴该路径）以及 本目录/knowledge_base/.index/studio.log。

五、升级与卸载
- 升级时请合并新旧目录的内容，保留原目录的 config.toml 和 knowledge_base，切勿整夹替换。
  在原目录双击【双击安装.command】。安装器仅在缺少 config.toml 时从 config.example.toml 创建配置。
- 完全卸载：
  1. 在终端执行：launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/local.*.paper-rag-studio.plist
     随后删除 ~/Library/LaunchAgents/ 下对应的 local.<用户名>.paper-rag-studio.plist；
  2. 删除桌面及「应用程序」（或 ~/Applications）中的「个人rag知识库.app」；
  3. 备份个人资料后，删除整个 PaperRAG_macOS_Full 文件夹（其中 knowledge_base 存放着你导入的文献与资料）。
"""

_EXCLUDE_NAMES = {"__pycache__", ".DS_Store", ".git", ".venv", ".pytest_cache"}
_EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log", ".vbs"}
_MODEL_EXCLUDE_DIRS = {".locks", ".cache", "blobs"}
_MODEL_EXCLUDE_SUFFIXES = {".log", ".tmp", ".incomplete", ".lock"}

_TOP_FILES = (
    "安装与体验指南.md",
    "README.md",
    "LICENSE",
    "USAGE.md",
    "pyproject.toml",
    "uv.lock",
)
_EXECUTABLES = ("install.sh", "双击安装.command")
_DIRS = ("src", "browser_extension")
_SCRIPTS = (
    "scripts/build_macos_app.py",
    "scripts/build_extension_icons.py",
    "scripts/package_for_sharing.py",
)
_KB_STARTER_READMES = (
    ("knowledge_base/theory/_README.md", STARTER_THEORY_README),
    ("knowledge_base/primary/_README.md", STARTER_PRIMARY_README),
)

_MODEL_WHITELIST_DIRS = (
    Path("knowledge_base/.cache/qwen3-onnx"),
    Path("knowledge_base/.cache/fastembed/models--onnx-community--bge-reranker-v2-m3-ONNX"),
)
_MODEL_OPTIONAL_FILES = (
    Path("knowledge_base/.cache/fastembed/CACHEDIR.TAG"),
)


def _sanitize_config_text(raw: str) -> str:
    """Strip personal mounts, API keys, and local user paths from a TOML config string."""
    out_lines: list[str] = []
    in_primary_projects = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_primary_projects = stripped == "[primary_projects]"
            out_lines.append(line)
            continue
        if in_primary_projects and stripped and not stripped.startswith("#"):
            continue
        sanitized = re.sub(r'^(\s*api_key\s*=\s*)(["\']).*\2', r'\1""', line)
        out_lines.append(re.sub(r"/Users/[^/\s\"']+", "/Users/你的用户名", sanitized))
    return "\n".join(out_lines) + "\n"


def _resolve_clean_config_toml(root: Path) -> str:
    """Build the example template without ever reading the user's live configuration."""
    example_cfg = root / "config.example.toml"
    if example_cfg.is_file():
        return _sanitize_config_text(example_cfg.read_text(encoding="utf-8"))
    return DEFAULT_CONFIG_TOML


def _iter_dir_files(base_dir: Path) -> list[Path]:
    files: list[Path] = []
    if not base_dir.is_dir():
        return files
    for p in sorted(base_dir.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(base_dir).parts
        if any(part in _EXCLUDE_NAMES or part.endswith(".egg-info") for part in rel_parts):
            continue
        if p.name in _EXCLUDE_NAMES or p.suffix.lower() in _EXCLUDE_SUFFIXES:
            continue
        files.append(p)
    return files


def _iter_model_files(root: Path) -> list[tuple[Path, str]]:
    """Collect whitelisted offline model files (excluding blobs/, .locks/, user caches)."""
    items: list[tuple[Path, str]] = []
    for rel_dir in _MODEL_WHITELIST_DIRS:
        base_dir = root / rel_dir
        if not base_dir.is_dir():
            continue
        for p in sorted(base_dir.rglob("*")):
            if not p.is_file():
                continue
            rel_inside = p.relative_to(base_dir)
            if any(part in _MODEL_EXCLUDE_DIRS or part in _EXCLUDE_NAMES for part in rel_inside.parts):
                continue
            if p.name in _EXCLUDE_NAMES or p.suffix.lower() in _MODEL_EXCLUDE_SUFFIXES:
                continue
            # Resolve symlinks so cross-platform archives store real regular files without blob duplication.
            real_path = p.resolve()
            if not real_path.is_file():
                continue
            items.append((real_path, (rel_dir / rel_inside).as_posix()))
    for rel_file in _MODEL_OPTIONAL_FILES:
        f = root / rel_file
        if f.is_file():
            items.append((f.resolve(), rel_file.as_posix()))
    return items


def _collect_changelogs(root: Path) -> list[Path]:
    docs_dir = root / "docs"
    if not docs_dir.is_dir():
        return []
    return sorted(p for p in docs_dir.glob("CHANGELOG_*.md") if p.is_file())


def build_macos_lite_zip(
    output_zip: Path,
    project_root: Path = PROJECT_ROOT,
    include_models: bool = False,
) -> dict[str, Any]:
    """Package clean macOS distribution files (Lite or Full with offline models) into `output_zip`."""
    root = project_root.resolve()
    out = output_zip.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    archive_root = FULL_ARCHIVE_ROOT if include_models else ARCHIVE_ROOT
    model_items: list[tuple[Path, str]] = []
    if include_models:
        cache_dir = root / "knowledge_base" / ".cache"
        status = default_cache_status(cache_dir)
        if not (status.get("qwen") and status.get("bge")):
            raise RuntimeError(
                f"离线模型缓存不完整（qwen={status.get('qwen')}, bge={status.get('bge')}），"
                "请先运行 `paper-rag warmup` 并通过 model_cache.py 校验后再打包 Full 版本。"
            )
        model_items = _iter_model_files(root)

    file_count = 0
    compress_level = 1 if include_models else 6
    with ZipFile(out, "w", compression=ZIP_DEFLATED, compresslevel=compress_level) as zf:
        now_tuple = datetime.now().timetuple()[:6]

        def _make_info(arc_rel: str, mode: int = 0o644) -> ZipInfo:
            info = ZipInfo(f"{archive_root}/{arc_rel}", date_time=now_tuple)
            info.compress_type = ZIP_DEFLATED
            info.create_system = 3  # Unix, so Archive Utility honours permission bits
            info.external_attr = (0o100000 | mode) << 16
            return info

        def write_entry(arc_rel: str, data: bytes, mode: int = 0o644) -> None:
            nonlocal file_count
            zf.writestr(_make_info(arc_rel, mode), data)
            file_count += 1

        def write_file_stream(arc_rel: str, src_path: Path, mode: int = 0o644) -> None:
            nonlocal file_count
            with src_path.open("rb") as sf, zf.open(_make_info(arc_rel, mode), "w") as df:
                shutil.copyfileobj(sf, df, 1024 * 1024)
            file_count += 1

        # 1. Entry scripts with executable bit (LF line endings required by bash)
        for name in _EXECUTABLES:
            text = (root / name).read_text(encoding="utf-8").replace("\r\n", "\n")
            write_entry(name, text.encode("utf-8"), 0o755)

        # 2. User instructions (tailored to Lite vs Full)
        readme_txt = README_MAC_FULL_TXT if include_models else README_MAC_TEST_TXT
        write_entry("必读_macOS体验与测试说明.txt", readme_txt.encode("utf-8"))

        # 3. Extraction happens before the installer can protect an existing config.toml.
        write_entry("config.example.toml", _resolve_clean_config_toml(root).encode("utf-8"))

        # 4. Root docs, manifests, helper scripts, changelogs
        for rel in (*_TOP_FILES, *_SCRIPTS):
            f = root / rel
            if f.is_file():
                write_entry(rel, f.read_bytes())

        for cf in _collect_changelogs(root):
            write_entry(cf.relative_to(root).as_posix(), cf.read_bytes())

        # 5. Starter KB _README.md files (falls back to built-in template in clean CI checkout)
        for rel, fallback_text in _KB_STARTER_READMES:
            f = root / rel
            data = f.read_bytes() if f.is_file() else fallback_text.encode("utf-8")
            write_entry(rel, data)

        # 6. Core package & browser extension
        for folder_name in _DIRS:
            for f in _iter_dir_files(root / folder_name):
                write_entry(f.relative_to(root).as_posix(), f.read_bytes())

        # 7. Optional validated offline ONNX models (Full edition only)
        if include_models:
            for real_path, rel_str in model_items:
                write_file_stream(rel_str, real_path, 0o644)

    return {
        "output_zip": out,
        "file_count": file_count,
        "size_bytes": out.stat().st_size,
        "mode": "full" if include_models else "lite",
        "archive_root": archive_root,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Build clean macOS distribution ZIP (Lite or Full with offline ONNX models)."
    )
    parser.add_argument(
        "-o",
        "--output",
        default="",
        help="Destination .zip path (defaults to Desktop/PaperRAG_macOS_<Lite|Full>_YYYYMMDD.zip).",
    )
    parser.add_argument(
        "--include-models",
        action="store_true",
        help="Bundle validated offline Qwen3-Embedding + BGE-Reranker models (~1.1 GB Full edition).",
    )
    args = parser.parse_args(argv)
    edition = "Full" if args.include_models else "Lite"
    default_name = f"PaperRAG_macOS_{edition}_{datetime.now().strftime('%Y%m%d')}.zip"
    output_path = Path(args.output).expanduser() if args.output else (Path.home() / "Desktop" / default_name)

    res = build_macos_lite_zip(output_path, include_models=args.include_models)
    size_str = (
        f"{res['size_bytes'] / (1024 * 1024):.1f} MB"
        if args.include_models
        else f"{res['size_bytes'] / 1024.0:.1f} KB"
    )
    print(f"Created macOS {edition} package: {res['output_zip']}")
    print(f"Files: {res['file_count']} | Size: {size_str}")
    if args.include_models:
        print(
            "Privacy check: bundled only validated qwen3-onnx & bge-reranker-v2-m3-ONNX; "
            "excluded user KB docs, .venv/, .git/, chrome_app_profile, *.log and config.toml"
        )
    else:
        print("Privacy check: excluded knowledge_base data, .venv/, .git/, *.log and config.toml")


if __name__ == "__main__":
    main()
