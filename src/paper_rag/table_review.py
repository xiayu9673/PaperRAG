"""On-demand PDF cell candidates, bound to one reviewed page range. No writes."""

from __future__ import annotations

from collections import Counter
from datetime import date as calendar_date
from decimal import Decimal, localcontext
import re
import unicodedata

from paper_rag.evidence_store import check, fingerprint
from paper_rag.table_layout import _DATE as _PERIOD, _TABLE_NO

# Scale only like dimensions. Do not infer denominators from similar spelling.
_UNITS = {
    "元": ("元", 1),
    "万元": ("元", 10000),
    "亿元": ("元", 100000000),
    "千克": ("千克", 1),
    "克": ("千克", Decimal("0.001")),
    "公斤": ("千克", 1),
    "吨": ("千克", 1000),
    "万吨": ("千克", 10000000),
    "毫升": ("毫升", 1),
    "升": ("毫升", 1000),
    "平方米": ("平方米", 1),
    "公顷": ("平方米", 10000),
    "平方公里": ("平方米", 1000000),
    "米": ("米", 1),
    "公里": ("米", 1000),
    "万户": ("户", 10000),
    "万人次": ("人次", 10000),
    "万人": ("人", 10000),
    **{
        u: (u, 1)
        for u in (
            "人次",
            "人",
            "户",
            "个",
            "次",
            "处",
            "件",
            "台",
            "辆",
            "只",
            "%",
            "百分点",
            "样点",
            "家",
            "亩",
            "立方米",
        )
    },
}
_SYMBOL = "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
_AMOUNT = re.compile(
    rf"([-+]?(?:[0-9]{{1,3}}(?:,[0-9]{{3}})+|[0-9]+)(?:\.[0-9]+)?)\s*({_SYMBOL})?"
)
_YEAR = re.compile(r"(?:19|20)\d{2}年?")
_POINT = re.compile(
    r"(?:年|月|季|期|季度|[Qq][1-4])[初末底]|截[至止]|[0-9]日|[-./]\d{1,2}[-./]\d{1,2}"
)
_MONTH_SPAN = re.compile(r"(\d{1,2})月?(?:至|到|[-~－—–～])(\d{1,2})月")
_CUMULATIVE = re.compile(r"累计|累积|年初至今|本年迄今")
_STOCK = re.compile(r"存量|库存|结存|余额|存栏|在册|在库|保有量|实有数|在岗人数")
_NON_ADDITIVE = re.compile(
    r"平均|均价|均值|中位|分位数|众数|极差|标准差|最[高低大小]|峰值|"
    r"单价|单耗|单产|密度|指数|系数|比重|占比|比例|比率|增幅|比值|增长率|同比|环比|排名|"
    r"\b(?:mean|median|average|ratio|rate|index)\b",
    re.I,
)
_NO_SUM = re.compile(
    r"(?:不得|不能|不可|不宜|勿|禁止|无法)(?:直接|简单)?(?:相加|汇总|合计|加总|累加)|"
    r"非互斥|不互斥|存在交叉|有交叉|存在重叠|有重叠|(?<!不)(?<!无)重复统计"
)
_DENOMINATOR = re.compile(
    rf"(?:{_SYMBOL})\s*/\s*(?:[人户次亩千吨年月日个万平公件台辆米箱批份瓶车站桶组]|小时)|"
    r"每\s*(?:[一二三四五六七八九十百千万\d人户亩件台辆站瓶箱批吨克公平立米升份车次个组桶家套名]|小时)|"
    r"人均|户均|亩均|日均|月均|年均|次均|单(?:站|瓶|箱)平均"
)
_TOTAL = re.compile(
    r"合计|小计|总计|全市|全县|其中|累计|汇总|总数|总量|总额|subtotal|total", re.I
)
_SUMMARY = re.compile(r"合计|小计|总计|总数|总量|总额|(?:sub)?total", re.I)
_TIME_COLUMN = re.compile(
    r"日期|年月|年份|时点|报告期|季度|月份|年度|统计期|期间|时间|年|月|year|date|quarter",
    re.I,
)
_CONT = re.compile(r"^续表|[（(]\s*续(?:表)?\s*[）)]|\bcontinued\b", re.I)
_NUMBER = re.compile(r"^(附?表|table)\s*(\d+(?:[.\-]\d+)*)", re.I)


def _norm(text):
    return unicodedata.normalize("NFKC", text).strip().replace("−", "-")


def _flat(text):
    """Ignore physical wraps for matching, never edit the returned words."""
    return re.sub(r"\s*[\r\n]+\s*", "", _norm(text))


def _match(value):
    # NFKC would turn a circled footnote or superscript into a real digit.
    if len(value) > 48 or any(
        ch.isnumeric() and ch not in "0123456789０１２３４５６７８９万亿千百"
        for ch in value
    ):
        return None
    return _AMOUNT.fullmatch(_norm(value))


