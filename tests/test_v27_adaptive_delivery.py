"""What the registered tools deliver when a file has several ranked positions.

All text, project roots, publication records and Studio grants are disposable.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

from paper_rag import mcp_server
from paper_rag.research import reading
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_v27_compact_delivery import (
    PIN,
    _isolated,
    _read,
    _tools,
    kb as kb,
    project as project,
)
from tests.test_v27_table_delivery import MIDDLE, _one_chunk, _table, _write_pdf

TERM = "秋汛复核"
INITIAL = "秋汛复核沿用初报。" * 5 + "先核对县里名册。" * 140 + "截至九月已登记三十二户。"
GAP = "中段缺席，未在场。" * 120
CHANGE = "秋汛复核更正为二十九户。登记符号为‘```’。" + "补签时间未明确。" * 140 + "留待复查。"
SECOND = "秋汛复核旁证。" + "旁证记载亟待复核。" * 135 + "尚待现场调查。"
RECORD = "\n\n".join((INITIAL, GAP, CHANGE))
TABLE = _table(19)


@pytest.fixture(scope="module")
def registry(tmp_path_factory):
    with _isolated(tmp_path_factory.mktemp("adaptive")) as engine:
        _one_chunk(engine)
        primary = engine.config.primary_dir / "Alpha"
        primary.mkdir()
        other = engine.config.primary_dir / "Beta"
        other.mkdir()
        for folder in (primary, engine.config.theory_dir):
            (folder / "dike.txt").write_bytes(RECORD.encode())
            (folder / "ledger.txt").write_bytes(SECOND.encode())
            (folder / "pair.txt").write_bytes(RECORD.replace(TERM, MIDDLE).encode())
            _write_pdf(folder / "pair.pdf", TABLE)
            (folder / "notes.txt").write_bytes((INITIAL + "\n\n[批注 1] 私人判断。" + CHANGE).encode())
        for root in (primary, other):
            text = RECORD.replace(TERM, "同名台账" + root.name)
            (root / "shared.txt").write_bytes(text.encode())
        assert not engine.sync_primary().errors and not engine.sync_theory().errors
        yield {p: _tools(p) for p in (None, "Alpha")}


def _search(tools, locked, kb, *, budget=60000, **params):
    opts = dict(
        query=TERM,
        exact_phrase=TERM,
        mode="keyword",
        rerank=False,
        top_k=2,
        group_by_source=True,
        exclude_doc_filter="notes",
    )
    if kb == "primary":
        opts["project"] = "Alpha"
    opts["max_bytes" if locked else "max_chars"] = budget
    raw = tools[f"search_{kb}"](**(opts | params))
    assert _size(raw, locked) <= budget
    return raw


def _size(raw, locked):
    return len(raw.encode("utf8")) if locked else len(raw)


def _markdown_part(block):
    # Read quotation fences separately from labels, follow-up arguments and filenames.
    ((fence, text),) = re.findall(r"^(`{3,})text\n(.*?)\n\1$", block, re.S | re.M)
    assert fence not in text
    index = int(re.search(r"chunk_index=(\d+)", block).group(1))
    return dict(chunk_index=index, text=text, metadata=block.split(fence)[0])


def _hits(raw, locked):
    if locked:
        page = json.loads(raw)
        assert "hits" in page and page["delivered_count"] == len(page["hits"]), page
        return page["hits"]
    blocks = re.split(r"(?m)(?=^### \[\d+\] )", raw)[1:]
    assert f"本次交付 {len(blocks)} 条" in raw.splitlines()[0]
    rows = []
    for rank, block in enumerate(blocks, 1):
        head, *extra = re.split(r"(?m)^- 同文件补充", block)
        assert head.startswith(f"### [{rank}] ")
        name = re.search(r"\(`([^`]+)`\)$", head, re.M).group(1)
        rows.append(
            dict(
                _markdown_part(head),
                relative_path=name,
                additional_hits=[_markdown_part(part) for part in extra],
            )
        )
    return rows


def _extra_args(parent, locked):
    child = parent["additional_hits"][0]
    if locked:
        args = {k: parent[k] for k in PIN}
        args["chunk_index"] = child["chunk_index"]
    else:
        (line,) = re.findall(r"^- 续读 get_chunk_context: (.+)$", child["metadata"], re.M)
        args = json.loads(line)
    assert args["relative_path"] == parent["relative_path"]
    assert args["chunk_index"] == child["chunk_index"] and args["revision"] and args["layout"]
    return args


def _rank(hits):
    return [(h["relative_path"], h["chunk_index"]) for h in hits]


def test_default_fills_plain_text_and_separates_nonadjacent_matches(registry, project, kb):
    tools = registry[project]
    opts = dict(doc_filter="dike.txt", top_k=1, queries=["二十九户", TERM])
    raw = _search(tools, project, kb, **opts)
    assert raw == _search(tools, project, kb, detail="auto", **opts)
    (main,) = _hits(raw, project)
    assert main["chunk_index"] == 0 and main["text"] == INITIAL
    assert "中段缺席" not in raw and "原文件路径" not in raw
    (extra,) = main["additional_hits"]
    assert extra["chunk_index"] == 2 and "更正为二十九户" in extra["text"]
    assert extra["text"] == CHANGE
    if project:
        page = json.loads(raw)
        assert page["selected_count"] == page["delivered_count"] == page["delivered_sources"] == 1
        assert not page["omitted_count"] and not page["next_cursor"]
        assert page["candidates"] == main["matching_fragments"] == 2
        assert not main["truncated"] and main["offset"] == 0
        assert not main.get("omitted_after") and not main.get("pending_chunks")
        assert extra["location"] == "L5" and not extra["segment_id"]
        assert extra["offset"] == 0 and not extra["truncated"]
    else:
        assert "入选 1 条，本次交付 1 条，预算省略 0 条" in raw
        assert "同源命中=2处" in raw and "位置=L5" in extra["metadata"]
        assert "片段节选" not in main["metadata"]

    # Repeat the actual follow-up as a client, with no implicit neighboring text.
    args = _extra_args(main, project)
    assert args["kb"] == kb and args["edition"] == "original"
    (part,) = _read(tools, dict(args, window=0))["parts"]
    assert part["focus"] and part["chunk_index"] == 2 and part["text"] == CHANGE

    # Reducing the serialized budget by one should shorten the separate second
    # quotation, retaining its location and a usable same-edition follow-up.
    trimmed = _search(tools, project, kb, budget=_size(raw, project) - 1, **opts)
    (lead,) = _hits(trimmed, project)
    (excerpt,) = lead["additional_hits"]
    assert lead["text"] == INITIAL and _extra_args(lead, project) == args
    assert "更正为二十九户" in excerpt["text"] and excerpt["text"] != CHANGE
    if project:
        assert excerpt["truncated"] and excerpt["offset"] == excerpt["omitted_before"]
        before, after = excerpt["omitted_before"], excerpt["omitted_after"]
    else:
        before, after = map(int, re.search(r"前略 (\d+) 字，后略 (\d+) 字", excerpt["metadata"]).groups())
    assert excerpt["text"] == CHANGE[before : len(CHANGE) - after]


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_opt_out_preserves_previous_detail_modes(registry, project, kb, detail):
    raw = _search(registry[project], project, kb, detail=detail, doc_filter="dike.txt", top_k=1)
    (main,) = _hits(raw, project)
    assert not main.get("additional_hits") and "二十九户" not in raw
    if detail == "compact":
        assert main["text"] == INITIAL[: 380 if project else 450]
    else:
        assert main["text"] == INITIAL
    if not project:
        assert ("原文件路径" in raw) == (detail == "full")


def test_ungrouped_keeps_individual_positions(registry, project, kb):
    raw = _search(registry[project], project, kb, group_by_source=False, doc_filter="dike.txt")
    hits = _hits(raw, project)
    assert _rank(hits) == [("dike.txt", 0), ("dike.txt", 2)]
    assert [h["text"] for h in hits] == [INITIAL, CHANGE]
    assert not any(h.get("additional_hits") for h in hits)


def test_fill_never_costs_a_source_or_changes_the_first_match(registry, project, kb):
    tools = registry[project]
    compact = _search(tools, project, kb, detail="compact")
    expected = _rank(_hits(compact, project))
    assert expected == [("dike.txt", 0), ("ledger.txt", 0)]
    wide = _search(tools, project, kb)
    assert _rank(_hits(wide, project)) == expected
    assert _hits(wide, project)[0]["additional_hits"]
    assert _search(tools, project, kb, budget=_size(wide, project)) == wide

    narrow = _search(tools, project, kb, budget=_size(compact, project) + 120)
    hits = _hits(narrow, project)
    assert _rank(hits) == expected
    assert [h["text"] for h in hits] == [h["text"] for h in _hits(compact, project)]
    assert not any(h.get("additional_hits") for h in hits)
    if project:
        page = json.loads(narrow)
        assert page["omitted_count"] == 0 and not page["next_cursor"]
        assert hits[0]["matching_fragments"] == 2 and hits[0]["pending_chunks"] == [2]
        assert all(h["truncated"] and h["omitted_after"] > 0 for h in hits)
    else:
        assert "涉及 2 个文件来源" in narrow and narrow.count("片段节选") == 2


def test_preserve_table_before_expanding_higher_ranked_prose(registry, project, kb):
    tools = registry[project]
    opts = dict(query=MIDDLE, exact_phrase=MIDDLE, doc_filter="pair")
    before = _search(tools, project, kb, detail="compact", **opts)
    baseline = _hits(before, project)
    assert _rank(baseline) == [("pair.txt", 0), ("pair.pdf", 0)]
    assert baseline[1]["text"] == TABLE
    after = _search(tools, project, kb, budget=_size(before, project), **opts)
    hits = _hits(after, project)
    assert _rank(hits) == _rank(baseline)
    assert hits[1]["text"] == TABLE and not hits[0].get("additional_hits")


def test_more_budget_on_the_next_page_fills_only_its_own_source(registry, kb):
    tools = registry["Alpha"]
    first = json.loads(_search(tools, "Alpha", kb, budget=2450))
    assert first["next_cursor"] and first["delivered_count"] == first["omitted_count"] == 1
    last = json.loads(_search(tools, "Alpha", kb, cursor=first["next_cursor"]))
    assert last["offset"] == 1 and not last["next_cursor"] and last["delivered_count"] == 1
    assert _rank(first["hits"] + last["hits"]) == [("dike.txt", 0), ("ledger.txt", 0)]
    (hit,) = last["hits"]
    assert hit["text"] == SECOND and not hit.get("additional_hits")


def test_same_relative_path_in_two_projects_is_not_one_source(registry):
    opts = dict(query="同名台账", exact_phrase="同名台账", doc_filter="shared")
    raw = _search(registry[None], None, "primary", project=None, **opts)
    hits = _hits(raw, None)
    assert len(hits) == 2 and "涉及 2 个文件来源" in raw
    for h in hits:
        project = _extra_args(h, None)["project"]
        assert project in ("Alpha", "Beta") and f"项目={project}" in h["metadata"]
        assert h["text"] == INITIAL.replace(TERM, "同名台账" + project)
        assert "同名台账" + project in h["additional_hits"][0]["text"]
    scoped = _search(registry["Alpha"], "Alpha", "primary", **opts)
    (hit,) = _hits(scoped, "Alpha")
    assert "Beta" not in scoped and "同名台账Alpha" in hit["additional_hits"][0]["text"]


def test_notes_are_not_supplementary_evidence(registry, project, kb):
    raw = _search(registry[project], project, kb, doc_filter="notes.txt", exclude_doc_filter=None)
    (hit,) = _hits(raw, project)
    assert hit["chunk_index"] == 0 and not hit.get("additional_hits")
    assert "私人判断" not in raw and "二十九户" not in raw


def _denied(tools, args):
    raw = tools["get_chunk_context"](**args)
    result = json.loads(raw)
    assert result["ok"] is False and "parts" not in result
    assert TERM not in raw and "新登记簿" not in raw


def test_speaker_and_confirmed_version_apply_to_every_position(tmp_path, project):
    with _isolated(tmp_path) as engine:
        _one_chunk(engine)
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        path = root / "signed.txt"
        path.write_bytes(
            (
                "说话人 1 00:01:00\n" + INITIAL + "\n说话人 2 00:02:00\n秋汛复核纯属传言。"
                "\n说话人 1 00:03:00\n青何村" + CHANGE
            ).encode()
        )
        assert not engine.sync_primary().errors
        core, index = mcp_server.get_review_bundle()
        scope = dict(project="Alpha", rel_path=path.name)
        opened = core.handle("open", scope)
        scope["version"] = opened["version"]
        segment = opened["segments"][2]["id"]
        opts = dict(query="沿用初报", queries=["更正为二十九户"], exact_phrase=None)
        core.handle("confirm", scope)
        index.refresh("Alpha", path.name)
        tools = _tools(project)
        (lead,) = _hits(_search(tools, project, "primary", **opts), project)
        old = _extra_args(lead, project)
        assert old["edition"] == "confirmed" and "青何村" in lead["additional_hits"][0]["text"]

    # Reopen the same disposable installation, then republish a corrected answer
    # with the original segment ID and chunk number.
    with _isolated(tmp_path) as engine:
        _one_chunk(engine)
        tools = _tools(project)
        core, index = mcp_server.get_review_bundle()
        (unchanged,) = _read(tools, dict(old, window=0))["parts"]
        assert "青何村" in unchanged["text"]
        assert core.handle("open", scope)["segments"][2]["id"] == segment
        core.handle("unconfirm", scope)
        core.handle(
            "propose",
            dict(
                scope,
                segment_id=segment,
                type="entity",
                original="青何村",
                suggestion="青河村",
                target="corrected",
                reason="核对村名",
            ),
        )
        (proposal,) = core.handle("open", scope)["proposals"]
        core.handle("decide", dict(scope, id=proposal["id"], status="approved"))
        core.handle("confirm", scope)
        index.refresh("Alpha", path.name)
        for edition in ("confirmed", "original"):
            filtered = _search(tools, project, "primary", edition=edition, speaker="说话人 1")
            (hit,) = _hits(filtered, project)
            assert TERM in hit["text"] and "纯属传言" not in filtered
            assert ("青何村" if edition == "confirmed" else "青河村") not in filtered
            assert not hit.get("additional_hits")
            if project:
                assert hit["offset"] is None

        confirmed = _search(tools, project, "primary", **opts)
        assert "青河村" in confirmed and "青何村" not in confirmed
        (main,) = _hits(confirmed, project)
        args = _extra_args(main, project)
        assert args["edition"] == "confirmed" and args["chunk_index"] == old["chunk_index"] == 2
        assert args["revision"] != old["revision"]
        _denied(tools, old)
        (child,) = main["additional_hits"]
        assert "青河村" in child["text"]
        if project:
            assert child["segment_id"] == segment
        (part,) = _read(tools, dict(args, window=0))["parts"]
        assert part["focus"] and "青河村" in part["text"]
        _denied(tools, dict(args, edition="original"))
        core.handle("unconfirm", scope)
        _denied(tools, args)
        assert not _hits(_search(tools, project, "primary", edition="confirmed", **opts), project)
        assert "青河村" not in _search(tools, project, "primary", **opts)


def test_changed_source_cannot_resume_from_a_supplement(tmp_path, project, kb):
    with _isolated(tmp_path) as engine:
        _one_chunk(engine)
        primary = engine.config.primary_dir / "Alpha"
        primary.mkdir()
        path = (primary if kb == "primary" else engine.config.theory_dir) / "original.txt"
        path.write_bytes(RECORD.encode())
        other = "theory" if kb == "primary" else "primary"
        twin = (primary if other == "primary" else engine.config.theory_dir) / path.name
        twin.write_bytes(RECORD.replace("二十九户", "异库登记").encode())
        sync = getattr(engine, f"sync_{kb}")
        assert not sync().errors and not getattr(engine, f"sync_{other}")().errors
        # Numeric identifiers are scoped to their own indexes.
        lookup = dict(query=TERM, exact_phrase=TERM, mode="keyword", rerank=False)
        primary_id = engine.search_primary(project="Alpha", **lookup)[0].doc_id
        assert primary_id == engine.search_theory(**lookup)[0].doc_id
        tools = _tools(project)
        raw = _search(tools, project, kb)
        assert "异库登记" not in raw
        (main,) = _hits(raw, project)
        args = _extra_args(main, project)
        _denied(tools, dict(args, kb=other, project="Alpha" if other == "primary" else None))
        args["window"] = 0
        cursor = _read(tools, args, budget=1600)["next_cursor"]
        assert cursor
        _denied(tools, dict(args, layout="0" * len(args["layout"])))
        path.write_bytes(RECORD.replace("二十九户", "新登记簿").encode())
        assert not sync().errors
        _denied(tools, args)
        _denied(tools, dict(args, cursor=cursor))
        fresh = _search(tools, project, kb)
        assert "新登记簿" in fresh and "二十九户" not in fresh


def test_studio_receipt_covers_only_delivered_positions_and_respects_revocation(library, kb):
    engine, client, _ = library
    _one_chunk(engine)
    root = engine.config.primary_dir / "Alpha" if kb == "primary" else engine.config.theory_dir
    (root / "dike.txt").write_bytes(RECORD.encode())
    assert not getattr(engine, f"sync_{kb}")().errors
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="堤岸核对")["id"]

    def search(call, budget=60000):
        data = call(
            f"search_{kb}",
            query=TERM,
            exact_phrase=TERM,
            mode="keyword",
            rerank=False,
            group_by_source=True,
            top_k=1,
            doc_filter="dike.txt",
            max_bytes=budget,
        )
        assert reading.size(data) <= budget and data.get("delivered_count") == 1, data
        return data

    reader = connection(client, studio, book, readonly=True)
    viewed = search(reader)
    assert "delivery_id" not in viewed and viewed["hits"][0]["additional_hits"]
    assert reader("get_research_brief")["delivery_count"] == 0

    writer = connection(client, studio, book)
    wide = search(writer)
    assert wide["hits"] == viewed["hits"] and search(writer, reading.size(wide)) == wide
    narrow = search(writer, 2450)
    assert not narrow["hits"][0].get("additional_hits") and narrow["hits"][0]["pending_chunks"]
    assert narrow["delivery_id"] != wide["delivery_id"]
    brief = studio.call("research/brief", book=book)
    assert brief["delivery_count"] == 2
    receipts = {r["id"]: r["locations"] for r in brief["last_read"]}
    for page in (wide, narrow):
        (parent,) = page["hits"]
        locations = receipts[page["delivery_id"]]
        assert TERM not in str(locations)
        for row, part in zip(locations, [parent, *parent.get("additional_hits", [])], strict=True):
            assert all(row[k] == parent[k] for k in PIN if k != "chunk_index")
            assert (row["chunk"], row["offset"], row["length"]) == (
                part["chunk_index"],
                part["offset"],
                len(part["text"]),
            )
            if part is not parent:
                assert row["location"] == part["location"] and row["segment_id"] == part["segment_id"]

    studio.call("research/revoke")
    args = _extra_args(wide["hits"][0], True)
    assert not writer("get_chunk_context", **args)["authorized"]
    assert not writer(f"search_{kb}", query=TERM)["authorized"]
    assert studio.call("research/brief", book=book)["delivery_count"] == 2


@pytest.mark.parametrize("path", ["dike.txt", None], ids=["one-source", "both-sources"])
def test_plain_leads_fit_the_exact_serialized_byte_limit(registry, kb, path):
    tools = registry["Alpha"]
    baseline = _search(tools, "Alpha", kb, doc_filter=path, detail="compact")
    # Every compact lead fits before adding any optional positions or hints.
    result = _search(tools, "Alpha", kb, doc_filter=path, budget=_size(baseline, "Alpha"))
    leads = _hits(result, "Alpha")
    expected = _hits(baseline, "Alpha")
    assert _rank(leads) == _rank(expected) and leads == expected


@pytest.mark.parametrize("field", ["doc_id", "source_revision", "review_version", "section"])
def test_stale_or_private_candidate_never_inherits_the_lead_pin(registry, project, kb, field, monkeypatch):
    engine = mcp_server.get_engine()
    name = f"search_{kb}"
    scope = dict(project="Alpha") if kb == "primary" else {}
    first, other = getattr(engine, name)(
        query=TERM, exact_phrase=TERM, mode="keyword", rerank=False, doc_filter="dike.txt", **scope
    )
    # Simulate one stale result arriving between the ranked request and delivery.
    invalid = dict(doc_id=first.doc_id + 999, source_revision="old", review_version="old", section="笔记")
    stale = replace(other, content=TERM + "错位稿本", **{field: invalid[field]})
    monkeypatch.setattr(engine, name, lambda *args, **kwargs: [first, stale])
    raw = _search(registry[project], project, kb, doc_filter="dike.txt")
    assert "错位稿本" not in raw
    if project and json.loads(raw).get("ok") is False:
        assert "hits" not in json.loads(raw)
    else:
        (hit,) = _hits(raw, project)
        assert hit["text"] == INITIAL and not hit.get("additional_hits")


def test_distant_locations_in_one_confirmed_turn_keep_one_turn_identity(tmp_path, project):
    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        path = root / "long-turn.txt"
        path.write_text(
            "说话人 1 00:01:00\n春耕计划初报。" + "一段背景记录。" * 240 + "秋收台账复核。", encoding="utf8"
        )
        assert not engine.sync_primary().errors
        core, index = mcp_server.get_review_bundle()
        scope = dict(project="Alpha", rel_path=path.name)
        opened = core.handle("open", scope)
        scope["version"] = opened["version"]
        (segment,) = opened["segments"]
        core.handle("confirm", scope)
        index.refresh("Alpha", path.name)
        tools = _tools(project)
        params = dict(
            query="",
            exact_phrase=None,
            edition="confirmed",
            queries=["春耕计划", "秋收台账"],
            group_by_source=True,
            top_k=1,
        )
        (lead,) = _hits(_search(tools, project, "primary", **params), project)
        (other,) = lead["additional_hits"]
        assert "春耕计划" in lead["text"] and "秋收台账" in other["text"]
        assert lead["chunk_index"] != other["chunk_index"]
        if project:
            assert lead["segment_id"] == other["segment_id"] == segment["id"]
        else:
            assert segment["id"] in lead["metadata"] and segment["id"] in other["metadata"]
        pointer = _extra_args(lead, project)
        (part,) = _read(tools, dict(pointer, window=0))["parts"]
        assert part["focus"] and "秋收台账" in part["text"]
        core.handle("unconfirm", scope)
        _denied(tools, pointer)
