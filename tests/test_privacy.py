"""Only disposable roots, fictional turns, no user keychain, accounts, audio or network."""

from contextlib import closing
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document

from paper_rag.feedback import InputProblem
from paper_rag.privacy.service import Board
from paper_rag.review_core import ReviewCore
from tests.test_review_pipeline import _write_test_config, make_engine

A = "🙂我叫江墨兰。第二次写江墨兰，补贴600元。"
B = "卫生院的江墨兰，人称小江。"
SECRET = "sample-only-unlock-42"


@pytest.fixture
def setup_board(tmp_path):
    with closing(make_engine(_write_test_config(tmp_path))) as engine:
        for project in ("Alpha", "Beta"):
            root = engine.config.primary_dir / project
            root.mkdir()
            for name, text in [("甲", A), ("乙", B), ("丙", "同名的江墨兰是司机，并非医生。")]:
                (root / (name + ".txt")).write_text(
                    "发言人 1 00:00:02\n" + text + "\n发言人 2 00:00:09\n普通的第二段。", encoding="utf8"
                )
        assert not engine.sync_primary().errors
        c = ReviewCore(engine)
        yield (
            Board(c, root=tmp_path / "private", downloads=tmp_path / "output"),
            engine.config.primary_dir / "Alpha",
        )


class Work:
    def __init__(self, board, project="Alpha", password=SECRET):
        self.board = board
        self.ctx = {"project": project}
        cat = self.ask("open")
        self.ctx.update(cat["scope"])
        self.files = {x["rel_path"][0]: x for x in cat["files"]}
        data = self.ask("unlock", mode="password", secret=password, create=not cat["exists"])
        self.ctx["session"] = data["session"]

    def ask(self, action, **body):
        result = self.board.handle(action, {**self.ctx, **body})
        if "revision" in result:
            self.ctx["revision"] = result["revision"]
            self.data = result
        return result

    def add(self, names="甲乙丙", scan=False):
        return self.ask("add", sources=[self.files[k] for k in names], scan=scan)

    def mark(self, doc, a, b, kind="person", **extra):
        s = self.data["docs"][doc]["units"][0]["text"]
        self.ask(
            "edit",
            doc=doc,
            unit=0,
            field="text",
            start=a,
            stop=b,
            exact=s[a:b],
            kind=kind,
            choice="mask",
            **extra,
        )
        return next(
            i["id"] for i in self.data["docs"][doc]["marks"] if i["field"] == "text" and i["start"] == a
        )

    def approve(self, doc):
        for i, row in enumerate(self.data["docs"][doc]["units"]):
            self.ask("approve", doc=doc, unit=i, stamp=row["stamp"])


def test_projection_and_stale(setup_board):
    board, root = setup_board
    before = (root / "甲.txt").read_bytes()
    w = Work(board)
    w.add("甲乙")
    a, b = w.data["docs"]
    i = A.rindex("江墨兰")
    w.mark(a, i, i + 3)
    unit = w.data["docs"][a]["units"][0]
    assert "我叫江墨兰" in unit["copy"] and unit["copy"].count("江墨兰") == 1
    with pytest.raises(InputProblem):
        w.ask(
            "edit",
            doc=a,
            unit=0,
            field="text",
            start=i,
            stop=i + 3,
            exact="李成松",
            kind="person",
            choice="mask",
        )
    with pytest.raises(InputProblem):
        w.ask("preview", doc=a, fmt="txt")
    w.mark(a, 3, 6)
    w.approve(a)
    for fmt in ("txt", "docx"):
        v = w.ask("preview", doc=a, fmt=fmt)
        assert "发言人" not in v["text"] and "600元" in v["text"]
        start = v["text"].index("600元")
        res = w.ask("locate", doc=a, start=start, stop=start + 4, exact="600元", stamp=v["stamp"])
        assert res["ranges"][0]["start"] == A.index("600元")
        file = w.ask("export", doc=a, fmt=fmt, ticket=v["ticket"], confirmed=True)
        dest = board.downloads / file["filename"]
        if fmt == "docx":
            raw = dest.read_bytes()
            with ZipFile(BytesIO(raw)) as z:
                assert all("江墨兰".encode() not in z.read(f) for f in z.namelist())
            assert "600元" in "".join(p.text for p in Document(BytesIO(raw)).paragraphs)
        else:
            assert dest.read_text() == v["text"]
        with pytest.raises(InputProblem):
            w.ask("export", doc=a, fmt=fmt, ticket=v["ticket"], confirmed=True)
    assert (root / "甲.txt").read_bytes() == before and not board.core._record("Alpha", "甲.txt")
    pending = w.ask("preview", doc=a, fmt="txt")
    (root / "甲.txt").write_bytes(before.replace(b"600", b"601"))
    with pytest.raises(InputProblem):
        w.ask("export", doc=a, fmt="txt", ticket=pending["ticket"], confirmed=True)
    assert w.ask("get")["docs"][a]["stale"]
    w.approve(b)


