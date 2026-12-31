"""Synthetic Studio decisions for the two-runner backup exchange.

The decisions require no extra sidecar. A receiver must reconstruct
its local PDF cache, and an old research connection must ask for access again.
"""

import hashlib
import json
import shutil
from zipfile import ZipFile

from paper_rag import backup
from paper_rag.config import load_config
from tests.test_backup import pick, restore
from tests.test_evidence_workbench import Studio
from tests.test_v27_scan_proof import pdf
from tests.test_v28_bibliography import TITLE, change, record, source
from tests.test_v28_journal_index import make

A, B = "港务 甲/样刊.pdf", "港务 乙/样刊.pdf"
TITLES = ((TITLE, "WalnutQuay"), ("BirchLanding", "LarchDocks"), ("ElmFerry", "OakWharf"))
NOTES = dict(note="手写版本说明", reading_note="保留旧版读书笔记", tags=["校样"])
TASK = "synthetic-source-task"
REQUEST = "synthetic-source-request"
# Both runners can try this synthetic session without sending a token with the fixture.
SESSION = hashlib.sha256(b"synthetic source connection").hexdigest()
BOOK = "两地样刊核对"


def api(client, cfg, action, expected=200, **params):
    response = client.post(
        "/api/bibliography/" + action,
        headers={"X-PaperRAG-Library": backup.workspace(cfg)},
        json=dict(kb="theory", **params),
    )
    assert response.status_code == expected, (action, response.text[:200])
    if expected == 200:
        assert response.headers["cache-control"] == "no-store"
    return response.json()


def brief(client):
    response = client.post(
        "/api/evidence/research/bridge",
        json=dict(project="Alpha", session=SESSION, tool="get_research_brief", args={}),
    )
    assert response.is_success
    return response.json()


def seed(engine, client):
    cfg = engine.config
    for name in (A, B):
        (cfg.theory_dir / name).parent.mkdir()
    make(cfg.theory_dir / A)
    pdf(cfg.theory_dir / B, "Synthetic second edition without an imprint.")
    edited = client.put(
        "/api/annotations",
        json=dict(kb="theory", relative_path=B, title=TITLES[0][1], author_or_role="林丙",
                  year_or_date="2020", **NOTES),
    )
    assert edited.is_success
    sync = client.post("/api/sync", json=dict(kb="theory", task_id=TASK, request_id=REQUEST))
    assert sync.is_success and sync.json()["task_id"] == TASK and not sync.json()["report"]["theory"]["errors"]
    assert client.get("/api/sync/jobs", params={"request_id": REQUEST}).json()["task_id"] == TASK
    assert engine.theory_store._conn.execute(
        "SELECT 1 FROM journal_metadata WHERE relative_path=?", (A,)
    ).fetchone()

    def apply(changes, count, **payload):
        preview = api(client, cfg, "preview", relative_paths=[A, B], **payload)
        params = dict(preview_id=preview["preview_id"], changes=changes)
        plan = api(client, cfg, "plan", **params)
        assert (plan["documents"], plan["fields"]) == (2, count)
        result = api(client, cfg, "apply", confirmed=True, **params)
        assert (result["documents"], result["fields"]) == (2, count)
        return result["batch_id"]

    first = apply([
        change(A, title=TITLES[1][0], issue=dict(mode="clear"), year=dict(mode="current"),
               volume=dict(mode="safe", id=1)),
        change(B, title=TITLES[1][1], author=dict(mode="clear")),
    ], 6, **source([record(volume="42", id="synthetic-private-key")]))
    second = apply([change(A, title=TITLES[2][0]), change(B, title=TITLES[2][1], year="2024")], 3)
    assert first != second

    studio = Studio(client, cfg)
    book = studio.call("research/create", title=BOOK)["id"]
    studio.call("research/grant", book=book, connection=brief(client)["connection"], submit=True, confirmed=True)
    assert brief(client)["notebook"]["id"] == book
    # Leave an actual pending preview and active grant in the source installation.
    pending = api(client, cfg, "preview", relative_paths=[A, B], **source([record(volume="93")]))
    assert pending["last_batch"]["id"] == second and pending["record_count"] == 1
    return (first, second), (pending["preview_id"], backup.workspace(cfg))


def archive(path, *, local=()):
    """Read independent expected identities from the actual archive, never from a restored DB."""
    forbidden = (TASK, REQUEST, SESSION, "synthetic-private-key", "秘密批注", "/private/hidden.pdf", *local)
    with ZipFile(path) as z:
        for name in z.namelist():
            assert not name.endswith((".db", ".sqlite3", "/journal_metadata", "/material_origins"))
            assert ".sync/" not in name and not name.startswith("external/")
            data = z.read(name)
            assert not any(value.encode() in data for value in forbidden), name
        m = json.loads(z.read("manifest.json"))
        assert m["format"] == "PaperRAG/16" and m["counts"]["bibliographies"] == 2
        if m["light"]:
            assert not any(name.startswith(("theory/", "records/theory/")) for name in z.namelist())
        else:
            for kb in ("theory", "primary"):
                documents = z.read(f"records/{kb}/documents").splitlines()
                assert all(not json.loads(line)["source_path"] for line in documents)
        records = [json.loads(line) for line in z.read("records/studio/doc_annotations").splitlines()]
        assert all("metadata_auto" not in row for row in records)
        states = {
            r["relative_path"]: json.loads(r["bibliography_json"]) for r in records if r["bibliography_json"]
        }
        assert set(states) == {A, B}
        for rel, state in states.items():
            assert state["digest"] == m["originals" if m["light"] else "hashes"]["theory/" + rel]
            assert [(x["documents"], x["fields"]) for x in state["history"]] == [(2, 6), (2, 3)]
        assert batch_ids(states[A]) == batch_ids(states[B])
        return states


