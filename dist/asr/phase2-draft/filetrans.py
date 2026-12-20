"""Beijing Filetrans: one anonymous upload, one submission, resumable result polling."""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit

import httpx

from paper_rag.feedback import InputProblem
from . import qwen

MODEL = "qwen-audio-3.1-asr-flash-filetrans"
POLICY = "https://dashscope.aliyuncs.com/api/v1/uploads"
POLL_INTERVAL = 4
BAD = "千问返回的整段结果不完整。请在结果有效期内继续查询，暂不重新上传。"
UNKNOWN = "没有收到可核对的任务编号。请先在千问平台核实任务与费用。已暂停重发，放弃进度后才能重新提交。"
FAILED = "云端转写失败或结果已过期。请先在千问平台核对任务状态和账单，再决定是否放弃进度重新发送。"
PAUSED = "已暂停获取结果。云端任务可能继续运行并计费，请在结果有效期内继续查询。"


def base(workspace: str) -> str:
    return qwen.endpoint(workspace).split("/services/")[0]


def endpoint(workspace: str) -> str:
    return base(workspace) + "/services/audio/asr/transcription"


def _oss_url(value: str, *, upload=False):
    if not isinstance(value, str) or not value.isascii() or "\\" in value:
        raise InputProblem("千问返回的文件地址不可用。请核对服务地域再试。")
    url = urlsplit(value)
    if (url.scheme != "https" or url.fragment or (upload and url.query) or
            not re.fullmatch(r"(?:[a-z0-9-]+\.)?oss(?:-[a-z0-9-]+)?\.aliyuncs\.com", url.netloc)):
        raise InputProblem("千问返回的文件地址不符合阿里云存储规则，已停止传输。")
    return value


def _task(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value):
        raise InputProblem(UNKNOWN)
    return value


async def _exchange(transport, request, *, maximum=256*1024, json_body=True):
    # Use the transport directly so a signed URL cannot reach httpx INFO
    # access logs, proxy environment variables, cookies or redirect handling.
    request.extensions["timeout"] = httpx.Timeout(120, connect=20).as_dict()
    response = await transport.handle_async_request(request)
    response.request = request
    try:
        if response.status_code in (401, 403):
            raise InputProblem("访问授权无效或已过期。请核对北京地域密钥、模型权限或结果有效期。")
        if response.status_code in (402, 429):
            raise InputProblem("千问暂时无法处理。请核对额度或稍后再试。")
        if response.status_code != 200:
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


async def _upload(transport, headers, recording, running, progress):
    policy = await _exchange(transport, httpx.Request("GET", POLICY, headers=headers,
                              params={"action": "getPolicy", "model": MODEL}))
    data = policy["data"]
    host = _oss_url(data["upload_host"], upload=True)
    folder = data["upload_dir"].rstrip("/")
    if not re.fullmatch(r"[\w./-]{1,1024}", folder) or ".." in folder or folder.startswith("/"):
        raise InputProblem("千问未返回有效的临时上传位置，请稍后再试。")
    name = secrets.token_hex(16) + "." + recording.container
    key = f"{folder}/{name}"
    fields = {"OSSAccessKeyId": data["oss_access_key_id"], "Signature": data["signature"],
              "policy": data["policy"], "x-oss-object-acl": data["x_oss_object_acl"],
              "x-oss-forbid-overwrite": data["x_oss_forbid_overwrite"], "key": key,
              "success_action_status": "200"}
    if fields["x-oss-object-acl"] != "private":
        raise InputProblem("未获得私有临时上传位置，已停止传输。")
    recording.pcm.seek(0)
    size = os.fstat(recording.pcm.fileno()).st_size
    mime = "audio/wav" if recording.container == "wav" else "audio/mp4"
    req = httpx.Request("POST", host, data=fields, files={"file": (name, recording.pcm, mime)})
    stream = req.stream

    async def chunks():
        last = -1
        async for chunk in stream:
            if not running():
                raise Stopped()
            pct = int(recording.pcm.tell() * 100 / size)
            if pct != last:
                last = pct
                progress("上传整段录音副本", pct)
            yield chunk
    req.stream = UploadStream(chunks())
    await _exchange(transport, req, json_body=False)
    return "oss://" + key


class UploadStream(httpx.AsyncByteStream):
    def __init__(self, source):
        self.source = source

    def __aiter__(self):
        return self.source


class Stopped(Exception):
    """User requested a stop at a safe boundary."""


