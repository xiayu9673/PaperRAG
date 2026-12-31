"""Offline type suggestions and human decisions use only synthetic inputs."""
import io
import json
from pathlib import Path
import sqlite3

from docx import Document
import pytest
from starlette.testclient import TestClient

from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.materials import classify, inspect_upload
from paper_rag.studio_db import StudioStore
from paper_rag.web_server import create_app
from tests.test_review_pipeline import make_engine
from tests.test_rag_pipeline import _write_test_config

TEXT = "说话人 1 00:00:01\n您参与过修渠吗？\n说话人 2 00:00:05\n嗯，参与过。"
PREVIEW, UPLOAD = "/api/file/classify","/api/file/upload"


@pytest.mark.parametrize("content,expected", [
    (TEXT,"interview"),
    ("**问：** 谁去过？\n**答：** 我去过。","interview"),
    ("采访者：请介绍一下。\n受访者：嗯。","interview"),
    ("Q: Did you go?\nA: Yes.","interview"),
    ("[00:01:03] 调查员：之后呢？\n[00:01:06] 受访者 A03：我记得是春天。","interview"),
    ("甲：您怎么看？\n乙：不清楚。\n甲：村里通知过吗？","interview"),
    ("会议纪要\n时间：10:00\n地点：会议室\n参会人员：甲、乙\n会议决定：做好记录。","minutes"),
    ("# 田野日记\n我记得这件事，当时天气很好。","fieldnote"),
    ("2025 年度工作总结\n工作成效\n下一步工作","report"),
    ("关于印发工作规程的通知\n特此通知","policy"),
    ("访谈提纲\n问：做了什么？\n答：待填","unknown"),
    ("会议纪要\n问：请问？\n答：好。","unknown"),
    ("日期：9月\n时间：09:42\n地点：操场\n姓名：甲","unknown"),
    ("一个没有发言标记的普通段落","unknown"),
    ("嗯，那个那个，我记得，好像就是这样。","unknown"),
    ("00:03:20 日程\n00:00:15 结束","unknown"),
    ("","unknown"),
])
def test_classification_signals(content,expected):
    info=classify(content,"工作材料.md")
    assert info["kind"]==expected and info["reasons"]
    assert classify("下周准备录音设备。","访谈文字稿.txt")["kind"]=="unknown"


def test_formats_privacy_and_unreadable_inputs():
    word=Document()
    word.add_paragraph(TEXT)
    word.core_properties.title="机密字段"
    word.add_paragraph("绝不能在预览中返回我的姓名")
    stream=io.BytesIO()
    word.save(stream)
    for ext,content in (("docx",stream.getvalue()),("txt",TEXT.encode("gb18030")),
                        ("md",TEXT.encode("utf-16")),("markdown",TEXT.encode("utf-8-sig"))):
        info=inspect_upload(b"test", "A","input."+ext,io.BytesIO(content))
        assert info["kind"]=="interview"
        assert set(info)=={"kind","reasons","ticket"}
        assert all(t not in str(info) for t in ("机密字段","修渠","绝不能"))
    assert inspect_upload(b"test","A","坏文档.docx",io.BytesIO(b"invalid"))["kind"]=="unknown"
    long=classify(TEXT+"\n"+"这段文字很长"*60000)
    assert long["kind"]=="interview" and "30 万字" in str(long)


@pytest.fixture
def library(tmp_path):
    cfg=_write_test_config(tmp_path)
    load_config(cfg).ensure_directories()
    readonly=tmp_path/"mounted"
    readonly.mkdir()
    add_mounted_primary_project(cfg,"mounted",readonly)
    engine=make_engine(cfg)
    root=engine.config.primary_dir/"Alpha"
    root.mkdir()
    (engine.config.primary_dir/"Beta").mkdir()
    try:
        with TestClient(create_app(engine=engine, llm_transport_override=lambda **kw: pytest.fail("external call"))) as client:
            yield client,engine,root
    finally:
        engine.close()


