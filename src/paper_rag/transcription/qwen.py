"""Strict Beijing Qwen Audio HTTP adapter. No credentials, filenames or audio in receipts."""
from __future__ import annotations

import base64
import json
import logging
import re
from typing import AsyncIterator
from urllib.parse import urlsplit

import httpx

from paper_rag.feedback import InputProblem

logger = logging.getLogger("paper_rag.transcription")

MODEL = "qwen-audio-3.1-asr-flash"
MODEL_V4 = "qwen-audio-4-asr"
DURATION_RATE_CNY = 0.0002
MAX_CONTEXT_CHARS = 360
BAD_RESULT = "千问未返回完整的转写结果。请核对网络和服务状态，再继续未完成的片段。"
STANDARD_HOST = "dashscope.aliyuncs.com"
QIANWEN_BEIJING_HOST = "cn-beijing.maas.qianwenaiapi.com"
_WORKSPACE_RE = re.compile(r"^(?:llm|ws)-[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?$")


class Rejected(InputProblem):
    """Definite 4xx refusal before the cloud service accepted a billable request."""


def _error_code(raw: bytes) -> str:
    try:
        data = json.loads(raw[:4096].decode("utf-8", errors="ignore"))
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    code = str(data.get("code") or (data.get("error") or {}).get("code") or "").strip()
    return code if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", code) else ""


def normalize_workspace(workspace: str) -> str:
    """Normalize Beijing Qwen workspace ID or official Beijing base URL against strict allowlist.

    Returns:
      ""             -> standard Beijing endpoint (dashscope.aliyuncs.com)
      "cn-beijing"   -> Qianwen AI platform Beijing pay-as-you-go endpoint
      "llm-..."/"ws-..." -> dedicated workspace Beijing endpoint
    """
    raw = str(workspace or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low.startswith("sk-"):
        raise InputProblem("请填写千问北京地域的业务空间 ID 或留空使用北京标准域名，密钥请勿填在这里。", "workspace")
    if low in ("default", "standard", "dashscope", STANDARD_HOST):
        return ""
    if low in ("cn-beijing", "qianwen", "qianwenaiapi", QIANWEN_BEIJING_HOST):
        return "cn-beijing"
    if "://" in raw:
        parsed = urlsplit(raw)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port is not None:
            raise InputProblem("只支持阿里云百炼或千问 AI 平台北京地域的官方 HTTPS 接入地址。", "workspace")
        host = (parsed.hostname or "").lower()
        if host == STANDARD_HOST:
            return ""
        if host == QIANWEN_BEIJING_HOST:
            return "cn-beijing"
        if host.endswith(".cn-beijing.maas.aliyuncs.com"):
            prefix = host[: -len(".cn-beijing.maas.aliyuncs.com")]
            if _WORKSPACE_RE.fullmatch(prefix):
                return prefix
        raise InputProblem("只支持北京地域官方地址（dashscope.aliyuncs.com、cn-beijing.maas.qianwenaiapi.com 或 llm-/ws- 专属空间）。", "workspace")
    if raw.isdigit():
        raise InputProblem("北京地域按量付费无需填写纯数字编号，请留空使用北京标准域名，或填写 llm-/ws- 开头的业务空间 ID。", "workspace")
    if _WORKSPACE_RE.fullmatch(raw):
        return raw
    raise InputProblem("业务空间 ID 请留空（使用北京标准域名），或填写 llm-/ws- 开头的北京业务空间 ID。", "workspace")


def host_for(workspace: str) -> str:
    norm = normalize_workspace(workspace)
    if not norm:
        return STANDARD_HOST
    if norm == "cn-beijing":
        return QIANWEN_BEIJING_HOST
    return f"{norm}.cn-beijing.maas.aliyuncs.com"


def endpoint(workspace: str) -> str:
    return (f"https://{host_for(workspace)}"
            "/api/v1/services/aigc/multimodal-generation/generation")


def estimate(seconds: float, model: str = MODEL) -> list[float]:
    if model == MODEL_V4:
        # Qwen-Audio-4-ASR bills by complete input audio duration (CNY 0.0002/s in Beijing).
        cost = round(max(0.0, seconds) * DURATION_RATE_CNY, 5)
        return [cost, cost]
    # CNY per million input/output tokens. Budget scenarios, not a quota or promise.
    return [round(seconds * (i * 0.8 + o * 2.7) / 1_000_000, 5)
            for i, o in ((12, 2), (20, 10))]


def _build_messages(data: str, context_text: str | None = None) -> list[dict]:
    messages: list[dict] = []
    ctx = " ".join(str(context_text or "").split()).strip()
    if ctx:
        # Official Qwen-Audio-4-ASR context limit: <= 400 chars per user+assistant round.
        ctx = ctx[-MAX_CONTEXT_CHARS:]
        messages.append({"role": "user", "content": [{"type": "input_text", "text": ctx}]})
        messages.append({"role": "assistant", "content": [{"type": "text", "text": "已记录上文。"}]})
    messages.append({"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": data}}]})
    return messages


