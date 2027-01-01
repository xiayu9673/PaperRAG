"""Evidence-preserving opt-in MCP views. Only freshly generated sources."""

from __future__ import annotations

import json
from collections import defaultdict

import pytest

from paper_rag.feedback import InputProblem
from paper_rag.research import brief, reading
from tests.benchmark_v29_brief import (
    CHANGE,
    COUNTER,
    FIRST,
    LEAD,
    QUOTED,
    SCOPE,
    seed,
)
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_research_scope import scoped as scoped
from tests.test_review_core import review as review
from tests.test_v27_compact_delivery import _isolated, _read, _tools
from tests.test_v27_compact_delivery import kb as kb
from tests.test_v27_compact_delivery import project as project
from tests.test_v27_table_delivery import (
    HEADER,
    MIDDLE,
    NOTE,
    _one_chunk,
    _table,
    _write_pdf,
)


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    with _isolated(tmp_path_factory.mktemp("compact")) as engine:
        seed(engine)
        yield engine, {k: _tools(k) for k in (None, "Alpha")}


def pages(fn, request, budget=8192):
    opts = dict(request, detail="brief", max_bytes=budget)
    seen = set()
    for _ in range(400):
        raw = fn(**opts)
        page = json.loads(raw) if isinstance(raw, str) else raw
        assert page.get("ok") is not False and "error" not in page, str(page)[:260]
        assert reading.size(page) <= budget
        if isinstance(raw, str):
            assert len(raw.encode()) <= budget and len(raw) <= opts.get("max_chars", 60000)
        assert page["detail"] == "brief"
        assert "另一个项目" not in str(page)
        assert set(page["documents"]) == {r["ref"] for r in page["hits"]}
        yield page
        cursor = page["next_cursor"]
        if not cursor:
            return
        assert cursor not in seen
        seen.add(cursor)
        opts["cursor"] = cursor
    pytest.fail("Cursor did not finish")


def full_text(pages):
    return "\n".join(text for page in pages for hit in page["hits"] for _, text in hit["segments"])


def search(kb, **kwargs):
    base = dict(mode="keyword", rerank=False, **({"project": "Alpha"} if kb == "primary" else {}))
    return dict(base, **kwargs)


def checked_spans(engine, kb, result):
    actual = defaultdict(list)
    for page in result:
        for row in brief.unpack_hits(page):
            assert row["kb"] == kb and row["edition"] == "original"
            source = engine.get_store(kb)
            with source._lock:
                chunk = source._conn.execute(
                    """SELECT content,c.location FROM chunks c JOIN documents d ON d.doc_id=c.doc_id
                       WHERE d.project=? AND d.relative_path=? AND c.chunk_index=?""",
                    (page["project"] if kb == "primary" else "", row["relative_path"], row["chunk_index"]),
                ).fetchone()
            assert chunk and chunk["location"] == row["location"]
            for start, text in row["segments"]:
                assert text and chunk["content"][start : start + len(text)] == text
                key = (row["relative_path"], row["revision"], row["layout"], row["chunk_index"])
                actual[key].append((start, text))
    for v in actual.values():
        assert all(x + len(word) <= y for (x, word), (y, _) in zip(v, v[1:]))
    return actual


@pytest.mark.parametrize("budget", [1024, 1320, 8192])
def test_ranked_both_libraries_and_transports_keep_source_spans_and_counterexamples(
    catalog, project, kb, budget
):
    engine, registry = catalog
    args = search(
        kb, query="早班轮渡", queries=["晚班末次"], top_k=2, group_by_source=True, doc_filter="水运"
    )
    data = list(pages(registry[project]["search_" + kb], args, budget))
    text = full_text(data)
    assert all(term in text for term in (FIRST, SCOPE, CHANGE, COUNTER, LEAD))
    assert not any("[批注" in v for v in text)
    assert sum(p["delivered_count"] for p in data) == 2
    assert all(p["sources"] == p["selected_count"] == 2 and not p["partial"] for p in data)
    assert not data[-1]["omitted_count"] and not data[-1]["remaining_fragments"]
    if budget == 8192:
        assert len(data) == 1 and reading.size(data[0]) < 2800
        assert data[0]["not_visible"] == []
        assert len([r for r in data[0]["hits"] if r.get("excerpt")]) == 2
    else:
        assert len(data) > 1 and data[0]["next_cursor"]
    actual = checked_spans(engine, kb, data)
    assert len(actual) == 2
    for path, rev, layout, chunk in actual:
        entry = _read(
            registry[project],
            dict(
                kb=kb,
                relative_path=path,
                edition="original",
                revision=rev,
                layout=layout,
                chunk_index=chunk,
                window=0,
                **({"project": "Alpha"} if kb == "primary" else {}),
            ),
        )
        assert any(x in str(entry) for x in (CHANGE, COUNTER))


