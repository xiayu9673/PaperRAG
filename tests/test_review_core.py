"""Non-destructive interview overlays, scope, versioning and a synthetic comparison set."""
from __future__ import annotations

import base64
import hashlib
import io
import sqlite3

import pytest
from docx import Document
from openpyxl import Workbook

from paper_rag.config import load_config, add_mounted_primary_project
from paper_rag.feedback import InputProblem
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.review_core import ReviewCore
from tests.test_rag_pipeline import (
    DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config,
)


@pytest.fixture
def review(tmp_path):
    path = _write_test_config(tmp_path)
    ext = tmp_path / "外部 资料"
    ext.mkdir()
    add_mounted_primary_project(path, "外部", ext)
    engine = DualKnowledgeEngine(load_config(path), embedder=DeterministicTestEmbedder(),
                                 reranker=DeterministicTestReranker())
    try:
        for p in ("甲", "乙"):
            (engine.config.primary_dir / p).mkdir(exist_ok=True, parents=True)
        yield ReviewCore(engine)
    finally:
        engine.close()


def write(core, text, name="访谈.txt", project="甲"):
    file = core.engine.config.resolve_primary_projects()[project] / name
    file.parent.mkdir(exist_ok=True, parents=True)
    if file.suffix == ".docx":
        doc = Document()
        for line in text.splitlines():
            doc.add_paragraph(line)
        doc.save(file)
    else:
        file.write_text(text, encoding="utf-8-sig")
    scope = dict(project=project, rel_path=name)
    initial = core.handle("open", scope)
    return file, dict(**scope, version=initial["version"]), initial["segments"]


def apply(core, body, target, state="approved", **params):
    return core.handle("decide", {**body, "id": target["id"], "status": state, **params})


@pytest.mark.parametrize("suffix", [".docx", ".txt", ".md", ".markdown"])
def test_turns_keep_answers_and_source_locations(review, suffix):
    content = (
        "说话人 1 00:03:21\n后来有人回去吗？\n发言人 2  00:03:35\n嗯。\n"
        "[00:03:42] 采访者：村里通知了吗？\n受访者 A03（00:04:01） 对。\n"
        "说话人 2 00:99:01\n二〇一八年……不对，应该是一九年吧。\n"
        "答 00:04:00 （沉默）\n答：方言词要保留。"
    )
    file, scope, segments = write(review, content, "原件" + suffix, "外部")
    old_bytes = file.read_bytes()
    assert [(s["speaker"], s["start"]) for s in segments[:4]] == [
        ("说话人 1", 201), ("发言人 2", 215), ("采访者", 222), ("受访者 A03", 241)
    ]
    assert segments[0]["end"] == 215 and segments[0]["inferred_end"]
    assert segments[0]["location"] == ("¶1-¶2" if suffix == ".docx" else "L1-L2")
    assert segments[1]["original"] == "嗯。" and segments[3]["original"] == "对。"
    assert segments[4]["time_warning"] and segments[5]["time_warning"]
    assert segments[6]["start"] is None
    review.handle("scan", scope)
    assert not review.handle("open", scope)["proposals"]
    review.handle("time", dict(scope, segment_id=segments[4]["id"], start=251.7, end=254))
    review.handle("check", dict(scope, segment_id=segments[4]["id"], checked=True))
    doc = review.handle("open", scope)
    assert doc["checked"] == 1 and doc["pending"] == 0
    assert doc["segments"][4]["start"] == 251.7
    assert doc["segments"][4]["end"] == 254
    assert file.read_bytes() == old_bytes
    with pytest.raises(InputProblem):
        review.handle("time", dict(scope, segment_id=segments[0]["id"], start=10, end=4))


