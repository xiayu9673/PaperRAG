"""Synthetic consent, grouping, approval, location and publication contracts."""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from docx import Document
from starlette.testclient import TestClient

from paper_rag import review_groups
from paper_rag.feedback import InputProblem
from paper_rag.review_core import ReviewCore
from paper_rag.review_eval.snapshot import from_core
from paper_rag.web_server import create_app
from tests.test_backup import library as library
from tests.test_review_core import apply, write
from tests.test_review_core import review as review
from tests.test_review_pipeline import make_engine

SAMPLE = "说话人 1 00:00:05\n青何村,乡亲们  修整水渠。\n说话人 2 00:01:12\n河岸,沿线种了树;水渠畅通。"


def prepare(core, text=SAMPLE, name="访谈.txt", project="甲"):
    path, scope, turns = write(core, text, name, project)
    core.handle("scan", scope)
    return path, scope, turns


def proposal(turn, old, new, kind="entity", **args):
    x = dict(
        segment_id=turn["id"],
        type=kind,
        original=old,
        suggestion=new,
        start=turn["original"].index(old) if kind != "speaker" else 0,
        target="readable" if kind == "format" else "corrected",
    )
    return dict(x, **args)


def add(core, scope, *items, source="agent"):
    return core.add_proposals(scope["project"], scope["rel_path"], scope["version"], list(items), source)


def state(core, scope):
    return core.handle("open", scope)


def preview(core, scope, kind="format", **args):
    return core.handle("decision_preview", dict(scope, kind=kind, **args))


def commit(core, scope, pv, ids, **kwargs):
    return core.handle(
        "decision_apply", dict(scope, ticket=pv["ticket"], selected=ids, confirmed=True, **kwargs)
    )


def undo(core, scope, saved):
    return core.handle("decision_undo", dict(scope, decision_group=saved["decision_group"], confirmed=True))


def get_ids(pv):
    return [p["id"] for p in pv["items"]]


def test_format_preview_document_paragraph_exclusion_undo_and_history(review):
    path, scope, turns = prepare(review)
    original = path.read_bytes()
    before = state(review, scope)
    assert before["decision_counts"]["format"] == 4
    one = preview(review, scope, segment_id=turns[0]["id"])
    assert len(one["items"]) == 2 and one["items"][0]["time"] == "00:00:05"
    whole = preview(review, scope)
    assert state(review, scope) == before
    chosen = get_ids(whole)
    result = commit(review, scope, whole, chosen[1:])
    assert result["approved"] == 3 and not result["rejected"]
    doc = state(review, scope)
    assert doc["pending"] == 1
    assert doc["segments"][0]["readable"] == "青何村,乡亲们 修整水渠。"
    assert doc["segments"][1]["readable"] == "河岸，沿线种了树；水渠畅通。"
    assert all(s["corrected"] == s["original"] for s in doc["segments"])
    assert sum(p.get("undo_group") == result["decision_group"] for p in doc["proposals"]) == 3
    with pytest.raises(InputProblem):
        commit(review, scope, one, get_ids(one))
    with pytest.raises(InputProblem):
        commit(review, scope, whole, chosen)
    review.handle("confirm", scope)
    assert undo(review, scope, result)["changed"] == 3
    again = state(review, scope)
    assert again["pending"] == 4 and not again["dirty"]
    assert all(s["readable"] == s["original"] for s in again["segments"])
    with pytest.raises(InputProblem):
        undo(review, scope, result)
    for fmt in ("md", "docx"):
        _, data = review.export(dict(scope, target="history", format=fmt))
        report = (
            data.decode() if fmt == "md" else " ".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
        )
        assert "已撤销本批决定" in report and result["decision_group"] in report
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "sensitive",
    [
        "当场发了２０元",
        "这户共分得九亩地",
        "以公斤为单位",
        "我们并不确定",
        "他记不清了",
        "那回大概收了",
        "很难确认具体时间",
        "呃，当时在场",
        "他讲的是方言",
        "自我改口重新说",
        "我们没有答应",
        "我冇看过",
        "听不清",
        "that is not correct",
        "（沉默）",
    ],
)
def test_even_an_agent_format_label_cannot_make_protected_words_batchable(review, sensitive):
    _, scope, turns = write(review, f"答：乡亲们,在村里讨论{sensitive}。")
    t = turns[0]
    add(review, scope, dict(proposal(t, ",", "，", "format"), low_risk=True, status="approved", confidence=1))
    (p,) = state(review, scope)["proposals"]
    assert p["lane"] == "individual" and p["status"] == "pending"
    with pytest.raises(InputProblem):
        preview(review, scope)
    with pytest.raises(InputProblem):
        review.handle("approve_format", dict(scope, segment_id=t["id"]))
    assert state(review, scope)["segments"][0]["original"] == state(review, scope)["segments"][0]["readable"]


