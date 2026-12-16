"""Build a Windows development handover ZIP with offline models and no runtime config.

Code itself is synced via `git clone`; this archive carries what `.gitignore` excludes so a
Windows dev machine can skip the ~1.1 GB model download. HuggingFace cache symlinks are
dereferenced into real files (Windows-friendly layout) and the duplicate `blobs/` are skipped.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INTO_REPO = "把我里面的内容放进PaperRAG目录"
RULES_DIR = "可选_Antigravity全局规则"
GLOBAL_RULE = Path.home() / ".gemini/config/rules/paper-rag-writing.md"

QWEN_REL = Path("knowledge_base/.cache/qwen3-onnx")
QWEN_FILES = ("config.json", "tokenizer.json", "onnx/model_int8.onnx")
RERANK_REL = Path("knowledge_base/.cache/fastembed/models--onnx-community--bge-reranker-v2-m3-ONNX")
FASTEMBED_TAG = Path("knowledge_base/.cache/fastembed/CACHEDIR.TAG")

README_TXT = """================================================================
  PaperRAG — Windows 适配开发移交包（{date}）
================================================================

本包提供两个本地离线模型（约 1.1 GB）。首次安装时从 Git 仓库中的 config.example.toml 生成配置。
代码请一律通过 Git 同步，不要用压缩包来回拷贝。

一、在 Windows 上拉取代码
  git clone https://github.com/xiayu9673/PaperRAG.git D:\\PaperRAG

二、放入本包内容（务必在运行 install.ps1 之前）
  把「{into}」文件夹里的【全部内容】复制到 D:\\PaperRAG\\ 下，合并后应为：
    D:\\PaperRAG\\knowledge_base\\.cache\\qwen3-onnx\\onnx\\model_int8.onnx
    D:\\PaperRAG\\knowledge_base\\.cache\\fastembed\\models--onnx-community--bge-reranker-v2-m3-ONNX\\...
  安装脚本保留已有 config.toml。请合并目录内容，避免整夹替换。

三、安装与启动
  cd D:\\PaperRAG
  powershell -NoProfile -ExecutionPolicy Bypass -File .\\install.ps1
  → 第 4 步应提示「检测到本地离线模型缓存已完整存在，跳过联网下载」。
  后台运行日志位于：          D:\\PaperRAG\\knowledge_base\\.index\\studio.log
  开发调试时可前台启动后端：  .\\.venv\\Scripts\\paper-rag-studio.exe
  运行测试：                  uv sync --python 3.12 ; .\\.venv\\Scripts\\python -m pytest -q

四、让新电脑上的 AI 助手接续上下文
  新对话开头引用：@docs/PROJECT_CONTEXT.md
  建议先读 docs/DESIGN_PRINCIPLES.md、docs/WINDOWS_TEST_GUIDE.md 和 {changelog}。

五、（可选）Antigravity 全局写作规则
  若该电脑也用 Antigravity 借知识库写论文，把「{rules}」里的 paper-rag-writing.md
  复制到 %USERPROFILE%\\.gemini\\config\\rules\\ 。只做开发可忽略。

六、注意
  - 本包不含其他机器的挂载路径。如需挂载 Windows 目录，
    可在软件「挂载外部目录」中重新添加。
  - API 密钥（SoMark OXR / DeepSeek 等）未随包携带，请在软件「扩展与设置」中重新填写。
  - 知识库资料与索引（knowledge_base\\theory、primary、.index）未包含：
    Mac 索引存的是 Mac 绝对路径，到 Windows 需重新同步；测试资料请自行放几份进去。
"""


def _crlf_bom(text: str) -> bytes:
    return b"\xef\xbb\xbf" + text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def handover_readme(root: Path, date: str) -> str:
    latest = max((root / "docs").glob("CHANGELOG_*.md"), default=None)
    changelog = f"docs/{latest.name}" if latest else "docs/ 下最新的更新日志"
    return README_TXT.format(date=date, into=INTO_REPO, rules=RULES_DIR, changelog=changelog)


def _model_files(root: Path) -> list[tuple[Path, str]]:
    """Return (real_file, arc_rel) pairs with symlinks dereferenced and blobs/ skipped."""
    items: list[tuple[Path, str]] = []
    for rel in QWEN_FILES:
        items.append(((root / QWEN_REL / rel), (QWEN_REL / rel).as_posix()))
    base = root / RERANK_REL
    for p in sorted(base.rglob("*")):
        rel_parts = p.relative_to(base).parts
        if rel_parts[0] in {"blobs", ".locks"} or p.is_dir():
            continue
        items.append((p.resolve(), (RERANK_REL / p.relative_to(base)).as_posix()))
    if (root / FASTEMBED_TAG).is_file():
        items.append((root / FASTEMBED_TAG, FASTEMBED_TAG.as_posix()))
    missing = [str(f) for f, _ in items if not f.is_file()]
    if missing:
        raise FileNotFoundError(f"模型文件缺失：{missing}")
    return items


def build_handover_zip(output_zip: Path, project_root: Path = PROJECT_ROOT) -> dict[str, Any]:
    root = project_root.resolve()
    out = output_zip.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    date = datetime.now().strftime("%Y-%m-%d")
    count = 0
    with ZipFile(out, "w", allowZip64=True) as zf:

        def put(arc: str, data: bytes) -> None:
            nonlocal count
            zf.writestr(arc, data, compress_type=ZIP_DEFLATED, compresslevel=6)
            count += 1

        put("必读_Windows开发移交说明.txt", _crlf_bom(handover_readme(root, date)))
        if GLOBAL_RULE.is_file():
            put(f"{RULES_DIR}/paper-rag-writing.md", GLOBAL_RULE.read_bytes())
        for real, arc in _model_files(root):
            ctype = ZIP_STORED if real.suffix == ".onnx" else ZIP_DEFLATED
            zf.write(real, f"{INTO_REPO}/{arc}", compress_type=ctype)
            count += 1
    return {"output_zip": out, "file_count": count, "size_bytes": out.stat().st_size}


def main(argv: list[str] | None = None) -> None:
    default = Path.home() / "Desktop" / f"PaperRAG_Windows_Dev_Handover_{datetime.now():%Y%m%d}.zip"
    parser = argparse.ArgumentParser(description="Build Windows dev handover ZIP with offline models.")
    parser.add_argument("-o", "--output", default=str(default))
    args = parser.parse_args(argv)
    res = build_handover_zip(Path(args.output).expanduser())
    print(f"Created: {res['output_zip']}")
    print(f"Files: {res['file_count']} | Size: {res['size_bytes'] / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