def _unit(raw, header, row, base):
    value = _match(raw)
    units = {value[2]} if value and value[2] else set()
    declared = set()
    for name in (header, row):
        label = _flat(name)
        if _DENOMINATOR.search(label) or re.search(r"\([^()]*[/／][^()]*\)", label):
            return ""
        for level in label.split(" / "):
            if level in _UNITS:
                declared.add(level)
            for annotation in re.findall(r"\(([^()]*)\)", level):
                annotation = annotation.strip()
                symbol = re.sub(r"^单位\s*[:为]?\s*", "", annotation)
                if symbol in _UNITS:
                    declared.add(symbol)
                elif not _PERIOD.fullmatch(symbol):
                    # A local (美元), (箱) or other unrecognised qualifier
                    # cannot safely inherit the table's 元.
                    return ""
            # An unrecognised explicit declaration must not fall back to
            # the table default (e.g. an exceptional column in other units).
            declared.update(re.findall(r"单位\s*[:为]\s*([^\s)]+)", level))
    units.update(declared)
    if len(units) > 1:
        return ""
    unit = next(iter(units), _flat(base))
    if base and unit != _flat(base):
        # A labelled change of scale (元 -> 万元) is distinct from a
        # conflict between dimensions or an unexplained cell suffix.
        if (
            not declared
            or unit not in _UNITS
            or _flat(base) not in _UNITS
            or _UNITS[unit][0] != _UNITS[_flat(base)][0]
        ):
            return ""
    if unit not in {"%", "百分点"} and re.search(
        r"占比|比例|增幅|比率|率(?:$|[ (])", _flat(header) + " " + _flat(row)
    ):
        return ""
    return unit


def _unit_warning(entry, table, row, source, labels):
    """Retain the printed candidates rather than presenting a missing unit."""
    if entry["unit"] in _UNITS:
        return
    evidence = [
        part
        for part in table.get("context", ())
        if part["role"] == "unit"
        or part.get("has_unit")
        or _DENOMINATOR.search(_flat(part["text"]))
        or "单位" in part["text"]
    ]
    if source is not None and row[source]["text"]:
        evidence.append(row[source])
    for level in table["headers"]:
        for h in level:
            if h["col"] <= entry["col"] < h["col"] + h["colspan"]:
                if _unit_marker(h["text"]):
                    evidence.append(h)
    evidence.extend(row[k] for k in labels if _unit_marker(row[k]["text"]))
    if (value := _match(entry["text"])) and value[2]:
        evidence.append(entry)
    if not evidence:
        return
    entry["unit_evidence"] = [
        {"text": item["text"], "box": item["box"]} for item in evidence
    ]
    if entry["unit"]:
        entry["warning"] += f"暂不支持按「{entry['unit']}」复算，请核对原表。"
    else:
        examples = "、".join(dict.fromkeys(item["text"] for item in evidence))
        visible = examples[:56] + ("…" if len(examples) > 56 else "")
        entry["warning"] += f"单位或分母待核，原表可见「{visible}」。"


def _unit_marker(text):
    return _flat(text) in _UNITS or re.search(
        r"单位|[（(%％/／]|每|均|率|占比|比例|增幅", text
    )


def _identity(title):
    # Do not discard the "附" or a second table reference. A continuation
    # marker elsewhere in the caption is not a table identifier.
    title = _CONT.sub(lambda m: "表" if m[0] == "续表" else "", title.strip())
    num = _NUMBER.match(title)
    if not num:
        return "", ""
    name = re.sub(r"\s+", "", title[num.end() :]).casefold()
    return num[1].casefold() + num[2], name


def _scope(table):
    # Preserve the tree as well as the visible path. An embedded slash in
    # a single cell is not evidence of a second header level.
    return (
        *_identity(table["title"]),
        [re.sub(r"\s*\n\s*", "", h) for h in table["columns"]],
        table["unit"],
        table["date"],
        # Parsing a date is lossy, especially for ranges and qualifications.
        # Missing or different date lines cannot certify a continuation.
        [_flat(x["text"]) for x in table.get("context", ()) if x["role"] == "date"],
        [
            [(h["col"], h["colspan"], h["rowspan"]) for h in row]
            for row in table.get("headers", ())
        ],
    )


def _linked(previous, current):
    if not _CONT.search(current["title"]):
        return False
    a, b = _scope(previous), _scope(current)
    return (
        bool(a[0])
        and a[0] == b[0]
        and a[2:] == b[2:]
        and bool(a[3])
        and previous["notes"] == current["notes"]
        and all(a[2])
        and not previous.get("ambiguous_columns")
        and not current.get("ambiguous_columns")
        and (not b[1] or a[1] == b[1])
    )


def _can_link(page, table):
    """Do not infer a unique continuation from only the surviving tables."""
    identifier, _ = _identity(table["title"])
    if not identifier or page.get("uncertain") or table.get("merged"):
        return False
    if (
        sum(
            t.get("layer", "native") == table.get("layer", "native")
            and _identity(t["title"])[0] == identifier
            for t in page["tables"]
        )
        != 1
    ):
        return False
    for gap in page.get("unresolved_regions", ()):
        if gap.get("layer", "native") != table.get("layer", "native"):
            continue
        number, _ = _identity(gap.get("title", ""))
        if not number or number == identifier:
            return False
    return True


