"""Offline import suggestions. Return counts and reasons, never speech or names."""
from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata
from pathlib import Path
from xml.etree import ElementTree

from paper_rag import source_roles
from paper_rag.feedback import InputProblem
from paper_rag.office_input import word_body
from paper_rag.parsers import decode_text_bytes
from paper_rag.review_text import (
    STRUCTURED_TRANSCRIPT_FORMATS,
    TRANSCRIPT_FORMATS,
    _header,
    parse_turns_from_text,
    seconds,
)
from paper_rag.studio_db import is_policy_path

# Only an explicit choice is stored. Existing untyped records retain their old behavior.
KINDS = ("interview", "fieldnote", "minutes", "report", "policy", "other")
_HINT = re.compile(r"访谈|采访|逐字稿|录音转写|转录稿|转写稿|对话实录|interview|transcript", re.I)
_SPEAKER = re.compile(r"^(?:说话人|发言人|讲话人|讲者|访谈员|访谈者|访谈人|被访者|被访谈人|受访者|采访者|"
                      r"采访人|研究者|调查员|提问|回答|问|答|主持人|speaker|interviewer|interviewee|[QA](?![a-z]))"
                      r"[a-z0-9_一二三四五六七八九十甲乙丙丁-]{0,8}$", re.I)
_QUESTION = re.compile(r"(?:问|提问|q)\d*")
_ANSWER = re.compile(r"(?:答|回答|a)\d*")
_FIELDS = re.compile(r"^(?:日期|时间|地点|姓名|单位|职务|人员|地址|主题|标题|目的|背景|记录|原因|结果|"
                     r"结论|内容|问题|备注|主持|摘要|关键词|作者|来源|编号|链接|电话|工作|要求|项目|计划|"
                     r"现状|做法|建议|对策|措施|目标|分析|影响|成效|意义|案例|小结|说明|甲方|乙方|丙方|"
                     r"第.{1,4}项|.*(?:时间|地点|记录|主题|日期|单位|人员|安排|意见|内容))$")
_ORAL = re.compile(r"嗯+|呃+|哎呀|那个那个|这个这个|我记得|我记不清|怎么说呢|就是说|哎不对|哈哈")
_MARKERS = {
    "fieldnote": ("田野笔记", "田野日志", "观察记录", "观察笔记", "田野日记", "调研日志", "参与式观察", "现场观察"),
    "minutes": ("会议纪要", "会议记录", "参会人员", "出席人员", "会议议程", "会议决定", "会议要求", "会议时间"),
    "report": ("工作总结", "工作汇报", "年度总结", "工作报告", "工作成效", "工作进展", "下一步工作", "述职报告"),
    "policy": ("关于印发", "实施办法", "实施细则", "管理办法", "人民政府令", "办公厅文件", "特此通知", "施行之日起"),
}
_LABELS = {"fieldnote":"田野笔记", "minutes":"会议纪要", "report":"报告与总结", "policy":"政策文件"}
# Titles and file names can identify a written genre. A mention in a speech
# turn or an interview-like file name is not sufficient to infer a genre.
_TITLES = {
    "fieldnote": _MARKERS["fieldnote"][:6] + ("调查日志", "走访笔记", "调研笔记"),
    "minutes": ("会议纪要", "会议记录", "座谈纪要", "座谈会纪要"),
    "report": ("案例分析报告", "案例分析", "案例研究报告", "调研报告", "调查报告", "分析报告", "研究报告",
               "评估报告", "考察报告", "工作总结", "工作汇报", "年度总结", "工作报告", "述职报告"),
}
_OUTLINE = re.compile(r"(?:访谈|采访)(?:提纲|方案|计划|问卷|指南|总结|纪要)|常见问题|政策问答")

_MAX_TEXT = 8 * 1024 * 1024
_SAMPLE = 300_000


def supported(name):
    return (Path(name).suffix.lower() in TRANSCRIPT_FORMATS
            and not name.lower().endswith((".snapshot.md", ".ocr.md", ".oxr.md")))


def _body(stream, name):
    if Path(name).suffix.lower() == ".docx":
        # Only the main body. Do not follow relationships, import comments or unpack to disk.
        root = ElementTree.fromstring(word_body(stream))
        blocks = []
        for para in root.iterfind(".//{*}p"):
            blocks.append("".join((el.text or "") if el.tag.endswith("}t") else "\n"
                                  for el in para.iter() if el.tag.endswith(("}t", "}br", "}cr"))))
        return "\n".join(blocks)
    raw = stream.read(_MAX_TEXT + 1)
    if len(raw) > _MAX_TEXT:
        raise ValueError
    text, warnings = decode_text_bytes(raw)
    if warnings or "\0" in text:
        raise ValueError
    return text