@pytest.mark.parametrize("long_note", [False, True])
def test_late_followup_outside_ranked_chunk_is_distinct_and_version_checked(tmp_path, project, kb, long_note):
    with _isolated(tmp_path) as e:
        root = e.config.primary_dir / "Alpha"
        root.mkdir()
        folder = root if kb == "primary" else e.config.theory_dir
        exception = (
            "这次核对时只列入已经外出并且有到港记录的船只，备案后取消的全部排除在外。" if long_note else ""
        )
        (folder / "跨片段.txt").write_text(
            "轮渡快报共登记五艘。" + "值班人员查验。" * 111 + "终审更正：" + exception + "撤销首报，未发船。",
            "utf8",
        )
        assert not e.sync_theory().errors and not e.sync_primary().errors
        tools = _tools(project)
        args = search(kb, query="轮渡快报", exact_phrase="轮渡快报", top_k=1)
        result = list(pages(tools["search_" + kb], args))
        assert len(result) == 1
        data = result[0]
        assert data["selected_count"] == data["delivered_count"] == 1
        assert any(h.get("kind") == "check" and "未发船" in str(h["segments"]) for h in data["hits"])
        assert "轮渡快报" in full_text(result)
        assert len(checked_spans(e, kb, result)) > 1
        small = list(pages(tools["search_" + kb], args, budget=1024))
        if long_note:
            assert small[0]["pending_checks"] and small[0]["next_cursor"]
            assert "未发船" not in full_text(small[:1])
        else:
            assert "未发船" in full_text(small) and not small[-1].get("pending_checks")

        def coordinates(sent):
            return {
                key: {i + a: c for i, part in spans for a, c in enumerate(part)}
                for key, spans in checked_spans(e, kb, sent).items()
            }

        assert coordinates(small) == coordinates(result)
        assert "未发船" in "".join(text for p in small for h in p["hits"] for _, text in h["segments"])


@pytest.mark.parametrize("budget", [1024, 1536, 8192])
def test_long_quotes_reassemble_exactly_without_fake_contiguity(catalog, project, budget):
    e, registries = catalog
    fn = registries[project]["search_primary"]
    args = search("primary", query="原话", doc_filter="口述", top_k=1)
    result = list(pages(fn, args, budget))
    actual = checked_spans(e, "primary", result)
    (spans,) = actual.values()
    assert QUOTED in "".join(r[1] for r in spans)
    assert all(a + len(x) == b for (a, x), (b, _) in zip(spans, spans[1:]))
    if budget < 8192:
        assert len(result) > 1 and result[0]["hits"][0]["continues"]
        assert result[1]["hits"][0]["continued"]
        assert sum(p["delivered_count"] for p in result) == 1
    if project is None:
        tiny = list(pages(fn, dict(args, max_chars=1500), 60000))
        assert all(len(reading.pack(r)) <= 1500 for r in tiny)


def test_semantic_no_lexical_anchor_is_not_silently_summarized():
    text = "溪边临时垫支。" * 150 + "另一组反映并不清楚。"
    assert brief._ranges(text, ["是谁付了钱？"]) == [(0, text)]


def test_brief_cursor_scope_partitions_and_change_edition(catalog, project):
    _, registries = catalog
    fn = registries[project]["search_primary"]
    params = search("primary", detail="brief", query="原话", doc_filter="口述", max_bytes=1024)
    data = json.loads(fn(**params))
    cursor = data["next_cursor"]
    assert cursor
    for update in [
        dict(project="Beta"),
        dict(query="另一问"),
        dict(edition="original"),
        dict(exclude_drafts=False),
        dict(doc_filter=None),
        dict(detail="auto"),
        dict(cursor=cursor + "9"),
    ]:
        response = fn(**(dict(params, cursor=cursor) | update))
        assert not json.loads(response)["ok"] and "hits" not in response
    second = json.loads(fn(**dict(params, cursor=cursor, max_bytes=8192)))
    assert not second["next_cursor"] and second["hits"][0]["continued"]


