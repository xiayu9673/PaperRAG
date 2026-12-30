"""Offline upgrade and recovery with explicitly separate synthetic copies."""
from contextlib import contextmanager
import hashlib
import json
import zipfile

import pytest

from paper_rag import backup, recognition_guard
from paper_rag.feedback import InputProblem
from paper_rag.indexer import DualKnowledgeEngine
from tests.test_backup import archive_path
from tests.test_ocr_concurrency import library
from tests.test_v27_scan_proof import pdf


def progress(*args):
    pass


def create(engine, folder, light):
    return backup.create(engine.config, str(folder), progress, light=light)


@contextmanager
def restored(engine, archive):
    path, digest = archive_path(archive), archive["digest"]
    target = backup.unpack(path, digest, engine.config, {}, progress)
    copy = DualKnowledgeEngine(target, embedder=engine.embedder, reranker=engine.reranker)
    try:
        needs_sync = backup.populate(path, digest, copy, progress)
        yield copy, needs_sync
    finally:
        copy.close()


def retire(engine, kb):
    with engine.get_store(kb)._conn as db:
        db.execute("UPDATE documents SET native_layout=0 WHERE lower(substr(relative_path,-4))='.pdf'")


def root_for(engine, kb, project):
    return getattr(engine.config, kb + "_dir") / project


@pytest.mark.parametrize("kb", ["primary", "theory"])
@pytest.mark.parametrize("light", [False, True])
@pytest.mark.parametrize("timing", ["before_backup", "before_first_sync", "unchanged"])
def test_preserve_annotation_owner_across_pending_restore(tmp_path, kb, light, timing):
    with library(tmp_path, kb) as (engine, _, folder, scope):
        project = scope["project"]
        path = folder / "archive.pdf"
        pdf(path, "FirstDocument printable synthetic material.")
        original = path.read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        assert not getattr(engine, "sync_" + kb)().errors
        fields = dict(title="First title", note="First note", reading_note="Original reading",
                      ai_summary="First summary")
        engine.studio_store.upsert_annotation(**scope, relative_path=path.name, **fields)
        # Neither a directory receipt nor its device number belongs to the copy.
        device = "870008765009182735"
        with engine.studio_store._conn as db:
            db.execute("UPDATE material_origins SET identity=?", (f"{device}:1234:{device}:5678",))
        retire(engine, kb)
        replacement = tmp_path / "new.pdf"
        pdf(replacement, "SecondDocument unrelated item at a reused location.")
        if timing == "before_backup":
            replacement.replace(path)
        archive = create(engine, tmp_path, light)
        with zipfile.ZipFile(archive_path(archive)) as z:
            manifest = z.read("manifest.json")
            assert device.encode() not in manifest
            assert json.loads(manifest)["counts"].get("detached_annotations", 0) == int(timing == "before_backup")
            assert not any(n.endswith(("/material_origins", "/research_v1_origins")) for n in z.namelist())
        assert engine.studio_store.get_annotation(kb, path.name, project)["note"] == fields["note"]
        with restored(engine, archive) as (copy, needs_sync):
            assert needs_sync
            db = copy.studio_store
            live = root_for(copy, kb, project) / path.name
            sync = getattr(copy, "sync_" + kb)
            if timing == "before_backup":
                assert not db.get_annotation(kb, path.name, project)["note"]
            else:
                assert db.material_origins(kb)[project, path.name] == (digest, "")
            if timing == "before_first_sync":
                replacement.replace(live)
            report = sync()
            assert not report.errors
            if timing != "unchanged":
                current = db.get_annotation(kb, path.name, project)
                assert not any(current[k] == fields[k] for k in fields)
                hits = copy.get_store(kb).search("SecondDocument", mode="keyword")
                assert hits and hits[0].title != fields["title"]
                archived = f".paper-rag-history/{digest}/{path.name}"
                assert db.get_annotation(kb, archived, project)["note"] == fields["note"]
                replacement.write_bytes(original)
                replacement.replace(live)
                assert not sync().errors
            assert live.read_bytes() == original
            ann = db.get_annotation(kb, path.name, project)
            assert {k: ann[k] for k in fields} == fields
            assert copy.get_store(kb).search("FirstDocument", mode="keyword")[0].title == fields["title"]


