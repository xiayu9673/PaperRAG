"""Build a clean, privacy-safe lightweight Windows distribution ZIP for Stage-3 Win11 testing."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_ROOT = "PaperRAG_Windows_Lite"

README_WIN_TEST_TXT = """================================================================
  个人rag知识库 (Paper RAG Studio) — Windows 10/11 轻量体验与测试说明
================================================================

感谢帮忙测试！本压缩包仅包含干净程序源码与安装向导（不含任何个人知识库、API 密钥或测试缓存）。

一、安装前准备（必看）
1. 请先把整个压缩包【全部解压】到一个常驻目录（例如 D:\\PaperRAG 或 桌面/文档 下的文件夹）。
   ⚠️ 切勿直接在压缩包预览窗口里双击运行！
2. 保持联网：首次安装会自动下载 Python 3.12 运行环境、依赖及约 1.1 GB 本地离线 AI 模型
   （已内置国内高速镜像兜底，装完即可完全离线运行）。

二、一键安装步骤
1. 打开解压后的文件夹，双击【双击安装_Windows.bat】。
2. 如 Windows Defender SmartScreen 弹出“Windows 已保护你的电脑”：
   请点击【更多信息】→【仍要运行】。
3. 若本机未预装微软 VC++ 运行库，脚本会自动弹出微软官方安装权限提示，点击【是】即可。
4. 全程无需手动敲任何命令，等待约 2~5 分钟完成后，桌面会生成带卷轴图标的
   【个人rag知识库】快捷方式，并自动弹出独立软件窗口。

三、十分钟重点复核清单
[1] 桌面生成展开卷轴图标“个人rag知识库”，独立窗口直接显示中文工作台界面；
[2] 在任意子库点击“在 资源管理器 打开”，能正确弹出对应文件夹；
[3] 上传或新建一个测试 .txt/.md 文件后删除，确认提示为“移入回收站”且桌面回收站可见该文件；
[4] 在一手资料库点击“挂载外部目录 → 选择文件夹…”，确认弹出系统原生选择框且路径填入正常；
[5] 关掉窗口并【重启一次电脑】，开机登录后直接双击桌面“个人rag知识库”图标，确认可 2 秒内秒开；
[6] （可选）在 Edge / Chrome 扩展管理开启“开发者模式”并加载本目录下的 browser_extension 文件夹，
    打开知网论文页测试抓取并接管下载目录后自动移入回收站。

四、如果遇到问题如何反馈
- 请直接截图黑框报错信息；
- 如软件窗口提示无法连接，可将目录内 knowledge_base\\.index\\studio.log 文件一并发回，谢谢！
"""

_EXCLUDE_NAMES = {"__pycache__", ".DS_Store", ".git", ".venv", ".pytest_cache"}
_EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log"}


def _to_crlf_bytes(text: str) -> bytes:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    return normalized.encode("utf-8")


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


def build_windows_lite_zip(
    output_zip: Path, project_root: Path = PROJECT_ROOT
) -> dict[str, Any]:
    """Package clean Windows distribution files (excluding private data/caches) into `output_zip`."""
    resolved_root = project_root.resolve()
    resolved_out = output_zip.resolve()
    resolved_out.parent.mkdir(parents=True, exist_ok=True)

    file_count = 0
    with ZipFile(resolved_out, "w", compression=ZIP_DEFLATED, compresslevel=6) as zf:
        def write_entry(arc_rel: str, data: bytes) -> None:
            nonlocal file_count
            zf.writestr(f"{ARCHIVE_ROOT}/{arc_rel}", data)
            file_count += 1

        # 1. Windows entry scripts (ensure CRLF and single UTF-8 BOM on install.ps1)
        bat_path = resolved_root / "双击安装_Windows.bat"
        write_entry(
            "双击安装_Windows.bat",
            _to_crlf_bytes(bat_path.read_text(encoding="utf-8-sig")),
        )

        ps1_path = resolved_root / "install.ps1"
        ps1_text = ps1_path.read_bytes().decode("utf-8-sig").lstrip("\ufeff")
        write_entry("install.ps1", b"\xef\xbb\xbf" + _to_crlf_bytes(ps1_text))

        # 2. Friendly Notepad-safe UTF-8 BOM + CRLF instruction file for testers
        write_entry(
            "必读_Windows体验与测试说明.txt",
            b"\xef\xbb\xbf" + _to_crlf_bytes(README_WIN_TEST_TXT),
        )

        # 3. Root docs and project manifests
        for name in ("安装与体验指南.md", "README.md", "LICENSE", "USAGE.md", "pyproject.toml", "uv.lock"):
            src_f = resolved_root / name
            if src_f.is_file():
                write_entry(name, src_f.read_bytes())

        # 4. Core package & browser extension
        for folder_name in ("src", "browser_extension"):
            folder = resolved_root / folder_name
            for f in _iter_dir_files(folder):
                rel = f.relative_to(resolved_root).as_posix()
                write_entry(rel, f.read_bytes())

        # 5. Selected Windows helper scripts only (exclude macOS script & generated .vbs)
        for script_rel in (
            "scripts/build_windows_app.py",
            "scripts/build_extension_icons.py",
        ):
            sf = resolved_root / script_rel
            if sf.is_file():
                write_entry(script_rel, sf.read_bytes())

        # 6. Essential user-facing docs
        for doc_rel in (
            "docs/WINDOWS_TEST_GUIDE.md",
            "docs/CHANGELOG_2026-12-11.md",
            "docs/CHANGELOG_2026-12-09.md",
            "docs/CHANGELOG_2026-12-08.md",
        ):
            df = resolved_root / doc_rel
            if df.is_file():
                write_entry(doc_rel, df.read_bytes())

    return {
        "output_zip": resolved_out,
        "file_count": file_count,
        "size_bytes": resolved_out.stat().st_size,
    }


def main(argv: list[str] | None = None) -> None:
    default_name = f"PaperRAG_Windows_Lite_{datetime.now().strftime('%Y%m%d')}.zip"
    parser = argparse.ArgumentParser(
        description="Build lightweight Windows distribution ZIP without private data."
    )
    parser.add_argument(
        "-o",
        "--output",
        default=str(Path.home() / "Desktop" / default_name),
        help="Destination .zip path (defaults to Desktop/PaperRAG_Windows_Lite_YYYYMMDD.zip).",
    )
    args = parser.parse_args(argv)
    res = build_windows_lite_zip(Path(args.output).expanduser())
    size_kb = res["size_bytes"] / 1024.0
    print(f"Created Windows Lite package: {res['output_zip']}")
    print(f"Files: {res['file_count']} | Size: {size_kb:.1f} KB")
    print("Privacy check: excluded config.toml, knowledge_base/, .venv/, .git/, *.log, *.vbs")


if __name__ == "__main__":
    main()
