"""Private P3 acceptance. Only synthetic content, no access to a live library or an existing credential."""

from __future__ import annotations

import argparse
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import load_config
from paper_rag.feedback import InputProblem
from paper_rag.privacy import keys
from paper_rag.web_server import create_app
from tests.test_backup import restore, run
from tests.test_review_pipeline import _write_test_config, make_engine

PLACE = "验收渡口"
OTHER = "对岸样本"
NAMES = ["SYNFILENAME48.docx", "同名 一.txt", "同名 二.txt"]
PERSON = "周岚舟"
ALIAS = "岚舟姐"
PERSONAL = "TAGDEMO33"
MAIL = "fixture+case@example.invalid"
PRIVATE = "VAULTONLY77"
COPYCODE = "受访者R902"
HIDDEN = [
    "SYNFILENAME48",
    "HEADERDEMO8",
    "FOOTERDEMO8",
    "WRITERDEMO8",
    "SUBJECTDEMO8",
    "NOTESDEMO8",
    "OMITTHIS19",
    PERSON,
    ALIAS,
    PERSONAL,
    MAIL,
    "说话人 9",
]
TEXTS = [
    f"🙂我叫{PERSON}，同一栏又写了{PERSON}。编号{PERSONAL}，登记金额为４８元，并没有发放。",
    f"渡口的小名是{ALIAS}，电话请改用邮箱{MAIL}。",
    f"同名的{PERSON}是教师，和渡口那位不是同一个人。",
]
PASSWORD = "Synthetic.P3.test.only"
FORMATS = ("txt", "docx")


@contextmanager
def studio(cfg, base):
    engine = make_engine(cfg)
    try:
        app = create_app(
            engine=engine, privacy_root_override=base / "safe", downloads_dir_override=base / "deliver"
        )
        with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
            yield engine, client
    finally:
        engine.close()


def seed(cfg):
    for title in (PLACE, OTHER):
        d = cfg.primary_dir / title
        d.mkdir()
        for index, n in enumerate(NAMES):
            s = "说话人 9 00:00:05\n" + TEXTS[index] + "\n说话人 2 00:10:00\nOMITTHIS19"
            if n.endswith(".docx"):
                doc = Document()
                doc.core_properties.author = "WRITERDEMO8"
                doc.core_properties.subject = "SUBJECTDEMO8"
                doc.core_properties.comments = "NOTESDEMO8"
                doc.sections[0].header.paragraphs[0].text = "HEADERDEMO8"
                doc.sections[0].footer.paragraphs[0].text = "FOOTERDEMO8"
                for line in s.splitlines():
                    doc.add_paragraph(line)
                doc.save(d / n)
            else:
                (d / n).write_bytes(s.encode())


class Client:
    def __init__(self, cli, cfg, project=PLACE):
        self.cli = cli
        self.headers = {"X-PaperRAG-Library": backup.workspace(cfg)}
        self.scope = {"project": project}
        self.cat = self.ask("open")
        self.scope.update(self.cat["scope"])

    def post(self, action, **kw):
        return self.cli.post("/api/privacy/" + action, headers=self.headers, json={**self.scope, **kw})

    def ask(self, action, **kw):
        res = self.post(action, **kw)
        assert res.status_code == 200 and res.headers["cache-control"] == "no-store", (
            action,
            res.status_code,
            res.json().get("error"),
        )
        data = res.json()
        if "revision" in data:
            self.state = data
            self.scope.update(session=data["session"], revision=data["revision"])
        return data

    def denied(self, action, **kw):
        res = self.post(action, **kw)
        assert res.status_code in (403, 409) and PRIVATE not in res.text, (action, res.status_code)

    def start(self, device):
        self.ask(
            "unlock",
            mode="device" if device else "password",
            secret="" if device else PASSWORD,
            create=not self.cat["exists"],
        )

    def docs(self):
        return [next(k for k, v in self.state["docs"].items() if v["rel_path"] == n) for n in NAMES]

    def apply(self, d, s, kind="person", last=False, term=""):
        text = self.state["docs"][d]["units"][0]["text"]
        i = text.rindex(s) if last else text.index(s)
        self.ask(
            "edit",
            doc=d,
            field="text",
            unit=0,
            exact=s,
            start=i,
            stop=i + len(s),
            kind=kind,
            choice="general" if term else "mask",
            general=term,
        )
        return next(
            m["id"] for m in self.state["docs"][d]["marks"] if m["field"] == "text" and m["start"] == i
        )

    def approve(self, d):
        rows = self.state["docs"][d]["units"]
        assert len(rows) == 2
        for i, row in enumerate(rows):
            self.ask("approve", doc=d, unit=i, stamp=row["stamp"], omit=bool(i))


