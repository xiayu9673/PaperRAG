"""Verify that overview scope is applied before walking folders, joins or reading titles."""

from __future__ import annotations

import json

import pytest

from paper_rag import parsers
from paper_rag.research import reading
from paper_rag.research.catalog import Catalog
from paper_rag.research.tools import Local
from tests.test_backup import library as library
from tests.test_research_scope import scoped as scoped
from tests.test_research_verification import confirm
from tests.test_review_core import review as review
from tests.test_review_core import write
from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_compact_delivery import project as project


@pytest.fixture
def stats(tmp_path):
    with _isolated(tmp_path) as e:
        root = e.config.primary_dir
        for p in (
            "Alpha/田_%/甲",
            "Alpha/田_%/乙",
            "Alpha/田_%/空目录",
            "Alpha/田2X/甲",
            "Alpha/05_阶段学术成果",
            "Beta/田_%",
            "Beta/别的项目",
        ):
            (root / p).mkdir(parents=True)
        for p in ("田_%/甲/日志", "田_%/直存", "田2X/甲/野外", "05_阶段学术成果/论文初稿"):
            (root / "Alpha" / (p + ".txt")).write_text("一份虚构资料。", encoding="utf8")
        (root / "Beta/别的项目/另一个项目.md").write_text("仅供跨项目负对照。", encoding="utf8")
        for n in range(12):
            (root / "Alpha/田_%/乙" / f"受访者{n:02}.md").write_text(f"第 {n} 次问询。", encoding="utf8")
        (e.config.theory_dir / "期刊").mkdir()
        (e.config.theory_dir / "期刊/理论.txt").write_text("理论研究", encoding="utf8")
        assert not e.sync_theory().errors and not e.sync_primary().errors
        db = e.studio_store
        for proj, folder in (("Alpha", "田_%/甲"), ("Alpha", "田2X"), ("Beta", "田_%")):
            db.add_gap(kb="primary", project=proj, sub_kb=folder, title="待查私有说明")
        db.upsert_annotation(
            kb="primary",
            project="Alpha",
            relative_path="田_%/直存.txt",
            title="标题不应展开",
            note="内部笔记",
        )
        yield e


def invoke(fn, **opts):
    data = json.loads(fn(**opts))
    assert not data.get("error"), str(data)[:250]
    assert reading.size(data) <= opts.get("max_bytes", 8192)
    assert not any(t in str(data) for t in ("待查私有说明", "另一个项目", "内部笔记", "标题不应展开"))
    return data


def test_summary_limited_before_any_other_project_or_subtree_is_opened(stats, project, monkeypatch):
    engine = stats
    fn = _tools(project)["list_kb_overview"]

    def forbidden(*args, **kwargs):
        pytest.fail("compact overview must not build Studio's full tree")

    monkeypatch.setattr(engine, "get_studio_overview", forbidden)
    original = parsers.is_indexable_file
    seen = set()

    def track(path):
        seen.add(path)
        assert "田_%" in path.parts and "Alpha" in path.parts
        return original(path)

    monkeypatch.setattr(parsers, "is_indexable_file", track)
    inspect = Catalog.inspect

    def check(cat, name, *args):
        assert cat.project == "Alpha" and name.startswith("田_%/")
        return inspect(cat, name, *args)

    monkeypatch.setattr(Catalog, "inspect", check)
    opts = dict(project="Alpha", sub_kb="田_%")
    data = invoke(fn, detail="brief", **opts)
    assert len(seen) == 14 and "theory" not in data
    assert "受访者" not in str(data) and not data["partial"]
    item = data["primary"]
    assert item["open_gaps"] == 1
    assert item["files"] == item["sources"] == item["default_searchable"] == item["searchable_sources"] == 14
    assert sum(item["by_type"].values()) == 14
    folders = invoke(fn, detail="folders", **opts)["folders"]
    assert {i["folder"]: i["files"] for i in folders} == {
        "田_%": 1,
        "田_%/甲": 1,
        "田_%/乙": 12,
        "田_%/空目录": 0,
    }
    assert sum(i["open_gaps"] for i in folders) == 1
    assert folders[0]["direct_only"]


