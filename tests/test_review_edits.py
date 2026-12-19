"""Human approvals and layered terminology, using only fabricated testimony."""
import pytest

from paper_rag.feedback import InputProblem
from paper_rag.review_rules import effective_terms
from tests.test_review_core import review, write
from tests.test_review_jobs import (review as client_review, API, PRICE, SCOPE, OPEN, AGENT,
                                    model, post, start, wait, credentials)


def edit(scope, seg, **changes):
    body = dict(**scope, segment_id=seg["id"], original="青何村", suggestion="青河村",
                start=seg["original"].index("青何村"), type="text", reach="one")
    return {**body, **changes}


def commit(core, scope, preview, selected, **kwargs):
    return core.handle("edit_apply",dict(**scope,ticket=preview["ticket"],confirmed=True,selected=selected,**kwargs))


def test_review_listen_direct_batch_explicit_selection_and_undo(review):
    first, a, turns = write(review,"甲：📝青何村，青何村。\n乙：青何村。")
    second, b, _ = write(review,"问：青何村？",name="组内/另一稿.docx")
    _, c, _ = write(review,"答：青何村。",project="乙")
    policy=first.parent/"03_政策与档案"
    policy.mkdir()
    (policy/"文件.md").write_text("青何村",encoding="utf8")
    skip=first.parent/"普通资料.txt"
    skip.write_text("青何村",encoding="utf8")
    digest=[p.read_bytes() for p in (first,second)]
    pending=dict(type="listen",target="corrected",segment_id=turns[0]["id"],start=1,
                 original="青何村",suggestion="",reason="建议回听")
    review.add_proposals(a["project"],a["rel_path"],a["version"],[pending],"agent")
    pid=review.handle("open",a)["proposals"][0]["id"]
    args=edit(a,turns[0],reach="project",proposal_id=pid)
    plan=review.handle("edit_preview",args)
    assert len(plan["items"])==4 and plan["excluded"][0]["path"]==skip.name
    assert plan["items"][0]["before"]=="📝"
    assert review.handle("open",a)["pending"]==1
    assert review.handle("terms",a)["terms"]==[]
    result=commit(review,a,plan,[0,1,3],save_to=["project","global"])
    assert result["changed"]==3 and result["files"]==2 and result["terms_added"]==2
    with pytest.raises(InputProblem):
        commit(review,a,plan,[2])
    approved=review.handle("open",a)
    assert approved["pending"]==0 and approved["segments"][0]["corrected"]=="📝青河村，青河村。"
    assert approved["segments"][0]["original"]=="📝青何村，青何村。"
    assert approved["segments"][1]["corrected"]=="青何村。"
    assert approved["proposals"][0]["id"]==pid and approved["proposals"][0]["type"]=="text"
    assert review.handle("open",b)["segments"][0]["corrected"]=="青河村？"
    assert review.handle("open",c)["segments"][0]["corrected"]=="青何村。"
    assert not review.published_keys()
    assert review.handle("scan",a)["added"]==1
    assert [p.read_bytes() for p in (first,second)]==digest
    assert review.handle("edit_undo",dict(**a,edit=result["edit"]))["changed"]==3
    restored=review.handle("open",a)
    assert restored["proposals"][0]["type"]=="listen" and restored["proposals"][0]["status"]=="pending"
    assert restored["segments"][0]["corrected"]=="📝青何村，青何村。"
    assert len(restored["proposals"]) == restored["pending"] == 2  # original agent and later scan
    assert review.handle("open", b)["pending"] == 0 and not review.handle("open", b)["proposals"]
    assert "已撤销新增修正" in review.export(dict(b, format="md", target="history"))[1].decode()
    retry = review.handle("edit_preview", dict(edit(a, turns[0]), reach="project", proposal_id=pid))
    assert any(item["path"] == b["rel_path"] and not item.get("blocked") for item in retry["items"])
    assert review.handle("open",b)["segments"][0]["corrected"]=="青何村？"
    assert len(review.handle("terms",dict(**a,include_global=True))["terms"])==2


def test_reuse_previous_approval_and_protect_rejected(review):
    _, a, turns=write(review,"青何村，青何村，青何村。")
    seg=turns[0]
    for pos in (0,4):
        review.handle("propose",dict(edit(a,seg),start=pos))
    rows=review.handle("open",a)["proposals"]
    for p,status in zip(rows,["approved","rejected"]):
        review.handle("decide",dict(**a,id=p["id"],status=status))
    plan=review.handle("edit_preview",edit(a,seg,proposal_id=rows[0]["id"],reach="file"))
    assert [bool(r["blocked"]) for r in plan["items"]]==[True,True,False]
    with pytest.raises(InputProblem):
        commit(review,a,plan,[0,1,2])
    plan=review.handle("edit_preview",edit(a,seg,proposal_id=rows[0]["id"],reach="file"))
    commit(review,a,plan,[2])
    assert review.handle("open",a)["segments"][0]["corrected"]=="青河村，青何村，青河村。"
    assert review.handle("terms",a)["terms"]==[]


