"""Phase 1 coding against real Studio endpoints in isolated synthetic libraries."""

import hashlib
import json
import zipfile
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.web_server import create_app
from tests.test_backup import archive_path, restore, run
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_evidence_workbench import Studio, scan_quote
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import approve, make_engine, post


class Workspace(Studio):
    def book(self):
        return self.call("qa/book")

    def code(self, identifier):
        return next(c for c in self.book()["codes"] if c["id"] == identifier)

    def create(self, name, parent=None, **data):
        return self.call(
            "qa/create",
            name=name,
            parent_id=parent,
            serial=self.book()["serial"],
            **data,
        )["id"]

    def assign(self, k, *codes, memo=""):
        item = self.call("qa/item", id=k)
        return self.call(
            "qa/assign",
            id=k,
            rev=item["item"]["rev"],
            serial=item["serial"],
            codes=[self.code(c) for c in codes],
            memo=memo,
        )["added"]

    def mark(self, k, cid, mode, **data):
        result = self.call("qa/item", id=k)
        item = result["item"]
        m = next(x for x in item["marks"] if x["code_id"] == cid)
        return self.call(
            "qa/mark",
            mode=mode,
            id=k,
            rev=item["rev"],
            serial=result["serial"],
            code=self.code(cid),
            mark_rev=m["rev"],
            **data,
        )

    def plan(self, op, cid, **data):
        return dict(op=op, serial=self.book()["serial"], code=self.code(cid), **data)

    def apply(self, op, cid, **data):
        preview = self.call("qa/preview", **self.plan(op, cid, **data))
        self.call("qa/commit", ticket=preview["ticket"], confirmed=True)
        return preview

    def select(self, filename, text, **kwargs):
        p = self.prepare(filename, text, **kwargs)
        return {
            "ticket": p["ticket"],
            "exact": text,
            "start": p["start"],
            "stop": p["stop"],
        }

    def rows(self, **filters):
        return self.call("qa/query", filters=filters)


def test_same_location_reindex_and_stale_original(tmp_path):
    path = _write_test_config(tmp_path)
    with closing(make_engine(path)) as e, TestClient(create_app(engine=e)) as client:
        root = e.config.primary_dir / "甲组"
        root.mkdir()
        src = root / "同文.txt"
        src.write_text("甲𠮷乙。甲𠮷乙。", "utf8")
        assert not e.sync_primary().errors
        s = Workspace(client, e.config, "甲组")
        prepared = s.prepare(src.name, "乙")
        assert prepared["ambiguous"] and prepared["start"] == prepared["stop"]
        code = s.create("本人少跑")
        args = {"ticket": prepared["ticket"], "exact": "乙", "start": 6, "stop": 7}

        def selection():
            return {"serial": s.book()["serial"], "codes": [s.code(code)]}

        assert not s.request(
            "items", **{**args, "start": 7, "stop": 8}, coding=selection()
        ).is_success
        item = s.call("items", **args, coding=selection())
        assert item["added"] == [code] and not item["reused"]
        assert s.call("items", **args, coding=selection())["added"] == []
        second = s.call("items", **{**args, "start": 2, "stop": 3}, coding=selection())
        assert second["id"] != item["id"] and s.code(code)["count"] == 2
        assert s.call("qa/item", id=item["id"])["proof"]["before"] == "甲𠮷乙。甲𠮷"
    with closing(make_engine(path)) as e, TestClient(create_app(engine=e)) as client:
        assert not e.sync_primary(force_reindex=True).errors
        s = Workspace(client, e.config, "甲组")
        assert s.call("qa/item", id=item["id"])["proof"]["valid"]
        src.write_text("甲𠮷乙。甲𠮷丙。", "utf8")
        assert not s.call("qa/item", id=item["id"])["proof"]["valid"]
        result = s.request(
            "qa/assign",
            id=item["id"],
            rev=1,
            serial=s.book()["serial"],
            new={"name": "错误"},
        )
        assert result.status_code == 409 and len(s.book()["codes"]) == 1
        assert s.request("copy", id=item["id"], rev=1).status_code == 409
        assert s.code(code)["direct"] == 2


