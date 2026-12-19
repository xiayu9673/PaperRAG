"""Academic document parsers for PDF, DOCX, Markdown, and plain text.

Preserves exact provenance (page numbers, line numbers, section headings) and
detects image-only scanned PDFs without mutating source files.
"""

from __future__ import annotations

import gc
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import pymupdf
from docx import Document as DocxDocument
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from paper_rag.office_input import read_word
from paper_rag.pdf_worker import pdf_task, run_pdf

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".md", ".markdown", ".txt", ".srt", ".vtt", ".json"}
SKIP_FILENAMES = {"_README.md", "README.md", ".DS_Store"}

# Heading detection heuristics for Chinese & English academic papers
HEADING_PATTERNS = [
    re.compile(r"^#{1,6}\s+(.+)$"),
    re.compile(r"^(第[一二三四五六七八九十百]+[章节部分篇]\s*.*)$"),
    re.compile(r"^([一二三四五六七八九十]+、\s*.{1,50})$"),
    re.compile(r"^(\d+(?:\.\d+){0,2}\.?\s+[^\d\s].{1,80})$"),
    re.compile(
        r"^((?:Abstract|Introduction|Literature Review|Theoretical Framework|"
        r"Methodology|Methods|Data|Findings|Results|Discussion|Conclusion|"
        r"Conclusions|References|Appendix|"
        r"摘要|引言|导论|问题提出|文献综述|理论框架|研究方法|研究设计|研究发现|讨论|结语|结论|参考文献)\b.*)$",
        re.IGNORECASE,
    ),
]


@dataclass
class ParsedBlock:
    text: str
    section: str = ""
    page_start: int | None = None
    page_end: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    para_start: int | None = None
    para_end: int | None = None
    page_label: str = ""


_JUNK_AUTHOR_EXACT = {
    "cnki",
    "wanfang",
    "vip",
    "cqvip",
    "ssreader",
    "chaoxing",
    "duxiu",
    "wps",
    "wps office",
    "microsoft",
    "microsoft word",
    "adobe",
    "acrobat",
    "readerex",
    "readerex_dis",
    "ttkn",
    "admin",
    "administrator",
    "user",
    "owner",
    "dell",
    "hp",
    "lenovo",
    "apple",
    "mac",
    "windows",
    "unknown",
    "anonymous",
    "author",
    "default",
    "pc",
    "cajviewer",
    "foxit",
    "pdffactory",
    "latex",
    "tex",
    "pandoc",
    "calibre",
    "pymupdf",
    "none",
    "null",
    "n/a",
    "na",
}

_JUNK_AUTHOR_PREFIXES = (
    "readerex",
    "cnki",
    "wps",
    "adobe",
    "microsoft",
    "desktop-",
    "laptop-",
    "win-",
)

_BYLINE_STOPWORDS = (
    "学报",
    "大学",
    "学院",
    "期刊",
    "研究",
    "视角",
    "视域",
    "机制",
    "摘要",
    "关键词",
    "基金",
    "网络",
    "论文",
    "社科",
    "社会科学",
    "哲学",
    "乡村",
    "治理",
    "发展",
    "理论",
    "逻辑",
    "路径",
    "分析",
    "调查",
    "变迁",
    "片区",
    "农业",
    "产业",
    "空间",
    "生产",
    "经营",
    "创新",
    "策略",
    "模式",
    "体系",
    "问题",
    "探索",
    "实践",
    "思考",
    "评述",
    "引言",
    "导论",
    "地理",
    "社会",
    "中国",
    "农村",
    "为例",
    "推进",
    "振兴",
    "首发",
    "出版",
    "收稿",
    "日期",
    "格式",
    "引用",
    "题目",
    "作者",
)


def is_junk_author(value: str | None) -> bool:
    """Return True if an extracted/PDF author string is an export placeholder or noise."""
    val = str(value or "").strip()
    if not val or len(val) > 120:
        return True
    if ":" in val or "：" in val:
        return True
    low = val.lower()
    if low in _JUNK_AUTHOR_EXACT:
        return True
    if any(low.startswith(pfx) for pfx in _JUNK_AUTHOR_PREFIXES):
        return True
    # Pure digits, whitespace, or punctuation
    if not re.search(r"[\u4e00-\u9fffA-Za-z]", val):
        return True
    if any(sw in val for sw in ("下载", "导出", "ReaderEx", "CAJ")):
        return True
    return False


def clean_author_metadata(value: str | None) -> str:
    """Return stripped author metadata, or empty string if it is a known placeholder."""
    val = str(value or "").strip()
    return "" if is_junk_author(val) else val


def _strip_derived_preamble(text: str) -> str:
    """Strip OXR/OCR header block so parser timestamps are not read as publication dates."""
    stripped = text.lstrip()
    if stripped.startswith(">") or (
        ("OXR 深度解析派生稿" in stripped[:300]) or ("本地离线 OCR 派生稿" in stripped[:300])
    ):
        if "OXR 深度解析派生稿" in stripped[:400] or "本地离线 OCR 派生稿" in stripped[:400]:
            sep_idx = stripped.find("\n---")
            if sep_idx != -1:
                after = stripped[sep_idx + 4 :]
                # Strip first page marker line too if immediately following
                return re.sub(r"^\s*##\s*\[[^\]]+\]\s*\n*", "", after)
    return stripped