def test_exact_rule_is_selected_by_truth_not_human_looking_reason(review):
    text = "说话人 1 00:00:01\n青何村和青何村是同名吗？\n说话人 2 00:00:05\n说的是清河村。\n说话人 1 00:00:18\n后来青何村修桥。"
    _, scope, turns = write(review, text)
    review.handle(
        "term_add", dict(scope, kind="地名", canonical="青河村", alias="青何村", reason="合成核名表")
    )
    review.handle("term_add", dict(scope, canonical="研究者甲", alias="说话人 1", kind="speaker"))
    fake = dict(
        proposal(turns[1], "清河村", "青河村"),
        spelling_match="exact",
        rule_id=1,
        reason="已核实的词条",
        confidence=1,
    )
    add(review, scope, fake)
    review.handle("scan", scope)
    doc = state(review, scope)
    assert doc["decision_counts"]["exact"] == 3
    assert doc["decision_counts"]["listen"] == 1
    assert doc["decision_counts"]["individual"] == 2
    assert doc["proposals"][0]["lane"] == "listen"
    assert "spelling_match" not in doc["proposals"][0]
    focus = next(p for p in doc["proposals"] if p["lane"] == "exact")
    pv = preview(review, scope, "exact", id=focus["id"])
    assert pv["rule"]["scope"] == "project" and pv["rule"]["reason"] == "合成核名表"
    assert [item["start"] for item in pv["items"]] == [0, 4, 2]
    assert pv["items"][-1]["time"] == "00:00:18"
    with pytest.raises(InputProblem):
        commit(review, scope, pv, [doc["proposals"][0]["id"]])
    pv = preview(review, scope, "exact", id=focus["id"])
    result = commit(review, scope, pv, get_ids(pv)[1:])
    new = state(review, scope)
    assert new["segments"][0]["corrected"] == "青何村和青河村是同名吗？"
    assert new["segments"][1]["corrected"] == "说的是清河村。"
    assert new["segments"][2]["corrected"] == "后来青河村修桥。"
    assert new["decision_counts"]["exact"] == 1
    assert len(review.handle("terms", scope)["terms"]) == 2
    assert undo(review, scope, result)["changed"] == 2
    assert state(review, scope)["decision_counts"]["exact"] == 3


def test_rule_rediscovery_precedence_and_new_glossary_never_upgrade_old_homophone(review):
    _, a, _ = write(review, "青何村召开专题讨论。")
    _, b, _ = write(review, "青何村召开专题讨论。", "另一访谈.txt")
    _, c, _ = write(review, "青何村召开专题讨论。", project="乙")
    review.handle("term_add", dict(a, canonical="青河村"))
    review.handle("scan", a)
    assert state(review, a)["proposals"][0]["lane"] == "listen"
    review.handle("term_add", dict(a, canonical="青河村", alias="青何村"))
    review.handle("scan", a)
    assert state(review, a)["proposals"][0]["lane"] == "listen"
    review.handle("scan", b)
    (row,) = state(review, b)["proposals"]
    assert row["lane"] == "exact"
    pb = preview(review, b, "exact", id=row["id"])
    assert not review.handle("scan", c)["added"]
    review.handle("term_add", dict(b, canonical="青禾村", alias="青何村", term_scope="file"))
    with pytest.raises(InputProblem):
        commit(review, b, pb, get_ids(pb))
    assert state(review, b)["proposals"][0]["lane"] == "individual"
    assert not review.handle("terms", c)["terms"]


def test_unverified_fact_is_recoverable_but_never_evidence(review):
    path, scope, turns = write(review, "说话人 1 00:00:02\n当年他们去了街道。")
    add(
        review,
        scope,
        proposal(turns[0], "当年", "据称在春天", "fact"),
        proposal(turns[0], "街道", "", "listen"),
    )
    fact, listen = state(review, scope)["proposals"]
    with pytest.raises(InputProblem):
        apply(review, scope, listen, "unverified")
    with pytest.raises(InputProblem, match="出处"):
        apply(review, scope, fact)
    apply(review, scope, fact, "unverified", note="等查现场手册。")
    recorded = state(review, scope)
    assert recorded["pending"] == 1 and recorded["decision_counts"]["unverified"] == 1
    assert recorded["decision_counts"]["unresolved"] == 2 and not recorded["segments"][0]["annotations"]
    assert not review.store.cleaning_summary("甲")["approved_proposals"]
    for target in ("corrected", "readable"):
        md = review.export(dict(scope, target=target, format="md"))[1].decode()
        assert "春天" not in md and "现场手册" not in md
    history = review.export(dict(scope, target="history", format="md"))[1].decode()
    assert "已阅，未核实" in history and "等查现场手册" in history
    apply(review, scope, listen)
    next_doc = state(review, scope)
    assert next_doc["decision_counts"]["retained_listen"] == 1
    assert next_doc["decision_counts"]["unresolved"] == 2
    assert not next_doc["pending"]
    with pytest.raises(InputProblem):
        review.handle("confirm", dict(scope, decision_stamp=next_doc["decision_stamp"]))
    review.handle("confirm", dict(scope, decision_stamp=next_doc["decision_stamp"], include_pending=True))
    published = review.published("甲", path.name)
    assert "春天" not in str(published) and "手册" not in str(published)
    assert published["segments"][0]["corrected"] == turns[0]["original"]
    apply(review, scope, fact, "pending")
    assert state(review, scope)["proposals"][0]["review_note"] == "等查现场手册。"
    apply(review, scope, fact, evidence="乡镇工作录 第 8 页")
    note = next(x for x in state(review, scope)["segments"][0]["annotations"] if x["type"] == "fact")
    assert note["evidence"] == "乡镇工作录 第 8 页"