def _hint(previous, page, layer, title):
    """A unique preceding location, never a surrogate for missing evidence."""
    identifier, name = _identity(title)
    if not identifier:
        return None
    matches = [
        (i, t)
        for i, (t, _, clear) in enumerate(previous, 1)
        if clear
        and t.get("layer", "native") == layer
        and _identity(t["title"])[0] == identifier
    ]
    if len(matches) != 1:
        return None
    i, t = matches[0]
    if name and name != _identity(t["title"])[1]:
        return None
    return dict(page=page - 1, table=i, box=t["box"])


def _continuation_warning(t, hint):
    missing = []
    if not all(t["columns"]) or t.get("ambiguous_columns"):
        missing.append("表头")
    if not t["unit"]:
        missing.append("全表单位")
    detail = "、".join(missing) + "待核。" if missing else ""
    action = (
        f"可对照第 {hint['page']} 页第 {hint['table']} 张表，未沿用其内容。"
        if hint
        else "请核对原页和前表。"
    )
    return "续表关系未确认。" + detail + action


def _unit_sources(headers, unit_cols, count):
    """A per-row unit belongs only to the siblings under its parent header."""
    by_col = {}
    for j in unit_cols:
        parents = [
            h
            for level in headers
            for h in level
            if h["col"] <= j + 1 < h["col"] + h["colspan"] and h["colspan"] > 1
        ]
        start, end = 0, count
        if parents:
            start = parents[-1]["col"] - 1
            end = start + parents[-1]["colspan"]
        for k in range(start, end):
            by_col[k] = j if k not in by_col else None
    return by_col


def _combine_periods(tokens):
    """Compose an explicit year with a subperiod. Never use substring identity."""
    years, details = set(), set()
    for token in tokens:
        year = _YEAR.match(token)
        if year:
            years.add(year[0][:4])
            token = token[year.end() :]
        token = token.removesuffix("累计")
        if token in ("年末", "年初", "年底"):
            token = token[1:]
        if token and token != "度":
            details.add(token)
    if len(years) > 1 or len(details) > 1:
        return "待核"
    part = next(iter(details), "")
    year = next(iter(years), "")
    # Do not silently accept a broken day or month from OCR.
    if span := _MONTH_SPAN.fullmatch(part):
        if not 1 <= int(span[1]) <= int(span[2]) <= 12:
            return "待核"
    elif match := re.fullmatch(
        r"[-./]?(\d{1,2})(?:月[初末底]?|(?:月|[-./])(\d{1,2})日?)?", part
    ):
        try:
            calendar_date(int(year or 2000), int(match[1]), int(match[2] or 1))
        except ValueError:
            return "待核"
    if len(tokens) == 1:
        return next(iter(tokens))
    if year and not part.startswith(("年", "-", ".", "/")):
        year += "年"
    elif not year and part in ("初", "末", "底"):
        part = "年" + part
    return year + part + ("累计" if any(s.endswith("累计") for s in tokens) else "")


def _cell_period(table, col_header, label, time_fields):
    """Retain the printed evidence even if the period cannot be resolved."""
    printed = [
        item["text"] for item in table.get("context", ()) if item["role"] == "date"
    ]
    caption = " ".join([_TABLE_NO.sub("", table["title"]), *printed])
    common = set(_PERIOD.findall(_flat(caption)))
    local = set(_PERIOD.findall(_flat(col_header) + " " + _flat(label)))
    printed.extend(value for _, value in time_fields)
    for field, value in time_fields:
        word = _flat(value)
        if field in ("月份", "月") and re.fullmatch(r"\d{1,2}", word):
            word += "月"
        if field.lower() in ("季度", "quarter") and re.fullmatch(
            r"[一二三四1-4]", word
        ):
            word += "季度"
        if not _PERIOD.fullmatch(word):
            return "待核", printed
        local.add(word)
    # A caption can list several years. A cell must identify its own one.
    if len(common) > 1 and local and local <= common:
        common = set()
    period = _combine_periods(common | local) if common or local else table["date"]
    return period, printed


def _measure(cell):
    """Check the printed scope on both axes, including the final total."""
    words = " ".join(
        [
            cell.get("title", ""),
            cell["header"],
            cell["label"],
            cell["date"],
            *cell.get("date_evidence", ()),
        ]
    )
    if cell["unit"] in ("%", "百分点"):
        return "比率"
    if match := _NON_ADDITIVE.search(words):
        return match[0]
    for note in cell.get("notes", ()):
        if re.search(r"平均|均值|中位", note) and re.search(
            r"均为|均按|本表|各项", note
        ):
            return "平均或中位数"
    if _CUMULATIVE.search(words):
        return "累计"
    if _STOCK.search(words):
        return "时点存量" if _POINT.search(words) else "存量时点不明"
    if _POINT.search(words):
        return "时点数"
    return ""