def test_atomic_rollback_on_source_change_or_term_conflict(review):
    _, a, turns=write(review,"青何村。")
    other, b, _=write(review,"青何村。",name="乙.txt")
    args=edit(a,turns[0],reach="project")
    plan=review.handle("edit_preview",args)
    other.write_text("已被修改",encoding="utf8")
    with pytest.raises(InputProblem):
        commit(review,a,plan,[0,1],save_to=["global"])
    assert not review.handle("open",a)["proposals"]
    assert not review.handle("terms",dict(**a,include_global=True))["terms"]
    review.handle("term_add",dict(**a,alias="青何村",canonical="清合村"))
    plan=review.handle("edit_preview",args)
    assert len(plan["excluded"])==1
    with pytest.raises(InputProblem):
        commit(review,a,plan,[0],save_to=["file","project"])
    assert not review.handle("open",a)["proposals"] and len(review.handle("terms",a)["terms"])==1
    plan=review.handle("edit_preview",args)
    review.handle("propose",edit(a,turns[0]))
    with pytest.raises(InputProblem):
        commit(review,a,plan,[0])
    for indexes in ([],[0,0],[-1],[False],[99]):
        with pytest.raises(InputProblem):
            commit(review,a,review.handle("edit_preview",args),indexes)


def test_terms_precedence_speaker_scope_and_manual_accept(review):
    _, a, turns=write(review,"说话人 1：青何村。\n说话人 1：青何村。")
    _, b, _=write(review,"说话人 1：青何村。",name="另一稿.txt")
    _, c, _=write(review,"说话人 1：青何村。",project="乙")
    review.handle("propose",edit(a,turns[0]))
    p=review.handle("open",a)["proposals"][0]
    review.handle("decide",dict(**a,id=p["id"],status="approved",suggestion="青禾村",save_to=["file"]))
    for layer,canonical in (("project","清合村"),("global","青河村")):
        review.handle("term_add",dict(**a,term_scope=layer,canonical=canonical,alias="青何村"))
    for doc,expected in ((a,"青禾村"),(b,"清合村"),(c,"青河村")):
        rows=review.handle("terms",dict(**doc,include_global=True))["terms"]
        assert [t["canonical"] for t in effective_terms(rows,doc["rel_path"])]==[expected]
        assert review.handle("scan",doc)["added"]==1
        assert review.handle("open",doc)["proposals"][-1]["suggestion"]==expected
    for layer in ("project","global"):
        with pytest.raises(InputProblem):
            review.handle("term_add",dict(**a,term_scope=layer,kind="speaker",canonical="A01",alias="说话人 1"))
    args=edit(a,turns[0],type="speaker",original="说话人 1",suggestion="A01",start=0)
    with pytest.raises(InputProblem):
        review.handle("edit_preview",dict(args,reach="project"))
    preview=review.handle("edit_preview",dict(args,reach="file"))
    commit(review,a,preview,[0,1],save_to=["file"])
    assert all(t["corrected_speaker"]=="A01" for t in review.handle("open",a)["segments"])
    assert not review.handle("scan",b)["added"]
    assert not review.handle("terms",c)["terms"]
    review.store.delete_project_references("甲")
    assert review.handle("terms",dict(**c,include_global=True))["terms"][0]["scope"]=="global"


def test_readonly_overlay_and_unpublished_changes(review):
    file,a,turns=write(review,"青何村。",project="外部")
    raw=file.read_bytes()
    submit=lambda **kw:commit(review,a,review.handle("edit_preview",edit(a,turns[0],**kw)),[0])
    submit()
    assert review.handle("open",a)["segments"][0]["corrected"]=="青河村。"
    review.handle("confirm",a)
    doc=review.handle("open",a)
    group=submit(suggestion="清合村",proposal_id=doc["proposals"][0]["id"])
    assert review.handle("open",a)["dirty"]
    assert review.published("外部",a["rel_path"])["segments"][0]["corrected"]=="青河村。"
    review.handle("edit_undo",dict(**a,edit=group["edit"]))
    assert not review.handle("open",a)["dirty"] and file.read_bytes()==raw


def test_global_terms_require_explicit_external_grant(client_review):
    client, engine, service, _=client_review
    model(engine)
    post(client,"job_price",PRICE)
    post(client,"term_add",dict(**OPEN,term_scope="global",alias="青何村",canonical="青河村",reason="私密依据"))
    pre=post(client,"job_preview",dict(API,include_terms=True))
    assert not pre["terms"]
    pre=post(client,"job_preview",dict(API,include_global_terms=True))
    assert pre["terms"]==1 and pre["include_global_terms"] and not service.calls
    start(client,API,pre)
    wait(client)
    assert "青河村" in str(service.calls) and "私密依据" not in str(service.calls)
    data=start(client,dict(AGENT,include_terms=True))
    auth, code=credentials(data)
    post(client,"bridge",dict(**auth,tool="claim_review_task",code=code))
    post(client,"bridge",dict(**auth,tool="get_review_batch"))
    assert not post(client,"bridge",dict(**auth,tool="lookup_review_terms",batch_id=1))["terms"]
    assert not client.post("/api/review/bridge",json=dict(**auth,tool="edit_apply")).is_success
    post(client,"job_stop",dict(**SCOPE,id=data["job"]["id"]))