def test_history_manual_review_repeated_terms_and_summary(review):
    text = "说话人 1 00:00:01\n🌇青何村、青何村，第二处没有把握。"
    file, scope, turns = write(review, text)
    raw = file.read_bytes()
    first = turns[0]
    patch = dict(segment_id=first["id"], type="entity", original="青何村",
                 suggestion="青河村", target="corrected", reason="词表匹配")
    with pytest.raises(InputProblem, match="多处"):
        review.handle("propose", dict(scope, **patch))
    patch.update(start=1)
    args = ("甲", file.name, scope["version"])
    with pytest.raises(InputProblem):
        review.add_proposals(*args, [patch, dict(patch, start=3)], "agent")
    assert review.handle("open", scope)["pending"] == 0
    assert review.add_proposals(*args, [dict(patch, status="approved")], "agent") == 1
    assert review.add_proposals(*args, [patch], "api") == 0
    assert not review.published("甲", file.name)
    doc = review.handle("open", scope)
    assert doc["pending"] == 1 and doc["checked"] == 0
    assert doc["segments"][0]["corrected"] == first["original"]
    proposal = doc["proposals"][0]
    assert proposal["status"] == "pending" and proposal["source"] == "agent"
    apply(review, scope, proposal, suggestion="清河村")
    review.handle("propose", dict(scope, segment_id=first["id"], original="何村",
                                  suggestion="合村", start=2, target="readable", type="text"))
    with pytest.raises(InputProblem, match="覆盖"):
        apply(review, scope, review.handle("open", scope)["proposals"][-1])
    review.store.upsert_annotation(kb="primary", project="甲", relative_path=file.name,
                                   ai_summary="旧的摘要", ai_summary_model="test", note="人工备注")
    review.handle("confirm", scope)
    pub = review.published("甲", file.name)
    assert pub["version"] == review.published_keys()[("甲", file.name)]
    assert pub["segments"][0]["corrected"] == "🌇清河村、青何村，第二处没有把握。"
    ann = review.store.get_annotation("primary", file.name, "甲")
    assert ann["ai_summary"] == "" and ann["note"] == "人工备注"
    apply(review, scope, proposal, "pending")
    assert review.handle("open", scope)["dirty"]
    assert review.published("甲", file.name)["version"] == pub["version"]
    review.handle("confirm", scope)
    assert review.published("甲", file.name)["version"] != pub["version"]
    review.handle("unconfirm", scope)
    assert not review.published("甲", file.name)
    history = review.export(dict(scope, format="md", target="history"))[1].decode()
    assert all(value in history for value in ("旧的摘要", "清河村", "词表匹配", "撤回校对稿"))
    assert not review.add_proposals(*args, [patch], "agent")
    assert file.read_bytes() == raw


def test_local_proposals_and_role_scope(review):
    file, scope, _ = write(review, "说话人 1：青何村过去,现在都叫青河村。\n说话人 2：试音。")
    second, scope_b, _ = write(review, "说话人 1：青何村。", name="第二份.md")
    _, scope_c, _ = write(review, "说话人 1：青何村。", project="乙")
    review.handle("term_add", dict(scope, canonical="青河村"))
    review.handle("term_add", dict(scope, canonical="A03", kind="speaker", alias="说话人 1"))
    assert review.handle("terms", scope_c)["terms"] == []
    assert review.handle("scan", scope_c)["added"] == 0
    assert review.handle("scan", scope_b)["added"] == 1
    assert review.handle("scan", scope)["added"] == 4
    assert review.handle("scan", scope)["added"] == 0
    doc = review.handle("open", scope)
    assert doc["pending"] == 4
    assert review.handle("approve_format", dict(scope, segment_id=doc["segments"][0]["id"]))["changed"] == 1
    updated = review.handle("open", scope)
    assert updated["pending"] == 3
    assert "过去,现在" in updated["segments"][0]["corrected"]
    assert "过去，现在" in updated["segments"][0]["readable"]
    for p in doc["proposals"]:
        if p["type"] != "format":
            apply(review, scope, p)
    final = review.handle("open", scope)
    assert final["segments"][0]["corrected_speaker"] == "A03"
    assert final["segments"][0]["corrected"].count("青河村") == 2
    assert final["segments"][1]["folded"] and final["segments"][1]["original"] == "试音。"
    assert review.handle("open", scope_b)["segments"][0]["corrected_speaker"] == "说话人 1"
    _, md = review.export(dict(scope, format="md", target="readable"))
    assert "已折叠" in md.decode() and "试音" not in md.decode()
    _, word = review.export(dict(scope, format="docx", target="corrected"))
    assert "试音。" in [p.text for p in Document(io.BytesIO(word)).paragraphs]
    assert set(file.parent.iterdir()) == {file, second}
    overview = review.engine.cleaning.get_workbench_overview()
    assert "rules" not in overview and "proposals" not in overview
    assert "青河村" not in str(overview)
    for action in ["list", "open", "terms", "term_delete", "scan", "confirm"]:
        with pytest.raises(InputProblem):
            review.handle(action, {})


