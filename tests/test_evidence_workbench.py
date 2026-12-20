"""Research workbench tests use generated documents in isolated installations only."""

import io
import json
import zipfile
from contextlib import closing

import pymupdf
import pytest
from docx import Document
from starlette.testclient import TestClient

from paper_rag import backup, evidence_mcp
from paper_rag.config import ChunkingConfig, add_mounted_primary_project, load_config
from paper_rag.web_server import create_app
from tests.clipper_support import clipper_headers
from tests.test_backup import archive_path, restore, run
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import approve, make_engine, post
from tests.test_web_snapshot import BODY
from tests.test_web_snapshot import sample as snapshot


class Studio:
    def __init__(self, client, cfg, project="Alpha"):
        self.client = client
        self.headers = {"X-PaperRAG-Library": backup.workspace(cfg)}
        self.scope = {}
        result = self.call("open", project=project)
        self.scope = {k: result[k] for k in ("project", "space_id", "generation")}

    def request(self, action, **kw):
        return self.client.post("/api/evidence/" + action, headers=self.headers, json={**self.scope, **kw})

    def call(self, action, **kw):
        r = self.request(action, **kw)
        assert r.status_code == 200, (action, r.text[:350])
        return r.json()

    def prepare(self, path, quote, kb="primary", **kw):
        return self.call(
            "prepare",
            kb=kb,
            rel_path=path,
            hint=quote,
            source_project=self.scope["project"] if kb == "primary" else "",
            **kw,
        )

    def save(self, path, quote, kb="primary", memo="", **kw):
        data = self.prepare(path, quote, kb, **kw)
        assert not data["ambiguous"]
        start = data["text"].index(quote)
        return self.call(
            "items", ticket=data["ticket"], start=start, stop=start + len(quote), exact=quote, memo=memo
        )["id"]


@pytest.mark.parametrize("kb", ["theory", "primary"])
@pytest.mark.parametrize("change", ["noop", "force", "prepend", "rechunk"])
def test_stable_selection_across_restart_reindex_and_source_changes(tmp_path, kb, change):
    cfg = _write_test_config(tmp_path)
    phrase = "当年的工程款由村里先垫付。"
    with closing(make_engine(cfg)) as engine, TestClient(create_app(engine=engine)) as client:
        project = engine.config.primary_dir / "Alpha"
        project.mkdir()
        root = engine.config.theory_dir if kb == "theory" else project
        doc = root / "样本.txt"
        body = "\n\n".join(
            (f"第{n}段。" + (phrase if n == 3 else "")).ljust(179, "甲") + "。" for n in range(1, 7)
        )
        doc.write_text(body, encoding="utf8")
        assert not getattr(engine, "sync_" + kb)().errors
        s = Studio(client, engine.config)
        key = s.save(doc.name, phrase, kb)
        assert s.save(doc.name, phrase, kb) == key
    with closing(make_engine(cfg)) as engine, TestClient(create_app(engine=engine)) as client:
        if change == "rechunk":
            setattr(engine.config, kb + "_chunking", ChunkingConfig(chunk_size=400, chunk_overlap=0))
        if change == "prepend":
            doc.write_text("新增段。\n\n" + body, encoding="utf8")
        assert not getattr(engine, "sync_" + kb)(force_reindex=change in ("force", "rechunk")).errors
        s = Studio(client, engine.config)
        data = s.call("resolve", id=key)
        assert data["item"]["exact"] == phrase
        if change == "prepend":
            assert not data["proof"]["valid"]
            assert s.request("copy", id=key, rev=1).status_code == 409
        else:
            assert data["proof"]["valid"] and data["proof"]["location"] == "L5"
            assert phrase in s.call("copy", id=key, rev=1)["text"]


