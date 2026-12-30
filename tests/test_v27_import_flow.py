"""HTTP import rehearsal with fictitious local material, no production profile."""

from __future__ import annotations

import base64
import json
from zipfile import ZipFile

import pytest

from paper_rag.config import load_config
from tests.test_backup import archive_path, library as library, restore, run
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection

PREVIEW = "research/import-preview"
COMMIT = "research/import-commit"
UNDO = "research/import-undo"
QUOTE = "原名为青何村。"
SOURCE = dict(kb="primary", relative_path="地方纪要.md", edition="original")
ALIAS = "虚构原名甲"
SOURCES = f"来源编号,真实姓名,匿名代号,资料库,相对路径\nD1,{ALIAS},某受访者,一手资料库,甲.txt\n"
ANONYMOUS = "来源编号,资料库,相对路径\nD1,一手资料库,甲.txt\n"
MEMO = dict(kind="checkpoint", title="回听", statement="复核同音字。")


def file(name, content):
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False)
    return dict(name=name, data=base64.b64encode(content.encode()).decode("ascii"))


def claim(**extra):
    return dict(kind="paraphrase", title="村名沿革", statement="村民提到一个旧称。", work="甲稿",
                paragraph="2", excerpt="村民提到", note_id="4", decision="accepted", approved=True,
                locators=[dict(SOURCE, quote=QUOTE, role="支持", **extra)])


def preview(s, book, *rows):
    return s.call(PREVIEW, book=book, files=[file("底稿.json", list(rows))])


def selection(p, *indices):
    return dict(ticket=p["ticket"], confirmed=True,
                ids=[p["rows"][i]["id"] for i in indices or range(len(p["rows"]))])


def setup_book(library):
    engine, client, _ = library
    (engine.config.primary_dir / "Alpha" / "地方纪要.md").write_text("# 地方纪要\n\n" + QUOTE, encoding="utf-8")
    assert not engine.sync_primary().errors
    s = Studio(client, engine.config)
    return s, s.call("research/create", title="地方记忆", works=["甲稿"])["id"]


def test_preview_is_read_only_commit_is_selected_and_retry_adds_only_missing(library):
    engine, client, _ = library
    s, book = setup_book(library)
    approved = s.save("地方纪要.md", QUOTE, edition="original", memo="原有批注")
    table = "文件\t当前稿脚注\t段落开头\t来源编号\t版本\t编号口径\t定位值\n甲稿\t3\t某受访者回忆\tD1\t原件\t原稿片段\t0\n"
    files = [file("匿名.csv", ANONYMOUS), file("对照.csv", SOURCES), file("表.tsv", table),
             file("底稿.json", [claim(), MEMO])]
    before = engine.studio_store._conn.total_changes
    p = s.call(PREVIEW, book=book, files=files)
    assert engine.studio_store._conn.total_changes == before
    assert ALIAS not in str(p) and len(p["rows"]) == 3
    lead, verified, memo = p["rows"]
    assert lead["status"] == "range" and lead["locators"][0]["relative_path"] == "甲.txt"
    assert verified["status"] == "verified" and memo["status"] == "unresolved"
    assert not s.call("research/brief", book=book)["entries"]
    for change in (dict(confirmed=False), dict(ids=[]), dict(ids=["0" * 64]),
                   dict(ids=[verified["id"], verified["id"]])):
        assert not s.request(COMMIT, book=book, **(selection(p) | change)).is_success
    assert not s.call("research/brief", book=book)["entries"]
    first = s.call(COMMIT, book=book, **selection(p, 1))
    assert (first["added"], first["skipped"], first["failed"]) == (1, 2, 0)
    second = s.call(COMMIT, book=book, **selection(p))
    assert (second["added"], second["reused"], second["failed"]) == (2, 1, 0)
    again = s.call(PREVIEW, book=book, files=files)
    assert all(r["duplicate"] for r in again["rows"])
    assert s.call(COMMIT, book=book, **selection(again))["reused"] == 3
    state = s.call("research/brief", book=book)
    assert ALIAS not in str(state) and len(state["entries"]) == 3
    assert all(r["decision"] == "ai_proposed" and not r["history"] for r in state["entries"])
    by_file = {r["origin"]["file"]: r for r in state["entries"] if r["kind"] == "paraphrase"}
    assert by_file["底稿.json"]["references"][0]["quote"] == QUOTE
    assert by_file["表.tsv"]["leads"][0]["source_key"] == "D1"
    assert not by_file["表.tsv"]["references"]
    assert not s.request("research/decision", book=book, entry_id=by_file["表.tsv"]["id"],
                         confirmed=True, decision="accepted", request_id="unsafe").is_success
    assert s.call("query")["total"] == 1
    assert s.call("resolve", id=approved)["item"]["memo"] == "原有批注"
    read = connection(client, s, book, readonly=True)
    assert not read("get_research_brief")["entries"]


