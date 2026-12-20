"""Parse original turns for audit and playback, independently of retrieval chunks."""
from __future__ import annotations

import html
import json
import math
import re
from pathlib import Path
from typing import Any

from docx.text.paragraph import Paragraph

from paper_rag.feedback import InputProblem
from paper_rag.office_input import read_word
from paper_rag.parsers import _format_docx_table, _iter_docx_items, _read_text_with_fallback

TRANSCRIPT_FORMATS = {".docx", ".txt", ".md", ".markdown", ".srt", ".vtt", ".json"}
SUBTITLE_FORMATS = {".srt", ".vtt"}
STRUCTURED_TRANSCRIPT_FORMATS = {".srt", ".vtt", ".json"}
_MAX_JSON_BYTES = 16 * 1024 * 1024
_CLOCK = r"(?:\d{1,3}[:：])?\d{1,3}[:：]\d{1,2}(?:[.,]\d{1,3})?"
_TIME = re.compile(rf"(?<!\d)({_CLOCK})(?!\d|[:：]\d)")
_RANGE = re.compile(rf"^\s*(?:-->|[-~～—至])\s*({_CLOCK})(?!\d)")
_CUE_TIME = re.compile(
    rf"^\s*({_CLOCK})\s*-->\s*({_CLOCK})(?:\s+.*)?$"
)
_VTT_VOICE = re.compile(r"^<v(?:\.[^>\s]+)*\s+([^>]+)>(.*)$", re.I | re.S)
_SUBTITLE_TAG = re.compile(
    r"</?(?:i|b|u|c|v|ruby|rt|lang|font)(?:\.[^>\s]+)*(?:\s+[^>]*)?>|<\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3}>|\{\\[^}]+\}",
    re.I,
)
_SPEAKER = r"(?:说话人|发言人|讲者|访谈员|受访者|采访者|研究者|调查员|记录员|主持人?|提问|回答|speaker|问|答|[QA])\s*[A-Za-z0-9_一二三四五六七八九十甲乙丙丁\-]{0,10}"
# A bare name is a label only when separated by punctuation or a clock.
_LABEL = r"(?:%s|[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_\-]{0,12})" % _SPEAKER
_WITHOUT = re.compile(rf"^({_LABEL})\s*[:：]\s*(.*)$", re.I)
_BRACKET_SPEAKER = re.compile(rf"^[\[【（(]\s*({_LABEL})\s*[\]】）)]\s*[:：]?\s*(.+)$", re.I)
_LABEL_ONLY = re.compile(rf"^{_SPEAKER}$", re.I)
# A bare name with a short clock can be speech. Only treat it as a cue when
# the same speaker has a sustained timeline across the one-hour boundary.
CLOCK_PARSER = 3
_TIMELINE_CUE = re.compile(rf"^({_LABEL})[ \t　]+(?:(\d{{1,3}})[:：])?([0-5]\d[:：][0-5]\d)$", re.I)
_MARKUP = re.compile(r"^\s*(?:#{1,6}\s+)?(?:\*\*)?")
_MS_ONLY_KEYS = frozenset({"bg", "ed", "start_ms", "end_ms", "begin_ms", "stop_ms"})
_MS_PREFERRED_KEYS = frozenset({
    "begin_time", "end_time", "start_time", "stop_time",
    "begintime", "endtime", "starttime", "stoptime",
    "begin", "offset",
})
_START_KEYS = ("start_ms", "bg", "begin_time", "BeginTime", "start_time", "startTime", "start", "Start", "begin")
_END_KEYS = ("end_ms", "ed", "end_time", "EndTime", "stop_time", "endTime", "end", "End")
_SPEAKER_KEYS = ("speaker_name", "speakerName", "SpeakerName", "speaker", "Speaker", "speaker_id", "speakerId", "SpeakerId", "role", "rl", "si")
_TEXT_KEYS = ("text", "Text", "onebest", "content", "Content", "transcript", "Transcript", "sentence", "Sentence")
_NON_TRANSCRIPT_KEYS = frozenset({"DOI", "ISBN", "ISSN", "issued", "container-title", "dependencies", "devDependencies", "compilerOptions"})


