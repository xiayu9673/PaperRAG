"""On-demand SoMark OXR document parser for scanned / complex-layout PDFs.

Design principles:
- Strictly opt-in (NEVER auto-uploads any PDF in the background).
- Automatically splits long PDFs (e.g. village gazetteers / 村志) into safe
  page batches (`batch_pages`, default 20) to avoid free-tier queue timeouts.
- Preserves original / printed page-range provenance headers in the derived
  `.oxr.md` file while keeping the original scanned PDF permanently read-only.
"""

from __future__ import annotations

import html
from html.parser import HTMLParser
import os
import re
import ssl
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import certifi
import httpx
import pymupdf

from paper_rag.config import OxrConfig, mask_api_key

DEFAULT_MAX_BATCH_BYTES = 8 * 1024 * 1024  # 8 MB, safely under SoMark ~10 MB Nginx cap
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


class OxrPayloadTooLargeError(RuntimeError):
    """Raised when a single OXR upload batch exceeds the server payload limit (HTTP 413)."""


@dataclass
class OxrParseResult:
    source_pdf: Path
    output_md: Path
    total_pages: int
    batches: int
    endpoint: str
    char_count: int
    recognized_batches: int = 0


def _build_httpx_verify() -> Any:
    """Guard against stale SSL_CERT_FILE / REQUESTS_CA_BUNDLE pointing to deleted temp files."""
    for env_key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        raw = os.environ.get(env_key, "").strip()
        if raw and not Path(raw).is_file():
            return ssl.create_default_context(cafile=certifi.where())
    return True


def _extract_markdown_from_payload(payload: Any) -> str:
    """Defensively extract Markdown text from SoMark OXR JSON response shapes."""
    if isinstance(payload, str):
        return payload.strip()
    if not isinstance(payload, dict):
        return ""

    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else None
    data_result = (
        data_obj.get("result")
        if (data_obj and isinstance(data_obj.get("result"), dict))
        else None
    )
    data_result_outputs = (
        data_result.get("outputs")
        if (data_result and isinstance(data_result.get("outputs"), dict))
        else None
    )
    data_outputs = (
        data_obj.get("outputs")
        if (data_obj and isinstance(data_obj.get("outputs"), dict))
        else None
    )
    top_result = payload.get("result") if isinstance(payload.get("result"), dict) else None
    top_result_outputs = (
        top_result.get("outputs")
        if (top_result and isinstance(top_result.get("outputs"), dict))
        else None
    )
    top_outputs = payload.get("outputs") if isinstance(payload.get("outputs"), dict) else None

    candidates = [
        # Real SoMark OXR sync API shape: data.result.outputs.markdown
        data_result_outputs.get("markdown") if data_result_outputs else None,
        data_result.get("markdown") if data_result else None,
        data_outputs.get("markdown") if data_outputs else None,
        data_obj.get("markdown") if data_obj else None,
        top_outputs.get("markdown") if top_outputs else None,
        top_result_outputs.get("markdown") if top_result_outputs else None,
        top_result.get("markdown") if top_result else None,
        payload.get("markdown"),
        payload.get("content"),
    ]
    for cand in candidates:
        if isinstance(cand, str) and cand.strip():
            return cand.strip()
        if isinstance(cand, list):
            parts = [str(x).strip() for x in cand if str(x).strip()]
            if parts:
                return "\n\n".join(parts)
    return ""


def _reject_control_chars(value: str, label: str) -> str:
    """Reject CR/LF and other ASCII control characters to prevent header/request injection."""
    if _CTRL_CHAR_RE.search(value or ""):
        raise ValueError(f"{label} 不能包含换行或控制字符。")
    return (value or "").strip()


def _redact_secret(text: str, secret: str) -> str:
    """Mask any occurrence of `secret` inside an error message."""
    out = str(text or "")
    raw = secret or ""
    key = raw.strip()
    if key and len(key) >= 4:
        masked = mask_api_key(key)
        out = out.replace(key, masked)
        if raw != key:
            out = out.replace(raw, masked)
    return out


def _normalize_http_base_url(base_url: str, *, label: str = "API Base URL") -> str:
    """Strictly validate an http/https URL using urlparse (allows localhost/LAN)."""
    cleaned = _reject_control_chars(base_url, label).rstrip("/")
    if not cleaned:
        raise ValueError(f"{label} 不能为空。")

    if "://" in cleaned:
        parsed = urlparse(cleaned)
    elif cleaned.startswith("[") or re.match(r"^[A-Za-z0-9.\-]+:\d+(?:/|$)", cleaned):
        parsed = urlparse(f"https://{cleaned}")
    elif re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", cleaned):
        parsed = urlparse(cleaned)
    else:
        parsed = urlparse(f"https://{cleaned}")

    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"{label} 仅支持 http:// 或 https:// 协议。")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError(f"{label} 格式无效，缺少有效主机名。")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"{label} 端口号格式无效。") from exc

    return (
        parsed._replace(scheme=scheme, params="", query="", fragment="")
        .geturl()
        .rstrip("/")
    )