async def _messages(response: httpx.Response) -> AsyncIterator[dict]:
    if "text/event-stream" not in response.headers.get("content-type", "").lower():
        yield json.loads(await response.aread())
        return
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            value = line[5:].strip()
            if value == "[DONE]":
                return
            if value:
                yield json.loads(value)


def _pieces(s: dict, clip: int, offset: int, limit: int, speakers: bool) -> list[dict]:
    """Split a long sentence at fixed word boundaries only when text matches exactly."""
    text = s["text"]
    if not text.strip():
        return []
    speaker = s.get("speaker_id")
    who = f"片段 {clip} · 说话人 {speaker}" if speakers and type(speaker) is int and speaker >= 0 else ""

    def row(content, first, last, accuracy):
        return dict(text=content, speaker=who, start_ms=offset + first, end_ms=offset + last,
                    timing=accuracy, clip=clip)

    def valid(a, b):
        return type(a) is int and type(b) is int and 0 <= a < b <= limit + 100

    words = s.get("words") or []
    parts, pending, start, end = [], "", 0, 0
    for word in words:
        a, b = word.get("begin_time"), word.get("end_time")
        if word.get("fixed") is False or not valid(a, b) or a < end or a >= limit:
            break
        if not pending:
            start = a
        end = min(b, limit)
        pending += word["text"] + (word.get("punctuation") or "")
        if pending.endswith(("。", "！", "？", "!", "?", "；")) or end - start >= 15000:
            parts.append(row(pending, start, end, "word"))
            pending = ""
    else:
        if pending:
            parts.append(row(pending, start, end, "word"))
        if parts and "".join(r["text"] for r in parts) == text:
            return parts
    a, b = s.get("begin_time"), s.get("end_time")
    if valid(a, b) and a < limit:
        return [row(text, a, min(b, limit), "sentence")]
    return [row(text, 0, limit, "clip")]