def test_table_including_last_exception_and_units_in_both_views(tmp_path, project, kb):
    with _isolated(tmp_path) as e:
        _one_chunk(e)
        root = e.config.primary_dir / "Alpha"
        root.mkdir()
        _write_pdf((root if kb == "primary" else e.config.theory_dir) / "苗圃.pdf", _table(18))
        assert not e.sync_primary().errors and not e.sync_theory().errors
        tools = _tools(project)
        fn = tools["search_" + kb]
        args = search(kb, query=MIDDLE, top_k=1)
        data = list(pages(fn, args, 1210))
        content = "".join(t for p in data for h in p["hits"] for _, t in h["segments"])
        assert HEADER in content and NOTE in content and MIDDLE in content
        assert len(data) > 1 and data[0]["hits"][0]["continues"]
        assert checked_spans(e, kb, data)
        assert all("p." in h["location"] for p in data for h in p["hits"])


def test_project_excerpts_ledger_tracks_only_returned_spans_and_rechecks_grant(library):
    e, c, _ = library
    from tests.benchmark_v29_brief import ARTICLE

    file = e.config.primary_dir / "Alpha" / "材料.txt"
    file.write_text(ARTICLE, "utf8")
    _one_chunk(e)
    assert not e.sync_primary().errors
    ui = Studio(c, e.config)
    book = ui.call("research/create", title="合成复核")["id"]
    call = connection(c, ui, book)
    args = dict(
        mode="keyword", query="早班轮渡", doc_filter=file.name, max_bytes=1600, rerank=False, detail="brief"
    )
    data = call("search_primary", **args)
    assert data.get("delivery_id") and reading.size(data) <= 1600, str(data)[:230]
    assert len(data["hits"][0]["segments"]) > 1

    def receipt(page):
        with e.studio_store._lock:
            log = e.studio_store._conn.execute(
                "SELECT payload FROM research_entries WHERE id=?", (page["delivery_id"],)
            ).fetchone()[0]
        assert "轮渡" not in log and "试行范围" not in log
        return json.loads(log)["locations"]

    record = receipt(data)
    assert [(r["offset"], r["length"]) for r in record] == [
        (start, len(s)) for start, s in data["hits"][0]["segments"]
    ]
    assert all(r["chunk"] == data["hits"][0]["chunk_index"] for r in record)
    literal = call("search_primary", query="早班轮渡", mode="literal", detail="brief", max_bytes=1024)
    assert reading.size(literal) <= 1024 and len(receipt(literal)) == 1
    receipt_hit = receipt(literal)[0]
    assert receipt_hit["relative_path"] == file.name and receipt_hit["length"] == len(
        literal["hits"][0]["context"]
    )
    readonly = connection(c, ui, book, readonly=True, submit=False)
    assert not call("search_primary", **args)["authorized"]
    assert "delivery_id" not in readonly("search_primary", **args)


def test_ocr_verified_page_attached_to_only_its_word_range(library):
    e, c, _ = library
    ui = Studio(c, e.config)
    book = ui.call("research/create", title="页码验证")["id"]
    call = connection(c, ui, book)
    hit = c.post(
        "/api/search", json=dict(query="水渠档案", kb="theory", exact_phrase="水渠档案", rerank=False)
    ).json()["hits"][0]
    endpoint = "/api/file/scan-citation"
    key = dict(
        kb="theory",
        project="",
        rel_path="县志.oxr.md",
        doc_id=hit["doc_id"],
        chunk_id=hit["chunk_id"],
        chunk_index=hit["chunk_index"],
    )
    rev = c.post(endpoint, json=dict(key, action="get")).json()["revision"]
    text = "水渠档案记载。"
    assert c.post(
        endpoint,
        json=dict(key, action="confirm", confirmed=True, revision=rev, quote=text, page=2, printed="31"),
    ).is_success
    data = call("search_theory", query="水渠档案", mode="keyword", rerank=False, detail="brief")
    h = data["hits"][0]
    (span,) = h["verified_pages"]
    assert span["page"] == 2 and str(span["printed"]) == "31" and "token" not in span
    start, value = h["segments"][0]
    assert value[span["start"] - start : span["end"] - start] == text
    assert "第二页另有记载" not in text


