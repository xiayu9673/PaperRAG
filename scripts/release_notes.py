"""Build a GitHub release from its versioned changelog. No GitHub access needed."""
from __future__ import annotations

import os
from pathlib import Path
import re
from urllib.parse import urljoin


def release_log(root: Path, tag: str) -> Path:
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError(f"Invalid version tag: {tag}")
    logs = list((root / "docs").glob(f"CHANGELOG_*_{tag}.md"))
    if len(logs) != 1 or not logs[0].is_file() or logs[0].is_symlink():
        raise ValueError(f"Expected one release log for {tag}")
    return logs[0]


def render(root: Path, tag: str, repository: str) -> str:
    log = release_log(root, tag)
    text = log.read_text(encoding="utf-8-sig")
    if not re.search(rf"(?<![a-zA-Z0-9.]){re.escape(tag)}(?![\d.])", text):
        raise ValueError(f"Release log does not identify {tag}")
    base = f"https://github.com/{repository}"
    tree = f"{base}/blob/{tag}"
    source = f"{tree}/docs/{log.name}"
    # Prefer an editorial introduction. A short fix needs only a plain sentence.
    lines = [line.strip() for line in text.splitlines() if re.search(r"\w", line) and not line.lstrip().startswith("#")]
    if not lines:
        raise ValueError("Release log has no body")
    intro = next((line for line in lines if line.startswith(">") and "发布重点" in line), None)
    if intro is None:
        intro = next((line for line in lines if not re.match(r"\d{4}\s*年", line)), lines[0])
    intro = re.sub(r"\]\(([^)\s]+)\)", lambda m: "](" + urljoin(source, m[1]) + ")", intro)
    downloads = f"{base}/releases/download/{tag}/PaperRAG_{tag}"
    return f"""## PaperRAG {tag}

{intro}

[完整更新记录]({source}) · [安装与升级]({tree}/安装与体验指南.md) · [使用指南]({tree}/USAGE.md) · [浏览器采集]({tree}/browser_extension/README.md)

### 选择安装包

完整离线版 Full 内置检索模型。轻量版 Lite 适合已有模型的电脑，缺少模型时需要下载。首次安装仍可能需要联网准备运行环境。

| 系统 | Full | Lite | 完整解压后打开 |
| --- | --- | --- | --- |
| macOS | [下载]({downloads}_macOS_Full.zip) | [下载]({downloads}_macOS_Lite.zip) | `双击安装.command` |
| Windows 10 / 11 | [下载]({downloads}_Windows_Full.zip) | [下载]({downloads}_Windows_Lite.zip) | `双击安装_Windows.bat` |

升级前请备份，保留原目录中的 `config.toml` 和 `knowledge_base`。升级后运行增量同步，重新加载采集插件，并在工作台核对 MCP 连接。Windows 原生窗口不可用时可用 `-CompatBrowser` 启动浏览器兼容模式。

本地检索和离线 OCR 在本机处理。整本云端 OXR 会上传 PDF，按页云端补扫只上传所选页的图像。云端转写会发送录音，外部清洗会发送获准的访谈文字。AI 摘要发送题录和正文节选，缺口诊断按所选范围发送资料。外发前请核对授权和费用。
"""


if __name__ == "__main__":
    print(render(Path(__file__).resolve().parents[1], os.environ["GITHUB_REF_NAME"], os.environ["GITHUB_REPOSITORY"]), end="")