def _decode(data, duration, speakers, usage):
    tracks = data["transcripts"]
    if len(tracks) != 1 or tracks[0].get("channel_id", 0) != 0:
        raise InputProblem(BAD)
    reported = data.get("properties", {}).get("original_duration_in_milliseconds")
    if reported is not None and (type(reported) is not int or abs(reported - duration) > 1500):
        raise InputProblem("返回结果与原录音时长不符。请核实千问任务，不要直接引用。")
    track = tracks[0]
    rows, originals = [], []
    for sentence in track.get("sentences", []):
        text = sentence["text"]
        if not isinstance(text, str):
            raise InputProblem(BAD)
        speaker = sentence.get("speaker_id")
        who = f"说话人 {speaker}" if speakers and type(speaker) is int and speaker >= 0 else ""
        pieces = qwen._pieces(sentence, 1, 0, duration, False)
        for part in pieces:
            if part["timing"] == "clip":
                raise InputProblem("整段结果中有发言缺少可靠的时间码。请核实千问的返回结果。")
            part["speaker"] = who
        rows.extend(pieces)
        originals.append(text)
    if not rows:
        raise InputProblem("整段结果没有带时间码的发言。请检查原录音音量和千问任务。")
    full = track.get("text") or "".join(originals)
    # Preserve the provider's text alongside the individual source turns.
    # Do not promote a partial sentence list to a complete transcript.
    def words(text):
        return "".join(c for c in text if c.isalnum())
    if words(full) != words("".join(originals)):
        raise InputProblem(BAD)
    safe_usage = {k: n for k, n in usage.items()
                  if k in ("input_tokens","output_tokens","duration","total_tokens")
                  and type(n) is int and n >= 0}
    return dict(offset_ms=0, duration_ms=duration, usage=safe_usage, text=full, turns=rows)


async def run(draft, key, progress, checkpoint, current, *, transport=None):
    """Persist the receipt before polling. A missing submit reply never causes auto-resubmit."""
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    state = draft.remote
    speakers = draft.mode in ("speakers", "both")

    def running():
        if draft.stopping:
            return False
        current()
        return True

    async def mark(phase, task_id=""):
        state.update(phase=phase, task_id=task_id)
        await checkpoint()

    try:
        async with transport or httpx.AsyncHTTPTransport(trust_env=False) as wire:
            if state["phase"] == "ready":
                if not running():
                    raise Stopped()
                progress("正在申请临时上传位置")
                location = await _upload(wire, headers, draft.recording, running, progress)
                if not running():
                    raise Stopped()
                params = dict(channel_id=[0], diarization_enabled=speakers,
                              keep_dialect=draft.mode in ("dialect", "both"))
                if speakers and draft.speaker_count:
                    params["speaker_count"] = draft.speaker_count
                submit = httpx.Request("POST", endpoint(draft.workspace),
                         headers={**headers, "X-DashScope-Async": "enable",
                                  "X-DashScope-OssResourceResolve": "enable"},
                         json={"model": MODEL, "input": {"file_urls": [location]}, "parameters": params})
                progress("正在提交整段转写")
                await mark("uncertain")
                if not running():
                    await mark("ready")
                    raise Stopped()
                response = await _exchange(wire, submit)
                await mark("submitted", _task(response["output"]["task_id"]))
            if state["phase"] != "submitted":
                raise InputProblem(UNKNOWN if state["phase"] == "uncertain" else FAILED)
            task = _task(state["task_id"])
            deadline = time.monotonic() + 6*3600
            progress("正在查询原任务")
            while running():
                status = await _exchange(wire, httpx.Request("GET", f"{base(draft.workspace)}/tasks/{task}",
                                                             headers=headers))
                output = status["output"]
                if output.get("task_id") != task:
                    raise InputProblem(BAD)
                stage = output["task_status"]
                if stage == "SUCCEEDED":
                    results = output["results"]
                    if len(results) != 1 or results[0].get("subtask_status") != "SUCCEEDED":
                        await mark("failed", task)
                        raise InputProblem(FAILED)
                    if not running():
                        raise Stopped()
                    progress("正在取回文字与时间码")
                    url = _oss_url(results[0]["transcription_url"])
                    data = await _exchange(wire, httpx.Request("GET", url), maximum=96*1024*1024)
                    return await asyncio.to_thread(_decode, data, draft.times()[-1], speakers,
                                                   status.get("usage") or {})
                if stage in ("FAILED", "CANCELED", "CANCELLED", "UNKNOWN"):
                    await mark("failed", task)
                    raise InputProblem(FAILED)
                if stage not in ("PENDING", "RUNNING"):
                    raise InputProblem(BAD)
                if time.monotonic() >= deadline:
                    raise InputProblem(PAUSED)
                progress("千问正在排队" if stage == "PENDING" else "千问正在区分发言并转写" if speakers else "千问正在转写")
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