def _unclear(reason):
    return {"kind":"unknown", "reasons":[reason]}


def _classify_structured(text, ext):
    try:
        turns = parse_turns_from_text(text, ext)
    except InputProblem as exc:
        return _unclear(str(exc))
    speakers = {t["speaker"] for t in turns if t.get("speaker")}
    timed = sum(1 for t in turns if t.get("start") is not None)
    label = {".srt": "SRT 字幕", ".vtt": "VTT 字幕", ".json": "转写 JSON"}[ext]
    reasons = [f"检测到{label}结构，共 {len(turns)} 段发言"]
    if timed:
        reasons.append(f"含 {timed} 段时间码")
    if speakers:
        reasons.append(f"标注了 {len(speakers)} 位说话人")
    return {"kind": "interview", "reasons": reasons}


def _written_kind(headings, stem, sample):
    """Prefer a document title over incidental section markers in the body."""
    title = headings[0]
    first = _header(title)
    if first and (_SPEAKER.fullmatch(first[0].replace(" ", "")) or first[1]):
        title = ""
    if _OUTLINE.search(title) or _OUTLINE.search(stem):
        return _unclear("标题或文件名提示提纲、计划或纪要，请核实是否保留了逐句对话。")

    kinds = {}
    for source, label in ((stem, "文件名"), (title, "正文标题")):
        for kind, markers in _TITLES.items():
            marker = next((m for m in markers if m in source), None)
            if marker:
                kinds[kind] = f"{label}含「{marker}」"
    # A letterhead and document number can precede a policy title.
    if any(m in title for m in _MARKERS["policy"][:6]) or any(
            re.fullmatch(r"[^:。?!]{0,24}关于.{1,60}的(?:通知|决定|公告|意见|批复|通告)", line)
            or re.match(r"^(?:关于印发|.{1,32}人民政府令)", line)
            for line in headings):
        kinds["policy"] = "正文标题有政策文件的特征"
    if not kinds:
        for kind, markers in _MARKERS.items():
            if any(m in title for m in markers[:6]) or sum(m in sample for m in markers) >= 2:
                kinds[kind] = f"正文标题或多个栏目符合{_LABELS[kind]}的写法"
    if len(kinds) > 1:
        return _unclear("材料类型线索有冲突，请核对类型。")
    if kinds:
        kind, reason = kinds.popitem()
        return {"kind": kind, "reasons": [reason]}
    return None


def _dialogue(lines, name_hint, *, policy):
    """Count dialogue in the attributed turns, not punctuation anywhere in a report."""
    speakers, roles, clocks = [], [], []
    timed_speakers = timed_roles = 0
    questions = oral = marked_chars = role_chars = 0
    for i, line in enumerate(lines):
        label = _header(line[:160].replace("**", ""))
        if not label:
            continue
        who, stamp, _, speech = label
        who = re.sub(r"\s+", "", who).casefold()
        if _FIELDS.fullmatch(who):
            continue
        known = _SPEAKER.fullmatch(who)
        if who and not known and not re.fullmatch(r"[\u3400-\u9fff]{1,4}|[a-z]{1,12}", who):
            continue
        length = len(line)
        if not speech:
            # A label on its own line can introduce the next paragraph.
            if i + 1 == len(lines) or _header(lines[i + 1][:160].replace("**", "")):
                continue
            speech = lines[i + 1][:160]
            length += len(lines[i + 1])
        if stamp and (v := seconds(stamp)) is not None:
            clocks.append(v)
            timed_speakers += bool(who)
            timed_roles += bool(known)
        if who:
            speakers.append(who)
        if known:
            roles.append(who)
            role_chars += length
        questions += "?" in speech
        oral += bool(_ORAL.search(speech))
        marked_chars += length

    timed = len(clocks) >= 2 and all(a < b for a, b in zip(clocks, clocks[1:]))
    if timed and (
        timed_roles >= 2
        or (timed_speakers >= 2 and (questions or oral or name_hint))
        or (len(clocks) >= 3 and (oral >= 2 or name_hint))
    ):
        return [f"有 {len(clocks)} 个递增时间码，并有说话人或转写线索"]

    # A quote or a short Q&A embedded in prose doesn't make the document a transcript.
    # The policy folder confers verified status. Even brief conflicting
    # exchanges need manual review before recommending that destination.
    # In an explicit Q&A, unrelated colon labels must not increase its share.
    attributed_chars = role_chars if roles else marked_chars
    if not policy and (len(roles or speakers) * 2 < len(lines)
                       or attributed_chars * 2 < sum(map(len, lines))):
        return []
    asks = sum(bool(_QUESTION.fullmatch(s)) for s in roles)
    answers = sum(bool(_ANSWER.fullmatch(s)) for s in roles)
    if asks and answers:
        return [f"正文以问答为主，有 {asks} 处提问和 {answers} 处回答"]
    if len(set(roles)) >= 2 and len(roles) > asks + answers and (
            questions or oral or name_hint or
            any(s.startswith(("受访", "被访", "采访", "访谈", "interview")) for s in roles) or
            len(roles) >= 3 and any(re.search(r"[0-9甲乙丙丁]$", s) for s in roles)):
        return [f"正文有 {len(roles)} 处明确的发言角色标记"]
    # Short labels also occur in tables and outlines. Require a returning
    # speaker and corroboration from the dialogue itself.
    if roles or len(speakers) < 3 or not questions:
        return []
    returns = any(a == c and a != b for a, b, c in zip(speakers, speakers[1:], speakers[2:]))
    aliases = all(re.fullmatch(r"[甲乙丙丁]|[a-z]", s) for s in speakers)
    if returns and (oral or name_hint or aliases):
        return ["同一发言人多次与他人交替问答"]
    return []