def test_individual_confirmations_reject_reordered_or_modified_files(library):
    client,engine,root=library
    files=[("files",("a.txt",TEXT.encode())),("files",("b.md","田野日志\n河岸记录".encode()))]
    def preview(project):
        return client.post(PREVIEW,data=dict(project=project),files=files)
    assert preview("mounted").status_code==403
    r=preview("Alpha")
    assert r.is_success and r.headers["cache-control"]=="no-store"
    rows=r.json()["items"]
    assert [x["kind"] for x in rows]==["interview","fieldnote"]
    assert not list(root.iterdir())
    decisions=[dict(ticket=rows[0]["ticket"],kind="other",sub_kb="自定义"),
               dict(ticket=rows[1]["ticket"],kind="interview",sub_kb="01_访谈转录")]
    def send(items,changes=decisions,project="Alpha",confirm="true"):
        return client.post(UPLOAD, data=dict(kb="primary",project=project,confirmed=confirm,
                           classifications=json.dumps(changes),auto_sync="true"),files=items)
    assert not send(files,confirm="false").is_success
    assert not send(files,project="Beta").is_success
    assert not send(list(reversed(files))).is_success
    assert not send([files[0],("files",("b.md",b"changed"))]).is_success
    assert not send(files,[decisions[0],dict(decisions[1],sub_kb="../outside")]).is_success
    assert not send(files,[decisions[0],dict(decisions[1],sub_kb="03_政策与档案/子库")]).is_success
    assert not send(files,[decisions[0],dict(decisions[1],kind="unknown")]).is_success
    assert not list(root.iterdir())
    response=send(files)
    assert response.is_success, response.text
    assert response.json()["interviews"]==["01_访谈转录/b.md"]
    assert (root/"自定义/a.txt").read_bytes()==TEXT.encode()
    assert (root/"01_访谈转录/b.md").is_file()
    a=dict(project="Alpha",rel_path="自定义/a.txt")
    assert not client.post("/api/review/open",json=a).is_success
    docs=client.post("/api/review/list",json=dict(project="Alpha")).json()
    assert [f["rel_path"] for f in docs["files"]]==["01_访谈转录/b.md"]
    assert not client.post("/api/review/job_preview",json=dict(project="Alpha",paths=[a["rel_path"]],
                           mode="agent",agent="workbuddy")).is_success
    assert not engine.sync_primary().errors
    assert engine.studio_store.get_annotation("primary",a["rel_path"],"Alpha")["material_kind"]=="other"
    assert engine.search_primary("修渠",project="Alpha",mode="keyword",rerank=False)


def test_reclassify_existing_legacy_preserve_record(library):
    c,engine,root=library
    source=root/"旧.txt"
    source.write_text(TEXT,encoding="utf8")
    data=dict(project="Alpha",rel_path="旧.txt")
    doc=c.post("/api/review/open",json=data).json()
    info=c.post(PREVIEW,data=data).json()["items"][0]
    assert info["kind"]=="interview"
    assert not c.post(PREVIEW,data=dict(data,rel_path="../other.txt")).is_success
    assert c.post(PREVIEW,data=dict(data,project="mounted")).status_code==403
    def update(kind, ticket, folder=""):
        return c.post("/api/file/move",json=dict(data,kb="primary",material_kind=kind,
                      ticket=ticket,target_sub_kb=folder))
    source.write_text("修改过",encoding="utf8")
    assert not update("other",info["ticket"]).is_success
    source.write_text(TEXT,encoding="utf8")
    assert update("other",info["ticket"]).json()["type_only"]
    assert not c.post("/api/review/open",json=data).is_success
    assert update("interview",info["ticket"],"访谈转录").is_success
    data["rel_path"]="访谈转录/旧.txt"
    assert c.post("/api/review/open",json=data).json()["version"]==doc["version"]
    assert (root/data["rel_path"]).read_text(encoding="utf8")==TEXT


