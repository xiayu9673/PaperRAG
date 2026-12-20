"""Exchange only generated, synthetic Studio backups between two CI runners."""
import argparse
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pymupdf
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.web_server import create_app
from tests.test_backup import pick, restore, run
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


def produce(home, outgoing):
    outgoing.mkdir(parents=True, exist_ok=True)
    config = _write_test_config(home)
    add_mounted_primary_project(config, MOUNT, external(home / "本地挂载"))
    with session(config) as (engine, client):
        cfg = engine.config
        folder = cfg.primary_dir / "Alpha"
        folder.mkdir()
        (folder / "空目录").mkdir()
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
        post(client, "confirm", approve(client))
        scope, items = citation(client)
        assert not items
        assert client.post(API, json=dict(scope, action="confirm", quote="柳堤水闸。",
                                          confirmed=True, page=2, printed="12")).is_success
        audio = home / "录音"
        audio.mkdir()
        (audio / "示例.mp3").write_bytes(b"synthetic audio bytes")
        result = run(client, "create", audio=pick(client, audio))
        path = Path(result["directory"]) / result["name"]
        with ZipFile(path) as z:
            assert z.testzip() is None and not any(n.startswith("external/") for n in z.namelist())
            assert not any(str(home).encode() in z.read(n) for n in z.namelist())
        shutil.copyfile(path, outgoing / path.name)
    print("PASS: synthetic full backup with relative paths, confirmed edition, recording and page 12")


def consume(home, incoming):
    original = external(home / "移动硬盘 新位置")
    archive, = incoming.glob("PaperRAG-*.zip")
    config = _write_test_config(home)
    library = backup.default_folder()
    library.mkdir()
    shutil.copyfile(archive, library / archive.name)
    old = load_config(config)
    before = (original / REF).read_bytes()
    with session(config) as (_, client):
        result = restore(client, {"name": archive.name}, mounts={MOUNT: pick(client, original)})
        assert result["switched"] and result["sync"]
    with session(config) as (engine, client):
        cfg = engine.config
        assert (cfg.primary_dir / "Alpha/空目录").is_dir()
        assert cfg.mounted_primary_projects[MOUNT] == original
        assert (cfg.index_dir.parent / "recordings/示例.mp3").read_bytes() == b"synthetic audio bytes"
        assert search(client, "青河村") and search(client, "青何村", "original")
        for synced in (False, True):
            if synced:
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
        run(client, "previous", confirmed=True)
        assert load_config(config) == old
    print("PASS: foreign backup restored, reopened and resynced, citation, audio, read-only remap, rollback")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("produce", "consume"))
    parser.add_argument("exchange", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="pr-") as tmp:
        home = Path(tmp).resolve()
        with patch.object(backup, "default_folder", lambda: home / "local"):
            (produce if args.action == "produce" else consume)(home, args.exchange)


if __name__ == "__main__":
    main()