def _normalize_cjk_authors(raw: str) -> str:
    """Clean superscripts and separators from an author line; normalize to '、'-joined names.

    Preserves multi-word English author names (e.g. 'Michael Lipsky') while still
    splitting whitespace-separated Chinese author lists (e.g. '朱云云 姚富坤').
    """
    cleaned = re.sub(r"[#\[\]()（）【】*†‡§]+", " ", raw)
    # Remove standalone superscript numbers like '1', '2,3'
    cleaned = re.sub(r"(?:(?<=[\u4e00-\u9fff\s,，、;；])|^)\d+(?:\s*,\s*\d+)*(?=$|[\s,，、;；])", " ", cleaned)
    cleaned = re.sub(r"\s+(?:and|&)\s+", "、", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace("，", "、").replace(",", "、").replace(";", "、").replace("；", "、")

    tokens: list[str] = []
    seen: set[str] = set()

    def _emit(cand: str) -> None:
        tok = cand.strip(" ·-")
        if tok.startswith("."):
            tok = tok.lstrip(".")
        tok = re.sub(r"\s+", " ", tok).strip()
        if not tok or is_junk_author(tok):
            return
        if any(sw in tok for sw in _BYLINE_STOPWORDS):
            return
        if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", tok):
            pass
        elif re.fullmatch(r"[A-Za-z][A-Za-z.'\s-]{1,59}", tok):
            pass
        else:
            return
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)

    for seg in cleaned.split("、"):
        seg = seg.strip(" ·-")
        if not seg:
            continue
        words = seg.split()
        latin_buf: list[str] = []
        for word in words:
            w_clean = word.strip(" ·-")
            if not w_clean:
                continue
            if re.fullmatch(r"[A-Za-z][A-Za-z.'-]*", w_clean):
                latin_buf.append(w_clean)
            else:
                if latin_buf:
                    _emit(" ".join(latin_buf))
                    latin_buf = []
                _emit(w_clean.strip(".．"))
        if latin_buf:
            _emit(" ".join(latin_buf))

    return "、".join(tokens)


def _extract_year_from_filename(filename: str) -> str:
    """Fallback extraction of publication year or year-range (e.g. '1990-2000') from filename."""
    stem = Path(filename).stem
    m_range = re.search(r"(?<!\d)((?:19|20)\d{2}\s*[-–—~]\s*(?:19|20)\d{2})(?!\d)", stem)
    if m_range:
        return re.sub(r"\s*[-–—~]\s*", "-", m_range.group(1))
    m_single = re.search(r"(?<![pP第\d])((?:19|20)\d{2})(?!\d)", stem)
    if m_single:
        return m_single.group(1)
    return ""


