"""Read-only provenance checks shared by Studio, export and the evidence MCP."""

from __future__ import annotations

import re
from pathlib import Path

from paper_rag import scan_pages
from paper_rag.evidence_store import check, fingerprint, string
from paper_rag.feedback import InputProblem
from paper_rag.indexer import compute_file_sha256, source_stamp
from paper_rag.materials import KINDS
from paper_rag.parsers import get_pdf_page_count, is_indexable_file, parse_document
from paper_rag.platform_utils import check_unlinked
from paper_rag.reading import _page_bodies
from paper_rag.review_text import STRUCTURED_TRANSCRIPT_FORMATS, TRANSCRIPT_FORMATS, mark_times, parse_turns, time_label
from paper_rag.studio_db import is_policy_path, normalize_relative_path
from paper_rag.web_snapshot import read_snapshot

CHANGED = "来源或版本已变化。请重开原件核对，旧摘录仍保留。"
WITHDRAWN = "忠实校对稿已撤回或更新。请对照原始转录和当前确认稿。"
UNVERIFIED = "影印页尚未核实或核验已变化。请对照原图并重新关联该句。"
AMBIGUOUS = "无法唯一定位这一处原句。请在来源中重新选择。"
LABELS = dict(
    text="原文",
    pdf="电子 PDF",
    original="原始转录",
    confirmed="忠实校对稿",
    snapshot="网页快照",
    scan="识别稿",
)


def relative(value):
    check(
        isinstance(value, str)
        and value
        and value == normalize_relative_path(value)
        and ":" not in value
        and not Path(value).is_absolute()
        and not any(p.startswith(".") for p in value.split("/")),
        "请选择项目内的原件。",
    )
    return value


def canonical(rel):
    return rel.rsplit(".", 2)[0] + ".pdf" if rel.lower().endswith((".ocr.md", ".oxr.md")) else rel


def structured_as_document(kb, rel, kind):
    """An explicit non-interview classification allows body lookup, never review access."""
    return (
        kb == "primary" and kind != "interview" and (kind in KINDS or kind == "fieldnotes")
        and Path(rel).suffix.lower() in STRUCTURED_TRANSCRIPT_FORMATS
    )


def structured_body(path):
    """Keep the visible utterances and their boundaries, not the enclosing vendor payload."""
    return [
        dict(text=turn["original"], location=turn["location"], segment_id=turn["id"])
        for turn in parse_turns(path)
    ]


def locator(unit, text, start, stop):
    """Return a precise source line range for a sub-selection of a multi-line block."""
    if not unit.get("line"):
        return unit["location"]
    first = unit["line"] + text.count("\n", 0, start)
    last = first + text.count("\n", start, max(start, stop - 1))
    return f"L{first}" + (f"–L{last}" if first != last else "")