def test_pending_conflicts_are_parallel_and_unrelated_edits_can_continue(review):
    f, s, turns = write(review, "甲 00:00:02\n田野甲乙丙丁戊己庚辛，年初开工。")
    t = turns[0]
    add(
        review,
        s,
        proposal(t, "甲乙", "村民"),
        proposal(t, "乙丙丁", "干部们"),
        proposal(t, "丁戊", "家属"),
        proposal(t, "年初", "年末", "text"),
    )
    d = state(review, s)
    first, second, third, independent = d["proposals"]
    assert d["decision_counts"]["conflict"] == 3 and independent["lane"] == "individual"
    with pytest.raises(InputProblem, match="裁决"):
        apply(review, s, first)
    apply(review, s, independent)
    p = preview(review, s, "conflict", id=first["id"])
    assert get_ids(p) == [first["id"], second["id"], third["id"]]
    assert p["items"][0]["rivals"] == [second["id"]]
    outcome = commit(review, s, p, [first["id"]])
    assert (outcome["approved"], outcome["rejected"]) == (1, 1)
    d = state(review, s)
    assert [p["status"] for p in d["proposals"]] == ["approved", "rejected", "pending", "approved"]
    assert d["segments"][0]["corrected"] == "田野村民丙丁戊己庚辛，年末开工。"
    assert not d["decision_counts"]["conflict"]
    assert undo(review, s, outcome)["changed"] == 2
    assert state(review, s)["decision_counts"]["conflict"] == 3
    p = preview(review, s, "conflict", id=second["id"])
    outcome = commit(review, s, p, [], reject_all=True)
    assert outcome["rejected"] == 3 and not outcome["approved"]
    assert state(review, s)["segments"][0]["corrected"] == t["original"].replace("年初", "年末")


def test_human_decision_wins_and_no_new_candidate_can_overwrite_it(review):
    _, scope, turns = write(review, "甲 00:00:07\n青何村位于桥头。")
    t = turns[0]
    add(review, scope, proposal(t, "青何村", "青河社区"))
    (first,) = state(review, scope)["proposals"]
    apply(review, scope, first)
    add(review, scope, proposal(t, "青何村", "青荷镇"), proposal(t, "何村", "合乡"))
    d = state(review, scope)
    a, b, c = d["proposals"]
    assert a["status"] == "approved"
    assert d["decision_counts"]["conflict"] == 2
    pv = preview(review, scope, "conflict", id=b["id"])
    assert [p["id"] for p in pv["accepted"]] == [a["id"]]
    assert all(item["blocked"] for item in pv["items"])
    with pytest.raises(InputProblem):
        commit(review, scope, pv, [c["id"]])
    pv = preview(review, scope, "conflict", id=b["id"])
    saved = commit(review, scope, pv, [], reject_all=True)
    assert saved["changed"] == 2 and saved["approved"] == 0
    assert state(review, scope)["segments"][0]["corrected"] == "青河社区位于桥头。"
    undo(review, scope, saved)
    assert state(review, scope)["proposals"][0]["status"] == "approved"


@pytest.mark.parametrize("format_span", ["whole", "part"])
def test_format_waits_for_wording_and_relocates_only_surviving_punctuation(review, format_span):
    _, scope, turns = write(review, "说话人 1 00:00:01\n🌿青何村,河边建了桥。")
    t = turns[0]
    original = t["original"]
    raw = original if format_span == "whole" else ","
    add(
        review,
        scope,
        proposal(t, raw, raw.replace(",", "，"), "format"),
        proposal(t, "青何村,河边", "青河社区,河边"),
    )
    fmt, entity = state(review, scope)["proposals"]
    assert fmt["lane"] == "deferred" and not fmt["protected"] and entity["lane"] == "individual"
    with pytest.raises(InputProblem):
        apply(review, scope, fmt)
    with pytest.raises(InputProblem):
        preview(review, scope)
    apply(review, scope, entity)
    d = state(review, scope)
    assert d["proposals"][0]["repositioned"] and d["proposals"][0]["lane"] == "format"
    pv = preview(review, scope)
    (line,) = pv["items"]
    assert line["before"].endswith("青河社区") and line["display_start"] == 5
    assert line["original"] == "," and line["suggestion"] == "，"
    result = commit(review, scope, pv, get_ids(pv))
    updated = state(review, scope)
    s = updated["segments"][0]
    assert s["original"] == original and s["corrected"] == "🌿青河社区,河边建了桥。"
    assert s["readable"] == "🌿青河社区，河边建了桥。"
    snap = from_core(review, "甲", scope["rel_path"], scope["version"], "readable")
    assert snap["segments"][0]["candidate"] == s["readable"]
    undo(review, scope, result)
    assert state(review, scope)["segments"][0]["readable"] == s["corrected"]
    apply(review, scope, entity, "pending")
    assert state(review, scope)["proposals"][0]["lane"] == "deferred"


def test_material_change_consuming_the_mark_is_held_for_review(review):
    _, scope, turns = write(review, "甲 00:00:01\n青何村,村民参加大会。")
    t = turns[0]
    add(review, scope, proposal(t, ",", "，", "format"), proposal(t, "青何村,", "青河村的"))
    fmt, word = state(review, scope)["proposals"]
    apply(review, scope, word)
    d = state(review, scope)
    assert d["proposals"][0]["protected"] and d["proposals"][0]["lane"] == "deferred"
    with pytest.raises(InputProblem):
        apply(review, scope, fmt)
    assert d["segments"][0]["readable"] == "青河村的村民参加大会。"


