"""Parse original turns for audit and playback, independently of retrieval chunks."""
from __future__ import annotations

import re
from pathlib import Path

from docx.text.paragraph import Paragraph

from paper_rag.feedback import InputProblem
from paper_rag.office_input import read_word
from paper_rag.parsers import _format_docx_table, _iter_docx_items, _read_text_with_fallback

TRANSCRIPT_FORMATS = {".docx", ".txt", ".md", ".markdown"}
_CLOCK = r"(?:\d{1,3}[:：])?\d{1,3}[:：]\d{1,2}(?:[.,]\d{1,3})?"
_TIME = re.compile(rf"(?<!\d)({_CLOCK})(?!\d|[:：]\d)")
_RANGE = re.compile(rf"^\s*(?:-->|[-~～—至])\s*({_CLOCK})(?!\d)")
_SPEAKER = r"(?:说话人|发言人|讲者|访谈员|受访者|采访者|研究者|调查员|记录员|主持人?|提问|回答|speaker|问|答|[QA])\s*[A-Za-z0-9_一二三四五六七八九十甲乙丙丁\-]{0,10}"
# A bare name is a label only when separated by punctuation or a clock.
_LABEL = r"(?:%s|[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_\-]{0,12})" % _SPEAKER
_WITHOUT = re.compile(rf"^({_LABEL})\s*[:：]\s*(.*)$", re.I)
_LABEL_ONLY = re.compile(rf"^{_SPEAKER}$", re.I)
_MARKUP = re.compile(r"^\s*(?:#{1,6}\s+)?(?:\*\*)?")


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


def parse_turns(path: Path) -> list[dict]:
    """Preserve source line/paragraph coordinates, excluding labels from the spoken text."""
    word = path.suffix.casefold() == ".docx"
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

    for pos, line in lines:
        if not line.strip():
            if body:
                finish()
            continue
        parsed = _header(line)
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