def restore(part_list):
    """Reconstruct one chunk independently of receipt order and transport budget."""
    segments = []
    runs = []
    for page in part_list:
        for h in page["hits"]:
            segments.extend(h["segments"])
            runs.extend(h.get("repeats", []))
    seen = {}
    for start, value in segments:
        for i, ch in enumerate(value, start):
            assert i not in seen
            seen[i] = ch
    for start, length, count in runs:
        unit = "".join(seen[i] for i in range(start, start + length))
        for i, c in enumerate(unit * (count - 1), start + length):
            assert i not in seen
            seen[i] = c
    return "".join(seen[i] for i in range(len(seen)))


@pytest.mark.parametrize("project_scoped", [False, True])
@pytest.mark.parametrize("quoted", [False, True])
def test_late_anchor_first_then_exactly_all_context_despite_budget_change(tmp_path, project_scoped, quoted):
    with _isolated(tmp_path) as e:
        _one_chunk(e)
        root = e.config.primary_dir / "Alpha"
        root.mkdir()
        novel = "".join(f"第{i}位受访者提供了单独的记录。" for i in range(1, 80))
        text = (
            novel
            + "坐船的须交押金。"
            + "巷道归档文字。" * 9
            + "海星联票只适用于外岛。"
            + "天气转阴，水面平静。" * 3
            + "年终更正：联票停用。"
        )
        if quoted:
            text = "记录员说：“" + text + "”"
        path = root / "晚到.txt"
        path.write_text(text, "utf8")
        assert not e.sync_primary().errors
        fn = _tools("Alpha" if project_scoped else None)["search_primary"]
        opts = search("primary", query="海星联票", doc_filter="晚到", top_k=1, detail="brief")
        first = json.loads(fn(**opts, max_bytes=1100))
        assert first["hits"][0]["focus_first"] and first["next_cursor"] and first["hits"][0]["continues"]
        if quoted:
            assert first["hits"][0]["quote_excerpt"] and "记录员说" in full_text([first])
        assert "海星联票只适用于外岛" in full_text([first]) and "年终更正" in full_text([first])
        result = [first, *pages(fn, dict(opts, cursor=first["next_cursor"]), 1800)]
        assert restore(result) == text
        assert sum(p["delivered_count"] for p in result) == 1
        assert not result[-1]["next_cursor"]
        path.write_text(text + "稿件已经变动。", "utf8")
        assert not e.sync_primary().errors
        assert not json.loads(fn(**opts, cursor=first["next_cursor"]))["ok"]


def test_partial_repeated_runs_preserve_raw_offsets_and_do_not_change_next_cursor(tmp_path):
    with _isolated(tmp_path) as e:
        _one_chunk(e)
        headline = "春日航线试点。"
        text = (
            headline
            + "例行装订完毕。" * 30
            + "".join(f"事项{i}单独处理。" for i in range(120))
            + "项目重新核算。" * 20
            + "具体人数另计。"
        )
        (e.config.theory_dir / "例行.txt").write_text(text, "utf8")
        assert not e.sync_theory().errors
        fn = _tools(None)["search_theory"]
        for budget in (1024, 1234, 2060, 8192):
            result = list(pages(fn, search("theory", query="春日航线"), budget))
            runs = [n for p in result for h in p["hits"] for _, _, n in h.get("repeats", ())]
            assert runs == [30, 20]
            assert restore(result) == text


@pytest.mark.parametrize(
    "detail",
    [
        "只许领证者使用。",
        "数值按服务批次折算。",
        "两组对责任归属仍各执一词。",
        "后续对象按季度另行确定。",
        "A late witness disputed this account.",
        "镇里回答：‘我听他讲过。’",
        "甲组转回原地，乙组继续。",
    ],
)
def test_repetition_does_not_remove_unique_non_keyword_statements(detail):
    value = "巡回课堂开放。" + "目录另行附后。" * 74 + detail + "资料已经归档。" * 45
    repeats = []
    pieces = brief._ranges(value, ["巡回课堂"], repeats=repeats)
    assert any(detail in part for _, part in pieces)
    assert restore([dict(hits=[dict(segments=pieces, repeats=repeats)])]) == value


def test_no_inferred_page_label_for_unrelated_text_on_either_side():
    partial = dict(verified_pages=[dict(start=10, end=16, page=3, printed="9")])
    for start, n, destination in (
        (2, 4, None),
        (8, 9, "verified_pages"),
        (11, 10, "split_page_checks"),
        (16, 5, None),
    ):
        piece = dict(partial, segments=[(start, "字" * n)])
        brief._local_checks(piece)
        assert set(piece) == ({"segments", destination} if destination else {"segments"})


