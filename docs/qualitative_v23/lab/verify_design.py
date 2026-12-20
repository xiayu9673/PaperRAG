"""Offline design probes. Uses real evidence routes and a throwaway schema, never a configured library."""
from __future__ import annotations

import json
import math
import os
import sqlite3
import statistics
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
os.environ["HF_HUB_OFFLINE"] = "1"

from starlette.testclient import TestClient

from paper_rag.web_server import create_app
from tests.test_evidence_workbench import Studio
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

# Short names here are for the experiment only. No change to a shipped schema.
DDL = """
CREATE TABLE lab_code(
    space_id TEXT, code TEXT, parent TEXT, PRIMARY KEY(space_id,code),
    FOREIGN KEY(space_id,parent) REFERENCES lab_code(space_id,code)
);
CREATE TABLE lab_case(
    space_id TEXT, name TEXT, PRIMARY KEY(space_id,name)
);
CREATE TABLE lab_link(
    space_id TEXT, item_id TEXT, name TEXT, PRIMARY KEY(space_id,item_id,name),
    FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY(space_id,name) REFERENCES lab_case(space_id,name)
);
CREATE TABLE lab_apply(
    space_id TEXT, item_id TEXT, code TEXT, state TEXT NOT NULL,
    PRIMARY KEY(space_id,item_id,code),
    FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY(space_id,code) REFERENCES lab_code(space_id,code)
);
CREATE INDEX lab_apply_code ON lab_apply(space_id,code,state,item_id);
"""
SELECT = """
WITH RECURSIVE subtree(code) AS (
  SELECT code FROM lab_code WHERE space_id=?1 AND code=?2
  UNION SELECT c.code FROM lab_code c JOIN subtree t ON t.code=c.parent WHERE c.space_id=?1
), contributing AS (
  SELECT a.item_id,a.code,l.name,i.source_id FROM subtree t
  JOIN lab_apply a ON a.space_id=?1 AND a.code=t.code AND a.state='confirmed'
  JOIN lab_link l ON (l.space_id,l.item_id)=(a.space_id,a.item_id)
  JOIN evidence_items i ON (i.space_id,i.id)=(a.space_id,a.item_id)
)
SELECT name,count(*),count(DISTINCT item_id),count(DISTINCT source_id)
FROM contributing GROUP BY name ORDER BY name
"""
SENTENCES = (
    "我没再去镇里，后来是村干部替我送的。",
    "材料齐了，那趟我就省下了。",
    "第一回去说少了章，补齐以后我又跑了两趟。",
    "隔壁邻居替我交了表，我一次都没去。",
)


