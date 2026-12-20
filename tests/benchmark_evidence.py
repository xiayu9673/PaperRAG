"""Time project evidence filtering only, using 10,000 synthetic records and no real library."""

import statistics
import tempfile
import time
from contextlib import closing
from pathlib import Path

from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


def run(root):
    with (
        closing(make_engine(_write_test_config(root))) as engine,
        TestClient(create_app(engine=engine), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update({"X-PaperRAG-Library": backup.workspace(engine.config)})
        scope = client.post("/api/evidence/open", json={"project": ""}).json()
        sid = scope["space_id"]
        studio = engine.studio_store
        db = studio._conn
        with studio._lock, db:
            db.executemany(
                "INSERT INTO evidence_sources VALUES(?,?,'theory',?)",
                ((sid, str(i), f"合成{i}.txt") for i in range(100)),
            )
            db.executemany(
                """INSERT INTO evidence_items(space_id,id,source_id,edition,source_rev,selector_json,
                anchor_key,exact,nature,themes_json,memo,title_snapshot,created_at,updated_at)
                VALUES(?,?,?,'text','test','{}',?,?,'理论依据','["代办"]','','台账',?,?)""",
                (
                    (sid, str(i), str(i % 100), str(i), "代办记录 第" + str(i) + "段。" + "归档" * 50, i, i)
                    for i in range(10000)
                ),
            )
            for n in range(3):
                db.execute(
                    "INSERT INTO evidence_topics(space_id,id,title,memo) VALUES(?,?,?,'')",
                    (sid, str(n), f"问题{n}"),
                )
                db.execute(
                    """INSERT INTO evidence_uses(space_id,topic_id,item_id,role,reason,checked_statement_rev)
                              SELECT space_id,?,id,'限定','补充条件',1 FROM evidence_items""",
                    (str(n),),
                )
        for f in ({}, {"topic_id": "1", "role": "限定"}, {"q": "代办记录", "theme": "代办"}):
            elapsed = []
            for _ in range(31):
                start = time.perf_counter()
                res = client.post("/api/evidence/query", json={**scope, "filters": f}).json()
                elapsed.append((time.perf_counter() - start) * 1000)
                assert res["total"] == 10000 and res["sources"] == 100 and len(res["items"]) == 50
            print(
                f,
                f"first {elapsed[0]:.1f} ms | median {statistics.median(elapsed[1:]):.1f} ms "
                f"| p95 {sorted(elapsed[1:])[28]:.1f} ms",
            )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work).resolve())