def seconds(text: str) -> float | None:
    text = text.replace("：", ":").replace(",", ".")
    if not re.fullmatch(_CLOCK, text):
        return None
    parts = text.split(":")
    hour, minute, second = int(parts[0]) if len(parts) == 3 else 0, int(parts[-2]), float(parts[-1])
    if second >= 60 or (len(parts) == 3 and minute >= 60):
        return None
    return hour * 3600 + minute * 60 + second


def time_label(value: float | None) -> str:
    if value is None:
        return ""
    n = round(value * 1000)
    total, ms = divmod(n, 1000)
    return f"{total // 3600:02}:{total // 60 % 60:02}:{total % 60:02}" + (
        f".{ms:03d}".rstrip("0") if ms else ""
    )


def _short_cue_lines(lines):
    timelines = {}
    for i, (_, line) in enumerate(lines):
        m = _TIMELINE_CUE.fullmatch(line.strip())
        if m and not _LABEL_ONLY.fullmatch(m[1]):
            clock = (m[2] + ":" if m[2] else "") + m[3]
            timelines.setdefault(m[1], []).append((i, seconds(clock), bool(m[2]), m[3]))
    cues = {}
    for name, seq in timelines.items():
        short = [s for s in seq if not s[2]]
        long = [s for s in seq if s[2] and s[1] is not None and s[1] >= 3600]
        if len({x[1] for x in short}) < 3 or len({x[1] for x in long}) < 2:
            continue
        if short[-1][0] >= long[0][0] or any(x[1] is None for x in seq):
            continue
        if any(a[1] > b[1] for a, b in zip(seq, seq[1:])):
            continue
        for i, _, _, clock in short:
            if i + 1 == len(lines):
                continue
            following = lines[i + 1][1].strip()
            if following and not _TIMELINE_CUE.fullmatch(following) and _header(following) is None:
                cues[i] = name, clock, "", ""
    return cues


def _header(line: str) -> tuple[str, str, str, str] | None:
    candidate = _MARKUP.sub("", line).strip()
    if re.match(r"(?:https?|file|ftp)://", candidate, re.I):
        return None
    name = clock = end = ""
    tail = candidate
    # Locate the *whole* clock first. In "受访者 01:03:21" a greedy label
    # pattern would otherwise consume 01 as the interviewee ID.
    if match := _TIME.search(candidate, 0, 96):
        prefix = candidate[:match.start()]
        label = prefix.rstrip(" \t[【（(:：*")
        # After a speaker separator, an unbracketed time is speech. It may
        # even be the entire answer. A clock in brackets is an explicit cue.
        bracketed = prefix.rstrip(" *\t").endswith(("[", "【", "（", "("))
        spoken = prefix.rstrip(" *\t").endswith((":", "：")) and not bracketed
        following = candidate[match.end():]
        short_clock = match[1].replace("：", ":").count(":") == 1
        attached = (short_clock and not bracketed and bool(following) and
                    not following[0].isspace() and following[0] not in ":：*" and
                    not _RANGE.match(following))
        # In “我说的是8:30” the colon belongs to the time, not to a
        # fictitious speaker named “我说的是8”. Do not fall through to _WITHOUT.
        if prefix and prefix == label and not re.search(r"[:：]", prefix):
            return None
        if (short_clock and not bracketed and not spoken and prefix and
                not _LABEL_ONLY.fullmatch(label) and not re.search(r"[:：]", prefix)):
            return None
        if attached and not spoken and _LABEL_ONLY.fullmatch(label):
            return label, "", "", candidate[match.start():]
        if not spoken and not attached and (not label or (prefix != label and re.fullmatch(_LABEL, label, re.I))):
            name = label
            clock = match[1]
            tail = candidate[match.end():].lstrip(" \t]】)）")
            if second := _RANGE.match(tail):
                end = second[1]
                tail = tail[second.end():].lstrip(" \t]】)）")
            tail = tail.removeprefix("：").removeprefix(":").lstrip()
    if not name:
        if match := _WITHOUT.match(tail):
            name, tail = match.groups()
        elif _LABEL_ONLY.fullmatch(tail) and tail not in {"问", "答", "回答", "提问"}:
            name, tail = tail, ""
        elif not clock:
            return None
    if "**" in line[:60]:
        tail = tail.removeprefix("**").lstrip()
    return name.strip(), clock, end, tail