@pytest.mark.parametrize(
    "tamper",
    [
        "project",
        "clock",
        "source",
        "term",
        "version",
        "role",
        "other",
        "epoch",
        "same_path",
        "selection",
        "confirmed",
    ],
)
def test_every_batch_revalidates_its_scope_and_does_not_partly_write(review, tamper):
    path, scope, turns = prepare(review)
    plan = preview(review, scope)
    payload = dict(scope, ticket=plan["ticket"], selected=get_ids(plan), confirmed=True)
    if tamper == "project":
        prepare(review, project="乙")
        payload["project"] = "乙"
    elif tamper == "clock":
        review.handle("time", dict(scope, segment_id=turns[0]["id"], start=15))
    elif tamper == "source":
        path.write_text("其他原件。", "utf8")
    elif tamper == "term":
        review.handle("term_add", dict(scope, alias="青何村", canonical="青河村"))
    elif tamper == "version":
        payload["version"] = "another"
    elif tamper == "role":
        review.store.upsert_annotation(kb="primary", project="甲", relative_path=path.name, tags=["作者旧稿"])
    elif tamper == "other":
        add(review, scope, proposal(turns[0], "青何村", "青河村"))
    elif tamper == "epoch":
        review.store._project_epochs["甲"] = review.store.project_epoch("甲") + 1
    elif tamper == "same_path":
        _, other, _ = prepare(review, name="二稿.txt")
        payload["rel_path"] = other["rel_path"]
        payload["version"] = other["version"]
    elif tamper == "selection":
        payload["selected"].append(True)
    else:
        payload["confirmed"] = False
    with pytest.raises(InputProblem):
        review.handle("decision_apply", payload)
    assert all(p["status"] == "pending" for p in review._proposals(scope["version"]))


def test_one_commit_for_concurrent_previews_and_atomic_undo_after_later_change(review):
    _, scope, _ = prepare(review)
    with closing(make_engine(review.engine.config.config_path)) as e:
        other = ReviewCore(e)
        both = [(c, preview(c, scope)) for c in (review, other)]
        barrier = Barrier(2)

        def act(inputs):
            core, pv = inputs
            barrier.wait(timeout=5)
            try:
                return commit(core, scope, pv, get_ids(pv))
            except InputProblem:
                return None

        with ThreadPoolExecutor(2) as pool:
            (outcome,) = [r for r in pool.map(act, both) if r]
        assert outcome["approved"] == 4
        already = state(review, scope)
        apply(other, scope, already["proposals"][0], "pending")
        with pytest.raises(InputProblem):
            undo(review, scope, outcome)
        d = state(review, scope)
        assert d["pending"] == 1 and d["decision_counts"]["approved"] == 3
        assert not any("undo_group" in p for p in d["proposals"])
        with pytest.raises(InputProblem):
            review.handle(
                "confirm", dict(scope, decision_stamp=already["decision_stamp"], include_pending=True)
            )
        assert not review.published_keys()


def test_group_transaction_rolls_back_on_late_change_or_failure(review, monkeypatch):
    path, scope, _ = prepare(review, project="外部")
    original = path.read_bytes()
    pv = preview(review, scope)
    count = 0
    save = review_groups.save

    def after(*a, **kw):
        nonlocal count
        save(*a, **kw)
        count += 1
        if count == 3:
            raise InputProblem("模拟事务中断")

    with monkeypatch.context() as guard:
        guard.setattr(review_groups, "save", after)
        with pytest.raises(InputProblem, match="事务中断"):
            commit(review, scope, pv, get_ids(pv))
    assert state(review, scope)["pending"] == 4
    pv = preview(review, scope)
    result = commit(review, scope, pv, get_ids(pv))
    assert result["changed"] == 4
    assert not state(review, scope)["pending"]
    undo(review, scope, result)
    assert path.read_bytes() == original


