"""Paper-specific grants, durable decisions and selected DOCX revisions."""

import base64
import json
import secrets

import pytest

from tests.test_backup import archive_path, restore, run
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_word import sample


def connection(client, studio, book, submit=True, readonly=False, **kw):
    token = secrets.token_hex(32)

    def invoke(name, **args):
        r = client.post(
            "/api/evidence/research/bridge",
            json=dict(project="Alpha", session=token, tool=name, args=args, readonly=readonly),
        )
        return r.json()

    ticket = invoke("get_research_brief")
    assert not ticket["authorized"]
    studio.call(
        "research/grant",
        book=book,
        confirmed=True,
        connection=ticket["connection"],
        submit=submit,
        **kw,
    )
    assert invoke("get_research_brief")["notebook"]["id"] == book
    return invoke


def test_grant_reconnect_authority_and_decisions(library):
    engine, client, _ = library
    s = Studio(client, engine.config)
    a = s.call("research/create", title="主论文", works=["案例"])["id"]
    b = s.call("research/create", title="第二篇")["id"]
    call = connection(client, s, a)
    assert call("search_primary", query="水渠", project="乙")["ok"] is False
    before = call("get_research_brief")
    assert before["delivery_count"] == 0
    assert call("read_document_excerpt", kb="primary", relative_path="甲.txt")["parts"]
    assert call("get_research_brief")["delivery_count"] == 1
    data = {"title": "下一步", "statement": "需要查账册", "work": "案例"}
    res = call("save_research_entry", kind="checkpoint", request_id="t1", data=data)
    assert res["submitted_as"] == "ai_proposed" and not res["repeated"]
    assert call("save_research_entry", kind="checkpoint", request_id="t1", data=data)["repeated"]
    for update in [dict(approval_status="human_confirmed"), dict(work="别册")]:
        assert (
            call("save_research_entry", kind="checkpoint", request_id="t2", data=data | update)["ok"]
            is False
        )
    assert not s.call("research/brief", book=b)["entries"]
    assert not s.request(
        "research/decision",
        book=b,
        entry_id=res["id"],
        decision="accepted",
        request_id="h0",
        confirmed=True,
    ).is_success
    approved = s.call(
        "research/decision",
        book=a,
        entry_id=res["id"],
        decision="accepted",
        request_id="h1",
        reason="私人判断",
        confirmed=True,
    )
    assert call("get_research_brief")["entries"][0]["decision"] == "accepted"
    assert "私人判断" not in str(call("get_research_brief"))
    assert not s.request(
        "research/decision",
        book=a,
        entry_id=res["id"],
        decision="rejected",
        request_id="h2",
        confirmed=True,
    ).is_success
    newer = connection(client, s, a, readonly=True)
    assert call("get_research_brief")["authorized"] is False
    assert "id" not in newer("save_research_entry", kind="checkpoint", request_id="t4", data=data)
    s.call(
        "research/decision",
        book=a,
        entry_id=res["id"],
        decision="withdrawn",
        previous=approved["id"],
        request_id="h3",
        confirmed=True,
    )
    assert not newer("get_research_brief")["entries"]
    assert len(s.call("research/brief", book=a)["entries"][0]["history"]) == 2
    s.call("research/revoke")
    assert newer("get_research_brief")["authorized"] is False


def test_manuscript_is_ephemeral(library):
    engine, client, _ = library
    s = Studio(client, engine.config)
    b = s.call("research/create", title="测试")["id"]

    def doc(**kw):
        return dict(data=base64.b64encode(sample(**kw)).decode(), suffix=".docx")

    out = s.call("research/audit", book=b, document=doc(first="所有"), baseline=doc())
    assert "范围" in str(out["changes"]) and "私密" not in str(out)
    call = connection(client, s, b)
    assert not call("audit_manuscript_citations", version=out["version"])["ok"]
    call = connection(client, s, b, manuscript=out["version"])
    assert call("audit_manuscript_citations", version=out["version"])["changes"]
    assert "私密" not in str(call("audit_manuscript_citations", version=out["version"]))
    assert not call("audit_manuscript_citations", version="unknown")["ok"]
    assert not s.request("research/audit", book=b, document={"file_path": "somefile.docx"}).is_success


@pytest.mark.parametrize("light", [False, True])
def test_research_backup(library, light):
    import zipfile

    engine, client, _ = library
    s = Studio(client, engine.config)
    book = s.call("research/create", title="研究目标", question="为什么？")["id"]
    call = connection(client, s, book)
    r = call(
        "save_research_entry",
        kind="checkpoint",
        request_id="c1",
        data=dict(title="未决问题", statement="继续查核"),
    )
    assert r["id"]
    archive = run(client, "create", light=light)
    with zipfile.ZipFile(archive_path(archive)) as z:
        assert json.loads(z.read("manifest.json"))["format"] == "PaperRAG/12"
    restore(client, archive)
    from paper_rag.config import load_config

    s = Studio(client, load_config(engine.config.config_path))
    assert s.call("research/brief", book=book)["entries"][0]["statement"] == "继续查核"
    assert call("get_research_brief")["authorized"] is False


