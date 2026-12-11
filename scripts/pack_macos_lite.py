"""Build a clean, privacy-safe lightweight macOS distribution ZIP for classmate testing."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_ROOT = "PaperRAG_macOS_Lite"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package_for_sharing import _sanitized_config_toml  # noqa: E402

README_MAC_TEST_TXT = """================================================================
  个人rag知识库 (Paper RAG Studio) — macOS 轻量体验与测试说明
================================================================

感谢帮忙测试！本压缩包仅包含干净程序源码与安装向导（不含任何个人知识库、API 密钥或测试缓存）。

一、安装前准备（必看）
1. 先把压缩包【完整解压】，再把解压出的 PaperRAG_macOS_Lite 文件夹移到一个常驻位置
   （推荐：~/Documents/PaperRAG_macOS_Lite）。安装后软件会一直从这里运行，
   请不要放在「下载」临时目录，也不要事后移动或删除它。
2. 保持联网：首次安装会自动下载 uv、Python 3.12 运行环境、依赖及约 1.1 GB 本地离线 AI 模型
   （国内网络会自动切换 hf-mirror.com 镜像，装完即可完全离线运行）。
3. 建议预留 ≥ 3 GB 磁盘空间；Apple Silicon（M 系列）体验最佳，Intel Mac 也可运行。

二、一键安装步骤
1. 打开文件夹，双击【双击安装.command】。
2. 如果 macOS 提示「无法打开 / 无法验证开发者」：
   - 方法 A：右键（或 Control + 点按）【双击安装.command】→ 选择「打开」→ 再点「打开」；
   - 方法 B（macOS 15 及以上若方法 A 无效）：打开「系统设置 → 隐私与安全性」，
     在页面下方找到被拦截的「双击安装.command」，点击【仍要打开】并输入开机密码；
   - 方法 C（终端）：打开「终端」，输入下面一行后回车（把路径换成你的实际位置）：
       cd ~/Documents/PaperRAG_macOS_Lite && xattr -dr com.apple.quarantine . && ./install.sh
3. 若系统弹出「安装 Xcode 命令行开发者工具」窗口，点【安装】即可（用于本地离线 OCR，约 5~10 分钟）。
4. 全程无需手动输入其他命令，等待约 3~10 分钟（主要取决于模型下载速度）。
   完成后桌面会出现【个人rag知识库.app】并自动打开独立软件窗口。

三、十分钟体验与复核清单
[1] 桌面生成「个人rag知识库」图标，双击后独立窗口显示中文工作台界面；
[2] 左侧「理论文献库 → 核心理论」拖入 1~2 篇论文 PDF，确认能自动同步、显示片段数；
[3] 切到「混合检索测试台」（或按 ⌘K）搜索一个关键词，点击命中片段可定位原文页码；
[4] 在任意子库点「在 Finder 打开」，能正确弹出对应文件夹；删除一个测试文件，确认进入废纸篓；
[5] （可选）上传一份纯扫描 PDF，在右侧抽屉试用「离线 OCR（本地隐私）」；
[6] （可选）关掉窗口并重启电脑，登录后直接双击桌面图标，确认 2 秒内秒开；
[7] （可选）Chrome / Edge 打开「扩展程序 → 开发者模式 → 加载已解压的扩展程序」，
    选择本目录下 browser_extension 文件夹，打开一篇知网论文页测试一键采集入库。
更多玩法见同目录《安装与体验指南.md》与 USAGE.md。

四、如果遇到问题如何反馈
- 安装失败：请截图终端窗口里的红色报错（✕ 开头的行）发给我；
- 软件打不开或提示无法连接：请把 ~/Library/Logs/paper-rag-studio.log
  （Finder 中按 ⌘⇧G 粘贴该路径）以及 本目录/knowledge_base/.index/studio.log 一并发回；
- 也欢迎反馈任何「看不懂、不顺手、想要的功能」，谢谢！

五、如何卸载
1. 在终端执行：launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/local.*.paper-rag-studio.plist
   然后删除 ~/Library/LaunchAgents/ 下对应的 local.<用户名>.paper-rag-studio.plist；