def _sum_warning(cell, kind):
    if any(_NO_SUM.search(text) for text in cell.get("notes", ())):
        return "表注提示分项可能重叠或不能相加，请核对原表。"
    if kind == "存量时点不明":
        return "存量时点不明，请核对各项是否在同一时点。"
    if kind == "累计" and not cell["date"]:
        return "累计期间不明，请核对起止时间。"
    if kind not in ("", "时点数", "时点存量", "累计"):
        return f"「{kind}」不能直接加总，请按原表口径核对。"
    return ""


_BASIS_BREAK = re.compile(
    r"不(?:应|可|宜|能|得|作|具)(?:直接|简单|进行|作)?(?:同比|环比|比较|对比|可比)|"
    r"无可比性|不可比|不能横比|"
    r"(?:分母|统计范围|调查对象|样本范围|计算基数|口径)(?:由[^。；]{1,32}?(?:改为|变为|改用|调整为)|"
    r"(?:发生|已有|有所|已|有|存在|前后|各年|年度间|并)?(?:不同|不一|变化|改变|变动|调整|改为|改用|已变|变更|差异))|"
    r"(?:改用|改变|调整|更换|变更)(?:统计)?(?:分母|口径|基数)|"
    r"not\s+(?:directly\s+)?comparable",
    re.I,
)


def _flag_basis_changes(output, gaps):
    """Warn only within the supplied pages, never bind an unverified detached note."""

    def conflict(words):
        text = "".join(words)
        return bool(
            _BASIS_BREAK.search(text) or _BASIS_BREAK.search(re.sub(r"\s+", "", text))
        )

    blocked = {}
    hints = {}
    for gap in gaps:
        if not gap.get("note") or not conflict([gap["note"]]):
            continue
        # Only use the adjacent, unambiguous reference resolved by cells().
        # A note with no matching table number stays a separate review region.
        prev = gap.get("previous_hint")
        if prev:
            hints[(gap["layer"], prev["page"], prev["table"])] = gap["page"]
    for c in output:
        here = c["layer"], c["page"], c["table"]
        group = c["layer"], *c["origin"]
        if conflict(c["notes"]):
            blocked[group] = f"第 {c['page']} 页表注提示统计口径变化，请核对后再比较。"
        elif here in hints:
            blocked[group] = (
                f"第 {hints[here]} 页有同号表注提示口径可能变化，请先对照原页。"
            )
    for c in output:
        reason = blocked.get((c["layer"], *c["origin"]))
        if reason:
            c["basis_warning"] = reason
            c["warning"] += reason


