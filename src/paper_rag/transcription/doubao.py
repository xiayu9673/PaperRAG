"""Volcengine Doubao Seed-ASR 2.0 Flash HTTP adapter (inline clip verification)."""
from __future__ import annotations

import base64
import logging
import re
import uuid

import httpx

from paper_rag.feedback import InputProblem

logger = logging.getLogger("paper_rag.transcription")

ENDPOINT = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash"
DEFAULT_RESOURCE_ID = "volc.seedasr.auc"
MODEL = "doubao-asr-2.0"
MAX_WAV_BYTES = 10 * 1024 * 1024
BAD_RESULT = "豆包录音文件识别 2.0 未返回完整的核验结果。请稍后重试或仅参考原音回听。"


class Rejected(InputProblem):
    """Definite refusal before Volcengine accepted a billable recognition request."""


def _validate_credentials(api_key: str, resource_id: str = "") -> tuple[str, str]:
    key = str(api_key or "").strip()
    if not re.fullmatch(r"[!-~]{8,256}", key):
        raise InputProblem("请填写有效的豆包语音 API Key（X-Api-Key）。", "doubao_key")
    rid = str(resource_id or DEFAULT_RESOURCE_ID).strip() or DEFAULT_RESOURCE_ID
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,80}", rid):
        raise InputProblem("请填写有效的豆包语音资源 ID（如 volc.seedasr.auc）。", "doubao_resource")
    return key, rid


def _parse_response(payload: dict, offset_ms: int, duration_ms: int, speakers: bool, resource_id: str) -> dict:
    result = payload.get("result")
    if not isinstance(result, dict):
        raise InputProblem(BAD_RESULT)
    utterances = result.get("utterances")
    turns: list[dict] = []
    originals: list[str] = []
    if isinstance(utterances, list) and utterances:
        for item in utterances:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            a = item.get("start_time")
            b = item.get("end_time")
            valid_time = type(a) is int and type(b) is int and 0 <= a < b <= duration_ms + 500
            additions = item.get("additions") if isinstance(item.get("additions"), dict) else {}
            spk = additions.get("speaker")
            if spk is None:
                spk = item.get("speaker")
            who = f"豆包说话人 {spk}" if speakers and spk not in (None, "") else ""
            turns.append({
                "text": text,
                "speaker": who,
                "start_ms": (offset_ms + a) if valid_time else None,
                "end_ms": (offset_ms + min(b, duration_ms)) if valid_time else None,
                "timing": "sentence" if valid_time else "unlocated",
            })
            originals.append(text)
    raw_text = str(result.get("text") or "").strip()
    if not raw_text and originals:
        raw_text = "".join(originals)
    if not raw_text:
        raise InputProblem("豆包录音文件识别 2.0 未在该时段识别到文字，请结合原音回听。")
    if not turns:
        turns.append({
            "text": raw_text,
            "speaker": "",
            "start_ms": None,
            "end_ms": None,
            "timing": "unlocated",
        })
    audio_info = payload.get("audio_info") if isinstance(payload.get("audio_info"), dict) else {}
    dur = audio_info.get("duration")
    usage = {"duration": int(round(dur / 1000))} if type(dur) is int and dur >= 0 else {}
    return {
        "provider": "doubao",
        "label": "豆包录音文件识别 2.0",
        "model": resource_id,
        "offset_ms": offset_ms,
        "duration_ms": duration_ms,
        "text": raw_text,
        "turns": turns,
        "usage": usage,
    }


async def verify_clip(
    wav: bytes,
    api_key: str,
    *,
    resource_id: str = DEFAULT_RESOURCE_ID,
    speakers: bool = False,
    offset_ms: int = 0,
    duration_ms: int = 0,
    transport=None,
) -> dict:
    key, rid = _validate_credentials(api_key, resource_id)
    if not wav or len(wav) > MAX_WAV_BYTES:
        raise InputProblem("豆包单次片段核验限制音频不超过 10 MB，请缩小时间范围。")
    headers = {
        "Content-Type": "application/json",
        "X-Api-Key": key,
        "X-Api-Resource-Id": rid,
        "X-Api-Request-Id": str(uuid.uuid4()),
        "X-Api-Sequence": "-1",
    }
    body = {
        "user": {"uid": "paperrag-crosscheck"},
        "audio": {"format": "wav", "data": base64.b64encode(wav).decode("ascii")},
        "request": {
            "model_name": "bigmodel",
            "enable_itn": False,
            "enable_punc": True,
            "enable_ddc": False,
            "show_utterances": True,
            "enable_speaker_info": bool(speakers),
        },
    }
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(90, connect=20),
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        ) as client:
            res = await client.post(ENDPOINT, json=body, headers=headers)
            if res.status_code in (401, 403):
                logger.warning("Doubao ASR HTTP %s", res.status_code)
                raise Rejected("火山引擎没有接受豆包语音鉴权，请核对 API Key 与资源 ID 权限。")
            if res.status_code in (402, 429):
                logger.warning("Doubao ASR HTTP %s", res.status_code)
                raise Rejected("豆包语音服务额度或并发受限，请核对火山引擎账户后再试。")
            if res.status_code != 200:
                logger.warning("Doubao ASR HTTP %s", res.status_code)
                raise InputProblem("豆包语音服务暂时无法完成核验，请稍后重试。")
            status_code = str(res.headers.get("X-Api-Status-Code") or "").strip()
            if status_code and status_code != "20000000":
                safe_sc = status_code if re.fullmatch(r"[A-Za-z0-9._-]{1,32}", status_code) else "unknown"
                logger.warning("Doubao ASR API status (code=%s)", safe_sc)
                if status_code.startswith("45"):
                    raise Rejected("豆包语音服务额度或并发受限，请核对账户后再试。")
                if status_code.startswith("40"):
                    raise Rejected("火山引擎没有接受豆包语音请求，请核对资源 ID 与音频格式。")
                raise InputProblem(BAD_RESULT)
            payload = res.json()
            if not isinstance(payload, dict):
                raise InputProblem(BAD_RESULT)
            return _parse_response(payload, offset_ms, duration_ms, speakers, rid)
    except InputProblem:
        raise
    except httpx.HTTPError:
        raise InputProblem("连接豆包语音服务中断，请检查网络后再试。") from None
    except (ValueError, KeyError, TypeError):
        raise InputProblem(BAD_RESULT) from None