def historical_pair(engine, folder, kb, suffix, monkeypatch):
    path = folder / "Café.PDF"
    pdf(path, "Original paper without the scanned section.")
    side = path.with_suffix(suffix)
    label = "本地离线 OCR 派生稿" if suffix == ".ocr.md" else "OXR 深度解析派生稿"
    side.write_text(f"# Café\n\n> **{label}**\n\n---\n\n## [PDF p.1]\n\nRecoveredToken\n", "utf8")
    # Seed only the rows available in an older library (no hash in the
    # generated header, no legacy-ocr receipt). Exercise the real guard from here on.
    with monkeypatch.context() as old:
        old.setattr(recognition_guard, "matches", lambda *a, **kw: True)
        assert not getattr(engine, "sync_" + kb)().errors
    retire(engine, kb)
    return path, side


@pytest.mark.parametrize("kb", ["primary", "theory"])
@pytest.mark.parametrize("light", [False, True])
@pytest.mark.parametrize("suffix,synced", [(".ocr.md", False), (".oxr.md", True)])
def test_legacy_generated_pair_survives_recovery_and_rejects_replacements(
    tmp_path, kb, light, suffix, synced, monkeypatch,
):
    with library(tmp_path, kb) as (engine, _, folder, scope):
        pdf_path, side = historical_pair(engine, folder, kb, suffix, monkeypatch)
        if synced:
            assert not getattr(engine, "sync_" + kb)().errors
        archive = create(engine, tmp_path, light)
        with restored(engine, archive) as (copy, _):
            dest = root_for(copy, kb, scope["project"])
            store = copy.get_store(kb)
            sync = getattr(copy, "sync_" + kb)

            def lookup():
                return [h for h in store.search("RecoveredToken", mode="keyword")
                        if "RecoveredToken" in h.content]

            assert not sync().errors
            assert lookup()
            for source in (pdf_path, side):
                live = dest / source.name
                if source == pdf_path:
                    pdf(tmp_path / "other.pdf", "An unrelated replacement PDF.")
                    (tmp_path / "other.pdf").replace(live)
                else:
                    live.write_bytes(source.read_bytes().replace(b"RecoveredToken", b"OtherToken"))
                assert not lookup()
                assert sync().warnings
                assert not lookup() and not store.search("OtherToken", mode="keyword")
                live.write_bytes(source.read_bytes())
                assert not sync().errors
                assert lookup()
            assert (dest / side.name).read_bytes() == side.read_bytes()


@pytest.mark.parametrize("light", [False, True])
def test_unproved_same_name_is_not_a_legacy_credential(tmp_path, light):
    with library(tmp_path) as (engine, _, folder, _):
        path = folder / "leaf.pdf"
        pdf(path, "Known document")
        assert not engine.sync_theory().errors
        side = path.with_suffix(".ocr.md")
        side.write_text("# Leaf\n\n> **本地离线 OCR 派生稿**\n\n---\n\nUnrelatedToken\n", "utf8")
        archive = create(engine, tmp_path, light)
        with restored(engine, archive) as (copy, _):
            for _ in range(2):
                assert copy.sync_theory().warnings
                assert not copy.theory_store.search("UnrelatedToken", mode="keyword")
            assert (copy.config.theory_dir / side.name).read_bytes() == side.read_bytes()


