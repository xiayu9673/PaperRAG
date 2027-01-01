"""Read issue imprints from Chinese journal PDFs, without opening the file.

Dates in publication history and years in bibliographies are not issue dates.
Only mastheads and labelled article identifiers supply publication coordinates.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
import re
import unicodedata

from .pdf_layout import Line

# Some journals print the name as outlines. Only identify the journal from a
# known identifier family. Suffixes vary by publisher and may be article IDs.
_DOI_VENUES = {
    "10.19744/j.cnki.11-1235/f": "管理世界",
    "10.19735/j.issn.1006-0863": "中国行政管理",
    "10.19934/j.cnki.shxyj": "社会学研究",
    "10.20074/j.cnki.11-3586/f": "中国农村观察",
    "10.20077/j.cnki.11-1262/f": "中国农村经济",
    "10.13246/j.cnki.iae": "农业经济问题",
    "10.13891/j.cnki.mer": "现代经济探讨",
    "10.16064/j.cnki.cn34-1003/g0": "江淮论坛",
    "10.3969/j.issn.1674-9391": "民族学刊",
}
_ISSN_VENUES = {
    "1001-862X": "江淮论坛",
    "1004-3926": "西南民族大学学报（人文社会科学版）",
    "1006-0863": "中国行政管理",
    "1009-2382": "现代经济探讨",
    "1674-9391": "民族学刊",
}
_NAMES = set(_DOI_VENUES.values()) | set(_ISSN_VENUES.values()) | {
    "政治学研究", "中国社会科学", "社会", "社会学评论", "社会发展研究", "公共管理学报",
    "公共行政评论", "管理案例研究与评论", "经济研究", "中国软科学", "旅游学刊", "治理研究",
}
_TITLES = "|".join(sorted(_NAMES, key=lambda name: (-len(name), name)))
_YEAR = r"(?:18|19|20|21)[0-9]{2}"
_ARTICLE = re.compile(
    rf"(?<![㐀-鿿])文章编号[]】〕)]?:?(?P<issn>[0-9]{{4}}-[0-9]{{3}}[0-9Xx])"
    rf"\((?P<year>{_YEAR})\)(?P<issue>[0-9]{{2}})-"
)
_HISTORY_LABEL = r"(?P<kind>网络首发|网络出版|在线首发|收稿|来稿)(?:日期|时间)?[]】〕)]?:?"
_SEPARATE_LABEL = re.compile(r"[\[【〔(]?" + _HISTORY_LABEL)
_SEPARATE_DATE = re.compile(
    rf"{_YEAR}[-./年][0-9]{{1,2}}[-./月][0-9]{{1,2}}日?(?:[0-9]{{1,2}}:[0-9]{{2}}(?::[0-9]{{2}})?)?"
)
_HISTORY = re.compile(
    rf"(?<![㐀-鿿]){_HISTORY_LABEL}"
    rf"({_YEAR})[-./年]([0-9]{{1,2}})[-./月]([0-9]{{1,2}})日?(?=\d{{1,2}}:|\D|$)"
)
_CITATION = re.compile(
    r"(?:建议引用|推荐引用|引用格式|引用本文|本文引用|引文格式)(?:格式)?:?"
    r"[^\[。\x00]{1,240}\[J\][.。]?([㐀-鿿]{2,16}(?:\([㐀-鿿]{2,10}版\))?),"
    rf"({_YEAR}),?([0-9]{{1,3}})?\(([0-9]{{1,2}})\):[0-9]{{1,5}}-"
    r"[0-9]{1,5}", re.I
)
_REFS = re.compile(r"^[\[【(]?(?:主要)?(?:参考文献|参考资料|references)(?:[:\[\]】)]|$)", re.I)
_ENTRY_NUMBER = re.compile(r"\[\d+(?:[-,、]\d+)*\]")
_ENTRY_TYPE = re.compile(r"\[(?:[JMDCNR]|EB)(?:/OL)?\]", re.I)
_REFERENCE_ROW = re.compile(r"参考文献|[。；;]|https?://|DOI[:.]", re.I)
# Match a whole header fragment, never a journal name embedded in a title,
# a reference entry or the first line of a paragraph.
_TITLE = re.compile(
    rf"(?P<name>{_TITLES}|[㐀-鿿]{{2,14}}学报(?:\([㐀-鿿]{{2,10}}版\))?)"
)
_SERIAL = re.compile(r"[㐀-鿿]{2,10}(?:研究|学刊|评论|通讯|观察|论坛|季刊|月刊)")
_TOTAL = re.compile(r"\(?总第?([0-9]{1,5})期\)?")
_CN = re.compile(
    rf"(?:(?P<year>{_YEAR})年(?:[0-9]{{1,2}}月)?)?"
    r"(?:第?(?P<volume>[0-9]{1,3})卷)?(?:第?(?P<issue>[0-9]{1,2})期)?"
)
_EN = re.compile(
    rf"(?:vol\.?([0-9]{{1,3}}),?)?no\.?([0-9]{{1,2}})(?:,?({_YEAR}))?", re.I
)
_NUMERIC = re.compile(rf"({_YEAR})(?:[.·/]([0-9]{{1,2}})|\(([0-9]{{1,2}})\))")
_BILINGUAL = re.compile(
    rf"(.{{2,26}}?),?({_YEAR}),vol\.?([0-9]{{1,3}}),?no\.?([0-9]{{1,2}})"
    r"(?:,([1-9][0-9]{0,4})[-\uf02d]([1-9][0-9]{0,4}))?", re.I,
)
_CITATION_LEAD = re.compile(r"^(?:见|详见|参见|另见|来源|引用|参考)|刊于|载于|发表于|摘自|转自|选自|刊登在")
_DASHES = str.maketrans(dict.fromkeys("‐‑‒–—−⁃﹣", "-"))


def _compact(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(_DASHES)
    return re.sub(r"[\s\u200b-\u200f\ufeff\xad]+", "", text)


def _rows(lines: list[Line]):
    """Recover physical rows, including separated year / issue / date labels."""
    def baseline(line):
        return line.baseline or line.box[3]

    row = []
    for line in sorted((line for line in lines if line.horizontal), key=baseline):
        if row and baseline(line) - baseline(row[0]) > 0.55 * min(row[0].size, line.size):
            yield sorted(row, key=lambda item: item.box[0])
            row = []
        row.append(line)
    if row:
        yield sorted(row, key=lambda item: item.box[0])


def _same_column(left, right):
    return not (left.column and right.column and left.column != right.column)


def _metadata_row(row, parts):
    # Only mastheads may span the entire page. Separate dates, article
    # identifiers and citation text at a gutter or a detected column change.
    text = [parts[0]]
    for left, right, part in zip(row, row[1:], parts[1:]):
        if (not _same_column(left, right)
                or right.box[0] - left.box[2] > 3 * max(left.size, right.size)):
            text.append("\x00")
        text.append(part)
    return "".join(text)


def _numbers(**fields):
    return {k: str(int(v)) for k, v in fields.items() if v and int(v)}


def _venue(name):
    return name.replace("(", "（").replace(")", "）")


def _side_titles(lines, width):
    """Read contiguous vertical Han glyphs near the left or right trim."""
    for left in (True, False):
        edge = [line for line in lines
                if (line.box[2] < width * 0.13 if left else line.box[0] > width * 0.87)
                and re.fullmatch(r"[㐀-鿿]", line.text)]
        run, prev = "", None
        for line in sorted(edge, key=lambda item: item.box[1]):
            if prev and (abs(line.box[0] - prev.box[0]) > line.size * 0.5
                         or line.box[1] - prev.box[1] > 2 * line.size):
                run = ""
            run = (run + line.text)[-18:]
            if run in _NAMES and len(run) >= 4:
                yield run
            prev = line


def separate_side_imprint(lines, width, height):
    """Separate a small stack of issue labels alongside an oversized article heading.

    A broken character map can affect just the numerals. Isolate the stack
    by geometry even then, without attempting to guess the unreadable values.
    """
    front = [l for l in lines if l.horizontal and l.size > 0 and l.box[1] < 0.26 * height]
    for left in (False, True):
        edge = [l for l in front if (l.box[2] <= 0.32 * width if left else l.box[0] >= 0.68 * width)]
        edge.sort(key=lambda l: l.box[1])
        for i, top in enumerate(edge[:24]):
            name = _compact(top.text)
            if not (_TITLE.fullmatch(name) or _SERIAL.fullmatch(name)):
                continue
            stack = edge[i:i + 4]
            if len(stack) < 3:
                break
            values = [_compact(l.text) for l in stack]
            if re.fullmatch(r"第.{1,3}卷", values[2]):
                stack, values = stack[:3], values[:3]
            # In a damaged font the digit slots can be punctuation, but a
            # Han phrase or another byline must never disappear with the stack.
            if not (re.fullmatch(r"第[^㐀-鿿]{1,3}卷", values[-1])
                    and re.fullmatch(r"[^㐀-鿿]{4}[·./][^㐀-鿿]{1,2}", values[1])
                    and (len(stack) == 3 or re.fullmatch(r"[^㐀-鿿]{1,16}", values[2]))):
                continue
            if not all(
                0.75 * top.size <= b.size <= 1.3 * top.size
                and abs(b.box[0] - top.box[0]) <= 2.5 * top.size
                and 0.6 * top.size <= b.box[1] - a.box[1] <= 2.2 * top.size
                for a, b in zip(stack, stack[1:])
            ):
                continue
            xmin, xmax = min(l.box[0] for l in stack), max(l.box[2] for l in stack)
            if not any(
                l.size >= 1.6 * top.size and l.box[3] > top.box[1] and l.box[1] < stack[-1].box[3]
                and (l.box[0] >= xmax if left else l.box[2] <= xmin)
                and len(re.findall(r"[㐀-鿿]", l.text)) >= 3
                for l in front
            ):
                continue
            fields = {"venue": _venue(name)}
            if match := _NUMERIC.fullmatch(values[1]):
                fields.update(_numbers(year=match[1], issue=match[2] or match[3]))
            if match := _CN.fullmatch(values[-1]):
                fields.update(_numbers(**match.groupdict()))
            return [l for l in lines if l not in stack], fields
    return lines, {}


_DIGITS = "零一二三四五六七八九"
_HAN_YEAR = re.compile(r"([二一][〇○零一二三四五六七八九]{3})(?=年)")
_ORDINAL = re.compile(r"(?<=第)([一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九])(?=[卷期])")


def _header_numerals(text):
    """Convert only unambiguous, explicitly labelled year/volume/issue numbers."""

    def ordinal(match):
        chars = match[1]
        if "十" not in chars:
            return str(_DIGITS.index(chars))
        a, b = chars.split("十")
        return str(10 * (_DIGITS.index(a) if a else 1) + (_DIGITS.index(b) if b else 0))

    def year(match):
        return "".join(str(_DIGITS.index(c)) if c in _DIGITS else "0" for c in match[1])

    return _ORDINAL.sub(ordinal, _HAN_YEAR.sub(year, text))


def _imprint(text: str) -> tuple[dict[str, str], bool]:
    """Return only masthead-shaped fragments. Decimal forms need context."""
    if len(text) > 58:
        return {}, False
    fields = {}
    text = _header_numerals(text.strip(",|"))
    # The book-title brackets can frame a masthead, or a reference. A
    # bracketed name must be accompanied by issue evidence in the margin.
    if match := re.match(r"《([㐀-鿿]{2,16}(?:\([㐀-鿿]{2,10}版\))?)》(?:\([双半季月年旬周]+刊\))?", text):
        fields["venue"] = match[1]
        text = text[match.end():]
    elif match := _TITLE.match(text):
        fields["venue"] = match["name"]
        text = text[match.end():]
    if "venue" in fields:
        fields["venue"] = _venue(fields["venue"])
        text = _header_numerals(text.strip(",|"))
        if text.startswith("·") and _NUMERIC.fullmatch(text[1:]):
            text = text[1:]
    if match := _TOTAL.search(text):
        fields.update(_numbers(total_issue=match[1]))
        text = (text[:match.start()] + text[match.end():]).strip(",|")
    if not text:
        return fields, False
    if match := _CN.fullmatch(text):
        fields.update(_numbers(**match.groupdict()))
    elif match := _EN.fullmatch(text):
        fields.update(_numbers(volume=match[1], issue=match[2], year=match[3]))
    elif match := _NUMERIC.fullmatch(text):
        fields.update(_numbers(year=match[1], issue=match[2] or match[3]))
        return fields, True
    else:
        return {}, False
    return fields, False


_FRONT = re.compile(r"^(?:[\[【（(]?(?:内容)?(?:摘要|提要|关键词|关键字)|Abstract\b|Key[\s-]*words?\b)", re.I)
_COVER = re.compile(
    r"(?:期刊)?网络首发(?:稿|日期|论文|版本|时间|声明|[:：]|$)|中国知网|录用定稿|网络出版平台|首发出版声明"
)
_BROKEN = re.compile(r"(?:总(?:第)?\d{0,5}|第\d{0,3}|\d{4}年(?:第?\d{1,3}卷)?第?\d{0,2})$")
_JOIN = re.compile(
    r"(?:第?[零〇一二三四五六七八九十]{1,3}[期卷]|第?\d{0,5}[期卷]?|\d{0,4}年|第|总第?|\d{1,3}卷第\d{0,2}期?)[)]?$"
)


def first_article_page(pages):
    """Advance over explicit cover sheets only. A blank scan is not a cover."""
    covers = 0
    for n, lines, *_ in pages[:3]:
        if n != covers + 1:
            break
        rows = [_compact(l.text) for l in lines if l.horizontal]
        if any(_FRONT.match(t) for t in rows):
            return n
        if (
            not any(_COVER.search(t) for t in rows[:60])
            or any(_REFS.match(t) for t in rows)
            or any(len(t) > 80 and "。" in t for t in rows)
        ):
            break
        covers += 1
    return 1


def _stacked_headers(lines, height):
    """Reconstruct short vertical stacks before treating the last part as a separate issue."""
    replacements = {}
    rows = list(_rows(lines))
    for i, row in enumerate(rows):
        for first in row:
            text = _compact(first.text)
            top = first.box[1] / height
            if (
                0.135 < top < 0.88
                or id(first) in replacements
                or not _BROKEN.search(text)
                or len(text) > 36
                or _ENTRY_NUMBER.search(text)
                or _REFERENCE_ROW.search(text)
            ):
                continue
            prior = first
            fragments = []
            for following in rows[i + 1 : i + 5]:
                matches = []
                for nxt in following:
                    em = max(nxt.size, prior.size, 1)
                    band = nxt.box[1] / height
                    if (
                        id(nxt) in replacements
                        or abs(nxt.box[0] - prior.box[0]) > 2.5 * em
                        or not _same_column(prior, nxt)
                        or nxt.box[1] - prior.box[3] > 1.8 * em
                        or (top <= 0.135 and band > 0.135)
                        or (top >= 0.88 and band < 0.88)
                    ):
                        continue
                    matches.append(nxt)
                if len(matches) != 1:
                    break
                nxt = matches[0]
                next_text = _compact(nxt.text)
                if not next_text or not _JOIN.fullmatch(next_text):
                    break
                text += next_text
                fragments.append(nxt)
                prior = nxt
                fields, _ = _imprint(text)
                if fields and ("issue" in fields or "total_issue" in fields or "volume" in fields):
                    replacements[id(first)] = text
                    for used in fragments:
                        replacements[id(used)] = ""
                    break
    return replacements


def extract_issue(
    pages: list[tuple[int, list[Line], float, float]], doi: str = ""
) -> dict:
    """Collect candidates and distinguish disagreements from missing fields."""
    votes = defaultdict(dict)
    doi = _compact(doi or "").lower()
    family = next((k for k in _DOI_VENUES if doi.startswith(k + ".")), None)
    doi_page = None

    def record(key, value, source, priority):
        if value:
            votes[key][value, source] = max(priority, votes[key].get((value, source), 0))

    opening = first_article_page(pages)
    in_references = False
    margins = []
    repeats = Counter()
    for number, lines, width, height in pages:
        if not height:
            continue
        page = f"PDF 第{number}页"
        bands = defaultdict(list)
        if number <= max(2, opening) and not in_references:
            lines, imprint = separate_side_imprint(lines, width, height)
            for key, value in imprint.items():
                record(key, value, page + "侧栏刊头", 4)
        for name in _side_titles(lines, width):
            record("venue", name, page + "侧栏", 4)
        stacked = _stacked_headers(lines, height)
        trusted_bands = set()
        citation_parts = []
        prior_label = None
        for row in _rows(lines):
            row = [line for line in row if stacked.get(id(line)) != ""]
            if not row:
                continue
            parts = [stacked.get(id(line), _compact(line.text)) for line in row]
            text = "".join(parts)
            if _REFS.match(text) or any(_REFS.match(part) for part in parts):
                in_references = True
                continue
            typed = _ENTRY_TYPE.search(text)
            if typed and _ENTRY_NUMBER.match(text):
                in_references = True
            entry = typed or _ENTRY_NUMBER.search(text)
            if number <= max(2, opening) and not in_references:
                text = _metadata_row(row, parts)
                citation_parts.append(text)
                if entry:
                    prior_label = None
                    continue
                # A cover sheet can print a label and its date on separate
                # rows. Do not search forward through prose for the next date.
                if prior_label and _SEPARATE_DATE.fullmatch(text):
                    previous, label = prior_label
                    gap = row[0].box[1] - previous.box[3]
                    em = max(previous.size, row[0].size)
                    if (_same_column(previous, row[0]) and gap <= 2.5 * em
                            and abs(previous.box[0] - row[0].box[0]) <= 4 * em):
                        text = label + text
                prior_label = (row[0], text) if _SEPARATE_LABEL.fullmatch(text) else None
                if family and family in text.lower() and doi_page is None:
                    doi_page = page
                if match := _ARTICLE.search(text):
                    source = page + "文章编号"
                    record("year", match["year"], source, 3)
                    record("issue", match["issue"].lstrip("0"), source, 3)
                    name = _ISSN_VENUES.get(match["issn"].upper())
                    record("venue", name, source + "的 ISSN 刊别候选", 2)
                for match in _HISTORY.finditer(text):
                    kind = match["kind"]
                    try:
                        value = date(int(match[2]), int(match[3]), int(match[4]))
                    except ValueError:
                        continue
                    key = "received_date" if kind in ("收稿", "来稿") else "online_date"
                    record(key, value.isoformat(), page + kind, 3)
            if number < opening:
                continue
            top = row[0].box[1] / height
            if 0.135 < top < 0.88:
                continue
            text = "".join(parts)
            if entry or _REFERENCE_ROW.search(text):
                continue
            label = "页眉" if top <= 0.135 else "页脚"
            band = bands[label]
            # A collection can print a serial number without a year. Do not
            # infer its year from the PDF creation date or a reference.
            for part in parts:
                if number == opening and label == "页眉" and not in_references:
                    match = _BILINGUAL.fullmatch(part)
                    if (match and not _CITATION_LEAD.search(match[1])
                            and (_TITLE.fullmatch(match[1]) or _SERIAL.fullmatch(match[1]))):
                        name, year, volume, issue, start, end = match.groups()
                        fields = _numbers(year=year, volume=volume, issue=issue)
                        if len(fields) == 3:
                            fields["venue"] = _venue(name)
                            if start and 0 <= int(end) - int(start) < 500:
                                fields["journal_page_range"] = f"{start}-{end}"
                            band.append((fields, False))
                serial = re.fullmatch(r"(.{4,12})第([1-9][0-9]{0,3})期", part)
                if serial and _SERIAL.fullmatch(serial[1]):
                    band.append((dict(venue=serial[1], issue=serial[2]), False))
                elif (_SERIAL.fullmatch(part) and re.search(r"第[0-9]+卷第[0-9]+期", text)
                      and label == "页眉"):
                    band.append((dict(venue=part), False))
            if not in_references:
                trusted_bands.add(label)
            # A row may contain an independent section heading or page number.
            # Try intact text first so 总 / 第 / n / 期 cannot become issue n.
            fields, decimal = _imprint(text)
            if fields:
                band.append((fields, decimal))
                if len(parts) > 1 and "venue" in fields and "issue" in fields:
                    trusted_bands.add(label)
            elif len(parts) > 1:
                for part in parts:
                    fields, decimal = _imprint(part)
                    if fields:
                        band.append((fields, decimal))
        for match in _CITATION.finditer("".join(citation_parts)):
            source = page + "文内引用格式"
            record("venue", _venue(match[1]), source, 3)
            for key, value in _numbers(year=match[2], volume=match[3], issue=match[4]).items():
                record(key, value, source, 3)
        has_header = "页眉" in trusted_bands and any(
            "venue" in fields for fields, _ in bands.get("页眉", ())
        )
        for label, fragments in bands.items():
            if not fragments:
                continue
            pairs = frozenset(pair for fields, _ in fragments for pair in fields.items())
            signature = label, pairs
            repeats[signature] += 1
            # A one-page paper can place the issue by itself below its
            # references. Check for an independent journal masthead above it.
            paired = label == "页脚" and has_header and {k for k, _ in pairs} == {"year", "issue"}
            margins.append((page, signature, fragments, paired or label in trusted_bands))

    for page, signature, fragments, trusted in margins:
        label, pairs = signature
        keys = {key for key, _ in pairs}
        # A reference may wrap directly into the margin, even on the next
        # page. Keep recurring imprints, paired mastheads and volume / total
        # numbers, but do not treat isolated citation tails as running heads.
        if not trusted and repeats[signature] < 2 and not (
            keys & {"total_issue", "volume"} or
            (len(fragments) > 1 and {"venue", "issue"} <= keys)
        ):
            continue
        for fields, decimal in fragments:
            if decimal and not (family or "venue" in keys or "total_issue" in keys
                                or (label == "页脚" and repeats[signature] >= 2)):
                continue
            if not ({"volume", "issue", "total_issue"} & keys):
                # A journal may put its name at the top, the issue at the
                # bottom. A bare year alone is not a publication date.
                if fields.get("venue") not in _NAMES:
                    continue
            if set(fields) in ({"volume"}, {"issue"}) and len(keys) == 1:
                continue
            for key, value in fields.items():
                basis = "重复年期候选" if decimal and not (family or "venue" in keys or "total_issue" in keys) else ""
                record(key, value, page + label + basis, 3 if decimal else 4)

    if family:
        record("venue", _DOI_VENUES[family], (doi_page or "PDF") + " DOI 刊别候选", 1)

    result = {"provenance": {}, "conflicts": {}}
    for key, evidence in votes.items():
        counts = Counter(value for value, _ in evidence)
        ranked = sorted(evidence, key=lambda pair: (evidence[pair], counts[pair[0]]), reverse=True)
        if len(counts) > 1:
            result["conflicts"][key] = list(dict.fromkeys(v for v, _ in ranked))[:3]
        else:
            value, source = ranked[0]
            result[key] = value
            result["provenance"][key] = source
    return result