def test_proof_withdrawal_rechecks_unchanged_manuscript(library):
    engine, client, _ = library
    s = Studio(client, engine.config)
    book = s.call("research/create", title="地方志", works=["正文", "报告"])["id"]
    call = connection(client, s, book)
    item = call("search_theory", query="水渠档案", exact_phrase="水渠档案", rerank=False)["hits"][0]
    from paper_rag.research.reading import pin

    ref = dict(quote="水渠档案记载。", **pin(item))
    args = {"kb": "theory", "quotes": [ref]}
    assert call("verify_quotes", **args)["counts"] == {"scan_unverified": 1}
    info = client.post(
        "/api/search", json=dict(query="水渠档案", kb="theory", exact_phrase="水渠档案", rerank=False)
    ).json()["hits"][0]
    endpoint = "/api/file/scan-citation"
    key = dict(
        kb="theory",
        project="",
        rel_path="县志.oxr.md",
        doc_id=info["doc_id"],
        chunk_id=info["chunk_id"],
        chunk_index=info["chunk_index"],
    )
    rev = client.post(endpoint, json=dict(key, action="get")).json()["revision"]
    out = client.post(
        endpoint,
        json=dict(
            key,
            action="confirm",
            confirmed=True,
            revision=rev,
            page=2,
            printed="31",
            quote=ref["quote"],
        ),
    ).json()["citations"][0]
    hit = call("verify_quotes", **args)["results"][0]
    assert hit["verified"] and "31" in hit["location"]
    ref["proof"] = hit["proof"]
    for n, work in enumerate(["正文", "报告"]):
        r = call(
            "save_research_entry",
            kind="mapping",
            request_id="quote" + str(n),
            data=dict(title="历史沿革", work=work, statement="需原页一致", references=[ref]),
        )
        assert r.get("id"), r
        s.call(
            "research/decision",
            book=book,
            entry_id=r["id"],
            decision="accepted",
            confirmed=True,
            request_id="d" + str(n),
        )
    file = dict(suffix=".md", data=base64.b64encode("“水渠档案记载。”".encode()).decode())
    assert s.call("research/audit", book=book, work="正文", document=file)["quotes"][0]["source_match"]
    gone = client.post(
        endpoint, json=dict(key, action="revoke", confirmed=True, revision=rev, token=out["token"])
    )
    assert gone.is_success
    assert call("verify_quotes", **args)["verified"] == 0
    assert [e["state"] for e in call("get_research_brief")["entries"]] == ["needs_recheck"] * 2
    assert len(s.call("research/audit", book=book, document=file, baseline=file)["affected"]) == 2


def test_draft_grant_mask_and_interruption(library):
    from tests.test_review_pipeline import approve

    engine, client, _ = library
    scope = approve(client)
    s = Studio(client, engine.config)
    book = s.call("research/create", title="问题")["id"]
    call = connection(client, s, book, draft=scope["rel_path"])
    q = [dict(quote="青河村", relative_path=scope["rel_path"])]
    data = call("verify_quotes", quotes=q, include_unpublished_review=True)
    assert data["counts"] == {"draft_only": 1}, data
    assert data["verified"] == 0
    hit = call("read_document_excerpt", kb="primary", relative_path=scope["rel_path"])
    assert call("get_research_brief")["remaining_count"] == 1
    call = connection(client, s, book)
    assert not call("verify_quotes", quotes=q, include_unpublished_review=True)["ok"]
    checkpoint = dict(
        title="已比对", statement="尚待汇总", stage="待综合", deliveries=[hit["delivery_id"]]
    )
    assert call("save_research_entry", kind="checkpoint", request_id="run1", data=checkpoint)["id"]
    state = call("get_research_brief")
    assert state["remaining_count"] == 0 and state["received_count"] == 1
    a = s.call(
        "research/audit",
        book=book,
        mask=["共同询价", "依据1"],
        document=dict(suffix=".docx", data=base64.b64encode(sample()).decode()),
    )
    assert "共同询价" not in str(a) and "依据1" not in str(a)
    assert a["masked"]
    agent = connection(client, s, book, manuscript=a["version"])
    reply = agent("audit_manuscript_citations", version=a["version"])
    assert "共同询价" not in str(reply) and "依据1" not in str(reply)
    assert "私密" not in str(reply)