def test_protection_and_public_facts(review):
    phrase = "嗯，我记得应该是2019年，不对，村里的说法是18年。"
    _, scope, turns = write(review, f"答：{phrase}")
    patches = [
        dict(type="format", original="应该", suggestion="", target="readable"),
        dict(type="format", original="2019", suggestion="2018", target="readable"),
        dict(type="format", original="不对", suggestion="没错", target="readable"),
        dict(type="fact", original="18年", suggestion="政策公布于2019年", evidence="示例公告 第2页"),
    ]
    for p in patches:
        review.handle("propose", dict(scope, segment_id=turns[0]["id"], **p))
    doc = review.handle("open", scope)
    assert all(not p["low_risk"] for p in doc["proposals"])
    with pytest.raises(InputProblem):
        review.handle("approve_format", dict(scope, segment_id=turns[0]["id"]))
    apply(review, scope, doc["proposals"][-1])
    current = review.handle("open", scope)["segments"][0]
    assert current["readable"] == current["corrected"] == phrase
    assert current["annotations"][0]["evidence"] == "示例公告 第2页"
    _, data = review.export(dict(scope, format="md", target="corrected"))
    assert "政策公布于2019年" in data.decode() and phrase in data.decode()

def test_long_recording_hours_metadata_and_ambiguous_timing(review):
    _, body, turns = write(review, (
        "受访者 01:03:21\n到村里以后。\n"
        "01:03:25 说话人 1\n谁通知的？\n"
        "**说话人 2** 01:04:00.200 - 01:04:23.800\n没有人通知。\n"
        "调查员 01:10:05-01:10:03 还有一件事。"
    ), name="长访谈.md")
    assert [t["speaker"] for t in turns] == ["受访者", "说话人 1", "说话人 2", "调查员"]
    assert turns[0]["start"] == 3801 and turns[0]["inferred_end"]
    assert turns[2]["start"] == 3840.2 and turns[2]["end"] == 3863.8
    assert not turns[2]["inferred_end"] and turns[3]["end"] is None
    assert turns[3]["time_warning"]
    assert review.handle("open", body)["segments"] == turns


@pytest.mark.parametrize("ext", ["xlsx", "csv"])
def test_glossary_import_and_integrity(review, ext):
    rows = [["标准写法", "已知错写", "类型", "核验依据"],
            ["青河村", "青何村、清河村", "地名", "县志"], ["村民理事会", "村民李事会", "机构", "公告"]]
    if ext == "xlsx":
        book = Workbook()
        for row in rows:
            book.active.append(row)
        stream = io.BytesIO()
        book.save(stream)
        raw = stream.getvalue()
    else:
        raw = "\n".join(",".join(row) for row in rows).encode("utf-8-sig")
    body = dict(project="甲", filename=f"词表.{ext}", base64=base64.b64encode(raw).decode())
    assert review.handle("term_import", body)["added"] == 3
    assert review.handle("term_import", body)["added"] == 0
    terms = review.handle("terms", body)["terms"]
    assert {t["alias"] for t in terms} == {"青何村", "清河村", "村民李事会"}
    with pytest.raises(InputProblem):
        review.handle("term_delete", dict(project="乙", id=terms[0]["id"]))
    with pytest.raises(InputProblem):
        review.handle("term_import", dict(body, base64="bad"))
    assert review.handle("term_delete", dict(body, id=terms[0]["id"]))["deleted"] == 1


