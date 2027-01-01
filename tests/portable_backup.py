"""Exchange only generated, synthetic Studio backups between two CI runners."""
import argparse
import io
import json
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pymupdf
from docx import Document
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.review_eval.offline import restore as replay_evaluation
from paper_rag.web_server import create_app
from tests import portable_bibliography, portable_consistency, portable_review
from tests.test_backup import pick, restore, run
from tests.test_evidence_workbench import Studio
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import approve, make_engine, post, search

MOUNT = "异地只读项目"
REF = "基层治理 档案/合成记录.txt"
SUB = "第一卷 资料摘编/" + "河道修护记录" * 6
SCAN = SUB + "/地方志"
QUERY = dict(kb="theory", query="柳堤水闸", exact_phrase="柳堤水闸", rerank=False)
API = "/api/file/scan-citation"


@contextmanager
def session(config):
    engine = make_engine(config)
    try:
        app = create_app(engine=engine, directory_picker_override=lambda **kw: Path(kw["initial_dir"]))
        with TestClient(app, base_url="http://127.0.0.1") as client:
            yield engine, client
    finally:
        engine.close()


def external(directory):
    entry = directory / REF
    entry.parent.mkdir(parents=True)
    entry.write_bytes("合成资料，水闸竣工。".encode())
    return directory


def citation(client):
    hits = client.post("/api/search", json=QUERY).json()["hits"]
    hit = next(h for h in hits if h["relative_path"] == SCAN + ".oxr.md")
    scope = dict(kb="theory", rel_path=hit["relative_path"], doc_id=hit["doc_id"],
                 chunk_index=hit["chunk_index"], chunk_id=hit["chunk_id"])
    info = client.post(API, json=dict(scope, action="get")).json()
    return dict(scope, revision=info["revision"]), info["citations"]


def portable_evaluation(client, cfg, scope, publication, outgoing):
    """An explicit export, never an automatic inclusion of human notes in either backup."""
    def call(action, **params):
        resp = client.post("/api/review-eval/" + action, json={**scope, **params},
                           headers={"X-PaperRAG-Library":backup.workspace(cfg)})
        assert resp.is_success and resp.headers["cache-control"] == "no-store"
        return resp.json()
    run = call("create", edition="published", publication=publication)
    p, = run["points"]
    assert (p["original"], p["candidate"], p["start"]) == ("何","河",1)
    call("decision", run_id=run["run_id"], point_id=p["id"], choice="check", note="仅在独立回放包中")
    data = call("export", run_id=run["run_id"], confirmed=True)
    serialized = json.dumps(data,ensure_ascii=False)
    assert "乙村" not in serialized and "乙项目" not in serialized and "仅在独立回放包中" in serialized
    (outgoing/"synthetic-evaluation.json").write_text(serialized,encoding="utf8")


def read_evaluation(client, cfg, incoming):
    report = replay_evaluation(json.loads((incoming/"synthetic-evaluation.json").read_text(encoding="utf8")))
    p, = report["points"]
    assert p["decisions"][0]["note"] == "仅在独立回放包中"
    s = report["snapshot"]
    assert s["project"] == "Alpha" and s["doc"] == "甲.txt"
    scope = dict(project="Alpha",rel_path=s["doc"])
    current = post(client,"open",scope)
    assert current["published_id"] == s["publication"]
    t = next(row for row in current["segments"] if row["id"] == p["segment_id"])
    assert t["original"][p["start"]:p["end"]] == "何"
    assert t["corrected"][p["c_start"]:p["c_end"]] == "河" and t["start"] == 215
    result=client.post("/api/review-eval/list",json=dict(scope,version=current["version"]),
                       headers={"X-PaperRAG-Library":backup.workspace(cfg)})
    assert result.is_success and result.json()["runs"]==[]


_ARCHIVE_ITEM = "资料归属测试.pdf"


def seed_pending_pdf(engine):
    from tests.test_v27_scan_proof import pdf
    path = engine.config.theory_dir / _ARCHIVE_ITEM
    pdf(path, "NorthHarbour historical cargo.")
    assert not engine.sync_theory().errors
    engine.studio_store.upsert_annotation(
        kb="theory", relative_path=path.name, title="旧码头", note="需复核航次", ai_summary="旧址记录"
    )
    db = engine.theory_store._conn
    with engine.theory_store._lock, db:
        db.execute("UPDATE documents SET native_layout=0 WHERE relative_path=?", (path.name,))


