"""Tencent Cloud Hunyuan Hy ASR 3.0 HTTP adapter (TC3-HMAC-SHA256, inline clip verification)."""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import re
import time

import httpx

from paper_rag.feedback import InputProblem

logger = logging.getLogger("paper_rag.transcription")

HOST = "asr.tencentcloudapi.com"
ENDPOINT = f"https://{HOST}/"
SERVICE = "asr"
VERSION = "2019-06-14"
DEFAULT_ENGINE = "16k_zh_large"
MODEL = DEFAULT_ENGINE
MAX_WAV_BYTES = 5 * 1024 * 1024
MAX_CLIP_SECONDS = 150
POLL_INTERVAL = 2.0
MAX_POLL_SECONDS = 180
BAD_RESULT = "混元 Hy ASR 3.0 未返回完整的核验结果。请稍后重试或仅参考原音回听。"


class Rejected(InputProblem):
    """Definite refusal before Tencent Cloud accepted a billable recognition task."""


def _safe_code(raw: object) -> str:
    code = str(raw or "").strip()
    return code if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", code) else "unknown"


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _tc3_headers(secret_id: str, secret_key: str, action: str, payload_bytes: bytes, timestamp: int | None = None) -> dict[str, str]:
    ts = int(time.time()) if timestamp is None else int(timestamp)
    date = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    content_type = "application/json; charset=utf-8"
    canonical_headers = f"content-type:{content_type}\nhost:{HOST}\nx-tc-action:{action.lower()}\n"
    signed_headers = "content-type;host;x-tc-action"
    hashed_payload = hashlib.sha256(payload_bytes).hexdigest()
    canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    credential_scope = f"{date}/{SERVICE}/tc3_request"
    string_to_sign = (
        f"TC3-HMAC-SHA256\n{ts}\n{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )
    secret_date = _hmac_sha256(("TC3" + secret_key).encode("utf-8"), date)
    secret_service = _hmac_sha256(secret_date, SERVICE)
    secret_signing = _hmac_sha256(secret_service, "tc3_request")
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    authorization = (
        f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return {
        "Authorization": authorization,
        "Content-Type": content_type,
        "Host": HOST,
        "X-TC-Action": action,
        "X-TC-Version": VERSION,
        "X-TC-Timestamp": str(ts),
    }


def _validate_credentials(secret_id: str, secret_key: str) -> tuple[str, str]:
    sid = str(secret_id or "").strip()
    skey = str(secret_key or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", sid):
        raise InputProblem("请填写有效的腾讯云 SecretId。", "hunyuan_id")
    if not re.fullmatch(r"[!-~]{8,256}", skey):
        raise InputProblem("请填写有效的腾讯云 SecretKey。", "hunyuan_key")
    return sid, skey


def _validate_engine(engine_model: str = "") -> str:
    eng = str(engine_model or DEFAULT_ENGINE).strip() or DEFAULT_ENGINE
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,64}", eng):
        raise InputProblem("请填写有效的腾讯云语音识别引擎型号（如 16k_zh_large、16k_zh_en_2.0 或 16k_zh）。", "hunyuan_engine")
    return eng


def _parse_detail(data: dict, offset_ms: int, duration_ms: int, speakers: bool, engine_model: str = DEFAULT_ENGINE) -> dict:
    detail = data.get("ResultDetail")
    raw_result = data.get("Result")
    turns: list[dict] = []
    originals: list[str] = []
    if isinstance(detail, list) and detail:
        for item in detail:
            if not isinstance(item, dict):
                continue
            text = str(item.get("FinalSentence") or item.get("SliceSentence") or "").strip()
            if not text:
                continue
            a = item.get("StartMs")
            b = item.get("EndMs")
            valid_time = type(a) is int and type(b) is int and 0 <= a < b <= duration_ms + 500
            spk = item.get("SpeakerId")
            who = f"混元说话人 {spk}" if speakers and type(spk) is int and spk >= 0 else ""
            turns.append({
                "text": text,
                "speaker": who,
                "start_ms": (offset_ms + a) if valid_time else None,
                "end_ms": (offset_ms + min(b, duration_ms)) if valid_time else None,
                "timing": "sentence" if valid_time else "unlocated",
            })
            originals.append(text)
    raw_text = ""
    if originals:
        raw_text = "".join(originals)
    elif isinstance(raw_result, str) and raw_result.strip():
        # Strip Tencent timestamp prefix lines like "[0:0.000,0:2.500]  原话" while preserving verbatim text
        lines = []
        for line in raw_result.splitlines():
            cleaned = re.sub(r"^\[[^\]]+\]\s*", "", line).strip()
            if cleaned:
                lines.append(cleaned)
        raw_text = "".join(lines) if lines else raw_result.strip()
        if raw_text and not turns:
            turns.append({
                "text": raw_text,
                "speaker": "",
                "start_ms": None,
                "end_ms": None,
                "timing": "unlocated",
            })
    if not raw_text:
        raise InputProblem("混元 Hy ASR 3.0 未在该时段识别到文字，请结合原音回听。")
    audio_sec = data.get("AudioDuration")
    usage = {"duration": int(round(audio_sec))} if isinstance(audio_sec, (int, float)) and audio_sec >= 0 else {}
    return {
        "provider": "hunyuan",
        "label": "混元 Hy ASR 3.0",
        "model": engine_model,
        "offset_ms": offset_ms,
        "duration_ms": duration_ms,
        "text": raw_text,
        "turns": turns,
        "usage": usage,
    }


async def verify_clip(
    wav: bytes,
    secret_id: str,
    secret_key: str,
    *,
    engine_model: str = DEFAULT_ENGINE,
    speakers: bool = False,
    offset_ms: int = 0,
    duration_ms: int = 0,
    transport=None,
) -> dict:
    sid, skey = _validate_credentials(secret_id, secret_key)
    eng = _validate_engine(engine_model)
    if not wav or len(wav) > MAX_WAV_BYTES:
        raise InputProblem("混元单次片段核验限制音频不超过 5 MB（约 150 秒），请缩小时间范围。")
    submit_body = {
        "EngineModelType": eng,
        "ChannelNum": 1,
        "ResTextFormat": 2,
        "SourceType": 1,
        "Data": base64.b64encode(wav).decode("ascii"),
        "DataLen": len(wav),
        "SpeakerDiarization": 1 if speakers else 0,
        "FilterPunc": 0,
    }
    submit_bytes = json.dumps(submit_body, separators=(",", ":")).encode("utf-8")
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(60, connect=20),
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        ) as client:
            res = await client.post(
                ENDPOINT,
                content=submit_bytes,
                headers=_tc3_headers(sid, skey, "CreateRecTask", submit_bytes),
            )
            if res.status_code in (401, 403):
                logger.warning("Hunyuan ASR CreateRecTask HTTP %s", res.status_code)
                raise Rejected("腾讯云没有接受混元鉴权，请核对 SecretId（AKID 开头）、SecretKey 与服务权限。")
            if res.status_code != 200:
                logger.warning("Hunyuan ASR CreateRecTask HTTP %s", res.status_code)
                raise InputProblem("混元服务暂时无法受理核验请求，请稍后重试。")
            payload = res.json().get("Response") or {}
            if payload.get("Error"):
                code = _safe_code(payload["Error"].get("Code"))
                logger.warning("Hunyuan ASR CreateRecTask error (code=%s)", code)
                if "AuthFailure" in code or "UnauthorizedOperation" in code:
                    raise Rejected("腾讯云没有接受混元鉴权，请核对 SecretId（AKID 开头）、SecretKey 与服务权限。")
                if any(k in code for k in ("ServiceIsolate", "UserHasNoFreeAmount", "UserHasNoAmount", "ServiceNotOpened", "ResourceUnavailable")):
                    raise Rejected("腾讯云所选引擎尚未开通或无可用资源包/额度（后付费关闭时，免费包仅覆盖 16k_zh 等通用引擎）。")
                if "LimitExceeded" in code or "ResourceInsufficient" in code:
                    raise Rejected("混元服务额度或并发受限，请核对腾讯云账户后再试。")
                if "InvalidParameter" in code or "MissingParameter" in code:
                    raise Rejected("腾讯云未接受本次混元引擎或音频参数，请核对已开通的引擎型号与录音格式。")
                raise InputProblem(BAD_RESULT)
            task_id = (payload.get("Data") or {}).get("TaskId")
            if type(task_id) is not int or task_id <= 0:
                raise InputProblem(BAD_RESULT)

            deadline = time.monotonic() + MAX_POLL_SECONDS
            query_bytes = json.dumps({"TaskId": task_id}, separators=(",", ":")).encode("utf-8")
            while time.monotonic() < deadline:
                poll = await client.post(
                    ENDPOINT,
                    content=query_bytes,
                    headers=_tc3_headers(sid, skey, "DescribeTaskStatus", query_bytes),
                )
                if poll.status_code != 200:
                    raise InputProblem("查询混元核验结果失败，请稍后重试。")
                qresp = poll.json().get("Response") or {}
                if qresp.get("Error"):
                    qcode = _safe_code(qresp["Error"].get("Code"))
                    logger.warning("Hunyuan ASR DescribeTaskStatus error (code=%s)", qcode)
                    raise InputProblem(BAD_RESULT)
                data = qresp.get("Data") or {}
                status = data.get("Status")
                if status == 2:
                    return _parse_detail(data, offset_ms, duration_ms, speakers, eng)
                if status == 3:
                    raise InputProblem("混元 Hy ASR 3.0 核验该时段失败，请缩小范围或稍后重试。")
                if status not in (0, 1):
                    raise InputProblem(BAD_RESULT)
                await asyncio.sleep(POLL_INTERVAL)
            raise InputProblem("混元核验等待超时，请稍后在腾讯云核对任务状态。")
    except InputProblem:
        raise
    except httpx.HTTPError:
        raise InputProblem("连接混元语音服务中断，请检查网络后再试。") from None
    except (ValueError, KeyError, TypeError):
        raise InputProblem(BAD_RESULT) from None