def test_scope_duplicate_unicode_update_and_delete(library, tmp_path):
    e, client, _ = library
    s = Studio(client, e.config)
    assert client.post("/api/evidence/open", json={"project": "Alpha"}).status_code == 409
    path = e.config.theory_dir / "重复.md"
    path.write_text("甲𠮷乙。\n\n甲𠮷乙。", "utf8")
    assert s.prepare(path.name, "乙", "theory")["ambiguous"]
    data = s.prepare(path.name, "乙", "theory", unit=0)
    assert s.request("items", ticket=data["ticket"], start=3, stop=4, exact="乙").status_code == 409
    a, b = (s.save(path.name, "乙", "theory", unit=i) for i in range(2))
    assert a != b
    (e.config.primary_dir / "Beta").mkdir()
    other = Studio(client, e.config, "Beta")
    assert other.request("resolve", id=a).status_code == 409
    assert (
        other.request("prepare", kb="primary", source_project="Alpha", rel_path="甲.txt").status_code == 409
    )
    assert (
        s.request("prepare", kb="primary", source_project="Alpha", rel_path="../Beta/foo.txt").status_code
        == 409
    )
    s.call("edit", id=a, rev=1, memo="独立备忘", themes=["项目", "个案"])
    assert s.request("edit", id=a, rev=1, memo="覆盖").status_code == 409
    assert s.call("query", filters={"q": "备忘", "theme": "项目"})["total"] == 1
    assert other.call("query")["total"] == 0
    t = s.call("removal/preview", kind="item", id=b, rev=1)
    s.call("topics", title="一")
    assert s.request("removal/confirm", ticket=t["ticket"]).status_code == 409
    assert client.post("/api/project/rename", json=dict(old_project="Alpha", new_project="Gamma")).is_success
    assert s.request("query").status_code == 409
    renamed = Studio(client, e.config, "Gamma")
    assert renamed.call("query")["sources"] == 1
    assert client.post(
        "/api/file/move", json=dict(kb="theory", rel_path=path.name, target_sub_kb="议题")
    ).is_success
    assert renamed.call("resolve", id=a)["proof"]["valid"]
    assert renamed.call("resolve", id=a)["item"]["relative_path"] == "议题/重复.md"


def test_interview_confirmation_output_and_project_mcp(library):
    e, client, _ = library
    s = Studio(client, e.config)
    original = s.save("甲.txt", "原来叫青何村。", edition="original")
    data = approve(client)
    assert (
        s.request(
            "prepare", kb="primary", source_project="Alpha", rel_path="甲.txt", edition="confirmed"
        ).status_code
        == 409
    )
    version = post(client, "confirm", data)["published_id"]
    key = s.save("甲.txt", "青河村", edition="confirmed", review_version=version, memo="不得提供")
    check = s.call("resolve", id=key)["proof"]
    assert "青何村" in check["original"] and "00:03:35" in check["location"]
    assert s.call("query")["sources"] == 1
    assert {t.name for t in evidence_mcp.create_server()._tool_manager.list_tools()} == {
        "get_evidence",
        "list_evidence",
    }
    session = "a" * 64

    def grant(quotes):
        code = s.call("bridge", session=session, tool="list_evidence")["message"].split("连接码 ")[1][:10]
        data = s.call("output/preview", ids=[key])
        s.call("grant", code=code, ticket=data["ticket"], confirmed=True, quotes=quotes)
        return data

    grant(False)
    meta = s.call("bridge", session=session, tool="list_evidence")
    assert len(meta["rows"]) == 1 and "quote" not in meta["rows"][0]
    assert s.request("bridge", session=session, tool="get_evidence", id=original).status_code == 403
    s.call("revoke")
    preview = grant(True)
    rows = s.call("bridge", session=session, tool="get_evidence", id=key)["rows"]
    assert rows[0]["quote"] == "青河村" and all(
        x not in str(rows) for x in ["不得提供", "青何村", "甲.txt", "原来叫"]
    )
    post(client, "unconfirm", data)
    assert not s.call("resolve", id=key)["proof"]["valid"]
    assert s.call("resolve", id=original)["proof"]["valid"]
    assert not s.call("bridge", session=session, tool="list_evidence")["rows"]
    assert s.request("output/render", ticket=preview["ticket"], fmt="docx").status_code == 409


def scan_quote(s, client):
    hit = client.post(
        "/api/search", json=dict(kb="theory", query="水渠档案", exact_phrase="水渠档案", rerank=False)
    ).json()["hits"][0]
    ref = dict(
        kb="theory",
        rel_path="县志.oxr.md",
        doc_id=hit["doc_id"],
        chunk_id=hit["chunk_id"],
        chunk_index=hit["chunk_index"],
    )
    api = "/api/file/scan-citation"
    version = client.post(api, json=dict(ref, action="get")).json()["revision"]
    ref.update(revision=version, confirmed=True)
    result = client.post(api, json=dict(ref, action="confirm", page=2, printed="31", quote="水渠档案记载。"))
    proof = result.json()["citations"][0]
    key = s.save(ref["rel_path"], proof["quote"], "theory")
    assert s.call("resolve", id=key)["proof"]["valid"]
    return key, ref, proof