def verify_replacement_before_first_sync(engine):
    from tests.test_v27_scan_proof import pdf
    path = engine.config.theory_dir / _ARCHIVE_ITEM
    if not path.exists():
        return  # Backward compatibility with older test archives.
    data = path.read_bytes()
    replacement = path.with_name("replacement.pdf")
    assert not engine.theory_store.indexed_source(str(path.resolve()))
    pdf(replacement, "NewStation ferry terminal.")
    replacement.replace(path)
    assert not engine.sync_theory().errors
    fields = engine.studio_store.get_annotation("theory", path.name)
    assert not fields["note"] and fields["title"] != "旧码头" and not fields["ai_summary"]
    assert engine.theory_store.search("NewStation", mode="keyword")
    replacement.write_bytes(data)
    replacement.replace(path)
    assert not engine.sync_theory().errors
    fields = engine.studio_store.get_annotation("theory", path.name)
    assert (fields["note"], fields["title"], fields["ai_summary"]) == ("需复核航次", "旧码头", "旧址记录")
    print("PASS: before first sync a same-name replacement is isolated and original notes can be restored")


def produce(home, outgoing, *, bibliography=True):
    outgoing.mkdir(parents=True, exist_ok=True)
    config = _write_test_config(home)
    add_mounted_primary_project(config, MOUNT, external(home / "本地挂载"))
    with session(config) as (engine, client):
        cfg = engine.config
        portable_consistency.seed(cfg)
        folder = cfg.primary_dir / "Alpha"
        folder.mkdir()
        (folder / "空目录").mkdir()
        if bibliography:
            portable_review.material(cfg)
        sibling = cfg.primary_dir / "Beta"
        sibling.mkdir()
        (sibling / "甲.txt").write_bytes("说话人 2 00:09:40\n乙村记录仅供乙项目。".encode())
        (folder / "甲.txt").write_bytes("说话人 1 00:03:21\n村名？\n说话人 2 00:03:35\n青何村。".encode())
        (cfg.theory_dir / SUB).mkdir(parents=True)
        with pymupdf.open() as doc:
            for _ in range(3):
                doc.new_page()
            doc[1].insert_text((65, 80), "12", fontsize=16)
            doc[1].insert_text((65, 110), "柳堤水闸。", fontname="china-s")
            doc.save(cfg.theory_dir / (SCAN + ".pdf"))
        (cfg.theory_dir / (SCAN + ".oxr.md")).write_bytes(
            "## [原书页码 p.11-13 | PDF p.1-3]\n\n柳堤水闸。施工记录。".encode())
        assert not engine.sync_theory().errors and not engine.sync_primary().errors
        approved = approve(client)
        version = post(client, "confirm", approved)["published_id"]
        portable_evaluation(client, cfg, approved, version, outgoing)
        portable_consistency.produce(client, cfg, outgoing)
        scope, items = citation(client)
        assert not items
        assert client.post(API, json=dict(scope, action="confirm", quote="柳堤水闸。",
                                          confirmed=True, page=2, printed="12")).is_success
        studio = Studio(client, cfg)
        key = studio.save("甲.txt", "青河村", edition="confirmed", review_version=version)
        scan = studio.save(SCAN + ".oxr.md", "柳堤水闸。", "theory")
        topic = studio.call("topics", title="水闸何时竣工？")["id"]
        for item in (key, scan):
            studio.call("uses", topic_id=topic, item_id=item, role="限定", statement_rev=1)
        other = Studio(client, cfg, "Beta")
        other.save("甲.txt", "乙村记录", edition="original", memo="乙项目私有备注")
        other.save(SCAN + ".oxr.md", "柳堤水闸。", "theory", memo="乙项目理论备注")
        Studio(client, cfg, MOUNT).save(REF, "水闸竣工")
        audio = home / "录音"
        audio.mkdir()
        (audio / "示例.mp3").write_bytes(b"synthetic audio bytes")
        if bibliography:
            code = portable_review.seed(client)
            batches, local = portable_bibliography.seed(engine, client)
        seed_pending_pdf(engine)
        # JSON escapes Windows separators. Also check the portable slash spelling.
        private = (str(home), home.as_posix(), json.dumps(str(home), ensure_ascii=False)[1:-1], "仅在独立回放包中")
        if bibliography:
            private += (code, portable_review.SESSION)
        for options in ({"audio": pick(client, audio)}, {"light": True}):
            result = run(client, "create", **options)
            path = Path(result["directory"]) / result["name"]
            with ZipFile(path) as z:
                assert z.testzip() is None and not any(n.startswith("external/") for n in z.namelist())
                for name in z.namelist():
                    data = z.read(name)
                    assert not any(value.encode() in data for value in private), name
            portable_consistency.check_backup(path)
            if bibliography:
                states = portable_bibliography.archive(path, local=local)
                assert all(portable_bibliography.batch_ids(s) == batches for s in states.values())
            else:
                assert result["format"] == "PaperRAG/2"
            shutil.copyfile(path, outgoing / path.name)
    print(f"PASS: synthetic {result['format']} full and light backups, confirmed edition, recording and page 12")