def test_external_revision_rechecks_unique_old_suggestions_and_stops_old_jobs(review):
    file, scope, turns = write(review, "问：在哪里？\n答：青何村。\n答：村民李事会做的。")
    for original, suggestion, s in [("青何村", "青河村", turns[1]), ("李事会", "理事会", turns[2])]:
        review.handle("propose", dict(scope, segment_id=s["id"], type="entity",
                                      original=original, suggestion=suggestion))
    for p in review.handle("open", scope)["proposals"]:
        apply(review, scope, p)
    review.handle("confirm", scope)
    file.write_text("说明\n问：在哪里？\n答：青何村。\n答：青何村。\n答：村民李事会做的。", encoding="utf-8")
    assert review.handle("open", scope)["stale"]
    assert review.handle("list", scope)["files"][0]["stale"]
    with pytest.raises(InputProblem):
        review.published("甲", file.name)
    for action in ("scan", "confirm", "check"):
        with pytest.raises(InputProblem):
            review.handle(action, scope)
    with pytest.raises(InputProblem):
        review.export(dict(scope, target="corrected", format="md"))
    rebase = review.handle("rebase", scope)
    assert rebase["added"] == rebase["unmatched"] == 1
    updated = review.handle("open", scope)
    assert updated["version"] != scope["version"]
    assert not updated["confirmed"] and not updated["stale"]
    assert updated["pending"] == 1 and updated["proposals"][0]["original"] == "李事会"
    assert updated["segments"][-1]["corrected"] == "村民李事会做的。"
    with pytest.raises(InputProblem):
        review.add_proposals("甲", file.name, scope["version"], [], "api")
    _, history = review.export(dict(scope, version=updated["version"], target="history", format="md"))
    assert "旧稿记录" in history.decode() and "青河村" in history.decode()


def test_move_rename_delete_and_legacy_migration(tmp_path):
    cfg = load_config(_write_test_config(tmp_path))
    cfg.ensure_directories()
    (cfg.primary_dir / "甲").mkdir(exist_ok=True)
    with sqlite3.connect(cfg.studio_db_path) as db:
        db.execute("""CREATE TABLE cleaning_rules (id INTEGER PRIMARY KEY,project TEXT,rule_type TEXT,
            source_pattern TEXT,canonical_value TEXT,rationale TEXT,enabled INTEGER,confirmed_by_human INTEGER,
            created_at TEXT,updated_at TEXT)""")
        db.execute("""CREATE TABLE cleaning_proposals (id INTEGER PRIMARY KEY,project TEXT,relative_path TEXT,
            proposal_type TEXT,line_start INTEGER,line_end INTEGER,original_text TEXT,proposed_text TEXT,
            rationale TEXT,confidence REAL,status TEXT,created_by TEXT,created_at TEXT,reviewed_at TEXT)""")
        db.execute("INSERT INTO cleaning_rules VALUES(1,'甲','entity_glossary','青何村','青河村','依据',1,1,'a','a')")
    engine = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder(), reranker=DeterministicTestReranker())
    try:
        review = ReviewCore(engine)
        store = review.store
        _, scope, _ = write(review, "问：青何村？", name="内部/访谈.md")
        review.handle("term_add", dict(scope, kind="speaker", alias="问", canonical="调查员"))
        assert review.handle("scan", scope)["added"] == 2
        review.handle("confirm", scope)
        for src, dest in [("内部/访谈.md", "内部/记录.md"), ("内部", "资料")]:
            (cfg.primary_dir / "甲" / src).rename(cfg.primary_dir / "甲" / dest)
            if src.endswith(".md"):
                store.move_annotation("primary", "甲", src, dest)
            else:
                store.rename_sub_kb_references("primary", src, dest, "甲")
        assert review.published("甲", "资料/记录.md")
        (cfg.primary_dir / "甲").rename(cfg.primary_dir / "丙")
        store.rename_project_references("甲", "丙")
        assert review.published("丙", "资料/记录.md")
        assert review.handle("terms", {"project": "丙"})["terms"][0]["rel_path"] == "资料/记录.md"
        store.delete_sub_kb_references("primary", "资料", "丙")
        assert review.published_keys() == {}
        assert review.handle("terms", {"project": "丙"})["terms"][0]["canonical"] == "青河村"
        store.delete_project_references("丙")
        assert review.handle("terms", {"project": "丙"})["terms"] == []
    finally:
        engine.close()