@pytest.mark.parametrize("blocks", [50, 60, 75])
def test_mixed_scale_partial_publication_and_republication_keep_evidence_independent(review, blocks):
    from paper_rag.review_index import ReviewIndex
    from tests.benchmark_v29_decisions import prepare as mixed
    from tests.test_review_batch import plan, request
    from tests.test_review_pipeline import post

    path, scope, turns = mixed(review, project="甲", blocks=blocks)
    untouched = path.read_bytes()
    other_path, other, _ = write(review, "说话人 1 00:00:09\n青何村也修路。", "另一份.txt")
    _, outside, _ = write(review, "青何村修路。", project="乙")
    review.handle("scan", other)
    assert not review.handle("scan", outside)["added"]
    assert not review.engine.sync_primary().errors
    original = state(review, scope)
    assert original["pending"] == 10 * blocks
    for k in ("individual", "listen", "exact", "format", "conflict"):
        assert original["decision_counts"][k] == blocks * 2
    fmt = preview(review, scope)
    with (
        closing(ReviewIndex(review.engine, ReviewCore(review.engine))) as reader,
        TestClient(create_app(engine=review.engine)) as client,
    ):
        selected = get_ids(fmt)[1:]
        grouped = commit(review, scope, fmt, selected)
        assert grouped["changed"] == 2 * blocks - 1
        fact = next(p for p in original["proposals"] if p["type"] == "fact")
        apply(review, scope, fact, "unverified", note="本机待查。")
        focus = next(p for p in original["proposals"] if p["lane"] == "exact")
        terms = preview(review, scope, "exact", id=focus["id"])
        assert len(terms["items"]) == 2 * blocks
        assert terms["items"][-1]["segment_id"] == turns[(blocks - 1) * 7 + 1]["id"]
        assert terms["items"][-1]["start"] == 6
        applied = commit(review, scope, terms, get_ids(terms)[::2])
        assert state(review, other)["pending"] == 1 and not state(review, outside)["proposals"]
        other_bytes = other_path.read_bytes()
        selected = state(review, scope)["proposals"]
        primary = next(p for p in selected if p["id"] == focus["id"])
        reuse = review.handle(
            "edit_preview",
            dict(
                scope,
                reach="project",
                proposal_id=primary["id"],
                **{
                    k: primary[k] for k in ("segment_id", "type", "original", "suggestion", "start", "target")
                },
            ),
        )
        assert reuse["individual"] and len(reuse["items"]) == 2 * blocks + 1
        (target,) = [r for r in reuse["items"] if r["path"] == other_path.name]
        assert not target["blocked"]
        copied = review.handle(
            "edit_apply", dict(scope, ticket=reuse["ticket"], selected=[target["slot"]], confirmed=True)
        )
        assert copied["changed"] == 1
        assert state(review, other)["segments"][0]["corrected"] == "青河村也修路。"
        assert not state(review, outside)["proposals"]
        review.handle("edit_undo", dict(scope, edit=copied["edit"]))
        assert state(review, other)["pending"] == 1 and other_path.read_bytes() == other_bytes
        conflict = next(p for p in original["proposals"] if p["lane"] == "conflict")
        choices = preview(review, scope, "conflict", id=conflict["id"])
        decided = commit(review, scope, choices, [get_ids(choices)[1]])
        assert decided["changed"] == 2
        doc = state(review, scope)
        assert doc["decision_counts"]["unverified"] == 1
        assert all(s["corrected"] == "青河村修桥，青何村又修渠。" for s in doc["segments"][1::7])
        assert doc["segments"][5]["corrected"] == "签字当天开过会。"
        assert doc["segments"][12]["corrected"] == "签字前开过会。"
        assert all(s["corrected"] == "嗯。" for s in doc["segments"][6::7])
        item = plan(client)["综合访谈.txt"]
        assert item["decision_counts"] == doc["decision_counts"]
        assert not client.post("/api/review/publish_item", json=request(item)).is_success
        saved = post(client, "publish_item", request(item, include_pending=True))
        assert saved["indexed"]
        opts = dict(project="甲", mode="keyword", top_k=5)
        assert reader.search(**opts, query="签字当天", exact_phrase="签字当天")
        pub = review.published("甲", scope["rel_path"])
        assert "本机待查" not in str(pub) and "发文日期待查" not in str(pub)
        for word in ["签字后", "21户", "受访者甲"]:
            assert word not in str(pub)
        assert undo(review, scope, decided)["changed"] == 2
        assert undo(review, scope, applied)["changed"] == blocks
        assert state(review, scope)["dirty"]
        assert reader.search(**opts, query="签字当天", exact_phrase="签字当天")
        new = plan(client)["综合访谈.txt"]
        assert new["stamp"] != item["stamp"]
        res = post(client, "publish_item", request(new, include_pending=True))
        assert res["indexed"] and res["published_id"] != pub["version"]
        assert not reader.search(**opts, query="签字当天", exact_phrase="签字当天")
        assert not reader.search(**opts, query="青河村修桥", exact_phrase="青河村修桥")
        assert reader.search(**opts, query="青何村修桥", exact_phrase="青何村修桥")
        assert path.read_bytes() == untouched and "青何村" in other_path.read_text("utf-8-sig")


def test_written_resolution_keeps_candidates_separate_and_undo_restores_both(review):
    f, s, turns = write(review, "甲 00:00:01\n青何村办了个集市。")
    add(review, s, proposal(turns[0], "青何村", "青河村"), proposal(turns[0], "青何村", "清河村"))
    first, second = state(review, s)["proposals"]
    for value in ("", "  ", first["suggestion"]):
        pv = preview(review, s, "conflict", id=first["id"])
        with pytest.raises(InputProblem):
            commit(review, s, pv, [first["id"]], manual=value)
    pv = preview(review, s, "conflict", id=first["id"])
    saved = commit(review, s, pv, [first["id"]], manual="青荷村")
    d = state(review, s)
    assert d["segments"][0]["corrected"] == "青荷村办了个集市。"
    assert d["proposals"][1]["status"] == "rejected"
    h = d["proposals"][0]["history"]
    assert [v["suggestion"] for v in h] == ["青河村", "青荷村"] and h[-1]["human_revision"]
    assert not review.handle("terms", s)["terms"]
    log = review.export(dict(s, target="history", format="md"))[1].decode()
    assert "人工另写" in log and "因采用建议" in log and "未采用　清河村" in log
    assert "保留原文　清河村" not in log
    assert undo(review, s, saved)["changed"] == 2
    again = state(review, s)
    assert again["decision_counts"]["conflict"] == 2
    assert [p["suggestion"] for p in again["proposals"]] == ["青河村", "清河村"]
    assert again["segments"][0]["original"] == again["segments"][0]["corrected"]
    # Independent use of the old manual editor must not auto-reject its rivals.
    apply(review, s, second, suggestion="青禾村")
    d = state(review, s)
    assert d["proposals"][0]["status"] == "pending" and d["proposals"][0]["protected"] == 1
    pv = preview(review, s, "conflict", id=first["id"])
    with pytest.raises(InputProblem, match="覆盖"):
        commit(review, s, pv, [first["id"]], manual="青合村")
    assert state(review, s)["segments"][0]["corrected"].startswith("青禾村")


