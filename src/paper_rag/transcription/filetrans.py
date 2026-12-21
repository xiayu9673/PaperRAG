"""Beijing Filetrans: one anonymous upload, one submission, resumable result polling."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
from urllib.parse import urlsplit

import httpx

from paper_rag.feedback import InputProblem
from . import qwen

logger = logging.getLogger("paper_rag.transcription")

MODEL = "qwen-audio-3.1-asr-flash-filetrans"
POLICY = "https://dashscope.aliyuncs.com/api/v1/uploads"
POLL_INTERVAL = 4
MAX_POLL_SECONDS = 6 * 3600
MAX_POLL_RETRIES = 3
TEMP_TTL_HOURS = 48
RESULT_TTL_HOURS = 24
DIARIZATION_WARN_SECONDS = 2 * 3600

BAD = "千问返回的整段结果不完整。请在结果有效期内继续查询，暂不重新上传。"
UNKNOWN = "未能确认云端是否已受理本次整段转写。为避免重复计费已暂停重发，请先到千问平台核实任务与账单；确认无误后再放弃进度重发。"
FAILED = "云端整段转写未成功或结果已过期。请先到千问平台核对任务状态与账单，再决定是否放弃进度重新发送。"
PAUSED = "已暂停本机查询。云端任务可能继续运行并计费，请在 24 小时结果有效期内继续查询。"


class Stopped(Exception):
    """User requested a stop at a safe boundary."""


class _Rejected(InputProblem):
    """Definite refusal before a cloud job could be created (safe to revert ready)."""


class _TransientError(InputProblem):
    """Retryable transient 5xx/network hiccup during idempotent status polling."""


def base(workspace: str) -> str:
    return qwen.endpoint(workspace).split("/services/")[0]


def endpoint(workspace: str) -> str:
    return base(workspace) + "/services/audio/asr/transcription"


def estimate(seconds: float) -> list[float]:
    return qwen.estimate(seconds)


def _oss_url(value: str, *, upload: bool = False) -> str:
    if not isinstance(value, str) or not value.isascii() or "\\" in value:
        raise InputProblem("千问返回的文件地址不可用。请核对服务地域再试。")
    url = urlsplit(value)
    if (url.scheme != "https" or url.fragment or (upload and url.query) or
            not re.fullmatch(r"(?:[a-z0-9-]+\.)?oss(?:-[a-z0-9-]+)?\.aliyuncs\.com", url.netloc)):
        raise InputProblem("千问返回的文件地址不符合阿里云存储规则，已停止传输。")
    return value


def _task(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value):
        raise InputProblem(UNKNOWN)
    return value


async def _exchange(transport, request, *, maximum: int = 256 * 1024, json_body: bool = True):
    # Use the transport directly so a signed URL cannot reach httpx INFO
    # access logs, proxy environment variables, cookies or redirect handling.
    request.extensions["timeout"] = httpx.Timeout(120, connect=20).as_dict()
    response = await transport.handle_async_request(request)
    response.request = request
    try:
        if response.status_code != 200:
            err_raw = b""
            try:
                err_raw = await response.aread()
            except Exception:
                pass
            err_code = qwen._error_code(err_raw)
            logger.warning(
                "Qwen Filetrans HTTP %s (host=%s, code=%s)",
                response.status_code,
                request.url.host,
                err_code or "unknown",
            )
            if response.status_code in (401, 403):
                raise _Rejected("访问授权无效或已过期。请核对北京地域密钥、模型权限或结果有效期。")
            if response.status_code in (402, 429):
                raise _Rejected("千问暂时无法处理。请核对额度或稍后再试。")
            if response.status_code in (400, 404):
                if err_code == "BadRequest.IllegalEndpoint":
                    raise _Rejected("千问业务空间接入地址无效。按量付费请留空使用北京标准域名，或填写 llm-/ws- 开头空间 ID。", "workspace")
                raise _Rejected("千问未接受本次参数或音频格式。请核对模型开通状态与录音设置。")
            if response.status_code >= 500:
                raise _TransientError("千问未完成此次操作。请检查服务状态与网络，稍后继续。")
            raise InputProblem("千问未完成此次操作。请检查服务状态与网络，稍后继续。")
        if not json_body:
            return {}
        data = bytearray()
        async for chunk in response.aiter_bytes(65536):
            if len(data) + len(chunk) > maximum:
                raise InputProblem("千问返回的数据超出本机处理范围，请到千问平台检查任务。")
            data.extend(chunk)
        result = json.loads(data)
        if not isinstance(result, dict):
            raise InputProblem(BAD)
        return result
    finally:
        await response.aclose()


class UploadStream(httpx.AsyncByteStream):
    def __init__(self, source):
        self.source = source

    def __aiter__(self):
        return self.source


async def _upload(transport, auth_headers, recording, running, progress) -> str:
    policy = await _exchange(transport, httpx.Request("GET", POLICY, headers=auth_headers,
                             params={"action": "getPolicy", "model": MODEL}))
    data = policy["data"]
    host = _oss_url(data["upload_host"], upload=True)
    folder = data["upload_dir"].rstrip("/")
    if not re.fullmatch(r"[\w./-]{1,1024}", folder) or ".." in folder or folder.startswith("/"):
        raise InputProblem("千问未返回有效的临时上传位置，请稍后再试。")
    if recording.container not in ("wav", "m4a"):
        raise InputProblem("临时录音封装异常，请重新选择原录音。")
    name = secrets.token_hex(16) + "." + recording.container
    key = f"{folder}/{name}"
    fields = {
        "OSSAccessKeyId": data["oss_access_key_id"],
        "Signature": data["signature"],
        "policy": data["policy"],
        "x-oss-object-acl": data["x_oss_object_acl"],
        "x-oss-forbid-overwrite": data["x_oss_forbid_overwrite"],
        "key": key,
        "success_action_status": "200",
    }
    if fields["x-oss-object-acl"] != "private":
        raise InputProblem("未获得私有临时上传位置，已停止传输。")
    recording.pcm.seek(0)
    size = recording.byte_size or os.fstat(recording.pcm.fileno()).st_size
    if size <= 0:
        raise InputProblem("转写所用的临时录音已不完整。请重新选择原录音。")
    mime = "audio/wav" if recording.container == "wav" else "audio/mp4"
    # Upload directly to temporary OSS without forwarding DashScope Authorization headers.
    req = httpx.Request("POST", host, data=fields, files={"file": (name, recording.pcm, mime)})
    stream = req.stream

    async def chunks():
        last = -1
        async for chunk in stream:
            if not running():
                raise Stopped()
            pct = min(99, int(recording.pcm.tell() * 100 / size))
            if pct != last:
                last = pct
                progress("上传整段录音副本", pct)
            yield chunk

    req.stream = UploadStream(chunks())
    await _exchange(transport, req, json_body=False)
    progress("整段录音副本已上传", 100)
    return "oss://" + key


def _decode(data: dict, duration: int, speakers: bool, usage: dict) -> dict:
    tracks = data["transcripts"]
    if not isinstance(tracks, list) or len(tracks) != 1 or tracks[0].get("channel_id", 0) != 0:
        raise InputProblem(BAD)
    reported = data.get("properties", {}).get("original_duration_in_milliseconds")
    if reported is not None and (type(reported) is not int or abs(reported - duration) > 1500):
        raise InputProblem("返回结果与原录音时长不符。请核实千问任务，不要直接引用。")
    track = tracks[0]
    rows, originals = [], []
    for sentence in track.get("sentences", []):
        text = sentence.get("text")
        if not isinstance(text, str):
            raise InputProblem(BAD)
        if not text.strip():
            continue
        speaker = sentence.get("speaker_id")
        who = f"说话人 {speaker}" if speakers and type(speaker) is int and speaker >= 0 else ""
        pieces = qwen._pieces(sentence, 1, 0, duration, False)
        for part in pieces:
            if part["timing"] == "clip":
                part["timing"] = "unlocated"
                part["start_ms"] = None
                part["end_ms"] = None
            part["speaker"] = who
        rows.extend(pieces)
        originals.append(text)
    if not rows:
        raise InputProblem("整段结果没有识别到发言文字。请检查原录音音量和千问任务。")
    full = track.get("text") or "".join(originals)
    if not isinstance(full, str):
        raise InputProblem(BAD)

    # Preserve the provider's text alongside individual source turns.
    # Do not promote a partial sentence list to a complete transcript.
    def words(text: str) -> str:
        return "".join(c for c in text if c.isalnum())

    if words(full) != words("".join(originals)):
        raise InputProblem(BAD)
    safe_usage = {
        k: n for k, n in (usage or {}).items()
        if k in ("input_tokens", "output_tokens", "duration", "total_tokens")
        and type(n) is int and n >= 0
    }
    return dict(offset_ms=0, duration_ms=duration, usage=safe_usage, text=full, turns=rows)


async def run(draft, key: str, progress, checkpoint, current, *, transport=None) -> dict:
    """Persist the receipt before polling. A missing submit reply never causes auto-resubmit."""
    auth_headers = {"Authorization": "Bearer " + key}
    json_headers = {**auth_headers, "Content-Type": "application/json"}
    state = draft.remote
    speakers = draft.mode in ("speakers", "both")

    def running() -> bool:
        if draft.stopping:
            return False
        current()
        return True

    async def mark(phase: str, task_id: str = "") -> None:
        state["phase"] = phase
        state["task_id"] = task_id
        if phase == "submitted" and not state.get("submitted_at"):
            state["submitted_at"] = int(time.time())
        await checkpoint()

    try:
        async with transport or httpx.AsyncHTTPTransport(trust_env=False) as wire:
            if state["phase"] == "ready":
                if not draft.recording:
                    raise InputProblem("请重新选择原录音后再开始上传。")
                if not running():
                    raise Stopped()
                progress("正在申请临时上传位置", 2)
                location = await _upload(wire, auth_headers, draft.recording, running, progress)
                if not running():
                    raise Stopped()
                params = dict(
                    channel_id=[0],
                    diarization_enabled=speakers,
                    keep_dialect=draft.mode in ("dialect", "both"),
                )
                if speakers and draft.speaker_count:
                    params["speaker_count"] = draft.speaker_count
                if getattr(draft, "hotwords", None):
                    params["vocabulary"] = {term: 4 for term in draft.hotwords}
                submit = httpx.Request(
                    "POST",
                    endpoint(draft.workspace),
                    headers={
                        **json_headers,
                        "X-DashScope-Async": "enable",
                        "X-DashScope-OssResourceResolve": "enable",
                    },
                    json={"model": MODEL, "input": {"file_urls": [location]}, "parameters": params},
                )
                progress("正在提交整段转写任务", 25)
                await mark("uncertain")
                if not running():
                    await mark("ready")
                    raise Stopped()
                try:
                    response = await _exchange(wire, submit)
                except _Rejected:
                    await mark("ready")
                    raise
                output = response.get("output") if isinstance(response, dict) else None
                task_id = _task(output.get("task_id") if isinstance(output, dict) else None)
                await mark("submitted", task_id)
            if state["phase"] != "submitted":
                raise InputProblem(UNKNOWN if state["phase"] == "uncertain" else FAILED)
            task = _task(state["task_id"])
            deadline = time.monotonic() + MAX_POLL_SECONDS
            progress("正在查询云端转写任务", 35)
            poll_failures = 0
            while running():
                try:
                    status = await _exchange(
                        wire,
                        httpx.Request("GET", f"{base(draft.workspace)}/tasks/{task}", headers=auth_headers),
                    )
                    poll_failures = 0
                except (httpx.HTTPError, _TransientError):
                    poll_failures += 1
                    if poll_failures > MAX_POLL_RETRIES or not running():
                        raise
                    progress(f"网络波动，正在第 {poll_failures} 次重试查询原任务", 40)
                    try:
                        await asyncio.wait_for(draft.stop_event.wait(), timeout=POLL_INTERVAL)
                    except TimeoutError:
                        continue
                    raise Stopped()
                output = status.get("output")
                if not isinstance(output, dict) or output.get("task_id") != task:
                    raise InputProblem(BAD)
                stage = output.get("task_status")
                if stage == "SUCCEEDED":
                    results = output.get("results")
                    if not isinstance(results, list) or len(results) != 1 or results[0].get("subtask_status") != "SUCCEEDED":
                        await mark("failed", task)
                        raise InputProblem(FAILED)
                    if not running():
                        raise Stopped()
                    progress("正在取回文字与时间码", 90)
                    url = _oss_url(results[0]["transcription_url"])
                    # Download result from signed OSS URL without DashScope Authorization headers.
                    data = await _exchange(wire, httpx.Request("GET", url), maximum=96 * 1024 * 1024)
                    return await asyncio.to_thread(
                        _decode, data, draft.duration_ms, speakers, status.get("usage") or {}
                    )
                if stage in ("FAILED", "CANCELED", "CANCELLED", "UNKNOWN"):
                    await mark("failed", task)
                    raise InputProblem(FAILED)
                if stage not in ("PENDING", "RUNNING"):
                    raise InputProblem(BAD)
                if time.monotonic() >= deadline:
                    raise InputProblem(PAUSED)
                label = "千问正在排队处理整段录音" if stage == "PENDING" else (
                    "千问正在区分说话人并转写" if speakers else "千问正在整段转写"
                )
                progress(label, 45 if stage == "PENDING" else 65)
                try:
                    await asyncio.wait_for(draft.stop_event.wait(), timeout=POLL_INTERVAL)
                except TimeoutError:
                    continue
            raise Stopped()
    except (Stopped, asyncio.CancelledError):
        raise
    except Exception as exc:
        if state["phase"] == "uncertain":
            raise InputProblem(UNKNOWN) from None
        if isinstance(exc, InputProblem):
            raise
        if isinstance(exc, httpx.HTTPError):
            raise InputProblem("千问连接中断。请检查网络，稍后继续。") from None
        raise InputProblem(BAD) from None
