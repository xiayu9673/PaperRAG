"""Compare a voluntarily supplied connection-only receipt with the local check.

No client settings, secrets, paths, database access or reconnection side effects.
Treat pasted data as untrusted diagnostic clues, never as an authorization.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

from .feedback import InputProblem

REQUIRED = {
    "kb_status": ("connection_only", "task_id", "request_id"),
    "search_primary": ("expand_missing_pages", "exclude_drafts"),
    "search_theory": ("expand_missing_pages",),
    "read_document_excerpt": ("doc_id", "revision", "edition", "max_chars"),
    "audit_manuscript_citations": ("quote_view",),
    "get_document_outline": ("documents",),
    "verify_quotes": ("include_context",),
    "get_bibliography": ("include_abstracts", "include_ai_summary"),
    "list_kb_overview": ("detail",),
}
SYNC = {"sync_knowledge_base": ("background", "request_id", "retry_task_id")}


def required(mode):
    return {**REQUIRED, **(SYNC if mode == "full" else {})}


def parameters(mode):
    return [name + "." + arg for name, args in required(mode).items() for arg in args]


def release_version(value):
    return isinstance(value, str) and bool(
        re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:[-.]?(?:dev|rc|a|b)[0-9]{0,4})?", value)
    )


def installation():
    """Short, local-only comparison of executable and installed package directories.

    Directory identities may change across restarts/moves. This is a hint for
    simultaneous diagnostics on this device only, not a content or grant key.
    No paths, usernames, configuration or file contents enter this value.
    """
    try:
        dirs = [Path(sys.executable).absolute().parent, Path(__file__).resolve().parent]
        nodes = [(s.st_dev, s.st_ino) for s in (os.stat(p) for p in dirs)]
        if all(i for _, i in nodes):
            return hashlib.sha256(repr(nodes).encode()).hexdigest()[:12]
    except OSError:
        pass
    return None


def schema_signature(schemas):
    # Keep v2.8's cheap name signature. This extra signature also distinguishes
    # incompatible types, allowed values, nested parameters and defaults.
    raw = json.dumps(schemas, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def instructions(mode):
    return (
        "先记录会话当前可见的定义，再按需刷新，分开报告前后结果。每次只返回一份可粘贴的 JSON。"
        "外层字段 registration 填 standard（paper-rag）、alias（其他注册名）、missing、disabled、"
        "disconnected、expired（明确提示项目授权过期）、legacy（未声明 connection_only）或 unknown。"
        "仅将本次 connection_only 的原样结果放在 server 字段。没有结果则省略它，切勿查询无参状态。"
        "能完整枚举时附 visible_count，能逐项核对当前会话参数时附 missing_fields 数组。"
        "逐项核对 " + "、".join(parameters(mode)) + "。"
        "全有才填空数组，无法查看工具定义时省略该字段。只报告实际能核实的字段，不凭服务自报推断会话工具。"
        '示例 {"registration":"legacy","missing_fields":["kb_status.connection_only"]}。'
    )


REMEDY = {
    "missing": "当前工作区没有找到该服务。先核对别名和所在工作区，再决定是否补回配置。",
    "disabled": "助手报告该服务未启用。只在需要时启用原条目，保留已有允许清单。",
    "disconnected": "当前会话没有连接。任务结束后只刷新 PaperRAG，或新开会话。",
    "expired": "单项目授权已失效。请回到工作台核对项目，按原范围重新授权。",
    "legacy": "会话未声明支持安全自检。请勿调用无参数的库状态，先刷新工具定义。",
    "scope": "这是单项目或工作台授权连接，请按该项目核对权限和授权期限，不能用通用工具数比较。",
    "mode": "会话权限与检查模式不同。请选择相同模式再比对，保留原权限。",
    "version": "会话服务版本与工作台不一致。核对启动位置和旧进程，等待任务结束后只重连该服务。",
    "installation": "连接来自另一处安装或本机环境已变化。请核对启动位置，保留原来的配置、项目和允许清单。",
    "server_schema": "服务端的工具定义不同。请核对安装版本，等待在途任务结束后再刷新这一项。",
    "client_schema": "助手可见的工具或参数与新连接不同。先核对允许清单与按需加载，再刷新工具或新开会话。",
    "partial": "现有回执只能核对部分信息，尚未确认当前会话完整加载了新版定义。",
    "unverified": "未取得当前会话回执。可复制助手核对指令，在使用中的会话检查。",
    "match": "根据提供的回执，当前会话可见的关键参数、版本和权限均与新连接相符。",
    "blocked": "本机独立检查未通过，先解决本机连接问题。未据此判断助手是否需要重连。",
}
SAFE = "本次仅比对，不修改连接或授权。任务未结束时请先查原回执，不重复提交写入。"
ERROR = "请只粘贴助手返回的连接核对 JSON，去掉配置、路径、项目、密钥和其他内容。"


def _checked(condition):
    if not condition:
        raise InputProblem(ERROR)


def _unique(pairs):
    data = dict(pairs)
    _checked(len(data) == len(pairs))
    return data


def parse(value):
    if value is None:
        return {}
    if isinstance(value, str):
        _checked(0 < len(value) <= 4096)
        try:
            value = json.loads(value, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            raise InputProblem(ERROR) from None
    _checked(isinstance(value, dict) and bool(value))
    if "service" in value:
        value = {"server": value}
    _checked(
        value.keys() <= {"registration", "server", "visible_count", "missing_fields", "visible_signature"}
    )
    _checked(
        value.get("registration", "unknown")
        in ("standard", "alias", "unknown", "missing", "disabled", "disconnected", "expired", "legacy")
    )
    if "visible_count" in value:
        _checked(type(value["visible_count"]) is int and 0 <= value["visible_count"] <= 128)
    if "visible_signature" in value:
        _checked(
            isinstance(value["visible_signature"], str)
            and re.fullmatch("[a-f0-9]{16}", value["visible_signature"])
        )
    if "missing_fields" in value:
        missing = value["missing_fields"]
        _checked(
            isinstance(missing, list) and len(missing) <= 32 and all(k in parameters("full") for k in missing)
        )
    if "server" in value:
        info = value["server"]
        _checked(
            isinstance(info, dict)
            and info.keys()
            <= {
                "service",
                "version",
                "scope",
                "mode",
                "tool_count",
                "tool_signature",
                "schema_signature",
                "installation",
                "library_checked",
                "client_registration_checked",
            }
        )
        _checked(
            info.get("service") == "paper-rag"
            and info.get("scope") in ("general", "project", "studio")
            and info.get("mode") in ("read", "write", "full")
        )
        _checked(release_version(info.get("version")))
        _checked(type(info.get("tool_count")) is int and 0 <= info["tool_count"] <= 128)
        _checked(
            info.get("library_checked", False) is False
            and info.get("client_registration_checked", False) is False
        )
        for key, n in (("tool_signature", 12), ("schema_signature", 16), ("installation", 12)):
            if key == "installation" and info.get(key) is None:
                continue
            if key in info or key == "tool_signature":
                _checked(isinstance(info.get(key), str) and re.fullmatch(f"[a-f0-9]{{{n}}}", info[key]))
    return value


def compare(report, fresh):
    client = report.get("server", {})
    reg = report.get("registration", "unknown")
    missing = report.get("missing_fields")
    visible = report.get("visible_count")
    signature = report.get("visible_signature")
    if not fresh.get("passed"):
        code = "blocked"
    elif reg in ("disabled", "missing", "expired", "legacy", "disconnected"):
        code = reg
    elif not client:
        code = "unverified"
    elif client["scope"] != "general":
        code = "scope"
    elif client["mode"] != fresh["mode"]:
        code = "mode"
    elif client["version"] != fresh["version"]:
        code = "version"
    elif (
        client.get("installation")
        and fresh.get("installation")
        and client["installation"] != fresh["installation"]
    ):
        code = "installation"
    elif (
        client["tool_count"] != fresh["tool_count"]
        or client["tool_signature"] != fresh["tool_signature"]
        or client.get("schema_signature")
        and client["schema_signature"] != fresh.get("schema_signature")
    ):
        code = "server_schema"
    elif (
        missing
        or visible is not None
        and visible != fresh["tool_count"]
        or signature
        and signature != fresh.get("schema_signature")
    ):
        code = "client_schema"
    elif (
        reg == "unknown"
        or visible is None
        or missing is None
        or not client.get("schema_signature")
        or not client.get("installation")
        or not fresh.get("installation")
    ):
        code = "partial"
    else:
        code = "match"
    alias = "助手使用了别名，请按实际注册名调用。" if reg == "alias" else ""
    return dict(
        code=code,
        message=alias + REMEDY[code],
        notice=SAFE,
        registration=reg,
        scope=client.get("scope"),
        version=client.get("version"),
        mode=client.get("mode"),
        tool_count=client.get("tool_count"),
        visible_count=visible,
        missing_fields=missing,
        verified_visible_signature=bool(signature and code == "match"),
        source="provided" if report else "unknown",
    )