def consume(home, incoming):
    original = external(home / "移动硬盘 新位置")
    packages = {}
    formats = set()
    for file in incoming.glob("PaperRAG-*.zip"):
        with ZipFile(file) as z:
            data = json.loads(z.read("manifest.json"))
            assert data["light"] not in packages
            formats.add(data["format"])
            packages[data["light"]] = file
    archive = packages[False]
    assert len(formats) == 1
    legacy = formats == {"PaperRAG/1"}
    assert legacy or set(packages) == {False, True}
    states = None
    if formats == {"PaperRAG/16"}:
        assert (incoming / portable_consistency.OUT).is_file()
        states = portable_bibliography.archive(archive)
        assert portable_bibliography.archive(packages[True]) == states
    config = _write_test_config(home)
    library = backup.default_folder()
    library.mkdir()
    shutil.copyfile(archive, library / archive.name)
    old = load_config(config)
    before = (original / REF).read_bytes()
    with session(config) as (_, client):
        wrong = external(home / "错误挂载")
        (wrong / REF).write_bytes("文件同名，但来源不同。".encode())
        restore(client, {"name": archive.name}, 400, mounts={MOUNT: pick(client, wrong)})
        assert load_config(config) == old
        result = restore(client, {"name": archive.name}, mounts={MOUNT: pick(client, original)})
        assert result["switched"] and result["sync"]
    with session(config) as (engine, client):
        cfg = engine.config
        if states:
            portable_bibliography.before_sync(engine, client, states, light=False)
            portable_review.check(client)
        assert (cfg.primary_dir / "Alpha/空目录").is_dir()
        assert cfg.mounted_primary_projects[MOUNT] == original
        assert (cfg.index_dir.parent / "recordings/示例.mp3").read_bytes() == b"synthetic audio bytes"
        assert search(client, "青河村") and search(client, "青何村", "original")
        for synced in (False, True):
            if synced:
                verify_replacement_before_first_sync(engine)
                assert not engine.sync_theory().errors and not engine.sync_primary().errors
                assert engine.search_primary("", project=MOUNT, exact_phrase="水闸竣工", rerank=False)
            scope, items = citation(client)
            item, = items
            assert item["quote"] == "柳堤水闸。" and item["page"] == 2 and item["printed"] == "12"
            assert client.post(API, json=dict(scope, action="copy", token=item["token"])).is_success
            assert client.post(API, json=dict(scope, action="preview", page=2,
                                              quote=item["quote"])).json()["image"]
        assert not client.post("/api/file/trash", json=dict(kb="primary", project=MOUNT, rel_path=REF)).is_success
        assert before == (original / REF).read_bytes()
        if not legacy:
            read_evaluation(client, cfg, incoming)
            identities = verify_records(client, cfg)
            if (incoming / portable_consistency.OUT).exists():
                portable_consistency.consume(client, cfg, incoming)
            if states:
                portable_bibliography.verify(engine, client, states, 2)
                # Leave the full copy at its first batch while the light copy is tested.
                portable_bibliography.undo(engine, client, states, 2)
            light = packages[True]
            shutil.copyfile(light, library / light.name)
            mounts = {MOUNT: pick(client, original)}
            if states:
                full_preview = portable_bibliography.reject_wrong_pdf(
                    engine, client, states, light.name, mounts, home / "错误原件"
                )
            result = restore(client, {"name": light.name}, mounts=mounts)
            assert result["switched"] and result["sync"]
            if states:
                portable_bibliography.reject_previous_window(client, cfg, full_preview)
        else:
            run(client, "previous", confirmed=True)
            assert load_config(config) == old
            return
    with session(config) as (engine, client):
        if states:
            portable_bibliography.before_sync(engine, client, states, light=True)
            portable_review.check(client)
        verify_replacement_before_first_sync(engine)
        assert not engine.sync_theory().errors and not engine.sync_primary().errors
        assert verify_records(client, engine.config) == identities
        read_evaluation(client, engine.config, incoming)
        if (incoming / portable_consistency.OUT).exists():
            portable_consistency.consume(client, engine.config, incoming, mutate=True)
        verify_withdrawals(client, engine.config)
        if states:
            portable_bibliography.verify(engine, client, states, 2)
            portable_bibliography.undo(engine, client, states, 2)
            light_preview = portable_bibliography.undo(engine, client, states, 1)
        run(client, "previous", confirmed=True)
        if states:
            portable_bibliography.reject_previous_window(client, engine.config, light_preview)
        assert load_config(config).index_dir == cfg.index_dir
        assert before == (original / REF).read_bytes()
    with session(config) as (engine, client):
        assert verify_records(client, engine.config) == identities
        if (incoming / portable_consistency.OUT).exists():
            portable_consistency.rollback(client, engine.config)
        if states:
            portable_bibliography.verify(engine, client, states, 1)
            portable_bibliography.undo(engine, client, states, 1)
            print("PASS: PaperRAG/16 decisions, explicit blanks, handwritten annotations, search, "
                  "two-batch undo, cache rebuild, local grants and sync job isolation")
    print("PASS: full + lightweight migration, stable IDs, read-only remap and clean rollback")


