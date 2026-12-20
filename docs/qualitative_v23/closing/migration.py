"""Exercise a disposable library through Studio's backup, restart and switch-back APIs."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from docs.qualitative_v23.closing.benchmark import seed
from paper_rag.config import load_config
from paper_rag.web_server import create_app
from tests.test_backup import archive_path, restore, run
from tests.test_qualitative_comparison import Fieldwork
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


def check(size):
    timings = {}
    last = time.monotonic()

    def tick(label):
        nonlocal last
        now = time.monotonic()
        timings[label] = round(now - last, 3)
        last = now
        print(label, timings[label], file=sys.stderr, flush=True)

    with (
        tempfile.TemporaryDirectory(prefix="qa-scale-") as folder,
        patch(
            "paper_rag.backup.default_folder",
            return_value=Path(folder).resolve() / "archive",
        ),
    ):
        tmp = Path(folder).resolve()
        src = tmp / "source"
        dst = tmp / "dest"
        src.mkdir()
        dst.mkdir()
        cfg = _write_test_config(dst)
        with closing(make_engine(_write_test_config(src))) as e:
            api, scope, cases = seed(e, size)
            tick("seed_s")
            ref = api.handle("qa/overview", scope)["matrix"]
            assert ref["counts"] == {"items": size, "marks": size * 3, "sources": 6}
            tick("first_s")
            with TestClient(
                create_app(engine=e), base_url="http://127.0.0.1:8765"
            ) as client:
                archive = run(client, "create", light=False)
                assert archive_path(archive).is_relative_to(tmp)
                tick("backup_s")
        with (
            closing(make_engine(cfg)) as dest,
            TestClient(
                create_app(engine=dest), base_url="http://127.0.0.1:8765"
            ) as client,
        ):
            prior = dest.config
            marker = prior.primary_dir / "Before"
            marker.mkdir()
            (marker / "before.txt").write_text("原位置", "utf8")
            assert restore(client, archive)["switched"]
            tick("restore_s")
        with (
            closing(make_engine(cfg)) as dest,
            TestClient(
                create_app(engine=dest), base_url="http://127.0.0.1:8765"
            ) as client,
        ):
            study = Fieldwork(client, dest.config, "Trial")
            now = study.call("qa/overview")["matrix"]
            assert now["rows"] == ref["rows"] and now["counts"] == ref["counts"]
            payload = study.write(
                "drill",
                ticket=now["screen"],
                targets=[{"case_id": cases[0], "code_id": now["columns"][0]}],
            )
            k = payload["items"][0]["id"]
            item = study.call("qa/item", id=k)
            assert item["proof"]["valid"] and len(item["item"]["marks"]) == 3
            tick("reopen_drill_s")
            run(client, "previous", confirmed=True)
            assert (
                load_config(cfg) == prior
                and (marker / "before.txt").read_text("utf8") == "原位置"
            )
            assert not study.request("qa/overview").is_success
            tick("switch_back_s")
        result = dict(
            items=size,
            marks=3 * size,
            zip_bytes=archive_path(archive).stat().st_size,
            **timings,
        )
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    check(int(sys.argv[1]))
