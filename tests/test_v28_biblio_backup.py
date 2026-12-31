"""Offline bibliography recovery, including older archives and same-name replacements."""

import hashlib
import json
from zipfile import ZipFile

import pytest

from paper_rag import backup
from paper_rag.config import load_config
from paper_rag.feedback import InputProblem
from tests.test_backup import archive_path, restore, run
from tests.test_backup import library as library
from tests.test_v27_paper_transfers import (
    EXPLAIN,
    explanation,
)
from tests.test_v27_paper_transfers import TABLE as LINKS
from tests.test_v27_paper_transfers import accepted as accepted
from tests.test_v27_restore_identity import create, progress, restored
from tests.test_v27_scan_proof import pdf

ANNOTATIONS = "records/studio/doc_annotations"
TRASH = "records/studio/review_trash"
NAME = "样刊.PDF"
TITLE = "人工核对题名"


def seed(engine, *, sync=True):
    path = engine.config.theory_dir / NAME
    pdf(path, "FirstCopy synthetic article for the archive.")
    if sync:
        assert not engine.sync_theory().errors
    engine.studio_store.upsert_annotation(kb="theory", relative_path=NAME, note="原件笔记")
    return path


def confirm(engine, path):
    """Seed only the synthetic decision. All archive and restore paths are real."""
    state = dict(
        v=1,
        digest=hashlib.sha256(path.read_bytes()).hexdigest(),
        origin=dict(title="FirstCopy", author=""),
        fields=dict(
            venue=dict(value="合成学报", source="manual"),
            title=dict(value=TITLE, source="csl", record="c" * 64),
        ),
        history=[
            dict(
                id="a" * 32,
                at="2026-12-31T07:00:00.000000+00:00",
                documents=1,
                fields=1,
                before={},
                changed=["venue"],
            ),
            dict(
                id="b" * 32,
                at="2026-12-31T07:01:00.000000+00:00",
                documents=1,
                fields=2,
                before=dict(venue=dict(value="初稿刊名", source="manual")),
                changed=["venue", "title"],
            ),
        ],
    )
    text = json.dumps(state, ensure_ascii=False)
    with engine.studio_store._conn as db:
        assert (
            db.execute(
                "UPDATE doc_annotations SET bibliography_json=? WHERE kb='theory' AND project='' AND relative_path=?",
                (text, NAME),
            ).rowcount
            == 1
        )
    return text


def annotation(engine, rel=NAME):
    row = engine.studio_store._conn.execute(
        "SELECT note,bibliography_json FROM doc_annotations WHERE kb='theory' AND project='' AND relative_path=?",
        (rel,),
    ).fetchone()
    return tuple(row) if row else ("", "")


@pytest.mark.parametrize("light", [False, True])
def test_studio_reset_retains_undo_until_all_decisions_are_withdrawn(library, light):
    engine, client, _ = library
    config = engine.config.config_path
    original = seed(engine).read_bytes()

    def call(action, **params):
        headers = {"X-PaperRAG-Library": backup.workspace(load_config(config))}
        response = client.post(
            f"/api/bibliography/{action}", headers=headers, json=dict(kb="theory", **params)
        )
        assert response.is_success, response.text
        return response.json()

    def preview():
        return call("preview", relative_paths=[NAME])

    def change(**choice):
        item = dict(relative_path=NAME, fields=dict(title=choice))
        return call("apply", preview_id=preview()["preview_id"], changes=[item], confirmed=True)["batch_id"]

    first = change(mode="manual", value=TITLE)
    reset = change(mode="reset")
    assert not preview()["rows"][0]["confirmed"]
    archive = run(client, "create", light=light)
    assert archive["format"] == "PaperRAG/16"
    assert restore(client, archive)["switched"]
    if light:
        assert client.post("/api/sync", json={"kb": "theory"}).is_success
    assert preview()["last_batch"]["id"] == reset
    call("undo", batch_id=reset, confirmed=True)
    current = preview()
    assert current["rows"][0]["current"]["title"] == TITLE and current["last_batch"]["id"] == first
    call("undo", batch_id=first, confirmed=True)
    assert preview()["last_batch"] is None
    assert run(client, "create", light=light)["format"] == "PaperRAG/2"
    assert (load_config(config).theory_dir / NAME).read_bytes() == original


