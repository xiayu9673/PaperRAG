"""Only an expressly authorized, blinded packet is passed to a text client."""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from paper_rag import review_agent
from paper_rag.llm_client import _default_chat_transport, model_endpoint
from paper_rag.review_jobs import MAX_OUTPUT

from .align import encode, require

DEFAULTS = {"codex": "gpt-6.3-astra", "claude": "claude-opus-5-5"}


@dataclass(frozen=True, repr=False)
class Client:
    name: str
    model: str
    recipient: str
    executable: str = ""
    config: object = None
    price: dict | None = None

    def describe(self, packets):
        data = {"client": self.name, "model": self.model, "recipient": self.recipient}
        if self.price:
            high = sum(len(encode(b.messages()).encode()) + 32 for b in packets)
            tokens = (MAX_OUTPUT + (1024 if self.config.provider == "gemini" else 0)) * len(packets)
            data.update(
                currency=self.price["currency"],
                estimate=round(
                    (high * float(self.price["input"]) + tokens * float(self.price["output"])) / 1e6, 4
                ),
            )
        return data


def resolve(jobs, client, model):
    if client == "api":
        cfg = jobs._model()
        require(cfg.is_configured, "请先在模型设置中保存 API 服务。")
        price = jobs._price(cfg)
        require(price, "请先在清洗页为当前 API 模型保存单价。")
        url = urlsplit(model_endpoint(cfg.provider, cfg.base_url, cfg.model))
        require(url.hostname and not url.username and not url.password)
        return Client(client, cfg.model, url.netloc, config=cfg, price=price)
    require(client in DEFAULTS)
    model = model or DEFAULTS[client]
    require(
        isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", model),
        "请填写完整的模型名称。",
    )
    exe = review_agent._cli(client)
    require(exe, "未检测到所选命令行客户端。请安装并登录，或改用已配置的接口。")
    if client == "codex":
        return Client(client, model, "Codex CLI", exe)
    # Claude may route through the user's configured gateway. Never copy settings into a run.
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    settings = home / "settings.json"
    receiver = "Claude Code · 客户端账户"
    stamp = None
    if settings.is_file():
        stat = settings.stat()
        stamp = (stat.st_size, stat.st_mtime_ns)
        url = json.loads(settings.read_text(encoding="utf-8-sig")).get("env", {}).get("ANTHROPIC_BASE_URL")
        if url:
            parsed = urlsplit(url)
            require(parsed.hostname and not parsed.username and not parsed.password)
            receiver = "Claude Code · " + parsed.netloc
    return Client(client, model, receiver, exe, config=stamp)


def _api(client, messages, transport):
    cfg = client.config
    args = {
        "url": model_endpoint(cfg.provider, cfg.base_url, cfg.model),
        "api_key": cfg.api_key,
        "model": cfg.model,
        "messages": messages,
        "timeout_seconds": cfg.timeout_seconds,
        "max_tokens": MAX_OUTPUT,
        "temperature": 0.1,
    }
    raw = transport(**args) if transport else _default_chat_transport(**args, provider=cfg.provider)
    return raw, {"usage": None, "reported": None}


def _command(client):
    if client.name == "codex":
        return [
            client.executable,
            "exec",
            "--json",
            "--no-subagents",
            "--ephemeral",
            "--ignore-user-config",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "-c",
            "features.shell_tool=false",
            "-c",
            'web_search="disabled"',
            "-c",
            'model_reasoning_effort="medium"',
            "-m",
            client.model,
            "-",
        ]
    return [
        client.executable,
        "-p",
        "--tools",
        "",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--setting-sources",
        "user",
        "--settings",
        '{"disableAllHooks":true}',
        "--disable-slash-commands",
        "--no-session-persistence",
        "--output-format",
        "json",
        "--model",
        client.model,
        "--system-prompt",
        "只做文本判断，仅返回指定的 JSON，不调用工具。",
    ]


def _answer(client, raw):
    if client.name == "claude":
        obj = json.loads(raw)
        require(not obj.get("is_error") and client.model in obj.get("modelUsage", {}))
        return obj["result"], {"usage": review_agent.usage_event("claude", raw), "reported": client.model}
    result = usage = None
    for line in raw.splitlines():
        data = json.loads(line)
        if data["type"] == "item.completed":
            item = data["item"]
            require(item["type"] in ("agent_message", "reasoning"))
            if item["type"] == "agent_message":
                result = item["text"]
        if data["type"] == "turn.completed":
            usage = review_agent.usage_event("codex", line)
    require(result and usage is not None)
    return result, {"usage": usage, "reported": None}


async def deliver(client, packet, transport):
    messages = packet.messages()
    if client.name == "api":
        return await asyncio.to_thread(_api, client, messages, transport)
    prompt = "\n\n".join(m["content"] for m in messages).encode()
    with tempfile.TemporaryDirectory(prefix="paper-eval-") as cwd:
        proc = await asyncio.create_subprocess_exec(
            *_command(client),
            cwd=cwd,
            env=review_agent._environment(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(prompt), timeout=240)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        require(proc.returncode == 0 and len(raw) <= 4000000)
        return _answer(client, raw.decode())