def test_unverified_remains_private_when_source_evidence_later_supplied(review):
    path, s, turns = write(review, "乙：后来见到过公文。")
    add(review, s, dict(proposal(turns[0], "公文", "某通知", "fact"), evidence="一个未经核实的提示"))
    (p,) = state(review, s)["proposals"]
    apply(review, s, p, "unverified", note="个人备注原样待查")
    assert review.handle("list", s)["files"][0]["unverified"] == 1
    assert state(review, s)["decision_counts"]["unresolved"] == 1
    with pytest.raises(InputProblem):
        apply(review, s, p)
    apply(review, s, p, evidence="合成通知 正文第 3 条")
    review.handle("confirm", s)
    pub = review.published("甲", path.name)
    assert "个人备注原样待查" not in str(pub)
    assert pub["segments"][0]["annotations"][0]["evidence"] == "合成通知 正文第 3 条"
    assert pub["segments"][0]["corrected"] == "后来见到过公文。"
    assert "个人备注原样待查" in review.export(dict(s, target="history", format="md"))[1].decode()


def test_rule_confirmation_cannot_be_forged_or_lost_across_preview(review):
    _, scope, turns = write(review, "青何村办集市。")
    review.handle("term_add", dict(scope, alias="青何村", canonical="青河村"))
    review.handle("scan", scope)
    (p,) = state(review, scope)["proposals"]
    pv = preview(review, scope, "exact", id=p["id"])
    with review.store._lock, review.db:
        review.db.execute("UPDATE cleaning_rules SET confirmed_by_human=0 WHERE id=?", (p["rule_id"],))
    with pytest.raises(InputProblem):
        commit(review, scope, pv, [p["id"]])
    (updated,) = state(review, scope)["proposals"]
    assert updated["lane"] == "individual" and updated["unconfirmed_rule"]
    with pytest.raises(InputProblem):
        preview(review, scope, "exact", id=p["id"])


def test_prior_manual_keep_conflicting_spelling_never_silently_grouped(review):
    _, s, turns = write(review, "青何村办起了集市。")
    add(review, s, proposal(turns[0], "青何村", "青荷村"))
    apply(review, s, state(review, s)["proposals"][0], "rejected")
    review.handle("term_add", dict(s, canonical="青河村", alias="青何村"))
    review.handle("scan", s)
    kept, other = state(review, s)["proposals"]
    assert kept["status"] == "rejected"
    assert other["lane"] == "individual" and other["previously_kept"]
    with pytest.raises(InputProblem):
        preview(review, s, "exact", id=other["id"])
    assert state(review, s)["segments"][0]["corrected"] == turns[0]["original"]


@pytest.mark.parametrize("mode", ["term", "role", "binding"])
def test_manual_reuse_rechecks_terms_role_and_scope_review(review, mode):
    _, s, turns = write(review, "甲：青何村和青何村。")
    ref = dict(s, **proposal(turns[0], "青何村", "青河村"), reach="file")
    pre = review.handle("edit_preview", ref)
    assert pre["individual"]
    if mode == "term":
        review.handle("term_add", dict(s, canonical="清河村", alias="青何村"))
    elif mode == "role":
        review.store.upsert_annotation(
            kb="primary", project="甲", relative_path=s["rel_path"], tags=["作者旧稿"]
        )
    else:
        review.store._project_epochs["甲"] = review.store.project_epoch("甲") + 1
    with pytest.raises(InputProblem):
        review.handle("edit_apply", dict(s, ticket=pre["ticket"], confirmed=True, selected=[0, 1]))
    assert not review._proposals(s["version"])


def test_same_version_human_review_guard_legacy_ready_and_no_automatic_approval(review):
    f, s, turns = prepare(review)
    d = state(review, s)
    pv = preview(review, s)
    ids = get_ids(pv)
    with pytest.raises(InputProblem):
        commit(review, s, pv, ids, manual="被替换")
    with pytest.raises(InputProblem):
        review.handle("decision_apply", dict(s, ticket="missing", selected=ids, confirmed=True))
    task = dict(s, decision_stamp=d["decision_stamp"], include_pending=True)
    apply(review, s, d["proposals"][0], "rejected")
    with pytest.raises(InputProblem):
        review.handle("confirm", task)
    assert not review.published("甲", f.name)
    assert state(review, s)["pending"] == 3