def cells(pages, binding, *, unresolved=None):
    """Never borrow the previous table's header or guess a missing cell."""
    output = []
    if unresolved is None:
        unresolved = []
    previous = []
    expected = None
    for number, page in sorted(pages.items()):
        if number != expected:
            previous = []
        expected = number + 1
        before = len(unresolved)
        for gap in page.get("unresolved_regions", ()):
            item = {"layer": "native", **gap, "page": number}
            title = gap.get("title", "")
            note = gap.get("note", "")
            ref = _NUMBER.match(note.lstrip("注（("))
            if not page.get("uncertain") and (_CONT.search(title) or ref):
                target = ref[0] if ref else title
                same_page = any(
                    t.get("layer", "native") == item["layer"]
                    and _identity(t["title"])[0] == _identity(target)[0]
                    for t in page["tables"]
                )
                hint = _hint(previous, number, item["layer"], target)
                if hint and not same_page:
                    item["previous_hint"] = hint
                    item["reason"] += f"，可对照第 {number - 1} 页的同号表"
            unresolved.append(item)
        if page.get("uncertain"):
            unresolved.append(
                dict(
                    page=number,
                    layer="native",
                    box=None,
                    reason="原页或识别稿覆盖不明，请核对原图",
                )
            )
        current = []
        for i, t in enumerate(page["tables"], 1):
            where = dict(page=number, table=i, layer=t.get("layer", "native"))
            if t["title"]:
                where["title"] = t["title"][:80]
            for span in t.get("merged", ()):
                unresolved.append(
                    dict(**where, **span, reason="合并数据格，无法逐格归属")
                )
            headings = Counter(_flat(x) for x in t["columns"][1:])
            ambiguous = {
                j
                for j, value in enumerate(t["columns"])
                if j and (not value.strip() or headings[_flat(value)] != 1)
            }
            ambiguous.update(j - 1 for j in t.get("ambiguous_columns", ()) if j > 1)
            for j in sorted(ambiguous):
                header = next(
                    (
                        item
                        for level in reversed(t["headers"])
                        for item in level
                        if item["col"] <= j + 1 < item["col"] + item["colspan"]
                    ),
                    None,
                )
                unresolved.append(
                    dict(
                        **where,
                        col=j + 1,
                        box=header["box"] if header else t["box"],
                        reason="列名缺失、重复或层级不清，请核对表头",
                    )
                )
            # A value-only table has no row labels. Do not silently turn
            # the first measure into a name or use it to bind another value.
            first_header = _flat(t["columns"][0])
            numeric_leads = set()
            if not _TIME_COLUMN.fullmatch(first_header) and not re.fullmatch(
                r".*(?:序号|编号|代码|编码|组号|户号|id|index|code|no\.?)",
                first_header,
                re.I,
            ):
                numeric_leads = {
                    r[0]["row"] for r in t["rows"] if r and _match(r[0]["text"])
                }
            clear = _can_link(page, t)
            linkable = not ambiguous and not numeric_leads and clear
            layer = where["layer"]
            related = [
                (p, k)
                for p, k, _ in previous
                if p.get("layer", "native") == layer and _linked(p, t)
            ]
            continuation = bool(_CONT.search(t["title"]))
            linked = linkable and len(related) == 1 and related[0][1] is not None
            key = related[0][1] if linked else [number, i]
            # Count a competing predecessor even if it was itself unsafe to link.
            current.append(
                (t, key if linkable and (not continuation or linked) else None, clear)
            )
            warning = ""
            locations = {}
            if continuation and not linked:
                hint = _hint(previous, number, layer, t["title"]) if clear else None
                if hint:
                    locations["previous_hint"] = hint
                warning = _continuation_warning(t, hint)
                unresolved.append(
                    dict(**where, **locations, box=t["box"], reason=warning)
                )
            for item in t.get("context", ()):
                if item["text"].strip() and item["box"]:
                    field = "note_boxes" if item["role"] == "note" else "caption_boxes"
                    locations.setdefault(field, []).append(item["box"])
            head = fingerprint([binding, number, i, t, key])
            leaves = [_flat(h).split(" / ")[-1] for h in t["columns"]]
            unit_cols = [
                j
                for j, h in enumerate(leaves)
                if h.casefold() in {"单位", "计量单位", "unit", "units"}
            ]
            unit_sources = _unit_sources(t["headers"], unit_cols, len(leaves))
            time_cols = [j for j, h in enumerate(leaves) if _TIME_COLUMN.fullmatch(h)]
            denominator = any(
                _DENOMINATOR.search(_flat(text)) for text in (t["title"], *t["notes"])
            )
            note_units = {
                word
                for note in t["notes"]
                for word in re.findall(r"单位\s*[:为]\s*([^\s，,。；;)]+)", _flat(note))
            }
            label_columns = [
                j
                for j, h in enumerate(leaves)
                if j == 0
                or h.strip()
                in {
                    "类别",
                    "分项",
                    "项目",
                    "品名",
                    "地区",
                    "名称",
                    "指标",
                    "统计对象",
                    "区域",
                    "组别",
                    "口径",
                    "种类",
                }
            ]
            parents = {
                number: group
                for group in t.get("label_groups", ())
                for number in range(group["row"], group["row"] + group["rowspan"])
            }
            for row in t["rows"]:
                if not row:
                    continue
                labels = label_columns
                parent = parents.get(row[0]["row"])
                if parent:
                    # Only inherit the identity and the original box in this
                    # local view. The source matrix and numeric cells stay intact.
                    row = [
                        dict(
                            row[0],
                            text=parent["text"],
                            box=parent["box"],
                            blocked=False,
                        ),
                        *row[1:],
                    ]
                    labels = sorted(set([*labels, 1]))
                for item in row:
                    if not item["text"].strip() and not item.get("blocked"):
                        unresolved.append(
                            dict(
                                **where,
                                row=item["row"],
                                col=item["col"],
                                box=item["box"],
                                reason="未提取到文字，请核对是否留空"
                                if item["box"]
                                else "缺少可定位的格子",
                            )
                        )
                if any(row[j].get("blocked") for j in labels + unit_cols + time_cols):
                    # A visible number is still a useful lead even when a
                    # merged row label prevents safe attribution or arithmetic.
                    for j, item in enumerate(row):
                        if (
                            j not in labels + unit_cols + time_cols
                            and item["box"]
                            and _match(item["text"])
                        ):
                            unresolved.append(
                                dict(
                                    **where,
                                    row=item["row"],
                                    col=item["col"],
                                    box=item["box"],
                                    reason="行名、时点或单位涉及合并格，数值归属待核",
                                    observed_text=item["text"],
                                    **locations,
                                )
                            )
                    continue
                if row[0]["row"] in numeric_leads:
                    unresolved.append(
                        dict(
                            **where,
                            row=row[0]["row"],
                            col=1,
                            box=row[0]["box"],
                            reason="首列为数值，行名或指标归属待核",
                        )
                    )
                    continue
                labels_here = [row[j]["text"].strip() for j in labels]
                label = " / ".join(labels_here) if all(labels_here) else ""
                time_fields = [(leaves[k], row[k]["text"].strip()) for k in time_cols]
                for j, c in enumerate(row[1:], 1):
                    if not c["box"] or j in unit_cols or j in labels or j in time_cols:
                        continue
                    header, raw = c["header"], c["text"]
                    source = unit_sources.get(j)
                    base = row[source]["text"] if source is not None else t["unit"]
                    unit = _unit(raw, header, label, base)
                    if denominator or note_units - {unit}:
                        unit = ""
                    if j in unit_sources and (
                        source is None
                        or source in ambiguous
                        or not base
                        or _flat(base) != unit
                        or (
                            t["unit"]
                            and _UNITS.get(_flat(t["unit"]), (None,))[0]
                            != _UNITS.get(unit, (None,))[0]
                        )
                    ):
                        unit = ""
                    date, printed = _cell_period(t, header, label, time_fields)
                    entry = dict(
                        **c,
                        **locations,
                        id=fingerprint([head, c["row"], c["col"]])[:24],
                        page=number,
                        table=i,
                        title=t["title"],
                        label=label,
                        date=date,
                        **({"date_evidence": printed} if printed else {}),
                        unit=unit,
                        notes=t["notes"],
                        method=t["method"],
                        rotation=t["rotation"],
                        warning=warning,
                        origin=key,
                        layer=t.get("layer", "native"),
                        label_box=row[0]["box"],
                        **(
                            {
                                "parent_row": parent["row"],
                                "parent_rowspan": parent["rowspan"],
                            }
                            if parent
                            else {}
                        ),
                        context_boxes=[
                            row[k]["box"]
                            for k in [*labels[1:], source, *time_cols]
                            if k
                        ],
                        header_boxes=[
                            x["box"]
                            for r in t["headers"]
                            for x in r
                            if x["col"] <= c["col"] < x["col"] + x["colspan"]
                        ],
                    )
                    if j in ambiguous:
                        entry["ambiguous"] = True
                        entry["warning"] += "列名缺失、重复或层级不清，请核对表头。"
                    # A categorical value must never acquire the weight, money
                    # or other units of its numerical neighbours.
                    if (
                        raw.strip()
                        and not re.search(r"\d", raw)
                        and not re.fullmatch(
                            r"[-—…－]+|缺测|未报|待核|不详|N/?A", raw.strip(), re.I
                        )
                    ):
                        entry.update(unit="", value_kind="text")
                    else:
                        _unit_warning(entry, t, row, source, labels)
                        if date == "待核":
                            entry["warning"] += (
                                "日期缺失、无效或与行列不符，请核对原表时点。"
                            )
                        kind = _measure(entry)
                        if kind:
                            entry["measure_kind"] = kind
                        entry["warning"] += _sum_warning(entry, kind)
                    output.append(entry)
        previous = current
        if not page["tables"] and before == len(unresolved):
            unresolved.append(
                dict(
                    page=number,
                    layer="native",
                    box=None,
                    reason="未能确定表格行列，请核对原页",
                )
            )
    _flag_basis_changes(output, unresolved)
    return output