def test_revoke_exact_page_across_outputs(library):
    e, client, _ = library
    s = Studio(client, e.config)
    key, ref, proof = scan_quote(s, client)
    sub = s.save(ref["rel_path"], "水渠档案", "theory")
    data = s.call("output/preview")
    assert len(data["rows"]) == 1 and "31" in data["rows"][0]["location"]
    assert not s.call("resolve", id=sub)["proof"]["valid"]
    api = "/api/file/scan-citation"
    assert client.post(api, json=dict(ref, action="revoke", token=proof["token"])).is_success
    assert s.request("output/render", ticket=data["ticket"], fmt="md").status_code == 409
    assert not s.call("output/preview")["rows"]
    new = client.post(api, json=dict(ref, action="confirm", page=3, quote=proof["quote"])).json()[
        "citations"
    ][0]
    assert not s.call("output/preview")["rows"]
    s.call("recheck", id=key, rev=1, confirmed=True, proof=new["token"])
    assert "PDF 第 3 页" in s.call("copy", id=key, rev=2)["text"]
    (e.config.theory_dir / "县志.pdf").write_bytes(b"replacement")
    assert not s.call("output/preview")["rows"]


@pytest.mark.parametrize("light", [False, True])
def test_three_sources_five_uses_backup_and_restore(library, light):
    e, client, _ = library
    s = Studio(client, e.config)
    (e.config.theory_dir / "方法.txt").write_text("另一处材料。", "utf8")
    a = s.save("方法.txt", "材料", "theory")
    b = s.save("甲.txt", "青何村", edition="original", memo="私密")
    c, _, _ = scan_quote(s, client)
    q = s.call("topics", title="代办的效果？")["id"]
    ta, tb = [s.call("topics", title=label, parent_id=q)["id"] for label in ("人人少跑", "平均少跑")]
    for topic, item, role in (
        (ta, a, "反例"),
        (ta, b, "支持"),
        (ta, c, "背景"),
        (tb, a, "限定"),
        (tb, c, "背景"),
    ):
        s.call("uses", topic_id=topic, item_id=item, role=role, reason="写作判断", statement_rev=1)
    s.call("conflicts", topic_id=ta, left_id=b, right_id=a, note="发生时期不同")
    result = s.call("query", filters={"topic_id": q})
    assert result["sources"] == result["total"] == 3 and sum(len(i["uses"]) for i in result["items"]) == 5
    preview = s.call("output/preview", topic_id=q)
    for fmt in ("md", "docx"):
        resp = s.request("output/render", fmt=fmt, ticket=preview["ticket"])
        assert resp.is_success
        text = (
            resp.content.decode()
            if fmt == "md"
            else "\n".join(p.text for p in Document(io.BytesIO(resp.content)).paragraphs)
        )
        assert "写作判断" not in text and "私密" not in text and text.count("水渠档案记载。") == 1
    token = s.call("removal/preview", kind="use", item_id=a, topic_id=ta, rev=1)
    assert token["conflicts"] == 1
    s.call("removal/confirm", ticket=token["ticket"])
    assert s.call("resolve", id=a)["item"]["uses"][0]["role"] == "限定"
    s.call("topics", id=tb, rev=1, title="改过论点")
    assert not s.call("output/preview", topic_id=tb)["rows"]
    archive = run(client, "create", light=light)
    with zipfile.ZipFile(archive_path(archive)) as z:
        assert json.loads(z.read("manifest.json"))["format"] == "PaperRAG/2"
        assert json.loads(z.read("records/studio/evidence_spaces"))["binding"] == ""
    assert restore(client, archive)["switched"]
    assert s.request("query").status_code == 409
    cfg = load_config(e.config.config_path)
    restored = Studio(client, cfg)
    assert restored.call("query")["total"] == 3
    assert restored.call("resolve", id=b)["item"]["memo"] == "私密"
    assert restored.call("resolve", id=a)["item"]["uses"][0]["pending"]


def test_snapshot_and_pdf(library):
    e, client, _ = library
    s = Studio(client, e.config)
    body = snapshot()
    body["project"] = "Alpha"
    data = client.post("/api/clipper/snapshot", headers=clipper_headers(), json=body).json()
    path = data["relative_path"]
    key = s.save(path, BODY)
    assert data["captured_at"] in s.call("resolve", id=key)["proof"]["location"]
    (e.config.primary_dir / "Alpha" / path).with_suffix(".html").write_text("changed", "utf8")
    assert not s.call("resolve", id=key)["proof"]["valid"]
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page().insert_text((60, 80), "PaperRAG evidence test")
        pdf.save(e.config.theory_dir / "paper.pdf")
    item = s.save("paper.pdf", "evidence", "theory", page=2)
    assert s.call("resolve", id=item)["proof"]["page"] == 2