def test_sealed_session_isolation(setup_board):
    board, _root = setup_board
    w = Work(board)
    w.add("甲")
    a = next(iter(w.data["docs"]))
    old = w.ctx.copy()
    w.mark(a, 3, 6)
    with pytest.raises(InputProblem):
        board.handle("undo", old)
    with pytest.raises(InputProblem):
        w.ask("get", project="Beta")
    w.ask("lock")
    with pytest.raises(InputProblem):
        w.ask("get")
    with pytest.raises(InputProblem):
        Work(board, password="wrong-pass-phrase")
    other = Work(board, "Beta")
    assert not other.data["docs"]
    other.ask("lock")
    w = Work(Board(board.core, root=board.root, downloads=board.downloads))
    assert a in w.data["docs"]
    for f in board.root.rglob("*"):
        if f.is_file():
            assert all(v.encode() not in f.read_bytes() for v in ("江墨兰", "甲.txt", "Alpha", SECRET))


def test_alias_constraints_approval_and_detach(setup_board):
    board, root = setup_board
    w = Work(board)
    w.add()
    d, e, f = w.data["docs"]
    a = w.mark(d, 3, 6)
    b = w.mark(e, B.index("江"), B.index("江") + 3)
    c = w.mark(f, 3, 6)
    alias = w.mark(e, B.index("小"), B.index("小") + 2)

    def info(key):
        return next(m for v in w.data["docs"].values() for m in v["marks"] if m["id"] == key)

    assert len({info(x)["code"] for x in (a, b, c, alias)}) == 4
    assert any("同名" in t for t in info(c)["hints"])

    def link(l, r, decision):
        return w.ask("link", left=l, right=r, choice=decision, confirmed=True)["links"][-1]

    link(a, c, "different")
    edge = link(a, b, "same")
    link(b, alias, "same")
    assert info(a)["code"] == info(alias)["code"] != info(c)["code"]
    with pytest.raises(InputProblem):
        link(c, alias, "same")
    w.approve(d)
    payload = w.ask("preview", doc=d, fmt="txt")
    w.ask("undo", event=edge["id"])
    assert info(a)["code"] != info(b)["code"] == info(alias)["code"]
    assert not w.data["docs"][d]["complete"]
    with pytest.raises(InputProblem):
        w.ask("export", doc=d, fmt="txt", ticket=payload["ticket"], confirmed=True)
    link(a, b, "same")
    w.approve(d)
    (root / "乙.txt").write_text("变更", encoding="utf-8")
    assert w.ask("get")["docs"][d]["blocked"]
    with pytest.raises(InputProblem):
        w.ask("preview", doc=d, fmt="txt")
    w.ask("undo", event=w.data["links"][-1]["id"])
    assert not w.data["docs"][d]["blocked"]
    assert not w.data["docs"][d]["complete"]