def _metric(name):
    s = _PERIOD.sub("", _flat(name))
    s = re.sub(rf"\(\s*(?:单位[:：]?)?({_SYMBOL})\s*\)", "", s)
    return re.sub(r"\s+", "", s)


def _same_axis(a, b):
    if a["origin"] != b["origin"] or a["layer"] != b["layer"]:
        return False
    # Keep a parent's own total, a child and the same child name in a
    # neighbouring category separate. All can share the same measure.
    left_parent = a["label"].rpartition(" / ")[0]
    right_parent = b["label"].rpartition(" / ")[0]
    if left_parent != right_parent and not (
        _PERIOD.fullmatch(left_parent) and _PERIOD.fullmatch(right_parent)
    ):
        return False
    if a["col"] == b["col"]:
        return _flat(a["header"]) == _flat(b["header"])
    return (
        a["page"] == b["page"]
        and a["row"] == b["row"]
        and _metric(a["header"]) == _metric(b["header"])
        and a["date"] != b["date"]
    )


def _duration(period):
    """Compare like reporting windows. Endpoints may have different dates."""
    if _POINT.search(period):
        return "时点"
    if span := _MONTH_SPAN.search(_YEAR.sub("", period)):
        return int(span[2]) - int(span[1]) + 1
    if "月" in period and re.search(r"至|到|[-~－—–～]", period):
        return _YEAR.sub("", period)
    if "半年" in period:
        return 6
    if re.search(r"季|[Qq][1-4]", period):
        return 3
    if "月" in period or re.search(r"[-./]\d{1,2}$", period):
        return 1
    return 12 if _YEAR.match(period) or period == "全年" else period


def _fmt(value):
    return format(value, "f")


