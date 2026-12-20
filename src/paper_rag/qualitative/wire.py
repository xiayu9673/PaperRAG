"""Small, scoped helpers for local file transfers. No ambient path or model access."""

from __future__ import annotations

import base64
import binascii
import hashlib

from starlette.responses import Response

from paper_rag.evidence_store import check, string
from paper_rag.qualitative.refi import MAX_RAW


def upload(data, limit=MAX_RAW):
    value = data.get("payload")
    check(
        isinstance(value, str) and 0 < len(value) <= 4 * ((limit + 2) // 3),
        "文件为空或超过交换上限，请分批选择。",
    )
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        check(False, "文件未读完整，请重新选择。")
    check(0 < len(raw) <= limit)
    return raw, hashlib.sha256(raw).hexdigest()


def download(raw, filename, mime="application/octet-stream"):
    check(len(raw) <= MAX_RAW, "文件超过 24 MB，请减少材料后再试。")
    return Response(
        raw,
        media_type=mime,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def name_of(data):
    return string(data.get("name", ""), 100, required=True)
