"""User-bound local OS credential store for cloud transcription providers.

Persists ASR credentials outside the library directory, `config.toml`, SQLite
databases, and backup archives:
- macOS: local login Keychain (`Security.framework`, non-synchronizable).
- Windows: current-user DPAPI encrypted blob under `%LOCALAPPDATA%\\PaperRAG\\credentials`.
- Other Unix: `0600` file under `${XDG_CONFIG_HOME:-~/.config}/paper-rag/credentials`.

Never logs secret values and degrades gracefully to memory-only if the OS store
is locked or unavailable.
"""
from __future__ import annotations

import ctypes as c
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import tempfile

logger = logging.getLogger("paper_rag.transcription")

SERVICE_NAME = "PaperRAG.TranscriptionCredentials.v1"
KEYCHAIN_LABEL = "PaperRAG 语音转录凭据"
_ERR_SEC_SUCCESS = 0
_ERR_SEC_ITEM_NOT_FOUND = -25300


def scope_for_config(config_path: str | Path | None) -> str:
    raw = ""
    if config_path:
        try:
            raw = str(Path(config_path).resolve())
        except OSError:
            raw = str(config_path)
    if not raw:
        raw = "default"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"lib-{digest}"


class CredentialStore:
    label = "本次后台内存"
    persistent = False

    def load(self, scope: str) -> dict:
        return {}

    def save(self, scope: str, payload: dict) -> bool:
        return False

    def delete(self, scope: str) -> bool:
        return True


class MemoryOnlyStore(CredentialStore):
    label = "本次后台内存"
    persistent = False


class DictCredentialStore(CredentialStore):
    """In-memory persistent double for deterministic unit testing."""

    label = "本机安全凭据"
    persistent = True

    def __init__(self) -> None:
        self._data: dict[str, dict] = {}

    def load(self, scope: str) -> dict:
        raw = self._data.get(scope)
        return json.loads(json.dumps(raw)) if isinstance(raw, dict) else {}

    def save(self, scope: str, payload: dict) -> bool:
        self._data[scope] = json.loads(json.dumps(payload))
        return True

    def delete(self, scope: str) -> bool:
        self._data.pop(scope, None)
        return True


class MacKeychainStore(CredentialStore):
    label = "本机钥匙串"
    persistent = True

    def __init__(self, service_name: str = SERVICE_NAME) -> None:
        self.service_name = service_name

    def _run(self, op: str, scope: str, raw: bytes | None = None):
        cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        sec = c.CDLL("/System/Library/Frameworks/Security.framework/Security")
        ptr = c.c_void_p

        def fn(lib, name, ret, *args):
            f = getattr(lib, name)
            f.argtypes = args
            f.restype = ret
            return f

        def const(name):
            return ptr.in_dll(sec, name)

        owned = []

        def own(v):
            if not v:
                raise OSError("CoreFoundation allocation failed")
            owned.append(v)
            return v

        def cf_str(v: str):
            return own(
                fn(cf, "CFStringCreateWithCString", ptr, ptr, c.c_char_p, c.c_uint32)(
                    None, v.encode("utf-8"), 0x08000100
                )
            )

        def cf_data(b: bytes):
            return own(fn(cf, "CFDataCreate", ptr, ptr, c.c_char_p, c.c_long)(None, b, len(b)))

        def cf_dict(pairs):
            d = own(fn(cf, "CFDictionaryCreateMutable", ptr, ptr, c.c_long, ptr, ptr)(None, 0, None, None))
            set_val = fn(cf, "CFDictionarySetValue", None, ptr, ptr, ptr)
            for k, v in pairs:
                set_val(d, k, v)
            return d

        try:
            base = [
                (const("kSecClass"), const("kSecClassGenericPassword")),
                (const("kSecAttrService"), cf_str(self.service_name)),
                (const("kSecAttrAccount"), cf_str(scope)),
                (const("kSecAttrSynchronizable"), ptr.in_dll(cf, "kCFBooleanFalse")),
            ]
            if op == "load":
                query = cf_dict(base + [(const("kSecReturnData"), ptr.in_dll(cf, "kCFBooleanTrue"))])
                result = ptr()
                status = fn(sec, "SecItemCopyMatching", c.c_int, ptr, c.POINTER(ptr))(query, c.byref(result))
                if status == _ERR_SEC_ITEM_NOT_FOUND:
                    return b""
                if status != _ERR_SEC_SUCCESS:
                    logger.warning("macOS keychain load failed: status=%d", status)
                    return b""
                own(result.value)
                length = fn(cf, "CFDataGetLength", c.c_long, ptr)(result)
                if length <= 0:
                    return b""
                buf = fn(cf, "CFDataGetBytePtr", ptr, ptr)(result)
                return c.string_at(buf, length)
            if op == "save":
                assert raw is not None
                query = cf_dict(base)
                update = cf_dict([(const("kSecValueData"), cf_data(raw))])
                status = fn(sec, "SecItemUpdate", c.c_int, ptr, ptr)(query, update)
                if status == _ERR_SEC_ITEM_NOT_FOUND:
                    add_dict = cf_dict(
                        base + [
                            (const("kSecAttrLabel"), cf_str(KEYCHAIN_LABEL)),
                            (const("kSecValueData"), cf_data(raw)),
                        ]
                    )
                    status = fn(sec, "SecItemAdd", c.c_int, ptr, ptr)(add_dict, None)
                if status != _ERR_SEC_SUCCESS:
                    logger.warning("macOS keychain save failed: status=%d", status)
                    return False
                return True
            if op == "delete":
                query = cf_dict(base)
                status = fn(sec, "SecItemDelete", c.c_int, ptr)(query)
                if status not in (_ERR_SEC_SUCCESS, _ERR_SEC_ITEM_NOT_FOUND):
                    logger.warning("macOS keychain delete failed: status=%d", status)
                    return False
                return True
            return None
        finally:
            release = fn(cf, "CFRelease", None, ptr)
            for item in reversed(owned):
                release(item)

    def load(self, scope: str) -> dict:
        try:
            raw = self._run("load", scope)
            if not raw:
                return {}
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except Exception as exc:
            logger.warning("macOS keychain load error: %s", type(exc).__name__)
            return {}

    def save(self, scope: str, payload: dict) -> bool:
        try:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            return bool(self._run("save", scope, raw))
        except Exception as exc:
            logger.warning("macOS keychain save error: %s", type(exc).__name__)
            return False

    def delete(self, scope: str) -> bool:
        try:
            return bool(self._run("delete", scope))
        except Exception as exc:
            logger.warning("macOS keychain delete error: %s", type(exc).__name__)
            return False


