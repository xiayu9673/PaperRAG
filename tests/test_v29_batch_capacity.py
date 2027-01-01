"""Synthetic transcripts, audited wire bodies, simulated truncation and resume."""

from __future__ import annotations

import json
from collections import defaultdict
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from paper_rag import llm_client, review_jobs
from paper_rag import review_packing as packing
from paper_rag.config import LlmConfig
from paper_rag.feedback import InputProblem
from paper_rag.review_core import ReviewCore
from paper_rag.task_tracker import TaskTracker
from paper_rag.web_server import create_app
from tests.test_review_jobs import (
    AGENT,
    API,
    BASE,
    OPEN,
    PRICE,
    SCOPE,
    credentials,
    model,
    post,
    start,
    wait,
)
from tests.test_review_jobs import review as review


def turns(values):
    return [
        dict(
            original=text,
            id=f"local-only-{i:08d}",
            speaker=f"说话人 {i % 3 + 1}",
            start=1.25 * i,
            location=f"本机位置 {i}",
        )
        for i, text in enumerate(values)
    ]


def assemble(values, cfg=None, *, options=None, terms=(), policy=None):
    planner = packing.Planner(options or {}, cfg, policy)
    original = turns(values)
    body, snippets = planner.document("private.md", original, 1, terms)
    checks = list(planner.pack("private.md", snippets, True))
    return original, planner, body, checks


def check_coordinates(original, batches, checks):
    seen = defaultdict(int)
    tokens = set()
    for batch in batches + checks:
        for s in batch.segments:
            source = original[s["turn"] - 1]
            assert s["segment_id"] not in tokens
            tokens.add(s["segment_id"])
            assert s["time"] == source["start"] and s["speaker"] == source["speaker"]
            assert s["raw_id"] == source["id"]
            i = s["offset"]
            assert source["original"][i : i + len(s["text"])] == s["text"]
            if not batch.check:
                assert seen[source["id"]] == i
                seen[source["id"]] += len(s["text"])
            item = dict(
                segment_id=s["segment_id"],
                type="listen",
                target="corrected",
                original=s["text"][-1:],
                start=len(s["text"]) - 1,
                reason="听辨",
            )
            (normalized,) = batch.normalize([item])
            assert normalized["segment_id"] == source["id"] and normalized["start"] == i + len(s["text"]) - 1
    assert seen == {t["id"]: len(t["original"]) for t in original}


@pytest.mark.parametrize("width", [20, 40, 80, 200])
@pytest.mark.parametrize("kind", ["api", "agent"])
def test_short_turns_reduce_batches_without_dropping_one_character(width, kind):
    text = ("这个问答只作合成检查。共计两万四千个字。" * 2000)[:24000]
    values = [text[i : i + width] for i in range(0, len(text), width)]
    config = LlmConfig() if kind == "api" else None
    original, planner, body, checks = assemble(values, config)
    assert checks
    check_coordinates(original, body, checks)
    prior = list(review_jobs._legacy_batches("private.md", list(review_jobs._legacy_parts(original, 1)), []))
    assert len(body) < len(prior)
    if width == 20:
        assert len(body) <= 0.4 * len(prior)
    for b in body + checks:
        assert (
            b.wire_bytes <= planner.capacity.limit(config) and b.estimated_output <= planner.capacity.output
        )
        for row in b.payload()["segments"]:
            assert set(row) == {"segment_id", "text", "speaker"}
        assert "local-only-" not in str(b.messages()) and "private.md" not in str(b.messages())


