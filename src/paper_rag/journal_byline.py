"""Identify the title and ordered byline of a Chinese journal article.

Reassemble the printed *rows* before looking at names. In particular, a PDF
text object can contain an affiliation superscript and part of the next name.
The basename and document properties can corroborate a row but never supply
missing authors. No PDF access, network or persistent state here.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from statistics import median
import unicodedata

from .pdf_layout import Line

_HAN = r"[㐀-鿿]"
_TEMPLATE = re.compile(
    r"(?:中英文|中文|英文|文章|文档|论文|稿件|本文|期刊|正文|输入|请输入)*"
    r"(?:无标题(?:文档)?|未命名(?:文档)?|标题|题名|篇名|题目|作者(?:姓名|名|名称)?|姓名|佚名|匿名|未知|"
    r"期刊名(?:称)?|刊名|单位名称|模板|新建(?:文档|文本文件)|文档|无|待填写|待定|不详)|"
    r"(?:your|enter|insert|type|article|paper|document|journal|manuscript|sample|the)*"
    r"(?:titles?|authors?(?:name|sname)?|name|untitled|document|template|anonymous|"
    r"titleof(?:the)?(?:article|paper)|unknown|default|administrator|admin|user|"
    r"none|null|na|notitle|newdocument)(?:here)?|"
    r"(?:readerex(?:dis)?|cnki|microsoftword|wps(?:office)?|adobeacrobat)(?:document|文档)?"
)
_TITLE = re.compile(r"^(?:中文)?(?:标题|题名|题目|篇名|文章标题|论文题目)[:：]")
_AUTHOR = re.compile(r"^(?:本文)?作者(?:姓名)?[:：]")
_ABSTRACT = re.compile(r"^[\[［【(（]?(?:内容)?(?:摘要|提要|关键词|关键字|主题词|中图分类|文献标识)")
_JOURNAL = re.compile(
    r"^(?:网络首发时间|收稿日期|提要[:：])|第\d+期|文献标识码|期刊网络首发|"
    r"中图分类号|文章编号|网络首发日期|[Dd][Oo][Ii][:：]?10[.．]"
)
_OTHER = re.compile(
    r"^(?:.{0,35}(?:博士|硕士|学士)(?:研究生|专业)?学位论文$|毕业(?:设计|论文)|"
    r"指导(?:教师|老师)[:：]|ISBN|图书在版编目|.{1,16}出版社$|.{2,8}(?:主编|编著|著|译)$)"
)
_NOT_TITLE = re.compile(
    r"^(?:第\d+[卷期]|\d{4}年(?:第\d+期|\d+月)|网络首发(?:时间|日期|地址)|"
    r".{0,40}期刊网络首发|收稿日期|作者简介|通[讯信]作者|指导教师|导师[:：]|"
    r"作者单位|基金项目|参考文献|引言$|目录$|.{1,22}学报(?:[（(].+[）)])?$|[一二三四五六七八九十]+、|(?:doi|https?)[:：])",
    re.I,
)
_CITE = re.compile(r"^(?:建议引用(?:格式)?|推荐引用(?:格式)?|引文格式|引用(?:本文(?:格式)?|格式|本刊格式)|本文引用(?:格式)?)[:：]")
_AFFILIATION = re.compile(
    r"大学|学院|研究[院所]|社科院|科学院|研究中心|学会|协会|研究室|党校|政府|"
    r"编辑部|出版社|工作站|公司|医院|单位|邮编|\d{6}"
)
_NOT_PERSON = re.compile(
    r"作者|导师|指导|通讯|通信|简介|简历|主编|编辑|教授|博士|硕士|项目|"
    r"地址|邮政|中心|\w+[省市县区]$|摘要|提要|文献|课题|基金|学报|学刊|"
    r"关键词|引言|前言|目录|导言|导论|提纲|问题|研究|论坛|栏目|专题|特稿"
)
_NOTES = "*＊∗※†‡★☆\uf02a" + "".join(map(chr, range(0x2460, 0x2474)))
_MARK = f"[{re.escape(_NOTES)}]+"
_SPACES = re.compile(r"\s+")
_INVISIBLE = re.compile("[\u200b-\u200f\ufeff\u00ad]")


def _compact(value: str) -> str:
    return _SPACES.sub("", _INVISIBLE.sub("", value))


def is_placeholder(value: str | None) -> bool:
    """Reject generic form labels and default PDF/word processor metadata."""
    text = unicodedata.normalize("NFKC", str(value or "")[:512]).casefold()
    # A PostScript spool filename can survive as the title of every scan.
    if re.fullmatch(r"[a-z0-9_-]{1,80}\.e?ps", text.strip()):
        return True
    key = re.sub(r"[\W_]+", "", text).strip("0123456789")
    return not key or bool(_TEMPLATE.fullmatch(key))


# Exact tokens only. Geographic characters within names are not addresses.
_REGIONS = frozenset((
    "北京 上海 天津 重庆 香港 澳门 河北 河南 山东 山西 江苏 浙江 安徽 江西 福建 湖北 湖南 "
    "广东 广西 海南 四川 贵州 云南 辽宁 吉林 黑龙江 陕西 甘肃 青海 西藏 宁夏 新疆 内蒙古 "
    "石家庄 郑州 济南 太原 南京 杭州 合肥 南昌 福州 武汉 长沙 广州 南宁 海口 成都 贵阳 "
    "昆明 沈阳 长春 哈尔滨 西安 兰州 西宁 拉萨 银川 乌鲁木齐 呼和浩特 深圳 厦门 青岛 大连"
).split())


def clean_pdf_author(value: str | None) -> str:
    """Screen weak PDF fallback values only, never user annotations.

    Dropping the whole suspect string avoids claiming that the remaining
    names are the complete byline. Do not re-tokenize foreign or group names.
    """
    original = str(value or "").strip()
    text = unicodedata.normalize("NFKC", original)
    if is_placeholder(text) or re.search(
        r"通[讯信]作|作者(?:简介|简历|单位)|邮编|邮政编码|指导教师|导师[:：]|"
        r"\d{6}|@|https?://|(?:corresponding author|university|institute of)\b",
        text, re.I,
    ):
        return ""
    tokens = [piece for piece in re.split(r"[,、;()\s]+", text) if piece]
    for token in tokens:
        if token in {"通讯", "通信", "作者", "作者简", "单位", "教授", "博士", "编辑部"}:
            return ""
        if len(tokens) > 1 and (
            token in _REGIONS or re.fullmatch(r"[㐀-鿿]{2,8}(?:市|省|自治区)", token)
        ):
            return ""
        if _AFFILIATION.search(token) and not (len(token) == 3 and token.endswith("学会")):
            return ""
    return original


def _parallel_fronts(lines, width, height):
    """Separate abstract headers in parallel columns indicate multiple articles."""
    labels = {}
    for line in lines:
        y = line.baseline or line.box[3]
        if not line.horizontal or y > height * 0.68:
            continue
        header = _ABSTRACT.match(_compact(line.text))
        if not header:
            continue
        kind = header[0].lstrip("[［【(（")
        for x, prev_y in labels.get(kind, ()):
            if abs(line.box[0] - x) > width * 0.21 and abs(y - prev_y) < 5 * line.size:
                return True
        labels.setdefault(kind, []).append((line.box[0], y))
    return False


@dataclass(frozen=True, slots=True)
class _Row:
    text: str
    size: float
    y: float

    @property
    def key(self):
        return _compact(self.text)


def _rows(lines: list[Line], height: float) -> list[_Row]:
    def baseline(line):
        return line.baseline or line.box[3]

    # A raised note can be a separate object. Use the larger em only for
    # smaller fragments, not to join adjacent body or subtitle rows.
    groups = []
    for line in sorted(lines, key=baseline):
        if not line.horizontal or not line.text.strip() or line.size <= 0:
            continue
        if not 0 < baseline(line) < 0.68 * height:
            continue
        if groups:
            last = groups[-1][0]
            em = max(last.size, line.size)
            tol = 0.57 if min(last.size, line.size) < em * 0.8 else 0.32
            if baseline(line) - baseline(last) <= em * tol:
                groups[-1].append(line)
                continue
        groups.append([line])

    result = []
    for group in groups:
        group.sort(key=lambda l: l.box[0])
        parts = []
        previous = None
        for line in group:
            if previous:
                # The native reader trims a trailing ideographic space from
                # the string but not its box. Recover it between whole names.
                width = previous.box[2] - previous.box[0]
                padded = (
                    re.fullmatch(rf"{_HAN}{{2,4}}", previous.text)
                    and re.fullmatch(rf"{_HAN}{{2,4}}", line.text)
                    and width > (len(previous.text) + 0.65) * previous.size
                )
                if padded or line.box[0] - previous.box[2] > 0.39 * line.size:
                    parts.append(" ")
            parts.append(line.text)
            previous = line
        text = _INVISIBLE.sub("", "".join(parts)).strip()
        if text and not re.fullmatch(_MARK, text):
            result.append(_Row(text, max(item.size for item in group), max(map(baseline, group))))
    return result


def _title_text(text: str) -> str:
    # Strip print notes, not legitimate title punctuation, date ranges or
    # Latin word boundaries. A printed three-em rule is a subtitle divider.
    text = _SPACES.sub(" ", text.strip()).rstrip(" " + _NOTES)
    text = re.sub(r"—{3,}", "——", text.replace("－", "-"))
    text = re.sub(r"(?<![A-Za-z0-9])\s+|\s+(?![A-Za-z0-9])", "", text)
    return re.sub(r"(?<!\d):|:(?!\d)", "：", text)


def _title_ok(text: str) -> bool:
    return bool(
        4 <= len(text) <= 180
        and len(re.findall(_HAN, text)) >= 3
        and not is_placeholder(text)
        and not _NOT_TITLE.match(text)
        and not _TITLE.match(text)
        and not _AUTHOR.match(text)
        and not _CITE.search(text)
        and not _ABSTRACT.match(text)
        and not re.search(
            r"。|//|^/|[\\@]|\.pdf$|\ufffd|[\x00-\x1f]|\d{6,}|"
            r"(?:简介|邮箱|电话|联系方式)[:：]|作者[:：]", text, re.I
        )
    )


def _names(text: str) -> str:
    """Parse an entire signature, never harvest names from a paragraph."""
    text = unicodedata.normalize("NFKC", text).strip(" □■●◆◇◎▲△")
    if not 2 <= len(text) <= 240 or text.endswith("等"):
        return ""
    text = re.sub(r"\((?:通[讯信]作者|第一作者|共同第一作者)\)", "", text)
    text = re.split(r"(?:通[讯信]作者|作者单位|联系地址)\s*[:：]", text)[0]
    text = re.sub(
        r"\(([^()]*)\)",
        lambda m: "、" if _AFFILIATION.search(m[1]) else m[0],
        text,
    )
    # Drop an unbracketed affiliation as a whole, including the city and
    # postcode. Never split an arbitrary paragraph at a six-digit number.
    fields = re.split(r"([,、;\s]+)", text)
    for j in range(2, len(fields), 2):
        if _AFFILIATION.search(fields[j]):
            if re.fullmatch(r"\d{6}", fields[j]) or (
                j > 2 and fields[j].startswith(fields[j-2]) and len(fields[j-2]) >= 2
            ):
                j -= 2
            text = "".join(fields[:j])
            break
    if _AFFILIATION.search(text):
        return ""
    text = re.sub(_MARK + r"|\d{1,2}", "、", text)
    text = re.sub(r"\s*·\s*", "·", text)
    names = []
    for chunk in re.split(r"[,、;]+", text):
        # Typeset two-character names often occupy three ems, e.g. a
        # surname, a full-width space and a given name. Keep singletons
        # together within separators, preserving the original order.
        pieces = chunk.split()
        i = 0
        while i < len(pieces):
            name = pieces[i]
            i += 1
            if len(name) == 1 and i < len(pieces):
                name += pieces[i]
                i += 1
            if i + 1 == len(pieces) and len(pieces[i]) == 1 and len(name) == 2:
                name += pieces[i]
                i += 1
            if (
                not re.fullmatch(rf"{_HAN}{{2,4}}|{_HAN}{{1,7}}·{_HAN}{{1,7}}", name)
                or _NOT_PERSON.search(name)
                or is_placeholder(name)
            ):
                return ""
            names.append(name)
    return clean_pdf_author("、".join(names))


# Used only for the ambiguous case where a single name has exactly the
# heading's font. Ordinary signatures can have any surname.
_COMMON_FAMILY = frozenset(
    "王李张刘陈杨黄赵吴周徐孙马朱胡郭何林高罗郑梁谢宋唐许韩冯邓曹彭曾肖田董潘袁"
    "蔡蒋余于杜叶程魏苏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱"
    "江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向常温萧颜易乔文葛傅"
)


def _same_size_author(rows, index, title, hint):
    row = rows[index]
    name = _names(row.text)
    if not name or title + _title_text(row.text) == hint:
        return False
    if not (2 <= len(name) <= 3 and name[0] in _COMMON_FAMILY):
        return False
    if title.endswith(("的", "与", "和", "及", "、", "：", "从", "到", "对", "为", "在", "——")):
        return False
    # Do not tear a short final title line away from its actual byline.
    return index + 1 == len(rows) or bool(_AFFILIATION.search(rows[index + 1].key))


def _heading(rows, body, hint):
    choices = []
    for i, row in enumerate(rows):
        title = _title_text(row.text)
        if not _title_ok(title) or title.startswith(("—", "–")):
            continue
        if row.size < 1.16 * body and title != hint:
            continue
        if title != hint and (_names(row.text).count("、") or _AFFILIATION.fullmatch(title)):
            continue
        # Resolve ties in favour of the earliest line of a wrapped title.
        choices.append((row.size, -i))
    if not choices:
        return
    size, neg = max(choices)
    i = -neg
    title = _title_text(rows[i].text)
    end = i
    for j in range(i + 1, min(len(rows), i + 5)):
        prev, row = rows[j - 1], rows[j]
        part = _title_text(row.text)
        # A long rule may be encoded as a mathematical minus. Restrict
        # normalization to a new subtitle line, never negative numbers.
        if row.size > body:
            part = re.sub(rf"^−+(?={_HAN})", "——", part)
        if row.y - prev.y > 2.25 * max(prev.size, row.size):
            break
        if not part or _NOT_TITLE.match(part) or _CITE.match(part):
            break
        if not part.startswith(("—", "–", "--")) and (
            title == hint or "、" in _names(row.text)
            or (abs(row.size - size) < 0.1 * size and _same_size_author(rows, j, title, hint))
        ):
            break
        # An unmarked subtitle may be set in a smaller display face.
        # Require a separate signature below and a clear gap to body size.
        if (0.72 * size <= row.size <= 0.9 * size and row.size >= 1.3 * body
                and prev.size >= 0.9 * size and len(part) >= 6 and _title_ok(part)
                and not _AFFILIATION.search(part) and not part.startswith(("—", "–", "-", "−"))
                and j + 1 < len(rows) and _names(rows[j + 1].text)
                and rows[j + 1].size < row.size and rows[j + 1].y - row.y <= 4 * row.size):
            if not title.endswith(("：", "？", "！", "?", "!", "——", "的", "和", "与", "、")):
                part = "：" + part
        elif not (
            (abs(row.size - size) < 0.1 * size and prev.size >= 0.9 * size)
            or part.startswith(("——", "—", "–", "--"))
            or (title.endswith(("：", ":")) and row.size > body)
            or title + part == hint
        ):
            break
        if not _title_ok(title + part) or _AUTHOR.match(row.key) or _ABSTRACT.match(row.key):
            break
        title += part
        end = j
    return i, end, title


def _signature(rows, start, end, suffix):
    parts = []
    for i in range(end + 1, min(len(rows), end + 9)):
        row = rows[i]
        if row.y - rows[i - 1].y > 5 * rows[i - 1].size:
            break
        if _AUTHOR.match(row.key) or _ABSTRACT.match(row.key):
            break
        names = _names(row.text)
        if not names or (parts and abs(row.size - rows[i - 1].size) > 0.2 * row.size):
            break
        parts.append(names)
    if parts:
        return "、".join(parts)
    # A small row above the title can equally be a journal section name.
    # Require independent evidence of its first author before accepting it.
    if start:
        names = _names(rows[start - 1].text)
        if names and names.split("、")[0] == suffix:
            return names
    return ""


def _citation(rows, i):
    match = _CITE.search(rows[i].key)
    if not match:
        return
    value = rows[i].key[match.end():] + "".join(r.key for r in rows[i + 1:i + 4])
    parsed = re.match(r"([^．.]{2,100})[．.](.{4,180}?)[［\[]J(?:/OL)?[］\]]", value, re.I)
    if not parsed:
        return
    authors, title = parsed.groups()
    title = _title_text(title)
    # An abbreviated citation cannot establish the complete author list.
    if _title_ok(title):
        return title, "" if authors.endswith("等") else _names(authors)


def extract_byline(pages, filename: str, metadata: dict | None, *, imprint=False) -> dict:
    """Return page-backed fields and any disagreeing, independently printed values."""
    from .journal_issue import separate_side_imprint

    result = {"provenance": {}, "conflicts": {}}
    stem = re.sub(r"(?i)\.pdf$", "", re.split(r"[/\\]", filename or "")[-1])
    prefix, _, suffix = stem.rpartition("_")
    hint = _title_text(prefix or stem)
    if not _title_ok(hint):
        hint = _title_text(str((metadata or {}).get("title") or "")[:256])
    candidates = []

    for page_no, lines, width, height in sorted(pages, key=lambda page: page[0]):
        if page_no > 3 or not lines:
            continue
        if _parallel_fronts(lines, width, height):
            return result
        lines, _ = separate_side_imprint(lines, width, height)
        rows = _rows(lines, height)
        if not rows:
            continue
        stop = next((i for i, row in enumerate(rows) if _ABSTRACT.match(row.key)), len(rows))
        front = rows[:stop]
        if any(_OTHER.search(r.key) for r in front[:20]):
            return result
        cite_here = False
        for i, row in enumerate(rows):
            if row.key.startswith(("参考文献", "参考资料")):
                break
            cite = _citation(rows, i)
            if cite:
                cite_here = True
                candidates.append((2, *cite, page_no, "建议引用"))
        no_abstract = stop == len(rows) and not any(_JOURNAL.search(r.key) for r in rows) and not cite_here
        if no_abstract and not (imprint and page_no == 1):
            continue
        labels = {}
        for i, row in enumerate(front):
            for field, pattern in (("title", _TITLE), ("author", _AUTHOR)):
                match = pattern.match(row.key)
                if not match:
                    continue
                value = re.sub(r"^[^:：]*[:：]", "", row.text).strip()
                if not value and i + 1 < len(front):
                    value = front[i + 1].text
                if field == "author":
                    labels[field] = _names(value)
                elif _title_ok(_title_text(value)):
                    labels[field] = _title_text(value)
        if labels:
            candidates.append((3, labels.get("title"), labels.get("author"), page_no, "题录栏"))
        if labels.get("title") or (stop == len(rows) and page_no > 1):
            continue
        body = median(l.size for l in lines if l.horizontal and l.size > 0)
        heading = _heading(front, body, hint)
        if heading:
            start, end, title = heading
            author = "" if labels.get("author") else _signature(front, start, end, suffix)
            if no_abstract and (not author or (title != hint and author.split("、")[0] != suffix)):
                continue
            if author or stop < len(rows) or title == hint:
                candidates.append((4, title, author, page_no, "首页版面"))
        if heading and stop < len(rows):
            break

    for _, title, author, page_no, source in sorted(candidates, key=lambda c: -c[0]):
        if title and result.get("title") and title != result["title"]:
            # A different printed title may refer to another article.
            author = ""
        for field, value in (("title", title), ("author", author)):
            if not value:
                continue
            if field not in result:
                result[field] = value
                result["provenance"][field] = f"PDF 第{page_no}页{source}"
            elif result[field] != value:
                alts = result["conflicts"].setdefault(field, [])
                if value not in alts and len(alts) < 3:
                    alts.append(value)
    return result