def test_only_declared_grant_can_page_ranked_results_and_manual_roles_apply(scoped):
    s = scoped
    path = s.roots["primary"] / "记录.txt"
    path.write_text(("船员换班清单。" + "当时水位较低，相关记录暂缺。" * 20) * 5, "utf8")
    assert not s.engine.sync_primary().errors
    from paper_rag.research.tools import Local

    local = Local(s, write=False)
    params = dict(
        query="换班清单", mode="keyword", rerank=False, max_bytes=1024, group_by_source=True, detail="brief"
    )
    first = local("search_primary", params)
    assert first["next_cursor"]
    s.db.upsert_annotation(kb="primary", project=s.project, relative_path=path.name, tags=["作者旧稿"])
    with pytest.raises(InputProblem):
        local("search_primary", dict(params, cursor=first["next_cursor"]))
    with s.db._lock, s.db._conn:
        s.db._invalidate_research(s.project)
    with pytest.raises(InputProblem, match="授权"):
        local("search_primary", dict(params, cursor=first["next_cursor"]))


@pytest.mark.parametrize("quoted", [False, True])
def test_unrelated_or_nested_quote_cannot_preempt_a_late_anchor(tmp_path, quoted):
    with _isolated(tmp_path) as e:
        _one_chunk(e)
        start = "收条上只有‘已接收’三字。"
        if quoted:
            start = "受访人说：“签到簿只有“代收”两字。"
        text = (
            start
            + "".join(f"编目号{n}放至第{n + 1}卷。" for n in range(68))
            + "补拨款仅涉及北区。"
            + ("”" if quoted else "")
        )
        (e.config.theory_dir / "核对.txt").write_text(text, "utf8")
        assert not e.sync_theory().errors
        result = list(pages(_tools(None)["search_theory"], search("theory", query="补拨款", top_k=1), 1024))
        assert len(result) > 1 and "补拨款仅涉及北区" in full_text(result[:1])
        assert bool(result[0]["hits"][0].get("quote_excerpt")) == quoted
        assert restore(result) == text


def test_compact_ranking_keeps_empty_hints_and_never_crosses_into_theory(tmp_path, project):
    with _isolated(tmp_path) as e:
        (e.config.primary_dir / "Alpha" / "空库").mkdir(parents=True)
        other = e.config.theory_dir / "文献目录"
        other.mkdir()
        (other / "资料.md").write_text("理论库中的内部对照文字。", "utf8")
        fn = _tools(project)["search_primary"]
        for folder, reason in (("空库", "empty"), ("文献目录", "no_directory")):
            data = list(pages(fn, search("primary", query="内部", sub_kb=folder)))[0]
            assert not data["hits"] and data["empty_reason"] == reason
            assert "内部对照文字" not in str(data)
            if reason == "no_directory":
                assert data["recovery"]["example"]["tool"] == "list_theory_sources"
                assert "同名" in data["next_action"]


@pytest.mark.parametrize("extension", ["txt", "pdf"])
def test_ordinary_quantity_not_a_table_caption(tmp_path, extension):
    with _isolated(tmp_path) as e:
        _one_chunk(e)
        file = e.config.theory_dir / f"对照.{extension}"
        phrases = ["登记簿记了来访顺序。", "管理员按时轮换。", "志愿者留在门岗。"] * 13
        text = "\n".join([*phrases, "码头核算按箱计，每箱代表十千克。"])
        if extension == "pdf":
            _write_pdf(file, text)
        else:
            file.write_text(text, "utf8")
        assert not e.sync_theory().errors
        result = list(pages(_tools(None)["search_theory"], search("theory", query="码头核算", top_k=1), 1024))
        assert len(result) > 1 and "代表十千克" in full_text(result[:1])
        assert result[0]["hits"][0]["focus_first"]
        assert "登记簿记了来访顺序" in restore(result)


@pytest.mark.parametrize(
    "heading",
    [
        "表四 本月记录",
        "  附表三 访谈清单",
        "续表",
        "  表 7",
        "单位：人次",
        "项目｜年龄｜样本",
        "记录\t缺测\t合计",
    ],
)
def test_table_heading_and_structure_still_start_in_reading_order(heading):
    text = heading + "\n" + "春季调查数据。\n" * 75 + "月底核算。"
    row = dict(segments=[(0, text)], location="L1")
    assert brief._focus(row, ["月底核算"], "统计.txt") == row["segments"]
    assert brief._focus(row, ["月底核算"], "统计.pdf") == row["segments"]