def test_scan_repeat_partial_and_keep(setup_board):
    board, root = setup_board
    (root / "甲.txt").write_text(
        "\n\n".join(["🙂我叫江墨兰。第二次写江墨兰，补贴600元。"] + ["这里有研究事实。"] * 18),
        encoding="utf8",
    )
    w = Work(board)
    w.add("甲乙", scan=True)
    d, e = w.data["docs"]
    w.ask("scan", doc=d, offset=0)
    assert not w.data["docs"][d]["scan_done"]
    with pytest.raises(InputProblem):
        w.approve(d)
    with pytest.raises(InputProblem):
        w.ask("scan", doc=d, offset=0)
    w.ask("lock")
    w = Work(board)
    w.ask("scan", doc=d, offset=16)
    w.ask("scan", doc=e, offset=0)
    doc = w.data["docs"][d]
    assert "未使用模型" in doc["profile"]
    m = next(m for m in doc["marks"] if m["exact"] == "江墨兰")
    with pytest.raises(InputProblem):
        w.approve(d)
    w.ask("edit", doc=d, **dict(m, choice="mask"))
    w.ask("repeat", doc=d, id=m["id"])
    for k in [d, e]:
        candidates = [
            x for x in w.data["docs"][k]["marks"] if x["exact"] == "江墨兰" and x["choice"] == "pending"
        ]
        assert len(candidates) == 1 and candidates[0]["code"] != m["code"]
    w.ask("edit", doc=e, **dict(candidates[0], choice="keep"))
    assert "江墨兰" in w.data["docs"][e]["units"][0]["copy"]
    assert "江墨兰" not in w.data["docs"][d]["units"][0]["copy"]


def test_confirmed_and_replacement_change(setup_board):
    board, _root = setup_board
    core = board.core
    ref = {"project": "Alpha", "rel_path": "甲.txt"}
    ref["version"] = core.handle("open", ref)["version"]
    core.handle("confirm", ref)
    w = Work(board)
    w.add("甲")
    d = next(iter(w.data["docs"]))
    assert w.data["docs"][d]["edition"] == "confirmed"
    w.ask(
        "edit",
        doc=d,
        unit=0,
        start=3,
        stop=6,
        field="text",
        exact="江墨兰",
        choice="general",
        kind="person",
        general="一位村民",
    )
    w.approve(d)
    v = w.ask("preview", doc=d, fmt="txt")
    a = v["text"].index("村民")
    assert (
        w.ask("locate", doc=d, start=a, stop=a + 2, exact="村民", stamp=v["stamp"])["ranges"][0]["exact"]
        == "江墨兰"
    )
    core.handle("unconfirm", ref)
    assert w.ask("get")["docs"][d]["stale"]


def test_tamper_link_escape_and_backup(setup_board, tmp_path):
    import sqlite3

    from paper_rag import backup

    board, root = setup_board
    w = Work(board)
    w.add("甲")
    d = next(iter(w.data["docs"]))
    w.ask(
        "edit",
        doc=d,
        unit=0,
        start=3,
        stop=6,
        field="text",
        exact="江墨兰",
        choice="general",
        kind="person",
        general="PRIVATEALIASDEMO",
    )
    w.approve(d)
    if __import__("os").name != "nt":
        board.downloads.symlink_to(root, target_is_directory=True)
        with pytest.raises((InputProblem, PermissionError)):
            w.ask("preview", doc=d, fmt="txt")
        board.downloads.unlink()
    board.downloads = root / "copy"
    with pytest.raises(InputProblem):
        w.ask("preview", doc=d, fmt="txt")
    assert not any("privacy" in k for table in backup.TABLES.values() for k in table)
    for file in board.cfg.index_dir.glob("*"):
        if file.is_file():
            assert b"PRIVATEALIASDEMO" not in file.read_bytes()
    with closing(sqlite3.connect(next(board.root.glob("*.db")))) as db, db:
        db.execute("UPDATE sealed SET data=randomblob(45)")
    with pytest.raises(InputProblem):
        w.ask("get")


def test_detection_boundaries():
    from paper_rag.privacy.detect import candidates

    for value in [
        "test.demo@example.invalid",
        "０００８１２３００４１",
        "零零零 八一三五 零零二六",
        "00000019990101000X",
    ]:
        s = f"🙂电话是{value}，每年600元。"
        assert any(s[a:b] == value for a, b, _, _ in candidates(s, {}))
    for v in ["夏天", "田野", "金秋"]:
        s = f"外号是{v}，当时在厂里。"
        assert [s[a:b] for a, b, t, _ in candidates(s, {}) if t == "person"] == [v]