class Source:
    """One immutable read within one request. No cross-request text cache."""

    def __init__(self, engine, review, project, kb, rel, edition="", version=""):
        self.engine, self.kb, self.rel = engine, kb, relative(rel)
        cfg = engine.config
        check(kb in ("primary", "theory") and (kb == "theory" or project), CHANGED)
        self.project = project if kb == "primary" else ""
        root = cfg.theory_dir if kb == "theory" else cfg.resolve_primary_projects().get(project)
        check(root and root.is_dir(), CHANGED)
        self.root = root.resolve()
        self.path = path = check_unlinked(self.root / self.rel, self.root)
        check(is_indexable_file(path), "原件不可用。请检查文件位置和挂载目录。")
        self.files = {path: source_stamp(path.stat())}
        self.base = canonical(self.rel)
        self.suffix = ""
        self.ann = engine.studio_store.get_annotation(kb, self.base, self.project)
        self.draft_basis = self._role()
        self.title = self.ann.get("title") or Path(self.base).stem
        kind = self.ann.get("material_kind")
        self.units = []
        self.pages = {}
        self.review_version = ""
        self.digest = compute_file_sha256(path)
        self.scan = None
        self.captured = ""
        self.url = ""
        other = ""
        ext = path.suffix.lower()
        self.structured_original = edition == "text" and structured_as_document(kb, rel, kind)
        self.edition = "text"
        if ext == ".pdf":
            self.edition = "pdf"
            self.total = get_pdf_page_count(path)
        elif self.rel.lower().endswith(".snapshot.md"):
            page = check_unlinked(path.with_suffix(".html"), self.root)
            self.files[page] = source_stamp(page.stat())
            read_snapshot(path, self.root)
            self.edition = "snapshot"
            self._blocks()
        elif self.base != rel:
            self.edition = "scan"
            self.suffix = rel[len(self.base) - 4 :]
            pdf = check_unlinked(self.root / self.base, self.root)
            self.files[pdf] = source_stamp(pdf.stat())
            other = compute_file_sha256(pdf)
            self.scan = engine.get_store(kb).indexed_source(str(path))
            self._blocks()
        elif self.structured_original:
            self.units = structured_body(path)
        elif kb == "primary" and (
            edition in ("confirmed", "original")
            or (not edition and (kind == "interview" or ext in STRUCTURED_TRANSCRIPT_FORMATS))
        ):
            check(
                ext in TRANSCRIPT_FORMATS
                and not is_policy_path(rel)
                and kind in (None, "", "interview"),
                CHANGED,
            )
            self.edition = "confirmed" if edition == "confirmed" else "original"
            if self.edition == "confirmed":
                pub = review.published(project, rel)
                check(pub and pub["version"] == version, WITHDRAWN)
                self.review_version = version
                turns = pub["segments"]
            else:
                turns = parse_turns(path)
                mark_times(turns, {})
            for i, seg in enumerate(turns):
                clock = "" if seg.get("time_warning") else time_label(seg["start"])
                timing = (
                    (" · 段起 " + clock + ("（手工校时）" if seg.get("calibrated") else "")) if clock else ""
                )
                confirmed = self.edition == "confirmed"
                self.units.append(
                    dict(
                        text=seg["corrected" if confirmed else "original"],
                        speaker=seg.get("corrected_speaker" if confirmed else "speaker", ""),
                        original=seg["original"],
                        original_speaker=seg["speaker"],
                        segment_id=seg["id"],
                        location=f"第 {i + 1} 发言段 · {seg['location']}{timing}",
                    )
                )
        else:
            self._blocks()
        if self.edition != "pdf":
            self.total = len(self.units)
        check(self.total, "没有找到可以选择的正文。请先检查原件或识别全文。")
        check(not edition or self.edition == edition, CHANGED)
        self.rev = fingerprint([self.digest, other, self.review_version])
        self.nature = (
            "受访者陈述"
            if self.edition in ("original", "confirmed")
            else "政策依据"
            if kind == "policy" or is_policy_path(rel)
            else "待分"
        )
        self.assert_current()

    def _role(self):
        if self.kb != "primary":
            return ""
        from paper_rag.source_roles import current
        return current(self.engine.studio_store, self.project, self.rel)

    def assert_current(self):
        check(self._role() == self.draft_basis, CHANGED)
        for path, stamp in self.files.items():
            check(source_stamp(check_unlinked(path, self.root).stat()) == stamp, CHANGED)

    def _blocks(self):
        # Managed exchange copies keep a single Unicode coordinate system,
        # including CRLF, multiple paragraphs, combining marks and whitespace.
        if self.edition=="text" and self.rel.endswith(".refi.txt"):
            text=self.path.read_bytes().decode("utf-8")
            self.units.append(dict(text=text,line=1,location="L1",exchange_hash=fingerprint(text)))
            return
        body = self.edition != "snapshot"
        for b in parse_document(self.path).blocks:
            if not body:
                match = re.search(r"采集时间：([^\n]+)", b.text)
                if match:
                    self.captured = match[1][:40]
                link = re.search(r"原始网址：([^\n]+)", b.text)
                if link:
                    self.url = link[1][:2048]
                if b.text.strip() == "## 网页正文":
                    body = True
                continue
            if self.edition == "scan" and re.match(r"^## \[.*(?:PDF|原文页码) p\.", b.text):
                continue
            location = b.page_label or (f"第 {b.para_start} 段" if b.para_start else f"L{b.line_start}")
            self.units.append(
                dict(text=b.text, line=b.line_start, last=b.line_end, page=b.page_start, location=location)
            )

    def unit(self, i):
        check(type(i) is int and 0 <= i < self.total, AMBIGUOUS)
        if self.edition == "pdf":
            if i not in self.pages:
                (text,) = _page_bodies(self.path, i + 1, i + 1)
                self.pages[i] = dict(text=text, location=f"PDF 第 {i + 1} 页", page=i + 1)
            return self.pages[i]
        return self.units[i]

    def locate(self, body):
        if "unit" in body:
            return body["unit"]
        if self.edition == "pdf":
            return max(0, int(body.get("page") or 1) - 1)
        if body.get("segment_id"):
            return next(
                (i for i, u in enumerate(self.units) if u.get("segment_id") == body["segment_id"]), -1
            )
        needle = body.get("hint", "")
        string(needle, 16000)
        if needle:
            matches = [i for i, u in enumerate(self.units) if needle in u["text"]]
            if len(matches) == 1:
                return matches[0]
            if matches:
                # Do not transfer a highlight to the first of several identical matches.
                return None
        return 0

    def selection(self, i, start, stop):
        block = self.unit(i)
        text = block["text"]
        check(
            type(start) is int
            and type(stop) is int
            and 0 <= start < stop <= len(text)
            and stop - start <= 16000
            and text[start:stop].strip(),
            "请选择同一段内的连续原句，最多 16000 字。",
        )
        location = locator(block, text, start, stop)
        if self.captured:
            location += " · 采集于 " + self.captured
        if self.edition == "scan" and block.get("page"):
            location = block["location"] + " · " + location
        sel = dict(
            v=1,
            unit=i,
            start=start,
            stop=stop,
            prefix=text[max(0, start - 32) : start],
            after=text[stop : stop + 32],
            suffix=self.suffix,
            location=location,
            page=block.get("page"),
            segment_id=block.get("segment_id", ""),
            review_version=self.review_version,
            block_hash=block["exchange_hash"] if "exchange_hash" in block else fingerprint(text),
        )
        return dict(
            kb=self.kb,
            relative_path=self.base,
            edition=self.edition,
            source_rev=self.rev,
            anchor_key=fingerprint([self.suffix, i, start, stop]),
            selector=sel,
            exact=text[start:stop],
            title=self.title,
        )

    def proof(self, selected):
        """Bind the *same occurrence* of the quote, never a matching phrase on another page."""
        rec = self.scan
        if not rec or rec["file_hash"] != self.digest or rec["project"] != self.project:
            return None, None
        store = self.engine.get_store(self.kb)
        sel, quote = selected["selector"], selected["exact"]
        unit = self.unit(sel["unit"])
        line = unit["line"] + unit["text"].count("\n", 0, sel["start"])
        with store._lock:
            rows = store._conn.execute(
                """SELECT * FROM chunks WHERE doc_id=? AND line_start<=?
                         AND line_end>=? AND instr(content,?)>0 ORDER BY chunk_index""",
                (rec["doc_id"], line, line, quote),
            ).fetchall()
        target = None
        for row in rows:
            ch = dict(row)
            if not ch.get("page_start") or ch["content"].find(quote) != ch["content"].rfind(quote):
                continue
            # Map the selected quote back through the original lines, even for split paragraphs.
            first, last = ch["line_start"], ch["line_end"]
            region = "\n".join(self.lines[first - 1 : last])
            offset = sum(len(s) + 1 for s in self.lines[first - 1 : unit["line"] - 1]) + sel["start"]
            if first > unit["line"]:
                offset = sel["start"] - sum(len(s) + 1 for s in self.lines[unit["line"] - 1 : first - 1])
            if offset < 0 or region[offset : offset + len(quote)] != quote:
                continue
            if region.find(quote) != region.rfind(quote) and (
                region.find(ch["content"]) < 0
                or region.find(ch["content"]) != region.rfind(ch["content"])
                or region.index(ch["content"]) + ch["content"].index(quote) != offset
            ):
                continue
            target = dict(
                kb=self.kb,
                project=self.project,
                relative_path=self.rel,
                doc_id=rec["doc_id"],
                chunk_id=ch["chunk_id"],
                chunk_index=ch["chunk_index"],
                scan_pdf=self.base,
                phrase=quote,
                location=ch["location"],
            )
            for record in scan_pages.verified(
                self.engine, self.kb, self.project, self.rel, rec["doc_id"], ch
            ):
                if record["quote"] == quote:
                    return record, target
        return None, target

    @property
    def lines(self):
        if not hasattr(self, "_lines"):
            from paper_rag.parsers import _read_text_with_fallback

            self._lines = _read_text_with_fallback(self.path)[0].splitlines()
        return self._lines

    def resolve(self, item, *, context=False, batch=False):
        check(item["source_rev"] == self.rev, CHANGED)
        sel = item["selector"]
        i, start, end = sel["unit"], sel["start"], sel["stop"]
        current = self.selection(i, start, end)
        new = current["selector"]
        check(
            item["exact"] == current["exact"]
            and item["anchor_key"] == current["anchor_key"]
            and all(sel.get(k) == value for k, value in new.items()),
            AMBIGUOUS,
        )
        result = dict(
            valid=True, reason="", location=new["location"], page=new["page"], label=LABELS[self.edition]
        )
        if self.project and (self.structured_original or self.edition == "original" and (
                self.ann.get("material_kind") == "interview" or
                any(u.get("speaker") or "段起" in u["location"] for u in self.units))):
            # A manually selected transcript can legitimately support a
            # paraphrase without becoming an authenticated direct quotation.
            result["original_only"] = True
        if self.draft_basis:
            from paper_rag.source_roles import LABELS as ROLE_LABELS
            result["draft_basis"] = self.draft_basis
            result["label"] += " · " + ROLE_LABELS[self.draft_basis] + "，请另核原始证据"
        if self.edition == "scan":
            proof, target = self.proof(current)
            result.update(scan_hit=target, available_proof=proof)
            if not proof or proof["token"] != sel.get("proof"):
                result.update(valid=False, reason=UNVERIFIED)
            else:
                result.update(location=proof["label"], page=proof["page"])
        if context:
            unit = self.unit(i)
            before = self.unit(i - 1)["text"][-900:] + "\n\n" if i else ""
            after = "\n\n" + self.unit(i + 1)["text"][:900] if i + 1 < self.total else ""
            result.update(
                snapshot_url=self.url,
                before=before + unit["text"][max(0, start - 1200) : start],
                after=unit["text"][end : end + 1200] + after,
                speaker=unit.get("speaker"),
                original=unit.get("original"),
                original_speaker=unit.get("original_speaker"),
                corrected=unit["text"] if self.edition == "confirmed" else None,
            )
        if not batch:
            self.assert_current()
        return result


class Resolver:
    def __init__(self, engine, review, project):
        self.engine, self.review, self.project = engine, review, project
        self.sources = {}

    def read(self, kb, rel, edition="", version=""):
        key = (kb, rel, edition, version)
        if key not in self.sources:
            self.sources[key] = Source(self.engine, self.review, self.project, *key)
        return self.sources[key]

    def resolve(self, item, context=False, *, batch=False):
        try:
            sel = item["selector"]
            rel = item["relative_path"]
            if sel["suffix"]:
                rel = rel[:-4] + sel["suffix"]
            return self.read(item["kb"], rel, item["edition"], sel["review_version"]).resolve(
                item, context=context, batch=batch
            )
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, IndexError) as exc:
            return dict(valid=False, reason=str(exc) if isinstance(exc, InputProblem) else CHANGED)

    def verify(self):
        for source in self.sources.values():
            source.assert_current()
