"""Cross-page tables delivered by registered MCP searches in disposable libraries."""

from __future__ import annotations

import json
import re

import pymupdf
import pytest

from paper_rag.research import reading
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_v27_compact_delivery import (
    _excerpt,
    _isolated,
    _quotation,
    _read,
    _search,
    _tools,
    kb as kb,
    project as project,
)


HEADER = "苗圃调拨清册（单位为百株）"
NOTE = "页脚说明，乙区退回栏含异地寄存，不能抵扣出圃数。"
MIDDLE = "留样待核"


def _table(rows, note=NOTE):
    pages = []
    for area in "甲乙丙":
        lines = [HEADER if area == "甲" else f"苗圃续表（{area}区）", "编码｜出圃｜退回｜复核状态"]
        for i in range(rows):
            state = MIDDLE if area == "乙" and i == 2 else "待抽查"
            lines.append(f"{area}{i:02d}｜120｜021｜{state}")
        if area == "丙":
            lines.append(note)
        pages.append("\n".join(lines))
    return "\n\n".join(pages)


SHORT = _table(10)
LONG = _table(33)
PAIRS = {"pair-a.pdf": _table(19), "pair-b.pdf": _table(19).replace("120", "176")}


def _write_pdf(path, text):
    with pymupdf.open() as pdf:
        for page in text.split("\n\n"):
            pdf.new_page().insert_text((72, 72), page, fontname="china-s", fontsize=11)
        pdf.save(path)


def _one_chunk(engine):
    # Increase the chunk size in the temporary test configuration, not in the client.
    config = engine.config.config_path
    config.write_text(re.sub(r"chunk_size = \d+", "chunk_size = 1900", config.read_text("utf8")), "utf8")
    engine.reload_config_if_changed()


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    with _isolated(tmp_path_factory.mktemp("tables")) as engine:
        _one_chunk(engine)
        primary = engine.config.primary_dir / "Alpha"
        primary.mkdir()
        _write_pdf(
            primary / "speakers.pdf", "研究者：以下是领用登记。\n" + SHORT + "\n受访者：本场核对另有一册。"
        )
        for folder in (primary, engine.config.theory_dir):
            _write_pdf(folder / "short.pdf", SHORT)
            _write_pdf(folder / "long.pdf", LONG)
            for name, table in PAIRS.items():
                _write_pdf(folder / name, table)
            (folder / "table.txt").write_bytes(SHORT.encode())
        assert not engine.sync_primary().errors and not engine.sync_theory().errors
        yield {p: _tools(p) for p in (None, "Alpha")}


@pytest.mark.parametrize("query", ["调拨清册", "异地寄存"], ids=["header", "footnote"])
def test_compact_keeps_header_units_and_last_page_exception(tables, project, kb, query):
    assert 500 < len(SHORT) < 650
    raw = _search(tables[project], project, kb, doc_filter="short.pdf", query=query)
    if project:
        (hit,) = json.loads(raw)["hits"]
        assert hit["location"] == "p.1-3" and hit["chunk_index"] == 0
        assert hit["text"] == SHORT
        assert not hit["truncated"] and hit["offset"] == 0
        assert not hit.get("omitted_before") and not hit.get("omitted_after")
    else:
        assert "位置=p.1-3" in raw and "chunk_index=0" in raw
        assert _quotation(raw) == SHORT
        assert "片段节选" not in raw and "原文件路径" not in raw


def test_non_pdf_keeps_compact_limit_even_with_table_words(tables, project, kb):
    raw = _search(tables[project], project, kb, doc_filter="table.txt", query="调拨清册")
    text, _ = _excerpt(raw, project, SHORT, [1])
    assert HEADER in text and NOTE not in text


def test_table_context_does_not_undo_a_speaker_filter(tables, project):
    raw = _search(
        tables[project], project, "primary", doc_filter="speakers.pdf", query="异地寄存", speaker="研究者"
    )
    if project:
        (hit,) = json.loads(raw)["hits"]
        assert hit["truncated"] and hit["offset"] is None
        text = hit["text"]
    else:
        assert "发言人筛选后节选" in raw
        text = _quotation(raw)
    assert NOTE in text and "另有一册" not in raw


def test_over_budget_table_continues_on_same_version(tables, project, kb):
    tools = tables[project]
    raw = _search(tools, project, kb, query=MIDDLE, doc_filter="long.pdf", budget=2500 if project else 1500)
    text, args = _excerpt(raw, project, LONG, [1])
    assert MIDDLE in text and not LONG.startswith(text) and not LONG.endswith(text)
    assert args["kb"] == kb and args["relative_path"] == "long.pdf"
    assert args["edition"] == "original" and args["chunk_index"] == 0
    start = _read(tools, args, budget=1800)
    assert start["status"] == "partial" and start["next_cursor"]
    finish = _read(tools, dict(args, cursor=start["next_cursor"]))
    assert finish["status"] == "complete" and not finish["next_cursor"]
    first, last = start["parts"] + finish["parts"]
    assert all(part["focus"] and part["chunk_index"] == 0 for part in (first, last))
    assert first["offset"] == 0 and last["offset"] == len(first["text"])
    assert first["text"] + last["text"] == LONG


def test_exact_serialized_budget_can_fit_the_whole_table(tables, project, kb):
    def search(budget):
        return _search(tables[project], project, kb, query=MIDDLE, doc_filter="long.pdf", budget=budget)

    whole = search(60000)
    assert (json.loads(whole)["hits"][0]["text"] if project else _quotation(whole)) == LONG
    exact = len(whole.encode()) if project else len(whole)
    assert search(exact) == whole
    text, _ = _excerpt(search(exact - 1), project, LONG, [1])
    assert MIDDLE in text