def test_same_sentence_tree_counts_atomic_rollback_and_revision(library):
    e, client, _ = library
    s = Workspace(client, e.config)
    root = s.create("办事负担")
    a = s.create("少跑", root)
    b = s.create("代办", root)
    pick = s.select("甲.txt", "青何村", edition="original")
    stale = {
        "serial": s.book()["serial"],
        "codes": [s.code(a), {**s.code(b), "rev": 8}],
    }
    assert s.request("items", **pick, coding=stale).status_code == 409
    assert s.rows()["total"] == 0 and not s.code(a)["count"]
    info = s.call(
        "items",
        **pick,
        coding={
            "serial": s.book()["serial"],
            "codes": [s.code(a)],
            "new": {"name": "原词码", "parent_id": root},
            "memo": "初次解释",
        },
    )
    k = info["id"]
    assert s.assign(k, a, b) == [b]
    assert s.rows(q="初次解释")["total"] == 1
    assert s.call("query", filters={"q": "初次解释"})["total"] == 0
    assert s.code(root)["count"] == 1 and s.code(root)["direct"] == 0
    assert len(s.rows(code_id=root)["items"][0]["marks"]) == 3
    assert s.rows(code_id=root, direct=True)["total"] == 0
    assert s.rows(coding="uncoded")["total"] == 0
    old = s.code(a)
    assert (
        s.request(
            "qa/preview", **s.plan("edit", root, parent_id=a, name="环")
        ).status_code
        == 409
    )
    assert (
        s.request(
            "qa/create", serial=s.book()["serial"], name="少跑", parent_id=root
        ).status_code
        == 409
    )
    preview = s.call(
        "qa/preview",
        **s.plan(
            "edit", a, parent_id=root, name="本人少跑", definition="仅本人减少往返"
        ),
    )
    assert preview["pending"] == 1
    assert s.request("qa/commit", ticket=preview["ticket"]).status_code == 409
    s.call("qa/commit", ticket=preview["ticket"], confirmed=True)
    assert (
        s.request("qa/commit", ticket=preview["ticket"], confirmed=True).status_code
        == 409
    )
    assert (
        s.request(
            "qa/assign", id=k, rev=1, serial=s.book()["serial"], codes=[old]
        ).status_code
        == 409
    )
    assert s.rows(coding="pending")["total"] == 1
    assert s.assign(k, a) == [] and s.code(a)["pending"] == 1
    s.mark(k, a, "confirm", memo="已按新定义核对")
    assert not s.rows(coding="pending")["total"]
    s.apply("edit", a, name="改名", definition="仅本人减少往返", state="active")
    assert s.code(a)["rule_rev"] == 2 and s.code(a)["pending"] == 0
    assert s.code(a)["parent_id"] == root
    history = s.call("qa/history", id=a)["versions"]
    assert [v["snapshot"]["name"] for v in history] == ["改名", "本人少跑", "少跑"]
    s.mark(k, a, "withdraw")
    assert s.code(a)["count"] == 0 and s.assign(k, a) == [a]
    assert any(
        r["memo"] == "初次解释" for r in s.call("qa/item", id=k)["item"]["changes"]
    )
    assert "marks" not in s.call("query")["items"][0]
    assert "已按新定义核对" not in json.dumps(
        s.call("output/preview"), ensure_ascii=False
    )