def calculate(chosen, op, direction=""):
    check(op in ("sum", "compare", "difference", "change"), "请选择复算方式。")
    check(direction in ("", "上升", "下降", "持平"), "请核对文中的增减方向。")
    adding = op in ("sum", "compare")
    check(
        2 <= len(chosen) <= 16 and (adding or len(chosen) == 2),
        "相减或算变化率要先后选两格，合计可选两至十六格。",
    )
    first = chosen[0]
    for cell in chosen:
        check(not cell.get("basis_warning"), cell.get("basis_warning", ""))
    check(
        not any(c.get("value_kind") == "text" for c in chosen),
        "选中的格子含文字，请只选取口径一致的数值。",
    )
    check(
        all(c["date"] != "待核" for c in chosen),
        "时点缺失、无效或与行列不符，请回看原表的日期和统计期间。",
    )
    check(
        all(
            not c.get("ambiguous") and c["box"] and c["header"] and c["label"]
            for c in chosen
        ),
        "时点、行名、表头或格子位置不明确，请回看原页。",
    )
    if adding:
        check(
            all(c["date"] == first["date"] for c in chosen),
            "不同日期、时点或统计期间不能直接加总，请核对原表。",
        )
    check(
        all(c["unit"] for c in chosen),
        "单位或分母不明，请对照本表的行列、单位与脚注核实。",
    )
    check(
        all(c["unit"] in _UNITS for c in chosen),
        "已读到单位，暂不支持按此单位复算。请回看原表，核对口径后手工计算。",
    )
    dim, scale = _UNITS[first["unit"]]
    check(
        all(_UNITS[c["unit"]][0] == dim for c in chosen),
        "计量单位或统计对象不同，请分开核对。",
    )
    kinds = [c.get("measure_kind") or _measure(c) for c in chosen]
    check(
        len(set(kinds)) == 1,
        "统计口径不一致，请分开核对当期、累计、存量与平均等指标。",
    )
    check(
        kinds[0] != "存量时点不明",
        "存量时点不明，请核对原表列示的是期初、期末还是指定日期。",
    )
    check(
        all(_same_axis(first, c) for c in chosen[1:]),
        "选格跨表、列项或来源不一致，请逐页核对。",
    )
    if adding:
        for cell, kind in zip(chosen, kinds):
            warning = _sum_warning(cell, kind)
            check(not warning, warning)
        check(
            all(c["col"] == first["col"] for c in chosen),
            "不同栏目不能直接加总。",
        )
        parts = chosen[:-1] if op == "compare" else chosen
        check(
            len({_metric(c["label"]) for c in parts}) == len(parts)
            and not any(_TOTAL.search(c["label"]) for c in parts),
            "分项可能重复或含上下级。请只选同级明细，核合计时最后选合计格。",
        )
        if op == "compare":
            check(
                _SUMMARY.search(chosen[-1]["label"]), "请最后选表中标明合计的那一格。"
            )
    else:
        last = chosen[-1]
        if last["date"] != first["date"]:
            check(
                _duration(first["date"]) == _duration(last["date"]),
                "统计期间长短不同，请核对单月、季度、半年或全年的口径。",
            )
            check(
                first["date"]
                and last["date"]
                and _metric(first["label"]) == _metric(last["label"]),
                "时点或比较对象不一致，请先核实。",
            )
        check(
            bool(_TOTAL.search(first["label"])) == bool(_TOTAL.search(last["label"])),
            "合计与明细的层级不同，请分开核对。",
        )
    numbers, steps, precision = [], [], []
    for cell in chosen:
        match = _match(cell["text"])
        check(match, "空白、缺测、带注号或格式不清的格子不能当作数字。请回看原页。")
        number = Decimal(match[1].replace(",", ""))
        factor = Decimal(_UNITS[cell["unit"]][1]) / scale
        numbers.append(number * factor)
        precision.append(Decimal(1).scaleb(number.as_tuple().exponent) * factor)
        if factor != 1:
            steps.append(
                f"{match[1]} {cell['unit']} × {_fmt(factor)} = {_fmt(numbers[-1])} {first['unit']}"
            )
    unit = first["unit"]
    outcome = dict(
        conversion=steps,
        unit=unit,
        direction="",
        precision=[_fmt(p) for p in precision],
    )
    if adding:
        subtotal = sum(numbers[: len(parts)])
        formula = " + ".join(map(_fmt, numbers[: len(parts)])) + " = " + _fmt(subtotal)
        value = subtotal
        if op == "compare":
            diff = subtotal - numbers[-1]
            formula += f"，与列示合计 {_fmt(numbers[-1])} 相差 {_fmt(diff)}"
            outcome.update(
                delta=_fmt(diff), possible_rounding=0 < abs(diff) <= sum(precision) / 2
            )
    else:
        value = numbers[1] - numbers[0]
        formula = f"{_fmt(numbers[1])} − ({_fmt(numbers[0])}) = {_fmt(value)}"
        if dim == "%":
            outcome["unit"] = "百分点"
        if op == "change":
            check(
                numbers[0] > 0, "基数为零或负数，不能直接计算相对变化率。请改看绝对差。"
            )
            value = value / numbers[0] * 100
            formula = f"({_fmt(numbers[1])} − {_fmt(numbers[0])}) ÷ {_fmt(numbers[0])} × 100 ≈ {value:.6f}"
            outcome["unit"] = "%"
        actual = "上升" if value > 0 else "下降" if value < 0 else "持平"
        outcome.update(
            direction=actual,
            direction_matches=(direction == actual if direction else None),
        )
    outcome.update(value=_fmt(value), formula=formula)
    return outcome