def test_model_scope_and_replay(setup_board):
    import json
    import time

    from starlette.testclient import TestClient

    from paper_rag import backup
    from paper_rag.config import set_llm_config
    from paper_rag.web_server import create_app

    board, _root = setup_board
    w = Work(board)
    w.add("甲")
    d = next(iter(w.data["docs"]))
    w.mark(d, 3, 6)
    i = A.rindex("江墨兰")
    w.mark(d, i, i + 3)
    w.approve(d)
    w.ask("lock")
    engine = board.core.engine
    sent = []

    def fake(**payload):
        messages = payload["messages"]
        sent.append(messages)
        data = json.loads(messages[1]["content"])
        if "directory" in data:
            return '{"read":["S1"]}'
        return json.dumps(
            {
                "read": list(data["rows"]),
                "opinions": [
                    {
                        "choice": "risk",
                        "quotes": [
                            {"row": "R1", "exact": "600元" if len(sent) < 3 else "没有这段", "nth": 1}
                        ],
                        "reason": "检查细节",
                    }
                ],
            },
            ensure_ascii=False,
        )

    price = {"provider": "openai_compatible", "model": "synthetic", "base_url": "https://example.test/v1"}
    set_llm_config(engine.config.config_path, **price, api_key="not-for-output")
    headers = {"X-PaperRAG-Library": backup.workspace(engine.config)}
    with TestClient(
        create_app(engine=engine, llm_transport_override=fake, privacy_root_override=board.root),
        headers=headers,
    ) as client:
        assert client.post(
            "/api/review/job_price", json=dict(price, input=1, output=2, currency="CNY")
        ).is_success
        assert client.post("/api/privacy/open", json=w.ctx).status_code == 403
        ctx = {"project": "Alpha"}
        client.headers["Origin"] = "http://127.0.0.1"
        client.headers["host"] = "127.0.0.1"

        def ask(action, fail=False, **kw):
            r = client.post("/api/privacy/" + action, json=dict(ctx, **kw))
            if fail:
                assert r.status_code in (403, 409), r.text
                return
            assert r.is_success, (r.status_code, r.text)
            data = r.json()
            if "revision" in data:
                ctx.update(revision=data["revision"], session=data["session"])
            return data

        ctx.update(ask("open")["scope"])
        ask("unlock", secret=SECRET, mode="password", create=False)
        args = {"client": "api", "targets": [{"doc": d, "unit": 0}], "pool": [{"doc": d, "unit": 1}]}
        pre = ask("ai_preview", **args)
        assert not sent and pre["stage"] == "select"
        assert all(
            v not in str(pre["messages"])
            for v in ["江墨兰", "甲.txt", "Alpha", "发言人", "普通的第二段", "not-for-output", d]
        )

        def confirm(p):
            return dict(confirmed=True, **{k: p[k] for k in ("ticket", "model", "client", "signature")})

        ask("ai_start", True, **dict(confirm(pre), model="changed"))
        ask("ai_start", True, **confirm(pre))
        assert not sent

        def run(pre):
            review = ask("ai_start", **confirm(pre))
            for _ in range(100):
                response = ask("get")
                if not response["running"]:
                    break
                time.sleep(0.01)
            item = response["reviews"][-1]
            assert item["id"] == review["id"]
            assert sent[-1] == pre["messages"]
            return item

        first = run(ask("ai_preview", **args))
        assert first["status"] == "verified"
        assert len(sent) == 1
        next_preview = ask("ai_preview", client="api", follow=first["id"])
        assert "普通的第二段" in str(next_preview["messages"]) and len(sent) == 1
        second = run(next_preview)
        assert second["result"]["opinions"][0]["quotes"][0]["exact"] == "600元"
        assert run(ask("ai_preview", client="api", targets=args["targets"]))["status"] == "rejected"
        assert len(sent) == 3
        grant = ask("ai_preview", **args)
        ask("undo")
        ask("ai_start", True, **confirm(grant))
        assert all(r["invalid"] for r in ask("get")["reviews"])
        assert len(sent) == 3