@pytest.mark.parametrize("provider", ["gemini", "anthropic", "openai_compatible", "deepseek"])
def test_budget_matches_real_http_serialization_and_only_approved_terms(provider, monkeypatch):
    cfg = LlmConfig(
        provider=provider, api_key="never-in-budget", model="mock", base_url="https://service.invalid/v1"
    )
    terms = [
        dict(kind="地名", alias=f"乡社{i:03d}", canonical=f"巷社{i:03d}", reason="私人笔记", rel_path="")
        for i in range(60)
    ]
    terms.append(dict(kind="地名", alias="乡社001", canonical="其他稿专名", rel_path="elsewhere.md"))

    class Archive:
        def search(self, *a, **kw):
            return [
                dict(
                    id="P1",
                    title="合成公示",
                    location="页 1",
                    excerpt="已获准：" + ("合成" * 50),
                    rel_path="secret-path",
                    stamp="secret-stamp",
                )
            ]

    values = [f'乡社{i:03d}，他说"复核\\备案"。🏚️' + "长文" * 80 for i in range(60)]
    original, planner, batches, checks = assemble(
        values, cfg, terms=terms, options=dict(context_limit=8192, output_limit=2048), policy=Archive()
    )
    assert len(batches) > 3 and checks
    check_coordinates(original, batches, checks)
    sent = []

    def respond(req):
        sent.append(req.content)
        assert b"never-in-budget" not in req.content
        raw = '{"proposals":[]}'
        content = (
            dict(candidates=[dict(finishReason="STOP", content=dict(parts=[dict(text=raw)]))])
            if provider == "gemini"
            else dict(stop_reason="end_turn", content=[dict(type="text", text=raw)])
            if provider == "anthropic"
            else dict(choices=[dict(finish_reason="stop", message=dict(content=raw))])
        )
        return httpx.Response(200, json=content)

    real = httpx.Client
    monkeypatch.setattr(
        llm_client,
        "httpx",
        SimpleNamespace(
            Client=lambda **kw: real(transport=httpx.MockTransport(respond), **kw),
            Timeout=httpx.Timeout,
            TimeoutException=httpx.TimeoutException,
        ),
    )
    plan = SimpleNamespace(config=cfg, options=planner.options)
    for batch in batches + checks:
        assert review_jobs._ask(plan, batch, None) == []
        assert len(sent[-1]) == batch.wire_bytes <= planner.capacity.limit(cfg)
        source = sent[-1].decode()
        assert "合成公示" in source
        assert not any(s in source for s in ("secret-path", "私人笔记", "其他稿专名", "local-only-"))
    assert {term["alias"] for b in batches for term in b.terms} == {t["alias"] for t in terms}


def test_excessive_single_speaker_and_untrusted_capacity_are_rejected(review):
    client, _, provider, _ = review
    for change in (
        dict(context_limit=True),
        dict(context_limit=123),
        dict(output_limit="4096"),
        dict(context_limit=8192, output_limit=8192),
    ):
        assert not client.post(BASE + "job_preview", json=dict(AGENT, **change)).is_success
    assert not provider.calls
    planner = packing.Planner(dict(context_limit=8192), None, None)
    rows = turns(["一"])
    rows[0]["speaker"] = "姓名" * 3000
    with pytest.raises(InputProblem, match="超出容量"):
        planner.document("private.md", rows, 1, [])


def test_long_turn_spans_at_natural_boundary_and_dense_suspicions():
    # Protect the proper noun that straddles the 4000-character hard limit.
    before = "开" * 3998
    content = before + "青何村" + "沿河" * 500 + "。" + "这个这个去年是2024年，不对，应该是2023年。" * 75
    terms = [dict(kind="地名", alias="青何村", canonical="青河村")]
    original, planner, body, checks = assemble(["嗯。", content, "不是。", "对。"], terms=terms)
    check_coordinates(original, body, checks)
    assert len(body) > 4
    assert "青何村" in [s["text"][:3] for b in body for s in b.segments if s["turn"] == 2]
    assert any("青何村" in s["text"] for b in checks for s in b.segments)
    assert all(b.estimated_output <= planner.capacity.output for b in body + checks)
    raw = "甲" * 2300 + "。" + "乙" * 1800
    _, _, natural, _ = assemble([raw])
    assert natural[0].segments[0]["text"].endswith("。")
    for batch in natural:
        segment = batch.segments[0]
        with pytest.raises(InputProblem):
            batch.normalize(
                [
                    dict(
                        type="fold",
                        segment_id=segment["segment_id"],
                        target="readable",
                        original=segment["text"],
                    )
                ]
            )
    _, _, fewer, _ = assemble(["平淡陈述。" * 700])
    _, _, more, _ = assemble(["发放10元。" * 700])
    assert len(more) > len(fewer)


