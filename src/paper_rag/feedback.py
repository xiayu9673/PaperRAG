"""Messages shared by Studio, tasks, MCP and the command line.

Only explicitly authored messages can pass through. Operating system, provider and
parser exceptions may contain complete paths, credentials or document excerpts.
"""
from __future__ import annotations

import errno
import re
import sqlite3
import unicodedata
import tomllib
from typing import Any

from paper_rag.platform_utils import LinkedPathError


class InputProblem(ValueError):
    """A correction the user can make in a named form field."""

    def __init__(self, message: str, field: str = ""):
        self.field = field
        super().__init__(message)


MAX_QUERY_CHARS = 4096


def validate_query(query: str, exact_phrase: str | None = None) -> None:
    if len(query) > MAX_QUERY_CHARS or len(exact_phrase or "") > MAX_QUERY_CHARS:
        raise InputProblem(f"检索词或精确短语过长。请缩短到 {MAX_QUERY_CHARS} 字以内再检索。")


class OperationProblem(RuntimeError):
    """A safe, locally written explanation. Never pass through third-party text."""


_HELP = {
    "pdf": "无法打开这份 PDF。请先确认它能在阅读器中打开，再重新选择。",
    "ris": "无法读取这份题录。请重新选择从 Zotero 导出的 RIS 文件。",
    "mount": "无法打开这个文件夹。请检查硬盘连接和读取权限，再点「选择文件夹」。",
    "pick": "没能打开文件夹选择窗口。可以直接粘贴文件夹路径。",
    "search": "本次检索未完成。请检查资料是否已同步，再重新检索。",
    "sync": "同步未完成。请检查文件能否打开，再重新同步。",
    "index": "未能同步这份资料。请检查原文件能否打开，再重新同步。",
    "file": "无法读取这份资料。请确认文件仍在原处，且可以正常打开。",
    "upload": "导入中断。请先在子库核对已保存的文件，只补传缺少的部分。",
    "cloud": "云端暂时无法识别这份文件。请稍后重试，或使用本地文字识别。",
    "ocr": "本机没能识别文字。请检查文件能否打开，并确认已安装本地文字识别工具。",
    "model": "请核对模型名称、服务地址和密钥，再点「测试连接」。",
    "clip": "未能确认采集结果。请先在工作台检查是否已经保存，再决定是否重试。",
    "gap": "未能确认清单是否更新。请刷新清单后再操作。",
    "config": "无法读取设置。请检查配置文件是否存在、格式是否正确。",
    "warmup": "本地模型准备未完成。请检查网络与磁盘空间，再运行安装程序。",
    "save": "未能确认保存结果。请刷新后检查已有内容，再决定是否重试。",
    "open": "没有打开文件或文件夹。请确认它还在原处，或在文件管理器中打开。",
}


def explain(exc: BaseException, action: str = "") -> str:
    if isinstance(exc, (InputProblem, OperationProblem)):
        return str(exc)
    if isinstance(exc, tomllib.TOMLDecodeError):
        return _HELP["config"]
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        return "磁盘空间不足。请释放一些空间，检查已保存的内容后再继续。"
    if isinstance(exc, FileExistsError):
        return "已有同名文件或文件夹。请换一个名称。"
    if isinstance(exc, FileNotFoundError):
        if action in ("pdf", "ris"):
            return f"找不到这份 {action.upper()} 文件。请重新选择文件。"
        if action == "mount":
            return "找不到这个文件夹。请检查硬盘连接，或点「选择文件夹」重新选择。"
        if action != "ocr":
            return "找不到文件或文件夹。请确认位置后重新选择。"
    if isinstance(exc, LinkedPathError):
        return "发现文件或关联识别稿是链接，操作已停止。请在文件夹中核对原件和链接，再操作。"
    if isinstance(exc, PermissionError):
        if "只读" in str(exc):
            return "这个项目为只读。请改选可写的子库，原文件仍保留在原处。"
        return "没有权限完成这项操作。请检查文件夹权限，或选择其他位置。"
    if isinstance(exc, sqlite3.Error):
        return "知识库暂时无法读写。请检查磁盘空间，稍后刷新并核对保存结果。"
    if isinstance(exc, TimeoutError):
        return "等待时间过长。请先检查任务是否仍在进行，再决定是否重试。"
    if isinstance(exc, ValueError) and "加密" in str(exc):
        return "这份 PDF 已加密。请在有权访问的情况下选择可直接打开的副本。"
    if isinstance(exc, RuntimeError) and any(s in str(exc) for s in ("was indexed with model", "vector dimension mismatch")):
        return "检索模型已更换。请恢复原模型，或用新模型重新建立索引。"
    if action == "model" and isinstance(exc, ValueError) and "API Key" in str(exc):
        return "请重新填写当前服务的密钥（API Key），再试一次。"
    return _HELP.get(action, "操作未完成。请刷新工作台，核对当前内容后再试。")


def document_issue(warnings: list[str]) -> tuple[str, list[str]]:
    """Also handle warnings stored by earlier versions, without echoing parser output."""
    if not warnings:
        return "", []
    text = " ".join(warnings)
    if "期刊题录暂未读出" in text:
        return "题录待核", ["正文索引和已有标注已保留。请核对原件，重新同步时会再次提取题录。"]
    if "已加密" in text:
        return "需密码", ["文件可能已加密。请检查能否直接打开，再重新同步。"]
    if "文本文件为空" in text or "未提取到正文或表格" in text:
        return "内容为空", ["没有读到正文。请检查原文件是否有内容，再重新同步。"]
    if "解析异常" in text:
        return "部分未读取", ["有些页面未能读取。请核对原件后再引用。"]
    if "扫描图片" in text:
        pages = re.search(r"(\d{1,7})/(\d{1,7}) 页疑似扫描图片", text)
        label = f"共 {pages[2]} 页，其中 {pages[1]} 页" if pages else "部分页面"
        if "自动本地 OCR" in text:
            return "扫描件", [
                f"{label}可能是图片，已尝试本地离线 OCR 但未提取到足够文字。请核对原件，建议改用云端 OXR 深度解析。"
            ]
        return "扫描件", [f"{label}可能是图片。请先核对原件，按需识别文字。"]
    if "未能提取到可检索文本" in text:
        return "未读到正文", ["没有读到可检索的文字。请先打开文件检查内容，若是图片可使用文字识别。"]
    if "编码" in text:
        return "需核对文字", ["部分文字可能显示不正确。请对照原文件检查。"]
    if "挂载目录" in text:
        return "目录不可用", ["没有找到已挂载的文件夹。请检查硬盘连接后重新同步。"]
    if "库级重置" in text:
        return "需要同步", ["检索模型已变更，请同步其余项目以恢复检索。"]
    return "需检查", ["请检查文件能否正常打开并选中文字，必要时重新同步。"]


def sync_issues(report: dict[str, Any] | None, *, project: str = "",
                saved: list[str] | None = None) -> list[dict[str, str]]:
    """Scope a full-library sync to the current import, with primary project prefix."""
    if not report:
        return []
    selected = None if saved is None else {
        unicodedata.normalize("NFC", f"{project}/{p}" if project and report.get("kb") == "primary" else p)
        for p in saved
    }
    problems = []
    for kind in ("errors", "warnings"):
        for entry in report.get(kind, []):
            name = entry["file"]
            if selected is not None and name not in selected:
                continue
            reason = entry["error"] if kind == "errors" else " ".join(document_issue(entry["warnings"])[1])
            problems.append({"file": name, "reason": reason, "kind": kind})
    return problems