def _clean_subtitle_line(line: str) -> str:
    cleaned = _SUBTITLE_TAG.sub("", line)
    return html.unescape(cleaned).replace("\u00a0", " ").strip()


def _extract_inline_speaker(line: str) -> tuple[str, str]:
    text = line.strip()
    if not text or re.match(r"(?:https?|file|ftp)://", text, re.I):
        return "", text
    if match := _BRACKET_SPEAKER.match(text):
        name, rest = match.group(1).strip(), match.group(2).strip()
        if name and rest and not name.isdigit():
            return name, rest
    if match := _WITHOUT.match(text):
        name, rest = match.group(1).strip(), match.group(2).strip()
        if name and rest and not name.isdigit():
            return name, rest
    return "", text


def _parse_subtitle_turns(text: str, *, is_vtt: bool) -> list[dict]:
    raw_lines = text.lstrip("\ufeff").splitlines()
    total = len(raw_lines)
    idx = 0
    if is_vtt:
        while idx < total and not raw_lines[idx].strip():
            idx += 1
        if idx < total and raw_lines[idx].strip().upper().startswith("WEBVTT"):
            idx += 1
            while idx < total and raw_lines[idx].strip():
                idx += 1

    turns: list[dict] = []
    cue_clock = cue_end = cue_speaker = ""
    cue_body: list[str] = []
    cue_first = cue_last = 0
    in_cue = False
    skip_block = False

    def finish() -> None:
        nonlocal cue_clock, cue_end, cue_speaker, cue_body, cue_first, cue_last, in_cue
        if in_cue and cue_body:
            speaker = cue_speaker
            lines = list(cue_body)
            if not speaker and lines:
                extracted, rest = _extract_inline_speaker(lines[0])
                if extracted and rest:
                    speaker = extracted
                    lines[0] = rest
            original = "\n".join(lines).strip()
            if original:
                loc = f"L{cue_first}" + (f"-L{cue_last}" if cue_first != cue_last else "")
                turns.append({
                    "id": f"S{len(turns) + 1:06d}",
                    "speaker": speaker,
                    "start": seconds(cue_clock),
                    "original": original,
                    "clock": cue_clock,
                    "end_clock": cue_end,
                    "location": loc,
                    "line_start": cue_first,
                    "line_end": cue_last,
                })
        cue_clock = cue_end = cue_speaker = ""
        cue_body = []
        cue_first = cue_last = 0
        in_cue = False

    while idx < total:
        pos = idx + 1
        raw = raw_lines[idx]
        stripped = raw.strip()
        idx += 1
        if skip_block:
            if not stripped:
                skip_block = False
            continue
        if not stripped:
            finish()
            continue
        if not in_cue and is_vtt and re.match(r"^(?:NOTE|STYLE|REGION)(?:\s|$)", stripped):
            skip_block = True
            continue
        if match := _CUE_TIME.match(stripped):
            finish()
            cue_clock, cue_end = match.group(1), match.group(2)
            in_cue = True
            continue
        if in_cue:
            # Handle consecutive cues without an intervening blank line when a
            # numeric cue index immediately precedes the next timestamp line.
            if stripped.isdigit() and idx < total and _CUE_TIME.match(raw_lines[idx].strip()):
                finish()
                continue
            line_text = raw.strip()
            if is_vtt and not cue_speaker:
                if vmatch := _VTT_VOICE.match(line_text):
                    cue_speaker = html.unescape(vmatch.group(1)).strip()
                    line_text = vmatch.group(2)
            cleaned = _clean_subtitle_line(line_text)
            if cleaned:
                cue_first = cue_first or pos
                cue_last = pos
                cue_body.append(cleaned)
            continue
        # Outside a cue: ignore SRT sequence numbers or VTT cue identifiers right before a timestamp.
        if idx < total and _CUE_TIME.match(raw_lines[idx].strip()):
            continue

    finish()
    if not turns:
        label = "VTT" if is_vtt else "SRT"
        raise InputProblem(f"没有读到有效的 {label} 字幕时间码或正文，请检查文件格式。")
    return turns