@pytest.mark.parametrize(
    "flag",
    [
        {"choices": [{"finish_reason": "length"}]},
        {"stop_reason": "max_tokens"},
        {"candidates": [{"finishReason": "MAX_TOKENS"}]},
        {"truncated": True},
        {"partial": True},
        {"complete": False},
        {"has_more": True},
        {"status": "incomplete"},
    ],
)
def test_even_parseable_completion_can_be_truncated(flag):
    with pytest.raises(packing.Incomplete):
        packing.require_complete({"proposals": [], **flag})


def test_paid_truncation_needs_new_preview_and_subdivides_only_failed_range(review):
    client, engine, _, source = review
    model(engine)
    post(client, "job_price", PRICE)
    calls = []

    def simulator(**kw):
        batch = json.loads(kw["messages"][1]["content"])
        calls.append(batch)
        if len(calls) == 2:
            return '{"proposals":[],"truncated":true}'
        return '{"proposals":[]}'

    with TestClient(create_app(engine=engine, llm_transport_override=simulator)) as c:
        first = post(c, "job_preview", API)
        started = start(c, API, first)["job"]
        job = wait(c, "error")
        assert job["split_pending"] and job["done"] == 1 and job["added"] == 0
        assert len(calls) == 2 and job["completed_chars"] > 0
        retry = dict(**SCOPE, retry_id=started["id"])
        new = post(c, "job_preview", retry)
        assert new["requests"] == first["requests"] and new["split_retry"]
        assert new["remaining_chars"] + job["completed_chars"] == first["chars"]
        assert new["cost_max"] and len(calls) == 2
        assert not c.post(
            BASE + "job_start", json=dict(**SCOPE, ticket=new["ticket"], confirmed=False)
        ).is_success
        start(c, retry, new)
        finished = wait(c)
        assert finished["completed_chars"] == first["chars"]
        assert calls.count(calls[0]) == 1
        assert [s["text"] for call in calls[2:4] for s in call["segments"]]
        assert "".join(s["text"] for call in calls[2:4] for s in call["segments"]) == "".join(
            s["text"] for s in calls[1]["segments"]
        )
        stored = post(c, "job_record", dict(**SCOPE, id=started["id"]))["job"]
        assert stored["batch_version"] == 2 and stored["subdivisions"] == [1]
        assert len(stored["batch_ranges"]) == stored["total"] == stored["done"]
        assert stored["source_versions"] == [post(c, "open", OPEN)["version"]]
        assert stored["delivered_through"] == stored["done"]
        assert "青何村" not in str(stored)


def test_agent_reports_limit_and_never_commits_partial_edits(review):
    c, engine, _, _ = review
    result = start(c, AGENT)
    auth, code = credentials(result)
    post(c, "bridge", {**auth, "tool": "claim_review_task", "code": code})
    batch = post(c, "bridge", dict(**auth, tool="get_review_batch"))
    partial = dict(
        **auth,
        batch_id=1,
        tool="submit_review_proposals",
        complete=False,
        proposals=[
            dict(
                segment_id=batch["segments"][0]["segment_id"],
                type="listen",
                original="青何村",
                target="corrected",
            )
        ],
    )
    assert not c.post(BASE + "bridge", json=partial).is_success
    assert not post(c, "open", OPEN)["proposals"]
    failed = wait(c, "error")
    assert failed["split_pending"] and not failed["done"]
    retry = post(c, "job_preview", dict(**SCOPE, retry_id=failed["id"]))
    assert (
        retry["split_retry"]
        and retry["requests"] is None
        and retry["batches"] + retry["checks"] > failed["total"]
    )
    assert not c.post(BASE + "bridge", json={**auth, "tool": "get_review_batch"}).is_success