def test_split_merge_undo_and_project_isolation(library):
    e, client, _ = library
    s = Workspace(client, e.config)
    a, b = s.create("代交"), s.create("代送")
    keys = [s.save("甲.txt", t) for t in ("村名", "原来", "青何村")]
    for k in keys:
        s.assign(k, a)
    s.assign(keys[0], b)
    preview = s.apply("merge", a, target=s.code(b))
    assert (preview["direct"], preview["overlap"], preview["pending"]) == (3, 1, 2)
    assert s.code(b)["count"] == 3 and s.code(b)["pending"] == 2
    assert s.code(a)["state"] == "merged"
    before = s.call("qa/item", id=keys[0])
    assert (
        s.request(
            "qa/mark",
            id=keys[0],
            rev=before["item"]["rev"],
            code=s.code(a),
            mode="withdraw",
            mark_rev=1,
            serial=before["serial"],
        ).status_code
        == 409
    )
    s.mark(keys[1], b, "confirm")
    s.apply("unmerge", a)
    assert s.code(b)["count"] == 2 and s.code(a)["count"] == 3
    s.apply("split", a, children=["邻居代交", "干部代交"])
    assert s.code(a)["pending"] == 3
    child = next(c for c in s.book()["codes"] if c["name"] == "邻居代交")
    assert s.request("qa/preview", **s.plan("archive", a)).status_code == 409
    s.mark(keys[2], a, "transfer", target=child)
    assert (
        s.code(a)["count"] == 3
        and s.code(a)["direct"] == 2
        and s.code(child["id"])["count"] == 1
    )
    s.apply("archive", child["id"])
    assert s.code(a)["count"] == 2
    s.apply("restore", child["id"])
    assert s.code(a)["count"] == 3
    (e.config.primary_dir / "Beta").mkdir()
    t = Workspace(client, e.config, "Beta")
    assert not t.book()["codes"]
    assert t.request("qa/history", id=a).status_code == 409
    assert t.request("qa/item", id=keys[0]).status_code == 409
    assert t.request("qa/query", filters={"code_id": a}).status_code == 409
    ticket = s.call("qa/preview", **s.plan("archive", b))["ticket"]
    assert t.request("qa/commit", ticket=ticket, confirmed=True).status_code == 409
    s.create("新码")
    assert s.request("qa/commit", ticket=ticket, confirmed=True).status_code == 409
    assert client.post("/api/evidence/qa/book", json=s.scope).status_code == 409
    deletion = s.call("removal/preview", kind="item", id=keys[0], rev=1)
    assert deletion["coding"] == 2
    s.call("removal/confirm", ticket=deletion["ticket"])
    assert s.code(b)["count"] == 1
    assert s.request("qa/item", id=keys[0]).status_code == 409


def test_confirmed_and_scan_recheck(library):
    e, client, _ = library
    s = Workspace(client, e.config)
    d = approve(client)
    v = post(client, "confirm", d)["published_id"]
    k = s.save("甲.txt", "青河村", edition="confirmed", review_version=v)
    code = s.create("地名", state="active")
    s.assign(k, code)
    post(client, "unconfirm", d)
    assert not s.call("qa/item", id=k)["proof"]["valid"]
    assert (
        s.request(
            "qa/mark",
            id=k,
            rev=1,
            serial=s.book()["serial"],
            code=s.code(code),
            mode="confirm",
            mark_rev=1,
        ).status_code
        == 409
    )
    sk, ref, proof = scan_quote(s, client)
    s.assign(sk, code)
    api = "/api/file/scan-citation"
    assert client.post(
        api, json=dict(ref, action="revoke", token=proof["token"])
    ).is_success
    assert not s.call("qa/item", id=sk)["proof"]["valid"]
    fresh = client.post(
        api, json=dict(ref, action="confirm", page=1, quote=proof["quote"])
    ).json()["citations"][0]
    s.call("recheck", id=sk, rev=1, proof=fresh["token"], confirmed=True)
    assert s.rows(coding="pending")["total"] == 1
    s.mark(sk, code, "confirm")
    assert s.call("qa/item", id=sk)["proof"]["page"] == 1


@pytest.mark.parametrize("light", [True, False])
def test_v3_restore_keeps_revisions_and_rejects_broken_history(library, light):
    e, client, _ = library
    s = Workspace(client, e.config)
    path = e.config.theory_dir / "理论.txt"
    path.write_text("反例也应保留。", "utf8")
    parent = s.create("理论")
    child = s.create("反例", parent)
    k = s.save(path.name, "反例", "theory")
    s.assign(k, child, memo="待核原话")
    s.apply("edit", child, name="反例", parent_id=parent, definition="与论点矛盾")
    stale = s.plan("archive", child)
    ticket = s.call("qa/preview", **stale)["ticket"]
    data = run(client, "create", light=light)
    assert data["format"] == "PaperRAG/3"
    assert restore(client, data)["switched"]
    restored = Workspace(client, load_config(e.config.config_path))
    assert s.request("qa/commit", ticket=ticket, confirmed=True).status_code == 409
    assert (
        s.request("qa/create", serial=stale["serial"], name="旧窗口误写").status_code
        == 409
    )
    assert restored.code(parent)["count"] == 1 and len(restored.book()["codes"]) == 2
    info = restored.call("qa/item", id=k)
    assert info["proof"]["valid"] and info["item"]["marks"][0]["pending"]
    assert info["item"]["changes"][0]["memo"] == "待核原话"
    zipped = archive_path(data)
    with zipfile.ZipFile(zipped) as z:
        files = {p: z.read(p) for p in z.namelist()}
    name = "records/studio/qa_versions"
    v = files[name].splitlines()
    v[-1] = json.dumps({**json.loads(v[-1]), "data": "{}"}).encode()
    files[name] = b"\n".join(v) + b"\n"
    m = json.loads(files["manifest.json"])
    m["hashes"][name] = hashlib.sha256(files[name]).hexdigest()
    files["manifest.json"] = json.dumps(m).encode()
    with zipfile.ZipFile(zipped, "w") as z:
        for name, raw in files.items():
            z.writestr(name, raw)
    run(client, "inspect", 400, name=data["name"])
    assert restored.code(parent)["count"] == 1