def test_only_approved_fields_and_standard_backups(setup_board, tmp_path):
    import asyncio

    from paper_rag import backup, evidence_mcp, mcp_server, review_mcp
    from paper_rag.review_jobs import ReviewJobs
    from paper_rag.review_routes import project_export
    from paper_rag.task_tracker import TaskTracker

    ReviewJobs(setup_board[0].core.engine, setup_board[0].core, TaskTracker())
    board, _root = setup_board
    w = Work(board)
    w.add("甲")
    key = next(iter(w.data["docs"]))
    w.ask(
        "edit",
        doc=key,
        unit=0,
        field="text",
        start=3,
        stop=6,
        exact="江墨兰",
        choice="general",
        kind="person",
        general="MAPTESTONLY77",
    )
    w.approve(key)
    assert "MAPTESTONLY77" in w.ask("preview", doc=key, fmt="txt")["text"]
    dest = tmp_path / "archives"
    dest.mkdir()
    for light in (True, False):
        info = backup.create(board.cfg, dest, lambda *a: None, light=light)
        with ZipFile(dest / info["name"]) as z:
            assert not any("privacy" in n.lower() or b"MAPTESTONLY77" in z.read(n) for n in z.namelist())
    _, content = project_export(board.core.engine, board.core, "Alpha")
    with ZipFile(BytesIO(content)) as z:
        assert not any(b"MAPTESTONLY77" in z.read(n) for n in z.namelist())
    for make in (mcp_server.create_server, review_mcp.create_server, evidence_mcp.create_server):
        names = [x.name for x in asyncio.run(make().list_tools())]
        assert names and not any("privacy" in k or "vault" in k or "mapping" in k for k in names)


def test_homonym_guide_and_unreviewed_rediscovery(setup_board):
    board, _ = setup_board
    w = Work(board)
    w.add()
    a, b, c = w.data["docs"]
    key = w.mark(a, 3, 6)
    other = w.mark(c, 3, 6)
    assert w.ask("compare", left=key, right=other)["advice"] == "建议先分开"
    w.ask("sweep", automatic=True)
    assert not any(m["exact"] == "江墨兰" for m in w.data["docs"][b]["marks"])
    w.ask("sweep")
    candidate = next(m for m in w.data["docs"][b]["marks"] if m["exact"] == "江墨兰")
    assert candidate["choice"] == "pending" and not w.data["links"]
    with pytest.raises(InputProblem):
        w.ask("approve", doc=b, unit=0, stamp=w.data["docs"][b]["units"][0]["stamp"])
    w.ask("approve", doc=b, unit=0, stamp=w.data["docs"][b]["units"][0]["stamp"], omit=True)
    w.ask("approve", doc=b, unit=1, stamp=w.data["docs"][b]["units"][1]["stamp"])
    v = w.ask("preview", doc=b, fmt="txt")
    assert "卫生院" not in v["text"] and "普通的第二段" in v["text"]
    assert not w.data["docs"][a]["units"][0]["approved"]


def test_expiry_and_stale_cross_project(setup_board, monkeypatch):
    from types import SimpleNamespace

    from paper_rag.privacy import service

    board, root = setup_board
    w = Work(board)
    w.add("甲")
    doc = next(iter(w.data["docs"]))
    w.approve(doc)
    t = w.ask("preview", doc=doc, fmt="txt")
    now = service.time.monotonic()
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: now + 301))
    with pytest.raises(InputProblem):
        w.ask("export", doc=doc, fmt="txt", ticket=t["ticket"], confirmed=True)
    w.ask("lock")
    root.rename(root.with_name("former"))
    root.mkdir()
    (root / "甲.txt").write_bytes((root.parent / "former/甲.txt").read_bytes())
    with pytest.raises(InputProblem):
        board.handle("open", {"project": "Alpha"})