def _build_oxr_endpoint(base_url: str) -> str:
    """Build a deduplicated SoMark OXR `/api/v1/parse/sync` endpoint URL."""
    normalized = _normalize_http_base_url(base_url, label="OXR Base URL")
    lower = normalized.lower()
    if lower.endswith("/api/v1/parse/sync"):
        return normalized
    if lower.endswith("/api/v1"):
        return f"{normalized}/parse/sync"
    return f"{normalized}/api/v1/parse/sync"


OXR_MAX_5XX_RETRIES = 2
OXR_RETRY_BASE_DELAY = 0.5


class _ErrorHtmlTextExtractor(HTMLParser):
    """Single-pass linear HTML text extractor skipping `<script>` and `<style>` blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._skip_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip_depth += 1
        elif self._skip_depth == 0:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"}:
            if self._skip_depth > 0:
                self._skip_depth -= 1
        elif self._skip_depth == 0:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self.parts.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(f"&#{name};")


def _sanitize_http_error_text(raw_text: str, reason: str = "") -> str:
    """Strip HTML tags/styles from gateway error pages in O(N) linear time."""
    bounded = (raw_text or "")[:8192]
    parser = _ErrorHtmlTextExtractor()
    parser.feed(bounded)
    # Older Python 3.12.x (< 3.12.12) flushes unclosed HTML tags/comments from
    # parser.rawdata into handle_data() on close(); discard incomplete tag tails
    # explicitly while preserving plain-text inequalities such as "a < b".
    if parser.rawdata and re.match(r"^<[A-Za-z/!?]", parser.rawdata):
        parser.rawdata = ""
    parser.close()
    cleaned = html.unescape("".join(parser.parts))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        cleaned = (reason or "").strip()
    if len(cleaned) > 180:
        cleaned = cleaned[:177].rstrip() + "…"
    return cleaned


def _is_oxr_success_code(code: Any) -> bool:
    """Return True if an OXR JSON `code` field represents success (None, 0, 200, '0', '200')."""
    if code is None:
        return True
    if isinstance(code, bool):
        return False
    if isinstance(code, int):
        return code in (0, 200)
    if isinstance(code, str):
        return code.strip() in ("", "0", "200")
    return False


def _is_payload_too_large_error(exc: Exception) -> bool:
    """Return True if an exception represents an HTTP 413 Payload Too Large failure."""
    if isinstance(exc, OxrPayloadTooLargeError):
        return True
    msg = str(exc)
    return bool(
        re.search(
            r"(?:http\s*413|(?:request\s+)?entity\s+too\s+large|payload\s+too\s+large)",
            msg,
            re.IGNORECASE,
        )
    )


def _default_transport_call(
    *,
    url: str,
    api_key: str,
    filename: str,
    pdf_bytes: bytes,
    timeout_seconds: int,
) -> dict[str, Any]:
    clean_url = _normalize_http_base_url(url, label="OXR 接口地址")
    clean_key = _reject_control_chars(api_key, "OXR API Key")
    verify = _build_httpx_verify()
    resp: httpx.Response | None = None
    max_attempts = max(1, int(OXR_MAX_5XX_RETRIES) + 1)

    with httpx.Client(
        timeout=httpx.Timeout(timeout_seconds, connect=20.0),
        verify=verify,
    ) as client:
        for attempt in range(max_attempts):
            try:
                resp = client.post(
                    clean_url,
                    files={"file": (filename, pdf_bytes, "application/pdf")},
                    data={
                        "api_key": clean_key or "dummy",
                        "output_formats": "markdown",
                    },
                )
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    f"连接 SoMark OXR 接口失败：{_redact_secret(str(exc), clean_key)}"
                ) from None

            if 500 <= resp.status_code < 600 and attempt + 1 < max_attempts:
                delay = OXR_RETRY_BASE_DELAY * (2**attempt)
                if delay > 0:
                    time.sleep(delay)
                continue
            break

    assert resp is not None
    if resp.status_code == 413:
        raise OxrPayloadTooLargeError("单批 PDF 体积超出云端 OXR 接口上传上限（HTTP 413）")
    if resp.status_code >= 400:
        clean_msg = _redact_secret(
            _sanitize_http_error_text(resp.text, resp.reason_phrase or ""),
            clean_key,
        )
        raise RuntimeError(
            f"SoMark OXR 接口返回错误 HTTP {resp.status_code}: {clean_msg or resp.reason_phrase}"
        )
    try:
        data = resp.json()
    except Exception as exc:
        clean_msg = _redact_secret(
            _sanitize_http_error_text(resp.text, "非 JSON 响应"),
            clean_key,
        )
        raise RuntimeError(f"SoMark OXR 返回非 JSON 响应：{clean_msg}") from exc
    if (
        isinstance(data, dict)
        and not _is_oxr_success_code(data.get("code"))
        and not _extract_markdown_from_payload(data)
    ):
        msg = _redact_secret(
            str(data.get("message") or data.get("msg") or data.get("error") or str(data)[:200]),
            clean_key,
        )
        raise RuntimeError(f"SoMark OXR 解析失败：{msg}")
    return data


def _format_oxr_page_label(
    start_idx: int, end_idx: int, printed_page_start: int | None
) -> str:
    page_start = start_idx + 1
    page_end = end_idx + 1
    pdf_span = f"p.{page_start}" if page_start == page_end else f"p.{page_start}-{page_end}"
    if printed_page_start is not None and printed_page_start >= 1:
        book_start = printed_page_start + start_idx
        book_end = printed_page_start + end_idx
        book_span = f"p.{book_start}" if book_start == book_end else f"p.{book_start}-{book_end}"
        return f"原书页码 {book_span} | PDF {pdf_span}"
    return f"原文页码 {pdf_span}"


def _slice_pdf_bytes(doc: pymupdf.Document, start_idx: int, end_idx: int) -> bytes:
    """Slice inclusive 0-based page range [start_idx, end_idx] into compact PDF bytes."""
    sub_doc = pymupdf.open()
    try:
        sub_doc.insert_pdf(doc, from_page=start_idx, to_page=end_idx)
        return sub_doc.tobytes(garbage=3, deflate=True)
    finally:
        sub_doc.close()


def _plan_size_safe_batches(
    doc: pymupdf.Document,
    *,
    per_batch: int,
    max_batch_bytes: int,
) -> list[tuple[int, int, bytes]]:
    """Partition PDF pages into batches respecting both page count and byte size caps."""
    total_pages = len(doc)
    batches: list[tuple[int, int, bytes]] = []
    start_idx = 0
    while start_idx < total_pages:
        candidate_end = min(total_pages - 1, start_idx + per_batch - 1)
        sub_bytes = _slice_pdf_bytes(doc, start_idx, candidate_end)
        if max_batch_bytes > 0 and len(sub_bytes) > max_batch_bytes and candidate_end > start_idx:
            lo, hi = start_idx, candidate_end - 1
            best_end: int | None = None
            best_bytes: bytes | None = None
            while lo <= hi:
                mid = (lo + hi) // 2
                cand_bytes = _slice_pdf_bytes(doc, start_idx, mid)
                if len(cand_bytes) <= max_batch_bytes:
                    best_end = mid
                    best_bytes = cand_bytes
                    lo = mid + 1
                else:
                    hi = mid - 1
            if best_end is not None and best_bytes is not None:
                candidate_end, sub_bytes = best_end, best_bytes
            else:
                candidate_end = start_idx
                sub_bytes = _slice_pdf_bytes(doc, start_idx, start_idx)
        batches.append((start_idx, candidate_end, sub_bytes))
        start_idx = candidate_end + 1
    return batches


def parse_pdf_with_oxr(
    pdf_path: Path,
    cfg: OxrConfig,
    *,
    batch_pages: int | None = None,
    max_batch_bytes: int | None = DEFAULT_MAX_BATCH_BYTES,
    printed_page_start: int | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    transport_fn: Callable[..., dict[str, Any]] | None = None,
) -> OxrParseResult:
    """Parse a scanned/complex PDF via SoMark OXR into a sibling `.oxr.md` file.

    Never modifies or deletes `pdf_path`. Refuses to write empty placeholder files
    if every batch returns empty text. Automatically splits batches by byte size
    and halves any batch that still triggers HTTP 413.
    """
    entry_pdf = Path(pdf_path)
    entry_dir = entry_pdf.parent.resolve()
    entry_path = entry_dir / entry_pdf.name
    resolved_pdf = entry_pdf.resolve()
    if (
        not resolved_pdf.exists()
        or not resolved_pdf.is_file()
        or entry_pdf.suffix.lower() != ".pdf"
    ):
        raise ValueError(f"仅支持对本地 PDF 文件执行 OXR 解析：{entry_path}")

    if printed_page_start is not None and int(printed_page_start) < 1:
        printed_page_start = None
    elif printed_page_start is not None:
        printed_page_start = int(printed_page_start)

    per_batch = max(1, min(int(batch_pages or cfg.batch_pages or 20), 50))
    byte_limit = DEFAULT_MAX_BATCH_BYTES if max_batch_bytes is None else max(0, int(max_batch_bytes))
    clean_api_key = _reject_control_chars(cfg.api_key, "OXR API Key")
    endpoint = _build_oxr_endpoint(cfg.base_url)
    caller = transport_fn or _default_transport_call

    batch_sections: list[str] = []
    recognized_batches = 0
    total_chars = 0

    with pymupdf.open(str(resolved_pdf)) as doc:
        if doc.needs_pass and not doc.authenticate(""):
            raise ValueError("PDF 文件已加密（需要密码），无法执行 OXR 解析。")
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError("PDF 文件页数为 0，无法解析。")

        pending = deque(
            _plan_size_safe_batches(doc, per_batch=per_batch, max_batch_bytes=byte_limit)
        )
        completed_batches = 0

        while pending:
            start_idx, end_idx, sub_bytes = pending.popleft()
            batch_idx = completed_batches + 1
            total_batches = completed_batches + 1 + len(pending)
            page_start = start_idx + 1
            page_end = end_idx + 1

            if progress_cb is not None:
                progress_cb(
                    {
                        "stage": "oxr",
                        "substage": "submitting",
                        "file": entry_path.name,
                        "batch_index": batch_idx,
                        "total_batches": total_batches,
                        "page_start": page_start,
                        "page_end": page_end,
                        "page_count": total_pages,
                        "chunks_done": total_chars,
                    }
                )

            batch_fname = f"{entry_path.stem}_p{page_start}-{page_end}.pdf"
            try:
                payload = caller(
                    url=endpoint,
                    api_key=clean_api_key,
                    filename=batch_fname,
                    pdf_bytes=sub_bytes,
                    timeout_seconds=cfg.timeout_seconds,
                )
            except Exception as exc:
                if _is_payload_too_large_error(exc):
                    if end_idx > start_idx:
                        mid = (start_idx + end_idx) // 2
                        right = (mid + 1, end_idx, _slice_pdf_bytes(doc, mid + 1, end_idx))
                        left = (start_idx, mid, _slice_pdf_bytes(doc, start_idx, mid))
                        pending.appendleft(right)
                        pending.appendleft(left)
                        continue
                    size_mb = len(sub_bytes) / (1024 * 1024)
                    raise OxrPayloadTooLargeError(
                        f"第 {page_start} 页单页体积达 {size_mb:.1f} MB，超出云端 OXR 单次上传上限（HTTP 413），建议改用「🔒 本地离线 OCR」或先压缩该 PDF。"
                    ) from exc
                raise

            completed_batches += 1
            md_text = _extract_markdown_from_payload(payload)
            heading_label = _format_oxr_page_label(start_idx, end_idx, printed_page_start)
            if md_text:
                recognized_batches += 1
                total_chars += len(md_text)
                batch_sections.append(f"## [{heading_label}]\n\n{md_text}")
            else:
                batch_sections.append(
                    f"## [{heading_label}]\n\n<!-- OXR 未识别到文本内容 -->"
                )

            if progress_cb is not None:
                progress_cb(
                    {
                        "stage": "oxr",
                        "substage": "batch_done",
                        "file": entry_path.name,
                        "batch_index": completed_batches,
                        "total_batches": completed_batches + len(pending),
                        "page_start": page_start,
                        "page_end": page_end,
                        "page_count": total_pages,
                        "chunks_done": total_chars,
                        "batch_chars": len(md_text),
                    }
                )

    if recognized_batches == 0:
        raise RuntimeError(
            "SoMark OXR 未能从该 PDF 提取到任何文本内容，已取消生成空派生文件"
            "（请检查接口响应结构、网络或改用本地离线 OCR）。"
        )

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    printed_note = ""
    if printed_page_start is not None:
        printed_end = printed_page_start + total_pages - 1
        printed_note = f"；原书印刷页码：`p.{printed_page_start}-{printed_end}`"

    header = (
        f"# {entry_path.stem}\n\n"
        f"> **OXR 深度解析派生稿**（原扫描 PDF 永久只读保留）\n"
        f"> - 原文件：`{entry_path.name}`（共 {total_pages} 页，分 {len(batch_sections)} 批解析{printed_note}）\n"
        f"> - 解析引擎：SoMark OXR (`{cfg.base_url}`)\n"
        f"> - 生成时间：{now_iso}\n\n---\n\n"
    )
    full_markdown = header + "\n\n".join(batch_sections).strip() + "\n"

    output_md = entry_dir / f"{entry_path.stem}.oxr.md"
    output_md.write_text(full_markdown, encoding="utf-8")

    return OxrParseResult(
        source_pdf=entry_path,
        output_md=output_md,
        total_pages=total_pages,
        batches=len(batch_sections),
        endpoint=endpoint,
        char_count=len(full_markdown),
        recognized_batches=recognized_batches,
    )