def test_ticket_and_explicit_project_cannot_cross_scopes(library):
    engine, client, _ = library
    beta = engine.config.primary_dir / "Beta"
    beta.mkdir()
    (beta / "地方纪要.md").write_text("同名异件，限另一项目。", encoding="utf-8")
    assert not engine.sync_primary().errors
    s, book = setup_book(library)
    other = Studio(client, engine.config, "Beta")
    b = other.call("research/create", title="别项")["id"]
    another = s.call("research/create", title="另一篇")["id"]
    p = preview(s, book, claim())
    assert not s.request(COMMIT, book=another, **selection(p)).is_success
    assert not other.request(COMMIT, book=b, **selection(p)).is_success
    assert not s.request(PREVIEW, book=book, files=[dict(name="甲.txt", path="甲.txt")]).is_success
    bad = preview(s, book, claim(project="Beta"), dict(MEMO, project="Beta"))
    assert not bad["rows"] and bad["warnings"]
    assert "同名异件" not in str(bad)
    assert not other.call("research/brief", book=b)["entries"]
    assert not s.call("research/brief", book=another)["entries"]
    assert not s.call("research/brief", book=book)["entries"]


def test_prefix_cross_segment_and_external_hints_are_never_proof(library):
    s, book = setup_book(library)
    verified = preview(s, book, claim())["rows"][0]["locators"][0]
    old = verified["current_revision"]
    p = preview(s, book,
                claim(revision=old[:14], status="verified", verified=True),
                claim(revision=old, basis="原稿片段", range="0–1"),
                claim(revision=old, proof="0" * 64),
                dict(MEMO, locators=[dict(kb="primary", relative_path="../Beta/甲.txt", quote=QUOTE)]))
    assert len(p["rows"]) == 2 and len(p["rows"][0]["locators"]) == 3
    assert all(loc["status"] != "verified" for loc in p["rows"][0]["locators"])
    assert all(row["status"] != "verified" for row in p["rows"])
    assert p["rows"][-1]["status"] == "unresolved"
    assert s.call(COMMIT, book=book, **selection(p))["added"] == 2
    state = s.call("research/brief", book=book)
    for row in state["entries"]:
        assert row["leads"] and not row["references"] and row["decision"] == "ai_proposed"
    assert s.call("query")["total"] == 0


def test_source_replaced_after_preview_only_changed_row_fails(library):
    engine, _, _ = library
    s, book = setup_book(library)
    p = preview(s, book, claim(), MEMO)
    path = engine.config.primary_dir / "Alpha" / "地方纪要.md"
    raw = path.read_bytes()
    path.write_bytes(raw.replace(QUOTE.encode(), "原名为青禾村。".encode()))
    assert not engine.sync_primary().errors
    result = s.call(COMMIT, book=book, **selection(p))
    assert (result["failed"], result["added"]) == (1, 1)
    only, = s.call("research/brief", book=book)["entries"]
    assert only["kind"] == "checkpoint"
    path.write_bytes(raw)
    assert not engine.sync_primary().errors
    fresh = preview(s, book, claim(), MEMO)
    assert [x["duplicate"] for x in fresh["rows"]] == [False, True]
    resumed = s.call(COMMIT, book=book, **selection(fresh))
    assert (resumed["added"], resumed["reused"], resumed["failed"]) == (1, 1, 0)
    assert len(s.call("research/brief", book=book)["entries"]) == 2