def batch_ids(state):
    return tuple(x["id"] for x in state["history"])


def before_sync(engine, client, states, *, light):
    assert not engine.theory_store._conn.execute("SELECT 1 FROM journal_metadata").fetchone()
    for rel, state in states.items():
        assert json.loads(engine.studio_store.bibliography_state(rel)) == state
        assert engine.studio_store.material_origins("theory")["", rel] == (state["digest"], "")
        path = engine.config.theory_dir / rel
        assert bool(engine.theory_store.indexed_source(str(path.resolve()))) != light
    for selector in ({"request_id": REQUEST}, {"task_id": TASK}):
        assert client.get("/api/sync/jobs", params=selector).status_code == 404
    research = Studio(client, engine.config).call("research/open")
    assert not research["active"] and [b["title"] for b in research["books"]] == [BOOK]
    assert brief(client)["authorized"] is False
    if not light:
        check_titles(client, 2)


def check_titles(client, stage):
    # None of the synthetic English headings appears in PDF text or filenames.
    for n, pair in enumerate(TITLES):
        for rel, title in zip((A, B), pair, strict=True):
            if title == TITLE:
                continue
            result = client.post("/api/search", json=dict(kb="theory", query=title, mode="keyword", rerank=False))
            assert result.is_success
            hits = {(h["relative_path"], h["title"]) for h in result.json()["hits"]}
            assert hits == ({(rel, title)} if n == stage else set()), (stage, title, hits)


def verify(engine, client, states, stage):
    cfg = engine.config
    first, second = batch_ids(states[A])
    preview = api(client, cfg, "preview", relative_paths=[A, B])
    a, b = preview["rows"]
    assert [a["relative_path"], b["relative_path"]] == [A, B]
    assert (a["current"]["title"], b["current"]["title"]) == TITLES[stage]
    assert a["automatic"]["issue"] == "6" and a["automatic"]["title"] == TITLE
    assert b["automatic"]["author"] == "林丙" and b["automatic"]["title"] == TITLES[0][1]
    assert b["current"]["year"] == ("2024" if stage == 2 else "2020")
    if stage:
        last = preview["last_batch"]
        assert (last["id"], last["count"], last["fields"]) == ((first, 2, 6) if stage == 1 else (second, 2, 3))
        for row, field in ((a, "issue"), (b, "author")):
            assert row["confirmed"][field] == dict(value="", source="清空")
            assert not row["current"].get(field)
            assert row["confirmed"]["title"] == dict(value=row["current"]["title"], source="手工")
        assert a["confirmed"]["year"] == dict(value="2025", source="现有题录")
        assert a["confirmed"]["volume"] == dict(value="42", source="CSL-JSON")
    else:
        assert not preview["last_batch"] and not a["confirmed"] and not b["confirmed"]
        assert a["current"]["issue"] == "6" and b["current"]["author"] == "林丙"
        assert not a["current"].get("volume")
    annotation = engine.studio_store.get_annotation("theory", B)
    assert all(annotation[key] == value for key, value in NOTES.items())
    for rel, state in states.items():
        assert hashlib.sha256((cfg.theory_dir / rel).read_bytes()).hexdigest() == state["digest"]
    check_titles(client, stage)
    return preview["preview_id"]


def undo(engine, client, states, stage):
    first, second = batch_ids(states[A])
    if stage == 2:
        api(client, engine.config, "undo", 400, batch_id=first, confirmed=True)
    result = api(client, engine.config, "undo", batch_id=second if stage == 2 else first, confirmed=True)
    assert (result["documents"], result["fields"]) == (2, 3 if stage == 2 else 6)
    return verify(engine, client, states, stage - 1)


def reject_wrong_pdf(engine, client, states, name, mounts, wrong):
    """A different PDF at the same relative path cannot supply a light archive."""
    cfg = engine.config
    shutil.copytree(cfg.theory_dir, wrong)
    shutil.copyfile(wrong / B, wrong / A)
    failure = restore(client, {"name": name}, 400, mounts=mounts, sources={"theory": pick(client, wrong)})
    assert "匹配的原件" in failure["error"]
    assert load_config(cfg.config_path) == cfg
    return verify(engine, client, states, 1)


def reject_previous_window(client, cfg, preview_id):
    current = load_config(cfg.config_path)
    assert backup.workspace(current) != backup.workspace(cfg)
    api(client, cfg, "preview", 409, relative_paths=[A])
    expired = api(client, current, "plan", 400, preview_id=preview_id, changes=[change(A, year="2022")])
    assert "预览已过期" in expired["error"]