def test_only_project_scope_and_unlinked_files(review, tmp_path):
    root = review.engine.config.primary_dir / "甲"
    for rel in ["../乙/访谈.txt", ".private/访谈.md", "/outside.txt", "文稿.oxr.md", "书.pdf"]:
        with pytest.raises((PermissionError, InputProblem)):
            review.handle("open", dict(project="甲", rel_path=rel))
    other = tmp_path / "访谈.txt"
    other.write_text("外部原件", encoding="utf-8")
    try:
        (root / "指向外部.txt").symlink_to(other)
    except OSError:
        return  # Some Windows runners lack link creation rights.
    with pytest.raises(PermissionError):
        review.handle("open", dict(project="甲", rel_path="指向外部.txt"))


def test_synthetic_benchmark_30_transcripts(review):
    """540 seeded known errors. No claim about untested natural interviews or model quality."""
    glossary = (
        ("青何村", "青河村", "地名"),
        ("村民李事会", "村民理事会", "机构"),
        ("骗区化", "片区化", "专业术语"),
        ("新合阵", "新河镇", "地名"),
        ("水力站", "水利站", "机构"),
        ("刘书计", "刘书记", "人名"),
    )
    for alias, canonical, kind in glossary:
        review.handle("term_add", dict(project="甲", canonical=canonical, alias=alias, kind=kind))
    protected = "嗯。我记得大概是二三十亩……不对，也可能是十五亩吧。当时没有准确地量过。（停顿）"
    chars = hits = expected = reported = 0
    for n in range(30):
        passages = []
        truth = set()
        for i in range(18):
            alias, canonical, _ = glossary[(n+i) % len(glossary)]
            tm = f"00:{i:02}:05"
            text = f"第{n}次访谈，{alias}的这件事情得从头说。" + protected * 5
            passages.append(f"说话人 2 {tm}\n{text}")
            truth.add((f"S{i+1:06d}", text.index(alias), alias, canonical))
        full = "\n".join(passages)
        chars += len(full)
        file, scope, _ = write(review, full, name=f"模拟访谈 {n}.txt")
        before = hashlib.sha256(file.read_bytes()).hexdigest()
        review.handle("scan", scope)
        result = review.handle("open", scope)
        assert all(seg["original"] == seg["corrected"] == seg["readable"] for seg in result["segments"])
        assert all(p["status"] == "pending" for p in result["proposals"])
        found = {(p["segment_id"], p["start"], p["original"], p["suggestion"])
                 for p in result["proposals"] if p["type"] == "entity"}
        expected += len(truth)
        hits += len(found & truth)
        reported += len(found)
        assert hashlib.sha256(file.read_bytes()).hexdigest() == before
    print(f"Synthetic review corpus: chars={chars}, annotated={expected}, detected={hits}, suggested={reported}")
    assert chars >= 100000 and expected == 540
    assert hits / expected >= .95 and hits / reported >= .90


def test_offline_history_is_private_and_cleared_on_removal(review):
    file, scope, _ = write(review, "研究者：这个地方叫什么？\n答：青何村。", project="外部")
    review.handle("term_add", dict(scope, canonical="青河村", alias="青何村"))
    review.handle("scan", scope)
    old_content = file.read_bytes()
    file.rename(file.with_name("模拟外部移走.txt"))
    assert review.history_paths("外部") == [file.name]
    body = dict(scope, target="history", format="md")
    assert "青河村" in review.export(body)[1].decode()
    with pytest.raises(InputProblem):
        review.export(dict(body, project="乙"))
    with pytest.raises(InputProblem):
        review.export(dict(body, target="readable"))
    review.store.delete_project_references("外部")
    assert review.history_paths("外部") == []
    with pytest.raises(InputProblem):
        review.export(body)
    assert file.with_name("模拟外部移走.txt").read_bytes() == old_content


