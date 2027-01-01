"""Compare a selected set without silently widening a read on retry."""

from __future__ import annotations

import json

import pymupdf
import pytest
from docx import Document

from paper_rag.research import reading
from tests.test_backup import library as library
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_compact_delivery import kb as kb
from tests.test_v27_compact_delivery import project as project
from tests.test_v27_pdf_structure import proceedings
from tests.test_v29_abstracts import document


def seed(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "短稿.md").write_text(
        "# 题名\n\n## 访谈\n\n原始工作计划。\n\n## 验收\n\n年度记录。\n\n## 访谈\n\n反例只在这里。", "utf8"
    )
    (root / "说明.txt").write_text("没有标题的记录。", "utf8")
    (root / "密集.md").write_text("\n\n".join(f"## 材料{n}\n\n第{n}组的数据。" for n in range(80)), "utf8")
    (root / "章节.md").write_text(
        "## 原则\n\n只限本组。\n\n### 例外\n\n另列反例。\n\n## 新章\n\n其他范围。", "utf8"
    )
    d = Document()
    for sec in ("程序", "核实", "程序"):
        d.add_heading(sec, level=1)
        d.add_paragraph(f"第{len(d.paragraphs)}部分的程序。")
    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "支出"
    table.cell(1, 1).text = "二十万元"
    d.save(root / "表格.docx")
    proceedings(root / "试验.pdf")
    document(root / "书签.pdf", ["开始", "概述"], ["第一部分的争议"], ["第二部分的争议"])
    with pymupdf.open(root / "书签.pdf") as d:
        d.set_toc([[1, "开始", 1], [1, "争议", 2], [1, "争议", 3]])
        d.saveIncr()
    document(root / "长章.pdf", *[["观测记录第" + str(j) + "页。"] for j in range(36)])
    with pymupdf.open(root / "长章.pdf") as d:
        d.set_toc([[1, "记录", 1]])
        d.saveIncr()


@pytest.fixture(scope="module")
def kit(tmp_path_factory):
    with _isolated(tmp_path_factory.mktemp("comparisons")) as e:
        seed(e.config.primary_dir / "Alpha")
        seed(e.config.theory_dir)
        other = e.config.primary_dir / "Beta"
        other.mkdir()
        (other / "短稿.md").write_text("# 未授权题目\n\n相邻项目不能交付。", "utf8")
        assert not e.sync_primary().errors and not e.sync_theory().errors
        yield {p: _tools(p) for p in (None, "Alpha")}


def batch(api, kb, docs, budget=8192, tool="get_document_outline"):
    args = dict(kb=kb, max_bytes=budget)
    if kb == "primary":
        args["project"] = "Alpha"
    args["documents" if tool == "get_document_outline" else "ranges"] = docs
    raw = api[tool](**args)
    reply = json.loads(raw) if isinstance(raw, str) else raw
    assert "未授权题目" not in str(reply) and "相邻项目" not in str(reply)
    assert reading.size(reply) <= budget and not reply.get("error"), str(reply)[:350]
    return reply


def read(api, kb, ranges, budget=8192):
    return batch(api, kb, ranges, budget, "read_document_excerpt")