def check_evidence(root):
    cfg = _write_test_config(root)
    with closing(make_engine(cfg)) as engine, TestClient(create_app(engine=engine), base_url="http://127.0.0.1") as client:
        project = engine.config.primary_dir / "甲组"
        project.mkdir()
        (engine.config.primary_dir / "乙组").mkdir()
        paths = [project / f"第{i+1}份.txt" for i in range(2)]
        for i, path in enumerate(paths):
            path.write_text("".join(SENTENCES[2*i:2*i+2]), encoding="utf8")
        assert not engine.sync_primary().errors
        studio, other = Studio(client, engine.config, "甲组"), Studio(client, engine.config, "乙组")
        sid = studio.scope["space_id"]
        ids = [studio.save(paths[i//2].name, text) for i, text in enumerate(SENTENCES)]
        assert studio.save(paths[0].name, SENTENCES[0]) == ids[0]
        assert other.request("resolve", id=ids[0]).status_code == 409
        for title, role in [("本人少跑", "支持"), ("总负担降低", "限定")]:
            topic = studio.call("topics", title=title)["id"]
            studio.call("uses", item_id=ids[0], topic_id=topic, statement_rev=1, role=role, reason="合成对照")
        db = engine.studio_store._conn
        with engine.studio_store._lock, db:
            db.executescript(DDL)
            assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            db.execute("INSERT INTO lab_code VALUES(?, '负担', NULL)", (sid,))
            db.executemany("INSERT INTO lab_code VALUES(?,?,'负担')", [(sid,c) for c in ('少跑','代送','补件')])
            db.executemany("INSERT INTO lab_case VALUES(?,?)", [(sid,c) for c in ('A','B','C')])
            db.executemany("INSERT INTO lab_link VALUES(?,?,?)", [(sid,k,'A' if i<2 else 'B') for i,k in enumerate(ids)])
            for i, code in [(0,'少跑'),(0,'代送'),(1,'少跑'),(2,'补件'),(3,'代送')]:
                db.execute("INSERT INTO lab_apply VALUES(?,?,?,?)",
                           (sid,ids[i],code,'pending' if i==3 else 'confirmed'))
            before = [tuple(row) for row in db.execute(SELECT,(sid,'负担'))]
            assert before == [('A',3,2,1), ('B',1,1,1)]
            naive = db.execute("""SELECT count(*) FROM lab_apply a
               JOIN lab_link l ON (l.space_id,l.item_id)=(a.space_id,a.item_id)
               LEFT JOIN evidence_uses u ON (u.space_id,u.item_id)=(a.space_id,a.item_id)
               WHERE a.space_id=? AND l.name='A' AND a.state='confirmed'""", (sid,)).fetchone()[0]
            assert naive == 5
            db.execute("UPDATE lab_apply SET state='confirmed' WHERE space_id=? AND item_id=?", (sid,ids[3]))
            assert [tuple(r) for r in db.execute(SELECT,(sid,'负担'))] == [('A',3,2,1),('B',2,2,1)]
            # Cross-space lookup is empty. An FK blocks a same-named code in another space.
            second = other.scope["space_id"]
            assert not list(db.execute(SELECT, (second,'负担')))
            db.execute("INSERT INTO lab_code VALUES(?, '负担', NULL)",(second,))
            try:
                db.execute("INSERT INTO lab_apply VALUES(?,?,?,?)",(second,ids[0],"负担","confirmed"))
            except sqlite3.IntegrityError:
                pass
            else:
                raise AssertionError("foreign assignment accepted")
    with closing(make_engine(cfg)) as engine, TestClient(create_app(engine=engine), base_url="http://127.0.0.1") as cli:
        assert not engine.sync_primary(force_reindex=True).errors
        studio = Studio(cli,engine.config,"甲组")
        assert all(studio.call("resolve",id=k)["proof"]["valid"] for k in ids)
        paths[1].write_text(paths[1].read_text("utf8").replace("两趟","三趟"),encoding="utf8")
        valid = [studio.call("resolve",id=k)["proof"]["valid"] for k in ids]
        assert valid == [True,True,False,False]
        assert studio.request("copy",id=ids[2],rev=1).status_code == 409
        return {"A_naive_join":naive,"rows_case_applications_items_sources":before,
                "valid_after_reindex":4,"valid_after_edit":sum(valid),"old_copy_blocked":True,
                "cross_project_rejected":True}


def check_receipts(path):
    """Simulate a recipient change. A valid receipt proves protocol completion, not comprehension."""
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE units(id INTEGER PRIMARY KEY, body TEXT, revision INT, recipient TEXT);
        CREATE TABLE receipts(id INTEGER PRIMARY KEY, payload TEXT);
        CREATE TABLE decisions(id INTEGER PRIMARY KEY, accepted INT);
        """)
        with db:
            db.executemany("INSERT INTO units VALUES(?,?,1,NULL)",enumerate(SENTENCES,1))
    def issue(db,who):
        with db:
            pending = [k for k, in db.execute("SELECT id FROM units WHERE id NOT IN (SELECT id FROM receipts)")]
            db.executemany("UPDATE units SET recipient=? WHERE id=?",[(who,k) for k in pending])
            return pending
    def submit(db, who, rows):
        with db:
            for k,rev,outcome,quote in rows:
                row = db.execute("SELECT body,revision,recipient FROM units WHERE id=?",(k,)).fetchone()
                if not row or row[1:] != (rev,who) or outcome not in ("suggest","none","uncertain"):
                    raise ValueError
                if (outcome=="suggest" and (not quote or row[0].count(quote)!=1)) or (outcome!="suggest" and quote):
                    raise ValueError
                payload=json.dumps([who,rev,outcome,quote])
                saved=db.execute("SELECT payload FROM receipts WHERE id=?", (k,)).fetchone()
                if saved and saved[0] != payload:
                    raise ValueError
                db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?)",(k,payload))
    def reject(db,who,batch):
        n=db.execute("SELECT count(*) FROM receipts").fetchone()[0]
        try:
            submit(db,who,batch)
        except ValueError:
            assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == n
            return
        raise AssertionError("bad receipt accepted")
    with closing(sqlite3.connect(path)) as db:
        assert issue(db,"助手甲")==[1,2,3,4]
        first=[(1,1,"suggest","村干部替我送的"),(2,1,"none","")]
        submit(db,"助手甲",first)
        submit(db,"助手甲",first)
        reject(db,"助手甲",[(1,1,"none","")])
        reject(db,"助手甲",[(3,1,"none",""),(4,1,"suggest","不存在的原话")])
        reject(db,"助手甲",[(8,1,"none","")])
        assert db.execute("SELECT count(*) FROM receipts").fetchone()[0]==2
    with closing(sqlite3.connect(path)) as db:
        assert issue(db,"助手乙")==[3,4]
        reject(db,"助手甲",[(3,1,"none","")])
        reject(db,"助手乙",[(4,2,"none","")])
        submit(db,"助手乙",[(3,1,"uncertain",""),(4,1,"suggest","邻居替我交了表")])
        assert db.execute("SELECT count(*) FROM receipts").fetchone()[0]==4
        assert db.execute("SELECT count(*) FROM decisions").fetchone()[0]==0
        return {"authorized":4,"issued_unique":4,"before_restart":2,"reissued":[3,4],
                "after_restart":4,"rejected_batches":5,"automatic_decisions":0}


def bench():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
        CREATE TABLE evidence_items(space_id TEXT,id TEXT,source_id TEXT,PRIMARY KEY(space_id,id));
        """+DDL)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("INSERT INTO lab_code VALUES('s','root',NULL)")
        db.executemany("INSERT INTO lab_code VALUES('s',?, 'root')",[(str(i),) for i in range(24)])
        db.executemany("INSERT INTO lab_case VALUES('s',?)",[(str(i),) for i in range(100)])
        db.executemany("INSERT INTO evidence_items VALUES('s',?,?)",[(str(i),str(i//10)) for i in range(10000)])
        db.executemany("INSERT INTO lab_link VALUES('s',?,?)",[(str(i),str(i//100)) for i in range(10000)])
        db.executemany("INSERT INTO lab_apply VALUES('s',?,?,'confirmed')",
                       [(str(i),str((i+j)%24)) for i in range(10000) for j in range(3)])
        ms=[]
        for _ in range(31):
            t=time.perf_counter()
            rows=list(db.execute(SELECT,("s","root")))
            ms.append((time.perf_counter()-t)*1000)
            assert len(rows)==100 and all(row[1:]==(300,100,10) for row in rows)
        return {"first_ms":round(ms[0],1),"p50_ms":round(statistics.median(ms[1:]),1),
                "p95_ms":round(sorted(ms[1:])[math.ceil(30*.95)-1],1)}


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("Please run without -O")
    with tempfile.TemporaryDirectory(prefix="pr-qual-") as folder:
        tmp=Path(folder).resolve()
        print(json.dumps({"evidence":check_evidence(tmp),"receipts":check_receipts(tmp/"queue.db"),
                          "sqlite":sqlite3.sqlite_version,"bench":bench()},indent=2))
