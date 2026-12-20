"""Strict Beijing Qwen Audio HTTP adapter. No credentials, filenames or audio in receipts."""
from __future__ import annotations

import base64
import json
import re
from typing import AsyncIterator

import httpx

from paper_rag.feedback import InputProblem

MODEL = "qwen-audio-3.1-asr-flash"
BAD_RESULT = "千问未返回完整的转写结果。请核对网络和服务状态，再继续未完成的片段。"


def endpoint(workspace: str) -> str:
    if workspace.lower().startswith("sk-") or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", workspace):
        raise InputProblem("请填写千问北京地域的业务空间 ID，网址和密钥请勿填在这里。", "workspace")
    return (f"https://{workspace}.cn-beijing.maas.aliyuncs.com"
            "/api/v1/services/aigc/multimodal-generation/generation")


def estimate(seconds: float) -> list[float]:
    # CNY per million input/output tokens. Budget scenarios, not a quota or promise.
    return [round(seconds * (i * 0.8 + o * 2.7) / 1_000_000, 5)
            for i, o in ((12, 2), (20, 10))]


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
    who = f"片段 {clip} · 说话人 {speaker}" if speakers and type(speaker) is int else ""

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
                    hotwords: list[str] | None = None, transport=None) -> dict:
    data = "data:audio/wav;base64," + base64.b64encode(wav).decode("ascii")
    speakers = mode == "speakers"
    options: dict = {"speaker_diarization_enabled": True} if speakers else {"keep_dialect": True}
    if hotwords:
        options["vocabulary"] = {term: 4 for term in hotwords}
    body = {
        "model": MODEL,
        "input": {"messages": [{"role": "user", "content": [
            {"type": "input_audio", "input_audio": {"data": data}}]}]},
        "parameters": {"format": "wav", "sample_rate": "16000", **options},
    }
    headers = {"Authorization": "Bearer " + key, "X-DashScope-SSE": "enable"}
    sentences, usage, full = {}, {}, None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(240, connect=20), trust_env=False,
                                     follow_redirects=False, transport=transport) as client:
            async with client.stream("POST", endpoint(workspace), json=body, headers=headers) as res:
                if res.status_code in (401, 403):
                    raise InputProblem("千问没有接受本次授权。请核对北京地域的业务空间、密钥和模型权限。")
                if res.status_code in (402, 429):
                    raise InputProblem("千问暂时无法继续。请检查账户额度，或稍后重试。")
                if res.status_code != 200:
                    raise InputProblem("千问没有接收本段录音。请核对模型开通情况，稍后重试。")
                async for event in _messages(res):
                    if event.get("code") or event.get("error"):
                        raise InputProblem(BAD_RESULT)
                    out = event["output"]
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