def test_parallel_outlines_gaps_and_disambiguation_in_the_same_index_chunk(kit, project, kb):
    api = kit[project]
    got = batch(api, kb, ["短稿.md", "说明.txt", "表格.docx", "书签.pdf", "缺件.pdf"], budget=14000)
    a, b, c, d, bad = got["documents"]
    assert a["total"] == 4 and b["status"] == "no_headings" and bad["status"] == "error"
    assert [p["index"] for p in got["documents"]] == list(range(5))
    assert [s["section_index"] for s in a["sections"] if s.get("duplicate")] == [1, 3]
    assert [s["section_index"] for s in c["sections"] if s.get("duplicate")] == [0, 2]
    ranges = []
    for item, key, num in [(a, "访谈", 3), (c, "程序", 2), (d, "争议", 2)]:
        ranges.extend(
            [
                dict(item["document"], section_filter=key),
                dict(item["document"], section_filter=key, section_index=num),
            ]
        )
    ranges.extend(
        [
            dict(a["document"], section_filter="验收", section_index=3),
            dict(d["document"], section_filter="无此章"),
        ]
    )
    result = read(api, kb, ranges, 22000)
    assert result["partial"] and result["section_ranges"]
    assert [s["status"] for s in result["ranges"]] == ["error", "complete"] * 3 + ["error", "error"]
    assert all("同名" in result["ranges"][n]["error"] for n in (0, 2, 4))
    assert "反例只在这里" in str(result["parts"]) and "原始工作计划" not in str(result)
    assert "二十万元" in str(result["parts"]) and "第1部分" not in str(result)
    assert "第二部分的争议" in str(result) and "第一部分的争议" not in str(result)
    assert set(row["range_index"] for row in result["parts"]) == {1, 3, 5}
    for part in result["parts"]:
        source = result["ranges"][part["range_index"]]["source"]
        assert part["location"] and source["layout"] and source["revision"]
        assert all(ranges[part["range_index"]][k] == v for k, v in source.items())


def test_outline_per_item_continuations_distinct_from_sibling_editions(kit, project, kb):
    api = kit[project]
    first, other = batch(api, kb, ["密集.md", "短稿.md"], 3000)["documents"]
    assert first["status"] == "partial" and other["status"] == "complete"
    assert first["next_cursor"]
    wrong = batch(api, kb, [dict(other["document"], cursor=first["next_cursor"])])
    assert wrong["documents"][0]["status"] == "error"
    received = first["sections"].copy()
    while first["next_cursor"]:
        (first,) = batch(api, kb, [dict(first["document"], cursor=first["next_cursor"])], 4096)["documents"]
        assert first["offset"] == len(received) and first["sections"]
        received.extend(first["sections"])
    assert [i["section"] for i in received] == [f"材料{n}" for n in range(80)]
    assert [i["section_index"] for i in received] == list(range(80))


def test_long_chapter_next_start_cursor_and_subordinate_titles(kit, project):
    api = kit[project]
    a, b, c = batch(api, "theory", ["长章.pdf", "章节.md", "试验.pdf"], 22000)["documents"]
    assert "layout" in {t["origin"] for t in c["sections"]}
    selected = dict(a["document"], section_filter="记录", limit=16)
    x = read(
        api,
        "theory",
        [
            dict(b["document"], section_filter="原则"),
            selected,
            dict(c["document"], section_filter="第一章河道"),
        ],
        11000,
    )
    md = "".join(p.get("text", "") for p in x["parts"] if p["range_index"] == 0)
    assert "另列反例" in md and "其他范围" not in md
    chapter = "".join(p.get("text", "") for p in x["parts"] if p["range_index"] == 2)
    assert "核对里程" in chapter and "第二章桥梁" not in chapter
    got = []
    row = x["ranges"][1]
    got.extend(p["page_start"] for p in x["parts"] if p["range_index"] == 1 and not p["offset"])
    starts = []
    while row["status"] == "partial":
        if row["next_cursor"]:
            selected["cursor"] = row["next_cursor"]
        else:
            starts.append(row["next_start_chunk"])
            selected["start_chunk"] = row["next_start_chunk"]
            selected.pop("cursor", None)
        reply = read(api, "theory", [selected], 2400)
        assert "核对里程" not in str(reply) and "另列反例" not in str(reply)
        row = reply["ranges"][0]
        got.extend(p["page_start"] for p in reply["parts"] if not p["offset"])
        assert len(got) <= 36
    assert starts == [16, 32] and got == list(range(1, 37)) and row["status"] == "complete"