def review(pages, binding, request):
    check(
        isinstance(request, dict)
        and request.keys() <= {"query", "op", "ids", "direction", "coverage"}
        and type(request.get("coverage", False)) is bool
        and not (
            request.get("coverage") and request.keys() & {"op", "ids", "direction"}
        ),
        "请核对查表条件。",
    )
    query = request.get("query", "")
    check(
        isinstance(query, str) and len(query) <= 200,
        "表名或行列关键词请控制在 200 字以内。",
    )
    gaps = []
    pool = cells(pages, binding, unresolved=gaps)
    result = dict(
        unresolved_pages=sorted({item["page"] for item in gaps}),
        unresolved_regions=gaps,
        unresolved_count=len(gaps),
        verified=False,
        notice="可能漏表。请按原图核对行列、时点、单位、分母与脚注。按选格顺序复算。",
    )
    if request.get("coverage"):
        return result, []
    if request.get("op") is not None or "ids" in request or "direction" in request:
        ids = request.get("ids")
        lookup = {x["id"]: x for x in pool}
        check(
            isinstance(ids, list)
            and 2 <= len(ids) <= 16
            and all(isinstance(i, str) and i in lookup for i in ids)
            and len(set(ids)) == len(ids),
            "请在同一版本、同一页段重新选择不同格子。",
        )
        pool = [lookup[i] for i in ids]
        with localcontext() as ctx:
            ctx.prec = 120
            result["calculation"] = calculate(
                pool, request.get("op"), request.get("direction", "")
            )
    elif query.strip():
        words = _norm(query).casefold().split()
        identifier, _ = _identity(query)

        def score(c):
            fields = [
                _flat(s).casefold()
                for s in (
                    c["title"],
                    c["date"],
                    c["unit"],
                    c["header"],
                    c["label"],
                    c["text"],
                    *c["notes"],
                )
            ]
            return (
                bool(identifier) and _identity(c["title"])[0] == identifier,
                sum(any(w in f for f in fields) for w in words),
            )

        pool.sort(key=score, reverse=True)
    return result, pool


def deliver(header, rows, budget, cursor, request, binding):
    """Page the requested records first. Coverage never displaces a cell."""
    from paper_rag.research import reading

    header = header.copy()
    gaps = header.pop("unresolved_regions")
    count = header.pop("unresolved_count")
    salt = [binding, request, header.pop("_layers", None)]
    if request.get("coverage"):
        header.update(cells=[], unresolved_count=count)
        return reading.page(header, "unresolved_regions", gaps, budget, cursor, salt)
    if "calculation" in header:
        result = dict(**header, cells=rows)
        check(
            not cursor and reading.size(result) <= budget,
            "复算需同时交付所选各格。请提高 max_bytes 或减少选格。",
        )
    else:
        result = reading.page(header, "cells", rows, budget, cursor, [salt, gaps])
    summary = dict(unresolved_count=count, unresolved_regions=[])
    left = budget - reading.size(result) - reading.size(summary) + 1
    if left >= 0:
        result.update(summary)
        for gap in gaps:
            left -= reading.size(gap) + bool(result["unresolved_regions"])
            if left < 0:
                break
            result["unresolved_regions"].append(gap)
    return result


def read_cells(cat, info, layout, cursor, budget, request, params):
    from paper_rag import scan_proof
    from paper_rag.research import reading

    check(layout and layout == cat.layout(info), "请重新检索后按当前来源查表。")
    check(
        info["edition"] == "original"
        and info["relative_path"].lower().endswith(".pdf")
        and not params.get("start_chunk")
        and not params.get("section_filter")
        and "chunk_index" not in params,
        "请用原始 PDF 的物理页码查表，勿混用片段、章节或多段读取。",
    )
    start = params.get("page_start")
    end = params.get("page_end") if params.get("page_end") is not None else start
    source = dict(**reading.pin(info), layout=layout)

    def resolve(engine, kb, project):
        cat.s.ensure()
        check((kb, project) == (cat.kb, cat.project), "请核对资料所属项目。")
        return cat.s.roots[kb], True

    header, rows = scan_proof.inspect(
        cat.s.engine,
        dict(
            kb=cat.kb,
            project=cat.project,
            rel_path=info["relative_path"],
            doc_id=info["doc_id"],
            pdf_revision=info["source_version"],
            action="tables",
            page=start,
            last=end,
            table_request=request,
        ),
        resolve,
        research_binding=fingerprint([cat.s.binding, source]),
    )
    header.update(
        source=source,
        project=cat.s.project,
        layout_checked=True,
        page_start=start,
        page_end=end,
    )
    return deliver(header, rows, budget, cursor, request, cat.s.binding)