@pytest.mark.parametrize("light", [False, True])
@pytest.mark.parametrize("replace_pdf", [False, True])
def test_changed_legacy_pair_before_backup_never_rebinds_by_name(tmp_path, monkeypatch, light, replace_pdf):
    with library(tmp_path, "primary") as (engine, _, folder, scope):
        path, side = historical_pair(engine, folder, "primary", ".ocr.md", monkeypatch)
        changed = path if replace_pdf else side
        original = changed.read_bytes()
        if replace_pdf:
            pdf(tmp_path / "other.pdf", "Another work in the same project.")
            (tmp_path / "other.pdf").replace(changed)
        else:
            changed.write_bytes(original.replace(b"RecoveredToken", b"SubstitutedToken"))
        archive = create(engine, tmp_path, light)
        with restored(engine, archive) as (copy, _):
            live = root_for(copy, "primary", scope["project"]) / changed.name
            assert live.read_bytes() == changed.read_bytes()
            for _ in range(2):
                assert copy.sync_primary().warnings
                for token in ("RecoveredToken", "SubstitutedToken"):
                    assert not copy.primary_store.search(token, mode="keyword")
            live.write_bytes(original)
            assert not copy.sync_primary().errors
            assert copy.primary_store.search("RecoveredToken", mode="keyword")


def rewrite_manifest(archive, change):
    source = archive_path(archive)
    dest = source.with_name("modified.zip")
    with zipfile.ZipFile(source) as reader, zipfile.ZipFile(dest, "w") as writer:
        for name in reader.namelist():
            data = reader.read(name)
            if name == "manifest.json":
                m = json.loads(data)
                change(m)
                data = json.dumps(m).encode()
            writer.writestr(name, data)
    return dest


@pytest.mark.parametrize("light", [False, True])
def test_pre_upgrade_backup_only_uses_documented_pairs(tmp_path, monkeypatch, light):
    with library(tmp_path) as (engine, _, folder, _):
        path, side = historical_pair(engine, folder, "theory", ".oxr.md", monkeypatch)
        # A historical full package has both document hashes. A historical
        # light package has the files but no evidence they were ever indexed together.
        with engine.theory_store._conn as db:
            db.execute("UPDATE documents SET native_layout=1")
        archive = create(engine, tmp_path, light)

        def previous_format(m):
            m.pop("ocr_origins")
            m.pop("pdf_layout")

        dest = rewrite_manifest(archive, previous_format)
        archive.update(name=dest.name, digest=backup.inspect(dest, progress)["digest"])
        with restored(engine, archive) as (copy, needs_sync):
            assert needs_sync
            result = copy.sync_theory()
            assert not result.errors
            assert bool(copy.theory_store.search("RecoveredToken", mode="keyword")) != light
            if light:
                assert any("凭据" in str(w) for w in result.warnings)
            for source in (path, side):
                assert (copy.config.theory_dir / source.name).read_bytes() == source.read_bytes()


@pytest.mark.parametrize("layout", [None, 1, 2])
def test_only_new_verified_layout_is_released_on_import(tmp_path, layout):
    with library(tmp_path) as (engine, _, folder, _):
        path = folder / "report.pdf"
        pdf(path, "AvailableToken for this report")
        assert not engine.sync_theory().errors
        archive = create(engine, tmp_path, False)

        def older(m):
            m.pop("ocr_origins")
            if layout is None:
                m.pop("pdf_layout")
            else:
                m["pdf_layout"] = layout

        dest = rewrite_manifest(archive, older)
        archive.update(name=dest.name, digest=backup.inspect(dest, progress)["digest"])
        with restored(engine, archive) as (copy, needs_sync):
            assert needs_sync == (layout != 2)
            assert bool(copy.theory_store.search("AvailableToken", mode="keyword")) == (layout == 2)
            assert not copy.sync_theory().errors
            assert copy.theory_store.search("AvailableToken", mode="keyword")


def test_light_restore_rejects_arbitrary_meta_keys(tmp_path):
    with library(tmp_path) as (engine, _, _, _):
        archive = create(engine, tmp_path, True)
        dest = rewrite_manifest(archive, lambda m: m["ocr_origins"]["primary"].update(kb_type="theory"))
        with pytest.raises(InputProblem):
            backup.inspect(dest, progress)