def classify(text, filename=""):
    """Recommend a transcript only with direct evidence of transcription."""
    if not text.strip():
        return _unclear("没有读到正文，请检查文件。")
    ext = Path(filename).suffix.lower()
    if ext in STRUCTURED_TRANSCRIPT_FORMATS:
        return _classify_structured(text, ext)
    sample = unicodedata.normalize("NFKC", text[:_SAMPLE])
    stem = unicodedata.normalize("NFKC", Path(filename).stem)
    lines = [line.strip() for line in sample.splitlines() if line.strip()]
    if not lines:
        return _unclear("没有读到正文，请检查文件。")
    headings = [line.strip("#* ")[:100] for line in lines[:5]]
    written = _written_kind(headings, stem, sample)
    dialogue = _dialogue(lines, bool(_HINT.search(stem)), policy=bool(written and written["kind"] == "policy"))
    if written and written["kind"] != "unknown" and dialogue:
        result = _unclear("标题或栏目与连续对话的特征有冲突，请核对类型。")
    elif written:
        result = written
    elif dialogue:
        result = {"kind": "interview", "reasons": dialogue}
    else:
        result = _unclear("未发现足够的连续对话或明确的材料类型，请手动选择。")
    if len(text) > _SAMPLE:
        result["reasons"].append("依据开头 30 万字判断")
    return result


def ticket(key, project, filename, stream):
    """Bind preview to the bytes that the user selected. Nothing is retained server-side."""
    stream.seek(0)
    digest = hashlib.file_digest(stream, "sha256").digest()
    stream.seek(0)
    return hmac.digest(key, project.encode()+b"\0"+filename.encode()+b"\0"+digest, "sha256").hex()


def inspect_upload(key, project, name, stream):
    signature = ticket(key, project, name, stream)
    try:
        ext = Path(name).suffix.lower()
        if ext == ".json":
            raw = stream.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                raise ValueError
            text, warnings = decode_text_bytes(raw)
            if warnings or "\0" in text:
                raise ValueError
            info = classify(text, name)
        else:
            info = classify(_body(stream, name), name)
    except Exception:
        return {**_unclear("无法安全读取正文，可能是格式、编码或文件大小问题。请核实或跳过。"), "ticket": signature}
    if info["kind"] in ("unknown", "report", "other") and source_roles.basis(name, {}):
        info = dict(kind="other" if info["kind"] == "unknown" else info["kind"], suggest_output=True,
                    reasons=["文件名像作者文稿，建议归入阶段学术成果。请核对是否为外部资料。"])
    return {**info, "ticket":signature}


def validate_kind(kind, path):
    if kind not in KINDS:
        raise InputProblem("请为每份材料选择类型。")
    if is_policy_path(path) and kind == "interview":
        raise InputProblem("「政策与档案」是已核验的参考资料，请将访谈稿放在其他子库。")
    return kind
