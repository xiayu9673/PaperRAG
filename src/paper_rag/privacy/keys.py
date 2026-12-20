"""User-bound OS key storage. No keys on a command line or in a settings file."""

from __future__ import annotations

import ctypes as c
import secrets
import sys

from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from paper_rag.evidence_store import check
from paper_rag.feedback import InputProblem

LOCKED = "无法解锁本机身份映射。请检查原用户的钥匙串或系统凭据。原件未修改。"


def _mac(account, create):
    # Generic password in the user's local keychain, never a synchronizable item.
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
        check(v, LOCKED)
        owned.append(v)
        return v

    def string(v):
        return own(
            fn(cf, "CFStringCreateWithCString", ptr, ptr, c.c_char_p, c.c_uint32)(
                None, v.encode(), 0x08000100
            )
        )

    try:
        d = own(fn(cf, "CFDictionaryCreateMutable", ptr, ptr, c.c_long, ptr, ptr)(None, 0, None, None))

        def add(k, v):
            fn(cf, "CFDictionarySetValue", None, ptr, ptr, ptr)(d, const(k), v)

        add("kSecClass", const("kSecClassGenericPassword"))
        add("kSecAttrService", string("PaperRAG.InterviewPrivacy.v1"))
        add("kSecAttrAccount", string(account))
        add("kSecAttrSynchronizable", ptr.in_dll(cf, "kCFBooleanFalse"))
        if create:
            key = secrets.token_bytes(32)
            add(
                "kSecValueData",
                own(fn(cf, "CFDataCreate", ptr, ptr, c.c_char_p, c.c_long)(None, key, len(key))),
            )
            check(fn(sec, "SecItemAdd", c.c_int, ptr, ptr)(d, None) == 0, LOCKED)
            return key
        add("kSecReturnData", ptr.in_dll(cf, "kCFBooleanTrue"))
        result = ptr()
        check(fn(sec, "SecItemCopyMatching", c.c_int, ptr, c.POINTER(ptr))(d, c.byref(result)) == 0, LOCKED)
        own(result.value)
        check(fn(cf, "CFDataGetLength", c.c_long, ptr)(result) == 32, LOCKED)
        return c.string_at(fn(cf, "CFDataGetBytePtr", ptr, ptr)(result), 32)
    finally:
        for item in reversed(owned):
            fn(cf, "CFRelease", None, ptr)(item)


def _windows(data, entropy, create):
    class Blob(c.Structure):
        _fields_ = [("size", c.c_uint32), ("data", c.c_void_p)]

    def blob(raw):
        return Blob(len(raw), c.cast(c.create_string_buffer(raw), c.c_void_p))

    crypt = c.WinDLL("crypt32")
    fn = crypt.CryptProtectData if create else crypt.CryptUnprotectData
    p = c.POINTER(Blob)
    fn.argtypes = [p, c.c_void_p, p, c.c_void_p, c.c_void_p, c.c_uint32, p]
    fn.restype = c.c_int
    result = Blob()
    # UI forbidden, current user only. No CRYPTPROTECT_LOCAL_MACHINE.
    check(fn(c.byref(blob(data)), None, c.byref(blob(entropy)), None, None, 1, c.byref(result)), LOCKED)
    try:
        return c.string_at(result.data, result.size)
    finally:
        c.WinDLL("kernel32").LocalFree(c.c_void_p(result.data))


def unlock(mode, scope, secret, wrapped=None):
    create = wrapped is None
    if mode == "password":
        check(
            isinstance(secret, str) and 12 <= len(secret.strip()) <= 512, "请使用至少 12 个字符的独立口令。"
        )
        salt = secrets.token_bytes(16) if create else wrapped
        check(len(salt) == 16, LOCKED)
        return Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(secret.encode()), salt
    check(mode == "device" and not secret, LOCKED)
    if sys.platform == "darwin":
        account = secrets.token_bytes(16) if create else wrapped
        check(len(account) == 16, LOCKED)
        return _mac(scope + "." + account.hex(), create), account
    if sys.platform == "win32":
        if create:
            key = secrets.token_bytes(32)
            return key, _windows(key, scope.encode(), True)
        return _windows(wrapped, scope.encode(), False), wrapped
    raise InputProblem("此系统未提供本机密钥保护。新建时可选择独立口令。")