def test_schema_upgrade_preserves_annotations(tmp_path):
    path=tmp_path/"studio.db"
    store=StudioStore(path)
    store.upsert_annotation(kb="primary",relative_path="原案.txt",project="旧项目",note="人工记录")
    store.close()
    with sqlite3.connect(path) as c:
        c.execute("ALTER TABLE doc_annotations DROP COLUMN material_kind")
    store=StudioStore(path)
    try:
        doc=store.get_annotation("primary","原案.txt","旧项目")
        assert doc["note"]=="人工记录" and doc["material_kind"]==""
    finally:
        store.close()


def test_policy_heading_after_letterhead_and_number():
    prefix = "某市人民政府文件\n\n政办发〔2024〕12号\n\n办公室\n2024年4月\n"
    title = "关于加强公共服务建设的通知"
    assert classify(prefix+title)["kind"] == "policy"
    assert classify(prefix+title+"\n问：开会了吗？\n答：是。")["kind"] == "unknown"
    assert classify(prefix+"讨论\n"+title)["kind"] == "unknown"
    assert classify("问：关于就业的通知\n答：我记不清。")["kind"] == "interview"
    assert classify(" "*300+"\n"+title)["kind"] == "policy"


@pytest.mark.parametrize("path", [".hidden.txt", ".folder/sample.md", "访谈/.name.docx"])
def test_hidden_documents_not_classified(library, path):
    client, engine, root = library
    file = root/path
    file.parent.mkdir(exist_ok=True)
    file.write_text(TEXT, encoding="utf8")
    assert client.post(PREVIEW, data=dict(project="Alpha", rel_path=path)).status_code == 403


def test_unknown_review_action_precedes_version_check(library):
    client, engine, root = library
    (root/"sample.txt").write_text(TEXT, encoding="utf8")
    bad = client.post("/api/review/unknown",json=dict(project="Alpha",rel_path="sample.txt"))
    assert bad.status_code == 400 and "未知校对操作" in bad.text and "原件已变化" not in bad.text


def test_same_scope_no_change_sync_keeps_latest_and_preserves_failures(library):
    client, _, _ = library
    for project in ("Beta", "Alpha", "Alpha"):
        response = client.post("/api/sync", json={"kb": "primary", "project": project})
        assert response.is_success, response.text
    recent = [t for t in client.get("/api/tasks").json()["recent"] if t["kind"] == "sync"]
    assert len(recent) == 2 and recent[0]["task_id"] == response.json()["task_id"]
    assert all(t["meta"]["no_changes"] for t in recent)
    from paper_rag.task_tracker import TaskTracker
    tracker = TaskTracker(max_recent=3)
    tracker.fail_task(tracker.start_task("sync", "失败", steps=[]).task_id, "无法读取")
    tracker.finish_task(tracker.start_task("sync", "变更", steps=[]).task_id)
    for _ in range(20):
        task = tracker.start_task("sync", "同步", steps=[])
        tracker.finish_task(task.task_id, meta_update={"no_changes":True})
    assert [r["title"] for r in tracker.snapshot()["recent"]] == ["同步", "变更", "失败"]