def test_cross_turn_offsets_and_collision(setup_board):
    board, root = setup_board
    (root / "甲.txt").write_text(
        "说话人 1 00:00:00\n原话已经有〔人物01〕。\n说话人 2 00:00:01\n下句🙂含全角ＡＢ。", encoding="utf8"
    )
    w = Work(board)
    w.add("甲")
    d = next(iter(w.data["docs"]))
    with pytest.raises(InputProblem):
        w.approve(d)
    w.mark(d, 5, 11, "other")
    w.approve(d)
    v = w.ask("preview", doc=d, fmt="txt")
    r = w.ask("locate", doc=d, start=0, stop=len(v["text"]), exact=v["text"], stamp=v["stamp"])
    assert {e["unit"] for e in r["ranges"]} == {0, 1}
    assert any(e["field"] == "speaker" and e["changed"] for e in r["ranges"])


def test_refuse_overlap_and_restore_older_decision(setup_board):
    board, _ = setup_board
    w = Work(board)
    w.add("甲")
    d = next(iter(w.data["docs"]))
    w.mark(d, 3, 6)
    with pytest.raises(InputProblem):
        w.mark(d, 4, 7)
    w.approve(d)
    w.ask("undo")
    assert not w.data["docs"][d]["complete"]
    assert not w.data["docs"][d]["units"][0]["approved"]


def test_receipts_fail_closed():
    import json

    from paper_rag.privacy.dispatch import parse

    rec = {"stage": "judge", "rows": {"R1": "普通句子"}, "occurrences": {}}
    for raw in [
        {"read": [], "opinions": []},
        {"read": ["R1"], "opinions": [], "lookup": "file"},
        {
            "read": ["R1"],
            "opinions": [
                {"reason": "段落", "choice": "risk", "quotes": [{"row": "R1", "exact": "普通", "nth": 2}]}
            ],
        },
    ]:
        with pytest.raises(InputProblem):
            parse(json.dumps(raw), rec)
    with pytest.raises(InputProblem):
        parse('{"read":[],"read":["R1"],"opinions":[]}', rec)
    with pytest.raises(InputProblem):
        parse('{"read":["S3"]}', {"stage": "select", "directory": {"S1": {}}})


def test_rename_reservation_and_purpose(setup_board):
    board, _ = setup_board
    w = Work(board)
    w.add("甲乙")
    a, b = w.data["docs"]
    left = w.mark(a, 3, 6)
    right = w.mark(b, B.index("江"), B.index("江") + 3)
    w.ask("rename", id=left, code="受访者07", confirmed=True)
    w.approve(a)
    preview = w.ask("preview", doc=a, fmt="txt", purpose="internal")
    assert "受访者07" in preview["text"]
    with pytest.raises(InputProblem):
        w.ask("export", doc=a, fmt="txt", purpose="share", ticket=preview["ticket"], confirmed=True)
    w.ask("undo")
    assert "受访者07" not in w.data["docs"][a]["units"][0]["copy"]
    assert not w.data["docs"][a]["complete"]
    with pytest.raises(InputProblem):
        w.ask("rename", id=right, code="受访者07", confirmed=True)


def test_stop_and_changed_source_mid_request(setup_board, monkeypatch):
    import asyncio
    import json

    from paper_rag.privacy.dispatch import Dispatcher
    from paper_rag.review_eval import transport
    from paper_rag.review_jobs import ReviewJobs
    from paper_rag.task_tracker import TaskTracker

    board, root = setup_board
    w = Work(board)
    w.add("甲")
    d = next(iter(w.data["docs"]))
    i = A.rindex("江墨兰")
    w.mark(d, 3, 6)
    w.mark(d, i, i + 3)
    w.approve(d)
    tracker = TaskTracker()
    dsp = Dispatcher(board, ReviewJobs(board.core.engine, board.core, tracker), tracker)
    monkeypatch.setattr(
        transport, "resolve", lambda jobs, client, model: transport.Client(client, model, "simulation")
    )

    async def run():
        for expected in ("stopped", "expired"):
            sent = asyncio.Event()
            deliver = asyncio.Event()

            async def fake(*args, sent=sent, deliver=deliver):
                sent.set()
                await deliver.wait()
                return '{"read":["R1"],"opinions":[]}', {"usage": None}

            monkeypatch.setattr(transport, "deliver", fake)
            message = {"client": "antigravity", "targets": [{"doc": d, "unit": 0}], "equal": True}
            preview = await dsp.handle("ai_preview", dict(w.ctx, **message))
            data = json.loads(preview["messages"][1]["content"])
            assert len(data["same_spelling_only"][0]) == 2 and "江墨兰" not in str(data)
            scope = {k: preview[k] for k in ("client", "model", "ticket", "signature")}
            start = await dsp.handle("ai_start", dict(w.ctx, **scope, confirmed=True))
            await asyncio.wait_for(sent.wait(), 1)
            job = dsp.active["task"]
            if expected == "stopped":
                await dsp.handle("stop", dict(w.ctx, id=start["id"]))
            else:
                (root / "甲.txt").write_text("新版本。", encoding="utf8")
                deliver.set()
            await job
            result = w.ask("get")["reviews"][-1]
            assert result["status"] == expected and "result" not in result
        await dsp.close()

    asyncio.run(run())