def test_clock_change_prevents_start_and_mid_delivery(review):
    c, engine, _, _ = review
    opened = post(c, "open", OPEN)
    target = dict(OPEN, version=opened["version"], segment_id=opened["segments"][0]["id"])
    pre = post(c, "job_preview", AGENT)
    post(c, "time", dict(target, start=202, end=206))
    assert not c.post(BASE + "job_start", json=dict(**SCOPE, ticket=pre["ticket"], confirmed=True)).is_success
    result = start(c, AGENT)
    auth, code = credentials(result)
    post(c, "bridge", dict(**auth, tool="claim_review_task", code=code))
    post(c, "time", dict(target, start=201, end=206))
    assert not c.post(BASE + "bridge", json=dict(**auth, tool="get_review_batch")).is_success
    assert not wait(c, "error")["done"]


def test_v1_missing_recipe_uses_its_original_message_positions(review):
    client, engine, _, _ = review
    jobs = review_jobs.ReviewJobs(engine, ReviewCore(engine), TaskTracker())
    old = jobs._plan("Alpha", AGENT, continuing={"batch_version": 1})
    record = dict(
        id="pre-v2",
        task_id="origtask",
        status="stopped",
        **old.options,
        project="Alpha",
        done=1,
        claimed=False,
        added=0,
        total=len(old.batches),
        started_at="2026-12-01",
    )
    with jobs.store._lock, jobs.db:
        jobs.db.execute(
            "INSERT INTO review_jobs VALUES(?,?,?,?)",
            (record["id"], "Alpha", old.fingerprint, json.dumps(record, ensure_ascii=False)),
        )
    retry = dict(**SCOPE, retry_id=record["id"])
    pv = post(client, "job_preview", retry)
    assert pv["batch_version"] == 1 and pv["done"] == 1
    assert pv["batches"] + pv["checks"] == len(old.batches) - 1
    job = start(client, retry, pv)
    auth, code = credentials(job)
    post(client, "bridge", dict(**auth, tool="claim_review_task", code=code))
    batch = post(client, "bridge", dict(**auth, tool="get_review_batch"))
    assert batch["batch_id"] == 2 and batch["segments"] == old.batches[1].payload()["segments"]
    post(client, "job_stop", dict(**SCOPE, id=record["id"]))


def test_changed_capacity_does_not_bypass_uncertain_charge(review):
    client, engine, provider, _ = review
    model(engine)
    post(client, "job_price", PRICE)
    before_failure = post(client, "job_preview", dict(API, context_limit=16384))

    def uncertain(**kw):
        raise TimeoutError("Synthetic disconnect")

    with TestClient(create_app(engine=engine, llm_transport_override=uncertain)) as c:
        start(c, API)
        prior = wait(c, "error")
        assert prior["needs_cost_check"]
    # A ticket issued before the uncertain response cannot supersede it.
    assert not client.post(
        BASE + "job_start",
        json=dict(**SCOPE, confirmed=True, ticket=before_failure["ticket"], cost_checked=True),
    ).is_success
    assert not client.post(BASE + "job_preview", json=API).is_success
    for args in (dict(API, paths=["一号.txt", "二号.txt"]), dict(API, output_limit=2048)):
        pv = post(client, "job_preview", args)
        assert pv["needs_cost_check"] and pv["other_unsettled"] == 1
        assert not client.post(
            BASE + "job_start", json=dict(**SCOPE, confirmed=True, ticket=pv["ticket"])
        ).is_success
    assert not post(client, "job_preview", dict(API, paths=["二号.txt"]))["needs_cost_check"]
    assert not post(client, "job_preview", AGENT)["needs_cost_check"]
    assert not provider.calls
    pv = post(client, "job_preview", dict(API, output_limit=2048))
    post(client, "job_start", dict(**SCOPE, confirmed=True, ticket=pv["ticket"], cost_checked=True))
    assert wait(client)["done"] == pv["requests"]
    assert len(provider.calls) == pv["requests"]