def extract_front_page_metadata(text: str, *, filename: str = "") -> dict[str, str]:
    """Heuristically extract academic publication year & authors from front-page text."""
    body = _strip_derived_preamble(text or "")
    front = body[:2800]
    lines = [ln.strip() for ln in front.splitlines()]

    # ---- Author extraction ----
    author = ""

    # 1. Explicit labeled author field (same line, or next line if not itself a label)
    m_lbl = re.search(
        r"(?:^|\n)\s*(?:作\s*者|Authors?)\s*[:：]\s*([^\n]{2,90})",
        front,
        re.IGNORECASE,
    )
    if not m_lbl:
        m_lbl = re.search(
            r"(?:^|\n)\s*(?:作\s*者|Authors?)\s*[:：][ \t]*\n[ \t]*([^\n]{2,90})",
            front,
            re.IGNORECASE,
        )
    if m_lbl:
        prefix_slice = front[max(0, m_lbl.start()) : m_lbl.start() + 12]
        val_raw = m_lbl.group(1).strip()
        if (
            "简介" not in prefix_slice
            and "单位" not in prefix_slice
            and not val_raw.endswith((":", "："))
        ):
            cand = _normalize_cjk_authors(val_raw)
            if cand:
                author = cand

    # 2. Monograph / book cover byline ('# 朱云云 姚富坤 著')
    if not author:
        m_mono = re.search(
            r"(?:^|\n)[#\s]*([\u4e00-\u9fff]{2,4}(?:[\s、，,]+[\u4e00-\u9fff]{2,4}){0,5})\s*(?:等\s*)?(?:编著|主编|著|译)\s*(?:$|\n)",
            front,
        )
        if m_mono:
            cand = _normalize_cjk_authors(m_mono.group(1))
            if cand:
                author = cand

    # 3. Journal byline immediately preceding affiliation line '(南京农业大学...)' or '(建德市审计局，浙江 杭州 311600)'
    if not author:
        aff_pat = re.compile(
            r"^[（(]\s*(?:1\s*[\.、．]?\s*)?(?:"
            r"[\u4e00-\u9fff]{2,35}(?:大学|学院|研究院|研究所|中心|党校|社科院|社会科学院|局|厅|委|办|政府|公司|集团|银行|医院|协会|学会|事务所|编辑部|报社|出版社)"
            r"|[^）)\n]{4,60}\d{6}\s*[）)]"
            r")"
        )
        for idx, ln in enumerate(lines[:50]):
            if not aff_pat.match(ln):
                continue
            byline_parts: list[str] = []
            for back in range(idx - 1, max(-1, idx - 7), -1):
                cand_ln = lines[back]
                if not cand_ln:
                    if byline_parts:
                        break
                    continue
                if len(cand_ln) > 35 or any(ch in cand_ln for ch in "。：:？?！!—《》"):
                    break
                if any(sw in cand_ln for sw in _BYLINE_STOPWORDS):
                    break
                stripped_ln = re.sub(r"[\d,，、\s\*†‡]+", "", cand_ln)
                if stripped_ln and not re.fullmatch(r"[\u4e00-\u9fff]{2,16}", stripped_ln):
                    break
                byline_parts.append(cand_ln)
            if byline_parts:
                joined = " ".join(reversed(byline_parts))
                cand = _normalize_cjk_authors(joined)
                if cand:
                    author = cand
                    break

    # 4. Citation / reference format line fallback on CNKI covers ('作者1，作者2．标题[J/OL]')
    if not author:
        m_cite = re.search(
            r"(?:^|\n)\s*([\u4e00-\u9fff]{2,4}(?:[，,、]\s*[\u4e00-\u9fff]{2,4}){1,4})\s*[，．.]\s*[^\n]{4,90}(?:\[J|［J)",
            front,
        )
        if m_cite:
            cand = _normalize_cjk_authors(m_cite.group(1))
            if cand:
                author = cand

    # 5. Chinese journal Author Bio line ('作者简介: 张三，女，...; 李四，男，...')
    if not author:
        m_bio = re.search(
            r"作者简介\s*[:：]\s*([^\n。]{2,220}(?:\n[^\n。]{0,120})?)",
            front,
        )
        if m_bio:
            bio_raw = re.sub(r"\s+", " ", m_bio.group(1))
            bio_names: list[str] = []
            for seg in re.split(r"[;；]", bio_raw):
                seg = seg.strip()
                m_name = re.match(r"^([\u4e00-\u9fff]{2,4})\s*[（(，,、]", seg)
                if m_name:
                    nm = m_name.group(1)
                    if not any(sw in nm for sw in _BYLINE_STOPWORDS) and nm not in bio_names:
                        bio_names.append(nm)
            if bio_names:
                author = "、".join(bio_names)

    author = clean_author_metadata(author)

    # ---- Year extraction ----
    year = ""

    # 1. Explicit publication / online-first date
    m_pub = re.search(
        r"(?:网络首发日期|发表日期|出版日期|刊出日期|出版时间|出版年月)\s*[:：]\s*\n?\s*((?:19|20)\d{2})",
        front,
    )
    if m_pub:
        year = m_pub.group(1)

    # 2. Standalone journal issue masthead date in top 25 lines
    if not year:
        for ln in [l for l in lines if l][:25]:
            if len(ln) > 42 or any(ch in ln for ch in "。！？；"):
                continue
            m_zh = re.search(r"((?:19|20)\d{2})\s*年\s*(?:\d{1,2}\s*月|第\s*\d+\s*期)", ln)
            if m_zh:
                year = m_zh.group(1)
                break
            m_en = re.search(
                r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z.]*[\s,，]+((?:19|20)\d{2})",
                ln,
                re.IGNORECASE,
            )
            if m_en:
                year = m_en.group(1)
                break

    # 3. Copyright / received date fallback
    if not year:
        m_fb = re.search(
            r"(?:©|Copyright|收稿日期)\s*[:：]?\s*\n?\s*((?:19|20)\d{2})",
            front,
            re.IGNORECASE,
        )
        if m_fb:
            year = m_fb.group(1)

    # 4. Filename year / year-range fallback
    if not year and filename:
        year = _extract_year_from_filename(filename)

    return {"year": year, "author": author}


@pdf_task
def _pdf_front(path: Path) -> tuple[str, list[str]] | None:
    author, parts = "", []
    try:
        with pymupdf.open(str(path)) as doc:
            if doc.needs_pass and not doc.authenticate(""):
                return None
            author = clean_author_metadata((doc.metadata or {}).get("author") or "")
            for idx in range(min(2, len(doc))):
                parts.append(doc[idx].get_text("text") or "")
    except Exception:
        pass  # Preserve any usable metadata from a partially readable document.
    return author, parts