def test_eight_document_budget_and_spoofed_selectors(tmp_path, project):
    with _isolated(tmp_path) as e:
        folder = e.config.primary_dir / "Alpha"
        folder.mkdir()
        paths = []
        for n in range(8):
            name = f"调研{n}.md"
            paths.append(name)
            (folder / name).write_text("## 方法\n\n" + f"第{n}户未参与。" * 250, "utf8")
        assert not e.sync_primary().errors
        api = _tools(project)
        refs = batch(api, "primary", paths)
        assert len(refs["documents"]) == 8 and not refs["partial"]
        selected = [dict(r["document"], section_filter="方法") for r in refs["documents"]]
        first = read(api, "primary", selected)
        assert len(first["ranges"]) == 8 and all(r["status"] == "partial" for r in first["ranges"])
        assert {p["range_index"] for p in first["parts"]} == set(range(8))
        for i in range(8):
            assert any(f"第{i}户未参与。" in p["text"] for p in first["parts"] if p["range_index"] == i)
        item = selected[0]
        bad = read(
            api,
            "primary",
            [
                dict(item, **opts)
                for opts in (
                    {"project": "Beta"},
                    {"edition": "auto"},
                    {"section_index": True},
                    {"doc_filter": "X"},
                    {"start_chunk": -1},
                    {"chunk_index": 0},
                    {"page_start": 1},
                    {"layout": "stale"},
                )
            ],
        )
        assert not bad["parts"] and all(r["status"] == "error" for r in bad["ranges"])
        for wrong in (
            [dict(relative_path=paths[0], project="Beta")],
            [dict(relative_path=paths[0], edition="wrong")],
        ):
            assert batch(api, "primary", wrong)["documents"][0]["status"] == "error"
        params = dict(kb="primary", project="Alpha")
        for extra in (dict(documents=paths + paths), dict(documents=paths, relative_path=paths[0])):
            assert not json.loads(api["get_document_outline"](**params, **extra))["ok"]
        if project is None:
            assert not json.loads(api["get_document_outline"](kb="primary", documents=paths))["ok"]


def test_no_later_section_and_invalidated_cursor_on_document_swap(tmp_path):
    with _isolated(tmp_path) as e:
        f = e.config.theory_dir / "实验.md"
        f.write_text("## 记录\n\n" + "村里原话尚未核实。" * 500 + "\n\n## 笔记\n\n私人内容不能带出。", "utf8")
        assert not e.sync_theory().errors
        api = _tools(None)
        row = batch(api, "theory", [f.name])["documents"][0]
        request = dict(row["document"], section_filter="记录")
        r = read(api, "theory", [request], 1200)
        cursor = r["ranges"][0]["next_cursor"]
        assert cursor and "私人内容" not in str(r)
        other = read(api, "theory", [dict(request, section_filter="笔记")])
        assert other["ranges"][0]["missing"] and "私人内容" not in str(other)
        f.write_text("## 记录\n\n新的版本。", "utf8")
        assert not e.sync_theory().errors
        changed = read(api, "theory", [dict(request, cursor=cursor)])
        assert changed["ranges"][0]["status"] == "error" and not changed["parts"]


def test_identical_bookmarks_on_one_page_require_explicit_page_read(tmp_path):
    with _isolated(tmp_path) as e:
        path = e.config.theory_dir / "同页.pdf"
        document(path, ["始段", "另一观察点"])
        with pymupdf.open(path) as pdf:
            pdf.set_toc([[1, "数据", 1], [1, "数据", 1]])
            pdf.saveIncr()
        assert not e.sync_theory().errors
        api = _tools(None)
        (outline,) = batch(api, "theory", [path.name])["documents"]
        assert all(x["duplicate"] and x["precision"] == "page" for x in outline["sections"])
        data = read(api, "theory", [dict(outline["document"], section_filter="数据", section_index=0)])
        assert data["ranges"][0]["status"] == "error" and "同一页" in data["ranges"][0]["error"]
        assert not data["parts"]