def verify_records(client, cfg):
    studio = Studio(client, cfg)
    data = studio.call("query")
    assert data["total"] == data["sources"] == 2
    assert all(item["uses"][0]["role"] == "限定" for item in data["items"])
    written = studio.call("output/preview")
    assert {row["quote"] for row in written["rows"]} == {"青河村", "柳堤水闸。"}
    assert not written["skipped"]
    page = next(row for row in written["rows"] if row["quote"] == "柳堤水闸。")
    turn = next(row for row in written["rows"] if row["quote"] == "青河村")
    assert page["location"] == "原书第 12 页 · PDF 第 2 页 · 人工已核实"
    assert "00:03:35" in turn["location"] and turn["edition"] == "忠实校对稿"
    proof = studio.call("resolve", id=turn["id"])["proof"]
    assert proof["corrected"] == "青河村。" and proof["original"] == "青何村。"
    other = Studio(client, cfg, "Beta")
    sibling = other.call("output/preview")["rows"]
    assert len(sibling) == 2 and {r["quote"] for r in sibling} == {"乙村记录", "柳堤水闸。"}
    beta = next(r for r in sibling if r["quote"] == "乙村记录")
    assert "00:09:40" in beta["location"]
    assert "乙项目" not in str(data)
    assert not {r["id"] for r in written["rows"]} & {r["id"] for r in sibling}
    for space, key in ((studio, beta["id"]), (other, page["id"])):
        assert space.request("resolve", id=key).status_code == 409
        assert space.request("output/preview", ids=[key]).status_code == 409
    assert other.request("output/render", ticket=written["ticket"], fmt="md").status_code == 409
    for fmt in ("md", "docx"):
        result = studio.request("output/render", ticket=written["ticket"], fmt=fmt)
        assert result.is_success
        text = result.content.decode() if fmt == "md" else "\n".join(
            p.text for p in Document(io.BytesIO(result.content)).paragraphs)
        assert all(term in text for term in ("青河村", "00:03:35", "柳堤水闸。", page["location"]))
        assert all(term not in text for term in ("乙村记录", "乙项目", "青何村", "00:09:40", "甲.txt"))
    mounted, = Studio(client, cfg, MOUNT).call("output/preview")["rows"]
    assert mounted["quote"] == "水闸竣工"
    print("PASS: separate same-name transcripts, shared scan, timed turn, PDF 2 / printed 12, Word and Markdown")
    return {r["id"]: (r["version"], r["location"]) for r in [*written["rows"], *sibling, mounted]}


def verify_withdrawals(client, cfg):
    studio = Studio(client, cfg)
    before = studio.call("output/preview")
    scope, items = citation(client)
    assert client.post(API, json=dict(scope, action="revoke", confirmed=True, token=items[0]["token"])).is_success
    assert studio.request("output/render", ticket=before["ticket"], fmt="docx").status_code == 409
    assert [r["quote"] for r in studio.call("output/preview")["rows"]] == ["青河村"]
    params = {"project": "Alpha", "rel_path": "甲.txt"}
    post(client, "unconfirm", dict(params, version=post(client, "open", params)["version"]))
    assert not studio.call("output/preview")["rows"]
    assert [r["quote"] for r in Studio(client, cfg, "Beta").call("output/preview")["rows"]] == ["乙村记录"]
    print("PASS: revoke exact page and confirmed edition after migration, reject old preview, preserve sibling")


@contextmanager
def installation():
    with tempfile.TemporaryDirectory(prefix="pr-") as tmp:
        home = Path(tmp).resolve()
        with patch.object(backup, "default_folder", lambda: home / "local"):
            yield home


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("produce", "consume"))
    parser.add_argument("exchange", type=Path)
    args = parser.parse_args()
    with installation() as home:
        (produce if args.action == "produce" else consume)(home, args.exchange)


if __name__ == "__main__":
    main()