class WindowsDpapiStore(CredentialStore):
    label = "Windows 本机安全凭据"
    persistent = True

    def __init__(self, base_dir: Path | None = None) -> None:
        if base_dir is None:
            local = os.environ.get("LOCALAPPDATA", "").strip()
            root = Path(local) if local else (Path.home() / "AppData" / "Local")
            base_dir = root / "PaperRAG" / "credentials"
        self.base_dir = base_dir

    def _path(self, scope: str) -> Path:
        return self.base_dir / f"asr_{scope}.dpapi"

    @staticmethod
    def _dpapi(data: bytes, entropy: bytes, protect: bool) -> bytes:
        class Blob(c.Structure):
            _fields_ = [("size", c.c_uint32), ("data", c.c_void_p)]

        def mk_blob(raw: bytes):
            buf = c.create_string_buffer(raw)
            return Blob(len(raw), c.cast(buf, c.c_void_p)), buf

        crypt = c.WinDLL("crypt32")
        fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
        p = c.POINTER(Blob)
        fn.argtypes = [p, c.c_void_p, p, c.c_void_p, c.c_void_p, c.c_uint32, p]
        fn.restype = c.c_int
        in_blob, _b1 = mk_blob(data)
        ent_blob, _b2 = mk_blob(entropy)
        out_blob = Blob()
        # CRYPTPROTECT_UI_FORBIDDEN = 1, current user only.
        if not fn(c.byref(in_blob), None, c.byref(ent_blob), None, None, 1, c.byref(out_blob)):
            raise OSError("DPAPI call failed")
        try:
            return c.string_at(out_blob.data, out_blob.size)
        finally:
            c.WinDLL("kernel32").LocalFree(c.c_void_p(out_blob.data))

    def load(self, scope: str) -> dict:
        path = self._path(scope)
        if not path.is_file():
            return {}
        try:
            cipher = path.read_bytes()
            entropy = f"{SERVICE_NAME}:{scope}".encode("utf-8")
            plain = self._dpapi(cipher, entropy, protect=False)
            parsed = json.loads(plain.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except Exception as exc:
            logger.warning("Windows DPAPI load error: %s", type(exc).__name__)
            return {}

    def save(self, scope: str, payload: dict) -> bool:
        try:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            entropy = f"{SERVICE_NAME}:{scope}".encode("utf-8")
            cipher = self._dpapi(plain, entropy, protect=True)
            target = self._path(scope)
            fd, tmp = tempfile.mkstemp(prefix=".asr_", suffix=".tmp", dir=str(self.base_dir))
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(cipher)
                os.replace(tmp, target)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return True
        except Exception as exc:
            logger.warning("Windows DPAPI save error: %s", type(exc).__name__)
            return False

    def delete(self, scope: str) -> bool:
        try:
            self._path(scope).unlink(missing_ok=True)
            return True
        except Exception as exc:
            logger.warning("Windows DPAPI delete error: %s", type(exc).__name__)
            return False


class UnixFileStore(CredentialStore):
    label = "本机私有凭据"
    persistent = True

    def __init__(self, base_dir: Path | None = None) -> None:
        if base_dir is None:
            xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
            root = Path(xdg) if xdg else (Path.home() / ".config")
            base_dir = root / "paper-rag" / "credentials"
        self.base_dir = base_dir

    def _path(self, scope: str) -> Path:
        return self.base_dir / f"asr_{scope}.json"

    def load(self, scope: str) -> dict:
        path = self._path(scope)
        if not path.is_file():
            return {}
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except Exception as exc:
            logger.warning("Local credential file load error: %s", type(exc).__name__)
            return {}

    def save(self, scope: str, payload: dict) -> bool:
        try:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.base_dir, 0o700)
            except OSError:
                pass
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            target = self._path(scope)
            fd, tmp = tempfile.mkstemp(prefix=".asr_", suffix=".tmp", dir=str(self.base_dir))
            try:
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                os.replace(tmp, target)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return True
        except Exception as exc:
            logger.warning("Local credential file save error: %s", type(exc).__name__)
            return False

    def delete(self, scope: str) -> bool:
        try:
            self._path(scope).unlink(missing_ok=True)
            return True
        except Exception as exc:
            logger.warning("Local credential file delete error: %s", type(exc).__name__)
            return False


def default_store() -> CredentialStore:
    mode = os.environ.get("PAPER_RAG_ASR_CRED_STORE", "").strip().lower()
    if mode == "memory" or (mode == "" and os.environ.get("PYTEST_CURRENT_TEST")):
        return MemoryOnlyStore()
    if sys.platform == "darwin":
        return MacKeychainStore()
    if sys.platform == "win32":
        return WindowsDpapiStore()
    return UnixFileStore()