def test_studio_only_reserves_a_receipt_when_issued(library, kb):
    engine, client, _ = library
    _one_chunk(engine)
    folder = engine.config.primary_dir / "Alpha" if kb == "primary" else engine.config.theory_dir
    _write_pdf(folder / "short.pdf", SHORT)
    assert not getattr(engine, f"sync_{kb}")().errors
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="苗圃登记核对")["id"]

    def search(call, budget=8192):
        data = call(
            f"search_{kb}",
            query=MIDDLE,
            mode="keyword",
            rerank=False,
            top_k=1,
            doc_filter="short.pdf",
            max_bytes=budget,
        )
        assert reading.size(data) <= budget and data.get("delivered_count") == 1, data
        return data

    reader = connection(client, studio, book, readonly=True)
    viewed = search(reader)
    assert "delivery_id" not in viewed and viewed["hits"][0]["text"] == SHORT
    assert search(reader, reading.size(viewed)) == viewed
    assert reader("get_research_brief")["delivery_count"] == 0

    writer = connection(client, studio, book)
    full = search(writer)
    assert full["delivery_id"] and full["hits"] == viewed["hits"]
    assert search(writer, reading.size(full)) == full
    clipped = search(writer, reading.size(full) - 1)
    assert clipped["delivery_id"] != full["delivery_id"] and clipped["hits"][0]["truncated"]
    brief = writer("get_research_brief")
    assert brief["delivery_count"] == 2
    received = {item["delivery_id"]: item["last"] for item in brief["recent"]}
    for data in (full, clipped):
        row = received[data["delivery_id"]]
        (hit,) = data["hits"]
        assert (row["offset"], row["length"]) == (hit["offset"], len(hit["text"]))
    studio.call("research/revoke")
    assert not writer(f"search_{kb}", query=MIDDLE)["authorized"]


def test_expansion_must_not_displace_the_second_result(tables, project, kb):
    raw = _search(
        tables[project],
        project,
        kb,
        query=MIDDLE,
        doc_filter="pair-",
        budget=4100 if project else 2200,
        top_k=2,
        group_by_source=True,
    )
    if project:
        data = json.loads(raw)
        assert data["selected_count"] == data["delivered_count"] == 2
        assert not data["next_cursor"] and not data["omitted_count"]
        excerpts = [(h["relative_path"], h["text"]) for h in data["hits"]]
    else:
        assert "入选 2 条，本次交付 2 条，预算省略 0 条" in raw
        names = re.findall(r"^### .*?\(`(.+?)`\)$", raw, re.M)
        texts = re.findall(r"^```text\n(.*?)\n```$", raw, re.M | re.S)
        excerpts = list(zip(names, texts, strict=True))
    assert len(excerpts) == 2 and {name for name, _ in excerpts} == set(PAIRS)
    assert all(MIDDLE in text and text in PAIRS[name] for name, text in excerpts)


def test_more_room_on_next_page_keeps_rank_and_expands_correct_table(tables, kb):
    tools = tables["Alpha"]
    opts = dict(query=MIDDLE, doc_filter="pair-", top_k=2, group_by_source=True)
    first = json.loads(_search(tools, "Alpha", kb, budget=2500, **opts))
    assert first["next_cursor"] and first["delivered_count"] == first["omitted_count"] == 1
    last = json.loads(_search(tools, "Alpha", kb, budget=8192, cursor=first["next_cursor"], **opts))
    assert last["offset"] == 1 and not last["next_cursor"] and last["omitted_count"] == 0
    head, tail = first["hits"] + last["hits"]
    assert {head["relative_path"], tail["relative_path"]} == set(PAIRS)
    assert not tail["truncated"] and tail["text"] == PAIRS[tail["relative_path"]]


def _denied(tools, **args):
    raw = tools["get_chunk_context"](**args)
    data = json.loads(raw)
    assert data["ok"] is False and "parts" not in data
    assert all(token not in raw for token in (HEADER, MIDDLE, NOTE, "另册记录"))


def test_continuation_cannot_switch_project_or_follow_a_replacement(tmp_path, project, kb):
    with _isolated(tmp_path) as engine:
        _one_chunk(engine)
        primary = engine.config.primary_dir / "Alpha"
        primary.mkdir()
        other = engine.config.primary_dir / "Beta"
        other.mkdir()
        for folder in (primary, other, engine.config.theory_dir):
            _write_pdf(folder / "long.pdf", LONG)
        assert not engine.sync_primary().errors and not engine.sync_theory().errors
        tools = _tools(project)
        raw = _search(
            tools, project, kb, query=MIDDLE, doc_filter="long.pdf", budget=2500 if project else 1500
        )
        _, args = _excerpt(raw, project, LONG, [1])
        cursor = _read(tools, args, budget=1800)["next_cursor"]
        assert cursor
        if kb == "primary":
            _denied(tools, **dict(args, project="Beta"))
            _denied(tools, **dict(args, kb="theory"))

        path = (primary if kb == "primary" else engine.config.theory_dir) / "long.pdf"
        replacement = tmp_path / "replacement.pdf"
        _write_pdf(replacement, _table(33, "另册记录，退回栏已经扣减。"))
        replacement.replace(path)
        assert not getattr(engine, f"sync_{kb}")().errors
        _denied(tools, **args)
        _denied(tools, **args, cursor=cursor)
        fresh = _search(tools, project, kb, query="另册记录", doc_filter=path.name)
        text = json.loads(fresh)["hits"][0]["text"] if project else _quotation(fresh)
        assert "另册记录" in text and NOTE not in text
