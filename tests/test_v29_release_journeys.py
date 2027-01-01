"""Release journeys use fictional documents, real local entry points and no provider accounts."""

from __future__ import annotations

import io
import json
import wave

import numpy as np
import pytest

from paper_rag import backup, mcp_server
from paper_rag.studio_db import PRIMARY_OUTPUT_SUBKB
from paper_rag.transcription import qwen
from tests import test_backup
from tests.portable_backup import session
from tests.test_evidence_workbench import Studio
from tests.test_rag_pipeline import _write_test_config
from tests.test_research_notebook import connection
from tests.test_review_pipeline import post
from tests.test_transcription import BASE, wait
from tests.test_v27_compact_delivery import _tools
from tests.test_v27_paper_approval import manuscript
from tests.test_v29_abstracts import collect, document, unpack, words

library = test_backup.library


def audio_bytes(seconds):
    # Write a short signal repeatedly without keeping an extra hour of PCM in memory.
    target = io.BytesIO()
    tone = (np.sin(np.arange(16000) * (2 * np.pi * 365 / 16000)) * 6000).astype("<i2").tobytes()
    with wave.open(target, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for _ in range(seconds):
            stream.writeframes(tone)
    return target.getvalue()


def test_recording_to_confirmed_quotation_and_bound_audio(tmp_path, monkeypatch):
    path = _write_test_config(tmp_path)
    raw = audio_bytes(465)
    original = "荷风度只批准周二试开。"
    corrected = "荷风渡只批准周二试开。"
    answers = []

    async def reply(data, workspace, key, mode, sequence, offset, duration, **kw):
        assert sequence == len(answers) + 1
        assert kw["context_text"] == (answers[-1][0] if answers else None)
        text = original if sequence == 2 else f"第{sequence}片尚无通行记录。"
        answers.append((text, offset))
        return dict(
            usage={"duration": duration // 1000},
            text=text,
            turns=[
                dict(
                    text=text,
                    start_ms=offset + 100,
                    end_ms=offset + 900,
                    speaker="讲述者",
                    clip=sequence,
                    timing="sentence",
                )
            ],
        )

    monkeypatch.setattr(qwen, "recognize", reply)
    monkeypatch.setenv("PAPER_RAG_CONFIG", str(path))
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    monkeypatch.delenv("PAPER_RAG_LOCKED_PROJECT", raising=False)
    monkeypatch.setattr(mcp_server, "_review_bundle", None)
    with session(path) as (engine, client):
        root = engine.config.primary_dir / "Alpha"
        (root / PRIMARY_OUTPUT_SUBKB).mkdir(parents=True)
        old = f"{PRIMARY_OUTPUT_SUBKB}/旧稿.txt"
        (root / old).write_text(corrected, encoding="utf8")
        (engine.config.primary_dir / "Other").mkdir()
        (engine.config.primary_dir / "Other/不在范围.txt").write_text(corrected, encoding="utf8")
        client.headers["X-PaperRAG-Library"] = backup.workspace(engine.config)
        preview = client.post(
            BASE + "preview?engine=qwen4",
            data=dict(project="Alpha", folder="01_访谈转录", engine="qwen4", mode="both", workspace="ws-1"),
            files={"recording": ("回听合成.wav", raw, "audio/wav")},
        )
        assert preview.is_success and not answers
        started = client.post(
            BASE + "start",
            json=dict(
                project="Alpha", token=preview.json()["token"], key="synthetic_no_network", confirmed=True
            ),
        ).json()
        task = wait(client, started["task_id"])
        assert task["status"] == "done" and len(answers) >= 3
        rel = task["meta"]["path"]
        unchanged = (root / rel).read_bytes()
        scope = dict(project="Alpha", rel_path=rel)
        doc = post(client, "open", scope)
        turn = next(seg for seg in doc["segments"] if original in seg["original"])
        assert abs(turn["start"] - answers[1][1] / 1000) < 1.1
        request = dict(scope, version=doc["version"])
        post(
            client,
            "propose",
            dict(
                request,
                segment_id=turn["id"],
                type="entity",
                target="corrected",
                original="荷风度",
                suggestion="荷风渡",
                reason="回听核对",
            ),
        )
        item = post(client, "open", scope)["proposals"][0]
        assert item["status"] == "pending"
        post(client, "decide", dict(request, id=item["id"], status="approved"))
        version = post(client, "confirm", request)["published_id"]
        assert not engine.sync_primary().errors
        assert (root / rel).read_bytes() == unchanged
    with session(path) as (e, c):
        monkeypatch.setattr(mcp_server, "_engine", e)
        try:
            api = _tools(None)
            hits = json.loads(
                api["search_primary"](
                    project="Alpha", query="荷风渡", mode="keyword", detail="brief", rerank=False
                )
            )
            assert corrected in str(hits) and old not in str(hits) and "不在范围" not in str(hits)
            assert version in str(hits) and "confirmed" in str(hits)
            quotes = [dict(relative_path=n, quote=corrected) for n in [old, rel]]
            a, b = json.loads(api["verify_quotes"](project="Alpha", quotes=quotes))["results"]
            assert a["text_match"] and not a["verified"] and a["evidence_status"] == "working_draft"
            assert b["verified"] and b["status"] == "exact_match"
            uncorrected = json.loads(
                api["verify_quotes"](
                    project="Alpha", edition="original", quotes=[dict(relative_path=rel, quote=original)]
                )
            )["results"][0]
            assert not uncorrected["verified"] and uncorrected["status"] == "original_only"
            pos = 44 + round(turn["start"] * 16000) * 2
            replay = c.get(
                BASE + "bound-audio",
                params=dict(scope, lib=backup.workspace(e.config)),
                headers={"Range": f"bytes={pos}-{pos + 4095}"},
            )
            assert replay.status_code == 206 and replay.content == raw[pos : pos + 4096]
        finally:
            if mcp_server._review_bundle:
                mcp_server._review_bundle[2].close()


def test_publication_screening_to_counterexample_and_reauthorized_footnote(library):
    e, c, _ = library
    folder = e.config.theory_dir / "相互核对"
    data = [
        ("服务", "站点开放后登记人数上升。", "只核对了试点街区。"),
        ("对照", "暂不能归因于增设站点。", "邻近街区同期关停了另一处服务点。"),
    ]
    paths = []
    for title, claim, qualifier in data:
        path = folder / (title + ".pdf")
        paths.append(path.relative_to(e.config.theory_dir).as_posix())
        document(
            path,
            ["《经济研究》2025年第6期", title + "的服务与比较", "摘要：" + claim, "关键词：服务；登记"],
            ["一、样本", qualifier],
        )
    assert not e.sync_theory().errors
    studio = Studio(c, e.config)
    book = studio.call("research/create", title="比较试点", works=["正文"])["id"]
    first = connection(c, studio, book, evidence="quotes")
    pages = collect(lambda **kw: first("get_bibliography", **kw), relative_paths=paths, max_bytes=2048)
    rows = unpack(pages)
    assert all(body in words(rows[title]) for title, body, _ in data)
    result = first("get_document_outline", kb="theory", documents=paths)
    sources = [row["document"] for row in result["documents"]]
    spans = [dict(src, page_start=2, page_end=2) for src in sources]
    text = first("read_document_excerpt", kb="theory", ranges=spans, max_bytes=20000)
    assert not text["partial"] and all(qual in str(text) for title, body, qual in data)
    delivery = text["delivery_id"]
    checks = [dict(doc, page=2, quote=row[2]) for doc, row in zip(sources, data)]
    out = first("verify_quotes", kb="theory", quotes=checks)
    assert out["verified"] == 2
    refs = [
        dict(q, role=role, proof=checked["proof"])
        for q, checked, role in zip(checks, out["results"], ["限定", "反例"])
    ]
    draft = dict(title="解释变化", statement="先核对同期的其他变化。", references=refs, deliveries=[delivery])
    result = first("save_research_entry", kind="counter", data=draft, request_id="first-pass")
    assert result["submitted_as"] == "ai_proposed"
    assert first("save_research_entry", kind="counter", data=draft, request_id="first-pass")["repeated"]
    second = connection(c, studio, book, evidence="quotes")
    assert first("get_research_brief")["authorized"] is False
    saved = second("get_research_brief", view="reading", entry_id=delivery)
    assert saved["total"] >= 2 and all(not row["needs_recheck"] for row in saved["locations"])
    assert second("verify_quotes", kb="theory", quotes=checks)["verified"] == 2
    # Explicitly select evidence and require the researcher's decision on the manuscript.
    keys = [studio.save(p, item[2], kb="theory", page=2) for p, item in zip(paths, data)]
    body = "试点街区的登记有所增加，尚不能归因于布点变化。"
    note = "服务，第2页。对照，第2页。"
    proposal = second(
        "save_research_entry",
        kind="paraphrase",
        request_id="word-ref",
        data=dict(
            title="登记变化",
            statement=body,
            work="正文",
            excerpt=body,
            note_id="1",
            paragraph="1",
            evidence=[dict(id=uid, role=role) for uid, role in zip(keys, ["限定", "反例"])],
        ),
    )
    assert proposal["submitted_as"] == "ai_proposed", proposal
    doc = manuscript(body + "[^1]", definitions={1: note})

    def audit(document, **kw):
        return studio.call("research/audit", book=book, work="正文", document=document, **kw)

    assert audit(doc)["bindings"][0]["decision"] == "ai_proposed"
    studio.call(
        "research/decision",
        book=book,
        entry_id=proposal["id"],
        confirmed=True,
        request_id="decision1",
        decision="accepted",
    )
    assert audit(doc)["bindings"][0]["decision"] == "accepted"
    revised = manuscript("所有街区均因布点变化而增加。[^1]", definitions={1: note})
    changed = audit(revised, baseline=doc)["bindings"][0]
    assert changed["status"] == "review" and not changed["text_match"]


def test_backup_cannot_launder_unrelated_scope_or_legacy_stamp(tmp_path):
    from paper_rag import review_runtime as runtime

    roots = {"Alpha": tmp_path / "old"}
    content = "d" * 64
    good = runtime.plan_at(content, "Alpha", roots["Alpha"])
    portable = runtime.archive_stamp(good, "Alpha", roots)
    assert portable == "transfer2:" + content
    assert runtime.archive_stamp(good, "Alpha", {"Alpha": tmp_path / "moved"}) == good
    assert runtime.archive_stamp(good, "Beta", {"Beta": roots["Alpha"]}) == good
    assert runtime.archive_stamp(content, "Alpha", roots) == content
    assert runtime.plan_at(content, "Alpha", tmp_path / "new") != good


@pytest.mark.parametrize("light", [False, True])
def test_relocated_review_rechecks_scope_before_retry(tmp_path, monkeypatch, light):
    from tests import portable_review as pr
    from tests.test_backup import restore, run

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    path = _write_test_config(tmp_path)
    with session(path) as (engine, client):
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        pr.material(engine.config)
        assert not engine.sync_primary().errors
        pr.seed(client)
        job = post(client, "job_status", pr.SCOPE)["job"]
        info = run(client, "create", light=light)
        restore(client, {"name": info["name"]})
    with session(path) as (e, client):
        current = e.config.primary_dir / "Alpha"
        assert current != root
        request = dict(**pr.SCOPE, retry_id=job["id"])
        preview = post(client, "job_preview", request)
        assert preview["done"] == 1
        # The completed sibling is part of the original consent too.
        changed = current / pr.DOCS[1]
        changed.write_text("换件后不能使用先前回执。", encoding="utf8")
        assert not client.post(
            pr.BASE + "job_start", json=dict(**pr.SCOPE, ticket=preview["ticket"], confirmed=True)
        ).is_success
        assert not client.post(pr.BASE + "job_preview", json=request).is_success
        assert post(client, "job_record", dict(**pr.SCOPE, id=job["id"]))["job"]["done"] == 1
        assert not client.post(pr.BASE + "job_preview", json=dict(request, project="Beta")).is_success