def test_readonly_unmount_never_reuses_scope(library, tmp_path):
    e, client, _ = library
    folder = tmp_path / "external"
    folder.mkdir()
    doc = folder / "原件.txt"
    doc.write_text("保留外部原件。", "utf8")
    add_mounted_primary_project(e.config.config_path, "External", folder)
    old = Studio(client, e.config, "External")
    old.save(doc.name, "外部原件")
    assert client.post("/api/project/delete", json=dict(project="External")).is_success
    assert doc.read_text("utf8") == "保留外部原件。"
    add_mounted_primary_project(e.config.config_path, "External", folder)
    new = Studio(client, e.config, "External")
    assert not new.call("query")["items"] and old.request("query").status_code == 409


def test_real_evidence_stdio_session_and_revocation(library):
    import asyncio
    import re
    import socket
    import sys
    import threading
    import time

    import uvicorn
    from mcp import ClientSession, StdioServerParameters, stdio_client

    engine, _, _ = library
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_app(engine=engine)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.025)
            assert server.started
            import httpx

            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                studio = Studio(client, engine.config)
                item = studio.save("甲.txt", "青何村", edition="original", memo="不能提供")

                async def probe():
                    params = StdioServerParameters(
                        command=sys.executable, args=["-m", "paper_rag.evidence_mcp", "--port", str(port)]
                    )
                    async with stdio_client(params) as streams, ClientSession(*streams) as session:
                        await session.initialize()
                        assert {t.name for t in (await session.list_tools()).tools} == {
                            "get_evidence",
                            "list_evidence",
                        }

                        async def ask():
                            result = await session.call_tool("list_evidence", {})
                            return json.loads(result.content[0].text)

                        pending = await ask()
                        assert not pending["authorized"]
                        code = re.search(r"连接码 ([A-F0-9]{10})", pending["message"])[1]
                        proof = studio.call("output/preview", ids=[item])
                        studio.call("grant", ticket=proof["ticket"], code=code, confirmed=True, quotes=True)
                        data = await ask()
                        assert data["rows"][0]["quote"] == "青何村"
                        assert "不能提供" not in str(data) and "村名是什么" not in str(data)
                        studio.call("revoke")
                        assert not (await ask())["authorized"]

                asyncio.run(probe())
        finally:
            server.should_exit = True
            thread.join(8)


def test_legacy_format_and_missing_table(library):
    from paper_rag.evidence_store import TABLES

    e, client, _ = library
    archive = run(client, "create", light=True)
    path = archive_path(archive)
    with zipfile.ZipFile(path) as source:
        manifest = json.loads(source.read("manifest.json"))
        entries = {n: source.read(n) for n in manifest["hashes"]}

    def repack():
        with zipfile.ZipFile(path, "w") as out:
            for name in manifest["hashes"]:
                out.writestr(name, entries[name])
            out.writestr("manifest.json", json.dumps(manifest))

    manifest["hashes"].pop("records/studio/evidence_uses")
    repack()
    run(client, "inspect", 400, name=path.name)
    manifest["format"] = "PaperRAG/1"
    for table in TABLES:
        manifest["hashes"].pop("records/studio/" + table, None)
        manifest["counts"].pop(table)
    repack()
    assert restore(client, archive)["switched"]
    cfg = load_config(e.config.config_path)
    assert Studio(client, cfg).call("query")["total"] == 0


def test_root_replacement_and_stale_selection(library):
    e, client, _ = library
    root = e.config.primary_dir / "Alpha"
    s = Studio(client, e.config)
    original = root / "甲.txt"
    text = original.read_text("utf8")
    r = s.prepare(original.name, "青何村", edition="original")
    original.write_text(text + "修改", "utf8")
    assert (
        s.request("items", ticket=r["ticket"], start=r["start"], stop=r["stop"], exact="青何村").status_code
        == 409
    )
    s.save(original.name, "青何村", edition="original")
    root.rename(root.with_name("old"))
    root.mkdir()
    original.write_text(text + "修改", "utf8")
    assert s.request("query").status_code == 409
    assert s.request("open", project="Alpha").status_code == 409


