"""Project transactions for the interview privacy workbench."""

from __future__ import annotations

import secrets
import sys
import threading
import time

from paper_rag.evidence_store import check, fingerprint
from paper_rag.platform_utils import get_downloads_dir, reveal_in_file_manager

from . import identity, render, scope
from .vault import CHANGED, Vault, default_root, separate

SESSION = "身份映射已锁定。请重新打开工作台，已保存的决定会保留。"
EXPIRY = 900
TICKET = "本次预览已变化、过期或使用过，请重新预览。"


class Board:
    def __init__(self, core, *, root=None, downloads=None, picker=None):
        self.core = core
        self.root = root or default_root()
        self.downloads = downloads or (get_downloads_dir() / "PaperRAG-脱敏副本")
        self.lock = threading.RLock()
        self.models = None
        self.picker = picker
        self.sessions = {}
        self.expiry_timer = None
        self.tickets = {}

    @property
    def cfg(self):
        return self.core.engine.config

    def close(self):
        with self.lock:
            self.models = None
            if self.expiry_timer:
                self.expiry_timer.cancel()
                self.expiry_timer = None
            self.sessions.clear()
            self.tickets.clear()

    def purge(self):
        now = time.monotonic()
        self.sessions = {k: v for k, v in self.sessions.items() if v[0] > now}
        self.tickets = {k: v for k, v in self.tickets.items() if v[0] > now and v[1] in self.sessions}

        if not self.sessions:
            self.models = None

    def _expire(self):
        with self.lock:
            self.expiry_timer = None
            self.purge()
            self._schedule()

    def _schedule(self):
        # Do not retain an abandoned session indefinitely when no further requests arrive.
        if self.sessions and self.expiry_timer is None:
            self.expiry_timer = threading.Timer(30, self._expire)
            self.expiry_timer.daemon = True
            self.expiry_timer.start()

    def grant(self, b, purpose, payload):
        token = secrets.token_urlsafe(28)
        self.tickets[token] = (time.monotonic() + 300, b["session"], purpose, payload)
        return token

    def consume(self, b, purpose):
        item = self.tickets.pop(b.get("ticket"), None)
        check(
            b.get("confirmed") is True
            and item
            and item[0] > time.monotonic()
            and item[1] == b["session"]
            and item[2] == purpose,
            TICKET,
        )
        return item[3]

    def handle(self, action, b):
        with self.lock, self.core.store._lock:
            self.purge()
            return self._handle(action, b)

    def _handle(self, action, b):
        project = b.get("project")
        if action == "open":
            with self.core.db:
                ctx, keyid = scope.context(self.core, b, True)
            mode = Vault(self.root, keyid, self.cfg).mode()
            return {
                "scope": ctx,
                "files": scope.catalog(self.core, project),
                "mode": mode,
                "exists": bool(mode),
                "device": sys.platform in ("darwin", "win32"),
                "model_files": (self.cfg.model_cache_dir / "privacy-v1").is_dir(),
                "mounted": project in self.cfg.mounted_primary_projects,
            }
        ctx, keyid = scope.context(self.core, b)
        vault = Vault(self.root, keyid, self.cfg)
        session = b.get("session")
        if action == "unlock":
            mode = b.get("mode")
            exists = vault.mode() is not None
            check(b.get("create") is (not exists), CHANGED)
            secret = b.get("secret", "")
            key = vault.key(mode, secret) if exists else vault.create(mode, secret, identity.initial())
            session = secrets.token_urlsafe(32)
        else:
            auth = self.sessions.get(session)
            check(auth and auth[1:3] == (keyid, ctx), SESSION)
            if action == "lock":
                self.sessions.pop(session)
                self.models = None
                self.purge()
                return {"locked": True}
            key = auth[3]
        rev, state = vault.read(key)
        self.sessions[session] = (time.monotonic() + EXPIRY, keyid, ctx, key)
        self._schedule()
        invalid = False
        for d in state["docs"].values():
            if not d.get("stale") and scope.changed(self.core, project, d):
                d["stale"] = True
                invalid = True
        if invalid:
            rev = vault.save(key, rev, state)
        if action not in ("unlock", "get"):
            check(type(b.get("revision")) is int and b["revision"] == rev, CHANGED)
        did = b.get("doc")
        doc = state["docs"].get(did)
        if action in ("edit", "approve", "preview", "locate", "export", "scan", "rescan", "repeat"):
            check(doc and not doc.get("stale"), scope.STALE)
        changed = False
        if action == "install":
            from . import detect

            check(self.picker and b.get("confirmed") is True)
            chosen = self.picker(prompt="选择已获得的本机识别模型文件夹（含 p 和 x）", initial_dir="")
            if not chosen:
                return {"installed": False}
            self.models = None
            return detect.install(self.cfg, chosen)
        if action == "add":
            self.add(state, project, b)
            changed = True
        elif action == "ai_preview":
            from .dispatch import prepare

            return prepare(self, self.jobs, state, b)
        elif action == "_submit":
            from .dispatch import commit

            client, packet, rec = commit(self, self.jobs, state, b)
            vault.save(key, rev, state)
            return client, packet, rec, vault, key
        elif action == "edit":
            check(doc["scan_done"], "请先完成本稿扫描。")
            identity.change(state, did, b)
            changed = True
        elif action == "rename":
            identity.rename(state, b)
            changed = True
        elif action == "compare":
            return identity.compare(state, b.get("left"), b.get("right"))
        elif action == "sweep":
            from . import detect

            detect.sweep(state, include_checked=b.get("automatic") is not True)
            changed = True
        elif action == "link":
            identity.decision(state, b)
            changed = True
        elif action == "undo":
            identity.undo(state, b)
            changed = True
        elif action == "rescan":
            check(doc and not doc.get("stale") and doc["scan_done"] and b.get("confirmed") is True)
            doc.update(scan_done=False, progress=0, profile="补扫中", searched=False, partial_models=False)
            self.models = None
            changed = True
        elif action in ("scan", "repeat"):
            from . import detect

            if action == "scan":
                if b.get("rules_only") is True:
                    self.models = {}
                    doc["engines"] = []
                    doc["partial_models"] = bool(doc["progress"])
                if self.models is None:
                    self.models = detect.models(self.cfg)
                detect.scan(self.cfg, state, did, b, self.models)
                if doc["scan_done"] and all(d["scan_done"] or d["stale"] for d in state["docs"].values()):
                    self.models = None
            else:
                detect.repeat(state, did, b)
            changed = True
        elif action == "approve":
            item = render.views(state)[did]
            check(not item["blocked"] and doc["scan_done"], "请先完成扫描，或核对已失效的关联。")
            i = b.get("unit")
            check(type(i) is int and 0 <= i < len(item["units"]))
            row = item["units"][i]
            check(b.get("stamp") == row["stamp"], CHANGED)
            if b.get("clear") is True:
                doc["checked"].pop(str(i), None)
            else:
                omit = b.get("omit") is True
                check(omit or not row["pending"], render.INCOMPLETE)
                check(omit or not row["collision"], "原文含有与系统代号相同的标记，请手动替换或跳过此段。")
                doc["checked"][str(i)] = {"stamp": row["stamp"], "omit": omit, "id": identity.uid()}
            changed = True
        elif action == "locate":
            return render.locate(render.views(state)[did], b)
        elif action in ("preview", "export"):
            view = render.views(state)[did]
            fmt = b.get("fmt")
            check(fmt in ("txt", "docx") and b.get("path") is None)
            text, _ = render.assemble(view)
            purpose = b.get("purpose", "internal")
            check(purpose in ("internal", "share", "review"))
            signature = fingerprint([did, view["stamp"], text, fmt, purpose, str(self.downloads)])
            if action == "preview":
                separate(self.downloads, self.cfg)
                return {
                    "ticket": self.grant(b, "copy", signature),
                    "stamp": view["stamp"],
                    "text": text,
                    "folder": str(self.downloads),
                }
            check(self.consume(b, "copy") == signature, TICKET)

            def verify():
                check(scope.context(self.core, b)[1] == keyid and vault.read(key)[0] == rev, CHANGED)
                for d in state["docs"].values():
                    check(d.get("stale") or not scope.changed(self.core, project, d), scope.STALE)

            filename = render.save_copy(self.downloads, self.cfg, text, fmt, verify)
            state["deliveries"].append(
                {
                    "doc": did,
                    "stamp": view["stamp"],
                    "purpose": purpose,
                    "filename": filename,
                    "at": identity.now(),
                }
            )
            try:
                rev = vault.save(key, rev, state)
            except Exception:
                (self.downloads / filename).unlink(missing_ok=True)
                raise
            return dict(self.result(state, rev, session), filename=filename, folder=str(self.downloads))
        elif action == "reveal":
            filename = b.get("filename")
            check(any(r["filename"] == filename for r in state["deliveries"]))
            folder = separate(self.downloads, self.cfg)
            from paper_rag.platform_utils import check_unlinked

            reveal_in_file_manager(check_unlinked(folder / filename, folder))
            return {"opened": True}
        elif action not in ("get", "unlock"):
            check(False, "未识别的脱敏操作。")
        if changed:
            # A reverted decision must not silently resurrect an earlier authorization.
            for k, v in render.views(state).items():
                if not v["stale"]:
                    state["docs"][k]["checked"] = {
                        i: c for i, c in v["checked"].items() if v["units"][int(i)]["approved"]
                    }
            rev = vault.save(key, rev, state)
        return self.result(state, rev, session)

    def comparison_views(self, body, session):
        """Explicit local unlock only. Never include session, mappings or proof values in a client request."""
        with self.lock, self.core.store._lock:
            result = self.handle("get", dict(body, session=session))
            _, keyid = scope.context(self.core, body)
            docs = [v for v in result["docs"].values() if v["complete"]]
            Vault(self.root, keyid, self.cfg).register(result["revision"], [v["stamp"] for v in docs])
            return docs

    def valid_stamps(self, body):
        # Caller already owns Studio lock. Never wait on Board.lock in the reverse order.
        _, keyid = scope.context(self.core, body)
        return Vault(self.root, keyid, self.cfg).valid_stamps()

    def result(self, state, rev, session):
        docs = render.views(state)

        def status(r):
            return dict(
                r,
                invalid=any(
                    not docs[k]["complete"] or docs[k]["stamp"] != stamp
                    for k, stamp in r["dependencies"].items()
                ),
            )

        return {
            "revision": rev,
            "session": session,
            "docs": docs,
            "events": state["events"],
            "links": state["links"],
            "deliveries": [
                dict(r, invalid=not docs[r["doc"]]["complete"] or docs[r["doc"]]["stamp"] != r["stamp"])
                for r in state["deliveries"]
            ],
            "reviews": [status(r) for r in state["reviews"]],
        }

    def add(self, state, project, b):
        sources = b.get("sources")
        check(isinstance(sources, list) and sources, "请选择至少一篇访谈。")
        live = {f["rel_path"] for f in scope.catalog(self.core, project)}
        unique = set()
        for item in sources:
            check(isinstance(item, dict) and item.get("rel_path") in live, scope.STALE)
            d = scope.freeze(self.core, project, item)
            ident = (d["rel_path"], d["edition"])
            check(ident not in unique, "同一版本只需选一次。")
            unique.add(ident)
            if any(
                not x.get("stale") and x["rel_path"] == d["rel_path"] and d["rev"] == x["rev"]
                for x in state["docs"].values()
            ):
                continue
            scan = b.get("scan", True) is True
            d.update(
                stale=False,
                checked={},
                marks=[],
                scan_done=not scan,
                progress=0,
                profile="待扫描" if scan else "手动检查",
            )
            for i, u in enumerate(d["units"]):
                if u["speaker"].strip():
                    pos = {
                        "unit": i,
                        "field": "speaker",
                        "start": 0,
                        "stop": len(u["speaker"]),
                        "exact": u["speaker"],
                    }
                    d["marks"].append(identity.mark(state, pos, "person", "mask", why="独立保护发言标签"))
            state["docs"][identity.uid()] = d

    def finish(self, active, vault, key, status, result, meta):
        with self.lock, self.core.store._lock:
            rev, state = vault.read(key)
            r = next(x for x in state["reviews"] if x["id"] == active["id"] and x["status"] == "submitted")
            if active["stop"]:
                status = "stopped"
            if status == "verified":
                ctx = active["scope"]
                docs = render.views(state)
                if scope.context(self.core, ctx)[1] != vault.scope or any(
                    not docs[d]["complete"]
                    or docs[d]["stamp"] != stamp
                    or scope.changed(self.core, ctx["project"], state["docs"][d])
                    for d, stamp in r["dependencies"].items()
                ):
                    status = "expired"
                else:
                    r["result"] = result
            if meta:
                usage = meta.get("usage")
                if isinstance(usage, dict):
                    r["usage"] = {
                        k: v
                        for k, v in usage.items()
                        if type(v) is int
                        and k
                        in (
                            "input_tokens",
                            "output_tokens",
                            "total_tokens",
                            "input",
                            "output",
                            "total",
                            "cached",
                            "cache_tokens",
                        )
                    }
                if meta.get("reported") == r["model"]:
                    r["reported"] = True
            r.update(status=status, finished=identity.now())
            vault.save(key, rev, state)
            return status