def test_second_cut_and_recovery_preserve_the_actual_interrupted_ranges(review):
    client, engine, _, _ = review
    model(engine)
    post(client, "job_price", PRICE)
    calls = []

    def model_cut(**kw):
        calls.append(json.loads(kw["messages"][1]["content"]))
        return '{"proposals": [' if len(calls) in (2, 4) else '{"proposals":[]}'

    def body(i):
        return "".join(row["text"] for row in calls[i]["segments"])

    with TestClient(create_app(engine=engine, llm_transport_override=model_cut)) as c:
        job = start(c, API)["job"]
        target = dict(**SCOPE, id=job["id"])
        retry = dict(**SCOPE, retry_id=job["id"])
        for done in [1, 2]:
            stopped = wait(c, "error")
            assert stopped["done"] == done and stopped["split_pending"]
            read = post(c, "job_record", target)["job"]
            assert read["last_incomplete_range"] == read["batch_ranges"][done]
            pv = post(c, "job_preview", retry)
            assert pv["split_retry"] and pv["done"] == done and len(calls) == done * 2
            start(c, retry, pv)
        result = wait(c)
        record = post(c, "job_record", target)["job"]
        assert record["completed_chars"] == record["planned_chars"]
        assert result["done"] == job["total"] + 2
        assert record["subdivisions"] == [1, 2]
        assert record["batch_clocks"][0] == 201
        assert len(record["batch_clocks"]) == record["total"]
        assert [a["last_incomplete_range"][2] for a in record["attempts"]] == [len(body(1)), len(body(3))]
        assert body(1) == body(2) + body(3)
        assert body(3) == body(4) + body(5)
        assert calls.count(calls[0]) == calls.count(calls[2]) == 1


def test_oversized_agent_submission_is_not_accepted_as_a_whole_batch(review):
    client, _, _, _ = review
    auth, code = credentials(start(client, AGENT))
    post(client, "bridge", dict(**auth, tool="claim_review_task", code=code))
    row = post(client, "bridge", dict(**auth, tool="get_review_batch"))
    reply = dict(**auth, batch_id=row["batch_id"], tool="submit_review_proposals", proposals=[{}] * 201)
    assert not client.post(BASE + "bridge", json=reply).is_success
    done = wait(client, "error")
    assert not done["done"] and done["split_pending"] and not post(client, "open", OPEN)["proposals"]


def test_clock_change_during_proposal_commit_rolls_back_the_checkpoint(review, monkeypatch):
    c, _, _, _ = review
    previous = ReviewCore.add_proposals

    def before_insert(core, *a, **kwargs):
        doc = core.handle("open", OPEN)
        core.handle(
            "time", dict(OPEN, version=doc["version"], segment_id=doc["segments"][0]["id"], start=120)
        )
        return previous(core, *a, **kwargs)

    auth, code = credentials(start(c, AGENT))
    post(c, "bridge", dict(**auth, tool="claim_review_task", code=code))
    batch = post(c, "bridge", dict(**auth, tool="get_review_batch"))
    monkeypatch.setattr(ReviewCore, "add_proposals", before_insert)
    reply = dict(
        **auth,
        tool="submit_review_proposals",
        batch_id=1,
        proposals=[
            dict(
                segment_id=batch["segments"][0]["segment_id"],
                type="entity",
                target="corrected",
                original="青何村",
                suggestion="青河村",
            )
        ],
    )
    assert not c.post(BASE + "bridge", json=reply).is_success
    assert not post(c, "open", OPEN)["proposals"]
    assert not post(c, "job_status", SCOPE)["job"]["done"]
    assert not c.post(BASE + "bridge", json=dict(**auth, tool="get_review_batch")).is_success
    assert not wait(c, "error")["done"]


@pytest.mark.parametrize("protected", ["2025年12月17日", "13.47万元", "10:37:02", "青何村", "é", "👩‍🌾"])
def test_fallback_split_preserves_dates_names_and_unicode_boundaries(protected):
    text = "前" * 3999 + protected + "后" * 100
    terms = [dict(kind="地名", alias="青何村", canonical="青河村")]
    _, _, batches, _ = assemble([text], terms=terms)
    assert "".join(s["text"] for b in batches for s in b.segments) == text
    assert any(protected in s["text"] for b in batches for s in b.segments)
    assert not packing.can_subdivide(review_jobs.Batch("a", [dict(text=protected)], [], terms))