def extract_file_front_metadata(path: Path) -> dict[str, str]:
    """Lightweight probe to extract front-page year & author from a file without full parse."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        front = _pdf_front(path)
        if front is None:
            return {"year": _extract_year_from_filename(path.name), "author": ""}
        pdf_author, front_parts = front
        front_text = "\n".join(front_parts).strip()
        if len(re.sub(r"\s+", "", front_text)) < 50:
            # Scanned PDF: also inspect sibling .oxr.md / .ocr.md if present
            for suffix in (".oxr.md", ".ocr.md"):
                sib = path.with_name(f"{path.stem}{suffix}")
                if sib.is_file():
                    try:
                        sib_text, _ = _read_text_with_fallback(sib)
                        front_text = f"{front_text}\n{sib_text[:4096]}".strip()
                        break
                    except Exception:
                        pass
        extracted = extract_front_page_metadata(front_text, filename=path.name)
        return {
            "year": extracted["year"],
            "author": extracted["author"] or pdf_author,
        }

    if ext in {".md", ".markdown", ".txt"}:
        try:
            content, _ = _read_text_with_fallback(path)
            return extract_front_page_metadata(content[:4096], filename=path.name)
        except Exception:
            return {"year": _extract_year_from_filename(path.name), "author": ""}

    if ext in {".srt", ".vtt", ".json"}:
        return {"year": _extract_year_from_filename(path.name), "author": ""}

    if ext == ".docx":
        try:
            doc = read_word(path)
            doc_author = clean_author_metadata(doc.core_properties.author or "")
            paras: list[str] = []
            for p in doc.paragraphs[:25]:
                if p.text.strip():
                    paras.append(p.text.strip())
            extracted = extract_front_page_metadata("\n".join(paras), filename=path.name)
            return {
                "year": extracted["year"],
                "author": extracted["author"] or doc_author,
            }
        except Exception:
            return {"year": _extract_year_from_filename(path.name), "author": ""}

    return {"year": "", "author": ""}


@dataclass
class ParsedDocument:
    source_path: Path
    title: str
    author: str = ""
    page_count: int = 0
    blocks: list[ParsedBlock] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    year: str = ""


@dataclass
class PdfBatchResult:
    source_path: Path
    batch_index: int
    total_batches: int
    page_start: int
    page_end: int
    page_count: int
    title: str
    author: str = ""
    blocks: list[ParsedBlock] = field(default_factory=list)
    scanned_pages: int = 0
    warnings: list[str] = field(default_factory=list)
    year: str = ""


def is_indexable_file(path: Path) -> bool:
    """Return True if path is a supported document and not a hidden/temp/readme file."""
    if path.is_symlink() or not path.is_file():
        return False
    name = path.name
    if name.startswith(".") or name.startswith("~$"):
        return False
    if name in SKIP_FILENAMES:
        return False
    ext = path.suffix.lower()
    if ext == ".json":
        from paper_rag.review_text import is_transcript_json_path
        return is_transcript_json_path(path)
    return ext in SUPPORTED_EXTENSIONS


def iter_indexable_files(root_dir: Path) -> Iterator[Path]:
    """Skip hidden directories and links before descending, including Windows junctions."""
    if not root_dir.exists():
        return
    files = []
    for folder, dirs, names in root_dir.walk():
        dirs[:] = [d for d in dirs if not d.startswith(".") and not (folder / d).is_junction()
                   and not (folder / d).is_symlink()]
        files.extend(folder / name for name in names if is_indexable_file(folder / name))
    yield from sorted(files)


def _pdf_reading_order(page: pymupdf.Page) -> str:
    """Order text in horizontal bands. Spanning headings separate two-column sections."""
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    blocks = page.get_text("dict", flags=flags, sort=True)["blocks"]
    # A single MuPDF block can contain both columns. Retain line and paragraph boundaries.
    lines = []
    for block_id, block in enumerate(blocks):
        for line in block.get("lines", []):
            text = "".join(span["text"] for span in line["spans"]).rstrip()
            if text.strip():
                x0, y0, x1, y1 = line["bbox"]
                lines.append((x0, y0, x1, y1, block_id, text))
    width = page.cropbox.width
    ordered = lines
    if len(lines) >= 4 and width > 0:
        # Accept a gutter only with repeated starts on both sides at overlapping heights.
        best, split = 0, None
        for fraction in (0.50, 0.48, 0.52, 0.46, 0.54, 0.44, 0.56):
            x = width * fraction
            left = [l for l in lines if l[2] <= x and l[0] < width * .32]
            right = [l for l in lines if x < l[0] < x + width * .15]
            if min(len(left), len(right)) < 2:
                continue
            overlap = min(max(l[3] for l in col) for col in (left, right)) - max(
                min(l[1] for l in col) for col in (left, right))
            if overlap <= 0 or max(l[2] for l in left) + width * .009 > min(l[0] for l in right):
                continue
            score = min(len(left), len(right))
            if score > best:
                best, split = score, x
        if split is not None:
            ordered = []
            band = []

            def flush_band():
                a = [l for l in band if l[2] <= split]
                b = [l for l in band if l[0] >= split]
                # Preserve row order for tables and ambiguous, non-overlapping runs.
                if (a and b and min(a[-1][3], b[-1][3]) > max(a[0][1], b[0][1])
                        and not any(l[0] > split + width * .20 for l in b)):
                    ordered.extend(a)
                    ordered.extend(b)
                else:
                    ordered.extend(band)
                band.clear()

            for line in sorted(lines, key=lambda l: (l[1], l[0])):
                if line[0] < split < line[2]:
                    flush_band()
                    ordered.append(line)
                else:
                    band.append(line)
            flush_band()
    parts = []
    previous = None
    for _, _, _, _, block_id, text in ordered:
        if previous is not None and block_id != previous:
            parts.append("")
        parts.append(text)
        previous = block_id
    return "\n".join(parts).strip()


def is_scan_page(page: pymupdf.Page, text: str) -> bool:
    """A full-page image can have page numbers or a watermark but no usable text layer."""
    if len(text) >= 160:
        return False
    images = page.get_image_info()
    if not images:
        return False
    if len(text) < 20:
        return True
    area = page.cropbox.get_area()
    coverage = max(pymupdf.Rect(i["bbox"]).get_area() for i in images) / max(1, area)
    watermark = re.search(
        r"水印|仅供|扫描全能王|中国知网|万方数据|维普资讯|downloaded (?:by|from)|watermark", text, re.I)
    return bool((watermark and coverage >= .15) or (coverage >= .60 and len(text.splitlines()) <= 3))


def _detect_heading(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or len(stripped) > 100:
        return None
    # Skip lines ending with sentence punctuation (unlikely to be headings)
    if stripped[-1] in "。！？；.!?;,，":
        return None
    for pat in HEADING_PATTERNS:
        m = pat.match(stripped)
        if m:
            heading = m.group(1).strip()
            return heading[:100]
    return None


@pdf_task
def get_pdf_page_count(path: Path) -> int:
    """Return total page count of a PDF without holding it open (0 if locked/encrypted)."""
    with pymupdf.open(str(path)) as doc:
        if doc.needs_pass and not doc.authenticate(""):
            return 0
        return len(doc)


def iter_pdf_page_batches(
    path: Path, batch_pages: int = 30
) -> Iterator[PdfBatchResult]:
    # Advancing (not constructing) a generator executes the native calls. Let
    # other requests run while the caller indexes each batch or stops early.
    batches = _pdf_batches(path, batch_pages)
    try:
        while (batch := run_pdf(next, batches, None)) is not None:
            yield batch
    finally:
        run_pdf(batches.close)


def _pdf_batches(path: Path, batch_pages: int) -> Iterator[PdfBatchResult]:
    """Parse a PDF in isolated page-range batches, releasing PyMuPDF C cache between batches."""
    batch_pages = max(1, int(batch_pages))
    with pymupdf.open(str(path)) as probe:
        if probe.needs_pass and not probe.authenticate(""):
            yield PdfBatchResult(
                source_path=path,
                batch_index=1,
                total_batches=1,
                page_start=0,
                page_end=0,
                page_count=0,
                title=path.stem,
                author="",
                blocks=[],
                scanned_pages=0,
                warnings=[
                    "PDF 文件已加密（需要密码保护），无法提取文本内容，请先解除密码后再同步。"
                ],
                year=_extract_year_from_filename(path.name),
            )
            return
        meta = probe.metadata or {}
        title = (meta.get("title") or "").strip() or path.stem
        author = clean_author_metadata(meta.get("author") or "")
        year = ""
        page_count = len(probe)
        front_parts: list[str] = []
        for idx in range(min(2, page_count)):
            try:
                front_parts.append(probe[idx].get_text("text") or "")
            except Exception:
                pass
        front_meta = extract_front_page_metadata("\n".join(front_parts), filename=path.name)
        if front_meta["author"]:
            author = front_meta["author"]
        year = front_meta["year"]

    if page_count == 0:
        yield PdfBatchResult(
            source_path=path,
            batch_index=1,
            total_batches=1,
            page_start=0,
            page_end=0,
            page_count=0,
            title=title,
            author=author,
            blocks=[],
            scanned_pages=0,
            warnings=["未能提取到可检索文本（可能为空白 PDF、纯扫描件或受加密保护）。"],
            year=year,
        )
        return

    total_batches = math.ceil(page_count / batch_pages)
    current_section = ""

    for b_idx in range(total_batches):
        start_idx = b_idx * batch_pages
        end_idx = min(page_count, start_idx + batch_pages)
        blocks: list[ParsedBlock] = []
        warnings: list[str] = []
        batch_scanned_pages = 0

        with pymupdf.open(str(path)) as doc:
            if doc.needs_pass:
                doc.authenticate("")
            for idx in range(start_idx, end_idx):
                page_num = idx + 1
                try:
                    page = doc[idx]
                    page_text = _pdf_reading_order(page)
                    if is_scan_page(page, page_text):
                        batch_scanned_pages += 1

                    if not page_text:
                        continue

                    # Update section heading if top lines of page contain a clear heading
                    for line in page_text.splitlines():
                        maybe_heading = _detect_heading(line)
                        if maybe_heading:
                            current_section = maybe_heading
                            break

                    blocks.append(
                        ParsedBlock(
                            text=page_text,
                            section=current_section,
                            page_start=page_num,
                            page_end=page_num,
                        )
                    )
                except Exception as exc:
                    warnings.append(f"第 {page_num} 页解析异常，已跳过。请查看原件。")

        try:
            pymupdf.TOOLS.store_shrink(100)
        except Exception:
            pass
        gc.collect()

        yield PdfBatchResult(
            source_path=path,
            batch_index=b_idx + 1,
            total_batches=total_batches,
            page_start=start_idx + 1,
            page_end=end_idx,
            page_count=page_count,
            title=title,
            author=author,
            blocks=blocks,
            scanned_pages=batch_scanned_pages,
            warnings=warnings,
            year=year,
        )


def _parse_pdf(
    path: Path, batch_pages: int = 30, long_pdf_threshold: int = 50
) -> ParsedDocument:
    page_count = get_pdf_page_count(path)
    effective_batch = (
        max(1, int(batch_pages))
        if page_count >= max(1, int(long_pdf_threshold))
        else max(1, page_count)
    )

    blocks: list[ParsedBlock] = []
    warnings: list[str] = []
    scanned_pages = 0
    title = path.stem
    author = ""
    year = ""

    for batch in iter_pdf_page_batches(path, batch_pages=effective_batch):
        title = batch.title
        author = batch.author
        year = batch.year
        blocks.extend(batch.blocks)
        scanned_pages += batch.scanned_pages
        warnings.extend(batch.warnings)

    if scanned_pages > 0:
        warnings.append(
            f"检测到 {scanned_pages}/{page_count} 页疑似扫描图片无文字层，建议 OCR 处理后再重新同步。"
        )
    if not blocks and not warnings:
        warnings.append("未能提取到可检索文本（可能为空白 PDF、纯扫描件或受加密保护）。")

    return ParsedDocument(
        source_path=path,
        title=title,
        author=author,
        page_count=page_count,
        blocks=blocks,
        warnings=warnings,
        year=year,
    )


def _iter_docx_items(doc: DocxDocument) -> Iterator[Paragraph | Table]:
    body = doc.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, doc)
        elif isinstance(child, CT_Tbl):
            yield Table(child, doc)


_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _format_docx_table(table: Table, _seen_tcs: set | None = None) -> str:
    """Format a DOCX table as Markdown, deduplicating merged cells and extracting nested tables."""
    seen_tcs = _seen_tcs if _seen_tcs is not None else set()
    output_lines: list[str] = []

    for row in table.rows:
        cells_text: list[str] = []
        nested_tables: list[Table] = []
        for cell in row.cells:
            tc = cell._tc
            if tc in seen_tcs:
                continue
            seen_tcs.add(tc)

            para_parts: list[str] = []
            for child in tc.iterchildren():
                if isinstance(child, CT_P):
                    p_txt = Paragraph(child, cell).text.strip()
                    if p_txt:
                        para_parts.append(p_txt.replace("\n", " "))
                elif isinstance(child, CT_Tbl):
                    nested_tables.append(Table(child, cell))
            cells_text.append(" ".join(para_parts))

        if any(cells_text):
            output_lines.append("| " + " | ".join(cells_text) + " |")
        for nested in nested_tables:
            nested_md = _format_docx_table(nested, _seen_tcs=seen_tcs)
            if nested_md:
                output_lines.append(nested_md)

    return "\n".join(output_lines)


def _extract_xml_paragraphs(elem: ET.Element) -> str:
    """Extract joined paragraph text from a WordprocessingML element safely."""
    paras: list[str] = []
    for p_el in elem.findall(f".//{_WORD_NS}p"):
        runs = [t_el.text for t_el in p_el.findall(f".//{_WORD_NS}t") if t_el.text]
        joined = "".join(runs).strip()
        if joined:
            paras.append(joined)
    return "\n".join(paras).strip()


def _extract_docx_notes_and_comments(doc: DocxDocument) -> list[tuple[str, str]]:
    """Safely extract footnotes, endnotes, and comments XML parts from a DOCX package."""
    extracted: list[tuple[str, str]] = []
    try:
        parts = list(doc.part.package.parts)
    except Exception:
        return extracted

    part_order = [
        ("footnotes.xml", "footnote", "脚注"),
        ("endnotes.xml", "endnote", "尾注"),
        ("comments.xml", "comment", "批注"),
    ]
    for suffix, tag_name, section_label in part_order:
        for part in parts:
            pname = str(getattr(part, "partname", "") or "").lower()
            if not pname.endswith(f"/{suffix}") and pname != suffix:
                continue
            try:
                blob = part.blob
                if not blob:
                    continue
                root = ET.fromstring(blob)
            except Exception:
                continue

            for item_el in root.findall(f"{_WORD_NS}{tag_name}"):
                note_type = (item_el.attrib.get(f"{_WORD_NS}type") or "").strip().lower()
                if note_type in {"separator", "continuationseparator", "continuationnotice"}:
                    continue
                note_id = (item_el.attrib.get(f"{_WORD_NS}id") or "").strip()
                if tag_name in {"footnote", "endnote"} and note_id in {"-1", "0"}:
                    continue
                body_text = _extract_xml_paragraphs(item_el)
                if not body_text:
                    continue
                if tag_name == "comment":
                    author = (item_el.attrib.get(f"{_WORD_NS}author") or "").strip()
                    prefix = f"[批注 {author}]" if author else (f"[批注 #{note_id}]" if note_id else "[批注]")
                else:
                    prefix = f"[{section_label} #{note_id}]" if note_id else f"[{section_label}]"
                extracted.append((section_label, f"{prefix} {body_text}"))
    return extracted


def _parse_docx(path: Path) -> ParsedDocument:
    doc = read_word(path)
    props = doc.core_properties
    title = (props.title or "").strip() or path.stem
    author = clean_author_metadata(props.author or "")

    blocks: list[ParsedBlock] = []
    warnings: list[str] = []
    current_section = ""
    para_idx = 0

    for item in _iter_docx_items(doc):
        if isinstance(item, Paragraph):
            text = item.text.strip()
            if not text:
                continue
            para_idx += 1
            style_name = (item.style.name if item.style else "") or ""
            if "heading" in style_name.lower() or "标题" in style_name:
                current_section = text[:100]
            else:
                maybe_heading = _detect_heading(text)
                if maybe_heading and len(text) <= 60:
                    current_section = maybe_heading
            blocks.append(
                ParsedBlock(
                    text=text,
                    section=current_section,
                    para_start=para_idx,
                    para_end=para_idx,
                )
            )
        elif isinstance(item, Table):
            table_md = _format_docx_table(item)
            if not table_md:
                continue
            para_idx += 1
            blocks.append(
                ParsedBlock(
                    text=table_md,
                    section=current_section,
                    para_start=para_idx,
                    para_end=para_idx,
                )
            )

    for note_section, note_text in _extract_docx_notes_and_comments(doc):
        para_idx += 1
        blocks.append(
            ParsedBlock(
                text=note_text,
                section=note_section,
                para_start=para_idx,
                para_end=para_idx,
            )
        )

    if not blocks:
        warnings.append("DOCX 文档中未提取到正文或表格内容。")

    front_meta = extract_front_page_metadata(
        "\n".join(b.text for b in blocks[:25]), filename=path.name
    )
    return ParsedDocument(
        source_path=path,
        title=title,
        author=front_meta["author"] or author,
        page_count=0,
        blocks=blocks,
        warnings=warnings,
        year=front_meta["year"],
    )


def _read_text_with_fallback(path: Path) -> tuple[str, list[str]]:
    return decode_text_bytes(path.read_bytes())


def decode_text_bytes(raw_bytes: bytes) -> tuple[str, list[str]]:
    warnings: list[str] = []
    encodings: list[str] = []
    if raw_bytes.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        encodings.append("utf-32")
    elif raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings.append("utf-16")
    encodings.extend(["utf-8-sig", "utf-8", "gb18030"])

    for encoding in encodings:
        try:
            return raw_bytes.decode(encoding), warnings
        except UnicodeDecodeError:
            continue
    warnings.append("文件编码非标准 UTF-8/GB18030，已使用容错模式读取。")
    return raw_bytes.decode("utf-8", errors="replace"), warnings


_MD_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")


def _match_fence_open(line: str) -> tuple[str, int] | None:
    m = _MD_FENCE_OPEN_RE.match(line)
    if not m:
        return None
    marker, info = m.group(1), m.group(2)
    ch = marker[0]
    # CommonMark: backtick fence info string cannot contain backticks (avoids ```inline```)
    if ch == "`" and "`" in info:
        return None
    return ch, len(marker)


def _is_fence_close(line: str, fence_char: str, fence_len: int) -> bool:
    stripped = line.strip()
    return bool(stripped) and len(stripped) >= fence_len and set(stripped) == {fence_char}


_DERIVED_PAGE = re.compile(
    r"## \[(?:原书页码 p\.(\d{1,8})(?:-(\d{1,8}))? \| PDF |原文页码 )"
    r"p\.(\d{1,8})(?:-(\d{1,8}))?\]"
)


def _mark_derived_pages(blocks: list[ParsedBlock]) -> int:
    """Carry the OCR page across internal headings and preserve the original line range."""
    label, start, end, highest = "", None, None, 0
    for block in blocks:
        marker = _DERIVED_PAGE.fullmatch(block.text.strip())
        if marker and block.section == block.text.strip()[3:]:
            p, q, a, b = marker.groups()
            first, last = int(a), int(b or a)
            start, end, label = None, None, ""
            if 0 < first <= last and (not p or (int(p) > 0 and int(q or p) - int(p) == last - first)):
                start, end = first, last
                highest = max(highest, last)
                label = block.section[1:-1].replace("原文页码 ", "PDF ")
                if start != end:
                    label += "（批次范围）"
        block.page_start, block.page_end, block.page_label = start, end, label
    return highest


def needs_derived_page_index(path: Path, prev: dict) -> bool:
    """On next sync re-index only old derived files that contain page markers."""
    if not path.name.lower().endswith((".ocr.md", ".oxr.md")) or prev.get("page_count"):
        return False
    try:
        with path.open(encoding="utf-8-sig", errors="replace") as f:
            return any(_DERIVED_PAGE.fullmatch(line.strip()) for line in f.read(8192).splitlines())
    except OSError:
        return False


def _parse_text(path: Path) -> ParsedDocument:
    """Parse Markdown or TXT preserving exact line numbers and verbatim text."""
    content, warnings = _read_text_with_fallback(path)
    lines = content.splitlines()
    is_markdown = path.suffix.lower() in {".md", ".markdown"}

    title = path.stem
    if is_markdown:
        in_title_fence = False
        t_fence_char = ""
        t_fence_len = 0
        for line in lines[:15]:
            if in_title_fence:
                if _is_fence_close(line, t_fence_char, t_fence_len):
                    in_title_fence = False
                continue
            opened = _match_fence_open(line)
            if opened is not None:
                in_title_fence = True
                t_fence_char, t_fence_len = opened
                continue
            stripped = line.strip()
            if stripped.startswith("# "):
                title = stripped[2:].strip() or title
                break

    blocks: list[ParsedBlock] = []
    current_section = ""
    buf_lines: list[str] = []
    buf_start_line: int | None = None
    in_fence = False
    fence_char = ""
    fence_len = 0

    def flush(end_line: int) -> None:
        nonlocal buf_lines, buf_start_line
        if buf_lines and buf_start_line is not None:
            block_text = "\n".join(buf_lines)
            if block_text.strip():
                blocks.append(
                    ParsedBlock(
                        text=block_text,
                        section=current_section,
                        line_start=buf_start_line,
                        line_end=end_line,
                    )
                )
        buf_lines = []
        buf_start_line = None

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if is_markdown:
            if in_fence:
                if buf_start_line is None:
                    buf_start_line = idx
                buf_lines.append(line)
                if _is_fence_close(line, fence_char, fence_len):
                    in_fence = False
                continue

            opened = _match_fence_open(line)
            if opened is not None:
                in_fence = True
                fence_char, fence_len = opened
                if buf_start_line is None:
                    buf_start_line = idx
                buf_lines.append(line)
                continue

        if not stripped:
            flush(idx - 1)
            continue

        # Markdown heading starts a fresh logical block (never applied to plain .txt or fenced code)
        if is_markdown and re.match(r"^#{1,6}(?:\s|$)", stripped):
            flush(idx - 1)
            heading = stripped.lstrip("#").strip()
            if heading:
                current_section = heading[:100]
            blocks.append(
                ParsedBlock(
                    text=line,
                    section=current_section,
                    line_start=idx,
                    line_end=idx,
                )
            )
            continue

        if buf_start_line is None:
            buf_start_line = idx
        buf_lines.append(line)

    if buf_lines:
        flush(len(lines))

    if not blocks:
        warnings.append("文本文件为空或仅包含空白字符。")

    front_meta = extract_front_page_metadata(content[:4096], filename=path.name)
    pages = _mark_derived_pages(blocks) if path.name.lower().endswith((".ocr.md", ".oxr.md")) else 0
    return ParsedDocument(
        source_path=path,
        title=title,
        author=front_meta["author"],
        page_count=pages,
        blocks=blocks,
        warnings=warnings,
        year=front_meta["year"],
    )


def _parse_transcript_document(path: Path) -> ParsedDocument:
    """Parse structured transcript formats (.srt, .vtt, vendor .json) into searchable blocks."""
    from paper_rag.review_text import parse_turns

    turns = parse_turns(path)
    blocks: list[ParsedBlock] = []
    for idx, turn in enumerate(turns, start=1):
        prefix_parts: list[str] = []
        if turn.get("clock"):
            prefix_parts.append(f"[{turn['clock']}]")
        if turn.get("speaker"):
            prefix_parts.append(f"{turn['speaker']}：")
        prefix = " ".join(prefix_parts)
        text = f"{prefix} {turn['original']}".strip() if prefix and not prefix.endswith("：") else f"{prefix}{turn['original']}".strip()
        blocks.append(
            ParsedBlock(
                text=text,
                section="",
                para_start=idx,
                para_end=idx,
            )
        )
    return ParsedDocument(
        source_path=path,
        title=path.stem,
        author="",
        page_count=0,
        blocks=blocks,
        warnings=[],
        year=_extract_year_from_filename(path.name),
    )


def parse_document(
    path: Path, batch_pages: int = 30, long_pdf_threshold: int = 50
) -> ParsedDocument:
    """Dispatch document parser by extension."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return _parse_pdf(
            path, batch_pages=batch_pages, long_pdf_threshold=long_pdf_threshold
        )
    if ext == ".docx":
        return _parse_docx(path)
    if ext in {".md", ".markdown", ".txt"}:
        return _parse_text(path)
    if ext in {".srt", ".vtt", ".json"}:
        return _parse_transcript_document(path)
    raise ValueError(f"Unsupported file format: {path}")