@pytest.mark.parametrize("light", [False, True])
def test_old_and_new_archives_keep_both_manuscript_links_and_user_notes(
    tmp_path,
    library,
    accepted,
    light,
):
    engine, _, _ = library
    s, book, uid, decision = accepted
    link = s.call(EXPLAIN, **explanation(book, uid, decision))["id"]
    path = seed(engine)
    before = path.read_bytes()
    old = create(engine, tmp_path, light)
    assert old["format"] == "PaperRAG/15" and "bibliographies" not in old["counts"]
    with ZipFile(archive_path(old)) as z:
        rows = [json.loads(line) for line in z.read(ANNOTATIONS).splitlines()]
        assert rows and all("bibliography_json" not in r and "metadata_auto" not in r for r in rows)
    text = confirm(engine, path)
    new = create(engine, tmp_path, light)
    assert new["format"] == "PaperRAG/16" and new["counts"]["bibliographies"] == 1
    with ZipFile(archive_path(new)) as z:
        rows = [json.loads(line) for line in z.read(ANNOTATIONS).splitlines()]
        assert len(rows) > 1 and all("metadata_auto" not in r for r in rows)
        assert [r["bibliography_json"] for r in rows if r["bibliography_json"]] == [text]
    for archive, expected in ((old, ""), (new, text)):
        with restored(engine, archive) as (copy, _):
            assert (copy.config.theory_dir / NAME).read_bytes() == before
            assert annotation(copy) == ("原件笔记", expected)
            assert not copy.sync_theory().errors
            assert annotation(copy) == ("原件笔记", expected)
            assert (copy.studio_store.get_annotation("theory", NAME)["title"] == TITLE) == bool(expected)
            db = copy.studio_store._conn
            assert db.execute("SELECT id FROM research_annotations").fetchone()[0] == link
    assert annotation(engine) == ("原件笔记", text)


@pytest.mark.parametrize("light", [False, True])
@pytest.mark.parametrize("timing", ["before_backup", "before_first_sync", "already_detached"])
def test_replacement_keeps_decisions_with_original_even_without_index(tmp_path, library, light, timing):
    engine, _, _ = library
    path = seed(engine, sync=timing != "before_backup")
    original = path.read_bytes()
    text = confirm(engine, path)
    history = f".paper-rag-history/{json.loads(text)['digest']}/{NAME}"
    replacement = tmp_path / "other.pdf"
    pdf(replacement, "SecondCopy unrelated work.")
    if timing == "before_backup":
        replacement.replace(path)
    elif timing == "already_detached":
        path.write_bytes(replacement.read_bytes())
        assert not engine.sync_theory().errors
        assert annotation(engine) == ("", "")
    archive = create(engine, tmp_path, light)
    assert archive["counts"].get("detached_annotations", 0) == int(timing == "before_backup")
    assert annotation(engine, history if timing == "already_detached" else NAME) == ("原件笔记", text)
    with restored(engine, archive) as (copy, _):
        live = copy.config.theory_dir / NAME
        if timing == "before_first_sync":
            assert annotation(copy) == ("原件笔记", text)
            replacement.replace(live)
        else:
            assert annotation(copy) == ("", "")
        assert not copy.sync_theory().errors
        assert annotation(copy) == ("", "")
        assert copy.studio_store.get_annotation("theory", NAME)["title"] != TITLE
        assert annotation(copy, history) == ("原件笔记", text)
        replacement.write_bytes(original)
        replacement.replace(live)
        assert not copy.sync_theory().errors
        assert annotation(copy) == ("原件笔记", text)
        assert copy.studio_store.get_annotation("theory", NAME)["title"] == TITLE