def test_unrelated_changes_and_deferred_alternatives_cannot_be_discarded_by_resolution(review):
    _, s, turns = write(review, "甲：青何村,村民合议;大家出工。")
    t = turns[0]
    # The two format anchors share the village name and must both wait for its correction.
    add(
        review,
        s,
        proposal(t, "青何村,", "青何村，", "format"),
        proposal(t, "何村,村", "何村，村", "format"),
        proposal(t, "青何村", "青河村"),
        proposal(t, "青何村", "青荷村"),
        proposal(t, ";", "；", "format"),
    )
    d = state(review, s)
    assert [p["lane"] for p in d["proposals"]] == ["deferred", "deferred", "conflict", "conflict", "format"]
    safe = preview(review, s)
    assert len(safe["items"]) == 1
    commit(review, s, safe, get_ids(safe))
    candidates = preview(review, s, "conflict", id=d["proposals"][2]["id"])
    assert len(candidates["items"]) == 2
    commit(review, s, candidates, [get_ids(candidates)[1]])
    d = state(review, s)
    assert d["decision_counts"]["pending"] == 2
    assert d["decision_counts"]["conflict"] == 2
    assert d["segments"][0]["readable"] == "青荷村,村民合议；大家出工。"
    choices = preview(review, s, "conflict", id=d["proposals"][1]["id"])
    commit(review, s, choices, [get_ids(choices)[0]])
    assert state(review, s)["segments"][0]["readable"] == "青荷村，村民合议；大家出工。"


def test_bad_suggestion_kind_and_cross_source_preview_are_no_write(review):
    _, s, turns = write(review, "甲 00:00:05\n共同修渠，分工明确。")
    item = dict(
        proposal(turns[0], "修渠", "修路", "format"), low_risk=True, source="manual", status="approved"
    )
    add(review, s, item)
    d = state(review, s)
    assert d["decision_counts"]["format"] == 0 and d["decision_counts"]["individual"] == 1
    with pytest.raises(InputProblem):
        preview(review, s, "format")
    assert not review.handle("terms", s)["terms"]
    assert state(review, s)["segments"][0]["readable"] == turns[0]["original"]


def test_multiple_merging_format_preserves_unrelated_insertion_and_correction(review):
    _, s, turns = write(review, "甲：青何村,村民合议;桥头村里。")
    t = turns[0]
    add(
        review,
        s,
        proposal(t, "青何村", "青荷村"),
        proposal(t, "青何村,", "青何村，", "format"),
        proposal(t, "桥头", "桥头旁"),
        proposal(t, "村里", "社区"),
    )
    items = state(review, s)["proposals"]
    for i in (0, 2, 3):
        apply(review, s, items[i])
    pre = preview(review, s)
    commit(review, s, pre, get_ids(pre))
    doc = state(review, s)
    assert doc["segments"][0]["corrected"] == "青荷村,村民合议;桥头旁社区。"
    assert doc["segments"][0]["readable"] == "青荷村，村民合议;桥头旁社区。"
    assert "applied_span" not in doc["proposals"][2]
    assert "applied_span" not in doc["proposals"][3]


def test_mcp_tools_remain_proposal_only_with_or_without_a_running_review(review):
    from paper_rag import review_mcp

    with TestClient(create_app(engine=review.engine)) as c:
        _, s, _ = prepare(review)
        pv = preview(review, s)
        for op in (
            "decision_apply",
            "decision_preview",
            "decision_undo",
            "decide",
            "approve_format",
            "confirm",
        ):
            assert op not in review_mcp.TOOLS
            resp = c.post(
                "/api/review/bridge",
                json=dict(
                    s,
                    ticket=pv["ticket"],
                    tool=op,
                    selected=get_ids(pv),
                    confirmed=True,
                    batch_id=1,
                    proposals=[],
                ),
            )
            assert not resp.is_success
        assert state(review, s)["pending"] == 4
        assert not review.published_keys()


def test_long_single_utterance_reuses_only_same_snapshot_risk_and_exact_positions(review, monkeypatch):
    from paper_rag import review_rules

    sentence = "沿河路边修缮灌渠，群众平日负责管理。" * 8 + ",乡里商议。"
    raw = sentence * 750
    path, scope, turns = write(review, "说话人 1 00:00:03\n" + raw)
    original = path.read_bytes()
    assert len(raw) == 112500 and len(turns) == 1
    checks = []
    before = review_rules._format_line

    def count(text):
        checks.append(len(text))
        return before(text)

    monkeypatch.setattr(review_rules, "_format_line", count)
    rows = [
        dict(
            type="format",
            target="readable",
            segment_id=turns[0]["id"],
            original=",",
            suggestion="，",
            start=len(sentence) * i + sentence.index(","),
        )
        for i in range(750)
    ]
    assert add(review, scope, *rows) == 750 and checks == [len(raw)]
    pv = preview(review, scope)
    assert checks == [len(raw)] * 2 and len(pv["items"]) == 750
    assert [p["display_start"] for p in pv["items"]] == [p["start"] for p in rows]
    saved = commit(review, scope, pv, get_ids(pv)[::2])
    # A fresh check on submit. Never retain a prior authorization or text cache.
    assert checks == [len(raw)] * 3
    after = state(review, scope)
    (s,) = after["segments"]
    assert s["readable"] == (sentence.replace(",", "，") + sentence) * 375
    assert s["corrected"] == raw == s["original"]
    assert after["pending"] == 375
    undo(review, scope, saved)
    assert state(review, scope)["segments"][0]["readable"] == raw
    assert original == path.read_bytes()


def test_candidate_clock_version_export_and_batch_undo_after_restart(review):
    _, scope, _ = prepare(review)
    pv = preview(review, scope)
    saved = commit(review, scope, pv, get_ids(pv))
    with closing(make_engine(review.engine.config.config_path)) as e:
        reloaded = ReviewCore(e)
        doc = state(reloaded, scope)
        assert not doc["pending"] and len({p["undo_group"] for p in doc["proposals"]}) == 1
        assert undo(reloaded, scope, saved)["changed"] == 4
    assert state(review, scope)["pending"] == 4


