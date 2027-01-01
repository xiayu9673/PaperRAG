"""A stopped cleaning task is data. It never transfers live authorization."""

from unittest.mock import patch

from paper_rag import resources
from tests.test_review_jobs import AGENT, BASE, SCOPE, credentials, start
from tests.test_review_pipeline import post

DOCS = ["可移植访谈甲.txt", "可移植访谈乙.txt"]
TERM = "澄川街道"
ALIAS = "澄穿街道"
SESSION = "R" * 43


def material(cfg):
    root = cfg.primary_dir / "Alpha"
    for i, path in enumerate(DOCS):
        (root / path).write_bytes(f"说话人 2 00:00:03\\n这里是{ALIAS}。第{i + 1}组没有撤回。".encode())


def bridge(client, auth, name, **fields):
    return post(client, "bridge", dict(**auth, tool=name, **fields))


def seed(client):
    post(client, "term_add", dict(**SCOPE, canonical=TERM, kind="地名", alias=ALIAS, term_scope="project"))
    with (
        patch.object(resources, "memory_pressure", return_value=False),
        patch.object(resources.Capacity, "_under_load", return_value=False),
        patch.object(resources.Activity, "busy", return_value=False),
    ):
        task = start(client, dict(AGENT, paths=DOCS, parallelism=2, include_terms=True))
        _, code = credentials(task)
        auth = dict(task_id=task["job"]["id"], session=SESSION)
        bridge(client, auth, "claim_review_task", code=code)
        a, b = [bridge(client, auth, "get_review_batch", slot=i) for i in (1, 2)]
        assert a["batch_id"] == 1 and b["batch_id"] == 2
        seg = b["segments"][0]
        prop = dict(
            segment_id=seg["segment_id"],
            type="entity",
            target="corrected",
            original=ALIAS,
            suggestion=TERM,
            reason="合成词条核对",
        )
        bridge(client, auth, "submit_review_proposals", batch_id=2, proposals=[prop])
        post(client, "job_stop", dict(**SCOPE, id=auth["task_id"]))
        state = dict(**SCOPE, rel_path=DOCS[1])
        item = post(client, "open", state)
        post(
            client,
            "decide",
            dict(**state, version=item["version"], id=item["proposals"][0]["id"], status="approved"),
        )
        return code


def check(client):
    job = post(client, "job_status", SCOPE)["job"]
    assert job and job["status"] == "stopped" and job["done"] == 1
    job = post(client, "job_record", dict(**SCOPE, id=job["id"]))["job"]
    assert job["paths"] == DOCS and not job["claimed"]
    assert job["batch_states"][:2] == ["delivered", "done"]
    entries = post(client, "terms", SCOPE)["terms"]
    assert any(t["canonical"] == TERM and t["alias"] == ALIAS for t in entries)
    info = post(client, "open", dict(**SCOPE, rel_path=DOCS[1]))
    assert info["proposals"][0]["status"] == "approved"
    before = dict(session=SESSION, task_id=job["id"], tool="get_review_batch")
    assert not client.post(BASE + "bridge", json=before).is_success
    preview = post(client, "job_preview", dict(**SCOPE, retry_id=job["id"]))
    assert preview["done"] == 1 and preview["batches"] + preview["checks"] == job["total"] - 1
    assert not client.post(BASE + "bridge", json=before).is_success
    resumed = start(client, {}, preview)
    assert not client.post(BASE + "bridge", json=before).is_success
    auth, code = credentials(resumed)
    bridge(client, auth, "claim_review_task", code=code)
    for number in [1, *range(3, job["total"] + 1)]:
        batch = bridge(client, auth, "get_review_batch")
        assert batch["batch_id"] == number
        bridge(client, auth, "submit_review_proposals", batch_id=number, proposals=[])
    result = bridge(client, auth, "finish_review_task")
    assert result["done"] == job["total"]
    assert post(client, "open", dict(**SCOPE, rel_path=DOCS[1]))["proposals"][0]["status"] == "approved"
    print(
        "PASS: glossary, human decision and out-of-order work restored. Only unfinished batches reauthorized."
    )