def test_mount_is_readonly_and_unmount_cleans_all(tmp_path):
    external = tmp_path / "只读"
    external.mkdir()
    doc = external / "材料.txt"
    original = "事情还未解决。".encode()
    doc.write_bytes(original)
    cfg = _write_test_config(tmp_path)
    add_mounted_primary_project(cfg, "外部", external)
    with closing(make_engine(cfg)) as e, TestClient(create_app(engine=e)) as client:
        s = Workspace(client, e.config, "外部")
        k = s.save(doc.name, "未解决")
        cid = s.create("问题")
        s.assign(k, cid)
        assert list(external.iterdir()) == [doc] and doc.read_bytes() == original
        assert client.post(
            "/api/project/delete", json={"project": "外部", "confirmed": True}
        ).is_success
        assert not client.post(
            "/api/project/mount", json={"project": "外部", "directory": str(external)}
        ).is_error
        t = Workspace(client, e.config, "外部")
        assert t.scope["space_id"] != s.scope["space_id"] and not t.book()["codes"]
        assert doc.read_bytes() == original


def test_undo_two_merges_keeps_the_other_source_and_manual_decisions(library):
    e, client, _ = library
    s = Workspace(client, e.config)
    k = s.save("甲.txt", "原来")
    a, b, t = s.create("代办"), s.create("替人交"), s.create("转交")
    s.assign(k, a, memo="来源甲")
    s.assign(k, b, memo="来源乙")
    s.apply("merge", a, target=s.code(t))
    s.apply("merge", b, target=s.code(t))
    assert s.code(t)["count"] == 1 and s.code(t)["pending"] == 1
    assert s.apply("unmerge", a)["undo"] == 0
    marks = {m["code_id"]: m for m in s.call("qa/item", id=k)["item"]["marks"]}
    assert marks[t]["memo"] == "来源乙" and marks[t]["pending"]
    assert s.apply("unmerge", b)["undo"] == 1
    assert s.code(t)["count"] == 0
    s.apply("merge", a, target=s.code(t))
    s.mark(k, t, "confirm", memo="核实")
    s.apply("merge", b, target=s.code(t))
    s.apply("unmerge", b)
    s.apply("unmerge", a)
    assert s.code(t)["count"] == 1 and s.code(t)["pending"] == 0


def test_coding_preserves_evidence_roles_and_private_analysis(library):
    e, client, _ = library
    s = Workspace(client, e.config)
    k = s.save("甲.txt", "原来", memo="原备忘")
    first = s.call("topics", title="村名何时变化", memo="")["id"]
    second = s.call("topics", title="地名始终如一", memo="")["id"]
    for topic, role in ((first, "背景"), (second, "反例")):
        s.call(
            "uses",
            topic_id=topic,
            item_id=k,
            role=role,
            reason="保留原判断",
            statement_rev=1,
            rev=0,
        )
    info = s.call(
        "items",
        **s.select("甲.txt", "原来"),
        coding={
            "serial": s.book()["serial"],
            "new": {"name": "私人编码", "definition": "私有解释"},
            "memo": "编码带入的备忘",
        },
    )
    assert info["id"] == k and info["reused"]
    view = s.call("qa/item", id=k)["item"]
    assert {u["role"] for u in view["uses"]} == {"背景", "反例"} and view[
        "memo"
    ] == "原备忘"
    session = "b" * 64
    token = s.call("bridge", session=session, tool="list_evidence")["message"].split(
        "连接码 "
    )[1][:10]
    preview = s.call("output/preview", ids=[k])
    s.call("grant", code=token, ticket=preview["ticket"], confirmed=True, quotes=True)
    result = s.call("bridge", session=session, tool="get_evidence", id=k)
    assert result["rows"][0]["quote"] == "原来"
    for sensitive in ("私人编码", "私有解释", "编码带入的备忘"):
        assert sensitive not in str(result) and sensitive not in str(preview)
    s.call("revoke")
    assert not s.call("bridge", session=session, tool="list_evidence")["authorized"]


