"""Project-scoped local transcription cost, usage and duplicate-risk ledger."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
import threading

from paper_rag.platform_utils import check_unlinked, write_recognition
from . import qwen

CACHE = ".paper-rag-transcription"
LEDGER = "usage.ledger"
MAX_ENTRIES = 500
INPUT_RATE_CNY = 0.8 / 1_000_000
OUTPUT_RATE_CNY = 2.7 / 1_000_000


def _ledger_path(root: Path) -> Path:
    return check_unlinked(root / CACHE / LEDGER, root)


def reported_cny(usage: dict | None, model: str = "") -> float | None:
    if not isinstance(usage, dict):
        return None
    if model == qwen.MODEL_V4:
        dur = usage.get("duration")
        if type(dur) is int and dur >= 0:
            return round(dur * qwen.DURATION_RATE_CNY, 6)
        return None
    inp = usage.get("input_tokens")
    out = usage.get("output_tokens")
    if type(inp) is int and inp >= 0 and type(out) is int and out >= 0:
        return round(inp * INPUT_RATE_CNY + out * OUTPUT_RATE_CNY, 6)
    return None


def load_entries(root: Path) -> list[dict]:
    path = _ledger_path(root)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_bytes())
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    except (OSError, ValueError):
        pass
    return []


_WRITER = threading.RLock()


@contextmanager
def _serial_entry():
    # A successful file and a failed sibling may finish on different
    # threads. Atomic replacement alone does not protect read-modify-write.
    with _WRITER:
        yield


@_serial_entry()
def append_entry(
    root: Path,
    *,
    kind: str,
    recording_name: str,
    audio_sha256: str,
    duration_ms: int,
    range_ms: list[int],
    engine: str,
    model: str,
    mode: str,
    hotword_count: int,
    requests_planned: int,
    requests_sent: int,
    estimate_cny: list[float],
    usage: dict,
    status: str,
    risk: str = "",
    entry_id: str = "",
) -> dict:
    entries = load_entries(root)
    if entry_id:
        for existing in entries:
            if existing.get("id") == entry_id:
                return existing
    safe_usage = {
        k: n for k, n in (usage or {}).items()
        if k in ("input_tokens", "output_tokens", "total_tokens", "duration")
        and type(n) is int and n >= 0
    }
    prior_same_audio = sum(
        1 for e in entries
        if e.get("audio_sha256") == audio_sha256 and e.get("kind") != "segment" and e.get("requests_sent", 0) > 0
    )
    risks = [risk] if risk else []
    if kind != "segment" and requests_sent > 0 and prior_same_audio >= 1:
        risks.append(f"同一录音累计已发起 {prior_same_audio + 1} 次转写，请核对是否重复计费或重复入库。")
    entry = {
        "id": entry_id or secrets.token_hex(8),
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kind": kind,
        "recording_name": recording_name[:120],
        "audio_sha256": audio_sha256,
        "duration_ms": max(0, int(duration_ms)),
        "range_ms": [max(0, int(range_ms[0])), max(0, int(range_ms[1]))],
        "engine": engine,
        "model": model,
        "mode": mode,
        "hotword_count": max(0, int(hotword_count)),
        "requests_planned": max(0, int(requests_planned)),
        "requests_sent": max(0, int(requests_sent)),
        "estimate_cny": [round(float(estimate_cny[0]), 6), round(float(estimate_cny[1]), 6)],
        "usage": safe_usage,
        "reported_cny": reported_cny(safe_usage, model=model),
        "status": status,
        "risk": " ".join(risks),
    }
    entries.append(entry)
    entries = entries[-MAX_ENTRIES:]
    path = _ledger_path(root)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    write_recognition(path, json.dumps(entries, ensure_ascii=False, separators=(",", ":")))
    return entry


def summarize(root: Path, *, pending_items: list[dict] | None = None) -> dict:
    entries = load_entries(root)
    by_model: dict[str, dict] = {}
    by_recording: dict[str, dict] = {}

    for e in entries:
        model = str(e.get("model") or "")
        m_row = by_model.setdefault(model, {
            "model": model,
            "engine": str(e.get("engine") or ""),
            "runs": 0,
            "requests_sent": 0,
            "estimate_low": 0.0,
            "estimate_high": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration": 0,
            "reported_cny": 0.0,
            "has_reported": False,
            "risk_runs": 0,
        })
        m_row["runs"] += 1
        m_row["requests_sent"] += int(e.get("requests_sent") or 0)
        est = e.get("estimate_cny") or [0.0, 0.0]
        m_row["estimate_low"] = round(m_row["estimate_low"] + float(est[0]), 6)
        m_row["estimate_high"] = round(m_row["estimate_high"] + float(est[1]), 6)
        u = e.get("usage") or {}
        m_row["input_tokens"] += int(u.get("input_tokens") or 0)
        m_row["output_tokens"] += int(u.get("output_tokens") or 0)
        m_row["total_tokens"] += int(u.get("total_tokens") or 0)
        m_row["duration"] += int(u.get("duration") or 0)
        if e.get("reported_cny") is not None:
            m_row["reported_cny"] = round(m_row["reported_cny"] + float(e["reported_cny"]), 6)
            m_row["has_reported"] = True
        if e.get("risk"):
            m_row["risk_runs"] += 1

        sha = str(e.get("audio_sha256") or "")
        rec_key = sha or hashlib.sha256(str(e.get("recording_name") or "").encode()).hexdigest()
        r_row = by_recording.setdefault(rec_key, {
            "audio_sha256": sha,
            "name": str(e.get("recording_name") or "未命名录音"),
            "duration_ms": int(e.get("duration_ms") or 0),
            "runs": 0,
            "segment_runs": 0,
            "models": [],
            "requests_sent": 0,
            "estimate_low": 0.0,
            "estimate_high": 0.0,
            "total_tokens": 0,
            "reported_cny": 0.0,
            "has_reported": False,
            "risks": [],
            "last_at": "",
        })
        r_row["name"] = str(e.get("recording_name") or r_row["name"])
        if e.get("kind") == "segment":
            r_row["segment_runs"] += 1
        else:
            r_row["runs"] += 1
        if model and model not in r_row["models"]:
            r_row["models"].append(model)
        r_row["requests_sent"] += int(e.get("requests_sent") or 0)
        r_row["estimate_low"] = round(r_row["estimate_low"] + float(est[0]), 6)
        r_row["estimate_high"] = round(r_row["estimate_high"] + float(est[1]), 6)
        r_row["total_tokens"] += int(u.get("total_tokens") or 0)
        if e.get("reported_cny") is not None:
            r_row["reported_cny"] = round(r_row["reported_cny"] + float(e["reported_cny"]), 6)
            r_row["has_reported"] = True
        if e.get("risk") and e["risk"] not in r_row["risks"]:
            r_row["risks"].append(e["risk"])
        if str(e.get("recorded_at") or "") > r_row["last_at"]:
            r_row["last_at"] = str(e.get("recorded_at") or "")

    active_risks = []
    for p in pending_items or []:
        phase = p.get("remote_phase")
        if phase == "uncertain":
            active_risks.append({
                "name": p.get("name", ""),
                "reason": "整段任务提交结果不明，已暂停重发，请先到千问平台核实是否已计费。",
            })
        elif phase == "submitted":
            active_risks.append({
                "name": p.get("name", ""),
                "reason": "云端整段任务仍在运行或待取回结果，可能继续计费，请优先使用「继续查询结果」而非重新提交。",
            })

    recordings = sorted(by_recording.values(), key=lambda r: r["last_at"], reverse=True)
    models = sorted(by_model.values(), key=lambda m: m["model"])
    return {
        "total_runs": len(entries),
        "by_model": models,
        "by_recording": recordings,
        "active_risks": active_risks,
        "risk_count": len(active_risks) + sum(1 for r in recordings if r["risks"]),
        "recent": list(reversed(entries[-30:])),
    }