def _format_speaker(raw: Any) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    if isinstance(raw, (list, tuple)):
        return ""
    if isinstance(raw, dict):
        for key in ("name", "speaker_name", "speakerName", "label", "title", "id", "speaker_id", "speakerId"):
            if key in raw and raw[key] not in (None, ""):
                return _format_speaker(raw[key])
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    if re.fullmatch(r"\d{1,3}", text):
        return f"说话人 {text}"
    return text[:80]


def _words_text(words: Any) -> tuple[str, Any, Any, str, str]:
    if not isinstance(words, list) or not words:
        return "", None, None, "", ""
    parts: list[str] = []
    first_start = last_end = None
    start_key = end_key = ""
    for w in words:
        if isinstance(w, str):
            parts.append(w)
            continue
        if not isinstance(w, dict):
            continue
        piece = ""
        for k in ("Text", "text", "word", "Word", "w", "content"):
            if isinstance(w.get(k), str):
                piece = w[k]
                break
        if piece:
            parts.append(piece)
        if first_start is None:
            for k in _START_KEYS:
                if w.get(k) is not None:
                    first_start, start_key = w[k], k
                    break
        for k in _END_KEYS:
            if w.get(k) is not None:
                last_end, end_key = w[k], k
                break
    if not parts:
        return "", None, None, "", ""
    # Join CJK words directly; preserve spacing for Latin words.
    joined = parts[0]
    for nxt in parts[1:]:
        if not nxt:
            continue
        if (joined and joined[-1].isascii() and joined[-1].isalnum()
                and nxt[0].isascii() and nxt[0].isalnum()):
            joined += " " + nxt
        else:
            joined += nxt
    return joined.strip(), first_start, last_end, start_key, end_key


def _unpack_iflytek_lattice(items: list[Any]) -> list[dict]:
    extracted: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_best = item.get("json_1best")
        if isinstance(raw_best, str):
            try:
                raw_best = json.loads(raw_best)
            except ValueError:
                continue
        if not isinstance(raw_best, dict):
            continue
        st = raw_best.get("st")
        if not isinstance(st, dict):
            continue
        words: list[str] = []
        for rt in st.get("rt") or []:
            if not isinstance(rt, dict):
                continue
            for ws in rt.get("ws") or []:
                if not isinstance(ws, dict):
                    continue
                cw = ws.get("cw")
                if isinstance(cw, list) and cw and isinstance(cw[0], dict):
                    w = cw[0].get("w")
                    if isinstance(w, str):
                        words.append(w)
        text = "".join(words).strip()
        if text:
            extracted.append({
                "bg": st.get("bg"),
                "ed": st.get("ed"),
                "speaker": st.get("rl") or st.get("si") or "",
                "text": text,
            })
    return extracted


