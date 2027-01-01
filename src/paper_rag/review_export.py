"""Return independent reading copies and auditable history. No local saves."""
from __future__ import annotations

import io
import json
import re
from pathlib import Path

from docx import Document

from paper_rag.feedback import InputProblem
from paper_rag.review_text import time_label

# XML 1.0 Char production. Use a visible replacement only in the Word copy.
_INVALID_XML = re.compile(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_NAMES = {"corrected": "忠实校对稿", "readable": "易读整理稿", "history": "修改记录"}
_STATUS = {"pending": "待核对", "approved": "已接受", "rejected": "未采用", "unverified": "已阅，未核实"}
_TYPES = {"entity": "专名", "speaker": "发言人", "number": "数字与时间", "format": "格式",
          "fold": "折叠", "fact": "事实旁注", "listen": "建议回听", "text": "校正"}
_SOURCES = {"manual": "手动", "api": "外部模型", "agent": "智能助手",
            "rebase": "原件变更后重新定位", "local": "本地规则"}


def _history(items):
    for version, proposals in items:
        tag = "当前原稿" if version["active"] else "旧稿记录，原位置已失效"
        yield 2, f"{tag} · {version['created_at']}"
        yield 0, "版本 " + version["version"] + "\n原件 SHA-256 " + version["digest"]
        turns = {s["id"]: s for s in json.loads(version["segments_json"])}
        for proposal in proposals:
            sid = proposal["segment_id"]
            yield 3, (f"建议 {proposal['id']} · {turns[sid]['location']} · {sid} · "
                      f"{_TYPES[proposal['type']]} · {_NAMES[proposal['target']]}")
            yield 0, ("来源　" + _SOURCES.get(proposal["source"], proposal["source"])
                      + f"\n原文位置　{proposal['start'] + 1} 至 {proposal['end']} 字"
                      + "\n原句　" + turns[sid]["original"]
                      + "\n原文　" + (proposal["original"] or "未标注")
                      + "\n理由　" + (proposal["reason"] or "未提供")
                      + "\n依据　" + (proposal["evidence"] or "未提供"))
            for event in proposal["history"]:
                if event.get("action") == "edit":
                    yield 0, f"人工修正 · 同批共 {event['count']} 处 · 批次 {event['edit']}"
                    if event.get("prior"):
                        yield 0, "修正前类型　" + _TYPES[event["prior"]["type"]]
                elif event.get("action") == "undo_edit":
                    if proposal.get("withdrawn_edit"):
                        yield 0, f"{event['at']}　已撤销新增修正，仅保留修改历史"
                        continue
                    yield 0, "已撤销本次人工修正"
                elif event.get("action") == "decision_group":
                    label = {"format":"易读稿格式", "exact":"词表逐处核对", "conflict":"冲突裁决"}[event["kind"]]
                    yield 0, f"{label} · 共 {event['count']} 处 · 批次 {event['decision_group']}"
                    if rule := event.get("rule"):
                        layer = {"file":"本稿", "project":"项目", "global":"全局通用"}[rule["scope"]]
                        yield 0, f"{layer}词表 · {rule['alias']} → {rule['canonical']} · {rule['reason']}"
                elif event.get("action") == "undo_decision_group":
                    yield 0, "已撤销本批决定 · " + event["undo_group"]
                if event.get("displaced_by"):
                    yield 0, f"因采用建议 {event['displaced_by']} 而未采用此候选"
                if event.get("human_revision"):
                    yield 0, "人工另写，原候选　"+event["prior_suggestion"]
                status = _STATUS[event["status"]]
                if event["status"]=="approved" and proposal["type"]=="listen":
                    status="仅保留回听提示"
                yield 0, f"{event['at']}　{status}　{event['suggestion']}"
                if event.get("note"):
                    yield 0, "待查备注　" + event["note"]
                if event.get("evidence") and event["evidence"] != proposal["evidence"]:
                    yield 0, "当时依据　" + event["evidence"]
        for event in json.loads(version["progress_json"]).get("history", []):
            if event["action"] == "check":
                what = event["segment_id"] + (" 已检查" if event["checked"] else " 取消已检查")
            elif event["action"] == "time" and event.get("cleared"):
                what = f"{event['segment_id']} 清除校准，恢复原始时间码 {event['original'] or '无'}"
            elif event["action"] == "time":
                what = (f"{event['segment_id']} 调整时间码 {event['original']} → "
                        f"{time_label(event['start']) or '无'} {time_label(event['end'])}")
            elif event["action"] == "confirm":
                what = f"确认校对稿 {event['version']}　采用的建议编号 {event['approved']}"
            elif event["action"] == "rebase":
                what = "原件更改，旧版本停用"
            else:
                what = "撤回校对稿 " + event["version"]
            yield 0, f"{event['at']}　{what}"
            if event.get("summary"):
                old = event["summary"]
                yield 0, f"旧摘要　{old['model']} · {old['at']}\n{old['text']}"


def _paragraphs(path, target, doc, history):
    yield 1, Path(path).stem + " · " + _NAMES[target]
    if target == "history":
        yield from _history(history)
        return
    confirmed = doc["confirmed"] and not doc["dirty"]
    state = ("校对稿已确认　" + doc["published_id"]) if confirmed else "校对草稿，尚未确认当前版本"
    yield 0, state + "\n原件　" + Path(path).name + "\n原稿版本　" + doc["version"]
    if target == "readable":
        yield 0, "易读整理稿仅供阅读，引用时请核对原始转录与录音。"
    for turn in doc["segments"]:
        speaker = turn[target + "_speaker"]
        label = [speaker, time_label(turn["start"]), turn["location"]]
        yield 2, " · ".join(x for x in label if x)
        if target == "readable" and turn["folded"]:
            yield 0, "〔此段已折叠，可在工作台展开原文〕"
            continue
        yield 0, turn[target]
        for note in turn["annotations"]:
            yield 0, f"〔{_TYPES[note['type']]}〕" + "　".join(
                p for p in (note["suggestion"], note["reason"], note["evidence"]) if p
            )


def download(path, fmt, target, doc, history):
    if target not in _NAMES or fmt not in ("docx", "md"):
        raise InputProblem("请选择需要的文稿及导出格式。")
    name = f"{Path(path).stem}-{_NAMES[target]}.{fmt}"
    parts = _paragraphs(path, target, doc, history)
    if fmt == "md":
        def markdown(line):
            # The transcript is not trusted markup or a source of remote embeds.
            return re.sub(r"([\\<>!*#\x60_\[\]|])", r"\\\1", line)
        rendered = "\n\n".join(("#" * level + " " if level else "") + markdown(text)
                               for level, text in parts)
        return name, (rendered + "\n").encode()
    document = Document()
    for level, text in parts:
        text = _INVALID_XML.sub("�", text)
        if level:
            document.add_heading(text, level=level)
        else:
            document.add_paragraph(text)
    stream = io.BytesIO()
    document.save(stream)
    return name, stream.getvalue()
