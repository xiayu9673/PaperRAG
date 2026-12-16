"""Local Starlette Web API & static asset server for Paper RAG Studio.

Binds strictly to 127.0.0.1 for local desktop privacy. Enforces:
- Strict path-containment checks against directory traversal
- Strict read-only guard on externally mounted primary project directories
- Safe macOS Trash deletion (never hard-deletes user files)
- Zero mutation of source document contents
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import anyio
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from paper_rag.clipper import import_clipped_item, validate_downloads_pdf_path
from paper_rag.clipper_pairing import ClipperPairing
from paper_rag.config import (
    LlmConfig,
    RagConfig,
    add_mounted_primary_project,
    load_config,
    mask_api_key,
    remove_mounted_primary_project,
    rename_mounted_primary_project,
    set_llm_config,
    set_reranker_enabled,
    validate_project_name,
)
from paper_rag.indexer import (
    DualKnowledgeEngine,
    filter_scanned_warnings,
    find_valid_derived_text,
)
from paper_rag.llm_client import (
    PROVIDER_PRESETS,
    generate_document_summary,
    generate_gaps_and_writing_advice,
    test_llm_connection,
)
from paper_rag.local_ocr import (
    get_local_ocr_engine_name,
    is_local_ocr_available,
    parse_pdf_with_local_ocr,
)
from paper_rag.oxr_client import parse_pdf_with_oxr
from paper_rag.parsers import SUPPORTED_EXTENSIONS, parse_document
from paper_rag.pdf_tools import inspect_pdf_toc, slice_pdf_pages
from paper_rag.platform_utils import (
    ensure_utf8_console,
    is_path_within,
    move_to_trash,
    pick_local_directory_native,
    platform_labels,
    reveal_in_file_manager,
    safe_move,
)
from paper_rag.ris_importer import (
    decode_ris_bytes,
    import_ris_records,
    normalize_rel_key,
    parse_ris_text,
)
from paper_rag.studio_db import (
    VALID_CLEAN_STATUSES,
    VALID_READ_STATUSES,
    normalize_relative_path,
)
from paper_rag.task_tracker import TaskTracker
from paper_rag.web_snapshot import MAX_REQUEST, PAGE_POLICY, read_snapshot, save_snapshot, snapshot_companion
from paper_rag import __version__

logger = logging.getLogger("paper_rag.studio")

WEB_ASSETS_DIR = Path(__file__).resolve().parent / "web"
SAFE_SUBKB_SEGMENT_RE = re.compile(r"^[^/\\\0:*?\"<>|]{1,80}$")
_INVALID_UPLOAD_CHARS_RE = re.compile(r'[:*?"<>|\x00-\x1f\x7f]+')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_IGNORABLE_SUBKB_PLACEHOLDERS = frozenset({".DS_Store", ".gitkeep", "Thumbs.db"})
UPLOAD_CHUNK_BYTES = 1024 * 1024
_CLIPPER_ORIGIN_RE = re.compile(
    r"(?:chrome-extension://[a-p]{32}|moz-extension://[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})"
)
_PAIR_PATH = "/api/clipper/pair"
_SNAPSHOT_PATH = "/api/clipper/snapshot"
_CLIPPER_EXTENSION_PATHS = frozenset({"/api/clipper/targets", "/api/clipper/import", _SNAPSHOT_PATH, _PAIR_PATH})


# Hostnames the local studio answers to. Anything else (e.g. an attacker domain that
# DNS-rebinds to 127.0.0.1) is rejected, so foreign web pages cannot read local files.
ALLOWED_HOSTNAMES = {"127.0.0.1", "localhost", "[::1]"}
_HOST_HEADER_RE = re.compile(
    r"^(?P<hostname>\[::1\]|[a-z0-9.-]+)(?::(?P<port>\d{1,5}))?$",
    re.IGNORECASE,
)
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _split_host(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if ":" in host else host


def _is_valid_host(host: str) -> bool:
    """Strictly validate Host header syntax, port range (1..65535), and loopback allowlist."""
    cleaned = host.strip().lower()
    if not cleaned:
        return False
    m = _HOST_HEADER_RE.match(cleaned)
    if not m:
        return False
    hostname = m.group("hostname")
    if hostname not in ALLOWED_HOSTNAMES:
        return False
    port_raw = m.group("port")
    if port_raw is not None:
        port = int(port_raw)
        if port < 1 or port > 65535:
            return False
    return True


class _ClipperCorsMiddleware:
    """Guard the local API against cross-site requests and DNS rebinding.

    - Every HTTP request must carry a strictly valid loopback `Host` header.
    - State-changing requests outside the extension routes
      (including `/api/clipper/reveal-extension`) must be same-origin (or carry no
      Origin, e.g. curl / MCP tooling); browsers always send Origin on cross-site POSTs,
      including `no-cors` text/plain and multipart forms that skip CORS preflight.
    - Only Studio may issue codes. Extensions must pair before reading targets or importing.
    """

    def __init__(self, app: Any, pairing: ClipperPairing) -> None:
        self.app = app
        self.pairing = pairing

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        origin = ""
        host = ""
        clipper_token = ""
        seen = set()
        for k, v in scope.get("headers", []):
            key = k.lower()
            if key in (b"host", b"origin", b"x-paperrag-token"):
                if key in seen:
                    await JSONResponse({"error": "请求头重复"}, status_code=400)(scope, receive, send)
                    return
                seen.add(key)
            if key == b"origin":
                origin = v.decode("latin-1").strip()
            elif key == b"host":
                host = v.decode("latin-1").strip()
            elif key == b"x-paperrag-token":
                clipper_token = v.decode("latin-1").strip()

        if not _is_valid_host(host):
            resp = JSONResponse({"error": "不允许的访问主机"}, status_code=403)
            await resp(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        method = str(scope.get("method", "")).upper()
        same_origin = origin.lower() == f"http://{host.lower()}"

        if path not in _CLIPPER_EXTENSION_PATHS:
            if not same_origin and (path == "/api/settings/clipper" or (origin and method in _UNSAFE_METHODS)):
                resp = JSONResponse({"error": "不允许的跨站来源"}, status_code=403)
                await resp(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return

        is_extension = bool(_CLIPPER_ORIGIN_RE.fullmatch(origin))
        if (origin and not (is_extension or same_origin)) or (path == _PAIR_PATH and not is_extension):
            await JSONResponse({"error": "不允许的跨站来源"}, status_code=403)(scope, receive, send)
            return

        cors_headers: dict[str, str] = {"Cache-Control": "no-store"}
        if origin:
            cors_headers.update({
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, X-Task-Id, X-PaperRAG-Token, X-PaperRAG-Clipper",
                "Vary": "Origin",
            })
            if method == "OPTIONS":
                resp = Response(status_code=204, headers=cors_headers)
                await resp(scope, receive, send)
                return

        if path != _PAIR_PATH and not self.pairing.authorized(origin, clipper_token):
            manual = bool(self.pairing.manual_token())
            resp = JSONResponse(
                {"error": "请使用管理员口令连接。" if manual else "请先在工作台配对浏览器。",
                 "code": "manual_token_required" if manual else "pairing_required"},
                status_code=403, headers=cors_headers,
            )
            await resp(scope, receive, send)
            return

        if origin:
            async def _send_with_cors(message: dict[str, Any]) -> None:
                if message.get("type") == "http.response.start":
                    hdrs = list(message.get("headers") or [])
                    hdrs.extend(
                        [
                            (b"access-control-allow-origin", origin.encode("latin-1")),
                            (b"vary", b"Origin"),
                            (b"cache-control", b"no-store"),
                        ]
                    )
                    message = {**message, "headers": hdrs}
                await send(message)

            await self.app(scope, receive, _send_with_cors)
            return

        await self.app(scope, receive, send)


class _NoCacheStaticFiles(StaticFiles):
    """Serve Studio frontend assets without browser caching so UI updates appear immediately."""

    async def get_response(self, path: str, scope: Any) -> Response:
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp


def _sanitize_stale_ssl_env() -> None:
    """Drop stale SSL_CERT_FILE / REQUESTS_CA_BUNDLE vars pointing to missing temp files."""
    for env_key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        raw = os.environ.get(env_key, "").strip()
        if raw and not Path(raw).is_file():
            logger.warning("Ignoring missing %s=%s", env_key, raw)
            os.environ.pop(env_key, None)


def _find_companions(pdf_path: Path) -> list[Path]:
    """Keep an offline page with its Markdown and OCR text with its PDF."""
    page = snapshot_companion(pdf_path)
    if page:
        return [page]
    if pdf_path.suffix.lower() != ".pdf":
        return []
    found: list[Path] = []
    for suffix in (".oxr.md", ".ocr.md"):
        cand = pdf_path.with_name(f"{pdf_path.stem}{suffix}")
        if cand.exists() and cand.is_file():
            found.append(cand)
    return found


def _sanitize_sub_kb(raw: str) -> str:
    cleaned = unicodedata.normalize("NFC", raw.strip().strip("/"))
    if not cleaned:
        return ""
    parts = [p.strip() for p in cleaned.split("/") if p.strip()]
    if len(parts) > 2:
        raise ValueError("子知识库层级最多支持两级（如：一级子库/二级子库）。")
    for p in parts:
        if p in {".", ".."} or p.startswith(".") or not SAFE_SUBKB_SEGMENT_RE.match(p):
            raise ValueError(f"非法的子知识库名称：{p!r}")
    return "/".join(parts)


def _validate_kb(
    raw: Any, *, allow_all: bool = False, default: str = "theory"
) -> str:
    """Strictly validate the `kb` scope parameter (no silent fallback to primary)."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if not isinstance(raw, str):
        raise ValueError(f"未知知识库类型：{raw!r}")
    kb = raw.strip()
    allowed = {"all", "theory", "primary"} if allow_all else {"theory", "primary"}
    if kb not in allowed:
        raise ValueError(f"未知知识库类型：{kb!r}")
    return kb


def _prepare_rel_path_for_fs(raw: Any) -> str:
    """Validate and normalize separators/NFC on a relative path before root-containment check."""
    if not isinstance(raw, str):
        raise ValueError("rel_path 必须为字符串。")
    cleaned = unicodedata.normalize("NFC", raw.strip().replace("\\", "/"))
    if not cleaned:
        raise ValueError("缺少 rel_path 参数")
    return cleaned


def _canonical_rel_path(target: Path, root: Path) -> str:
    """Return NFC POSIX relative path of a validated `target` inside `root`."""
    return unicodedata.normalize("NFC", target.relative_to(root).as_posix())


def _assert_within_root(target: Path, root: Path) -> Path:
    resolved_target = target.resolve()
    if not is_path_within(resolved_target, root):
        raise PermissionError("路径越界，操作已被安全拦截。")
    return resolved_target


move_to_macos_trash = move_to_trash


def _resolve_scope_root(
    engine: DualKnowledgeEngine, kb: str, project: str, require_writable: bool = False
) -> tuple[Path, bool]:
    """Return (root_dir, is_read_only) for a KB scope."""
    engine.reload_config_if_changed()
    if kb == "theory":
        return engine.config.theory_dir.resolve(), False
    if kb == "primary":
        projects = engine.config.resolve_primary_projects()
        if project not in projects:
            raise ValueError(f"未找到一手资料项目：{project!r}")
        is_ext = project in engine.config.mounted_primary_projects
        if require_writable and is_ext:
            raise PermissionError(
                f"项目 '{project}' 为外部只读挂载目录，受安全护栏保护，不允许在此修改或删除原文件。"
            )
        return projects[project].resolve(), is_ext
    raise ValueError(f"未知知识库类型：{kb!r}")


def _safe_filename(raw_name: str) -> str:
    raw = str(raw_name or "").replace("\\", "/")
    name = unicodedata.normalize("NFC", Path(raw).name.strip())
    if not name or name in {".", ".."} or name.startswith("."):
        raise ValueError(f"非法文件名：{raw_name!r}")
    p = Path(name)
    ext = p.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"暂不支持的文件格式：{ext or '(无后缀)'}。支持：{', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )
    stem = _INVALID_UPLOAD_CHARS_RE.sub("_", p.stem).strip().rstrip(" .")
    if not stem or stem in {".", ".."} or stem.startswith("."):
        raise ValueError(f"非法文件名：{raw_name!r}")
    if stem.split(".", 1)[0].rstrip(" .").upper() in _WINDOWS_RESERVED_NAMES:
        stem = f"_{stem}"
    return f"{stem}{p.suffix}"


def _open_unique_file_exclusive(dest_dir: Path, filename: str) -> tuple[Path, Any]:
    """Atomically reserve and open a unique file in `dest_dir` using O_CREAT | O_EXCL."""
    base = Path(filename)
    stem, suffix = base.stem, base.suffix
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    idx = 0
    while True:
        cand = dest_dir / (filename if idx == 0 else f"{stem}_{idx}{suffix}")
        try:
            fd = os.open(str(cand), flags, 0o666)
        except FileExistsError:
            idx += 1
            continue
        return cand, os.fdopen(fd, "wb")


def _reserve_unique_path(dest_dir: Path, filename: str) -> Path:
    """Atomically reserve a collision-free file path via O_CREAT | O_EXCL."""
    path, fh = _open_unique_file_exclusive(dest_dir, filename)
    fh.close()
    return path


def _suggest_project_name_from_dir(dir_path: Path) -> str:
    """Derive a valid primary project identifier from a selected folder name."""
    return re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", dir_path.name).strip("_")


def _max_subdir_depth(directory: Path) -> int:
    """Return maximum depth of non-hidden subdirectories nested inside `directory` (0 if flat)."""
    max_d = 0
    for dirpath, dirnames, _filenames in os.walk(directory):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        rel = Path(dirpath).relative_to(directory)
        depth = 0 if rel == Path(".") else len(rel.parts)
        if depth > max_d:
            max_d = depth
    return max_d


def _parse_int_param(
    raw: Any,
    name: str,
    *,
    default: int | None = None,
    min_value: int | None = None,
    max_value: int | None = None,
    allow_none: bool = False,
) -> int | None:
    """Strictly parse an integer parameter, raising ValueError on booleans, floats, or junk."""
    if raw is None or raw == "" or raw == "null":
        if allow_none:
            return None
        if default is not None:
            return default
        raise ValueError(f"缺少整数参数：{name}")
    if isinstance(raw, bool):
        raise ValueError(f"参数 {name} 必须为整数。")
    if isinstance(raw, float) and raw != int(raw):
        raise ValueError(f"参数 {name} 必须为整数。")
    try:
        val = int(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"参数 {name} 必须为整数。") from exc
    if min_value is not None and val < min_value:
        raise ValueError(f"参数 {name} 不能小于 {min_value}。")
    if max_value is not None and val > max_value:
        raise ValueError(f"参数 {name} 不能大于 {max_value}。")
    return val