@pytest.mark.parametrize(
    "material",
    [
        "不是青何村，是另一处。",
        "青何村，不对，我说错了。",
        "记不清，应该是青何村。",
        "方言里叫青何村。",
        "仅青何村交费。",
    ],
)
def test_exact_glossary_inside_denial_uncertainty_or_dialect_needs_individual_attention(review, material):
    _, scope, _ = write(review, material + "\n说话人 2 00:03:00\n青何村修了路。")
    review.handle("term_add", dict(scope, alias="青何村", canonical="青河村"))
    review.handle("scan", scope)
    d = state(review, scope)
    assert d["proposals"][0]["lane"] == "individual" and d["proposals"][0]["sensitive_rule"]
    valid = d["proposals"][-1]
    pv = preview(review, scope, "exact", id=valid["id"])
    assert get_ids(pv) == [valid["id"]]
    with pytest.raises(InputProblem):
        commit(review, scope, pv, [d["proposals"][0]["id"]])
    assert not state(review, scope)["decision_counts"]["approved"]


@pytest.mark.parametrize(
    "kind,old,new",
    [
        ("单位", "密", "米"),
        ("数量", "伍户", "五户"),
        ("数字", "仨", "叁"),
        ("程度", "极少", "很少"),
        ("时间", "翌日", "当天"),
    ],
)
def test_numeric_units_roles_and_degree_never_join_exact_rule_bulk(review, kind, old, new):
    _, scope, _ = write(review, "答：记录写成了" + old + "。")
    review.handle("term_add", dict(scope, alias=old, canonical=new, kind=kind))
    review.handle("scan", scope)
    (item,) = state(review, scope)["proposals"]
    assert item["lane"] == "individual" and item["sensitive_rule"]
    with pytest.raises(InputProblem):
        preview(review, scope, "exact", id=item["id"])


@pytest.mark.parametrize("light", [True, False])
def test_restored_batch_decisions_and_notes_have_no_old_tickets(library, light):
    from tests.test_backup import restore, run

    engine, client, _ = library
    core = ReviewCore(engine)
    scope = {"project": "Alpha", "rel_path": "甲.txt"}
    doc = state(core, scope)
    scope["version"] = doc["version"]
    original = (engine.config.primary_dir / "Alpha" / "甲.txt").read_bytes()
    core.handle("term_add", dict(scope, canonical="青河村", alias="青何村"))
    core.handle("scan", scope)
    named = next(p for p in state(core, scope)["proposals"] if p["lane"] == "exact")
    pv = preview(core, scope, "exact", id=named["id"])
    saved = commit(core, scope, pv, get_ids(pv))
    first = doc["segments"][0]
    add(core, scope, proposal(first, "村名", "需查地名册", "fact"))
    fact = next(p for p in state(core, scope)["proposals"] if p["type"] == "fact")
    apply(core, scope, fact, "unverified", note="仅留本地备查")
    core.handle("confirm", scope)
    # A new pending row and an unspent ticket belong to this instance only.
    add(core, scope, proposal(first, "村名", "地名"), proposal(first, "村名", "街道名"))
    other = state(core, scope)["proposals"][-1]
    ticket = preview(core, scope, "conflict", id=other["id"])
    before = state(core, scope)
    restore(client, run(client, "create", light=light))
    with closing(make_engine(engine.config.config_path)) as target:
        core2 = ReviewCore(target)
        after = state(core2, scope)
        assert before["decision_counts"] == after["decision_counts"]
        assert before["proposals"] == after["proposals"]
        assert after["decision_counts"]["unverified"] == 1 and after["decision_counts"]["conflict"] == 2
        assert after["segments"][1]["corrected"].endswith("青河村。")
        assert "仅留本地备查" not in str(core2.published("Alpha", "甲.txt"))
        with pytest.raises(InputProblem):
            commit(core2, scope, ticket, [other["id"]])
        assert undo(core2, scope, saved)["changed"] == 1
        assert state(core2, scope)["dirty"]
        assert (target.config.primary_dir / "Alpha" / "甲.txt").read_bytes() == original


def test_marked_fact_with_no_pending_is_not_preselected_for_bulk_publication(review):
    from tests.test_review_batch import plan, request
    from tests.test_review_pipeline import post

    path, s, turns = write(review, "说话人 1 00:01:00\n当时已有公示。")
    add(review, s, proposal(turns[0], "当时", "政策开始时间待查", "fact"))
    (fact,) = state(review, s)["proposals"]
    apply(review, s, fact, "unverified", note="核对原始公告")
    review.handle("check", dict(s, segment_id=turns[0]["id"], checked=True))
    with TestClient(create_app(engine=review.engine)) as c:
        info = plan(c)[path.name]
        assert info["pending"] == 0 and info["decision_counts"]["unresolved"] == 1
        assert not c.post("/api/review/publish_item", json=request(info)).is_success
        assert post(c, "publish_item", request(info, include_pending=True))["indexed"]
        assert "公告" not in str(review.published("甲", path.name))
        assert state(review, s)["decision_counts"]["unverified"] == 1