def test_read_only_mount_and_managed_rename(setup_board):
    from paper_rag.config import add_mounted_primary_project

    board, root = setup_board
    mount = board.root.parent / "mounted"
    mount.mkdir()
    path = mount / "独立.txt"
    path.write_text(A, encoding="utf8")
    add_mounted_primary_project(board.cfg.config_path, "Mounted", mount)
    w = Work(board, "Mounted")
    w.add("独")
    doc = next(iter(w.data["docs"]))
    w.mark(doc, 3, 6)
    assert path.read_text(encoding="utf8") == A and list(mount.iterdir()) == [path]
    w = Work(board)
    w.add("甲")
    did = next(iter(w.data["docs"]))
    root.rename(root.with_name("NewName"))
    board.core.store.rename_project_references("Alpha", "NewName")
    with pytest.raises(InputProblem):
        w.ask("get")
    reopened = Work(board, "NewName")
    assert did in reopened.data["docs"] and not reopened.data["docs"][did]["stale"]


def test_rescan_keeps_decisions_rechecks_changed_segments(setup_board):
    board, _ = setup_board
    w = Work(board)
    w.add("甲")
    doc = next(iter(w.data["docs"]))
    offset = A.rindex("江墨兰")
    original = w.mark(doc, offset, offset + 3)
    w.approve(doc)
    w.ask("rescan", doc=doc, confirmed=True)
    assert not w.data["docs"][doc]["complete"]
    w.ask("scan", doc=doc, offset=0)
    v = w.data["docs"][doc]
    assert any(m["id"] == original and m["choice"] == "mask" for m in v["marks"])
    assert v["units"][0]["pending"] == 1 and not v["units"][0]["approved"]
    assert v["units"][1]["approved"]


def test_p3_unconfirmed_number_is_not_a_cross_interview_name():
    from paper_rag.privacy import detect, identity

    state = identity.initial()
    text = "２０、19、09:28、小祝、7号艇长、007"
    values = ("２０", "19", "09:28", "小祝", "7号艇长", "007")
    seeds = []
    for word in values:
        a = text.index(word)
        hit = {"unit": 0, "field": "text", "exact": word, "start": a, "stop": a + len(word)}
        seeds.append(identity.mark(state, hit, "person"))
    other = "2019年领了1200元，09:28遇见小祝和7号艇长。他的代号是007。"
    for key, line, marks in [("first", text, seeds), ("second", other, [])]:
        state["docs"][key] = {
            "marks": marks,
            "units": [{"text": line}],
            "stale": False,
            "checked": {},
            "scan_done": True,
        }
    detect.sweep(state, include_checked=False)
    assert [x["exact"] for x in seeds[:6]] == list(values)
    found = state["docs"]["second"]["marks"]
    assert [x["exact"] for x in found] == ["小祝", "7号艇长"]
    assert all(x["choice"] == "pending" for x in found) and not state["links"]
    # Explicit searches for real numeric aliases are still allowed.
    detect.repeat(state, "first", {"id": seeds[5]["id"]})
    assert found[-1]["exact"] == "007"