def _extract_json_entries(data: Any) -> list[dict] | None:
    if isinstance(data, dict):
        if any(k in data for k in _NON_TRANSCRIPT_KEYS):
            return None
        # iFlytek orderResult wrapper (content.orderResult or orderResult)
        order = data.get("orderResult")
        if order is None and isinstance(data.get("content"), dict):
            order = data["content"].get("orderResult")
        if isinstance(order, str):
            try:
                order = json.loads(order)
            except ValueError:
                order = None
        if isinstance(order, dict):
            for lkey in ("lattice2", "lattice"):
                if isinstance(order.get(lkey), list):
                    unpacked = _unpack_iflytek_lattice(order[lkey])
                    if unpacked:
                        return unpacked
        for lkey in ("lattice2", "lattice"):
            if isinstance(data.get(lkey), list):
                unpacked = _unpack_iflytek_lattice(data[lkey])
                if unpacked:
                    return unpacked

        # Nested vendor containers: Tingwu / Aliyun / Deepgram / Feishu / Whisper
        nested_paths = (
            ("Transcription", "Paragraphs"),
            ("transcription", "paragraphs"),
            ("Transcription", "Sentences"),
            ("transcription", "sentences"),
            ("Result", "Sentences"),
            ("result", "sentences"),
            ("FlashResult", "sentences"),
            ("results", "utterances"),
            ("data", "utterances"),
            ("data", "sentences"),
            ("data", "paragraphs"),
            ("data", "segments"),
            ("data", "transcript"),
        )
        for parent, child in nested_paths:
            box = data.get(parent)
            if isinstance(box, dict) and isinstance(box.get(child), list):
                items = [x for x in box[child] if isinstance(x, dict)]
                if items:
                    return items

        # Alibaba / DashScope transcripts: [{"sentences": [...]}]
        if isinstance(data.get("transcripts"), list):
            collected: list[dict] = []
            for tr in data["transcripts"]:
                if isinstance(tr, dict):
                    for key in ("sentences", "paragraphs", "utterances", "segments"):
                        if isinstance(tr.get(key), list):
                            collected.extend(x for x in tr[key] if isinstance(x, dict))
            if collected:
                return collected

        # Direct top-level segment arrays
        for key in ("segments", "utterances", "sentences", "paragraphs", "chunks", "transcript"):
            val = data.get(key)
            if isinstance(val, list):
                items = [x for x in val if isinstance(x, dict)]
                if items:
                    return items
        return None

    if isinstance(data, list):
        items = [x for x in data if isinstance(x, dict)]
        if not items or len(items) != len(data):
            return None
        if any(any(k in item for k in _NON_TRANSCRIPT_KEYS) for item in items[:10]):
            return None
        has_cue = any(
            any(k in item for k in _START_KEYS)
            or any(k in item for k in _END_KEYS)
            or "timestamp" in item
            or any(k in item for k in _SPEAKER_KEYS)
            for item in items[:20]
        )
        return items if has_cue else None

    return None


def _raw_time_value(item: dict, keys: tuple[str, ...]) -> tuple[Any, str]:
    for key in keys:
        if key in item and item[key] is not None and item[key] != "":
            return item[key], key
    return None, ""


def _json_seconds(value: Any, key: str, default_unit: str) -> float | None:
    """Respect explicit field units. Absolute position is not evidence of milliseconds."""
    if isinstance(value, str):
        value = value.strip()
        if ":" in value or "：" in value:
            return seconds(value)
        if not re.fullmatch(r"\d+(?:\.\d+)?", value):
            return None
    elif type(value) not in (int, float):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    if key.lower() in _MS_ONLY_KEYS:
        unit = "ms"
    elif default_unit:
        unit = default_unit
    elif key.lower() in _MS_PREFERRED_KEYS or key in ("Start", "End"):
        unit = "ms"
    else:
        # Whisper segments, Deepgram utterances and HF timestamp pairs use seconds.
        unit = "s"
    value = number / 1000 if unit == "ms" else number
    return round(value, 3) if 0 <= value <= 3_600_000 else None