2. 删除桌面（或「应用程序」中）的「个人rag知识库.app」；
3. 删除整个 PaperRAG_macOS_Lite 文件夹（注意：其中 knowledge_base 是你导入的资料，请先备份）。
"""

_EXCLUDE_NAMES = {"__pycache__", ".DS_Store", ".git", ".venv", ".pytest_cache"}
_EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log", ".vbs"}

_TOP_FILES = ("安装与体验指南.md", "README.md", "LICENSE", "USAGE.md", "pyproject.toml", "uv.lock")
_EXECUTABLES = ("install.sh", "双击安装.command")
_DIRS = ("src", "browser_extension")
_SCRIPTS = (
    "scripts/build_macos_app.py",
    "scripts/build_extension_icons.py",
    "scripts/package_for_sharing.py",
)
_KB_READMES = ("knowledge_base/theory/_README.md", "knowledge_base/primary/_README.md")
_DOCS = ("docs/CHANGELOG_2026-12-11.md", "docs/CHANGELOG_2026-12-09.md", "docs/CHANGELOG_2026-12-08.md")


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
        if p.suffix.lower() in _EXCLUDE_SUFFIXES:
            continue
        files.append(p)
    return files


def build_macos_lite_zip(output_zip: Path, project_root: Path = PROJECT_ROOT) -> dict[str, Any]:
    """Package clean macOS distribution files (excluding private data/caches) into `output_zip`."""
    root = project_root.resolve()
    out = output_zip.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    file_count = 0
    with ZipFile(out, "w", compression=ZIP_DEFLATED, compresslevel=6) as zf:

        def write_entry(arc_rel: str, data: bytes, mode: int = 0o644) -> None:
            nonlocal file_count
            info = ZipInfo(f"{ARCHIVE_ROOT}/{arc_rel}", date_time=datetime.now().timetuple()[:6])
            info.compress_type = ZIP_DEFLATED
            info.create_system = 3  # Unix, so Archive Utility honours permission bits
            info.external_attr = (0o100000 | mode) << 16
            zf.writestr(info, data)
            file_count += 1

        # 1. Entry scripts with executable bit (LF line endings required by bash)
        for name in _EXECUTABLES:
            text = (root / name).read_text(encoding="utf-8").replace("\r\n", "\n")
            write_entry(name, text.encode("utf-8"), 0o755)

        # 2. Tester instructions
        write_entry("必读_macOS体验与测试说明.txt", README_MAC_TEST_TXT.encode("utf-8"))

        # 3. Sanitized config (no personal mounts, API keys or user paths)
        cfg = root / "config.toml"
        if cfg.is_file():
            write_entry("config.toml", _sanitized_config_toml(cfg).encode("utf-8"))

        # 4. Root docs, manifests, helper scripts, KB starter readmes, changelog
        for rel in (*_TOP_FILES, *_SCRIPTS, *_KB_READMES, *_DOCS):
            f = root / rel
            if f.is_file():
                write_entry(rel, f.read_bytes())

        # 5. Core package & browser extension
        for folder_name in _DIRS:
            for f in _iter_dir_files(root / folder_name):
                write_entry(f.relative_to(root).as_posix(), f.read_bytes())

    return {"output_zip": out, "file_count": file_count, "size_bytes": out.stat().st_size}


def main(argv: list[str] | None = None) -> None:
    default_name = f"PaperRAG_macOS_Lite_{datetime.now().strftime('%Y%m%d')}.zip"
    parser = argparse.ArgumentParser(description="Build lightweight macOS distribution ZIP without private data.")
    parser.add_argument(
        "-o",
        "--output",
        default=str(Path.home() / "Desktop" / default_name),
        help="Destination .zip path (defaults to Desktop/PaperRAG_macOS_Lite_YYYYMMDD.zip).",
    )
    args = parser.parse_args(argv)
    res = build_macos_lite_zip(Path(args.output).expanduser())
    print(f"Created macOS Lite package: {res['output_zip']}")
    print(f"Files: {res['file_count']} | Size: {res['size_bytes'] / 1024.0:.1f} KB")
    print("Privacy check: excluded knowledge_base data, .venv/, .git/, *.log; config.toml sanitized")


if __name__ == "__main__":
    main()