def test_renamed_job_progress_keeps_original_recipe_and_next_only(review):
    c, _, _, _ = review
    result = start(c, AGENT)
    auth, code = credentials(result)
    post(c, "bridge", dict(**auth, tool="claim_review_task", code=code))
    post(c, "bridge", dict(**auth, tool="get_review_batch"))
    post(c, "bridge", dict(**auth, tool="submit_review_proposals", batch_id=1, proposals=[]))
    second = post(c, "bridge", dict(**auth, tool="get_review_batch"))
    post(c, "job_stop", dict(**SCOPE, id=result["job"]["id"]))
    moved = c.post("/api/file/move", json=dict(**OPEN, kb="primary", target_sub_kb="访谈/一组"))
    assert moved.is_success
    assert c.post(
        "/api/subkb/rename", json=dict(**SCOPE, kb="primary", old_sub_kb="访谈", new_sub_kb="访谈稿")
    ).is_success
    status = post(c, "job_record", dict(**SCOPE, id=result["job"]["id"]))["job"]
    name = "访谈稿/一组/一号.txt"
    assert status["paths"] == [name] and status["documents"][0]["path"] == name
    assert status["current_path"] == name
    req = dict(**SCOPE, retry_id=result["job"]["id"])
    preview = post(c, "job_preview", req)
    assert preview["remaining_documents"] == [{"path": name, "pending": status["total"] - 1}]
    auth, code = credentials(start(c, req, preview))
    post(c, "bridge", dict(**auth, tool="claim_review_task", code=code))
    assert post(c, "bridge", dict(**auth, tool="get_review_batch"))["segments"] == second["segments"]
    post(c, "job_stop", dict(**SCOPE, id=result["job"]["id"]))


@pytest.mark.parametrize(
    "provider, data",
    [
        ("openai_compatible", dict(usage=dict(prompt_tokens=120, completion_tokens=16, total_tokens=136))),
        ("deepseek", dict(usage=dict(prompt_tokens=120, completion_tokens=16, total_tokens=136))),
        (
            "gemini",
            dict(usageMetadata=dict(promptTokenCount=120, candidatesTokenCount=16, totalTokenCount=136)),
        ),
        ("anthropic", dict(usage=dict(input_tokens=120, output_tokens=16, total_tokens=136))),
    ],
)
def test_usage_receipts_never_replace_missing_usage_with_zero_or_save_raw_provider_content(provider, data):
    job = {}
    data.update(text="不存入任务的服务回包", reason="隐私")
    usage = packing.completion_usage(provider, data)
    assert usage == dict(input_tokens=120, output_tokens=16, total_tokens=136)
    for details in (usage, {}, {"input_tokens": 0}):
        review_jobs.ReviewJobs._account(job, SimpleNamespace(usage=details))
    assert job["usage_receipts"] == 2 and job["usage"] == usage
    assert job["usage_fields"] == dict(input_tokens=2, output_tokens=1, total_tokens=1)
    assert "回包" not in str(job) and "隐私" not in str(job)
    assert packing.completion_usage(provider, {"usage": dict(input_tokens=True, output_tokens=-2)}) == {}


def test_mcp_incomplete_acknowledgement_never_becomes_empty_success_on_legacy_studio(monkeypatch):
    from paper_rag import review_mcp

    posts = []

    def legacy(self, url, json):
        posts.append(json)
        # Previous versions validated proposals but did not know "complete".
        if not isinstance(json.get("proposals"), list):
            return httpx.Response(400, json={"user_message": "请核对返回内容。"})
        return httpx.Response(200, json={"ok": True, "done": 1})

    monkeypatch.setattr(httpx.Client, "post", legacy)
    server = review_mcp.create_server()
    submit = server._tool_manager.get_tool("submit_review_proposals").fn
    for payload in ([], [{"original": "不得回传一半的建议"}]):
        assert not json.loads(submit("mock", 1, payload, complete=False))["ok"]
        assert posts[-1]["complete"] is False and "proposals" not in posts[-1]
    assert json.loads(submit("mock", 1, []))["done"] == 1
    assert posts[-1]["proposals"] == [] and "complete" not in posts[-1]