def test_general_overview_preserves_default_and_budgets_drafts_and_gaps(stats):
    fn = _tools(None)["list_kb_overview"]
    old = json.loads(fn(project="Alpha"))
    assert old["primary"]["project_count"] == 1 and "另一个项目" not in str(old)
    assert old["summary"]["primary_file_count"] == 16 and old["primary"]["projects"][0]["project"] == "Alpha"
    data = invoke(fn, detail="brief", project="Alpha")
    assert data["primary"]["by_type"]["working_draft"] == 1
    assert data["primary"]["default_searchable"] == 15 and data["primary"]["open_gaps"] == 2
    assert data["theory"]["sources"] == 1 and "直存" not in str(data)
    all_projects = invoke(fn, detail="brief", kb="primary")
    assert "theory" not in all_projects
    assert all_projects["project_count"] == 2 and all_projects["primary"]["open_gaps"] == 3
    assert all_projects["primary"]["sources"] == 17 and "Beta" not in str(all_projects)
    for args in [
        dict(detail="brief", sub_kb="田_%"),
        dict(detail="files", kb="primary"),
        dict(detail="brief", project=" "),
        dict(detail="issues", kb="primary", project="不存在"),
    ]:
        assert not json.loads(fn(**args))["ok"]


def test_file_cursor_binds_exact_scope_and_version(stats, project):
    fn = _tools(project)["list_kb_overview"]
    opts = dict(project="Alpha", detail="files", kb="primary", sub_kb="田_%/乙", max_bytes=1024)
    part = invoke(fn, **opts)
    all_files = []
    cursor = part["next_cursor"]
    assert cursor
    while True:
        assert part["offset"] == len(all_files) and part["total"] == 12
        all_files.extend(r["relative_path"] for r in part["files"])
        if not part["next_cursor"]:
            break
        part = invoke(fn, **opts, cursor=part["next_cursor"])
    assert len(set(all_files)) == 12
    for kw in [dict(sub_kb="田_%"), dict(project="Beta"), dict(detail="issues"), dict(detail="brief")]:
        response = json.loads(fn(**(opts | kw), cursor=cursor))
        assert not response.get("ok", True) and "files" not in response
    path = stats.config.primary_dir / "Alpha" / all_files[0]
    path.write_text("这份文件已经变更，尚未同步。", "utf8")
    assert not json.loads(fn(**opts, cursor=cursor))["ok"]
    path.unlink()
    (path.parent / "新资料.txt").write_text("新增资料", "utf8")
    data = invoke(fn, **(opts | dict(detail="brief")))
    assert data["partial"]
    assert data["primary"]["files"] == 12 and data["primary"]["pending_sync"] == 2
    assert data["primary"]["issues"] == {"missing_file": 1, "not_indexed": 1}
    issues = invoke(fn, **(opts | dict(detail="issues")))
    assert len(issues["issues"]) == 2


def test_missing_empty_theory_and_invalid_folders(stats, project):
    fn = _tools(project)["list_kb_overview"]
    opts = dict(detail="files", project="Alpha")
    for folder, cause in (("期刊", "no_directory"), ("田_%/空目录", "empty")):
        data = invoke(fn, sub_kb=folder, **opts)
        assert data["empty_reason"] == cause and not data["files"]
        assert "理论.txt" not in str(data)
        summary = invoke(fn, detail="brief", project="Alpha", sub_kb=folder)
        assert summary["empty_reason"] == cause and summary["folder"] == folder
        if folder == "期刊":
            assert "理论库有同名目录" in summary["next_action"] and "理论.txt" not in str(summary)
    args = dict(project="Alpha", detail="brief")
    for update in [
        dict(kb="primary", topic="期刊"),
        dict(kb="theory", sub_kb="田_%"),
        dict(topic=".."),
        dict(sub_kb="/"),
        dict(topic=".tmp"),
        dict(detail="auto", topic="期刊"),
        dict(detail="files"),
        dict(max_bytes=1023),
    ]:
        assert not json.loads(fn(**(args | update)))["ok"]
    linked = stats.config.primary_dir / "Alpha" / "外部"
    try:
        linked.symlink_to(stats.config.primary_dir / "Beta", target_is_directory=True)
    except OSError:
        return
    blocked = json.loads(fn(**opts, sub_kb="外部"))
    assert not blocked["ok"] and "另一个项目" not in str(blocked)