@pytest.mark.parametrize("filename,body,expected", [
    ("分析材料.txt", "这里发生了什么？\n现状：道路修好。\n做法：集资。\n现状：设备老化。\n建议：更新设施。", "unknown"),
    ("说明.md", "沿革：谁来？\n模式：怎么引导？\n沿革：何时？\n模式：结果。", "unknown"),
    ("提纲.txt", "问：\n答：", "unknown"),
    ("调研表.txt", "规划：介绍区域资源。\n问：谁负责？\n答：我。\n规划：介绍区域需求。\n实务：选题方案。", "unknown"),
    ("发言.txt", "问：\n今天下雨吗？\n答：\n下了。", "interview"),
    ("行程.txt", "集合 00:01:00 出发\n参观 00:10:00 展厅", "unknown"),
    ("简表.md", "甲方：上游\n乙方：下游\n甲方：是吗？\n乙方：待核", "unknown"),
    ("访谈提纲.txt", "问：去哪儿？\n答：待填。", "unknown"),
    ("问题集.txt", "问1：何时？\n问2：何地？\n问3：何人？", "unknown"),
    ("村庄材料.txt", "项目简况\n问：哪一年？\n答：去年。\n" + "这里是调查员撰写的说明。\n"*15, "unknown"),
    ("案例.docx", "示例村案例分析报告\n引言\n问：修路吗？\n答：是。\n结论与建议", "report"),
    ("县域调研报告（修订版）.md", "摘要\n调查方法和材料\n问：什么？\n答：很好。\n结语", "report"),
    ("走访田野笔记.md", "到村后记录了以下问答。\n问：何时？\n答：昨天。\n随后沿河考察。", "fieldnote"),
    ("联席会议纪要.txt", "主持人：张某\n发言人：刘某\n主持人：王某\n发言人：李某", "minutes"),
    ("附件.md", "# 田野笔记\n" + "村口观察记录。\n"*10 + "问：何时？\n答：上午。", "fieldnote"),
    ("资料.txt", "小张：现在呢？\n小李：嗯，现在可以。\n小张：怎么做？", "interview"),
    ("访谈转录.md", "王师傅：去过。\n小李：然后呢？\n王师傅：回家了。", "interview"),
    ("材料.txt", "说话人1：你好。\n说话人2：欢迎。\n说话人1：谢谢。", "interview"),
    ("转写.txt", "问：提到工作报告了吗？\n答：是。", "interview"),
    ("调研报告.docx", TEXT, "unknown"),
])
def test_written_material_and_dialogue_boundaries(filename, body, expected):
    info = classify(body, filename)
    assert info["kind"] == expected, info
    assert info["reasons"]
    if expected == "unknown":
        assert "发言标记交替" not in str(info)


def test_report_docx_with_colon_headings_and_real_transcript_import(library):
    client, engine, root = library
    word = Document()
    for line in ("治理如何转型？", "现状：青桥老化", "做法：先协商", "现状：改造中", "建议：公开账目"):
        word.add_paragraph(line)
    stream = io.BytesIO()
    word.save(stream)
    name = "示例村案例分析报告（个人精校版）.docx"
    files = [("files", (name, stream.getvalue())), ("files", ("记录.txt", TEXT.encode()))]
    rows = client.post(PREVIEW, data=dict(project="Alpha"), files=files).json()["items"]
    assert [item["kind"] for item in rows] == ["report", "interview"]
    assert "文件名" in str(rows[0]["reasons"])
    assert "青桥" not in str(rows) and "示例村" not in str(rows)
    assert not list(root.iterdir())
    decisions = [dict(ticket=row["ticket"], kind=row["kind"], sub_kb=folder)
                 for row, folder in zip(rows, ["02_田野笔记", "01_访谈转录"])]
    response = client.post(UPLOAD, files=files, data=dict(kb="primary", project="Alpha",
        classifications=json.dumps(decisions), confirmed="true", auto_sync="true"))
    assert response.is_success, response.text
    assert response.json()["interviews"] == ["01_访谈转录/记录.txt"]
    path = "02_田野笔记/" + name
    assert (root/path).read_bytes() == stream.getvalue()
    assert engine.studio_store.get_annotation("primary", path, "Alpha")["material_kind"] == "report"
    review = client.post("/api/review/list", json=dict(project="Alpha")).json()
    assert [r["rel_path"] for r in review["files"]] == ["01_访谈转录/记录.txt"]
    # The report must still be indexed and readable. This exact filename
    # also signals an author draft, so an evidence search leaves it out.
    opts = dict(project="Alpha", mode="keyword", rerank=False)
    assert not engine.search_primary("青桥", **opts)
    hits = engine.search_primary("青桥", draft_scope="include", **opts)
    assert hits and {hit.relative_path for hit in hits} == {path}
    assert all(hit.draft_basis == "name" for hit in hits)
    assert any("青桥老化" in hit.content for hit in hits)