def test_word_pdf_snapshot_move_and_unverified_scan(library):
    import pymupdf
    from docx import Document

    from tests.clipper_support import clipper_headers
    from tests.test_web_snapshot import BODY
    from tests.test_web_snapshot import sample as snapshot

    e, client, _ = library
    s = Workspace(client, e.config)
    code = s.create("文件依据")
    word = Document()
    word.add_paragraph("事项目录")
    word.add_table(rows=1, cols=2).cell(0, 1).text = "补交原件"
    word.save(e.config.theory_dir / "附件.docx")
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 80), "one")
        pdf.new_page().insert_text((60, 80), "office record")
        pdf.save(e.config.theory_dir / "材料.pdf")
    page = snapshot()
    page["project"] = "Alpha"
    archive = client.post(
        "/api/clipper/snapshot", headers=clipper_headers(), json=page
    ).json()
    policy = s.save("附件.docx", "补交原件", "theory")
    quote = s.save("材料.pdf", "office record", "theory", page=2)
    text = s.save(archive["relative_path"], BODY)
    for k in (policy, quote, text):
        assert s.assign(k, code) == [code]
    assert "PDF 第 2 页" in s.call("copy", id=quote, rev=1)["text"]
    assert archive["captured_at"] in s.call("qa/item", id=text)["proof"]["location"]
    assert client.post(
        "/api/file/move",
        json={"kb": "theory", "rel_path": "附件.docx", "target_sub_kb": "条文"},
    ).is_success
    moved = s.call("qa/item", id=policy)
    assert (
        moved["proof"]["valid"] and moved["item"]["relative_path"] == "条文/附件.docx"
    )
    assert (
        s.rows(code_id=code)["total"] == 3
        and moved["item"]["marks"][0]["code_id"] == code
    )
    unverified = s.select("县志.oxr.md", "水渠档案", kb="theory")
    assert (
        s.request(
            "items",
            **unverified,
            coding={"serial": s.book()["serial"], "codes": [s.code(code)]},
        ).status_code
        == 409
    )
    assert s.rows()["total"] == 3


def test_old_backup_extends_cleanly_and_merged_backup_can_be_undone(library):
    e, client, _ = library
    s = Workspace(client, e.config)
    k = s.save("甲.txt", "村名")
    old = run(client, "create")
    assert old["format"] == "PaperRAG/2"
    assert restore(client, old)["switched"]
    s = Workspace(client, load_config(e.config.config_path))
    assert not s.book()["codes"] and s.rows(coding="uncoded")["total"] == 1
    root = s.create("项目词")
    sub = s.create("村名", root)
    s.assign(k, sub, memo="需核实")
    s.apply("merge", sub, target=s.code(root))
    s.apply("archive", root)
    latest = run(client, "create")
    assert latest["format"] == "PaperRAG/3"
    assert restore(client, latest)["switched"]
    s = Workspace(client, load_config(e.config.config_path))
    s.apply("restore", root)
    assert s.code(root)["pending"] == 1
    s.apply("unmerge", sub)
    assert s.code(root)["direct"] == 0 and s.code(sub)["count"] == 1
    assert s.call("qa/item", id=k)["item"]["marks"][0]["memo"] == "需核实"


def test_qualitative_instructions_match_local_workbench():
    from pathlib import Path

    from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT

    root = Path(__file__).resolve().parents[1]
    guide = (root / "USAGE.md").read_text("utf8")
    src = root / "src/paper_rag/web"
    assets = "".join(
        (src / name).read_text("utf8")
        for name in ("qualitative.js", "evidence.js", "backup.js")
    )
    for label in (
        "质性分析工作台",
        "项目码本",
        "管理编码",
        "保存并编码",
        "待复核",
        "回到原文",
        "返回编码",
        "赋码历史",
    ):
        assert label in assets and label in guide
    for description in [
        README_MAC_FULL_TXT,
        README_MAC_TEST_TXT,
        *(
            (root / p).read_text("utf8")
            for p in ("README.md", "安装与体验指南.md", ".github/workflows/release.yml")
        ),
    ]:
        assert "研究证据 → 质性分析" in description and "码本" in description