@pytest.mark.parametrize("light", [False, True])
def test_restore_then_undo_protects_edited_and_rejected_rows_and_existing_excerpt(library, light):
    engine, client, _ = library
    s, book = setup_book(library)
    existing = s.save("地方纪要.md", QUOTE, edition="original", memo="保留私人批注")
    files = [file("底稿.json", [claim(), MEMO, dict(MEMO, title="另核")]), file("来源.csv", SOURCES)]
    p = s.call(PREVIEW, book=book, files=files)
    assert s.call(COMMIT, book=book, **selection(p))["added"] == 3
    saved = {row["title"]: row["id"] for row in s.call("research/brief", book=book)["entries"]}
    for title, decision, changes in (("村名沿革", "accepted", {"edits": dict(statement="仅一人提及旧称。")}),
                                     ("回听", "rejected", {})):
        s.call("research/decision", book=book, entry_id=saved[title], decision=decision, confirmed=True,
               request_id=decision, **changes)
    assert not s.request(UNDO, book=book, batch=p["batch"], confirmed=False).is_success
    assert s.call("query")["total"] == 1
    archive = run(client, "create", light=light)
    with ZipFile(archive_path(archive)) as z:
        content = b"".join(z.read(n) for n in z.namelist())
        assert ALIAS.encode() not in content and p["ticket"].encode() not in content
    restore(client, archive)
    s = Studio(client, load_config(engine.config.config_path))
    assert not s.request(COMMIT, book=book, **selection(p)).is_success
    state = s.call("research/brief", book=book)
    assert state["batches"][0]["protected"] == 2 and len(state["entries"]) == 3
    result = s.call(UNDO, book=book, batch=p["batch"], confirmed=True)
    assert (result["removed"], result["protected"]) == (1, 2)
    rows = {row["title"]: row for row in s.call("research/brief", book=book)["entries"]}
    assert set(rows) == {"村名沿革", "回听"} and rows["回听"]["decision"] == "rejected"
    decided = rows["村名沿革"]
    assert decided["statement"] == "仅一人提及旧称。" and decided["decision"] == "accepted"
    assert decided["original"]["statement"] == claim()["statement"]
    assert decided["references"][0]["linked_id"] == existing
    assert s.call("resolve", id=existing)["item"]["memo"] == "保留私人批注"
    fresh = s.call(PREVIEW, book=book, files=files)
    assert [r["duplicate"] for r in fresh["rows"]] == [True, True, False]


def test_confirmed_quote_withdrawn_between_preview_and_commit_needs_new_evidence(library):
    from tests.test_review_pipeline import approve, post

    _, client, _ = library
    s, book = setup_book(library)
    data = approve(client)
    post(client, "confirm", data)
    source = dict(kb="primary", relative_path="甲.txt", edition="confirmed", quote="原来叫青河村。")
    raw = dict(source, edition="original", quote="原来叫青何村。")
    p = preview(s, book, dict(claim(), locators=[source]), dict(MEMO, locators=[raw]))
    assert [r["status"] for r in p["rows"]] == ["verified", "source"]
    post(client, "unconfirm", data)
    result = s.call(COMMIT, book=book, **selection(p, 0))
    assert (result["failed"], result["added"]) == (1, 0)
    assert not s.call("research/brief", book=book)["entries"]
    fresh = preview(s, book, dict(claim(), locators=[source]))
    assert fresh["rows"][0]["status"] == "unresolved"


def test_identity_table_without_source_paths_never_becomes_a_research_statement(library):
    s, book = setup_book(library)
    markdown = f"""## 对照表
|来源编号|真实姓名|匿名代号|
|---|---|---|
|D1|{ALIAS}|受访者甲|

## 身份映射
受访者甲 = {ALIAS}
### 内部说明
{ALIAS} [D1@原稿片段1]

## 论点
受访者甲，真实姓名：{ALIAS}。
受访者甲提到旧称。[D1@原稿片段0]
"""
    json_rows = [dict(MEMO, 真实姓名=ALIAS), dict(MEMO, statement=f"实名：{ALIAS}"),
                 dict(MEMO, locators=[dict(SOURCE, quote=f"真实姓名：{ALIAS}")])]
    p = s.call(PREVIEW, book=book, files=[file("底稿.md", markdown), file("清单.json", json_rows),
                                         file("书目.csv", "作者姓名,类型,内容\n林某,论点,普通书目可保留\n")])
    assert ALIAS not in str(p) and "真实姓名" not in str(p)
    assert len(p["rows"]) == 2 and p["rows"][0]["kind"] == "claim"
    assert p["warnings"] and p["rows"][1]["statement"] == "普通书目可保留"
    assert p["rows"][0]["locators"][0]["source_key"] == "D1"
    assert s.call(COMMIT, book=book, **selection(p))["added"] == 2
    assert ALIAS not in str(s.call("research/brief", book=book))