async def recognize(wav: bytes, workspace: str, key: str, mode: str,
                    clip: int, offset: int, duration: int, *,
                    model: str = MODEL,
                    hotwords: list[str] | None = None,
                    context_text: str | None = None,
                    acoustic_scene: str | None = None,
                    transport=None) -> dict:
    data = "data:audio/wav;base64," + base64.b64encode(wav).decode("ascii")
    is_v4 = model == MODEL_V4
    speakers = mode in ("speakers", "both") if is_v4 else (mode == "speakers")
    if is_v4:
        options: dict = {
            "diarization_enabled": speakers,
            "keep_dialect": mode in ("dialect", "both"),
        }
        if acoustic_scene in ("far_field", "near_field"):
            options["acoustic_scene"] = acoustic_scene
        messages = _build_messages(data, context_text)
    else:
        options = {"speaker_diarization_enabled": True} if speakers else {"keep_dialect": True}
        messages = [{"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": data}}]}]
    if hotwords:
        options["vocabulary"] = {term: 4 for term in hotwords}
    body = {
        "model": model,
        "input": {"messages": messages},
        "parameters": {"format": "wav", "sample_rate": "16000", **options},
    }
    headers = {"Authorization": "Bearer " + key, "X-DashScope-SSE": "enable"}
    sentences, usage, full = {}, {}, None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(240, connect=20), trust_env=False,
                                     follow_redirects=False, transport=transport) as client:
            async with client.stream("POST", endpoint(workspace), json=body, headers=headers) as res:
                if res.status_code != 200:
                    err_code = _error_code(await res.aread())
                    logger.warning("Qwen ASR (%s) HTTP %s (host=%s, code=%s)", model, res.status_code, host_for(workspace), err_code or "unknown")
                if res.status_code in (401, 403):
                    raise Rejected("千问没有接受本次授权。请核对北京地域的接入地址、密钥和模型权限。")
                if res.status_code in (402, 429):
                    raise Rejected("千问暂时无法继续。请检查账户额度，或稍后重试。")
                if res.status_code in (400, 404):
                    if err_code == "BadRequest.IllegalEndpoint":
                        raise Rejected("千问业务空间接入地址无效。按量付费请留空使用北京标准域名，或填写 llm-/ws- 开头空间 ID。", "workspace")
                    raise Rejected("千问没有接收本段录音。请核对模型开通情况或接入地址，稍后重试。")
                if res.status_code != 200:
                    raise InputProblem("千问没有接收本段录音。请核对模型开通情况，稍后重试。")
                async for event in _messages(res):
                    if event.get("code") or event.get("error"):
                        raise InputProblem(BAD_RESULT)
                    # Qwen-Audio-4-ASR returns sentence/sentences/text at top level; 3.x nests them under output.
                    out = event["output"] if isinstance(event.get("output"), dict) else event
                    if not isinstance(out, dict):
                        raise InputProblem(BAD_RESULT)
                    # Both text and the diarization array are cumulative. Never
                    # concatenate intermediate hypotheses or count them as receipts.
                    if isinstance(out.get("text"), str):
                        full = out["text"]
                    if out.get("sentences"):
                        # A full history is already ordered. Do not drop a different
                        # speaker when two channels reuse the same sentence ID.
                        sentences = dict(enumerate(out["sentences"], 1))
                    elif out.get("sentence"):
                        item = out["sentence"]
                        sentences[item.get("sentence_id", 1)] = item
                    if event.get("usage"):
                        usage = {k: n for k, n in event["usage"].items()
                                 if k in ("input_tokens", "output_tokens", "duration", "total_tokens")
                                 and type(n) is int and n >= 0}
        items = list(sentences.values())
        if any(s.get("sentence_end") is False for s in items) or (not items and full is None):
            raise InputProblem(BAD_RESULT)
        joined = "".join(s["text"] for s in items)
        if full and "".join(full.split()) != "".join(joined.split()):
            # A non-streamed response may include only the last sentence plus
            # cumulative text. Do not attribute the whole text to that speaker.
            items = [{"text": full}]
        if not joined.strip() and not (full or "").strip() and not usage:
            raise InputProblem(BAD_RESULT)
        rows = [r for s in items for r in _pieces(s, clip, offset, duration, speakers)]
        if any(r["timing"] == "clip" for r in rows):
            rows = [dict(text=full or joined, clip=clip, start_ms=offset, end_ms=offset + duration,
                         timing="clip", speaker="")]
        return {"offset_ms": offset, "duration_ms": duration, "usage": usage,
                "text": full or joined, "turns": rows}
    except httpx.HTTPError:
        raise InputProblem("未收到千问的完整答复。请检查网络。已发出的片段可能计费，重试前请核对。") from None
    except InputProblem:
        raise
    except (TypeError, AttributeError, KeyError, ValueError, IndexError):
        raise InputProblem(BAD_RESULT) from None