def test_overview_reports_stale_raw_incomplete_and_confirmed_without_body(scoped):
    s = scoped
    write(s.core, "说话人 1 00:00:01 尚待复核的材料。", "访谈.txt")
    original, other, _ = write(s.core, "说话人 1 00:00:02 第二份材料。", "底本.txt")
    assert not s.engine.sync_primary().errors
    confirm(s, other)
    call = Local(s, write=False)
    args = dict(detail="brief", kb="primary")
    data = call("list_kb_overview", args)
    assert data["primary"]["by_type"] == {"raw_transcript": 1, "cleaned_transcript": 1}
    assert "第二份" not in str(data)
    store = s.engine.primary_store
    with store._lock, store._conn:
        store._conn.execute("DELETE FROM chunks_fts")
    state = call("list_kb_overview", args)
    assert state["primary"]["issues"]["incomplete_index"] == 1
    assert state["primary"]["searchable_sources"] == 1 and state["partial"]
    original.write_text("新版材料。", "utf8")
    state = call("list_kb_overview", args)
    assert state["primary"]["issues"]["changed"] == 1
    assert state["primary"]["searchable_sources"] == 0


def test_large_folder_check_revalidates_leaf_change_on_return(stats, monkeypatch):
    e = stats
    folder = e.config.primary_dir / "Alpha" / "批次"
    folder.mkdir()
    for i in range(75):
        (folder / f"{i:03}.txt").write_text("日常巡查。", "utf8")
    assert not e.sync_primary().errors
    fn = _tools(None)["list_kb_overview"]
    args = dict(detail="brief", project="Alpha", sub_kb="批次")
    assert invoke(fn, **args)["primary"]["default_searchable"] == 75
    old = Catalog.prepare_original

    def preflight(cat, rel, parents):
        result = old(cat, rel, parents)
        if rel == "批次/074.txt":
            (folder / "000.txt").write_text("已经更换材料。", "utf8")
        return result

    monkeypatch.setattr(Catalog, "prepare_original", preflight)
    invalid = json.loads(fn(**args))
    assert not invalid.get("ok", True) and "primary" not in invalid


def test_scoped_review_counts_exclude_private_notes_and_keep_published_status(scoped):
    from tests.test_review_core import apply
    from tests.test_v29_decisions import add, proposal

    s = scoped
    _, body, turns = write(s.core, "说话人 1 00:00:02 北桥责任站管护了六户。", "统计/讨论.txt")
    assert not s.engine.sync_primary().errors
    add(s.core, body, proposal(turns[0], "北桥", "东桥"), proposal(turns[0], "六户", "户籍表待核", "fact"))
    proposals = s.core.handle("open", body)["proposals"]
    apply(s.core, body, next(r for r in proposals if r["type"] == "fact"), "unverified", note="私人待核底稿")
    data = Local(s)("list_kb_overview", dict(detail="brief", sub_kb="统计"))
    assert data["primary"]["pending_proposals"] == data["primary"]["unverified_notes"] == 1
    assert data["primary"]["open_gaps"] == 0 and not data["partial"]
    assert "私人待核" not in str(data)
    issues = Local(s)("list_kb_overview", dict(detail="issues", sub_kb="统计"))
    assert "户籍表" not in str(issues) and "北桥" not in str(issues)
    assert issues["issues"][0]["issues"] == ["review"]


def test_project_overview_pairs_scan_sidecar_and_never_reads_primary_body(library):
    from tests.test_evidence_workbench import Studio
    from tests.test_research_notebook import connection

    e, client, _ = library
    ui = Studio(client, e.config)
    book = ui.call("research/create", title="查阅范围")["id"]
    call = connection(client, ui, book)
    overview = call("list_kb_overview", detail="brief", kb="theory")
    docs = overview["theory"]
    assert docs["files"] == 2 and docs["sources"] == 1 and docs["searchable_sources"] == 1
    assert "primary" not in overview and "县志" not in str(overview)
    assert "delivery_id" not in overview
    detail = call("list_kb_overview", detail="files", kb="theory")
    assert len(detail["files"]) == 2 and sum(bool(r.get("derived")) for r in detail["files"]) == 1
    assert all(
        value not in str(detail)
        for value in ("水渠档案记载", "source-secret", "private-audio", "模拟研究资料")
    )