def create_app(
    config: RagConfig | None = None,
    engine: DualKnowledgeEngine | None = None,
    trash_dir_override: Path | None = None,
    oxr_transport_override: Any = None,
    local_ocr_override: Any = None,
    directory_picker_override: Any = None,
    llm_transport_override: Any = None,
    downloads_dir_override: Path | None = None,
    extension_dir_override: Path | None = None,
    reveal_handler_override: Any = None,
) -> Starlette:
    """Build the Starlette application for Paper RAG Studio."""
    _sanitize_stale_ssl_env()
    owns_engine = engine is None
    active_engine = engine or DualKnowledgeEngine(config or load_config())
    pairing = ClipperPairing(active_engine.studio_store)
    task_tracker = TaskTracker()
    clipper_sync_executor = ThreadPoolExecutor(
        max_workers=2,
        thread_name_prefix="paper-rag-clipper-sync",
    )

    def _check_early_query_writable(request: Request) -> None:
        """Short-circuit external read-only mounted primary projects before reading bodies/temp files."""
        q_kb = (request.query_params.get("kb") or "").strip()
        q_project = (request.query_params.get("project") or "").strip()
        if q_kb == "primary" and q_project:
            active_engine.reload_config_if_changed()
            if q_project in active_engine.config.mounted_primary_projects:
                _resolve_scope_root(
                    active_engine, "primary", q_project, require_writable=True
                )

    def _get_client_task_id(
        request: Request, body: dict[str, Any] | None = None
    ) -> str | None:
        hdr = request.headers.get("x-task-id")
        if hdr:
            return hdr
        if body and body.get("task_id"):
            return str(body.get("task_id"))
        return None

    def _make_sync_cb(
        task_id: str,
        weight_start: float = 0.0,
        weight_end: float = 100.0,
        step_id: str = "sync",
    ):
        span = max(0.0, float(weight_end) - float(weight_start))

        def _cb(evt: dict[str, Any]) -> None:
            substage = str(evt.get("substage", ""))
            fname = str(evt.get("file", ""))
            short_name = fname.split("/")[-1] if fname else ""
            f_idx = max(1, int(evt.get("file_index", 1) or 1))
            f_tot = max(1, int(evt.get("file_total", 1) or 1))
            c_done = int(evt.get("chunks_done", 0) or 0)
            c_tot = int(evt.get("chunks_total", 0) or 0)
            b_idx = int(evt.get("batch_index", 0) or 0)
            b_tot = int(evt.get("total_batches", 0) or 0)
            p_start = int(evt.get("page_start", 0) or 0)
            p_end = int(evt.get("page_end", 0) or 0)
            p_count = int(evt.get("page_count", 0) or 0)

            meta_up = {
                "file": fname,
                "batch_index": b_idx,
                "total_batches": b_tot,
                "page_start": p_start,
                "page_end": p_end,
                "page_count": p_count,
                "chunks_done": c_done,
            }

            if substage == "queued":
                task_tracker.update_task(
                    task_id,
                    stage="queued",
                    stage_label="排队等待中",
                    detail="",
                    step_id=step_id,
                    step_detail="排队等待中",
                    indeterminate=True,
                    meta_update=meta_up,
                )
                return

            if substage == "scanning":
                tot = int(evt.get("file_total", 0) or 0)
                skipped = int(evt.get("skipped", 0) or 0)
                label = (
                    f"发现 {tot} 个待处理文件（跳过未变 {skipped} 个）"
                    if tot
                    else f"文件均无变动（跳过 {skipped} 个）"
                )
                task_tracker.update_task(
                    task_id,
                    stage="sync",
                    stage_label=label,
                    detail=label,
                    percent=weight_start,
                    step_id=step_id,
                    meta_update=meta_up,
                )
                return

            if substage == "model_loading":
                task_tracker.set_step(
                    task_id,
                    step_id,
                    detail=f"首次加载向量模型… ({short_name})",
                    stage_label="首次加载本地向量模型…",
                    indeterminate=True,
                    meta_update=meta_up,
                )
                return

            if substage == "parsing":
                file_frac = (f_idx - 1) / f_tot
                if b_tot > 0:
                    file_frac += ((max(b_idx - 1, 0)) / b_tot) * (0.25 / f_tot)
                    label = f"分批解析第 {b_idx}/{b_tot} 批 (p.{p_start}-{p_end})"
                else:
                    label = f"解析文档 ({f_idx}/{f_tot})"
                pct = weight_start + span * file_frac
                task_tracker.set_step(
                    task_id,
                    step_id,
                    detail=f"{short_name} · {label}" if short_name else label,
                    stage_label=label,
                    percent=pct,
                    current=c_done,
                    total=c_tot,
                    meta_update=meta_up,
                )
                return

            if substage == "embedding":
                in_file = (c_done / max(c_tot, 1)) * 0.85 if c_tot > 0 else 0.5
                file_frac = (f_idx - 1 + in_file) / f_tot
                pct = weight_start + span * file_frac
                label = (
                    f"向量化切片 {c_done}/{c_tot}"
                    if f_tot == 1
                    else f"向量化 {f_idx}/{f_tot} · {c_done}/{c_tot} 片段"
                )
                task_tracker.set_step(
                    task_id,
                    step_id,
                    detail=f"{short_name} · {c_done}/{c_tot} 片段" if short_name else label,
                    stage_label=label,
                    percent=pct,
                    current=c_done,
                    total=c_tot,
                    meta_update=meta_up,
                )
                return

            if substage == "writing_db":
                file_frac = (f_idx - 0.05) / f_tot
                pct = weight_start + span * file_frac
                label = f"写入索引库 ({f_idx}/{f_tot})"
                task_tracker.set_step(
                    task_id,
                    step_id,
                    detail=f"{short_name} · 写入本地索引" if short_name else label,
                    stage_label=label,
                    percent=pct,
                    current=c_done,
                    total=c_tot,
                    meta_update=meta_up,
                )
                return

            if b_tot > 0:
                file_frac = (f_idx - 1 + (b_idx / b_tot)) / f_tot
                pct = weight_start + span * file_frac
                label = f"分批处理第 {b_idx}/{b_tot} 批 (p.{p_start}-{p_end})"
                task_tracker.set_step(
                    task_id,
                    step_id,
                    detail=f"{short_name} · {c_done} 片段" if short_name else label,
                    stage_label=label,
                    percent=pct,
                    current=c_done,
                    total=c_tot,
                    meta_update=meta_up,
                )

        return _cb

    def _err(
        msg: str, status_code: int = 400, *, exc: Exception | None = None
    ) -> JSONResponse:
        if status_code >= 500:
            logger.error("HTTP %s: %s", status_code, msg, exc_info=exc)
        else:
            logger.warning("HTTP %s: %s", status_code, msg, exc_info=exc)
        return JSONResponse({"error": msg}, status_code=status_code)

    async def _read_json_dict(
        request: Request, *, allow_empty: bool = False
    ) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        raw_bytes = await request.body()
        if not raw_bytes or not raw_bytes.strip():
            if allow_empty:
                return {}, None
            return None, _err("请提交有效的 JSON 请求体。", 400)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None, _err("请提交有效的 JSON 请求体。", 400)
        if not isinstance(parsed, dict):
            return None, _err("请求体必须为 JSON 对象。", 400)
        return parsed, None

    async def index_page(request: Request) -> Response:
        index_html = WEB_ASSETS_DIR / "index.html"
        if not index_html.exists():
            return JSONResponse({"error": "Frontend assets missing"}, status_code=500)
        html = index_html.read_text(encoding="utf-8")
        css_file = WEB_ASSETS_DIR / "styles.css"
        js_file = WEB_ASSETS_DIR / "app.js"
        if css_file.exists():
            html = html.replace(
                "/assets/styles.css",
                f"/assets/styles.css?v={css_file.stat().st_mtime_ns}",
            )
        if js_file.exists():
            html = html.replace(
                "/assets/app.js",
                f"/assets/app.js?v={js_file.stat().st_mtime_ns}",
            )
        return Response(
            html,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store, max-age=0", "X-Frame-Options": "DENY"},
        )

    async def api_health(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "app": "Paper RAG Studio",
                "version": __version__,
                "config_path": str(active_engine.config.config_path),
            }
        )

    def _resolve_extension_dir() -> Path:
        if extension_dir_override is not None:
            return Path(extension_dir_override).expanduser().resolve()
        candidates = [
            Path(__file__).resolve().parents[2] / "browser_extension",
            active_engine.config.config_path.parent / "browser_extension",
        ]
        for cand in candidates:
            if cand.exists() and cand.is_dir():
                return cand.resolve()
        return candidates[0].resolve()

    def _clipper_public_dict() -> dict[str, Any]:
        ext_dir = _resolve_extension_dir()
        return {
            "endpoint": "http://127.0.0.1:8765",
            "extension_dir": str(ext_dir),
            "extension_ready": bool(
                ext_dir.is_dir() and (ext_dir / "manifest.json").is_file()
            ),
            "icons_ready": bool((ext_dir / "icons" / "icon128.png").is_file()),
        }

    def _llm_public_dict(cfg_obj: LlmConfig | None = None) -> dict[str, Any]:
        c = cfg_obj or active_engine.config.llm
        return {
            "configured": c.is_configured,
            "provider": c.provider,
            "base_url": c.base_url,
            "model": c.model,
            "timeout_seconds": c.timeout_seconds,
            "api_key_masked": mask_api_key(c.api_key),
            "presets": PROVIDER_PRESETS,
        }

    async def api_overview(request: Request) -> JSONResponse:
        data = await anyio.to_thread.run_sync(active_engine.get_studio_overview)
        data["llm"] = _llm_public_dict()
        data["clipper"] = _clipper_public_dict()
        data["platform"] = platform_labels()
        return JSONResponse(data)

    async def api_files(request: Request) -> JSONResponse:
        kb_raw = request.query_params.get("kb", "theory")
        project = request.query_params.get("project", "")
        sub_kb = request.query_params.get("sub_kb")
        try:
            kb = _validate_kb(kb_raw, allow_all=True, default="theory")
            if kb == "all":
                def _list_all() -> list[dict[str, Any]]:
                    active_engine.reload_config_if_changed()
                    combined = list(
                        active_engine.list_live_files(
                            kb="theory", project="", sub_kb=None
                        )
                    )
                    for proj in active_engine.config.resolve_primary_projects():
                        combined.extend(
                            active_engine.list_live_files(
                                kb="primary", project=proj, sub_kb=None
                            )
                        )
                    return combined

                files = await anyio.to_thread.run_sync(_list_all)
                return JSONResponse({"kb": "all", "project": "", "sub_kb": None, "files": files})

            files = await anyio.to_thread.run_sync(
                lambda: active_engine.list_live_files(kb=kb, project=project, sub_kb=sub_kb)
            )
            return JSONResponse({"kb": kb, "project": project, "sub_kb": sub_kb, "files": files})
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_file_preview(request: Request) -> JSONResponse:
        kb_raw = request.query_params.get("kb", "theory")
        project = request.query_params.get("project", "")
        rel_path_raw = request.query_params.get("rel_path", "")
        if not rel_path_raw.strip():
            return _err("缺少 rel_path 参数")
        try:
            kb = _validate_kb(kb_raw, default="theory")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            root, is_ro = _resolve_scope_root(active_engine, kb, project)
            target = _assert_within_root(root / rel_in, root)
            if not target.exists() or not target.is_file():
                return _err("文件不存在", 404)
            rel_path = _canonical_rel_path(target, root)

            ann = active_engine.studio_store.get_annotation(
                kb=kb, relative_path=rel_path, project=(project if kb == "primary" else "")
            )
            store = active_engine.get_store(kb)
            indexed_map = store.get_indexed_documents(
                project=(project if kb == "primary" else None)
            )
            idx_rec = indexed_map.get(str(target))

            chunks_data: list[dict[str, Any]] = []
            doc_id = None
            raw_warnings: list[str] = []
            if idx_rec:
                doc_id = int(idx_rec["doc_id"])
                excerpt = store.read_document_excerpt(doc_id=doc_id, start_chunk=0, limit=30)
                if excerpt:
                    chunks_data = excerpt["chunks"]
                import json as _json

                raw_warnings = (
                    _json.loads(str(idx_rec["warnings_json"]))
                    if idx_rec.get("warnings_json")
                    else []
                )

            ext = target.suffix.lower()
            preview_kind = "pdf" if ext == ".pdf" else "text"
            preview_text = ""
            preview_truncated = False

            if preview_kind == "text":
                parsed = await anyio.to_thread.run_sync(parse_document, target)
                full_text = "\n\n".join(b.text for b in parsed.blocks)
                if len(full_text) > 120_000:
                    preview_text = full_text[:120_000]
                    preview_truncated = True
                else:
                    preview_text = full_text
                if parsed.warnings and not raw_warnings:
                    raw_warnings = parsed.warnings

            raw_url = (
                f"/api/file/raw?kb={quote(kb)}&project={quote(project)}"
                f"&rel_path={quote(rel_path)}"
            )
            oxr_derived_rel = None
            ocr_derived_rel = None
            derived_text_rel = None
            derived_text_kind = ""
            derived_preview_text = ""
            derived_preview_truncated = False
            chunks_source_rel = rel_path
            effective_chunk_count = int(idx_rec["chunk_count"]) if idx_rec else 0

            if ext == ".pdf":
                cand_oxr = target.with_name(f"{target.stem}.oxr.md")
                if cand_oxr.exists() and is_path_within(cand_oxr, root):
                    oxr_derived_rel = cand_oxr.relative_to(root).as_posix()
                cand_ocr = target.with_name(f"{target.stem}.ocr.md")
                if cand_ocr.exists() and is_path_within(cand_ocr, root):
                    ocr_derived_rel = cand_ocr.relative_to(root).as_posix()
                derived_text_rel = find_valid_derived_text(target, root)
                if derived_text_rel:
                    derived_path = _assert_within_root(root / derived_text_rel, root)
                    derived_text_kind = (
                        "oxr" if derived_text_rel.lower().endswith(".oxr.md") else "ocr"
                    )
                    raw_derived = await anyio.to_thread.run_sync(
                        lambda: derived_path.read_text(encoding="utf-8", errors="ignore")
                    )
                    if len(raw_derived) > 120_000:
                        derived_preview_text = raw_derived[:120_000]
                        derived_preview_truncated = True
                    else:
                        derived_preview_text = raw_derived
                    derived_idx = indexed_map.get(str(derived_path.resolve()))
                    if derived_idx and not chunks_data:
                        d_doc_id = int(derived_idx["doc_id"])
                        d_excerpt = store.read_document_excerpt(
                            doc_id=d_doc_id, start_chunk=0, limit=30
                        )
                        if d_excerpt:
                            chunks_data = d_excerpt["chunks"]
                        effective_chunk_count = int(derived_idx["chunk_count"])
                        chunks_source_rel = derived_text_rel

            warnings, suppressed_warnings = filter_scanned_warnings(
                raw_warnings, bool(derived_text_rel)
            )

            return JSONResponse(
                {
                    "kb": kb,
                    "project": project,
                    "relative_path": rel_path,
                    "filename": target.name,
                    "extension": ext,
                    "source_path": str(target),
                    "read_only": is_ro,
                    "size_bytes": target.stat().st_size,
                    "doc_id": doc_id,
                    "title": ann["title"] or (str(idx_rec["title"]) if idx_rec else target.stem),
                    "page_count": int(idx_rec["page_count"]) if idx_rec else 0,
                    "chunk_count": effective_chunk_count,
                    "chunks_source_rel_path": chunks_source_rel,
                    "warnings": warnings,
                    "suppressed_warnings": suppressed_warnings,
                    "annotation": ann,
                    "preview_kind": preview_kind,
                    "preview_text": preview_text,
                    "preview_truncated": preview_truncated,
                    "raw_url": raw_url,
                    "snapshot_url": raw_url.replace("/api/file/raw?", "/api/file/snapshot?", 1)
                    if snapshot_companion(target) else None,
                    "oxr_derived_rel_path": oxr_derived_rel,
                    "ocr_derived_rel_path": ocr_derived_rel,
                    "derived_text_rel_path": derived_text_rel,
                    "derived_text_kind": derived_text_kind,
                    "derived_preview_text": derived_preview_text,
                    "derived_preview_truncated": derived_preview_truncated,
                    "vision_ocr_available": is_local_ocr_available(),
                    "local_ocr_engine": get_local_ocr_engine_name(),
                    "oxr_base_url": active_engine.config.oxr.base_url,
                    "oxr_batch_pages": active_engine.config.oxr.batch_pages,
                    "chunks": chunks_data,
                }
            )
        except PermissionError as exc:
            return _err(str(exc), 403)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_file_snapshot(request: Request) -> Response:
        try:
            kb = _validate_kb(request.query_params.get("kb"))
            root, _ = _resolve_scope_root(active_engine, kb, request.query_params.get("project", ""))
            rel = _prepare_rel_path_for_fs(request.query_params.get("rel_path"))
            doc = _assert_within_root(root / rel, root)
            if any(part.startswith(".") for part in doc.relative_to(root).parts):
                return _err("不允许访问隐藏文件。", 403)
            data = await anyio.to_thread.run_sync(read_snapshot, doc, root)
            disposition = "attachment" if request.query_params.get("download") == "1" else "inline"
            return Response(data, media_type="text/html", headers={
                "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(doc.with_suffix('.html').name)}",
                "Content-Security-Policy": f"sandbox; {PAGE_POLICY}; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            })
        except PermissionError:
            return _err("无权读取此快照。", 403)
        except FileNotFoundError:
            return _err("未找到对应快照。", 404)
        except ValueError as exc:
            return _err(str(exc), 400)

    async def api_file_raw(request: Request) -> Response:
        kb_raw = request.query_params.get("kb", "theory")
        project = request.query_params.get("project", "")
        rel_path_raw = request.query_params.get("rel_path", "")
        if not rel_path_raw.strip():
            return _err("缺少 rel_path 参数", 400)
        try:
            kb = _validate_kb(kb_raw, default="theory")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            root, _ = _resolve_scope_root(active_engine, kb, project)
            target = _assert_within_root(root / rel_in, root)
            rel_to_root = target.relative_to(root)
            if any(part.startswith(".") for part in rel_to_root.parts):
                return _err("不允许访问隐藏文件或隐藏目录", 403)
            if not target.exists() or not target.is_file():
                return _err("文件不存在", 404)
            if target.suffix.lower() not in SUPPORTED_EXTENSIONS:
                return _err(
                    f"不允许直接读取不支持的文件类型：{target.suffix or '(无后缀)'}",
                    403,
                )
            media = "application/pdf" if target.suffix.lower() == ".pdf" else "application/octet-stream"
            headers = {
                "Content-Disposition": f"inline; filename*=UTF-8''{quote(target.name)}",
                "X-Content-Type-Options": "nosniff",
            }
            return FileResponse(str(target), media_type=media, headers=headers)
        except PermissionError as exc:
            return _err(str(exc), 403)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_file_reveal(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        project = str(body.get("project", ""))
        rel_path_raw = body.get("rel_path", "")
        sub_kb = str(body.get("sub_kb", ""))
        mode = str(body.get("mode", "reveal"))  # 'reveal' (Finder) or 'open' (default app)
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
            root, _ = _resolve_scope_root(active_engine, kb, project)
            if rel_path_raw:
                rel_in = _prepare_rel_path_for_fs(rel_path_raw)
                target = _assert_within_root(root / rel_in, root)
            elif sub_kb:
                clean_sub = _sanitize_sub_kb(sub_kb)
                target = _assert_within_root(root / clean_sub if clean_sub else root, root)
            else:
                target = root
            if not target.exists():
                return _err("目标路径不存在", 404)

            reveal_in_file_manager(target, mode=mode)
            return JSONResponse({"ok": True, "path": str(target)})
        except PermissionError as exc:
            return _err(str(exc), 403, exc=exc)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_file_upload(request: Request) -> JSONResponse:
        req_tid = _get_client_task_id(request)
        task_started = False
        task_settled = False
        tid = ""
        try:
            _check_early_query_writable(request)
            async with request.form() as form:
                kb_raw = form.get("kb", "theory")
                project = str(form.get("project", ""))
                sub_kb_raw = str(form.get("sub_kb", ""))
                auto_sync = str(form.get("auto_sync", "false")).lower() == "true"

                kb = _validate_kb(kb_raw, default="theory")
                root, _ = _resolve_scope_root(
                    active_engine, kb, project, require_writable=True
                )
                sub_kb = _sanitize_sub_kb(sub_kb_raw)
                dest_dir = _assert_within_root(root / sub_kb if sub_kb else root, root)
                dest_dir.mkdir(parents=True, exist_ok=True)

                uploads = form.getlist("files")
                if not uploads:
                    return _err("未收到上传文件。")

                steps = [("save", "保存文件")]
                if auto_sync:
                    steps.append(("sync", "解析与向量化入库"))
                task = task_tracker.start_task(
                    "upload",
                    f"导入 {len(uploads)} 份资料",
                    steps=steps,
                    task_id=req_tid,
                    meta={"kb": kb, "project": project, "sub_kb": sub_kb},
                )
                tid = task.task_id
                task_started = True

                saved: list[str] = []
                rejected: list[dict[str, str]] = []
                total_up = len(uploads)
                save_ceiling = 20.0 if auto_sync else 100.0
                for idx_up, item in enumerate(uploads, 1):
                    filename_raw = getattr(item, "filename", "")
                    task_tracker.set_step(
                        tid,
                        "save",
                        detail=f"写入 {idx_up}/{total_up}：{Path(filename_raw).name}",
                        stage_label=f"保存文件 {idx_up}/{total_up}",
                        percent=(idx_up - 0.5) / total_up * save_ceiling,
                        current=idx_up,
                        total=total_up,
                    )
                    try:
                        fname = _safe_filename(filename_raw)
                    except ValueError as exc:
                        rejected.append({"file": filename_raw, "reason": str(exc)})
                        continue
                    dest_path, out_f = _open_unique_file_exclusive(dest_dir, fname)
                    try:
                        with out_f:
                            while True:
                                chunk = await item.read(UPLOAD_CHUNK_BYTES)
                                if not chunk:
                                    break
                                out_f.write(chunk)
                    except BaseException:
                        dest_path.unlink(missing_ok=True)
                        raise
                    saved.append(_canonical_rel_path(dest_path, root))

                sync_report = None
                if auto_sync and saved:
                    task_tracker.set_step(
                        tid,
                        "sync",
                        detail="准备解析并向量化…",
                        stage_label="准备同步入库…",
                        percent=20.0,
                    )
                    sync_cb = _make_sync_cb(tid, 20.0, 100.0, step_id="sync")
                    if kb == "theory":
                        rep = await anyio.to_thread.run_sync(
                            lambda: active_engine.sync_theory(event_cb=sync_cb)
                        )
                    else:
                        rep = await anyio.to_thread.run_sync(
                            lambda: active_engine.sync_primary(
                                project=project, event_cb=sync_cb
                            )
                        )
                    sync_report = rep.to_dict()

                task_tracker.finish_task(
                    tid,
                    summary=f"已导入 {len(saved)} 份" + ("并同步完成" if sync_report else ""),
                    detail=(
                        f"成功保存 {len(saved)} 份"
                        + (f"，跳过 {len(rejected)} 份" if rejected else "")
                    ),
                )
                task_settled = True
                return JSONResponse(
                    {
                        "ok": True,
                        "task_id": tid,
                        "saved": saved,
                        "rejected": rejected,
                        "sync_report": sync_report,
                    }
                )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 403)
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 400, exc=exc)
        finally:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")

    async def api_file_move(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(str(exc), 403)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        project = str(body.get("project", ""))
        rel_path_raw = body.get("rel_path", "")
        target_sub_kb_raw = str(body.get("target_sub_kb", ""))
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            if not isinstance(rel_path_raw, str) or not rel_path_raw.strip():
                return _err("缺少 rel_path 参数")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            src = _assert_within_root(root / rel_in, root)
            if not src.exists() or not src.is_file():
                return _err("源文件不存在", 404)
            old_rel = _canonical_rel_path(src, root)

            target_sub = _sanitize_sub_kb(target_sub_kb_raw)
            dest_dir = _assert_within_root(root / target_sub if target_sub else root, root)
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / src.name
            if dest.resolve() == src.resolve():
                return JSONResponse({"ok": True, "new_rel_path": old_rel})
            if dest.exists():
                return _err(f"目标子库已存在同名文件：{src.name}", 409)

            companions = _find_companions(src)
            if any((dest_dir / comp.name).exists() or (dest_dir / comp.name).is_symlink() for comp in companions):
                return _err("目标子库已存在同名关联文件，请先检查。", 409)
            safe_move(src, dest)
            new_rel = _canonical_rel_path(dest, root)
            active_engine.studio_store.move_annotation(
                kb=kb,
                project=(project if kb == "primary" else ""),
                old_rel=old_rel,
                new_rel=new_rel,
            )
            # Clean old index entry so next sync (or immediate sync) stays crisp
            active_engine.get_store(kb).delete_document_by_source(str(src))

            moved_companions: list[str] = []
            for comp in companions:
                comp_dest = dest_dir / comp.name
                if comp_dest.exists():
                    continue
                comp_old_rel = _canonical_rel_path(comp, root)
                safe_move(comp, comp_dest)
                comp_new_rel = _canonical_rel_path(comp_dest, root)
                active_engine.studio_store.move_annotation(
                    kb=kb,
                    project=(project if kb == "primary" else ""),
                    old_rel=comp_old_rel,
                    new_rel=comp_new_rel,
                )
                active_engine.get_store(kb).delete_document_by_source(str(comp))
                moved_companions.append(comp_new_rel)

            return JSONResponse(
                {
                    "ok": True,
                    "old_rel_path": old_rel,
                    "new_rel_path": new_rel,
                    "moved_companions": moved_companions,
                }
            )
        except PermissionError as exc:
            return _err(str(exc), 403)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_file_trash(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(str(exc), 403)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        project = str(body.get("project", ""))
        rel_path_raw = body.get("rel_path", "")
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            if not isinstance(rel_path_raw, str) or not rel_path_raw.strip():
                return _err("缺少 rel_path 参数")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            target = _assert_within_root(root / rel_in, root)
            if not target.exists() or not target.is_file():
                return _err("文件不存在", 404)
            canonical_rel = _canonical_rel_path(target, root)
            eff_project = project if kb == "primary" else ""
            companions = _find_companions(target)
            trashed_to = move_to_macos_trash(target, trash_dir_override=trash_dir_override)
            active_engine.get_store(kb).delete_document_by_source(str(target))
            active_engine.studio_store.delete_annotation(
                kb=kb, relative_path=canonical_rel, project=eff_project
            )
            trashed_companions: list[str] = []
            for comp in companions:
                comp_rel = _canonical_rel_path(comp, root)
                move_to_macos_trash(comp, trash_dir_override=trash_dir_override)
                active_engine.get_store(kb).delete_document_by_source(str(comp))
                active_engine.studio_store.delete_annotation(
                    kb=kb, relative_path=comp_rel, project=eff_project
                )
                trashed_companions.append(comp_rel)
            trash_label = platform_labels()["trash_name"]
            return JSONResponse(
                {
                    "ok": True,
                    "trashed": canonical_rel,
                    "trashed_companions": trashed_companions,
                    "trash_location": str(trashed_to),
                    "message": f"已安全移入{trash_label}并清理旧索引（可随时在{trash_label}还原）。",
                }
            )
        except PermissionError as exc:
            return _err(str(exc), 403)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_annotations_put(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(str(exc), 400)

        raw_project = body.get("project")
        if raw_project is not None and not isinstance(raw_project, str):
            return _err("project 必须为字符串。")
        project = (raw_project or "").strip() if kb == "primary" else ""

        rel_raw = (
            body.get("relative_path")
            if body.get("relative_path") is not None
            else body.get("rel_path")
        )
        if not isinstance(rel_raw, str) or not rel_raw.strip():
            return _err("缺少有效的 relative_path / rel_path")
        rel_path = normalize_relative_path(rel_raw)
        if not rel_path or ".." in rel_path.split("/"):
            return _err("非法的 relative_path / rel_path")

        tags_raw = body.get("tags")
        if tags_raw is not None:
            if not isinstance(tags_raw, list) or not all(isinstance(t, str) for t in tags_raw):
                return _err("tags 必须为字符串列表。")

        for field_name in ("title", "year_or_date", "author_or_role", "note"):
            val = body.get(field_name)
            if val is not None and not isinstance(val, str):
                return _err(f"{field_name} 必须为字符串。")

        title_val = body.get("title")
        year_or_date = body.get("year_or_date")
        author_or_role = body.get("author_or_role")
        note_val = body.get("note")

        read_status = body.get("read_status")
        if read_status is not None:
            if not isinstance(read_status, str):
                return _err("read_status 必须为字符串。")
            read_status = read_status.strip()
            if read_status and read_status not in VALID_READ_STATUSES:
                return _err(
                    f"无效的 read_status={read_status!r}，允许值：{', '.join(VALID_READ_STATUSES)}"
                )
            read_status = read_status or None

        clean_status = body.get("clean_status")
        if clean_status is not None:
            if not isinstance(clean_status, str):
                return _err("clean_status 必须为字符串。")
            clean_status = clean_status.strip()
            if clean_status and clean_status not in VALID_CLEAN_STATUSES:
                return _err(
                    f"无效的 clean_status={clean_status!r}，允许值：{', '.join(VALID_CLEAN_STATUSES)}"
                )
            clean_status = clean_status or None

        try:
            ann = active_engine.studio_store.upsert_annotation(
                kb=kb,
                project=project,
                relative_path=rel_path,
                title=title_val,
                year_or_date=year_or_date,
                author_or_role=author_or_role,
                tags=tags_raw,
                read_status=read_status,
                clean_status=clean_status,
                note=note_val,
            )
            return JSONResponse({"ok": True, "annotation": ann})
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_subkb_create(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(str(exc), 403)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        project = str(body.get("project", ""))
        sub_kb_raw = str(body.get("sub_kb", ""))
        description = str(body.get("description", ""))
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            sub_kb = _sanitize_sub_kb(sub_kb_raw)
            if not sub_kb:
                return _err("子知识库名称不能为空。")
            target_dir = _assert_within_root(root / sub_kb, root)
            target_dir.mkdir(parents=True, exist_ok=True)
            setting = active_engine.studio_store.upsert_sub_kb_setting(
                kb=kb,
                project=(project if kb == "primary" else ""),
                sub_kb=sub_kb,
                description=description,
            )
            return JSONResponse({"ok": True, "sub_kb": sub_kb, "setting": setting})
        except PermissionError as exc:
            return _err(str(exc), 403)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_subkb_settings_put(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(str(exc), 400)
        project = str(body.get("project", "")) if kb == "primary" else ""
        try:
            sub_kb = _sanitize_sub_kb(str(body.get("sub_kb", "")))
            if not sub_kb:
                return _err("缺少 sub_kb")
            desc_raw = body.get("description")
            if desc_raw is not None and isinstance(desc_raw, (dict, list)):
                return _err("description 必须为文本。")
            setting = active_engine.studio_store.upsert_sub_kb_setting(
                kb=kb,
                project=project,
                sub_kb=sub_kb,
                description=str(desc_raw) if desc_raw is not None else None,
            )
            return JSONResponse({"ok": True, "setting": setting})
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_subkb_rename(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(str(exc), 403)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(str(exc), 400)
        project = str(body.get("project", ""))
        try:
            _resolve_scope_root(active_engine, kb, project, require_writable=True)
        except PermissionError as exc:
            return _err(str(exc), 403, exc=exc)
        except ValueError as exc:
            return _err(str(exc), 400, exc=exc)
        try:
            old_sub = _sanitize_sub_kb(str(body.get("old_sub_kb", "")))
            new_sub = _sanitize_sub_kb(str(body.get("new_sub_kb", "")))
        except ValueError as exc:
            return _err(str(exc), 400, exc=exc)
        if not old_sub or not new_sub:
            return _err("原名称和新名称均不能为空。")
        if old_sub == new_sub:
            return _err("新旧子库名称相同。")

        sync_lock = (
            active_engine._theory_sync_lock
            if kb == "theory"
            else active_engine._primary_sync_lock
        )

        def _do_subkb_rename() -> JSONResponse:
            with sync_lock:
                root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
                src_dir = _assert_within_root(root / old_sub, root)
                dst_path = root / new_sub
                _assert_within_root(dst_path, root)
                if not src_dir.exists() or not src_dir.is_dir():
                    return _err("原子库目录不存在", 404)

                is_case_only = False
                if dst_path.exists():
                    try:
                        is_case_only = os.path.samefile(src_dir, dst_path)
                    except OSError:
                        is_case_only = False

                if not is_case_only and is_path_within(dst_path, src_dir):
                    return _err("不能将子库移动到自身内部。", 400)

                new_depth = len(new_sub.split("/"))
                child_depth = _max_subdir_depth(src_dir)
                if new_depth + child_depth > 2:
                    return _err(
                        "该子库内包含二级子目录，移动到目标位置后将超过两级目录限制。",
                        400,
                    )

                if dst_path.exists() and not is_case_only:
                    return _err("目标子库名称已存在", 409)

                dst_path.parent.mkdir(parents=True, exist_ok=True)
                if is_case_only:
                    tmp_dir = (
                        dst_path.parent
                        / f".__rename_tmp_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
                    )
                    safe_move(src_dir, tmp_dir)
                    try:
                        safe_move(tmp_dir, dst_path)
                    except Exception:
                        if tmp_dir.exists() and not src_dir.exists():
                            safe_move(tmp_dir, src_dir)
                        raise
                else:
                    safe_move(src_dir, dst_path)

                eff_project = project if kb == "primary" else ""
                store = active_engine.get_store(kb)
                updated_docs = 0
                if hasattr(store, "rename_sub_kb_references"):
                    updated_docs = store.rename_sub_kb_references(
                        old_sub,
                        new_sub,
                        project=eff_project,
                        old_root=src_dir,
                        new_root=dst_path,
                    )
                active_engine.studio_store.rename_sub_kb_references(
                    kb=kb,
                    old_sub_kb=old_sub,
                    new_sub_kb=new_sub,
                    project=eff_project,
                )
                return JSONResponse(
                    {
                        "ok": True,
                        "old_sub_kb": old_sub,
                        "new_sub_kb": new_sub,
                        "updated_documents": updated_docs,
                    }
                )

        try:
            return await anyio.to_thread.run_sync(_do_subkb_rename)
        except PermissionError as exc:
            return _err(str(exc), 403, exc=exc)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_subkb_delete(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(str(exc), 403)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        project = str(body.get("project", ""))
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            sub_kb = _sanitize_sub_kb(str(body.get("sub_kb", "")))
            if not sub_kb:
                return _err("缺少 sub_kb")
            target_dir = _assert_within_root(root / sub_kb, root)
            if not target_dir.exists() or not target_dir.is_dir():
                return _err("子库目录不存在", 404)
            placeholders: list[Path] = []
            blocking: list[Path] = []
            for entry in target_dir.iterdir():
                if (
                    entry.name in _IGNORABLE_SUBKB_PLACEHOLDERS
                    and entry.is_file()
                    and not entry.is_symlink()
                ):
                    placeholders.append(entry)
                else:
                    blocking.append(entry)
            if blocking:
                return _err("该子库内仍有文件或子文件夹，请先移走文件后再删除空子库。", 409)
            for ph in placeholders:
                ph.unlink(missing_ok=True)
            target_dir.rmdir()
            eff_project = project if kb == "primary" else ""
            cleaned_refs = active_engine.studio_store.delete_sub_kb_references(
                kb=kb, sub_kb=sub_kb, project=eff_project
            )
            return JSONResponse(
                {
                    "ok": True,
                    "deleted_sub_kb": sub_kb,
                    "cleaned_references": cleaned_refs,
                }
            )
        except PermissionError as exc:
            return _err(str(exc), 403)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_project_create(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        raw_name = str(body.get("project", ""))
        apply_template = bool(body.get("apply_template", True))
        try:
            proj = validate_project_name(raw_name)
            with active_engine._primary_sync_lock:
                active_engine.reload_config_if_changed()
                if proj in active_engine.config.mounted_primary_projects:
                    return _err(f"项目「{proj}」已存在。", 409)
                proj_dir = active_engine.config.primary_dir / proj
                try:
                    proj_dir.mkdir(parents=True, exist_ok=False)
                except FileExistsError:
                    return _err(f"项目「{proj}」已存在。", 409)
                created_subs = (
                    active_engine.seed_primary_project_templates(proj) if apply_template else []
                )
            return JSONResponse(
                {
                    "ok": True,
                    "project": proj,
                    "directory": str(proj_dir),
                    "created_sub_kbs": created_subs,
                }
            )
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_project_mount(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        raw_name = str(body.get("project", ""))
        raw_dir = str(body.get("directory", ""))
        if not raw_dir.strip():
            return _err("请提供要挂载的本地文件夹路径。")
        try:
            proj = validate_project_name(raw_name)
        except ValueError as exc:
            return _err(str(exc), 400, exc=exc)

        def _do_mount() -> JSONResponse:
            with active_engine._primary_sync_lock:
                active_engine.reload_config_if_changed()
                internal_dir = active_engine.config.primary_dir / proj
                if internal_dir.exists():
                    return _err(
                        f"已存在同名内部一手项目「{proj}」，不能用外部挂载覆盖，请换用其他项目名称。",
                        409,
                    )
                target = add_mounted_primary_project(
                    active_engine.config.config_path, proj, Path(raw_dir)
                )
                active_engine.reload_config_if_changed()
                return JSONResponse({"ok": True, "project": proj, "directory": str(target)})

        try:
            return await anyio.to_thread.run_sync(_do_mount)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_system_pick_directory(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        prompt = str(body.get("prompt") or "选择要只读挂载的本地文件夹")
        initial_dir = str(body.get("initial_dir") or "")
        picker = directory_picker_override or pick_local_directory_native
        try:
            chosen = await anyio.to_thread.run_sync(
                lambda: picker(prompt=prompt, initial_dir=initial_dir)
            )
            if chosen is None:
                return JSONResponse(
                    {
                        "ok": True,
                        "cancelled": True,
                        "directory": "",
                        "suggested_project": "",
                    }
                )
            resolved = Path(chosen).resolve()
            return JSONResponse(
                {
                    "ok": True,
                    "cancelled": False,
                    "directory": str(resolved),
                    "suggested_project": _suggest_project_name_from_dir(resolved),
                }
            )
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_project_rename(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        raw_old = str(body.get("old_project", "")).strip()
        raw_new = str(body.get("new_project", "")).strip()
        try:
            old_proj = validate_project_name(raw_old)
            new_proj = validate_project_name(raw_new)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

        if old_proj == new_proj:
            return _err("新旧项目名称相同")

        def _do_project_rename() -> JSONResponse:
            with active_engine._primary_sync_lock:
                active_engine.reload_config_if_changed()
                projects = active_engine.config.resolve_primary_projects()
                if old_proj not in projects:
                    return _err("未找到原一手资料项目", 404)

                is_external = old_proj in active_engine.config.mounted_primary_projects
                if is_external:
                    if new_proj in projects or (active_engine.config.primary_dir / new_proj).exists():
                        return _err("目标项目名称已存在", 409)
                    ext_dir = rename_mounted_primary_project(
                        active_engine.config.config_path, old_proj, new_proj
                    )
                    active_engine.reload_config_if_changed()
                    updated_docs = active_engine.primary_store.rename_project_references(
                        old_proj, new_proj
                    )
                    active_engine.studio_store.rename_project_references(old_proj, new_proj)
                    return JSONResponse(
                        {
                            "ok": True,
                            "old_project": old_proj,
                            "new_project": new_proj,
                            "is_external_mount": True,
                            "updated_documents": updated_docs,
                            "directory": str(ext_dir),
                        }
                    )

                primary_root = active_engine.config.primary_dir.resolve()
                src_dir = _assert_within_root(primary_root / old_proj, primary_root)
                dst_path = primary_root / new_proj
                _assert_within_root(dst_path, primary_root)
                if not src_dir.exists() or not src_dir.is_dir():
                    return _err("原一手项目目录不存在", 404)

                if new_proj in active_engine.config.mounted_primary_projects:
                    return _err("目标项目名称或目录已存在", 409)

                is_case_only = False
                if dst_path.exists():
                    try:
                        is_case_only = os.path.samefile(src_dir, dst_path)
                    except OSError:
                        is_case_only = False

                if (new_proj in projects or dst_path.exists()) and not is_case_only:
                    return _err("目标项目名称或目录已存在", 409)

                if is_case_only:
                    tmp_dir = (
                        primary_root
                        / f".__rename_tmp_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
                    )
                    safe_move(src_dir, tmp_dir)
                    try:
                        safe_move(tmp_dir, dst_path)
                    except Exception:
                        if tmp_dir.exists() and not src_dir.exists():
                            safe_move(tmp_dir, src_dir)
                        raise
                else:
                    safe_move(src_dir, dst_path)

                updated_docs = active_engine.primary_store.rename_project_references(
                    old_proj, new_proj, old_root=src_dir, new_root=dst_path
                )
                active_engine.studio_store.rename_project_references(old_proj, new_proj)
                return JSONResponse(
                    {
                        "ok": True,
                        "old_project": old_proj,
                        "new_project": new_proj,
                        "is_external_mount": False,
                        "updated_documents": updated_docs,
                        "directory": str(dst_path),
                    }
                )

        try:
            return await anyio.to_thread.run_sync(_do_project_rename)
        except FileExistsError as exc:
            return _err(str(exc), 409, exc=exc)
        except PermissionError as exc:
            return _err(str(exc), 403, exc=exc)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_project_delete(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        raw_proj = str(body.get("project", "")).strip()
        try:
            proj = validate_project_name(raw_proj)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

        def _do_delete() -> JSONResponse:
            with active_engine._primary_sync_lock:
                active_engine.reload_config_if_changed()
                projects = active_engine.config.resolve_primary_projects()
                if proj not in projects:
                    return _err("未找到要删除的一手资料项目", 404)

                is_external = proj in active_engine.config.mounted_primary_projects
                if is_external:
                    ext_dir = remove_mounted_primary_project(
                        active_engine.config.config_path, proj
                    )
                    active_engine.reload_config_if_changed()
                    deleted_docs = active_engine.primary_store.delete_project_references(proj)
                    active_engine.studio_store.delete_project_references(proj)
                    return JSONResponse(
                        {
                            "ok": True,
                            "project": proj,
                            "is_external_mount": True,
                            "unmounted_directory": str(ext_dir),
                            "trashed_to": "",
                            "deleted_documents": deleted_docs,
                            "message": f"已移除外部挂载项目「{proj}」（原本地文件夹与文件完好保留）",
                        }
                    )

                primary_root = active_engine.config.primary_dir.resolve()
                proj_dir = _assert_within_root(primary_root / proj, primary_root)
                trashed_path: Path | None = None
                if proj_dir.exists():
                    trashed_path = move_to_macos_trash(
                        proj_dir, trash_dir_override=trash_dir_override
                    )
                deleted_docs = active_engine.primary_store.delete_project_references(proj)
                active_engine.studio_store.delete_project_references(proj)
                trash_label = platform_labels()["trash_name"]
                return JSONResponse(
                    {
                        "ok": True,
                        "project": proj,
                        "is_external_mount": False,
                        "unmounted_directory": "",
                        "trashed_to": str(trashed_path) if trashed_path else "",
                        "deleted_documents": deleted_docs,
                        "message": f"已删除一手项目「{proj}」（项目目录已安全移入{trash_label}）",
                    }
                )

        try:
            return await anyio.to_thread.run_sync(_do_delete)
        except PermissionError as exc:
            return _err(str(exc), 403, exc=exc)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_gaps_get(request: Request) -> JSONResponse:
        kb_raw = request.query_params.get("kb")
        if kb_raw is not None and kb_raw.strip():
            try:
                kb_valid = _validate_kb(kb_raw, allow_all=True, default="all")
            except ValueError as exc:
                return _err(str(exc), 400)
            kb = None if kb_valid == "all" else kb_valid
        else:
            kb = None
        project = request.query_params.get("project")
        sub_kb = request.query_params.get("sub_kb")
        status = request.query_params.get("status")
        gaps = active_engine.studio_store.list_gaps(
            kb=kb,
            project=project if project is not None else None,
            sub_kb=sub_kb if sub_kb is not None else None,
            status=None if (not status or status == "all") else status,
        )
        return JSONResponse({"gaps": gaps})

    async def api_gaps_post(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
            raw_src = str(body.get("source", "human")).strip().lower()
            sub_kb_raw = str(body.get("sub_kb", ""))
            sub_kb = _sanitize_sub_kb(sub_kb_raw) if sub_kb_raw.strip() else ""
            raw_proj = body.get("project", "")
            if raw_proj is not None and not isinstance(raw_proj, str):
                return _err("project 必须为字符串。")
            # For theory KB, forcibly clear project to prevent orphan theory gaps.
            eff_project = str(raw_proj or "").strip() if kb == "primary" else ""
            item = active_engine.studio_store.add_gap(
                kb=kb,
                project=eff_project,
                sub_kb=sub_kb,
                title=str(body.get("title", "")),
                note=str(body.get("note", "")),
                priority=str(body.get("priority", "medium")),
                source="ai" if raw_src == "ai" else "human",
            )
            return JSONResponse({"ok": True, "item": item}, status_code=201)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_gaps_patch(request: Request) -> JSONResponse:
        gap_id = int(request.path_params["gap_id"])
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            title_raw = body.get("title")
            note_raw = body.get("note")
            sub_kb_raw = body.get("sub_kb")
            for fname, val in (("title", title_raw), ("note", note_raw), ("sub_kb", sub_kb_raw)):
                if val is not None and isinstance(val, (dict, list)):
                    return _err(f"{fname} 必须为文本。")
            clean_sub = (
                _sanitize_sub_kb(str(sub_kb_raw))
                if (sub_kb_raw is not None and str(sub_kb_raw).strip())
                else ("" if sub_kb_raw is not None else None)
            )
            updated = active_engine.studio_store.update_gap(
                gap_id,
                title=str(title_raw) if title_raw is not None else None,
                note=str(note_raw) if note_raw is not None else None,
                priority=str(body["priority"]) if body.get("priority") is not None else None,
                status=str(body["status"]) if body.get("status") is not None else None,
                sub_kb=clean_sub,
            )
            if not updated:
                return _err("缺口条目不存在", 404)
            return JSONResponse({"ok": True, "item": updated})
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_gaps_delete(request: Request) -> JSONResponse:
        gap_id = int(request.path_params["gap_id"])
        deleted = active_engine.studio_store.delete_gap(gap_id)
        if not deleted:
            return _err("缺口条目不存在", 404)
        return JSONResponse({"ok": True, "deleted_id": gap_id})

    async def api_tasks_list(request: Request) -> JSONResponse:
        return JSONResponse(task_tracker.snapshot())

    async def api_tasks_stream(request: Request) -> StreamingResponse:
        once = request.query_params.get("once") in {"1", "true", "yes"}

        async def _event_gen():
            async with contextlib.aclosing(task_tracker.subscribe()) as stream:
                async for snap in stream:
                    if snap is None:
                        yield ": ping\n\n"
                    else:
                        yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"
                        if once:
                            break
                    if await request.is_disconnected():
                        break

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    async def api_sync(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), allow_all=True, default="all")
        except ValueError as exc:
            return _err(str(exc), 400)
        project = body.get("project") or None
        force = bool(body.get("force", False))
        req_tid = _get_client_task_id(request, body)

        scope_title = (
            "增量同步双库"
            if kb == "all"
            else ("同步理论文献库" if kb == "theory" else f"同步一手项目 {project or ''}".strip())
        )
        task = task_tracker.start_task(
            "sync",
            scope_title,
            steps=[("scan", "扫描文件变动"), ("sync", "解析与向量化入库")],
            task_id=req_tid,
            meta={"kb": kb, "project": project or ""},
        )
        tid = task.task_id
        task_settled = False

        def _do_sync() -> dict[str, Any]:
            res: dict[str, Any] = {}
            if kb == "all":
                cb_t = _make_sync_cb(tid, 2.0, 50.0, step_id="sync")
                cb_p = _make_sync_cb(tid, 50.0, 100.0, step_id="sync")
                res["theory"] = active_engine.sync_theory(
                    force_reindex=force, event_cb=cb_t
                ).to_dict()
                res["primary"] = active_engine.sync_primary(
                    project=project, force_reindex=force, event_cb=cb_p
                ).to_dict()
            elif kb == "theory":
                res["theory"] = active_engine.sync_theory(
                    force_reindex=force,
                    event_cb=_make_sync_cb(tid, 2.0, 100.0, step_id="sync"),
                ).to_dict()
            else:
                res["primary"] = active_engine.sync_primary(
                    project=project,
                    force_reindex=force,
                    event_cb=_make_sync_cb(tid, 2.0, 100.0, step_id="sync"),
                ).to_dict()
            return res

        try:
            report = await anyio.to_thread.run_sync(_do_sync)
            added = sum(r.get("added_count", 0) for r in report.values())
            updated = sum(r.get("updated_count", 0) for r in report.values())
            deleted = sum(r.get("deleted_count", 0) for r in report.values())
            task_tracker.finish_task(
                tid,
                summary=f"同步完成（+{added} / ~{updated} / -{deleted}）",
                detail=f"新增 {added}，更新 {updated}，清理 {deleted}",
            )
            task_settled = True
            return JSONResponse({"ok": True, "task_id": tid, "report": report})
        except Exception as exc:
            task_tracker.fail_task(tid, str(exc))
            task_settled = True
            return _err(str(exc), 400, exc=exc)
        finally:
            if not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")

    async def api_sync_progress(request: Request) -> JSONResponse:
        return JSONResponse(task_tracker.legacy_sync_progress())

    async def api_search(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), allow_all=True, default="theory")
        except ValueError as exc:
            return _err(str(exc), 400)
        query = str(body.get("query", "")).strip()
        mode = str(body.get("mode", "hybrid"))
        raw_top_k = body.get("top_k")
        try:
            top_k = int(raw_top_k) if raw_top_k is not None else 8
        except (TypeError, ValueError, OverflowError):
            return _err("top_k 必须为正整数。")
        if top_k < 1 or isinstance(raw_top_k, bool) or (
            isinstance(raw_top_k, float) and raw_top_k != top_k
        ):
            return _err("top_k 必须为正整数。")
        exact_phrase = body.get("exact_phrase")
        if exact_phrase is not None and not isinstance(exact_phrase, str):
            return _err("精确短语必须为文本。")
        exact_phrase = (exact_phrase or "").strip() or None
        if "rerank" in body:
            rerank_raw = body.get("rerank")
        elif "use_reranker" in body:
            rerank_raw = body.get("use_reranker")
        else:
            rerank_raw = None
        rerank_opt = None if rerank_raw is None else bool(rerank_raw)
        if not query and not exact_phrase:
            return _err("请输入检索词或精确短语。")

        req_tid = _get_client_task_id(request, body)
        use_rr_expected = (
            active_engine.config.reranker.enabled
            if rerank_opt is None
            else bool(rerank_opt)
        ) and bool(query)
        search_steps = [("recall", "向量 + BM25 初筛")]
        if use_rr_expected:
            search_steps.append(("rerank", "本地模型精排"))

        s_task = task_tracker.start_task(
            "search",
            f"检索：{query[:24] or exact_phrase[:24]}",
            steps=search_steps,
            task_id=req_tid,
            show_in_dock=False,
            meta={"kb": kb},
        )
        tid = s_task.task_id
        task_settled = False

        def _search_cb(evt: dict[str, Any]) -> None:
            sub = str(evt.get("substage", ""))
            if sub == "embed_loading":
                task_tracker.set_step(
                    tid,
                    "recall",
                    detail="首次加载向量模型…",
                    stage_label="首次加载本地向量模型…",
                    indeterminate=True,
                )
            elif sub == "query_embedding":
                task_tracker.set_step(
                    tid,
                    "recall",
                    detail="编码检索问句…",
                    stage_label="编码检索问句…",
                    percent=20.0,
                )
            elif sub == "hybrid_recall":
                kb_lbl = "理论库" if evt.get("kb") == "theory" else "一手库"
                task_tracker.set_step(
                    tid,
                    "recall",
                    detail=f"双路混合初筛（{kb_lbl}）…",
                    stage_label=f"双路混合初筛（{kb_lbl}）…",
                    percent=45.0,
                )
            elif sub == "reranker_loading":
                task_tracker.set_step(
                    tid,
                    "rerank",
                    detail="首次加载精排模型…",
                    stage_label="首次加载本地 Reranker 模型…",
                    indeterminate=True,
                )
            elif sub == "reranking":
                done = int(evt.get("done", 0) or 0)
                total = max(1, int(evt.get("total", 0) or 0))
                pct = 55.0 + 45.0 * (done / total)
                task_tracker.set_step(
                    tid,
                    "rerank",
                    detail=f"精排打分 {done}/{total}",
                    stage_label=f"精排打分 {done}/{total}",
                    percent=pct,
                    current=done,
                    total=total,
                )

        timing_info: dict[str, Any] = {
            "embed_ms": 0.0,
            "recall_ms": 0.0,
            "rerank_ms": 0.0,
            "candidates": 0,
            "total_ms": 0.0,
        }

        def _do_search():
            t_start = time.perf_counter()
            if kb == "all":
                t_th: dict[str, Any] = {}
                t_pr: dict[str, Any] = {}
                theory_hits = active_engine.search_theory(
                    query=query,
                    top_k=top_k,
                    topic=None,
                    doc_filter=(body.get("doc_filter") or None),
                    tag=(body.get("tag") or None),
                    mode=mode,
                    exact_phrase=exact_phrase,
                    rerank=rerank_opt,
                    progress_cb=_search_cb,
                    timing_out=t_th,
                )
                primary_hits = active_engine.search_primary(
                    query=query,
                    project=(body.get("project") or None),
                    sub_kb=None,
                    top_k=top_k,
                    doc_filter=(body.get("doc_filter") or None),
                    tag=(body.get("tag") or None),
                    clean_status=(body.get("clean_status") or None),
                    mode=mode,
                    exact_phrase=exact_phrase,
                    rerank=rerank_opt,
                    progress_cb=_search_cb,
                    timing_out=t_pr,
                )
                merged = [*theory_hits, *primary_hits]
                merged.sort(
                    key=lambda h: h.rerank_score if h.rerank_score is not None else h.score,
                    reverse=True,
                )
                timing_info.update(
                    {
                        "embed_ms": round(
                            t_th.get("embed_ms", 0.0) + t_pr.get("embed_ms", 0.0), 1
                        ),
                        "recall_ms": round(
                            t_th.get("recall_ms", 0.0) + t_pr.get("recall_ms", 0.0), 1
                        ),
                        "rerank_ms": round(
                            t_th.get("rerank_ms", 0.0) + t_pr.get("rerank_ms", 0.0), 1
                        ),
                        "candidates": int(t_th.get("candidates", 0))
                        + int(t_pr.get("candidates", 0)),
                        "total_ms": round((time.perf_counter() - t_start) * 1000.0, 1),
                    }
                )
                return merged[:top_k]
            if kb == "theory":
                return active_engine.search_theory(
                    query=query,
                    top_k=top_k,
                    topic=(body.get("topic") or None),
                    doc_filter=(body.get("doc_filter") or None),
                    tag=(body.get("tag") or None),
                    mode=mode,
                    exact_phrase=exact_phrase,
                    rerank=rerank_opt,
                    progress_cb=_search_cb,
                    timing_out=timing_info,
                )
            return active_engine.search_primary(
                query=query,
                project=(body.get("project") or None),
                sub_kb=(body.get("sub_kb") or None),
                top_k=top_k,
                doc_filter=(body.get("doc_filter") or None),
                tag=(body.get("tag") or None),
                clean_status=(body.get("clean_status") or None),
                mode=mode,
                exact_phrase=exact_phrase,
                rerank=rerank_opt,
                progress_cb=_search_cb,
                timing_out=timing_info,
            )

        try:
            hits = await anyio.to_thread.run_sync(_do_search)
            task_tracker.finish_task(
                tid,
                summary=f"命中 {len(hits)} 条（{timing_info['total_ms']:.0f} ms）",
                meta_update={"timing_ms": timing_info},
            )
            task_settled = True
            return JSONResponse(
                {
                    "ok": True,
                    "task_id": tid,
                    "kb": kb,
                    "reranked": any(h.rerank_score is not None for h in hits),
                    "count": len(hits),
                    "timing_ms": timing_info,
                    "hits": [
                        {
                            "kb": h.kb,
                            "chunk_id": h.chunk_id,
                            "doc_id": h.doc_id,
                            "chunk_index": h.chunk_index,
                            "title": h.title,
                            "author": h.author,
                            "relative_path": h.relative_path,
                            "source_path": h.source_path,
                            "topic": h.topic,
                            "project": h.project,
                            "sub_kb": h.sub_kb,
                            "section": h.section,
                            "location": h.location,
                            "content": h.content,
                            "score": h.score,
                            "vector_score": h.vector_score,
                            "bm25_rank": h.bm25_rank,
                            "rerank_score": h.rerank_score,
                        }
                        for h in hits
                    ],
                }
            )
        except Exception as exc:
            task_tracker.fail_task(tid, str(exc))
            task_settled = True
            return _err(str(exc), 400, exc=exc)
        finally:
            if not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")

    async def api_settings_reranker_put(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        if "enabled" not in body:
            return _err("缺少 enabled 参数")
        enabled = bool(body.get("enabled"))
        try:
            set_reranker_enabled(active_engine.config.config_path, enabled)
            active_engine.reload_config_if_changed()
            if not enabled and hasattr(active_engine.reranker, "unload"):
                active_engine.reranker.unload()
            return JSONResponse(
                {
                    "ok": True,
                    "reranker": {
                        "enabled": active_engine.config.reranker.enabled,
                        "model_name": active_engine.reranker.model_name,
                        "is_loaded_in_memory": active_engine.reranker.is_loaded,
                        "idle_unload_seconds": active_engine.config.reranker.idle_unload_seconds,
                    },
                }
            )
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_settings_llm_get(request: Request) -> JSONResponse:
        active_engine.reload_config_if_changed()
        return JSONResponse(_llm_public_dict())

    async def api_settings_llm_put(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        provider = str(body.get("provider", "deepseek")).strip() or "deepseek"
        base_url = str(body.get("base_url", "")).strip()
        model = str(body.get("model", "")).strip()
        clear_api_key = bool(body.get("clear_api_key", False))
        raw_key = body.get("api_key")
        api_key_arg: str | None
        if raw_key is None:
            api_key_arg = None
        elif isinstance(raw_key, str):
            api_key_arg = raw_key.strip() or None
        else:
            return _err("api_key 必须为字符串。", 400)
        try:
            timeout_sec = _parse_int_param(
                body.get("timeout_seconds"), "timeout_seconds", default=120
            )
            assert timeout_sec is not None
            updated_cfg = set_llm_config(
                active_engine.config.config_path,
                provider=provider,
                base_url=base_url,
                api_key=api_key_arg,
                clear_api_key=clear_api_key,
                model=model,
                timeout_seconds=timeout_sec,
            )
            active_engine.reload_config_if_changed()
            active_engine.config.llm = updated_cfg
            return JSONResponse({"ok": True, "llm": _llm_public_dict(updated_cfg)})
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_settings_llm_test(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        active_engine.reload_config_if_changed()
        cur_llm = active_engine.config.llm
        provider = str(body.get("provider") or cur_llm.provider or "deepseek").strip()
        base_url = str(body.get("base_url") or cur_llm.base_url or "").strip()
        model = str(body.get("model") or cur_llm.model or "").strip()
        raw_key_val = body.get("api_key")
        if raw_key_val is not None and not isinstance(raw_key_val, str):
            return _err("api_key 必须为字符串。", 400)
        raw_key = (raw_key_val or "").strip()
        # Never send the stored key to an endpoint other than the one it was saved for.
        if not raw_key and base_url.rstrip("/") != (cur_llm.base_url or "").strip().rstrip("/"):
            return _err("测试新的接口地址时请重新填写 API Key。")
        final_key = raw_key or cur_llm.api_key
        try:
            timeout_sec = _parse_int_param(
                body.get("timeout_seconds"),
                "timeout_seconds",
                default=(cur_llm.timeout_seconds or 120),
            )
            assert timeout_sec is not None
            probe_cfg = LlmConfig(
                provider=provider,
                base_url=base_url,
                api_key=final_key,
                model=model,
                timeout_seconds=timeout_sec,
            )
            res = await anyio.to_thread.run_sync(
                lambda: test_llm_connection(probe_cfg, transport_fn=llm_transport_override)
            )
            return JSONResponse(res)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_ai_summarize_doc(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(str(exc), 400)
        project = str(body.get("project", "")).strip()
        rel_path_raw = body.get("rel_path", "")
        if not isinstance(rel_path_raw, str) or not rel_path_raw.strip():
            return _err("缺少 rel_path 参数")

        active_engine.reload_config_if_changed()
        llm_cfg = active_engine.config.llm
        if not llm_cfg.is_configured:
            return _err(
                "尚未配置 AI 模型接口，请先在左下角「扩展与设置 → AI 模型接口」中填写 DeepSeek 或 OpenAI 兼容接口。",
                400,
            )

        try:
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            root, _ = _resolve_scope_root(active_engine, kb, project)
            target = _assert_within_root(root / rel_in, root)
            if not target.exists() or not target.is_file():
                return _err("文件不存在", 404)
            rel_path = _canonical_rel_path(target, root)

            eff_proj = project if kb == "primary" else ""
            ann = active_engine.studio_store.get_annotation(
                kb=kb, relative_path=rel_path, project=eff_proj
            )
            store = active_engine.get_store(kb)
            indexed_map = store.get_indexed_documents(
                project=(project if kb == "primary" else None)
            )
            effective_target = target
            if target.suffix.lower() == ".pdf":
                derived_rel = find_valid_derived_text(target, root)
                if derived_rel:
                    effective_target = _assert_within_root(root / derived_rel, root)

            idx_rec = indexed_map.get(str(effective_target.resolve())) or indexed_map.get(
                str(target.resolve())
            )
            excerpt_text = ""
            doc_title = target.stem
            doc_author = ann.get("author_or_role", "")
            sub_kb = Path(rel_path).parent.as_posix()
            if sub_kb == ".":
                sub_kb = ""

            if idx_rec:
                doc_title = str(idx_rec.get("title") or doc_title)
                doc_author = doc_author or str(idx_rec.get("author") or "")
                sub_kb = sub_kb or str(idx_rec.get("sub_kb") or "")
                doc_id = int(idx_rec["doc_id"])
                total_chunks = int(idx_rec.get("chunk_count") or 0)
                ex1 = store.read_document_excerpt(doc_id=doc_id, start_chunk=0, limit=25)
                parts = [c["content"] for c in (ex1 or {}).get("chunks", [])]
                if total_chunks > 25:
                    tail_start = max(25, total_chunks - 10)
                    ex2 = store.read_document_excerpt(
                        doc_id=doc_id, start_chunk=tail_start, limit=10
                    )
                    if ex2 and ex2.get("chunks"):
                        parts.append("[……中略……]")
                        parts.extend(c["content"] for c in ex2["chunks"])
                excerpt_text = "\n\n".join(parts).strip()

            if not excerpt_text:
                if effective_target.suffix.lower() in (".md", ".markdown", ".txt"):
                    excerpt_text = await anyio.to_thread.run_sync(
                        lambda: effective_target.read_text(encoding="utf-8", errors="ignore")
                    )
                else:
                    parsed = await anyio.to_thread.run_sync(parse_document, effective_target)
                    doc_title = parsed.title or doc_title
                    doc_author = doc_author or parsed.author or ""
                    excerpt_text = "\n\n".join(b.text for b in parsed.blocks).strip()

            if not excerpt_text:
                return _err(
                    "该文档暂未提取到可用文本内容（若为扫描件 PDF，请先使用本地 OCR 或 OXR 提取文字）。",
                    400,
                )

            summary = await anyio.to_thread.run_sync(
                lambda: generate_document_summary(
                    llm_cfg,
                    title=doc_title,
                    kb=kb,
                    sub_kb=sub_kb,
                    author=doc_author,
                    year=ann.get("year_or_date", ""),
                    excerpt_text=excerpt_text,
                    transport_fn=llm_transport_override,
                )
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            updated_ann = active_engine.studio_store.upsert_annotation(
                kb=kb,
                project=eff_proj,
                relative_path=rel_path,
                ai_summary=summary,
                ai_summary_model=llm_cfg.model,
                ai_summary_updated_at=now_iso,
            )
            return JSONResponse(
                {
                    "ok": True,
                    "ai_summary": summary,
                    "model": llm_cfg.model,
                    "updated_at": now_iso,
                    "annotation": updated_ann,
                }
            )
        except PermissionError as exc:
            return _err(str(exc), 403, exc=exc)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_ai_analyze_gaps(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), allow_all=True, default="all")
        except ValueError as exc:
            return _err(str(exc), 400)
        project = str(body.get("project", "")).strip()
        sub_kb = str(body.get("sub_kb", "")).strip()
        research_topic = str(body.get("research_topic", "")).strip()

        active_engine.reload_config_if_changed()
        llm_cfg = active_engine.config.llm
        if not llm_cfg.is_configured:
            return _err(
                "尚未配置 AI 模型接口，请先在左下角「扩展与设置 → AI 模型接口」中填写 DeepSeek 或 OpenAI 兼容接口。",
                400,
            )

        try:
            def _prepare_and_analyze() -> dict[str, Any]:
                theory_inv: list[dict[str, Any]] = []
                primary_inv: list[dict[str, Any]] = []

                def _compact_items(raw_files: list[dict[str, Any]]) -> list[dict[str, Any]]:
                    items: list[dict[str, Any]] = []
                    for f in raw_files[:80]:
                        ann = f.get("annotation") or {}
                        snippet = (
                            ann.get("ai_summary")
                            or ann.get("note")
                            or f.get("title")
                            or ""
                        )
                        items.append(
                            {
                                "sub_kb": f.get("sub_kb") or "",
                                "title": f.get("title") or f.get("filename") or "",
                                "filename": f.get("filename") or "",
                                "author": f.get("author_or_role") or f.get("author") or "",
                                "year": f.get("year_or_date") or "",
                                "tags": f.get("tags") or [],
                                "snippet": str(snippet)[:160],
                            }
                        )
                    return items

                if kb in ("all", "theory"):
                    t_files = active_engine.list_live_files(
                        kb="theory",
                        project="",
                        sub_kb=(sub_kb if (kb == "theory" and sub_kb) else None),
                    )
                    theory_inv = _compact_items(t_files)

                eff_proj = project
                if kb in ("all", "primary"):
                    if kb == "primary":
                        p_files = active_engine.list_live_files(
                            kb="primary",
                            project=eff_proj,
                            sub_kb=(sub_kb or None),
                        )
                        primary_inv = _compact_items(p_files)
                    else:
                        projs = active_engine.config.resolve_primary_projects()
                        target_projs = (
                            [eff_proj] if (eff_proj and eff_proj in projs) else list(projs.keys())
                        )
                        all_p: list[dict[str, Any]] = []
                        for p_name in target_projs:
                            all_p.extend(
                                active_engine.list_live_files(
                                    kb="primary", project=p_name, sub_kb=None
                                )
                            )
                        primary_inv = _compact_items(all_p)

                existing_gaps = active_engine.studio_store.list_gaps(
                    kb=(None if kb == "all" else kb),
                    project=(eff_proj if (kb == "primary" and eff_proj) else None),
                    sub_kb=(sub_kb or None),
                )

                scope_parts = []
                if kb == "all":
                    scope_parts.append("双库全局（理论文献库 + 一手资料库）")
                elif kb == "theory":
                    scope_parts.append(f"理论文献库 / {sub_kb or '全部子库'}")
                else:
                    scope_parts.append(f"一手资料库 / {eff_proj or '全部'} / {sub_kb or '全部子库'}")

                analysis = generate_gaps_and_writing_advice(
                    llm_cfg,
                    scope_label="".join(scope_parts),
                    default_kb=("primary" if kb == "primary" else "theory"),
                    default_sub_kb=sub_kb,
                    research_topic=research_topic,
                    theory_inventory=theory_inv,
                    primary_inventory=primary_inv,
                    existing_gaps=existing_gaps,
                    transport_fn=llm_transport_override,
                )
                return active_engine.studio_store.save_ai_report(
                    kb=kb,
                    project=eff_proj,
                    sub_kb=sub_kb,
                    research_topic=research_topic,
                    model=analysis["model"],
                    writing_advice=analysis["writing_advice"],
                    gaps=analysis["gaps"],
                )

            report = await anyio.to_thread.run_sync(_prepare_and_analyze)
            return JSONResponse({"ok": True, "report": report})
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_ai_latest_report(request: Request) -> JSONResponse:
        try:
            kb = _validate_kb(request.query_params.get("kb"), allow_all=True, default="all")
        except ValueError as exc:
            return _err(str(exc), 400)
        project = request.query_params.get("project", "").strip()
        sub_kb = request.query_params.get("sub_kb", "").strip()
        report = active_engine.studio_store.get_latest_ai_report(
            kb=kb, project=project, sub_kb=sub_kb
        )
        return JSONResponse({"ok": True, "report": report})

    async def api_file_oxr_parse(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(str(exc), 403, exc=exc)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        project = str(body.get("project", ""))
        rel_path_raw = body.get("rel_path", "")
        auto_sync = bool(body.get("auto_sync", True))
        batch_pages = body.get("batch_pages")
        printed_page_start = body.get("printed_page_start")
        req_tid = _get_client_task_id(request, body)
        _sanitize_stale_ssl_env()
        task_started = False
        task_settled = False
        tid = ""
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            if not isinstance(rel_path_raw, str) or not rel_path_raw.strip():
                return _err("缺少 rel_path 参数")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            parsed_batch_pages = _parse_int_param(
                batch_pages, "batch_pages", allow_none=True, min_value=1
            )
            parsed_printed_start = _parse_int_param(
                printed_page_start, "printed_page_start", allow_none=True
            )
            target = _assert_within_root(root / rel_in, root)
            if not target.exists() or not target.is_file():
                return _err("PDF 文件不存在", 404)
            if target.suffix.lower() != ".pdf":
                return _err("SoMark OXR 深度解析仅适用于 PDF 文件。")
            rel_path = _canonical_rel_path(target, root)

            steps = [("oxr", "云端 OXR 识别")]
            if auto_sync:
                steps.append(("sync", "向量化入库"))
            task = task_tracker.start_task(
                "oxr",
                f"OXR 解析：{target.name}",
                steps=steps,
                task_id=req_tid,
                meta={"kb": kb, "project": project, "rel_path": rel_path},
            )
            tid = task.task_id
            task_started = True
            oxr_ceiling = 65.0 if auto_sync else 100.0

            def _oxr_cb(evt: dict[str, Any]) -> None:
                sub = str(evt.get("substage", ""))
                b_idx = int(evt.get("batch_index", 0) or 0)
                b_tot = max(1, int(evt.get("total_batches", 1) or 1))
                p_start = int(evt.get("page_start", 0) or 0)
                p_end = int(evt.get("page_end", 0) or 0)
                p_count = int(evt.get("page_count", 0) or 0)
                chars_done = int(evt.get("chunks_done", 0) or 0)
                if sub == "batch_done":
                    frac = b_idx / b_tot
                    label = f"已完成第 {b_idx}/{b_tot} 批 · 累计 {chars_done} 字"
                else:
                    frac = (max(b_idx - 1, 0) + 0.2) / b_tot
                    label = f"云端识别第 {b_idx}/{b_tot} 批 (p.{p_start}-{p_end})…"
                task_tracker.set_step(
                    tid,
                    "oxr",
                    detail=label,
                    stage_label=label,
                    percent=oxr_ceiling * frac,
                    current=b_idx,
                    total=b_tot,
                    meta_update={
                        "file": str(evt.get("file", target.name)),
                        "batch_index": b_idx,
                        "total_batches": b_tot,
                        "page_start": p_start,
                        "page_end": p_end,
                        "page_count": p_count,
                        "chunks_done": chars_done,
                    },
                )

            res = await anyio.to_thread.run_sync(
                lambda: parse_pdf_with_oxr(
                    target,
                    active_engine.config.oxr,
                    batch_pages=parsed_batch_pages,
                    printed_page_start=parsed_printed_start,
                    progress_cb=_oxr_cb,
                    transport_fn=oxr_transport_override,
                )
            )
            output_rel = res.output_md.relative_to(root).as_posix()

            sync_report = None
            if auto_sync:
                task_tracker.set_step(
                    tid,
                    "sync",
                    detail="正在对派生文本切分并向量化…",
                    stage_label="准备向量化入库…",
                    percent=oxr_ceiling,
                )
                sync_cb = _make_sync_cb(tid, oxr_ceiling, 100.0, step_id="sync")
                if kb == "theory":
                    rep = await anyio.to_thread.run_sync(
                        lambda: active_engine.sync_theory(event_cb=sync_cb)
                    )
                else:
                    rep = await anyio.to_thread.run_sync(
                        lambda: active_engine.sync_primary(
                            project=project, event_cb=sync_cb
                        )
                    )
                sync_report = rep.to_dict()

            task_tracker.finish_task(
                tid,
                summary=f"OXR 解析完成（{res.total_pages} 页 · {res.char_count} 字）",
                detail=f"已生成 {output_rel}",
                meta_update={
                    "output_rel_path": output_rel,
                    "kb": kb,
                    "project": project,
                },
            )
            task_settled = True
            return JSONResponse(
                {
                    "ok": True,
                    "task_id": tid,
                    "source_rel_path": rel_path,
                    "output_rel_path": output_rel,
                    "total_pages": res.total_pages,
                    "batches": res.batches,
                    "recognized_batches": res.recognized_batches,
                    "char_count": res.char_count,
                    "endpoint": res.endpoint,
                    "sync_report": sync_report,
                }
            )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 403, exc=exc)
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 400, exc=exc)
        finally:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")

    async def api_file_local_ocr(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(str(exc), 403, exc=exc)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        project = str(body.get("project", ""))
        rel_path_raw = body.get("rel_path", "")
        auto_sync = bool(body.get("auto_sync", True))
        batch_pages = body.get("batch_pages")
        dpi = body.get("dpi")
        printed_page_start = body.get("printed_page_start")
        req_tid = _get_client_task_id(request, body)
        task_started = False
        task_settled = False
        tid = ""
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            if not isinstance(rel_path_raw, str) or not rel_path_raw.strip():
                return _err("缺少 rel_path 参数")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            parsed_dpi = _parse_int_param(dpi, "dpi", default=200, min_value=72, max_value=600)
            parsed_batch_pages = _parse_int_param(
                batch_pages, "batch_pages", default=10, min_value=1
            )
            parsed_printed_start = _parse_int_param(
                printed_page_start, "printed_page_start", allow_none=True
            )
            assert parsed_dpi is not None and parsed_batch_pages is not None
            target = _assert_within_root(root / rel_in, root)
            if not target.exists() or not target.is_file():
                return _err("PDF 文件不存在", 404)
            if target.suffix.lower() != ".pdf":
                return _err("本地离线 OCR 仅适用于 PDF 文件。")
            rel_path = _canonical_rel_path(target, root)

            steps = [("ocr", "本地离线 OCR")]
            if auto_sync:
                steps.append(("sync", "向量化入库"))
            task = task_tracker.start_task(
                "local_ocr",
                f"离线 OCR：{target.name}",
                steps=steps,
                task_id=req_tid,
                meta={"kb": kb, "project": project, "rel_path": rel_path},
            )
            tid = task.task_id
            task_started = True
            ocr_ceiling = 70.0 if auto_sync else 100.0

            def _ocr_cb(evt: dict[str, Any]) -> None:
                sub = str(evt.get("substage", ""))
                b_idx = int(evt.get("batch_index", 0) or 0)
                b_tot = max(1, int(evt.get("total_batches", 1) or 1))
                p_start = int(evt.get("page_start", 0) or 0)
                p_end = int(evt.get("page_end", 0) or 0)
                p_count = int(evt.get("page_count", 0) or 0)
                rec_pages = int(evt.get("recognized_pages", 0) or 0)
                chars_done = int(evt.get("chunks_done", 0) or 0)
                meta_up = {
                    "file": str(evt.get("file", target.name)),
                    "batch_index": b_idx,
                    "total_batches": b_tot,
                    "page_start": p_start,
                    "page_end": p_end,
                    "page_count": p_count,
                    "chunks_done": chars_done,
                }
                if sub == "compiling_vision":
                    task_tracker.set_step(
                        tid,
                        "ocr",
                        detail="首次运行：正在编译本机 macOS Vision OCR 引擎…",
                        stage_label="首次编译 Vision OCR 引擎…",
                        indeterminate=True,
                        meta_update=meta_up,
                    )
                    return
                if sub == "rendering":
                    frac = max(b_idx - 1, 0) / b_tot
                    label = f"渲染第 {b_idx}/{b_tot} 批页面 (p.{p_start}-{p_end})…"
                elif sub == "recognizing":
                    frac = (max(b_idx - 1, 0) + 0.35) / b_tot
                    label = f"离线识别第 {b_idx}/{b_tot} 批 (p.{p_start}-{p_end})…"
                else:
                    frac = b_idx / b_tot
                    label = f"已识别 {rec_pages}/{p_count} 页 · 累计 {chars_done} 字"
                task_tracker.set_step(
                    tid,
                    "ocr",
                    detail=label,
                    stage_label=label,
                    percent=ocr_ceiling * frac,
                    current=rec_pages,
                    total=p_count,
                    meta_update=meta_up,
                )

            res = await anyio.to_thread.run_sync(
                lambda: parse_pdf_with_local_ocr(
                    target,
                    cache_dir=active_engine.config.model_cache_dir,
                    dpi=parsed_dpi,
                    batch_pages=parsed_batch_pages,
                    printed_page_start=parsed_printed_start,
                    progress_cb=_ocr_cb,
                    ocr_images_fn=local_ocr_override,
                )
            )
            output_rel = res.output_md.relative_to(root).as_posix()

            sync_report = None
            if auto_sync:
                task_tracker.set_step(
                    tid,
                    "sync",
                    detail="正在对识别文本切分并向量化…",
                    stage_label="准备向量化入库…",
                    percent=ocr_ceiling,
                )
                sync_cb = _make_sync_cb(tid, ocr_ceiling, 100.0, step_id="sync")
                if kb == "theory":
                    rep = await anyio.to_thread.run_sync(
                        lambda: active_engine.sync_theory(event_cb=sync_cb)
                    )
                else:
                    rep = await anyio.to_thread.run_sync(
                        lambda: active_engine.sync_primary(
                            project=project, event_cb=sync_cb
                        )
                    )
                sync_report = rep.to_dict()

            task_tracker.finish_task(
                tid,
                summary=f"离线 OCR 完成（{res.recognized_pages}/{res.total_pages} 页）",
                detail=f"已生成 {output_rel}",
                meta_update={
                    "output_rel_path": output_rel,
                    "kb": kb,
                    "project": project,
                },
            )
            task_settled = True
            return JSONResponse(
                {
                    "ok": True,
                    "task_id": tid,
                    "source_rel_path": rel_path,
                    "output_rel_path": output_rel,
                    "total_pages": res.total_pages,
                    "recognized_pages": res.recognized_pages,
                    "char_count": res.char_count,
                    "engine": res.engine,
                    "sync_report": sync_report,
                }
            )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 403, exc=exc)
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 400, exc=exc)
        finally:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")

    async def _resolve_pdf_input(
        request: Request,
        *,
        require_writable: bool = False,
    ) -> tuple[Path, str, Path | None, dict[str, Any]]:
        """Return the readable PDF path, original filename, temp path and inputs."""
        if require_writable:
            _check_early_query_writable(request)
        ctype = (request.headers.get("content-type") or "").lower()
        if "multipart/form-data" in ctype:
            async with request.form() as form:
                payload = {k: v for k, v in form.items() if k != "file"}
                if require_writable:
                    kb_chk = _validate_kb(payload.get("kb"), default="theory")
                    proj_chk = str(payload.get("project", ""))
                    _resolve_scope_root(
                        active_engine, kb_chk, proj_chk, require_writable=True
                    )
                upload = form.get("file")
                if upload is not None and hasattr(upload, "read"):
                    orig_name = Path(getattr(upload, "filename", "") or "source.pdf").name
                    if not orig_name.lower().endswith(".pdf"):
                        raise ValueError("仅支持上传 PDF 文件。")
                    tmp_fd, tmp_name = tempfile.mkstemp(prefix="paper_rag_src_", suffix=".pdf")
                    os.close(tmp_fd)
                    tmp_path = Path(tmp_name)
                    try:
                        with tmp_path.open("wb") as out_f:
                            while chunk := await upload.read(UPLOAD_CHUNK_BYTES):
                                out_f.write(chunk)
                    except BaseException:
                        tmp_path.unlink(missing_ok=True)
                        raise
                    return tmp_path, orig_name, tmp_path, payload
                local_raw = str(payload.get("local_path", "")).strip()
                if not local_raw:
                    raise ValueError("请提供本地 PDF 路径或选择 PDF 文件。")
                src = Path(local_raw).expanduser()
                return src, src.name, None, payload

        raw_bytes = await request.body()
        try:
            body = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("请提交有效的 JSON 请求体。") from exc
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象。")
        if require_writable:
            kb_chk = _validate_kb(body.get("kb"), default="theory")
            proj_chk = str(body.get("project", ""))
            _resolve_scope_root(active_engine, kb_chk, proj_chk, require_writable=True)
        local_raw = str(body.get("local_path", "")).strip()
        if not local_raw:
            raise ValueError("请提供 local_path 参数。")
        src = Path(local_raw).expanduser()
        return src, src.name, None, body

    async def api_pdf_inspect_toc(request: Request) -> JSONResponse:
        tmp_cleanup: Path | None = None
        try:
            src_path, source_name, tmp_cleanup, _ = await _resolve_pdf_input(request)
            info = await anyio.to_thread.run_sync(inspect_pdf_toc, src_path)
            return JSONResponse({"ok": True, **info, "filename": source_name})
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)
        finally:
            if tmp_cleanup and tmp_cleanup.exists():
                tmp_cleanup.unlink(missing_ok=True)

    async def api_pdf_slice_import(request: Request) -> JSONResponse:
        tmp_cleanup: Path | None = None
        reserved_dest: Path | None = None
        req_tid = _get_client_task_id(request)
        task_started = False
        task_settled = False
        tid = ""
        try:
            src_path, source_name, tmp_cleanup, payload = await _resolve_pdf_input(
                request, require_writable=True
            )
            if not req_tid and payload.get("task_id"):
                req_tid = str(payload.get("task_id"))
            kb = _validate_kb(payload.get("kb"), default="theory")
            project = str(payload.get("project", ""))
            sub_kb_raw = str(payload.get("sub_kb", ""))
            page_start = _parse_int_param(payload.get("page_start"), "page_start", default=0)
            page_end = _parse_int_param(payload.get("page_end"), "page_end", default=0)
            assert page_start is not None and page_end is not None
            printed_start = _parse_int_param(
                payload.get("printed_page_start"), "printed_page_start", allow_none=True
            )
            auto_sync_val = payload.get("auto_sync", True)
            if isinstance(auto_sync_val, str):
                auto_sync = auto_sync_val.lower() in {"true", "1", "on", "yes"}
            else:
                auto_sync = bool(auto_sync_val)

            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            sub_kb = _sanitize_sub_kb(sub_kb_raw)
            dest_dir = _assert_within_root(root / sub_kb if sub_kb else root, root)
            dest_dir.mkdir(parents=True, exist_ok=True)

            raw_out = str(payload.get("output_name", "")).strip()
            if not raw_out:
                raw_out = f"{Path(source_name).stem}_p{page_start}-{page_end}.pdf"
            elif not raw_out.lower().endswith(".pdf"):
                raw_out = f"{raw_out}.pdf"
            out_name = _safe_filename(raw_out)
            dest_path = _reserve_unique_path(dest_dir, out_name)
            reserved_dest = dest_path

            steps = [("slice", "切分 PDF 与重映射书签")]
            if auto_sync:
                steps.append(("sync", "同步入库"))
            task = task_tracker.start_task(
                "pdf_slice",
                f"切分导入：{dest_path.name}",
                steps=steps,
                task_id=req_tid,
                meta={"kb": kb, "project": project, "sub_kb": sub_kb},
            )
            tid = task.task_id
            task_started = True
            slice_ceiling = 35.0 if auto_sync else 100.0

            def _slice_cb(evt: dict[str, Any]) -> None:
                sub = str(evt.get("substage", ""))
                pct = slice_ceiling * (0.75 if sub == "saving" else 0.3)
                label = (
                    f"写入切分文件 ({evt.get('page_count', 0)} 页)…"
                    if sub == "saving"
                    else f"提取页码 p.{page_start}-{page_end}…"
                )
                task_tracker.set_step(
                    tid, "slice", detail=label, stage_label=label, percent=pct
                )

            slice_info = await anyio.to_thread.run_sync(
                lambda: slice_pdf_pages(
                    src_path,
                    dest_path,
                    page_start=page_start,
                    page_end=page_end,
                    title=dest_path.stem,
                    printed_page_start=printed_start,
                    progress_cb=_slice_cb,
                )
            )
            reserved_dest = None
            saved_rel = _canonical_rel_path(dest_path, root)

            sync_report = None
            if auto_sync:
                task_tracker.set_step(
                    tid,
                    "sync",
                    detail="正在同步切分后的 PDF…",
                    stage_label="同步切分文档…",
                    percent=slice_ceiling,
                )
                sync_cb = _make_sync_cb(tid, slice_ceiling, 100.0, step_id="sync")
                if kb == "theory":
                    rep = await anyio.to_thread.run_sync(
                        lambda: active_engine.sync_theory(event_cb=sync_cb)
                    )
                else:
                    rep = await anyio.to_thread.run_sync(
                        lambda: active_engine.sync_primary(
                            project=project, event_cb=sync_cb
                        )
                    )
                sync_report = rep.to_dict()

            task_tracker.finish_task(
                tid,
                summary=f"切分导入完成（{slice_info['page_count']} 页）",
                detail=f"已保存至 {saved_rel}",
            )
            task_settled = True
            return JSONResponse(
                {
                    "ok": True,
                    "task_id": tid,
                    "saved": saved_rel,
                    **slice_info,
                    "sync_report": sync_report,
                }
            )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 403, exc=exc)
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 400, exc=exc)
        finally:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")
            if reserved_dest is not None:
                reserved_dest.unlink(missing_ok=True)
            if tmp_cleanup and tmp_cleanup.exists():
                tmp_cleanup.unlink(missing_ok=True)

    async def _resolve_ris_input(
        request: Request,
        *,
        require_writable: bool = False,
    ) -> tuple[str, str, Path | None, dict[str, Any], list[tuple[str, Any]], Any]:
        """Extract RIS text, source name, base_dir, payload, uploaded attachment pairs, and form handle."""
        if require_writable:
            _check_early_query_writable(request)
        ctype = (request.headers.get("content-type") or "").lower()
        attachment_pairs: list[tuple[str, Any]] = []
        form_handle: Any = None
        if "multipart/form-data" in ctype:
            form = await request.form(
                max_files=5000, max_fields=5000, max_part_size=16 * 1024 * 1024
            )
            form_handle = form
            try:
                payload = {
                    k: v
                    for k, v in form.items()
                    if k not in {"file", "attachment_files", "attachment_keys"}
                }
                if require_writable:
                    kb_chk = _validate_kb(payload.get("kb"), default="theory")
                    proj_chk = str(payload.get("project", ""))
                    _resolve_scope_root(
                        active_engine, kb_chk, proj_chk, require_writable=True
                    )
                att_files = [f for f in form.getlist("attachment_files") if hasattr(f, "read")]
                att_keys = [str(k) for k in form.getlist("attachment_keys")]
                for idx, up in enumerate(att_files):
                    key = att_keys[idx] if idx < len(att_keys) else (getattr(up, "filename", "") or "")
                    if key:
                        attachment_pairs.append((key, up))

                upload = form.get("file")
                raw_base = str(payload.get("base_dir", "")).strip()
                base_dir = Path(raw_base).expanduser() if raw_base else None
                if upload is not None and hasattr(upload, "read"):
                    orig_name = Path(getattr(upload, "filename", "") or "references.ris").name
                    if Path(orig_name).suffix.lower() not in {".ris", ".txt"}:
                        raise ValueError("仅支持导入 .ris（或 Zotero 导出的 .txt）书目文件。")
                    chunks: list[bytes] = []
                    while True:
                        chunk = await upload.read(UPLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        chunks.append(chunk)
                    ris_text = decode_ris_bytes(b"".join(chunks))
                    if not ris_text.strip():
                        raise ValueError("RIS 文件内容为空。")
                    return ris_text, orig_name, base_dir, payload, attachment_pairs, form_handle
                local_raw = str(payload.get("local_path", "")).strip()
                if not local_raw:
                    raise ValueError("请选择 .ris 文件或输入本地 .ris 路径。")
            except BaseException:
                await form.close()
                raise
        else:
            raw_bytes = await request.body()
            try:
                payload = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError("请提交有效的 JSON 请求体。") from exc
            if not isinstance(payload, dict):
                raise ValueError("请求体必须为 JSON 对象。")
            if require_writable:
                kb_chk = _validate_kb(payload.get("kb"), default="theory")
                proj_chk = str(payload.get("project", ""))
                _resolve_scope_root(active_engine, kb_chk, proj_chk, require_writable=True)
            local_raw = str(payload.get("local_path", "")).strip()
            if not local_raw:
                raise ValueError("请提供 local_path 或上传 .ris 文件。")

        try:
            ris_path = Path(local_raw).expanduser()
            if not ris_path.exists() or not ris_path.is_file():
                raise ValueError(f"未找到 RIS 文件：{ris_path}")
            if ris_path.suffix.lower() not in {".ris", ".txt"}:
                raise ValueError("仅支持导入 .ris（或 Zotero 导出的 .txt）书目文件。")
            ris_text = decode_ris_bytes(ris_path.read_bytes())
            if not ris_text.strip():
                raise ValueError("RIS 文件内容为空。")
            raw_base = str(payload.get("base_dir", "")).strip()
            base_dir = Path(raw_base).expanduser() if raw_base else ris_path.parent
            return ris_text, ris_path.name, base_dir, payload, attachment_pairs, form_handle
        except BaseException:
            if form_handle is not None:
                await form_handle.close()
            raise

    def _parse_bool_flag(val: Any, default: bool = True) -> bool:
        if val is None:
            return default
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.strip().lower() in {"true", "1", "on", "yes"}
        return bool(val)

    def _parse_rel_paths_param(raw_val: Any) -> set[str] | None:
        if raw_val in (None, "", "null"):
            return None
        if isinstance(raw_val, str):
            parsed = json.loads(raw_val)
        else:
            parsed = raw_val
        if isinstance(parsed, list):
            return {str(x) for x in parsed if str(x).strip()}
        return None

    async def api_ris_preview(request: Request) -> JSONResponse:
        form_handle: Any = None
        try:
            ris_text, source_name, base_dir, payload, _, form_handle = await _resolve_ris_input(
                request
            )
            uploaded_rel_paths = _parse_rel_paths_param(payload.get("available_rel_paths"))
            records = await anyio.to_thread.run_sync(
                lambda: parse_ris_text(
                    ris_text, base_dir=base_dir, uploaded_rel_paths=uploaded_rel_paths
                )
            )
            if not records:
                return _err("未能从文件中解析出任何 RIS 文献条目，请确认是否为标准 Zotero RIS 格式。")
            preview_rows = [r.to_preview_dict() for r in records]
            with_att = sum(1 for r in records if r.attachment_status == "found")
            missing_att = sum(1 for r in records if r.attachment_status == "missing")
            no_att = sum(1 for r in records if r.attachment_status == "none")
            return JSONResponse(
                {
                    "ok": True,
                    "source_name": source_name,
                    "base_dir": str(base_dir) if base_dir else "",
                    "total_count": len(records),
                    "with_attachment_count": with_att,
                    "missing_attachment_count": missing_att,
                    "no_attachment_count": no_att,
                    "has_relative_attachments": any(r.has_relative_attachment for r in records),
                    "records": preview_rows,
                }
            )
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)
        finally:
            if form_handle is not None:
                await form_handle.close()

    async def api_ris_import(request: Request) -> JSONResponse:
        req_tid = _get_client_task_id(request)
        task_started = False
        task_settled = False
        tid = ""
        tmp_att_dir: tempfile.TemporaryDirectory[str] | None = None
        form_handle: Any = None
        try:
            (
                ris_text,
                source_name,
                base_dir,
                payload,
                attachment_pairs,
                form_handle,
            ) = await _resolve_ris_input(request, require_writable=True)
            if not req_tid and payload.get("task_id"):
                req_tid = str(payload.get("task_id"))
            kb = _validate_kb(payload.get("kb"), default="theory")
            project = str(payload.get("project", ""))
            sub_kb_raw = str(payload.get("sub_kb", ""))
            create_md_cards = _parse_bool_flag(payload.get("create_md_cards"), default=True)
            auto_sync = _parse_bool_flag(payload.get("auto_sync"), default=True)

            raw_selected = payload.get("selected_indices")
            selected_set: set[int] | None = None
            if raw_selected not in (None, "", "null"):
                if isinstance(raw_selected, str):
                    parsed_sel = json.loads(raw_selected)
                else:
                    parsed_sel = raw_selected
                if isinstance(parsed_sel, list):
                    selected_set = {int(x) for x in parsed_sel}

            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            sub_kb = _sanitize_sub_kb(sub_kb_raw)
            dest_dir = _assert_within_root(root / sub_kb if sub_kb else root, root)

            steps = [("parse", "解析 RIS 条目"), ("import", "导入文献与附件")]
            if auto_sync:
                steps.append(("sync", "向量化入库"))
            task = task_tracker.start_task(
                "ris_import",
                f"Zotero/RIS 导入：{source_name}",
                steps=steps,
                task_id=req_tid,
                meta={"kb": kb, "project": project, "sub_kb": sub_kb},
            )
            tid = task.task_id
            task_started = True
            task_tracker.set_step(
                tid,
                "parse",
                detail=f"正在解析 {source_name}…",
                stage_label="解析 RIS 条目…",
                percent=5.0,
            )

            uploaded_file_map: dict[str, Path] | None = None
            if attachment_pairs:
                tmp_att_dir = tempfile.TemporaryDirectory(prefix="paper_rag_ris_att_")
                tmp_root = Path(tmp_att_dir.name)
                uploaded_file_map = {}
                for idx, (att_key, up) in enumerate(attachment_pairs):
                    safe_base = Path(normalize_rel_key(att_key)).name or f"attachment_{idx}.bin"
                    item_dir = tmp_root / f"{idx:04d}"
                    item_dir.mkdir(parents=True, exist_ok=True)
                    tmp_file = item_dir / safe_base
                    with tmp_file.open("wb") as out_f:
                        while True:
                            chunk = await up.read(UPLOAD_CHUNK_BYTES)
                            if not chunk:
                                break
                            out_f.write(chunk)
                    uploaded_file_map[normalize_rel_key(att_key)] = tmp_file

            records = await anyio.to_thread.run_sync(
                lambda: parse_ris_text(
                    ris_text, base_dir=base_dir, uploaded_file_map=uploaded_file_map
                )
            )
            if not records:
                task_tracker.fail_task(tid, "未能从文件中解析出任何 RIS 文献条目。")
                task_settled = True
                return _err("未能从文件中解析出任何 RIS 文献条目。")

            import_ceiling = 40.0 if auto_sync else 100.0

            def _ris_cb(evt: dict[str, Any]) -> None:
                cur = int(evt.get("current", 0) or 0)
                tot = max(1, int(evt.get("total", 1) or 1))
                title_s = str(evt.get("title", ""))[:36]
                pct = 10.0 + (import_ceiling - 10.0) * (cur / tot)
                label = f"导入文献 {cur}/{tot}"
                task_tracker.set_step(
                    tid,
                    "import",
                    detail=f"{label}：{title_s}" if title_s else label,
                    stage_label=label,
                    percent=pct,
                    current=cur,
                    total=tot,
                )

            result = await anyio.to_thread.run_sync(
                lambda: import_ris_records(
                    records=records,
                    dest_dir=dest_dir,
                    root_dir=root,
                    kb=kb,
                    project=project if kb == "primary" else "",
                    studio_store=active_engine.studio_store,
                    selected_indices=selected_set,
                    create_md_cards=create_md_cards,
                    progress_cb=_ris_cb,
                )
            )

            sync_report = None
            # A duplicate attachment from an older install can gain a title.
            if auto_sync and (result["saved"] or result["skipped_duplicates"]):
                task_tracker.set_step(
                    tid,
                    "sync",
                    detail="正在对导入文献进行向量化…",
                    stage_label="准备向量化入库…",
                    percent=import_ceiling,
                )
                sync_cb = _make_sync_cb(tid, import_ceiling, 100.0, step_id="sync")
                if kb == "theory":
                    rep = await anyio.to_thread.run_sync(
                        lambda: active_engine.sync_theory(event_cb=sync_cb)
                    )
                else:
                    rep = await anyio.to_thread.run_sync(
                        lambda: active_engine.sync_primary(
                            project=project, event_cb=sync_cb
                        )
                    )
                sync_report = rep.to_dict()

            task_tracker.finish_task(
                tid,
                summary=f"RIS 导入完成（{len(result['saved'])} 份）",
                detail=(
                    f"附件 {len(result['imported_attachments'])} · 卡片 {len(result['imported_cards'])}"
                ),
            )
            task_settled = True
            return JSONResponse(
                {
                    "ok": True,
                    "task_id": tid,
                    "source_name": source_name,
                    **result,
                    "sync_report": sync_report,
                }
            )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 403, exc=exc)
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, str(exc))
                task_settled = True
            return _err(str(exc), 400, exc=exc)
        finally:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")
            if tmp_att_dir is not None:
                tmp_att_dir.cleanup()
            if form_handle is not None:
                await form_handle.close()

    async def api_cleaning_overview(request: Request) -> JSONResponse:
        project = request.query_params.get("project") or None
        data = active_engine.cleaning.get_workbench_overview(project=project)
        return JSONResponse(data)

    async def api_clipper_settings(request: Request) -> JSONResponse:
        # This endpoint is limited to explicit same-origin Studio POSTs by the middleware.
        body, error = await _read_json_dict(request)
        if error:
            return error
        action = body.get("action")
        if action == "issue":
            try:
                data = pairing.issue()
            except ValueError as exc:
                return _err(str(exc), 409)
        else:
            if action == "revoke":
                device_id = body.get("id")
                if not isinstance(device_id, str) or not re.fullmatch(r"[a-f0-9]{16}", device_id):
                    return _err("请选择已配对的浏览器。")
                active_engine.studio_store.revoke_clipper(device_id)
            elif action == "cancel":
                pairing.cancel(body.get("challenge"))
            elif action != "status":
                return _err("未知配对操作。")
            data = pairing.status()
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def api_clipper_pair(request: Request) -> JSONResponse:
        if pairing.manual_token():
            return JSONResponse({"error": "请使用管理员口令连接。", "code": "manual_token_required"}, 403)
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return _err("请以 JSON 提交配对码。", 415)
        size = request.headers.get("content-length", "")
        if not re.fullmatch(r"[0-9]{1,4}", size) or int(size) > 512:
            return _err("配对请求大小无效。", 413)
        body, error = await _read_json_dict(request)
        if error:
            return error
        code = body.get("code")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{8}", code):
            return _err("请输入 8 位数字配对码。")
        device = pairing.exchange(code, request.headers["origin"], request.headers.get("user-agent", ""))
        if not device:
            return JSONResponse({"error": "配对码有误或已失效，请核对或在工作台重新生成。"}, 403)
        return JSONResponse({"ok": True, **device})

    async def api_clipper_targets(request: Request) -> JSONResponse:
        active_engine.reload_config_if_changed()
        ov = await anyio.to_thread.run_sync(active_engine.get_studio_overview)
        writable_projects = [
            {
                "project": p["project"],
                "file_count": p.get("file_count", 0),
                "sub_kbs": p.get("sub_kbs", []),
            }
            for p in ov.get("primary", {}).get("projects", [])
            if not p.get("read_only")
        ]
        return JSONResponse(
            {
                "ok": True,
                "app": "个人rag知识库",
                "theory_sub_kbs": ov.get("theory", {}).get("sub_kbs", []),
                "primary_projects": writable_projects,
            }
        )

    async def api_clipper_import(request: Request) -> JSONResponse:
        content_type = request.headers.get("content-type", "").lower()
        kb = "theory"
        project = ""
        sub_kb = ""
        auto_sync = True
        sync_mode = "background"
        local_downloaded_path = ""
        trash_downloaded_source = True
        pdf_bytes: bytes | None = None
        fallback_filename = ""
        meta: dict[str, Any] = {}
        is_snapshot = request.scope["path"] == _SNAPSHOT_PATH

        try:
            _check_early_query_writable(request)
            if is_snapshot:
                size = request.headers.get("content-length", "")
                if content_type.split(";")[0].strip() != "application/json":
                    return _err("网页快照仅接受 JSON。", 415)
                if not re.fullmatch(r"[0-9]{1,8}", size) or int(size) > MAX_REQUEST:
                    return _err("快照超过 8 MiB 或大小未知，未保存。", 413)
            if not is_snapshot and "multipart/form-data" in content_type:
                async with request.form(
                    max_files=10,
                    max_fields=100,
                    max_part_size=200 * 1024 * 1024,
                ) as form:
                    kb = _validate_kb(form.get("kb"), default="theory")
                    project = str(form.get("project", "")).strip()
                    root, _ = _resolve_scope_root(
                        active_engine, kb, project, require_writable=True
                    )
                    sub_kb = str(form.get("sub_kb", "")).strip()
                    auto_sync = str(form.get("auto_sync", "true")).lower() != "false"
                    sync_mode = str(form.get("sync_mode", "background")).strip() or "background"
                    raw_meta = form.get("metadata")
                    if raw_meta:
                        parsed_meta = json.loads(str(raw_meta))
                        if not isinstance(parsed_meta, dict):
                            raise ValueError("metadata 必须为 JSON 对象。")
                        meta = parsed_meta
                    upload_item = form.get("file")
                    if upload_item is not None and hasattr(upload_item, "read"):
                        fallback_filename = str(getattr(upload_item, "filename", "") or "")
                        pdf_bytes = await upload_item.read()
                        if not pdf_bytes:
                            raise ValueError("上传的 PDF 文件内容为空。")
            else:
                body, err = await _read_json_dict(request, allow_empty=True)
                if err is not None:
                    return err
                assert body is not None
                kb = _validate_kb(body.get("kb"), default="theory")
                project = str(body.get("project", "")).strip()
                root, _ = _resolve_scope_root(
                    active_engine, kb, project, require_writable=True
                )
                sub_kb = str(body.get("sub_kb", "")).strip()
                auto_sync = bool(body.get("auto_sync", True))
                sync_mode = str(body.get("sync_mode", "background")).strip() or "background"
                local_downloaded_path = str(body.get("local_downloaded_path", "")).strip()
                trash_downloaded_source = bool(body.get("trash_downloaded_source", True))
                meta = body.get("metadata") if isinstance(body.get("metadata"), dict) else body
                if is_snapshot and (local_downloaded_path or not isinstance(body.get("snapshot"), dict)):
                    return _err("快照请求无效，未保存。")

            if kb not in ("theory", "primary"):
                return _err("仅支持保存至 theory 或 primary 知识库。", 400)

            sub_kb = _sanitize_sub_kb(sub_kb)
            dest_dir = _assert_within_root(root / sub_kb, root) if sub_kb else root

            validated_dl: Path | None = None
            if local_downloaded_path:
                validated_dl = validate_downloads_pdf_path(
                    local_downloaded_path,
                    allowed_downloads_dir=downloads_dir_override,
                )

            raw_authors = meta.get("authors")
            if isinstance(raw_authors, str):
                authors_list = [a.strip() for a in re.split(r"[;；、,]+", raw_authors) if a.strip()]
            elif isinstance(raw_authors, list):
                authors_list = [str(a).strip() for a in raw_authors if str(a).strip()]
            else:
                authors_list = []

            raw_kw = meta.get("keywords")
            if isinstance(raw_kw, str):
                kw_list = [k.strip() for k in re.split(r"[,，;；]+", raw_kw) if k.strip()]
            elif isinstance(raw_kw, list):
                kw_list = [str(k).strip() for k in raw_kw if str(k).strip()]
            else:
                kw_list = []

            if is_snapshot:
                res = await anyio.to_thread.run_sync(
                    lambda: save_snapshot(
                        root=root, dest_dir=dest_dir, kb=kb, project=project if kb == "primary" else "",
                        studio_store=active_engine.studio_store, snapshot=body["snapshot"], metadata=meta,
                    )
                )
            else:
                res = await anyio.to_thread.run_sync(
                    lambda: import_clipped_item(
                        root=root,
                        dest_dir=dest_dir,
                        kb=kb,
                        project=(project if kb == "primary" else ""),
                        studio_store=active_engine.studio_store,
                        title=str(meta.get("title", "")),
                        authors=authors_list,
                        year=str(meta.get("year", "")),
                        journal=str(meta.get("journal", "")),
                        doi=str(meta.get("doi", "")),
                        url=str(meta.get("url", "")),
                        keywords=kw_list,
                        abstract=str(meta.get("abstract", "")),
                        pdf_bytes=pdf_bytes,
                        downloaded_pdf_path=validated_dl,
                        trash_downloaded_source=trash_downloaded_source,
                        trash_fn=lambda p: move_to_macos_trash(
                            p, trash_dir_override=trash_dir_override
                        ),
                        fallback_filename=fallback_filename,
                    )
                )

            sync_report = None
            sync_queued = False
            req_tid = _get_client_task_id(request, meta if isinstance(meta, dict) else None)
            if auto_sync and not res.get("duplicate"):
                if sync_mode == "inline":
                    if kb == "theory":
                        sync_report = (
                            await anyio.to_thread.run_sync(active_engine.sync_theory)
                        ).to_dict()
                    else:
                        sync_report = (
                            await anyio.to_thread.run_sync(
                                lambda: active_engine.sync_primary(project=project)
                            )
                        ).to_dict()
                else:
                    task = task_tracker.start_task(
                        "clipper_import",
                        f"浏览器采集：{res['filename']}",
                        steps=[("sync", "解析与向量化入库")],
                        task_id=req_tid,
                        meta={
                            "kb": kb,
                            "project": project,
                            "sub_kb": sub_kb,
                            "file": res["relative_path"],
                        },
                    )
                    tid = task.task_id
                    sync_cb = _make_sync_cb(tid, 5.0, 100.0, step_id="sync")

                    def _bg_sync() -> None:
                        bg_settled = False
                        try:
                            if kb == "theory":
                                rep = active_engine.sync_theory(event_cb=sync_cb)
                            else:
                                rep = active_engine.sync_primary(
                                    project=project, event_cb=sync_cb
                                )
                            task_tracker.finish_task(
                                tid,
                                summary=f"浏览器采集入库完成（{res['filename']}）",
                                detail=f"新增 {len(rep.added)} · 警告 {len(rep.warnings)}",
                            )
                            bg_settled = True
                        except Exception as exc:
                            task_tracker.fail_task(tid, str(exc))
                            bg_settled = True
                        finally:
                            if not bg_settled:
                                task_tracker.fail_task(tid, "后台同步任务异常中断")

                    try:
                        clipper_sync_executor.submit(_bg_sync)
                    except BaseException as exc:
                        task_tracker.fail_task(tid, f"无法提交后台同步任务：{exc}")
                        raise
                    sync_queued = True
                    req_tid = tid

            return JSONResponse(
                {
                    **res,
                    "kb": kb,
                    "project": project,
                    "sub_kb": sub_kb,
                    "sync_queued": sync_queued,
                    "task_id": req_tid or "",
                    "sync_report": sync_report,
                }
            )
        except PermissionError as exc:
            return _err(str(exc), 403, exc=exc)
        except FileNotFoundError as exc:
            return _err(str(exc), 404, exc=exc)
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    async def api_clipper_reveal_extension(request: Request) -> JSONResponse:
        ext_dir = _resolve_extension_dir()
        if not ext_dir.exists() or not ext_dir.is_dir():
            return _err(f"未找到浏览器插件目录：{ext_dir}", 404)
        try:
            if reveal_handler_override is not None:
                reveal_handler_override(ext_dir)
            else:
                reveal_in_file_manager(ext_dir, mode="open")
            return JSONResponse({"ok": True, "path": str(ext_dir)})
        except Exception as exc:
            return _err(str(exc), 400, exc=exc)

    routes = [
        Route("/", index_page, methods=["GET"]),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/overview", api_overview, methods=["GET"]),
        Route("/api/files", api_files, methods=["GET"]),
        Route("/api/file/preview", api_file_preview, methods=["GET"]),
        Route("/api/file/raw", api_file_raw, methods=["GET"]),
        Route("/api/file/snapshot", api_file_snapshot, methods=["GET"]),
        Route("/api/file/reveal", api_file_reveal, methods=["POST"]),
        Route("/api/file/upload", api_file_upload, methods=["POST"]),
        Route("/api/file/move", api_file_move, methods=["POST"]),
        Route("/api/file/trash", api_file_trash, methods=["POST"]),
        Route("/api/file/oxr-parse", api_file_oxr_parse, methods=["POST"]),
        Route("/api/file/local-ocr", api_file_local_ocr, methods=["POST"]),
        Route("/api/pdf/inspect-toc", api_pdf_inspect_toc, methods=["POST"]),
        Route("/api/pdf/slice-import", api_pdf_slice_import, methods=["POST"]),
        Route("/api/ris/preview", api_ris_preview, methods=["POST"]),
        Route("/api/ris/import", api_ris_import, methods=["POST"]),
        Route("/api/annotations", api_annotations_put, methods=["PUT"]),
        Route("/api/subkb/create", api_subkb_create, methods=["POST"]),
        Route("/api/subkb/settings", api_subkb_settings_put, methods=["PUT"]),
        Route("/api/subkb/rename", api_subkb_rename, methods=["POST"]),
        Route("/api/subkb/delete", api_subkb_delete, methods=["POST"]),
        Route("/api/project/create", api_project_create, methods=["POST"]),
        Route("/api/project/mount", api_project_mount, methods=["POST"]),
        Route("/api/project/rename", api_project_rename, methods=["POST"]),
        Route("/api/project/delete", api_project_delete, methods=["POST"]),
        Route("/api/system/pick-directory", api_system_pick_directory, methods=["POST"]),
        Route("/api/gaps", api_gaps_get, methods=["GET"]),
        Route("/api/gaps", api_gaps_post, methods=["POST"]),
        Route("/api/gaps/{gap_id:int}", api_gaps_patch, methods=["PATCH"]),
        Route("/api/gaps/{gap_id:int}", api_gaps_delete, methods=["DELETE"]),
        Route("/api/tasks", api_tasks_list, methods=["GET"]),
        Route("/api/tasks/stream", api_tasks_stream, methods=["GET"]),
        Route("/api/sync", api_sync, methods=["POST"]),
        Route("/api/sync/progress", api_sync_progress, methods=["GET"]),
        Route("/api/search", api_search, methods=["POST"]),
        Route("/api/settings/reranker", api_settings_reranker_put, methods=["PUT"]),
        Route("/api/settings/llm", api_settings_llm_get, methods=["GET"]),
        Route("/api/settings/llm", api_settings_llm_put, methods=["PUT"]),
        Route("/api/settings/llm/test", api_settings_llm_test, methods=["POST"]),
        Route("/api/ai/summarize-doc", api_ai_summarize_doc, methods=["POST"]),
        Route("/api/ai/analyze-gaps", api_ai_analyze_gaps, methods=["POST"]),
        Route("/api/ai/latest-report", api_ai_latest_report, methods=["GET"]),
        Route("/api/cleaning/overview", api_cleaning_overview, methods=["GET"]),
        Route("/api/settings/clipper", api_clipper_settings, methods=["POST"]),
        Route(_PAIR_PATH, api_clipper_pair, methods=["POST"]),
        Route("/api/clipper/targets", api_clipper_targets, methods=["GET", "POST"]),
        Route("/api/clipper/import", api_clipper_import, methods=["POST"]),
        Route(_SNAPSHOT_PATH, api_clipper_import, methods=["POST"]),
        Route("/api/clipper/reveal-extension", api_clipper_reveal_extension, methods=["POST"]),
    ]

    if WEB_ASSETS_DIR.exists():
        routes.append(
            Mount("/assets", app=_NoCacheStaticFiles(directory=str(WEB_ASSETS_DIR)), name="assets")
        )

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette):
        try:
            yield
        finally:
            clipper_sync_executor.shutdown(wait=False, cancel_futures=True)
            if owns_engine:
                active_engine.close()

    starlette_app = Starlette(routes=routes, lifespan=lifespan)
    starlette_app.state.clipper_sync_executor = clipper_sync_executor
    starlette_app.state.task_tracker = task_tracker
    return _ClipperCorsMiddleware(starlette_app, pairing)


def _ensure_stdio_for_windowless(log_file: Path | None = None) -> None:
    """Ensure sys.stdout/sys.stderr are valid text streams under windowless pythonw.exe."""
    if sys.stdout is not None and sys.stderr is not None:
        return

    stream = None
    if log_file is not None:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            stream = open(log_file, "a", encoding="utf-8", buffering=1)
        except Exception:
            stream = None

    if stream is None:
        stream = open(os.devnull, "w", encoding="utf-8")

    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def main(argv: list[str] | None = None) -> None:
    was_windowless = (sys.stdout is None) or (sys.stderr is None)
    if was_windowless:
        _ensure_stdio_for_windowless(None)

    ensure_utf8_console()
    _sanitize_stale_ssl_env()
    parser = argparse.ArgumentParser(description="Paper RAG Studio local web workbench")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    if was_windowless:
        try:
            cfg.index_dir.mkdir(parents=True, exist_ok=True)
            log_stream = open(
                cfg.index_dir / "studio.log", "a", encoding="utf-8", buffering=1
            )
        except Exception:
            log_stream = None
        if log_stream is not None:
            temp_streams = {
                s
                for s in (sys.stdout, sys.stderr)
                if s is not None and getattr(s, "name", None) == os.devnull
            }
            sys.stdout = log_stream
            sys.stderr = log_stream
            for s in temp_streams:
                try:
                    s.close()
                except Exception:
                    pass

    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    try:
        app = create_app(config=cfg)
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            log_level="warning",
            use_colors=False,
        )
    except Exception:
        logging.exception("Paper RAG Studio backend failed to start")
        raise


if __name__ == "__main__":
    main()