def verify_copy(dest, fmt, expected=None):
    data = dest.read_bytes()
    if fmt == "docx":
        with ZipFile(io.BytesIO(data)) as z:
            payload = b"\n".join(z.read(n) for n in z.namelist())
            assert not any(
                n.startswith(("word/media", "word/comments", "word/header", "word/footer", "word/embeddings"))
                for n in z.namelist()
            )
            assert b'TargetMode="External"' not in payload
        text = "\n".join(x.text for x in Document(io.BytesIO(data)).paragraphs)
    else:
        payload = data
        text = data.decode("utf8")
    for t in HIDDEN:
        assert (
            t not in dest.name
            and t.encode() not in payload
            and t.encode("utf-16le") not in payload
            and t not in text
        )
    if expected is not None:
        assert text == expected
    assert COPYCODE in text and "登记金额为４８元，并没有发放" in text
    return text


@contextmanager
def native():
    """Delete only a newly generated keychain item of this test. DPAPI never uses a shared key slot."""
    disposable = []
    real = keys._mac

    def command(action, account):
        assert len(account) == 97 and account[64] == "."
        return subprocess.run(
            [
                "/usr/bin/security",
                action + "-generic-password",
                "-s",
                "PaperRAG.InterviewPrivacy.v1",
                "-a",
                account,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=False,
        ).returncode

    def keep(account, create):
        if create:
            assert command("find", account) == 44
        result = real(account, create)
        if create:
            disposable.append(account)
        return result

    assert sys.platform in ("darwin", "win32")
    try:
        with patch.object(keys, "_mac", keep):
            yield
    finally:
        for account in disposable:
            assert command("delete", account) == 0 and command("find", account) == 44
            try:
                real(account, False)
            except InputProblem:
                pass
            else:
                raise AssertionError("removed test key remained usable")
        if sys.platform == "darwin":
            assert len(disposable) == 1
        print("PASS device credential cleanup", len(disposable))


def produce(home, exchange):
    exchange.mkdir(exist_ok=True, parents=True)
    cfg = _write_test_config(home)
    db = load_config(cfg)
    db.ensure_directories()
    seed(db)
    files = {p: p.read_bytes() for p in db.primary_dir.rglob("*") if p.is_file()}
    with native():
        with studio(cfg, home) as (engine, cli):
            assert not engine.sync_primary().errors
            c = Client(cli, db)
            c.start(True)
            c.ask("add", sources=c.cat["files"], scan=False)
            a, b, d = c.docs()
            assert [c.state["docs"][i]["units"][0]["text"] for i in (a, b, d)] == TEXTS
            last = c.apply(a, PERSON, last=True)
            assert c.state["docs"][a]["units"][0]["copy"].count(PERSON) == 1
            first = c.apply(a, PERSON)
            c.apply(a, PERSONAL, "id")
            alias = c.apply(b, ALIAS)
            c.apply(b, MAIL, "contact", term=PRIVATE)
            other = c.apply(d, PERSON)
            c.denied("preview", doc=a, fmt="txt")
            for x, y, t in [(first, last, "same"), (alias, other, "different"), (first, alias, "same")]:
                c.ask("link", left=x, right=y, choice=t, confirmed=True)
            c.denied("link", left=last, right=other, choice="same", confirmed=True)
            c.ask("rename", id=first, code=COPYCODE, confirmed=True)
            for i in (a, b, d):
                c.approve(i)
            assert (
                COPYCODE in c.state["docs"][b]["units"][0]["copy"]
                and COPYCODE not in c.state["docs"][d]["units"][0]["copy"]
            )
            alt = Client(cli, db, OTHER)
            alt.start(False)
            alt.denied("get", session=c.scope["session"])
            alt.denied("preview", doc=a, fmt="txt")
            assert not alt.state["docs"]
            c.ask("lock")
            c.denied("get")
            alt.ask("lock")
            alt.denied("unlock", create=False, mode="password", secret="Other password 324342")
        with studio(cfg, home) as (_, cli):
            c = Client(cli, db)
            assert c.cat["exists"]
            c.start(True)
            assert c.docs() == [a, b, d] and c.state["docs"][a]["complete"]
            assert all(v == p.read_bytes() for p, v in files.items())
            for f in (home / "safe").glob("*"):
                content = f.read_bytes()
                for s in [*HIDDEN, PRIVATE, PASSWORD, COPYCODE]:
                    assert s.encode() not in content
            for fmt in FORMATS:
                v = c.ask("preview", doc=a, fmt=fmt)
                start = v["text"].rindex(COPYCODE)
                hit = c.ask(
                    "locate", doc=a, start=start, stop=start + len(COPYCODE), exact=COPYCODE, stamp=v["stamp"]
                )["ranges"][0]
                assert hit["start"] == TEXTS[0].rindex(PERSON) and hit["exact"] == PERSON and hit["changed"]
                out = c.ask("export", doc=a, fmt=fmt, ticket=v["ticket"], confirmed=True)
                f = home / "deliver" / out["filename"]
                verify_copy(f, fmt, v["text"])
                shutil.copyfile(f, exchange / ("synthetic-copy." + fmt))
            for light in (False, True):
                meta = run(cli, "create", light=light)
                src = Path(meta["directory"]) / meta["name"]
                with ZipFile(src) as z:
                    for f in z.namelist():
                        raw = z.read(f)
                        assert (
                            PRIVATE.encode() not in raw
                            and COPYCODE.encode() not in raw
                            and b"privacy-v1" not in raw
                        )
                        assert not f.endswith((".db", ".key", ".prv"))
                shutil.copyfile(src, exchange / src.name)
            before = c.ask("preview", doc=a, fmt="txt")
            path = db.primary_dir / PLACE / NAMES[1]
            st = path.stat()
            path.write_bytes(path.read_bytes().replace("渡口".encode(), "村口".encode()))
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            c.denied("export", doc=a, fmt="txt", ticket=before["ticket"], confirmed=True)
            after = c.ask("get")
            assert after["docs"][b]["stale"] and after["docs"][a]["blocked"]
            assert all(i["invalid"] for i in after["deliveries"]) and after["docs"][d]["complete"]
            assert len(list((home / "deliver").iterdir())) == 2
            path.write_bytes(files[path])
            assert c.ask("get")["docs"][b]["stale"]
            c.ask("lock")
    if sys.platform == "win32":
        token = secrets.token_hex(24)
        key, wrapped = keys.unlock("device", token, "")
        assert key == keys.unlock("device", token, "", wrapped)[0]
        for s, blob in [(token + "z", wrapped), (token, bytes([wrapped[0] ^ 1]) + wrapped[1:])]:
            try:
                keys.unlock("device", s, "", blob)
            except InputProblem:
                pass
            else:
                raise AssertionError("binding or tamper check failed")
        print("PASS Windows current user, modified scope and tamper denied")
    assert all(v == p.read_bytes() for p, v in files.items())
    print(
        "PASS device reopen, duplicate names, alias, separation, immutable sources, targeted invalidation and artifact inspection"
    )


def consume(home, exchange):
    archives = {}
    for arc in exchange.glob("PaperRAG-*.zip"):
        with ZipFile(arc) as z:
            archives[json.loads(z.read("manifest.json"))["light"]] = arc
    assert set(archives) == {False, True}
    plain = verify_copy(exchange / "synthetic-copy.txt", "txt")
    verify_copy(exchange / "synthetic-copy.docx", "docx", plain)
    cfg = _write_test_config(home)
    base = backup.default_folder()
    base.mkdir()
    last = None
    for light in (False, True):
        arc = archives[light]
        shutil.copyfile(arc, base / arc.name)
        with studio(cfg, home) as (engine, cli):
            before = Client(cli, engine.config) if light else None
            result = restore(cli, {"name": arc.name}, mounts={})
            assert result["switched"]
            if before:
                before.denied("get")
        with studio(cfg, home) as (engine, cli):
            c = Client(cli, engine.config)
            assert not c.cat["exists"] and len(c.cat["files"]) == 3
            c.start(False)
            assert not c.state["docs"] and not c.state["events"] and not c.state["deliveries"]
            if last:
                c.denied("get", session=last)
            c.ask("add", sources=c.cat["files"], scan=False)
            assert [c.state["docs"][i]["units"][0]["text"] for i in c.docs()] == TEXTS
            last = c.scope["session"]
            c.ask("lock")
            assert not engine.sync_primary().errors
        print(
            "PASS migrated",
            "light" if light else "full",
            "fresh local identity, reselect original positions and read independent TXT/Word",
        )
    with studio(cfg, home) as (engine, cli):
        c = Client(cli, engine.config)
        c.start(False)
        assert len(c.docs()) == 3
        run(cli, "previous", confirmed=True)
        c.denied("get")
    print("PASS restart and switching back reject obsolete tickets")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("produce", "consume"))
    parser.add_argument("exchange", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="prv-") as tmp:
        home = Path(tmp).resolve()
        with patch.object(backup, "default_folder", lambda: home / "backups"):
            (produce if args.action == "produce" else consume)(home, args.exchange)