def test_transaction_and_unseen_format_changes(review):
    path, scope, segments = write(review, "答：村里商量,镇上也谈,再找相关负责人。")
    segment = segments[0]
    prop = dict(segment_id=segment["id"], original=",", suggestion="，",
                target="readable", type="format", start=4)

    def fail(_):
        raise InputProblem("模拟任务断点提交失败")

    with pytest.raises(InputProblem, match="断点提交失败"):
        review.add_proposals("甲", path.name, scope["version"], [prop], "api", checkpoint=fail)
    assert review.handle("open", scope)["pending"] == 0
    review.handle("propose", {**scope, **prop})
    shown = review.handle("open", scope)["proposals"]
    review.handle("propose", {**scope, **prop, "start": 9})
    with pytest.raises(InputProblem, match="重新预览"):
        review.handle("approve_format", dict(scope, segment_id=segment["id"], ids=[shown[0]["id"]]))
    state = review.handle("open", scope)
    assert state["pending"] == 2
    ids = [p["id"] for p in state["proposals"]]
    assert review.handle("approve_format", dict(scope, segment_id=segment["id"], ids=ids))["changed"] == 2


def test_word_import_excludes_comments_and_preserves_table(review):
    doc = Document()
    p = doc.add_paragraph("访谈员 00:00:20")
    doc.add_comment(p.runs[0], text="批注中的内部编号", author="研究者")
    doc.add_paragraph("请问这里是哪里？")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "访谈记录表格"
    doc.core_properties.title = "隐藏元数据"
    path = review.engine.config.primary_dir / "甲" / "有批注.docx"
    doc.save(path)
    d = review.handle("open", {"project": "甲", "rel_path": path.name})
    assert d["segments"][0]["original"] == "请问这里是哪里？"
    assert "访谈记录表格" in str(d)
    assert "批注中的内部编号" not in str(d) and "隐藏元数据" not in str(d)


def test_fact_requires_source_and_reports_are_scoped(review):
    _, scope, turns = write(review, "答：我记得大概是那年吧。")
    review.handle("propose", dict(scope, segment_id=turns[0]["id"], type="fact",
                                  original="那年", suggestion="公告于次年公布，需核验。"))
    item = review.handle("open", scope)["proposals"][0]
    with pytest.raises(InputProblem, match="出处"):
        apply(review, scope, item)
    apply(review, scope, item, evidence="公开公告 2020 年第 1 号")
    state = review.handle("open", scope)
    assert state["segments"][0]["annotations"][0]["evidence"] == "公开公告 2020 年第 1 号"
    assert state["segments"][0]["corrected"] == "我记得大概是那年吧。"
    for project in ("甲", "乙"):
        review.store.save_ai_report(kb="primary", project=project, writing_advice=project)
        review.store.save_ai_report(kb="primary", project=project, report_type="gap_progress")
    review.store.save_ai_report(kb="all", writing_advice="全局")
    assert [r["writing_advice"] for r in review.store.list_project_reports("甲")] == ["甲"]
    assert review.handle("list", scope)["counts"]["reports"] == 1
    assert not review.store.list_project_reports("")


def test_word_export_preserves_original_and_valid_xml_characters(review):
    file, scope, turns = write(review, "问：核对\x08专名\t𠀀村。\n答：青何村。")
    original = file.read_bytes()
    review.handle("propose", dict(scope, segment_id=turns[0]["id"], original="专名",
                                  suggestion="村名", target="corrected", type="text"))
    for target in ("corrected", "readable", "history"):
        _, data = review.export(dict(scope, format="docx", target=target))
        paragraphs = [p.text for p in Document(io.BytesIO(data)).paragraphs]
        assert any("核对�专名\t𠀀村" in line for line in paragraphs)
        _, md = review.export(dict(scope, format="md", target=target))
        assert "核对\x08专名\t𠀀村" in md.decode()
    assert file.read_bytes() == original and review.handle("open", scope)["segments"] == turns