def _json_unit(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    unit = str(data.get("time_unit") or data.get("timeUnit") or "").lower()
    if unit in {"ms", "millisecond", "milliseconds"}:
        return "ms"
    if unit in {"s", "sec", "second", "seconds"}:
        return "s"
    # AssemblyAI uses integer milliseconds for utterance start/end.
    if isinstance(data.get("utterances"), list) and (
            "audio_duration" in data or "audio_url" in data or "assemblyai" in str(data.get("provider", "")).lower()):
        return "ms"
    return ""


def parse_transcript_json(text: str) -> list[dict]:
    """Parse common ASR vendor JSON transcripts into normalized turn records."""
    if len(text.encode("utf-8", errors="ignore")) > _MAX_JSON_BYTES:
        raise InputProblem("这份 JSON 文件体积过大（超过 16 MB），请拆分后再导入。")
    try:
        data = json.loads(text.lstrip("\ufeff"))
    except (ValueError, RecursionError) as exc:
        raise InputProblem("无法解析这份 JSON 文件，请检查文件内容是否完整。") from exc

    entries = _extract_json_entries(data)
    if not entries:
        raise InputProblem(
            "这份 JSON 不是常见转写格式（支持 Whisper、通义听悟、飞书妙记、讯飞听见及标准分段 JSON）。"
        )

    # A chat export with role/content pairs or an arbitrary list of text chunks
    # must not enter the knowledge base through recursive folder discovery.
    role_only = {"assistant", "system", "developer", "tool", "user", "function"}
    if any(str(item.get("role", "")).strip().lower() in role_only for item in entries):
        raise InputProblem("这份 JSON 更像会话记录，请选择带发言人或时间码的转写文件。")
    unit = _json_unit(data)
    generated = isinstance(data, dict) and isinstance(data.get("source"), dict) and bool(
        data["source"].get("audio_sha256") and data["source"].get("clips"))
    raw_records: list[dict] = []
    for item in entries:
        body = ""
        for k in _TEXT_KEYS:
            v = item.get(k)
            if isinstance(v, str) and v.strip():
                body = v.strip()
                break
        w_text, w_start, w_end, w_skey, w_ekey = "", None, None, "", ""
        words = item.get("Words") if isinstance(item.get("Words"), list) else item.get("words")
        if words:
            w_text, w_start, w_end, w_skey, w_ekey = _words_text(words)
        if not body and w_text:
            body = w_text
        if not body:
            continue

        speaker = ""
        for k in _SPEAKER_KEYS:
            if k in item and item[k] not in (None, ""):
                speaker = _format_speaker(item[k])
                if speaker:
                    break
        if not speaker and not generated:
            extracted, rest = _extract_inline_speaker(body)
            if extracted and rest:
                speaker, body = extracted, rest

        s_val, s_key = _raw_time_value(item, _START_KEYS)
        e_val, e_key = _raw_time_value(item, _END_KEYS)
        ts = item.get("timestamp")
        if s_val is None and isinstance(ts, (list, tuple)) and ts:
            s_val, s_key = ts[0], "timestamp"
            if len(ts) > 1 and e_val is None:
                e_val, e_key = ts[1], "timestamp"
        if s_val is None and w_start is not None:
            s_val, s_key = w_start, w_skey
        if e_val is None and w_end is not None:
            e_val, e_key = w_end, w_ekey

        raw_records.append({
            "speaker": speaker,
            "original": body,
            "start": _json_seconds(s_val, s_key, unit),
            "end": _json_seconds(e_val, e_key, unit),
            "timing": item.get("timing") if generated else None,
            "speaker_field": any(_format_speaker(item.get(k)) for k in _SPEAKER_KEYS),
        })

    if not generated and not any(r["speaker_field"] or r["start"] is not None for r in raw_records):
        raise InputProblem(
            "这份 JSON 里没有读到有效的转录文字（支持 Whisper、通义听悟、飞书妙记、讯飞听见及标准分段 JSON）。"
        )

    turns: list[dict] = []
    for idx, rec in enumerate(raw_records, 1):
        start_sec, end_sec = rec["start"], rec["end"]
        turns.append({
            "id": f"S{idx:06d}",
            **({"source_timing": rec["timing"]} if rec["timing"] in ("clip", "word", "sentence", "unlocated") else {}),
            "speaker": rec["speaker"],
            "start": start_sec,
            "original": rec["original"],
            "clock": time_label(start_sec) if start_sec is not None else "",
            "end_clock": time_label(end_sec) if end_sec is not None else "",
            "location": f"#{idx}",
            "line_start": idx,
            "line_end": idx,
        })
    return turns


def is_transcript_json_text(text: str) -> bool:
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped or stripped[0] not in "{[":
        return False
    try:
        return bool(parse_transcript_json(text))
    except (InputProblem, RecursionError, ValueError):
        return False


def is_transcript_json_bytes(raw: bytes) -> bool:
    if not raw or len(raw) > _MAX_JSON_BYTES:
        return False
    head = raw.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not head or head[0:1] not in (b"{", b"["):
        return False
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return is_transcript_json_text(text)


def is_transcript_json_path(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        if path.stat().st_size > _MAX_JSON_BYTES:
            return False
        return is_transcript_json_bytes(path.read_bytes())
    except OSError:
        return False


def parse_turns_from_text(text: str, suffix: str) -> list[dict]:
    ext = suffix.casefold()
    if ext == ".srt":
        return _parse_subtitle_turns(text, is_vtt=False)
    if ext == ".vtt":
        return _parse_subtitle_turns(text, is_vtt=True)
    if ext == ".json":
        return parse_transcript_json(text)
    raise InputProblem("不支持的结构化转录格式。")


def parse_turns(path: Path) -> list[dict]:
    """Preserve source line/paragraph coordinates, excluding labels from the spoken text."""
    ext = path.suffix.casefold()
    word = ext == ".docx"
    if ext in STRUCTURED_TRANSCRIPT_FORMATS:
        if ext == ".json":
            try:
                if path.stat().st_size > _MAX_JSON_BYTES:
                    raise InputProblem("这份 JSON 文件体积过大（超过 16 MB），请拆分后再导入。")
            except OSError as exc:
                raise InputProblem("无法读取这份 JSON 文件，请检查文件是否存在。") from exc
        text, warnings = _read_text_with_fallback(path)
        if warnings:
            raise InputProblem("这份文字稿的编码无法准确识别，请另存为 UTF-8 后再校对。")
        return parse_turns_from_text(text, ext)
    if word:
        try:
            # Interview scope is the main body. Do not silently include private
            # Word comments, footnotes or metadata in an external review request.
            blocks = [item.text if isinstance(item, Paragraph) else _format_docx_table(item)
                      for item in _iter_docx_items(read_word(path))]
        except Exception as exc:
            raise InputProblem("无法打开 Word 文稿，请检查文件能否正常阅读。") from exc
        lines = ((idx, line) for idx, text in enumerate((b for b in blocks if b.strip()), 1)
                 for line in text.splitlines())
    else:
        text, warnings = _read_text_with_fallback(path)
        if warnings:
            raise InputProblem("这份文字稿的编码无法准确识别，请另存为 UTF-8 后再校对。")
        lines = enumerate(text.splitlines(), 1)

    turns: list[dict] = []
    speaker = clock = end_clock = ""
    body = []
    first = last = 0

    def finish():
        nonlocal body, speaker, clock, end_clock, first
        if first:
            marker = "¶" if word else "L"
            location = f"{marker}{first}" + (f"-{marker}{last}" if first != last else "")
            turns.append({
                "id": f"S{len(turns) + 1:06d}", "speaker": speaker, "start": seconds(clock),
                "original": "\n".join(body), "clock": clock, "end_clock": end_clock, "location": location,
                "line_start": first, "line_end": last,
            })
        speaker = clock = end_clock = ""
        first = 0
        body = []

    lines = list(lines)
    short_cues = _short_cue_lines(lines)
    for i, (pos, line) in enumerate(lines):
        if not line.strip():
            if body:
                finish()
            continue
        parsed = short_cues.get(i) or _header(line)
        if parsed:
            finish()
            speaker, clock, end_clock, tail = parsed
            first = pos
            if tail:
                body.append(tail)
        else:
            if body and (word or not (speaker or clock)):
                finish()
            first = first or pos
            body.append(line)
        last = pos
    finish()
    if not any(t["original"].strip() for t in turns):
        raise InputProblem("没有读到访谈正文，请选择含有转录文字的文件。")
    return turns


def mark_times(segments: list[dict], overrides: dict) -> None:
    """A next speaker's start is a playback boundary, not a measured end."""
    previous = None
    for seg in segments:
        custom = overrides.get(seg["id"])
        if custom:
            seg["start"] = custom["start"]
        seg["calibrated"] = bool(custom and (custom.get("start") is not None or custom.get("end") is not None))
        start = seg["start"]
        seg["end"] = custom["end"] if custom else seconds(seg.get("end_clock", ""))
        seg["time_warning"] = ""
        if not custom and seg.get("end_clock") and (
            seg["end"] is None or start is None or seg["end"] <= start
        ):
            seg["end"] = None
            seg["time_warning"] = "结束时间有误，请核对原音"
        if start is None:
            if seg.get("clock") and not custom:
                seg["time_warning"] = "时间码格式有误，请核对原音"
        elif previous is not None and previous >= start:
            seg["time_warning"] = "时间码重复或倒序，请核对原音"
        if start is not None:
            previous = start
    for idx, seg in enumerate(segments):
        seg["inferred_end"] = False
        if seg["start"] is None or seg["end"] is not None or seg["time_warning"]:
            continue
        if idx + 1 < len(segments):
            following = segments[idx + 1]
            if following["start"] is not None and not following["time_warning"]:
                seg["end"] = following["start"]
                seg["inferred_end"] = True


def estimate_missing_times(segments: list[dict], duration: float) -> dict[str, dict[str, float]]:
    """Estimate playback start/end for untimed turns by character weight between calibrated anchors."""
    if not segments or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
        return {}
    weights = [max(1, len(re.sub(r"\s+", "", str(seg.get("original") or "")))) for seg in segments]
    anchors: list[tuple[int, float, dict]] = []
    last_time = -1.0
    for idx, seg in enumerate(segments):
        start = seg.get("start")
        if (
            start is None
            or seg.get("time_warning")
            or not isinstance(start, (int, float))
            or not math.isfinite(start)
            or start < 0
            or start > duration
        ):
            continue
        if start < last_time:
            continue
        anchors.append((idx, float(start), seg))
        last_time = float(start)

    boundaries: list[tuple[int, float, dict | None]] = [(-1, 0.0, None), *anchors, (len(segments), float(duration), None)]
    estimated: dict[str, dict[str, float]] = {}
    for (prev_idx, prev_start, prev_seg), (next_idx, next_start, _) in zip(boundaries, boundaries[1:]):
        gap_indices = [k for k in range(prev_idx + 1, next_idx) if segments[k].get("start") is None]
        if not gap_indices:
            continue
        span_end = max(prev_start, next_start)
        use_explicit_end = (
            prev_seg is not None
            and prev_seg.get("end") is not None
            and not prev_seg.get("inferred_end")
            and isinstance(prev_seg.get("end"), (int, float))
            and prev_start <= float(prev_seg["end"]) <= span_end
        )
        if use_explicit_end:
            span_start = float(prev_seg["end"])
            elapsed = 0
            total_weight = sum(weights[k] for k in gap_indices)
        elif prev_seg is not None:
            span_start = prev_start
            elapsed = weights[prev_idx]
            total_weight = elapsed + sum(weights[k] for k in gap_indices)
        else:
            span_start = 0.0
            elapsed = 0
            total_weight = sum(weights[k] for k in gap_indices)
        span = max(0.0, span_end - span_start)
        for k in gap_indices:
            est_start = round(span_start + span * (elapsed / total_weight), 1)
            elapsed += weights[k]
            est_end = round(span_start + span * (elapsed / total_weight), 1)
            estimated[segments[k]["id"]] = {"start": est_start, "end": max(est_start, est_end)}
    return estimated