def test_source_isolation_after_relocation_paging_and_subset(library):
    engine, client, _ = library
    cfg = engine.config
    (cfg.primary_dir / "Beta").mkdir()
    directory = cfg.theory_dir / "目录"
    directory.mkdir()
    doc = directory / "观点.txt"
    doc.write_text("\n\n".join(f"第{n}条原话。" for n in range(53)), "utf8")
    alpha = Studio(client, cfg)
    beta = Studio(client, cfg, "Beta")
    first = alpha.save("目录/观点.txt", "第0条原话。", "theory")
    other = beta.save("目录/观点.txt", "第0条原话。", "theory", memo="Beta 私人备忘")
    assert first != other
    for i in range(1, 52):
        alpha.save("目录/观点.txt", f"第{i}条原话。", "theory")
    page = alpha.call("query")
    assert page["total"] == 52 and len(alpha.call("query", cursor=page["cursor"])["items"]) == 2
    assert beta.request("query", cursor=page["cursor"]).status_code == 409
    assert alpha.request("output/preview", ids=[other]).status_code == 409
    filtered = alpha.call("output/preview", filters={"q": "第0条"})
    assert [row["id"] for row in filtered["rows"]] == [first]
    assert client.post(
        "/api/subkb/rename", json=dict(kb="theory", old_sub_kb="目录", new_sub_kb="新目录")
    ).is_success
    assert alpha.request("output/render", ticket=filtered["ticket"], fmt="md").status_code == 409
    assert alpha.request("query", cursor=page["cursor"]).status_code == 409
    assert alpha.call("resolve", id=first)["proof"]["valid"]
    assert beta.call("resolve", id=other)["item"]["relative_path"] == "新目录/观点.txt"
    assert "Beta 私人备忘" not in str(alpha.call("query"))


def test_backup_rejects_unindexed_mounted_source_replacement(library, tmp_path):
    from tests.test_backup import pick

    engine, client, _ = library
    folder = tmp_path / "只读目录"
    folder.mkdir()
    (folder / "记录.txt").write_text("未同步也能保存。", "utf8")
    cfg = engine.config
    add_mounted_primary_project(cfg.config_path, "External", folder)
    s = Studio(client, cfg, "External")
    s.save("记录.txt", "也能保存")
    archive = run(client, "create", light=True)
    wrong = tmp_path / "同名的另一份"
    wrong.mkdir()
    (wrong / "记录.txt").write_text("同名，材料不同。", "utf8")
    restore(client, archive, 400, mounts={"External": pick(client, wrong)})
    assert s.call("query")["total"] == 1


def test_atomic_save_and_optimistic_edits(library):
    e, client, _ = library
    s = Studio(client, e.config)
    choice = s.prepare("甲.txt", "青何村", edition="original")
    body = dict(ticket=choice["ticket"], start=choice["start"], stop=choice["stop"], exact="青何村")
    assert s.request("items", topic_id="bogus", statement_rev=1, **body).status_code == 409
    assert s.call("query")["total"] == 0
    item = s.call("items", **body)["id"]
    topic = s.call("topics", title="问题")["id"]
    s.call("uses", item_id=item, topic_id=topic, statement_rev=1)
    assert s.request("uses", item_id=item, topic_id=topic, statement_rev=1).status_code == 409
    assert s.request("uses", item_id=item, topic_id=topic, statement_rev=1, rev=3).status_code == 409
    assert s.call("query")["total"] == 1
    ticket = s.call("removal/preview", kind="item", id=item, rev=1)
    assert ticket["uses"] == 1
    s.call("removal/confirm", ticket=ticket["ticket"])
    assert s.call("query")["total"] == 0
    assert s.request("removal/confirm", ticket=ticket["ticket"]).status_code == 409


def test_pdf_pair_move_rollback_and_reindex(library):
    e, client, _ = library
    s = Studio(client, e.config)
    key, _, _ = scan_quote(s, client)
    root = e.config.theory_dir
    originals = {name: (root / name).read_bytes() for name in ("县志.pdf", "县志.oxr.md")}
    db = e.studio_store._conn
    db.execute("""CREATE TEMP TRIGGER simulate_write_failure BEFORE UPDATE ON scan_citations
                  BEGIN SELECT RAISE(ABORT,'test'); END;""")
    body = dict(kb="theory", rel_path="县志.pdf", target_sub_kb="史料")
    assert not client.post("/api/file/move", json=body).is_success
    assert all((root / name).read_bytes() == data for name, data in originals.items())
    assert s.call("resolve", id=key)["proof"]["valid"]
    db.execute("DROP TRIGGER simulate_write_failure")
    assert client.post("/api/file/move", json=body).is_success
    assert not e.sync_theory().errors
    assert s.call("resolve", id=key)["proof"]["valid"]