def rewrite(archive, dest, change, table=ANNOTATIONS):
    """Recompute the table checksum so failures exercise record-level validation."""
    with ZipFile(archive_path(archive)) as z:
        files = {name: z.read(name) for name in z.namelist()}
    rows = [json.loads(line) for line in files[table].splitlines()]
    manifest = json.loads(files["manifest.json"])
    row = next(r for r in rows if table != ANNOTATIONS or r["relative_path"] == NAME)
    change(row, manifest)
    files[table] = "".join(json.dumps(r) + "\n" for r in rows).encode()
    manifest["hashes"][table] = hashlib.sha256(files[table]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    with ZipFile(dest, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)


@pytest.mark.parametrize("light", [False, True])
def test_disallow_forged_decisions_and_format_downgrade(tmp_path, library, accepted, light):
    engine, _, _ = library
    s, book, uid, decision = accepted
    s.call(EXPLAIN, **explanation(book, uid, decision))
    path = seed(engine)
    path.with_suffix(".txt").write_bytes(path.read_bytes())
    text = confirm(engine, path)
    state = json.loads(text)
    archive = create(engine, tmp_path, light)
    dest = tmp_path / "altered.zip"

    def downgrade(row, manifest):
        manifest["format"] = "PaperRAG/15"
        manifest["counts"].pop("bibliographies")

    for change in (
        downgrade,
        lambda r, m: r.pop("bibliography_json"),
        lambda r, m: r.update(bibliography_json=""),
        lambda r, m: r.update(bibliography_json="not JSON"),
        lambda r, m: r.update(bibliography_json=state),
        lambda r, m: r.update(bibliography_json=json.dumps(dict(state, digest="0" * 64))),
        lambda r, m: r.update(bibliography_json=json.dumps(dict(state, history=[{"unknown": 1}]))),
        lambda r, m: r.update(bibliography_json=json.dumps(dict(state, fields={"note": "not a field"}))),
        lambda r, m: r.update(kb="primary", project="Alpha"),
        lambda r, m: r.update(project="Alpha"),
        lambda r, m: r.update(relative_path=path.with_suffix(".txt").name),
        lambda r, m: r.update(relative_path=f".paper-rag-history/{'0' * 64}/{NAME}"),
        lambda r, m: m["counts"].update(scan_quotes=1),
    ):
        rewrite(archive, dest, change)
        with pytest.raises(InputProblem):
            backup.inspect(dest, progress)
    rewrite(archive, dest, lambda r, m: r.update(digest="0" * 64), table=LINKS)
    with pytest.raises(InputProblem):
        backup.inspect(dest, progress)
    assert annotation(engine) == ("原件笔记", text)


@pytest.mark.parametrize("light", [False, True])
def test_primary_trash_cannot_reintroduce_theory_decisions(tmp_path, library, light):
    engine, _, _ = library
    path = seed(engine)
    primary = engine.config.primary_dir / "Alpha" / "甲.txt"
    digest = hashlib.sha256(primary.read_bytes()).hexdigest()
    store = engine.studio_store
    store.upsert_annotation(kb="primary", project="Alpha", relative_path=primary.name, note="一手笔记")
    assert store.delete_annotation("primary", primary.name, "Alpha", archive_digest=digest)
    old = create(engine, tmp_path, light)
    assert old["format"] == "PaperRAG/2"
    text = confirm(engine, path)
    dest = tmp_path / "altered.zip"
    rewrite(old, dest, lambda r, m: r.update(bibliography_json=text))
    with pytest.raises(InputProblem):
        backup.inspect(dest, progress)

    def insert_hidden_decision(row, manifest):
        payload = json.loads(row["payload"])
        payload["doc_annotations"][0]["bibliography_json"] = text
        row["payload"] = json.dumps(payload)

    for archive in (old, create(engine, tmp_path, light)):
        with ZipFile(archive_path(archive)) as z:
            assert b"bibliography_json" not in z.read(TRASH)
        with restored(engine, archive) as (copy, _):
            assert copy.studio_store.restore_review("Alpha", primary.name, digest)
            assert copy.studio_store.get_annotation("primary", primary.name, "Alpha")["note"] == "一手笔记"
        rewrite(archive, dest, insert_hidden_decision, table=TRASH)
        with pytest.raises(InputProblem):
            backup.inspect(dest, progress)
