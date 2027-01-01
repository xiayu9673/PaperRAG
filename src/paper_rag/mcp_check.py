"""Probe the local, general-purpose stdio entry point without opening a library.

The parent chooses the installed command. Nothing from a browser or an
assistant selects a path, a command, a tool to invoke or a remote address.
Only known, non-personal fields may be returned or copied.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import anyio

from . import __version__, connection_report
from .config import discover_config_path, load_config
from .feedback import InputProblem

SERVICE = "paper-rag"
_READ = frozenset(
    {
        "search_theory",
        "search_primary",
        "get_chunk_context",
        "read_document_excerpt",
        "get_document_outline",
        "list_theory_sources",
        "list_primary_sources",
        "list_primary_projects",
        "list_kb_overview",
        "list_kb_gaps",
        "verify_quotes",
        "get_project_glossary",
        "get_bibliography",
        "get_research_brief",
        "audit_manuscript_citations",
        "kb_status",
    }
)
_WRITE = frozenset({"sync_knowledge_base", "add_kb_gap", "update_kb_gap", "save_research_entry"})
MODES = {"read": "只读", "full": "完整"}
SYMPTOMS = {
    "unknown": "不确定",
    "not_found": "助手找不到服务",
    "disconnected": "连接中断",
    "missing_tools": "工具或参数不全",
    "timeout": "等待超时",
    "permission": "权限不足",
}
_STEPS = {
    "launch": "启动程序",
    "handshake": "本机握手",
    "tools": "工具与权限",
    "reply": "状态工具调用",
    "config": "本机配置",
}
_FAILURES = {
    "launch": ("本机无法启动知识库连接程序。", "请在当前安装目录重新运行安装程序，保留原来的配置和资料。"),
    "handshake": (
        "连接程序启动后未能完成握手。",
        "请确认安装完整，退出旧连接后重试。仍失败时，在原安装目录修复安装。",
    ),
    "wrong_service": ("启动的服务与 PaperRAG 不符。", "请检查安装位置，从当前工作台重新复制通用连接配置。"),
    "version": (
        "连接程序与工作台的版本不一致。",
        "请检查旧安装目录和旧进程。等待任务完成后，从同一份安装启动。",
    ),
    "installation": (
        "连接程序与工作台来自不同的安装位置。",
        "请核对安装目录并保留原配置。等待任务结束后再重启对应连接。",
    ),
    "tools": ("未能取回完整的工具清单。", "请重试本机诊断。若仍失败，请在当前目录修复安装。"),
    "tool_set": ("工具清单与所选权限不符。", "请核对只读或完整模式。不要为排查故障扩大助手权限。"),
    "schema": (
        "连接程序的工具定义与工作台不一致。",
        "请确认程序已完整更新，再重启对应连接。未调用旧版状态工具。",
    ),
    "reply": ("已列出工具，但连接检查没有得到有效回复。", "请核对启动程序和权限，修复安装后重试。"),
    "timeout": ("本机连接检查超时。", "可稍后再次检查。若另有同步正在执行，先在通知中心查进度。"),
    "config_missing": (
        "找不到当前连接指定的配置文件。",
        "请核对原安装目录和配置文件位置。不要用空配置覆盖已有设置。",
    ),
    "config_changed": (
        "配置指向的资料库已变更。",
        "先核对工作台当前打开的库，再刷新工作台并重新连接助手。",
    ),
    "config": ("本机配置无法正常读取。", "请核对配置格式和文件权限。无需发送配置原文或密钥。"),
}
_NEXT = {
    "not_found": [
        "本机服务可以启动。请先在助手的服务列表中核对注册名、启用状态及当前工作区。默认名为 paper-rag，别名请按实际名称调用。",
        "若已有条目，请只重新连接这一项，并在新会话刷新工具。确实缺少条目时，再从「手动复制配置」补回所需权限的条目。保留其他服务。",
    ],
    "disconnected": [
        "检查助手是否仍启用原连接。重新连接这一项，并在新会话重新获取工具清单。",
        "若使用论文研究的单项目连接，先确认工作台正在运行及端口正确，工作台重启后须重新授权。通用连接独立启动。",
    ],
    "missing_tools": [
        "请在新会话核对工具清单和参数。通用只读模式有 16 项，完整模式有 20 项。单项目范围、客户端白名单和按需加载也会影响可见工具。",
        "若旧会话看不到新参数，请刷新工具或重连当前服务。不要仅为凑齐工具数扩大权限。",
    ],
    "permission": [
        "请核对当前连接的范围、只读设置及助手允许使用的工具。只读连接不能发起同步或写入。",
        "单项目研究需要工作台内对应的授权。请按研究需要核对项目和授权是否仍有效。",
    ],
    "timeout": [
        "收到超时提示时，请先查看通知中心。若是同步任务，可按原任务编号或请求编号查进度。",
        "不要重复提交写入或重建。只有确认未完成后才重试。若连工具列表也打不开，请重新连接该服务。",
    ],
    "unknown": [
        "在助手中核对是否能看到并调用当前连接。可复制核对指令，让助手只查连接信息。",
    ],
}


def _validate(mode, symptom):
    if (
        not isinstance(mode, str)
        or mode not in MODES
        or not isinstance(symptom, str)
        or symptom not in SYMPTOMS
    ):
        raise InputProblem("请重新选择连接权限和遇到的问题。")


def local_spec(config_path, mode):
    """Same executable and settings as the existing copyable JSON and TOML."""
    _validate(mode, "unknown")
    bin_dir = Path(sys.executable).absolute().parent
    command = bin_dir / ("paper-rag-mcp.exe" if sys.platform == "win32" else "paper-rag-mcp")
    args = []
    if not command.is_file():
        command = bin_dir / "python.exe" if sys.platform == "win32" else Path(sys.executable)
        args = ["-m", "paper_rag.mcp_server"]
    return {
        "command": str(command),
        "args": args,
        "env": {
            "PAPER_RAG_CONFIG": str(Path(config_path).resolve()),
            "HF_HUB_OFFLINE": "1",
            "PAPER_RAG_MCP_READ_ONLY": "1" if mode == "read" else "0",
        },
    }


def _signature(schemas):
    # A comparison of the public interface only. Never hash the configuration,
    # path, project name or any user data into a shareable identifier.
    shape = [
        (name, sorted(schema.get("properties", {})), sorted(schema.get("required", ())))
        for name, schema in sorted(schemas.items())
    ]
    return hashlib.sha256(json.dumps(shape).encode()).hexdigest()[:12]


def identity(server, scope, mode):
    schemas = {t.name: t.parameters for t in server._tool_manager.list_tools()}
    return dict(
        service=SERVICE,
        version=__version__,
        scope=scope,
        mode=mode,
        tool_count=len(schemas),
        tool_signature=_signature(schemas),
        schema_signature=connection_report.schema_signature(schemas),
        installation=connection_report.installation(),
        library_checked=False,
        client_registration_checked=False,
    )


class _Stop(Exception):
    pass


class _Probe:
    def __init__(self, mode, symptom, observed=None):
        self.observed = connection_report.parse(observed)
        self.signature_v2 = None
        self.installation = None
        self.program = "unknown"
        self.fresh_version = None
        self.mode = mode
        self.symptom = symptom
        self.expected = _READ if mode == "read" else _READ | _WRITE
        self.checks = []
        self.count = None
        self.signature = ""

    def passed(self, key, detail):
        self.checks.append(dict(key=key, label=_STEPS[key], state="pass", detail=detail))

    @property
    def step(self):
        return tuple(_STEPS)[len(self.checks)]

    def finish(self, code):
        passed = code == "ok"
        if passed:
            summary = "本机通用服务正常。尚未核实助手中的注册和连接。"
            steps = _NEXT[self.symptom]
        else:
            summary, remedy = _FAILURES[code]
            steps = [remedy]
            if self.symptom == "not_found":
                steps.append("本机异常和助手找不到注册名可能同时存在。修复本机问题后还需核对助手中的条目。")
            self.checks.append(dict(key=self.step, label=_STEPS[self.step], state="fail", detail=summary))
        for key in list(_STEPS)[len(self.checks) :]:
            self.checks.append(dict(key=key, label=_STEPS[key], state="skip", detail="本次未检查。"))
        caption = f"PaperRAG {__version__} · 本机通用连接 · {MODES[self.mode]}模式"
        signature = f" · 工具标识 {self.signature}" if self.signature else ""
        text = "\n".join(
            [
                caption + signature,
                "遇到的问题为" + SYMPTOMS[self.symptom] + "。",
                summary,
                *(c["label"] + " — " + c["detail"] for c in self.checks),
                *steps,
            ]
        )
        prompt = (
            "请仅核对当前助手会话的 PaperRAG MCP 连接。先查看已注册服务的实际名称及已加载的工具，"
            "默认名为 paper-rag。若未找到，说明该会话是否能看到服务、是否需要启用或刷新，不要擅自修改配置。"
            "请核对当前服务的工具定义。仅在明确支持 connection_only 时，按此字段原名调用 kb_status(connection_only=true)。"
            "如不支持，请报告可能是旧连接，不调用无参数的 kb_status。"
            "请报告连接范围、服务版本、权限、可见工具数和工具标识，区分单项目、工作台授权和通用连接。"
            "不要读资料、发送配置或路径、同步、写入、更改权限或重启。"
        )
        if passed:
            prompt += f"本机独立检查为通用{MODES[self.mode]}模式，{self.count} 项，工具标识 {self.signature}。仅在范围和权限相同时比较。"
        result = dict(
            ok=True,
            passed=passed,
            program=self.program,
            fresh_version=self.fresh_version,
            schema_signature=self.signature_v2,
            installation=self.installation,
            code=code,
            mode=self.mode,
            version=__version__,
            service=SERVICE,
            tool_count=self.count,
            expected_count=len(self.expected),
            tool_signature=self.signature,
            checks=self.checks,
            summary=summary,
            next_steps=steps,
            copy_text=text,
            assistant_prompt=prompt + connection_report.instructions(self.mode),
            client_registration_checked=False,
            library_checked=False,
        )

        result["comparison"] = connection_report.compare(self.observed, result)
        return result

    def verify_tools(self, tools):
        self.count = len(tools)
        schemas = {t.name: t.input_schema for t in tools}
        if self.count != len(self.expected) or set(schemas) != self.expected:
            raise _Stop("tool_set")
        if not all(
            set(fields) <= schemas[name].get("properties", {}).keys()
            for name, fields in connection_report.required(self.mode).items()
        ):
            raise _Stop("schema")
        status = schemas["kb_status"]
        if status["properties"]["connection_only"].get("type") != "boolean" or set(
            status.get("required", ())
        ) - {"connection_only"}:
            raise _Stop("schema")
        self.signature_v2 = connection_report.schema_signature(schemas)
        self.signature = _signature(schemas)
        self.passed("tools", f"已列出{MODES[self.mode]}模式的 {self.count} 项工具，关键参数齐全。")


@contextmanager
def _private_stdio():
    # The SDK logs parser exceptions with the offending stdout line. A
    # malformed launcher may print paths or environment variables there.
    # Limit suppression to this probe and its child tasks; never mute an
    # unrelated MCP client in this same process.
    active = ContextVar("paper_rag_check", default=False)
    token = active.set(True)

    def outside_probe(_record):
        return not active.get()

    targets = [
        logging.getLogger(name)
        for name in (
            "mcp.client.stdio",
            "client",
            "mcp.shared.jsonrpc_dispatcher",
            "mcp.shared.dispatcher",
            "mcp.shared.tool_name_validation",
        )
    ]
    for log in targets:
        log.addFilter(outside_probe)
    try:
        yield
    finally:
        for log in targets:
            log.removeFilter(outside_probe)
        active.reset(token)


async def _exchange(probe, spec):
    from mcp import ClientSession, StdioServerParameters, stdio_client, types

    # Start only our own configured executable, with no inherited model keys or
    # user-provided shell. The SDK closes the pipes and reaps this child on exit.
    params = StdioServerParameters(
        command=spec["command"],
        args=spec["args"],
        cwd=str(Path(sys.executable).absolute().parent),
        env={**spec["env"], "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"},
    )
    # Don't log or forward stderr from a failed interpreter, including file names.
    with open(os.devnull, "w") as sink:
        async with stdio_client(params, errlog=sink) as streams:
            probe.passed("launch", "已启动独立检查进程。")
            async with ClientSession(*streams) as client:
                hello = await client.initialize()
                if hello.server_info.name != SERVICE:
                    raise _Stop("wrong_service")
                if connection_report.release_version(hello.server_info.version):
                    probe.fresh_version = hello.server_info.version
                if hello.server_info.version != __version__:
                    raise _Stop("version")
                probe.passed("handshake", f"已收到 {SERVICE} {__version__} 的响应。")
                tools = []
                cursor = None
                while True:
                    page = (
                        await client.list_tools(params=types.PaginatedRequestParams(cursor=cursor))
                        if cursor
                        else await client.list_tools()
                    )
                    tools.extend(page.tools)
                    cursor = page.next_cursor
                    if not cursor:
                        break
                    if not page.tools or len(tools) >= len(probe.expected):
                        raise _Stop("tools")
                probe.verify_tools(tools)
                result = await client.call_tool("kb_status", {"connection_only": True})
                if result.is_error or len(result.content) != 1:
                    raise _Stop("reply")
                data = json.loads(result.content[0].text)
                if not isinstance(data, dict):
                    raise _Stop("reply")
                probe.installation = connection_report.installation()
                if probe.installation and data.get("installation") != probe.installation:
                    raise _Stop("installation")
                if data != dict(
                    schema_signature=probe.signature_v2,
                    installation=probe.installation,
                    service=SERVICE,
                    scope="general",
                    mode=probe.mode,
                    version=__version__,
                    tool_count=probe.count,
                    tool_signature=probe.signature,
                    library_checked=False,
                    client_registration_checked=False,
                ):
                    raise _Stop("reply")


def _config_check(path, active):
    if not path.is_file():
        raise _Stop("config_missing")
    cfg = load_config(path)
    if active is not None and (cfg.theory_dir, cfg.primary_dir, cfg.index_dir) != (
        active.theory_dir,
        active.primary_dir,
        active.index_dir,
    ):
        raise _Stop("config_changed")


async def diagnose(config_path, mode="read", symptom="unknown", *, active=None, timeout=12, observed=None):
    """A successful fresh client never proves another client's registration."""
    _validate(mode, symptom)
    probe = _Probe(mode, symptom, observed)

    def prepare():
        path = discover_config_path(config_path)
        return path, local_spec(path, mode)

    try:
        with _private_stdio(), anyio.fail_after(timeout) as deadline:
            path, spec = await anyio.to_thread.run_sync(prepare, abandon_on_cancel=True)
            probe.program = "module" if spec["args"] else "entrypoint"
            await _exchange(probe, spec)
            # The SDK shields pipe cleanup in order to reap the subprocess.
            # Do not misreport a completed but over-deadline cleanup as success.
            if deadline.cancel_called or anyio.current_time() >= deadline.deadline:
                return probe.finish("timeout")
            probe.passed("reply", "状态工具已响应，未调用检索、同步或写入。")
            await anyio.to_thread.run_sync(_config_check, path, active, abandon_on_cancel=True)
    except TimeoutError:
        return probe.finish("timeout")
    except Exception as exc:
        # Task groups wrap protocol errors. No upstream exception text is safe
        # to return, including a path, a malformed TOML value or a stack trace.
        while isinstance(exc, BaseExceptionGroup):
            exc = exc.exceptions[0]
        return probe.finish(exc.args[0] if isinstance(exc, _Stop) else probe.step)
    probe.passed("config", "本机配置可解析。未打开资料库或加载检索模型。")
    return probe.finish("ok")
