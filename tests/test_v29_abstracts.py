"""Original abstracts are citations, not a fallback from an AI or an import."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from paper_rag.reading import _page_bodies
from paper_rag.research import abstracts, reading
from paper_rag.ris_importer import RisRecord, render_ris_markdown_card
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_compact_delivery import project as project


def document(path, *pages):
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as pdf:
        for items in pages:
            page = pdf.new_page(width=620, height=820)
            for i, item in enumerate(items):
                x, y, sz, text = item if isinstance(item, tuple) else (45, 80 + i * 21, 11, item)
                page.insert_text(
                    (x, y),
                    text,
                    fontname="china-s" if any(ord(c) > 127 for c in text) else "helv",
                    fontsize=sz,
                )
        pdf.save(path)


def seed(e):
    (e.config.primary_dir / "Alpha").mkdir(exist_ok=True)
    root = e.config.theory_dir / "时点"
    document(
        root / "双栏.pdf",
        ["网络首发日期：2020年10月2日", "收稿日期：2019年12月31日"],
        [
            (55, 24, 11, "社会学研究"),
            (422, 24, 11, "2023年第4期"),
            (442, 40, 10, "（总第203期）"),
            (95, 99, 20, "东江两岸的公共服务"),
            (240, 135, 14, "陈明    黄新"),
            (44, 200, 11, "摘 要：代办点开通，居民出行减少。"),
            (44, 221, 11, "调查只覆盖了西岸，"),
            (44, 242, 11, "台账另有说明。"),
            (313, 200, 11, "东岸仍要走更远的路。"),
            (313, 221, 11, "关键词：代办；边界"),
            (313, 242, 11, "一、研究缘起"),
            (313, 263, 11, "正文不得并入摘要。"),
            (289, 792, 10, "21"),
        ],
        [
            "Abstract: Travel declined on one bank only.",
            "It rose on the other.",
            "Key words: access; caveat",
            "Introduction",
            "Other words.",
        ],
    )
    document(
        root / "跨页.pdf",
        [
            (50, 28, 11, "《中国行政管理》"),
            (50, 47, 11, "2024 年第 2 期"),
            (72, 120, 20, "行政审批中的时点差异"),
            (191, 151, 12, "王戊"),
            (44, 682, 11, "【摘要】主管部门已批准，"),
            (45, 702, 11, "截至次月，"),
            (290, 788, 10, "66"),
        ],
        [
            (50, 28, 11, "《中国行政管理》"),
            (50, 47, 11, "2024 年第 2 期"),
            (44, 124, 11, "款项还没有拨付。"),
            (44, 158, 11, "【关键词】行政审批；台账"),
            (44, 193, 12, "一、引言"),
            (44, 215, 11, "办理过程原始记录。"),
            (290, 788, 10, "67"),
        ],
    )
    document(root / "仅引言.pdf", ["引言", "我们的研究根本没有摘要。", "摘要中所说的内容另见文末。"])
    document(root / "空白.pdf", [], [])
    document(e.config.theory_dir / "别处/无关.pdf", ["摘要：不在选区的文字", "关键词：不可见"])
    card = render_ris_markdown_card(
        RisRecord(
            0,
            title="书目示例",
            authors=["测试甲"],
            year="2021",
            abstract="书目提供的内容，需要核对原件。",
            keywords=["对照", "办理"],
            notes=["不公开的私人备注"],
        )
    )
    (root / "书目卡.md").write_text(card, "utf8")
    (root / "私人笔记.md").write_text("# 笔记\n## 摘要\n不能当作原刊摘要。", "utf8")
    assert not e.sync_theory().errors
    e.studio_store.upsert_annotation(
        kb="theory",
        relative_path="时点/仅引言.pdf",
        note="摘要：私人笔记不能交付。",
        ai_summary="模型曾提出的结论。",
        reading_note="私有读书记录。",
    )
    return root


@pytest.fixture(scope="module")
def papers(tmp_path_factory):
    with _isolated(tmp_path_factory.mktemp("abstracts")) as e:
        root = seed(e)
        yield e, root, {p: _tools(p) for p in (None, "Alpha")}


def collect(fn, **options):
    args = dict(include_abstracts=True, **options)
    pages = []
    seen = set()
    for _ in range(120):
        raw = fn(**args)
        data = json.loads(raw) if isinstance(raw, str) else raw
        assert not data.get("error") and data["view"] == "abstracts", str(data)[:300]
        assert reading.size(data) <= args.get("max_bytes", 8192)
        assert data["delivered_count"] == len(data["entries"])
        assert data["entries"] or data["total_count"] == 0
        pages.append(data)
        if data["next_cursor"]:
            assert data["remaining"] and data["next_cursor"] not in seen
            seen.add(data["next_cursor"])
            args.update(cursor=data["next_cursor"])
        elif data["next_offset"] is not None:
            args.pop("cursor", None)
            assert data["next_offset"] > args.get("offset", 0)
            args["offset"] = data["next_offset"]
        else:
            assert data["remaining"] == 0
            return pages
    pytest.fail("non-progressing overview")


def unpack(pages):
    rows = {}
    for page in pages:
        for r in page["entries"]:
            prior = rows.setdefault(r["relative_path"], {"abstracts": [], "keywords": []})
            assert prior.get("status") != "complete"
            for key, value in r.items():
                if key in ("abstracts", "keywords", "confirmed_fields"):
                    prior.setdefault(key, []).extend(value)
                elif isinstance(value, dict):
                    prior.setdefault(key, {}).update(value)
                else:
                    prior[key] = value
    return {Path(k).stem: v for k, v in rows.items()}


def words(entry, kind="abstracts"):
    return "".join(p["text"] for p in entry[kind])


@pytest.mark.parametrize("budget", [1024, 2048, 8192, 60000])
def test_published_labels_columns_dates_versions_and_exact_selectors(papers, project, budget):
    e, root, clients = papers
    api = clients[project]
    result = collect(api["get_bibliography"], topic="时点", max_bytes=budget)
    assert all(r["total_count"] == 6 for r in result)
    assert all(
        secret not in str(result)
        for secret in (
            "私有读书",
            "私人笔记不能",
            "不公开的私人",
            "模型曾",
            "正文不得并入",
            "不能当作原刊",
            "不在选区",
        )
    )
    info = unpack(result)
    assert all(r["status"] == "complete" for r in info.values())
    assert info["仅引言"]["publication_status"] == "not_found_in_scope"
    assert info["空白"]["publication_status"] == "needs_scan"
    assert info["书目卡"]["publication_status"] == "bibliography_only"
    assert words(info["书目卡"]) == "书目提供的内容，需要核对原件。"
    assert all(p["origin"] == "bibliography" for p in info["书目卡"]["abstracts"])
    assert not words(info["私人笔记"])
    zh = info["双栏"]
    assert zh["issue"] == "4" and zh["year"] == "2023"
    assert {p["language"] for p in zh["abstracts"]} == {"zh", "en"}
    clean = lambda x: "".join(x.split())
    assert clean(words(zh)) == clean(
        "代办点开通，居民出行减少。调查只覆盖了西岸，台账另有说明。东岸仍要走更远的路。Travel declined on one bank only.It rose on the other."
    )
    assert clean(words(zh, "keywords")) == clean("代办；边界access; caveat")
    assert clean(words(info["跨页"])) == "主管部门已批准，截至次月，款项还没有拨付。"
    for name in ("双栏", "跨页"):
        row = info[name]
        raw = _page_bodies(root / (name + ".pdf"), 1, row["pdf_page_count"])
        assert row["publication_status"] == "found" and row["revision"] and row["layout"]
        checks = []
        for selection in row["abstracts"] + row["keywords"]:
            assert selection["origin"] == "publication"
            pos = selection["selection"]
            assert raw[pos["page"] - 1][pos["start"] : pos["stop"]] == selection["text"]
            if selection["text"].strip():
                checks.append(
                    dict(
                        quote=selection["text"],
                        relative_path=row["relative_path"],
                        selection=pos,
                        page=pos["page"],
                        revision=row["revision"],
                        layout=row["layout"],
                    )
                )
        checked = json.loads(api["verify_quotes"](kb="theory", quotes=checks, max_bytes=60000))
        assert checked["verified"] == len(checks) and all(
            v["status"] == "exact_match" for v in checked["results"]
        )


def test_no_automatic_ai_or_disclosure_and_no_reparsing_default(papers, project, monkeypatch):
    e, root, registry = papers
    call = registry[project]["get_bibliography"]

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected body scan")

    monkeypatch.setattr(abstracts, "_page_bodies", forbidden)
    data = call(topic="时点", max_bytes=60000)
    assert all(
        x not in data for x in ("abstracts", "书目提供的内容", "模型曾提出", "私有读书", "私人笔记不能")
    )
    selected = json.loads(call(relative_paths=["时点/仅引言.pdf"], include_ai_summary=True))
    (part,) = selected["entries"][0]["abstracts"]
    assert part["origin"] == "ai" and part["text"] == "模型曾提出的结论。" and "selection" not in part


def test_ocr_separate_from_native_and_no_draft_or_private_note(papers, monkeypatch):
    e, root, clients = papers
    stamp = e.theory_store.indexed_source(str((root / "空白.pdf").resolve()))["file_hash"]
    raw = {"hash": stamp, "texts": {"1": "摘要：仅识别文字。\n关键词：登记"}, "drafts": {"2": "未公开草稿。"}}
    monkeypatch.setattr(e.studio_store, "page_ocr_record", lambda *x: json.dumps(raw, ensure_ascii=False))
    data = collect(clients[None]["get_bibliography"], relative_paths=["时点/空白.pdf"])
    (row,) = data[0]["entries"]
    assert row["publication_status"] == "ocr_only"
    assert all(p["origin"] == "recognition" and "selection" not in p for p in row["abstracts"])
    assert "未公开草稿" not in str(data)


@pytest.mark.parametrize(
    "source,status",
    [
        ("摘要中有一句话。关键词：误判", "not_found_in_scope"),
        ("内容摘要：疑似内容。\n没有可靠界限的正文。", "uncertain_boundary"),
        ("摘要：正文。\n关键词：甲\n摘要：另一篇。\n关键词：乙", "conflict"),
        ("参考文献\n摘要：引用的他人文章。\n关键词：文献", "not_found_in_scope"),
        ("Abstracting is hard.\nKeywords: entry", "not_found_in_scope"),
        ("摘要：发现。关键词：河流；岸线\n引言", "found"),
    ],
)
def test_markers_are_not_guesses(source, status):
    result, parts = abstracts.labelled([(1, source)])
    assert result == status
    if status != "found":
        assert not parts


def test_multibatch_fairness_cursor_and_stale_scope(tmp_path):
    with _isolated(tmp_path) as e:
        paths = []
        for i in range(10):
            p = e.config.theory_dir / f"文章{i}.pdf"
            lines = (
                ["摘要：第一句话。"] + [f"陈述第{j}点，范围仅限村内。" for j in range(30)] + ["关键词：范围"]
            )
            document(p, lines)
            paths.append(p.name)
        assert not e.sync_theory().errors
        fn = _tools(None)["get_bibliography"]
        all_pages = collect(fn, relative_paths=paths, max_bytes=8192)
        assert len(unpack(all_pages)) == 10 and len(all_pages[0]["entries"]) == 8
        assert all(r.get("abstracts") for r in all_pages[0]["entries"])
        first = all_pages[0]
        assert first["next_cursor"] and first["next_offset"] == 8
        for changed in (dict(include_ai_summary=True), dict(relative_paths=paths[::-1]), dict(offset=8)):
            args = dict(relative_paths=paths, cursor=first["next_cursor"], include_abstracts=True)
            assert not json.loads(fn(**(args | changed)))["ok"]
        document(e.config.theory_dir / paths[0], ["摘要：内容已替换。", "关键词：替换"])
        assert not e.sync_theory().errors
        assert not json.loads(fn(relative_paths=paths, cursor=first["next_cursor"], include_abstracts=True))[
            "ok"
        ]


def test_only_actual_printed_spans_in_research_receipt(library):
    e, c, _ = library
    seed(e)
    ui = Studio(c, e.config)
    book = ui.call("research/create", title="题录测试")["id"]
    call = connection(c, ui, book)
    data = call(
        "get_bibliography", topic="时点", include_abstracts=True, include_ai_summary=True, max_bytes=18000
    )
    with e.studio_store._lock:
        raw = e.studio_store._conn.execute(
            "SELECT payload FROM research_entries WHERE id=?", (data["delivery_id"],)
        ).fetchone()[0]
    assert "书目提供" not in raw and "模型曾提出" not in raw and "代办点" not in raw
    locs = json.loads(raw)["locations"]
    assert len(locs) == sum(
        1
        for r in data["entries"]
        for key in ("abstracts", "keywords")
        for p in r.get(key, ())
        if p["origin"] == "publication"
    )
    assert all(row["relative_path"].endswith(".pdf") for row in locs)
    read = connection(c, ui, book, readonly=True, submit=False)
    assert not call("get_bibliography", include_abstracts=True)["authorized"]
    assert "delivery_id" not in read("get_bibliography", topic="时点", include_abstracts=True)


@pytest.mark.parametrize("suffix", ["ocr", "oxr"])
@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_recognition_only_range_never_creates_printed_selection(tmp_path, suffix, ending):
    with _isolated(tmp_path) as e:
        file = e.config.theory_dir / f"识别.{suffix}.md"
        file.write_text(
            "## [原书页码 p.41-43 | PDF p.2-4]\n\n摘要：本文是识别稿。\n关键词：核对\n\n## [原文页码 p.5]\n\n下一页。",
            "utf8",
            newline=ending,
        )
        assert not e.sync_theory().errors
        rows = collect(_tools(None)["get_bibliography"], relative_paths=[file.name])
        row = rows[0]["entries"][0]
        assert row["publication_status"] == "ocr_only" and row["recognition_only"]
        (item,) = row["abstracts"]
        assert item["origin"] == "recognition" and "selection" not in item
        assert "page" not in item and (item["page_start"], item["page_end"]) == (2, 4)
        text = file.read_text("utf8")
        assert text[item["offset"] : item["offset"] + len(item["text"])] == item["text"] and item["line"] == 3


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_recognized_keyword_line_after_universal_newlines(ending):
    raw = "## [原书页码 p.41-43 | PDF p.2-4]\n\n摘要：本文是识别稿。\n关键词：核对\n一、引言"
    status, fields = abstracts._recognized(raw.replace("\n", ending))
    assert status == "ocr_only"
    (field,) = [item for item in fields if item.kind == "keywords"]
    word = field.slice(0, len(field.value))
    assert word["line"] == 4 and raw[word["offset"] : word["offset"] + len(word["text"])] == "核对"
    assert "selection" not in word and "page" not in word


def test_ai_opt_in_and_original_are_distinct_and_resume_key_covers_text_changes(tmp_path):
    with _isolated(tmp_path) as e:
        name = "原文.pdf"
        document(e.config.theory_dir / name, ["摘要：免费对象限于常住人口。", "关键词：服务"])
        assert not e.sync_theory().errors
        e.studio_store.upsert_annotation(
            kb="theory", relative_path=name, ai_summary="非原文推论。" * 360, note="不要交给助手"
        )
        call = _tools(None)["get_bibliography"]
        only = json.loads(call(include_abstracts=True))
        assert "非原文推论" not in str(only)
        opts = dict(relative_paths=[name], include_ai_summary=True, max_bytes=1500)
        data = collect(call, **opts)
        assert len(data) > 2
        values = unpack(data)["原文"]["abstracts"]
        assert values[0]["origin"] == "publication" and values[0]["selection"]["page"] == 1
        assert "".join(p["text"] for p in values if p["origin"] == "ai") == "非原文推论。" * 360
        assert all("selection" not in p and "page" not in p for p in values[1:])
        assert "不要交给助手" not in str(data)
        e.studio_store.upsert_annotation(kb="theory", relative_path=name, ai_summary="替换的摘要。")
        response = json.loads(call(**opts, include_abstracts=True, cursor=data[0]["next_cursor"]))
        assert not response["ok"] and "entries" not in response


def test_boundaries_before_introduction_and_through_missing_pages():
    for pages in (
        [(1, "摘要：首次提供。\n政策执行尚待核对。"), (3, "另文资料。\n关键词：另文")],
        [(1, "摘要：缺少后半部分。"), (2, ""), (3, "关键词：另册")],
    ):
        status, parts = abstracts.labelled(pages)
        assert status == "uncertain_boundary" and not parts
    status, parts = abstracts.labelled([(1, "【提要】限于周末。\n引言\n新一节另起。")])
    assert status == "found" and len(parts) == 1 and parts[0].value == "限于周末。"


def test_one_excessive_field_does_not_lose_a_second_document(tmp_path):
    with _isolated(tmp_path) as e:
        for name in ("大.pdf", "短.pdf"):
            document(e.config.theory_dir / name, ["摘要：结论仅限于事发后。", "关键词：范围"])
        assert not e.sync_theory().errors
        e.studio_store.upsert_annotation(kb="theory", relative_path="大.pdf", title="超长题名" * 400)
        fn = _tools(None)["get_bibliography"]
        pages = collect(fn, relative_paths=["大.pdf", "短.pdf"], max_bytes=1024)
        assert any(
            row.get("status") == "needs_budget" and row["number"] == 1 for p in pages for row in p["entries"]
        )
        assert "结论仅限" in str(pages)
        long = unpack(collect(fn, relative_paths=["大.pdf"], max_bytes=20000))
        assert long["大"]["title"] == "超长题名" * 400


def test_blank_metadata_and_missing_file_errors_are_local(papers):
    _, _, clients = papers
    fn = clients[None]["get_bibliography"]
    picked = ["时点/双栏.pdf", "时点/未收录.pdf", "时点/仅引言.pdf"]
    data = collect(fn, relative_paths=picked, max_bytes=8192)[0]
    assert data["entries"][0]["publication_status"] == "found"
    assert data["entries"][1] == dict(number=2, status="unavailable")
    assert not json.loads(fn(relative_paths=picked, topic="其他", include_abstracts=True))["ok"]
    assert not json.loads(fn(relative_paths=["../越界.pdf"], include_abstracts=True))["ok"]
    assert not json.loads(fn(relative_paths=picked, include_ai_summary="yes"))["ok"]


@pytest.mark.parametrize(
    "body",
    [
        "引言\n部分网站的导览如下。\n摘要：这是一个被研究的例子。\n关键词：范例",
        "一、研究方法\n摘要：被访谈者自己概括了问题。\n关键词：访谈",
        "AI 摘要：以下是自动生成的结果。\n摘要：机器归纳。\n关键词：风险",
        "目录\n某文\n摘要：缺少出处的段落。\n关键词：例子",
        "摘要：第一句。\n可能已经是论文正文。\n参考文献\n[1] 未署名。",
    ],
)
def test_never_substitute_abstract_from_body_index_or_ai(body):
    status, rows = abstracts.labelled([(1, body)])
    assert status != "found" and not rows


def test_incomplete_translation_keeps_original_and_marks_uncertainty():
    status, rows = abstracts.labelled(
        [(1, "摘要：带有出处。\n关键词：年鉴\nAbstract: a second version with no boundary")]
    )
    assert status == "partial_boundary"
    assert [s.value for s in rows] == ["带有出处。", "年鉴"]
    assert all(s.language == "zh" for s in rows)


def test_long_published_selection_can_be_verified_without_guessing_boundaries():
    body = "访谈中并未肯定原说法。" * 600
    parts = [abstracts.Passage("abstracts", "publication", "zh", body, 1, 12)]
    meta = dict(
        title="合成",
        number=1,
        relative_path="文章.pdf",
        layout="published",
        edition="original",
        revision="x",
        kb="theory",
    )
    first, pos = abstracts._fit(meta, parts, 0, 60000)
    assert first["status"] == "partial" and pos > 0
    second, end = abstracts._fit(meta, parts, pos, 60000)
    assert end == -1 and second["status"] == "complete"
    assert len(first["abstracts"][0]["text"]) == 4000
    assert words(first) + words(second) == body
    assert second["abstracts"][0]["selection"]["start"] == 4012