def test_bulk_new_file_archive_exclusion_spreadsheet_and_history(review):
    import base64
    source,scope,turns=write(review,"青何村。")
    nested=source.parent/"01_访谈转录"/"第二稿.txt"
    nested.parent.mkdir()
    nested.write_text("青何村，青何村。",encoding="utf8")
    archive=source.parent/"政策与档案"/"政策.txt"
    archive.parent.mkdir()
    archive.write_bytes(nested.read_bytes())
    plan=review.handle("edit_preview",edit(scope,turns[0],reach="project"))
    assert len(plan["items"])==3
    assert "01_访谈转录/第二稿.txt" not in review.history_paths("甲")
    group=commit(review,scope,plan,[0,1,2])
    assert group["current_id"] and group["changed"]==3
    assert review.handle("open",dict(project="甲",rel_path="01_访谈转录/第二稿.txt"))["segments"][0]["corrected"]=="青河村，青河村。"
    history=review.export(dict(**scope,target="history",format="md"))[1].decode()
    assert group["edit"] in history and "同批共 3 处" in history
    raw="标准写法,已知错写,类型,核验依据\n河源镇,河源正,地名,测试"
    body=dict(**scope,base64=base64.b64encode(raw.encode()).decode(),filename="示例.csv")
    assert review.handle("term_import",dict(**body,term_scope="file"))["added"]==1
    assert review.handle("term_import",dict(**body,term_scope="global"))["added"]==1
    assert len(review.handle("terms",dict(project="乙",include_global=True))["terms"])==1
    assert len(review.handle("terms",{"project":"甲"})["terms"])==1
    assert review.handle("terms",{"project":"甲","rel_path":"01_访谈转录/第二稿.txt"})["terms"]==[]
    term=review.handle("terms",dict(project="乙",include_global=True))["terms"][0]
    with pytest.raises(InputProblem):
        review.handle("term_delete",dict(**scope,id=term["id"]))
    assert review.handle("term_delete",dict(**scope,id=term["id"],term_scope="global"))["deleted"]==1
    assert not review.handle("terms",dict(project="乙",include_global=True))["terms"]


def test_homophone_precedence_even_when_an_outer_layer_has_the_exact_spelling(review):
    text = "青河村，晴河村，清河村，庆河村。"
    _, a, _ = write(review, text)
    _, b, _ = write(review, text, name="另一稿.txt")
    _, c, _ = write(review, text, project="乙")
    for layer, name in (("file", "青河村"), ("project", "庆河村"), ("global", "清河村")):
        review.handle("term_add", dict(**a, term_scope=layer, canonical=name))
    for doc, expected in ((a, "青河村"), (b, "庆河村"), (c, "清河村")):
        assert review.handle("scan", doc)["added"] == 3
        state = review.handle("open", doc)
        assert all(p["suggestion"] == expected and p["status"] == "pending" and
                   p["original"] != expected for p in state["proposals"])
        assert state["segments"][0]["corrected"] == text
        assert not review.handle("scan", doc)["added"]


def test_homophone_priority_preserves_same_layer_exact_and_explicit_terms(review):
    _, doc, _ = write(review, "青河村，清河村，晴河村。")
    for name, alias in (("青河村", ""), ("清河村", ""), ("清河村", "晴河村")):
        review.handle("term_add", dict(**doc, term_scope="project", canonical=name, alias=alias))
    assert review.handle("scan", doc)["added"] == 1
    proposal = review.handle("open", doc)["proposals"][0]
    assert (proposal["original"], proposal["suggestion"]) == ("晴河村", "清河村")


def test_legacy_undo_visible_only_in_history_without_rewriting_database(review):
    _, doc, turns = write(review, "青何村。")
    plan = review.handle("edit_preview", edit(doc,turns[0]))
    group = commit(review, doc, plan, [0])
    review.handle("edit_undo",dict(**doc,edit=group["edit"]))
    with review.db:
        review.db.execute("UPDATE cleaning_proposals SET status='pending' WHERE version=?", (doc["version"],))
    assert review.handle("open", doc)["proposals"] == []
    assert review.handle("list", doc)["files"][0]["pending"] == 0
    assert review.store.cleaning_summary(doc["project"])["pending_proposals"] == 0
    assert review.db.execute("SELECT status FROM cleaning_proposals WHERE version=?", (doc["version"],)).fetchone()[0]=="pending"
    assert "已撤销新增修正" in review.export(dict(doc, format="md", target="history"))[1].decode()
    review.handle("propose", edit(doc,turns[0]))
    assert review.handle("open", doc)["pending"]==1
