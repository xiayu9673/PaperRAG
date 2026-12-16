"""One-use Studio pairing codes and revocable, extension-bound Clipper credentials."""

from __future__ import annotations

import hashlib
import hmac
import math
import os
import secrets
import threading
import time

from paper_rag.studio_db import StudioStore

CODE_TTL_SECONDS = 300
MAX_ATTEMPTS = 5


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class ClipperPairing:
    def __init__(self, store: StudioStore):
        self.store = store
        self._lock = threading.RLock()
        self._code = ""
        self._challenge = ""
        self._expires = 0.0
        self._attempts = 0

    @staticmethod
    def manual_token() -> str:
        # A deployment-provided secret takes precedence over UI pairing.
        return os.environ.get("PAPER_RAG_CLIPPER_TOKEN", "").strip()

    def authorized(self, origin: str, token: str) -> bool:
        if not token:
            return False
        manual = self.manual_token()
        if manual:
            return hmac.compare_digest(_digest(token), _digest(manual))
        return bool(origin) and self.store.is_paired_clipper(origin, _digest(token))

    def _clear(self) -> None:
        self._code = self._challenge = ""
        self._expires = self._attempts = 0

    def _remaining(self) -> int:
        remaining = math.ceil(self._expires - time.monotonic())
        if remaining <= 0 or self.manual_token():
            self._clear()
            return 0
        return remaining

    def status(self) -> dict:
        with self._lock:
            remaining = self._remaining()
            return {
                "manual": bool(self.manual_token()),
                "devices": self.store.list_clippers(),
                "remaining": remaining,
                "challenge": self._challenge,
            }

    def issue(self) -> dict:
        with self._lock:
            if self.manual_token():
                raise ValueError("当前使用管理员口令，无法生成配对码。")
            self._code = f"{secrets.randbelow(100_000_000):08d}"
            self._challenge = secrets.token_hex(12)
            self._expires = time.monotonic() + CODE_TTL_SECONDS
            self._attempts = MAX_ATTEMPTS
            return {**self.status(), "code": self._code}

    def cancel(self, challenge: str) -> None:
        with self._lock:
            if self._challenge == challenge:
                self._clear()

    def exchange(self, code: str, origin: str, user_agent: str) -> dict | None:
        # One lock spans verification and redemption, including concurrent requests.
        with self._lock:
            if not self._remaining():
                return None
            if not code.isascii() or not hmac.compare_digest(code, self._code):
                self._attempts -= 1
                if self._attempts <= 0:
                    self._clear()
                return None
            self._clear()
            browser = "Edge" if "Edg/" in user_agent else "Chrome"
            if origin.startswith("moz-extension://"):
                browser = "Firefox"
            device_id = secrets.token_hex(8)
            token = secrets.token_urlsafe(32)
            self.store.register_clipper(device_id, origin, browser, _digest(token))
            return {"id": device_id, "token": token}
