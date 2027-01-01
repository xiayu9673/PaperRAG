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
import hashlib
import hmac
import secrets
import json
import logging
import mimetypes
import os
import re
import shutil
import sqlite3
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
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import anyio
import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from paper_rag import evidence_order, recognition_guard, sync_locks, source_roles, review_runtime
from paper_rag import backup, materials, scan_pages, evidence_store, page_ocr
from paper_rag.evidence_routes import Evidence
from paper_rag.clipper import _get_dest_lock, import_clipped_item, unpacked_clipper_origin, validate_downloads_pdf_path
from paper_rag.config import (
    MountConflict,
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
from paper_rag.feedback import InputProblem, OperationProblem, document_issue, explain, sync_issues, validate_query
from paper_rag.gap_diagnosis import GapJobs, plan_diagnosis
from paper_rag.indexer import (
    compute_file_sha256,
    source_stamp,
    DualKnowledgeEngine,
    filter_scanned_warnings,
    find_valid_derived_text,
    gap_destination,
)
from paper_rag.llm_client import (
    PROVIDER_PRESETS,
    ModelServiceError,
    model_endpoint,
    generate_document_summary,
    test_llm_connection,
)
from paper_rag.local_ocr import (
    LocalOcrBatch,
    count_effective_ocr_chars,
    get_local_ocr_engine_name,
    is_local_ocr_available,
    locate_batch_page,
    parse_pdf_with_local_ocr,
)
from paper_rag.oxr_client import parse_pdf_with_oxr, recognize_visible_page
from paper_rag.parsers import SUPPORTED_EXTENSIONS, parse_document
from paper_rag.review_text import is_transcript_json_path
from paper_rag.pdf_tools import inspect_pdf_toc, printed_start_hint, slice_pdf_pages
from paper_rag.platform_utils import (
    check_unlinked,
    ensure_utf8_console,
    is_path_within,
    move_to_trash,
    pick_local_directory_native,
    platform_labels,
    reveal_in_file_manager,
    safe_move,
)
from paper_rag.ranking import merge_recall, recall_size
from paper_rag.reading import STALE, focused_reading
from paper_rag.transcription.service import Transcriptions
from paper_rag.review_core import ReviewCore
from paper_rag.review_index import ReviewIndex, passage
from paper_rag.review_jobs import ReviewJobs
from paper_rag.review_eval.service import Evaluations
from paper_rag.consistency.service import Consistency
from paper_rag.privacy.dispatch import Dispatcher
from paper_rag.privacy.service import Board
from paper_rag.consistency.offline import html as consistency_html
from paper_rag.review_routes import review_endpoint
from paper_rag.ris_importer import (
    decode_ris_bytes,
    import_ris_records,
    normalize_rel_key,
    parse_ris_text,
)
from paper_rag.studio_db import (
    VALID_CLEAN_STATUSES,
    VALID_READ_STATUSES,
    is_policy_path,
    normalize_relative_path,
)
from paper_rag import scan_proof
from paper_rag.summary_batch import SummaryBatch, SummarySource, SummaryTargetChanged, summary_revision
from paper_rag.task_tracker import TaskTracker
from paper_rag.web_snapshot import MAX_REQUEST, PAGE_POLICY, read_snapshot, save_snapshot, snapshot_companion
from paper_rag import __version__

logger = logging.getLogger("paper_rag.studio")
# Ensure ES module scripts (.mjs, e.g. vendored PDF.js worker) always serve with a valid JS MIME type on macOS & Windows.
mimetypes.add_type("application/javascript", ".mjs")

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
_SNAPSHOT_PATH = "/api/clipper/snapshot"
_CLIPPER_EXTENSION_PATHS = frozenset({"/api/clipper/targets", "/api/clipper/import", _SNAPSHOT_PATH})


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
    - Only the extension loaded from this installation's directory may use
      Clipper routes. No device registration or saved browser secret is needed.
    """

    def __init__(self, app: Any, extension_dir: Path) -> None:
        self.app = app
        self.clipper_origin = unpacked_clipper_origin(extension_dir)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        origin = ""
        host = ""
        clipper_marker = ""
        seen = set()
        for k, v in scope.get("headers", []):
            key = k.lower()
            if key in (b"host", b"origin", b"x-paperrag-clipper"):
                if key in seen:
                    await JSONResponse({"error": "请求头重复"}, status_code=400)(scope, receive, send)
                    return
                seen.add(key)
            if key == b"origin":
                origin = v.decode("latin-1").strip()
            elif key == b"host":
                host = v.decode("latin-1").strip()
            elif key == b"x-paperrag-clipper":
                clipper_marker = v.decode("latin-1").strip()

        if not _is_valid_host(host):
            resp = JSONResponse({"error": "请从本机桌面打开工作台。"}, status_code=403)
            await resp(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        method = str(scope.get("method", "")).upper()
        same_origin = origin.lower() == f"http://{host.lower()}"

        if path not in _CLIPPER_EXTENSION_PATHS:
            if origin and method in _UNSAFE_METHODS and not same_origin:
                resp = JSONResponse({"error": "请回到本机工作台完成这项操作。"}, status_code=403)
                await resp(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return

        if origin != self.clipper_origin:
            resp = JSONResponse(
                {"error": "请加载当前工作台目录中的采集插件。", "code": "wrong_extension"},
                status_code=403,
            )
            await resp(scope, receive, send)
            return

        cors_headers = {
            "Access-Control-Allow-Origin": self.clipper_origin,
            "Vary": "Origin",
            "Cache-Control": "no-store",
        }
        if method == "OPTIONS":
            resp = Response(status_code=204, headers={
                **cors_headers,
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, X-Task-Id, X-PaperRAG-Clipper",
            })
            await resp(scope, receive, send)
            return
        if clipper_marker != "1":
            resp = JSONResponse(
                {"error": "缺少采集插件标识，请重新加载插件。", "code": "wrong_extension"},
                status_code=403, headers=cors_headers,
            )
            await resp(scope, receive, send)
            return

        async def _send_with_cors(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                hdrs = list(message.get("headers") or [])
                hdrs.extend((k.lower().encode("ascii"), v.encode("ascii")) for k, v in cors_headers.items())
                message = {**message, "headers": hdrs}
            await send(message)

        await self.app(scope, receive, _send_with_cors)


class _LibraryGate:
    """Serialize library transfers against API requests (including streamed responses)."""

    def __init__(self, app, state):
        self.app = app
        self.state = state
        state["busy"] = False
        state["requests"] = 0
        self.records_lock = anyio.Lock()

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (scope["type"] != "http" or not path.startswith("/api/") or
                path in ("/api/health", "/api/tasks", "/api/tasks/stream", "/api/sync/progress")):
            return await self.app(scope, receive, send)
        exclusive = path == "/api/backup/run"
        headers = dict(scope.get("headers", ()))
        client = headers.get(b"x-paperrag-library")
        msg = ""
        if client and client != self.state["id"].encode():
            msg = "已切换资料库。请刷新此窗口后再操作。"
            return await JSONResponse({"error": msg, "user_message": msg, "library_changed": True},
                                      status_code=409)(scope, receive, send)
        elif self.state["busy"] or (exclusive and self.state["requests"]):
            msg = backup.BUSY
        if msg:
            return await JSONResponse({"error":msg, "user_message":msg}, status_code=409)(scope, receive, send)
        self.state["requests"] += 1
        self.state["busy"] = exclusive
        try:
            # Keep a checked export and a simultaneous revoke/move in a defined order.
            guarded = (path.startswith(("/api/evidence/", "/api/review-eval/", "/api/consistency/", "/api/privacy/", "/api/project/", "/api/subkb/", "/api/bibliography/")) or
                       path in ("/api/file/trash", "/api/file/move", "/api/file/scan-citation", "/api/file/scan-proof",
                                "/api/annotations",
                                "/api/review/confirm", "/api/review/publish_item",
                                "/api/review/unconfirm", "/api/review/rebase"))
            guarded = guarded or (path == "/api/gaps" and scope.get("method") == "POST")
            guarded = guarded or path in (
                "/api/transcription/start",
                "/api/transcription/discard",
                "/api/transcription/batch-start",
                "/api/transcription/batch-discard",
                "/api/transcription/segment-start",
                "/api/transcription/crosscheck-start",
                "/api/transcription/crosscheck-assist-run",
                "/api/transcription/bind-audio",
                "/api/transcription/unbind-audio",
            )
            async with self.records_lock if guarded else contextlib.nullcontext():
                await self.app(scope, receive, send)
        finally:
            self.state["requests"] -= 1
            if exclusive:
                self.state["busy"] = False


class _RequestFeedback:
    """Handle unexpected pre-response failures without exposing the exception or a traceback."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def track(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, track)
        except Exception as exc:
            if started:
                # A stream that already sent headers cannot be replaced with another response.
                raise RuntimeError("工作台连接中断，请刷新后重试。") from None
            logger.error("Studio operation failed (%s)", type(exc).__name__)
            msg = explain(exc, "file" if scope["method"] == "GET" else "save")
            await JSONResponse({"error": msg, "user_message": msg}, status_code=500)(scope, receive, send)


def _remove_pdf_upload(path: Path) -> None:
    """An OS lock on a temporary upload must not mask the actual PDF result."""
    for delay in (0, 0.05, 0.2, 0.5):
        if delay:
            time.sleep(delay)
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            continue
        except OSError:
            break
    logger.warning("Could not remove temporary PDF upload")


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
            logger.warning("Ignoring unavailable certificate file for %s", env_key)
            os.environ.pop(env_key, None)


def _find_companions(pdf_path: Path, root: Path) -> list[Path]:
    """Keep an offline page with its Markdown and OCR text with its PDF."""
    page = snapshot_companion(pdf_path)
    if page:
        return [page]
    if pdf_path.suffix.lower() != ".pdf":
        return []
    found: list[Path] = []
    for suffix in (".oxr.md", ".ocr.md"):
        cand = check_unlinked(pdf_path.with_name(f"{pdf_path.stem}{suffix}"), root)
        if cand.is_file():
            found.append(cand)
    return found


def _sanitize_sub_kb(raw: str) -> str:
    cleaned = unicodedata.normalize("NFC", raw.strip().strip("/"))
    if not cleaned:
        return ""
    parts = [p.strip() for p in cleaned.split("/") if p.strip()]
    if len(parts) > 2:
        raise InputProblem("最多可以创建两级子库，请换一个上级子库。", "name")
    for p in parts:
        if p in {".", ".."} or p.startswith(".") or not SAFE_SUBKB_SEGMENT_RE.match(p):
            raise InputProblem("子库名不能以点开头，也不能包含特殊路径符号。请换个名称。", "name")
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
        raise ValueError("请先选择要处理的资料。")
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
            raise InputProblem("找不到这个一手资料项目。请刷新后重新选择。")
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


def _commit_upload(staged: Path, dest_dir: Path, root: Path, filename: str, expected_size, studio, kb, project):
    """Publish a complete file without replacing either a file or a reserved annotation path."""
    check_unlinked(staged, root)
    if expected_size is not None and staged.stat().st_size != expected_size:
        raise OSError("上传未完成")
    base = Path(filename)
    project = project if kb == "primary" else ""
    digest = None
    for index in range(10000):
        name = filename if index == 0 else f"{base.stem}_{index}{base.suffix}"
        target = dest_dir / name
        if target.exists() or target.is_symlink():
            continue
        if target.suffix.lower() == ".pdf" and any(
            target.with_suffix(suffix).exists() for suffix in (".ocr.md", ".oxr.md")
        ):
            continue
        rel = _canonical_rel_path(target, root)
        if studio is not None and studio.occupied_path(kb, project, rel):
            digest = digest or compute_file_sha256(staged)
            if not studio.same_material(kb, project, rel, digest):
                continue
        try:
            # Windows rename and POSIX link both fail on an existing target.
            if os.name == "nt":
                os.rename(staged, target)
            else:
                os.link(staged, target)
        except FileExistsError:
            continue
        return target
    raise FileExistsError(filename)


def _save_theory_pdf(root: Path, dest_dir: Path, filename: str, stream, studio=None) -> tuple[Path, bool]:
    """Check only this folder, under the same lock as the clipper. Never merge different files by name."""
    with _get_dest_lock(dest_dir):
        check_unlinked(dest_dir, root)
        size = stream.seek(0, os.SEEK_END)
        stream.seek(0)
        digest = None
        for candidate in dest_dir.iterdir():
            if candidate.name.startswith(".") or candidate.suffix.lower() != ".pdf" or candidate.is_symlink():
                continue
            try:
                if not candidate.is_file() or candidate.stat().st_size != size:
                    continue
                if digest is None:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    stream.seek(0)
                if compute_file_sha256(check_unlinked(candidate, root)) == digest:
                    return candidate, True
            except FileNotFoundError:
                continue
        fd, tmp = tempfile.mkstemp(dir=dest_dir, prefix=".import-", suffix=".tmp")
        staged = Path(tmp)
        try:
            with os.fdopen(fd, "wb") as output:
                shutil.copyfileobj(stream, output, UPLOAD_CHUNK_BYTES)
                output.flush()
                os.fsync(output.fileno())
            return _commit_upload(staged, dest_dir, root, filename, size, studio, "theory", ""), False
        finally:
            staged.unlink(missing_ok=True)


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
        dirnames[:] = [d for d in dirnames if not d.startswith(".")
                       and not (Path(dirpath) / d).is_symlink() and not (Path(dirpath) / d).is_junction()]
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
    label = {
        "page_start": "起始页", "page_end": "结束页", "printed_page_start": "原书起始页",
        "batch_pages": "每批页数", "timeout_seconds": "等待时间", "dpi": "识别清晰度",
        "concurrency": "同时处理的份数", "target_count": "目标数量",
    }.get(name, "数值")
    if raw is None or raw == "" or raw == "null":
        if allow_none:
            return None
        if default is not None:
            return default
        raise InputProblem(f"请填写{label}。", name)
    if isinstance(raw, bool) or (isinstance(raw, float) and not raw.is_integer()):
        raise InputProblem(f"{label}请填写整数。", name)
    try:
        val = int(raw)
    except (TypeError, ValueError, OverflowError):
        raise InputProblem(f"{label}请填写整数。", name) from None
    if min_value is not None and val < min_value:
        raise InputProblem(f"{label}不能小于 {min_value}。", name)
    if max_value is not None and val > max_value:
        raise InputProblem(f"{label}不能大于 {max_value}。", name)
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
    privacy_root_override: Path | None = None,
) -> Starlette:
    """Build the Starlette application for Paper RAG Studio."""
    _sanitize_stale_ssl_env()
    owns_engine = engine is None
    active_engine = engine or DualKnowledgeEngine(config or load_config())
    library = {"id": backup.workspace(active_engine.config)}
    from paper_rag.bibliography import Bibliographies
    bibliographies = Bibliographies()
    backup_dirs = set()
    backup_ticket = None
    task_tracker = TaskTracker()
    from paper_rag import sync_jobs
    sync_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="studio-sync")
    review = ReviewCore(active_engine)
    evidence = Evidence(active_engine, review)

    def privacy_service(core, jobs):
        board = Board(core, root=privacy_root_override, downloads=downloads_dir_override,
                      picker=directory_picker_override or pick_local_directory_native)
        return Dispatcher(board, jobs, task_tracker)

    review_index = ReviewIndex(active_engine, review)
    review_jobs = ReviewJobs(active_engine, review, task_tracker, llm_transport_override)
    evaluations = Evaluations(review, review_jobs, task_tracker)
    privacy = privacy_service(review, review_jobs)
    consistency = Consistency(review, review_jobs, task_tracker, privacy.board)
    batches = SummaryBatch(task_tracker)
    ocr_batches = LocalOcrBatch(task_tracker)
    page_reviews = page_ocr.PageReview(local_ocr_override)
    diagnoses = GapJobs(active_engine, task_tracker, llm_transport_override)
    transcriptions = Transcriptions(
        active_engine, task_tracker, _sanitize_sub_kb,
        _safe_filename, _open_unique_file_exclusive,
        directory_picker=directory_picker_override or pick_local_directory_native,
        llm_transport=llm_transport_override,
    )
    clipper_sync_executor = ThreadPoolExecutor(
        max_workers=2,
        thread_name_prefix="paper-rag-clipper-sync",
    )

    def _project_ref(name: str, root: Path) -> str:
        """Bind open forms to the original folder, including after a same-name remount."""
        try:
            stat = root.stat()
            location = (stat.st_dev, stat.st_ino, getattr(stat, "st_birthtime_ns", 0))
        except OSError:
            location = None  # An offline external folder can still be unmounted.
        identity = (name, str(root), location, active_engine.studio_store.project_epoch(name))
        return hashlib.sha256(repr(identity).encode()).hexdigest()[:32]

    def _check_project_write(project, expected):
        root, _ = _resolve_scope_root(active_engine, "primary", project)
        if not expected or expected != _project_ref(project, root):
            raise InputProblem("一手资料项目已切换或重新挂载，请刷新后核对要操作的项目。")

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

            if substage == "bibliography":
                task_tracker.update_task(
                    task_id, stage="sync", stage_label="正在核对期刊题录",
                    detail=f"第 {f_idx} 份 · {short_name}", indeterminate=True,
                    step_id=step_id, meta_update=meta_up,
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

            if substage == "local_ocr":
                file_frac = (f_idx - 1) / f_tot
                if b_tot > 0:
                    file_frac += (min(b_idx, b_tot) / b_tot) * (0.45 / f_tot)
                pct = weight_start + span * file_frac
                page_note = f"（{c_done}/{p_count} 页）" if p_count > 0 else ""
                label = f"本地离线 OCR ({f_idx}/{f_tot}){page_note}"
                task_tracker.set_step(
                    task_id,
                    step_id,
                    detail=f"{short_name} · 本地离线 OCR{page_note}" if short_name else label,
                    stage_label=label,
                    percent=pct,
                    current=c_done,
                    total=p_count,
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

    def _err(problem: str | Exception, status_code: int = 400, *, action: str = "") -> JSONResponse:
        if isinstance(problem, MountConflict):
            status_code = 409
        if isinstance(problem, Exception):
            # Log the category only. Provider responses and local paths can contain sensitive data.
            logger.warning("Studio %s %d (%s)", action or "request", status_code, type(problem).__name__)
            msg = explain(problem, action)
        else:
            msg = problem
        body: dict[str, Any] = {"error": msg, "user_message": msg}
        if isinstance(problem, ModelServiceError):
            body["model_help"] = {"title": problem.title, "advice": problem.advice, "settings": problem.settings}
        if isinstance(problem, InputProblem) and problem.field:
            body["field"] = problem.field
        elif action == "mount" and isinstance(problem, (FileNotFoundError, PermissionError)):
            body["field"] = "directory"
        return JSONResponse(body, status_code=status_code)

    async def _sync_saved(
        kb: str, project: str, saved: list[str], sync_cb: Callable | None = None,
        *, ocr_pair: tuple[Path, Path] | None = None,
    ) -> dict[str, Any]:
        # Files have already been written. A sync exception must not prompt a second upload.
        try:
            options = {"ocr_pair": ocr_pair} if ocr_pair else {}
            if kb == "theory":
                rep = await anyio.to_thread.run_sync(lambda: active_engine.sync_theory(event_cb=sync_cb, **options))
            else:
                rep = await anyio.to_thread.run_sync(
                    lambda: active_engine.sync_primary(project=project, event_cb=sync_cb, **options)
                )
            prefix = f"{project}/" if kb == "primary" else ""
            submitted = {unicodedata.normalize("NFC", prefix + p) for p in saved}
            result = rep.to_dict()
            result["saved_searchable_count"] = len(submitted.intersection(rep.searchable))
            known = {entry["file"] for entry in rep.errors + rep.warnings}
            for path in sorted(submitted - rep.searchable - known):
                result["warnings"].append({"file": path, "warnings": ["未能提取到可检索文本。"]})
            return result
        except Exception as exc:
            prefix = f"{project}/" if kb == "primary" else ""
            return {"kb": kb, "errors": [
                {"file": unicodedata.normalize("NFC", prefix + name), "error": explain(exc, "sync")} for name in saved
            ], "warnings": [], "interrupted": True}

    def _finish(
        tid: str, *, summary: str, detail: str = "", meta_update: dict | None = None,
        issues: list[dict[str, str]] | None = None, notice: str = "",
    ) -> dict[str, Any] | None:
        if issues:
            meta_update = {**(meta_update or {}), "issues": issues}
            summary = notice or "部分内容需要检查"
            detail = "请展开记录，查看每份资料的处理办法。"
        task_tracker.finish_task(tid, summary=summary, detail=detail, meta_update=meta_update)
        return {"message": summary, "issues": issues} if issues else None

    async def _read_json_dict(
        request: Request, *, allow_empty: bool = False
    ) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        raw_bytes = await request.body()
        if not raw_bytes or not raw_bytes.strip():
            if allow_empty:
                return {}, None
            return None, _err("没有读到完整的操作信息。请刷新页面后再试。", 400)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None, _err("没有读到完整的操作信息。请刷新页面后再试。", 400)
        if not isinstance(parsed, dict):
            return None, _err("操作信息不完整。请刷新页面后再试。", 400)
        # Use the identity captured when the form opened, never a later sidebar selection.
        if "project_ref" in parsed and parsed.get("kb") != "theory":
            name = parsed.get("old_project") if request.url.path == "/api/project/rename" else parsed.get("project")
            if not isinstance(name, str) or not name:
                return None, _err("请重新选择一手资料项目。", 400)
            try:
                _check_project_write(name, parsed["project_ref"])
            except (InputProblem, OSError, MountConflict) as exc:
                return None, _err(exc, 409, action="save")
        return parsed, None

    async def index_page(request: Request) -> Response:
        index_html = WEB_ASSETS_DIR / "index.html"
        if not index_html.exists():
            return Response("工作台的界面文件不完整。请重新解压完整安装包，保留原有配置和知识库。", status_code=500, media_type="text/plain")
        html = index_html.read_text(encoding="utf-8")
        html = html.replace("__CURRENT_LIBRARY__", library["id"])
        research_assets = ['<link rel="stylesheet" href="/assets/evidence.css">',
                           '<script src="/assets/evidence.js"></script>']
        for name in ("qualitative.css", "qualitative.js", "comparison.css", "comparison.js",
                     "findings.css", "process.js", "findings.js", "analysis.css", "insights.js", "analysis.js",
                     "curation.css", "curation.js", "arguments.css", "arguments.js", "focus.js",
                     "explore.css", "explore.js", "diagrams.js",
                     "exchange.css", "exchange.js", "independent.js", "cross.js",
                     "workflow.css", "workflow.js", "scan_proof.css", "scan_proof.js", "page_ocr.css", "page_ocr.js", "paper_links.css", "paper_links.js", "research.js"):
            file = WEB_ASSETS_DIR / name
            if file.is_file():
                url = f"/assets/{name}?v={file.stat().st_mtime_ns}"
                research_assets.append(f'<link rel="stylesheet" href="{url}">' if name.endswith(".css")
                                       else f'<script src="{url}"></script>')
        html = html.replace("<!-- evidence-assets -->", "".join(research_assets))
        if active_engine.config.index_dir.parent.name.startswith("restored-"):
            html = html.replace('data-library="', f'data-recovered="{library["id"]}" data-library="', 1)
        html = html.replace("<!-- review-eval-assets -->",
                            '<link rel="stylesheet" href="/assets/review_eval.css">'
                            '<script src="/assets/review_eval.js"></script>')
        html = html.replace("<!-- consistency-assets -->",
                            '<link rel="stylesheet" href="/assets/consistency.css">'
                            '<script src="/assets/consistency.js"></script>')
        html = html.replace("<!-- privacy-assets -->",
                            '<link rel="stylesheet" href="/assets/privacy.css">'
                            '<script src="/assets/privacy.js"></script>')
        for asset in ("sync_jobs.js", "privacy.js", "privacy.css", "consistency.css", "consistency.js", "review_eval.js", "review_eval.css", "review.css", "review_decisions.js", "review.js",
                      "citations.js", "backup.js", "evidence.js", "evidence.css",
                      "bibliography.js", "bibliography.css"):
            file = WEB_ASSETS_DIR / asset
            if file.is_file():
                html = html.replace(f"/assets/{asset}", f"/assets/{asset}?v={file.stat().st_mtime_ns}")
        css_file = WEB_ASSETS_DIR / "styles.css"
        js_file = WEB_ASSETS_DIR / "app.js"
        for asset in ("transcription.js", "transcription.css", "reader.js", "reader.css"):
            file = WEB_ASSETS_DIR / asset
            if file.is_file():
                html = html.replace(f"/assets/{asset}", f"/assets/{asset}?v={file.stat().st_mtime_ns}")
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

    def _clipper_public_dict(request: Request) -> dict[str, Any]:
        ext_dir = _resolve_extension_dir()
        return {
            "endpoint": f"http://127.0.0.1:{request.url.port or 8765}",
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

    def _fallback_host():
        try:
            base = urlsplit(active_engine.config.oxr.base_url)
            return base.netloc if base.scheme == "https" and base.hostname and not base.username and not base.password else ""
        except ValueError:
            return ""

    async def api_overview(request: Request) -> JSONResponse:
        data = await anyio.to_thread.run_sync(lambda: active_engine.get_studio_overview(include_ocr=True))
        for info in data["primary"]["projects"]:
            info["project_ref"] = _project_ref(info["project"], Path(info["directory"]))
        data["llm"] = _llm_public_dict()
        data["clipper"] = _clipper_public_dict(request)
        data["platform"] = platform_labels()
        parsing_cfg = active_engine.config.parsing
        data["local_ocr"] = {
            "fallback_host": _fallback_host(),
            "available": is_local_ocr_available() or local_ocr_override is not None,
            "engine": get_local_ocr_engine_name() or ("Local Offline OCR" if local_ocr_override is not None else ""),
            "auto_enabled": parsing_cfg.auto_local_ocr_enabled,
            "max_pages": parsing_cfg.auto_local_ocr_max_pages,
        }
        return JSONResponse(data)

    def _summary_files(kb, project, sub_kb):
        files = active_engine.list_live_files(kb=kb, project=project, sub_kb=sub_kb)
        if not files:
            return files
        root, _ = _resolve_scope_root(active_engine, kb, project)
        published = review.published_keys() if kb == "primary" else {}
        for item in files:
            rel = item["relative_path"]
            try:
                item["summary_revision"] = summary_revision(
                    root, rel, item.get("derived_text_rel_path"), published.get((project, rel)),
                    item.get("page_revision", "")
                )
            except OSError:
                # A concurrent move should not make the whole file list unavailable.
                item["summary_revision"] = ""
        return files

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

            files = await anyio.to_thread.run_sync(_summary_files, kb, project, sub_kb)
            return JSONResponse({"kb": kb, "project": project, "sub_kb": sub_kb, "files": files})
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_file_preview(request: Request) -> JSONResponse:
        kb_raw = request.query_params.get("kb", "theory")
        project = request.query_params.get("project", "")
        rel_path_raw = request.query_params.get("rel_path", "")
        if not rel_path_raw.strip():
            return _err("请先选择要处理的资料。")
        try:
            kb = _validate_kb(kb_raw, default="theory")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            root, is_ro = _resolve_scope_root(active_engine, kb, project)
            project_ref = _project_ref(project, root) if kb == "primary" else ""
            target = _assert_within_root(root / rel_in, root)
            focused = "chunk_id" in request.query_params
            if not target.exists() or not target.is_file():
                return _err(STALE if focused else "找不到这份文件。请确认文件是否已移动，再刷新列表。", 404)
            rel_path = _canonical_rel_path(target, root)

            ann = active_engine.studio_store.get_annotation(
                kb=kb, relative_path=rel_path, project=(project if kb == "primary" else "")
            )
            store = active_engine.get_store(kb)
            indexed_map = store.get_indexed_documents(
                project=(project if kb == "primary" else None)
            )
            idx_rec = indexed_map.get(str(target))

            focus = None
            if focused:
                if kb == "primary" and request.query_params.get("review_version"):
                    focus = await anyio.to_thread.run_sync(review_index.focus, project, rel_path, request.query_params)
                else:
                    focus = await anyio.to_thread.run_sync(
                        focused_reading, store, target, idx_rec, request.query_params
                    )
                if "offset" in request.query_params:
                    return JSONResponse({"focus": focus})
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
            preview_outline: list[dict[str, Any]] = []
            preview_edition = ""
            preview_readable_stats: dict[str, Any] | None = None
            req_edition = request.query_params.get("edition", "").strip().lower()
            req_full = request.query_params.get("full", "").strip().lower() in ("1", "true", "yes")
            preview_limit = 2_000_000 if req_full else 120_000
            outline_limit = 1200 if req_full else 400
            preview_total_chars = 0
            is_transcript_doc = ext in {".json", ".srt", ".vtt"}

            if preview_kind == "text" and not focused:
                if is_transcript_doc and req_edition != "original":
                    readable_data = await anyio.to_thread.run_sync(
                        review.readable_preview,
                        project if kb == "primary" else "",
                        rel_path,
                        target,
                    )
                    full_text = str(readable_data.get("text") or "")
                    preview_total_chars = len(full_text)
                    preview_outline = [
                        item for item in (readable_data.get("outline") or [])
                        if isinstance(item, dict) and int(item.get("offset", 0)) < preview_limit
                    ][:outline_limit]
                    preview_edition = "readable"
                    preview_readable_stats = readable_data.get("stats")
                    if len(full_text) > preview_limit:
                        preview_text = full_text[:preview_limit]
                        preview_truncated = True
                    else:
                        preview_text = full_text
                else:
                    parsed = await anyio.to_thread.run_sync(parse_document, target)
                    parts: list[str] = []
                    offset = 0
                    prev_section = ""
                    for b in parsed.blocks:
                        if b.section and b.section != prev_section and offset < preview_limit and len(preview_outline) < outline_limit:
                            sec = b.section.strip()
                            if sec:
                                lvl = 0
                                if b.text.startswith("###"):
                                    lvl = 2
                                elif b.text.startswith("##"):
                                    lvl = 1
                                elif sec.startswith(("（", "(")) or re.match(r"^\d+\.\d+\.\d+", sec):
                                    lvl = 2 if re.match(r"^\d+\.\d+\.\d+", sec) else 1
                                elif re.match(r"^\d+\.\d+\b", sec):
                                    lvl = 1
                                preview_outline.append(
                                    {"title": sec[:100], "offset": offset, "level": lvl}
                                )
                                prev_section = b.section
                        parts.append(b.text)
                        offset += len(b.text) + 2
                    full_text = "\n\n".join(parts)
                    preview_total_chars = len(full_text)
                    if len(full_text) > preview_limit:
                        preview_text = full_text[:preview_limit]
                        preview_truncated = True
                    else:
                        preview_text = full_text
                    if is_transcript_doc:
                        preview_edition = "original"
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
            derived_total_chars = 0
            chunks_source_rel = rel_path
            effective_chunk_count = int(idx_rec["chunk_count"]) if idx_rec else 0
            page_state = {}

            if ext == ".pdf":
                if idx_rec and idx_rec.get("source_stamp") == source_stamp(target.stat()):
                    saved = page_ocr.record(active_engine.studio_store.page_ocr_record(
                        kb, project if kb == "primary" else "", rel_path), idx_rec["file_hash"])
                    if saved:
                        page_state = page_ocr.review_summary(
                            saved, page_ocr.warned_pages(raw_warnings, idx_rec["page_count"]), idx_rec["page_count"]
                        )
                cand_oxr = target.with_name(f"{target.stem}.oxr.md")
                if (cand_oxr.exists() and is_path_within(cand_oxr, root)
                        and recognition_guard.matches(cand_oxr, target, active_engine.get_store(kb), project, root)):
                    oxr_derived_rel = cand_oxr.relative_to(root).as_posix()
                cand_ocr = target.with_name(f"{target.stem}.ocr.md")
                if (cand_ocr.exists() and is_path_within(cand_ocr, root)
                        and recognition_guard.matches(cand_ocr, target, active_engine.get_store(kb), project, root)):
                    ocr_derived_rel = cand_ocr.relative_to(root).as_posix()
                derived_text_rel = find_valid_derived_text(target, root, active_engine.get_store(kb), project)
                if derived_text_rel:
                    derived_path = _assert_within_root(root / derived_text_rel, root)
                    derived_text_kind = (
                        "oxr" if derived_text_rel.lower().endswith(".oxr.md") else "ocr"
                    )
                    raw_derived = await anyio.to_thread.run_sync(
                        lambda: derived_path.read_text(encoding="utf-8", errors="ignore")
                    )
                    derived_total_chars = len(raw_derived)
                    if len(raw_derived) > preview_limit:
                        derived_preview_text = raw_derived[:preview_limit]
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
                    "project_ref": project_ref,
                    "filename": target.name,
                    "extension": ext,
                    "source_path": str(target),
                    "read_only": is_ro,
                    "size_bytes": target.stat().st_size,
                    "doc_id": doc_id,
                    "title": ann["title"] or (str(idx_rec["title"]) if idx_rec else target.stem),
                    "page_count": int(idx_rec["page_count"]) if idx_rec else 0,
                    "chunk_count": effective_chunk_count,
                    "page_ocr": page_state,
                    "pdf_revision": idx_rec["file_hash"] if idx_rec and ext == ".pdf" else "",
                    "chunks_source_rel_path": chunks_source_rel,
                    "warning_kind": document_issue(warnings)[0],
                    "warnings": document_issue(warnings)[1],
                    "suppressed_warnings": document_issue(suppressed_warnings)[1],
                    "annotation": ann,
                    "draft_label": (source_roles.LABELS.get(source_roles.basis(rel_path, ann), "")
                                    if kb == "primary" else ""),
                    "draft_hint": (source_roles.basis(rel_path, {"material_kind": ann.get("material_kind")})
                                   if kb == "primary" else ""),
                    "preview_kind": preview_kind,
                    "focus": focus,
                    "preview_text": preview_text,
                    "preview_truncated": preview_truncated,
                    "preview_total_chars": preview_total_chars,
                    "preview_full": req_full,
                    "preview_outline": preview_outline,
                    "preview_edition": preview_edition,
                    "preview_readable_stats": preview_readable_stats,
                    "raw_url": raw_url,
                    "snapshot_url": raw_url.replace("/api/file/raw?", "/api/file/snapshot?", 1)
                    if snapshot_companion(target) else None,
                    "oxr_derived_rel_path": oxr_derived_rel,
                    "ocr_derived_rel_path": ocr_derived_rel,
                    "derived_text_rel_path": derived_text_rel,
                    "derived_text_kind": derived_text_kind,
                    "derived_preview_text": derived_preview_text,
                    "derived_preview_truncated": derived_preview_truncated,
                    "derived_total_chars": derived_total_chars,
                    "vision_ocr_available": is_local_ocr_available(),
                    "local_ocr_engine": get_local_ocr_engine_name(),
                    "oxr_base_url": active_engine.config.oxr.base_url,
                    "oxr_batch_pages": active_engine.config.oxr.batch_pages,
                    "printed_start_hint": await anyio.to_thread.run_sync(printed_start_hint, target)
                    if preview_kind == "pdf" else None,
                    "chunks": chunks_data,
                }
            )
        except PermissionError as exc:
            return _err(exc, 403, action="file")
        except Exception as exc:
            return _err(exc, 400, action="file")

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
            embed = disposition == "inline" and request.query_params.get("embed") == "1"
            frame_ancestors = "'self'" if embed else "'none'"
            return Response(data, media_type="text/html", headers={
                "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(doc.with_suffix('.html').name)}",
                "Content-Security-Policy": f"sandbox; {PAGE_POLICY}; frame-ancestors {frame_ancestors}",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            })
        except PermissionError:
            return _err("无法读取这份快照。请检查文件夹的读取权限。", 403)
        except FileNotFoundError:
            return _err("找不到这份快照。请检查原文和离线网页是否还在同一文件夹。", 404)
        except ValueError as exc:
            return _err(exc, 400, action="file")

    async def api_file_raw(request: Request) -> Response:
        kb_raw = request.query_params.get("kb", "theory")
        project = request.query_params.get("project", "")
        rel_path_raw = request.query_params.get("rel_path", "")
        if not rel_path_raw.strip():
            return _err("请先选择要处理的资料。", 400)
        try:
            kb = _validate_kb(kb_raw, default="theory")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            root, _ = _resolve_scope_root(active_engine, kb, project)
            target = _assert_within_root(root / rel_in, root)
            rel_to_root = target.relative_to(root)
            if any(part.startswith(".") for part in rel_to_root.parts):
                return _err("不允许访问隐藏文件或隐藏目录", 403)
            if not target.exists() or not target.is_file():
                return _err("找不到这份文件。请确认文件是否已移动，再刷新列表。", 404)
            if target.suffix.lower() not in SUPPORTED_EXTENSIONS or (
                target.suffix.lower() == ".json" and not is_transcript_json_path(target)
            ):
                return _err(
                    f"不允许直接读取不支持的文件类型：{target.suffix or '(无后缀)'}",
                    403,
                )
            media = "application/pdf" if target.suffix.lower() == ".pdf" else "application/octet-stream"
            headers = {
                "Cache-Control": "no-store",
                "Content-Disposition": f"inline; filename*=UTF-8''{quote(target.name)}",
                "X-Content-Type-Options": "nosniff",
            }
            return FileResponse(str(target), media_type=media, headers=headers)
        except PermissionError as exc:
            return _err(exc, 403, action="file")
        except Exception as exc:
            return _err(exc, 400, action="file")

    def _backup_folder(body):
        folder = body.get("directory")
        if folder and folder not in backup_dirs:
            raise InputProblem("请重新点选备份文件夹。")
        return folder or None

    async def api_backup_list(request):
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        try:
            cfg = active_engine.config
            folder = _backup_folder(body)
            if body.get("reveal"):
                dest = (check_unlinked(cfg.index_dir.parent / "recordings") if body["reveal"] == "recordings"
                        else backup.folder(cfg, folder))
                if not dest.is_dir():
                    return _err("还没有备份，请先创建。")
                await anyio.to_thread.run_sync(lambda: reveal_in_file_manager(dest, mode="open"))
            data = await anyio.to_thread.run_sync(backup.listing, cfg, folder)
            return JSONResponse(data, headers={"Cache-Control":"no-store"})
        except Exception as exc:
            return _err(exc, action="open")

    def _switch_library(path, digest, mounts, progress, sources=None):
        nonlocal active_engine, owns_engine, review, review_index, review_jobs, batches, diagnoses, evidence
        nonlocal evaluations, consistency, privacy
        cfg = active_engine.config
        if path is None:
            target = backup.previous(cfg)
            if (not target or not all(p.is_dir() for p in (target.theory_dir, target.primary_dir,
                    *target.mounted_primary_projects.values())) or not all(p.is_file() for p in (
                        target.studio_db_path, target.primary_db_path, target.theory_db_path))):
                raise InputProblem("原资料库或挂载目录不可用。请先接好硬盘，再重试。")
            target.resolve_primary_projects()
        else:
            target = backup.unpack(path, digest, cfg, mounts, progress, sources)
        previous_engine, previous_index, close_previous = active_engine, review_index, owns_engine
        try:
            with contextlib.ExitStack() as cleanup:
                # Tests and embedders supplied by an API host retain their own model lifetime.
                injected = dict(embedder=engine.embedder, reranker=engine.reranker) if engine is not None else {}
                new_engine = DualKnowledgeEngine(target, **injected)
                cleanup.callback(new_engine.close)
                core = ReviewCore(new_engine)
                index = ReviewIndex(new_engine, core)
                cleanup.callback(index.close)
                jobs = ReviewJobs(new_engine, core, task_tracker, llm_transport_override)
                new_gaps = GapJobs(new_engine, task_tracker, llm_transport_override)
                new_batches = SummaryBatch(task_tracker)
                sync = bool(path and backup.populate(path, digest, new_engine, progress))
                backup.activate(cfg, target)
                cleanup.pop_all()
        except BaseException:
            if path is not None:
                shutil.rmtree(target.index_dir.parent, ignore_errors=True)
            raise
        active_engine, review, review_index, review_jobs = new_engine, core, index, jobs
        evaluations = Evaluations(review, review_jobs, task_tracker)
        privacy.board.close()
        privacy = privacy_service(review, review_jobs)
        consistency = Consistency(review, review_jobs, task_tracker, privacy.board)
        batches, diagnoses, owns_engine = new_batches, new_gaps, True
        evidence = Evidence(active_engine, review)
        transcriptions.switch(active_engine)
        with page_reviews.lock:
            page_reviews.sessions.clear()
        library["id"] = backup.workspace(target)
        bibliographies.clear()
        task_tracker.clear_recent()
        with contextlib.suppress(Exception):
            previous_index.close()
            if close_previous:
                previous_engine.close()
        return {"switched": True, "sync": sync}

    async def api_backup_run(request):
        nonlocal backup_ticket
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        action = body.get("action")
        titles = {"schedule":"定期备份设置", "create":"备份资料库", "inspect":"检查备份", "restore":"恢复到新副本", "previous":"切回上一个资料库"}
        if request.client and request.client.host not in ("testclient", "127.0.0.1", "::1"):
            return _err("请从本机工作台操作备份。", 403)
        if not isinstance(action, str) or action not in titles or (
                action in ("restore", "previous") and body.get("confirmed") is not True):
            return _err("请检查备份并确认要切换的资料库。")
        if task_tracker.snapshot()["active"] or review_jobs.running or batches.running or ocr_batches.running:
            return _err(backup.BUSY, 409)
        tid = task_tracker.start_task("backup", titles[action], steps=[]).task_id

        def progress(stage, done, total):
            task_tracker.update_task(tid, stage_label=stage, current=done or 0, total=total or 0,
                detail=f"{done} / {total}" if total else "", indeterminate=not total,
                percent=100*done/total if total else None)

        def transfer():
            nonlocal backup_ticket
            active_engine.reload_config_if_changed()
            cfg = active_engine.config
            folder = _backup_folder(body)
            if action == "create":
                audio = body.get("audio")
                if audio and audio not in backup_dirs:
                    raise InputProblem("请重新选择录音文件夹。")
                return backup.create(cfg, folder, progress, light=body.get("light") is True,
                                     include=body.get("include", []), audio=audio)
            if action == "schedule":
                backup.configure(cfg, body.get("days"), body.get("keep"))
                return {}
            if action == "previous":
                backup_ticket = None
                return _switch_library(None, None, None, progress)
            path = backup.selected(cfg, folder, body.get("name"))
            if action == "inspect":
                info = backup.inspect(path, progress)
                ticket = secrets.token_hex(16)
                backup_ticket = ticket, path, info["digest"], time.monotonic()
                return dict(info, ticket=ticket)
            if (not backup_ticket or backup_ticket[0] != body.get("ticket") or backup_ticket[1] != path
                    or time.monotonic() - backup_ticket[3] > 900):
                raise InputProblem("请先重新检查这份备份，再确认恢复。")
            digest = backup_ticket[2]
            mounts = body.get("mounts", {})
            if not isinstance(mounts, dict) or any(v not in backup_dirs for v in mounts.values()):
                raise InputProblem("请为只读项目重新点选资料目录。")
            sources = body.get("sources", {})
            if not isinstance(sources, dict) or any(v not in backup_dirs for v in sources.values()):
                raise InputProblem("请重新点选原件目录。")
            result = _switch_library(path, digest, mounts, progress, sources)
            backup_ticket = None
            return result
        try:
            with anyio.CancelScope(shield=True):
                def guarded_transfer():
                    with sync_jobs.transfer_guard(active_engine):
                        return transfer()
                result = await anyio.to_thread.run_sync(guarded_transfer)
            summary = {"schedule":"定期备份设置已保存", "create":"备份已保存并校验", "inspect":"备份检查通过",
                       "restore":"已切换到恢复的副本，请刷新并同步双库", "previous":"已切回上一个资料库"}[action]
            task_tracker.finish_task(tid, summary=summary, detail=result.get("name", ""))
            return JSONResponse(result, headers={"Cache-Control":"no-store"})
        except Exception as exc:
            if isinstance(exc, (InputProblem, OSError)):
                msg = explain(exc, "save")
            elif action == "create":
                msg = "备份未完成。请检查文件、剩余空间和写入权限后重试。"
            else:
                msg = backup.BAD
            if action in ("restore", "previous"):
                msg = "未切换资料库。" + msg
            logger.warning("Library transfer %s (%s)", action, type(exc).__name__)
            task_tracker.fail_task(tid, msg)
            return _err(msg)

    async def api_evidence(request):
        action = request.path_params["action"]
        if action not in ("bridge", "analysis-bridge", "research/bridge") and request.headers.get("x-paperrag-library") != library["id"]:
            return _err(evidence_store.SCOPE, 409)
        if action.startswith(("qa/exchange/", "qa/panel/", "research/")):
            raw=bytearray()
            async for chunk in request.stream():
                if len(raw)+len(chunk)>(46 if action in ("research/audit","research/paper-preview","research/paper-confirm") else 34)*1024*1024:
                    return _err("文件过大，请缩小材料范围后再试。",413)
                raw.extend(chunk)
            try:
                body=json.loads(raw)
                if not isinstance(body,dict):raise ValueError
            except (ValueError,RecursionError):
                return _err("文件内容不完整，请重新选择。",400)
        else:
            body, err = await _read_json_dict(request)
            if err is not None:
                return err
        try:
            if action.startswith("research/"):
                from paper_rag.research.portal import Portal
                if not hasattr(evidence,"research"):
                    evidence.research = Portal(active_engine,review,review_index)
                result = await anyio.to_thread.run_sync(evidence.research.handle, action[9:], body)
            else:
                result = await anyio.to_thread.run_sync(evidence.handle, action, body)
            if isinstance(result, Response):
                return result
            headers = {"Cache-Control": "no-store"}
            if action == "research/bridge":
                headers["X-PaperRAG-Research"] = "draft-filter"
                headers["X-PaperRAG-Literal"] = "sources-v1"
            return JSONResponse(result, headers=headers)
        except sqlite3.IntegrityError:
            return _err("关联已存在或已失效，请刷新后核对。", 409)
        except Exception as exc:
            if action == "analysis-bridge":
                message = str(exc) if isinstance(exc, InputProblem) else "本次操作未完成。请核对授权、原句版本及回交格式。"
                return JSONResponse({"error": message}, status_code=409)
            if action in ("bridge","research/bridge"):
                return _err("授权或记录已变化，请在研究证据中重新核对。", 403)
            return _err(exc, 409 if isinstance(exc, InputProblem) else 400, action="file")

    async def api_privacy(request):
        local = request.client and request.client.host in ("127.0.0.1", "::1", "testclient")
        if not local or not request.headers.get("origin"):
            return _err("请在本机工作台核对脱敏副本。", 403)
        if request.headers.get("x-paperrag-library") != library["id"]:
            return _err("资料库已切换，请重新打开脱敏工作台。", 409)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            data = await privacy.handle(request.path_params["action"], body)
            return JSONResponse(data, headers={"Cache-Control": "no-store"})
        except InputProblem as exc:
            return _err(exc, 409, action="file")
        except Exception:
            return _err("本次操作未完成。请检查本机凭据、文件权限和当前稿件，再重新打开记录。", 400)

    async def api_consistency(request):
        if request.headers.get("x-paperrag-library") != library["id"]:
            return _err(evidence_store.SCOPE, 409)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        action = request.path_params["action"]
        try:
            data = await consistency.handle(action, body)
            headers = {"Cache-Control": "no-store"}
            if action == "export" and body.get("format") == "html":
                return Response(
                    await anyio.to_thread.run_sync(consistency_html, data),
                    media_type="text/html",
                    headers={**headers, "Content-Disposition": 'attachment; filename="interview-comparison.html"'},
                )
            return JSONResponse(data, headers=headers)
        except InputProblem as exc:
            return _err(exc, 409, action="file")
        except Exception:
            return _err("未能完成跨访谈核对。请核对选稿、版本和当前项目，已保存的记录仍可回放。", 400)

    async def api_review_eval(request):
        if request.headers.get("x-paperrag-library") != library["id"]:
            return _err(evidence_store.SCOPE, 409)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            result = await evaluations.handle(request.path_params["action"], body)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except InputProblem as exc:
            return _err(exc, 409, action="file")
        except Exception:
            return _err("无法完成评测。请核对文稿版本和标注格式后重试。", 400)

    async def api_transcription(request):
        try:
            return await transcriptions.handle(request, library["id"])
        except InputProblem as exc:
            return _err(exc)
        except Exception as exc:
            return _err(exc, action="upload")

    async def api_transcription_bound_audio(request):
        try:
            return await anyio.to_thread.run_sync(
                transcriptions.serve_bound_audio, request, library["id"]
            )
        except InputProblem as exc:
            return _err(exc, 403, action="file")
        except Exception as exc:
            return _err(exc, 400, action="file")

    async def api_review(request):
        return await review_endpoint(active_engine, review, review_index, review_jobs,
                                     _read_json_dict, _err, transcriptions=transcriptions)(request)

    async def api_scan_proof(request: Request) -> JSONResponse:
        if request.headers.get("x-paperrag-library") != library["id"]:
            return _err("请在当前资料库重新打开原图核对。", 409)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            result = await anyio.to_thread.run_sync(scan_proof.inspect, active_engine, body, _resolve_scope_root)
            return JSONResponse(result, headers={"Cache-Control":"no-store"})
        except InputProblem as exc:
            return _err(exc,409,action="file")
        except Exception:
            return _err("无法核对这份资料，请确认原文件仍在、完成同步后重试。",409)

    async def api_scan_citation(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            result = await anyio.to_thread.run_sync(scan_pages.citation, active_engine, body)
            return JSONResponse({"ok": True, **result}, headers={"Cache-Control": "no-store"})
        except PermissionError as exc:
            return _err(exc, 403, action="file")
        except Exception as exc:
            return _err(exc, 400, action="file")

    async def api_scan_cache(request: Request) -> JSONResponse:
        clear = request.method == "POST"
        if clear:
            body, err = await _read_json_dict(request)
            if err is not None:
                return err
            if body.get("clear") is not True:
                return _err("请先确认是否清理影印页缓存。")
        result = await anyio.to_thread.run_sync(scan_pages.PageCache.status, active_engine.studio_store, clear)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    async def api_file_locate_page(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        rel_path_raw = str(body.get("rel_path") or "").strip()
        if not rel_path_raw:
            return _err("请先选择要定位的扫描 PDF。", 400)
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
            project = str(body.get("project") or "")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            root, _ = _resolve_scope_root(active_engine, kb, project)
            target = _assert_within_root(check_unlinked(root / rel_in, root), root)
            rel_to_root = target.relative_to(root)
            if any(part.startswith(".") for part in rel_to_root.parts):
                return _err("不允许访问隐藏文件或隐藏目录", 403)
            if not target.is_file() or target.suffix.lower() != ".pdf":
                return _err("仅支持定位扫描 PDF 的影印页。", 400)
            p_start = int(body.get("page_start") or 0)
            p_end = int(body.get("page_end") or p_start)
            if p_start < 1 or p_end < p_start or (p_end - p_start + 1) > 50:
                return _err("页码范围无效（单次最多定位 50 页批次）。", 400)
            phrase = str(body.get("phrase") or "")[:500]
            snippet = str(body.get("snippet") or "")[:4000]
            result = await anyio.to_thread.run_sync(
                lambda: locate_batch_page(
                    target,
                    page_start=p_start,
                    page_end=p_end,
                    phrase=phrase,
                    snippet=snippet,
                    cache_dir=active_engine.config.model_cache_dir,
                    ocr_images_fn=local_ocr_override,
                    page_cache=scan_pages.PageCache(active_engine.studio_store, kb, project, rel_to_root.as_posix()),
                )
            )
            return JSONResponse({"ok": True, **result})
        except PermissionError as exc:
            return _err(exc, 403, action="file")
        except Exception as exc:
            return _err(exc, 400, action="file")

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
                return _err("文件或文件夹已移动。请刷新后重新选择。", 404)

            if mode not in {"open", "reveal"}:
                return _err("请选择在文件夹中定位或打开原件。")
            if mode == "open" and not target.is_dir() and (
                not target.is_file()
                or target.suffix.lower() not in SUPPORTED_EXTENSIONS
                or (target.suffix.lower() == ".json" and not is_transcript_json_path(target))
            ):
                return _err("这类文件不能直接打开。请先在文件夹中核对。", 403)
            reveal_in_file_manager(target, mode=mode)
            return JSONResponse({"ok": True, "path": str(target)})
        except PermissionError as exc:
            return _err(exc, 403, action="open")
        except Exception as exc:
            return _err(exc, 400, action="open")

    classification_key = secrets.token_bytes(32)

    async def api_material_preview(request: Request) -> JSONResponse:
        """Read the chosen uploads on loopback. Do not write to the project or start a sync."""
        try:
            _check_early_query_writable(request)
            async with request.form() as form:
                project = str(form.get("project", ""))
                root, _ = _resolve_scope_root(active_engine, "primary", project, require_writable=True)
                existing = form.get("rel_path")
                if existing:
                    rel = _prepare_rel_path_for_fs(existing)
                    if any(part.startswith(".") for part in rel.split("/")):
                        raise PermissionError("不能识别隐藏文件或隐藏文件夹中的材料，请选择其他文件。")
                    src = check_unlinked(root / rel, root)
                    if not src.is_file() or not materials.supported(src.name) or is_policy_path(_canonical_rel_path(src, root)):
                        raise InputProblem("请选择当前项目内可识别的文字材料。")
                    with src.open("rb") as stream:
                        info = await anyio.to_thread.run_sync(
                            materials.inspect_upload, classification_key, project, src.name, stream)
                    return JSONResponse({"items":[info]}, headers={"Cache-Control":"no-store"})
                uploads = form.getlist("files")
                if not uploads:
                    raise InputProblem("请选择要识别的文件。")
                rows = []
                for item in uploads:
                    name = _safe_filename(getattr(item, "filename", "") or "")
                    if not materials.supported(name):
                        raise InputProblem("本机识别支持 Word、TXT、Markdown、SRT、VTT 和转写 JSON。")
                    rows.append(await anyio.to_thread.run_sync(
                        materials.inspect_upload, classification_key, project, name, item.file))
                return JSONResponse({"items": rows}, headers={"Cache-Control": "no-store"})
        except PermissionError as exc:
            return _err(exc, 403, action="upload")
        except Exception as exc:
            return _err(exc, 400, action="upload")

    async def _import_decisions(form, uploads, kb, project, root):
        if "classifications" not in form:
            return {}
        if kb != "primary" or form.get("confirmed") != "true":
            raise InputProblem("请先核对材料类型和目标子库，再确认导入。")
        choices = json.loads(str(form["classifications"]))
        if not isinstance(choices, list) or len(choices) != len(uploads):
            raise InputProblem("文件清单已变化，请重新选择。")
        result = {}
        for index, (item, choice) in enumerate(zip(uploads, choices), 1):
            filename = getattr(item, "filename", "") or ""
            if not materials.supported(filename):
                if choice is not None:
                    raise InputProblem("只有访谈或文字材料可使用类型识别。")
                continue
            name = _safe_filename(filename)
            if not isinstance(choice, dict) or not isinstance(choice.get("sub_kb"), str):
                raise InputProblem("请逐份核对材料类型和子库。")
            sub = _sanitize_sub_kb(choice["sub_kb"])
            folder = check_unlinked(root / sub, root)
            kind = materials.validate_kind(choice.get("kind"), sub + "/" + name)
            actual = await anyio.to_thread.run_sync(materials.ticket, classification_key, project, name, item.file)
            expected = choice.get("ticket")
            if not isinstance(expected, str) or not expected.isascii() or not hmac.compare_digest(actual, expected):
                raise InputProblem("文件、项目或后台已变化，请重新识别并确认。")
            result[index] = (folder, kind)
        return result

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
                default_dir = check_unlinked(root / sub_kb if sub_kb else root, root)
                uploads = form.getlist("files")
                if not uploads:
                    return _err("未收到上传文件。")
                decisions = await _import_decisions(form, uploads, kb, project, root)
                if kb == "primary" and "project_ref" in form:
                    _check_project_write(project, form.get("project_ref"))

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
                interviews: list[str] = []
                duplicates: list[str] = []
                rejected: list[dict[str, str]] = []
                total_up = len(uploads)
                save_ceiling = 20.0 if auto_sync else 100.0
                for idx_up, item in enumerate(uploads, 1):
                    filename_raw = getattr(item, "filename", "") or ""
                    display_name = Path(filename_raw.replace("\\", "/")).name or "未命名文件"
                    task_tracker.set_step(
                        tid,
                        "save",
                        detail=f"写入 {idx_up}/{total_up}：{display_name}",
                        stage_label=f"保存文件 {idx_up}/{total_up}",
                        percent=(idx_up - 0.5) / total_up * save_ceiling,
                        current=idx_up,
                        total=total_up,
                    )
                    try:
                        fname = _safe_filename(filename_raw)
                    except ValueError:
                        rejected.append({"file": display_name, "reason": "请检查文件名和格式，支持 PDF、Word、Markdown、TXT、SRT、VTT 及转写 JSON。"})
                        continue
                    try:
                        dest_dir, kind = decisions.get(idx_up, (default_dir, ""))
                        dest_dir = check_unlinked(dest_dir, root)
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        if kb == "theory" and Path(fname).suffix.lower() == ".pdf":
                            dest_path, duplicate = await anyio.to_thread.run_sync(
                                _save_theory_pdf, root, dest_dir, fname, item.file, active_engine.studio_store
                            )
                            (duplicates if duplicate else saved).append(_canonical_rel_path(dest_path, root))
                            continue
                        with tempfile.TemporaryDirectory(dir=dest_dir, prefix=".import-") as tmp:
                            staged, stream = _open_unique_file_exclusive(Path(tmp), fname)
                            with stream as out_f:
                                while chunk := await item.read(UPLOAD_CHUNK_BYTES):
                                    out_f.write(chunk)
                                out_f.flush()
                                await anyio.to_thread.run_sync(os.fsync, out_f.fileno())
                            if Path(fname).suffix.lower() == ".json" and not is_transcript_json_path(staged):
                                rejected.append({
                                    "file": display_name,
                                    "reason": "这份 JSON 不是常见转写格式（支持 Whisper、通义听悟、飞书妙记、讯飞听见及标准分段 JSON）。",
                                })
                                continue
                            if kb == "primary" and "project_ref" in form:
                                _check_project_write(project, form.get("project_ref"))
                            dest_path = _commit_upload(staged, dest_dir, root, fname, item.size,
                                                       active_engine.studio_store, kb, project)
                            if kind:
                                try:
                                    active_engine.studio_store.set_material_kind(
                                        project, _canonical_rel_path(dest_path, root), kind)
                                except BaseException:
                                    dest_path.unlink(missing_ok=True)
                                    raise
                    except OSError as exc:
                        rejected.append({"file": display_name, "reason": explain(exc, "upload")})
                        continue
                    saved.append(_canonical_rel_path(dest_path, root))
                    if kind == "interview":
                        interviews.append(saved[-1])

                sync_report = None
                selected_paths = list(dict.fromkeys(saved + duplicates))
                if auto_sync and selected_paths:
                    task_tracker.set_step(
                        tid,
                        "sync",
                        detail="准备解析并向量化…",
                        stage_label="准备同步入库…",
                        percent=20.0,
                    )
                    sync_cb = _make_sync_cb(tid, 20.0, 100.0, step_id="sync")
                    sync_report = await _sync_saved(kb, project, selected_paths, sync_cb)

                issues = sync_issues(sync_report, project=project, saved=selected_paths)
                sync_count = len({item["file"] for item in issues})
                issues.extend({"file": obj["file"], "reason": obj["reason"], "kind": "skipped"} for obj in rejected)
                skips = f"，跳过 {len(rejected)} 份" if rejected else ""
                if duplicates:
                    skips += f"，同一目录已有 {len(duplicates)} 份重复文献"
                availability = ""
                if sync_report:
                    availability = ("，同步中断" if sync_report.get("interrupted")
                                    else f"，{sync_report['saved_searchable_count']} 份可检索")
                saved_summary = f"已保存 {len(saved)} 份{availability}{skips}"
                feedback = _finish(
                    tid,
                    issues=issues,
                    notice=saved_summary + (f"，{sync_count} 份需要检查" if sync_count else ""),
                    summary=saved_summary,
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
                        "interviews": interviews,
                        "skipped_duplicates": duplicates,
                        "rejected": rejected,
                        "feedback": feedback,
                        "sync_report": sync_report,
                    }
                )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "upload"))
                task_settled = True
            return _err(exc, 403, action="upload")
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "upload"))
                task_settled = True
            return _err(exc, 400, action="upload")
        finally:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")

    @contextlib.contextmanager
    def _mutation_lock(kb):
        local = active_engine._primary_sync_lock if kb == "primary" else active_engine._theory_sync_lock
        # A second Studio must not acquire a new review between uses_material
        # and the move. Only admission is shared, not the long-running job.
        admission = (sync_locks.hold(active_engine.config.index_dir, "admission")
                     if kb == "primary" else contextlib.nullcontext(True))
        with admission as admitted:
            if not admitted:
                yield False
                return
            with sync_locks.mutation_lock(active_engine.config, kb, local) as owns:
                yield owns

    def _project_mutation(project):
        return sync_jobs.project_mutation(active_engine.config, project, active_engine._primary_sync_lock)

    def _change_files(kb, operation, body):
        # Resolve sources, companions and destinations only after both locks.
        try:
            with _mutation_lock(kb) as owns:
                if not owns:
                    return _err(sync_locks.MUTATION_BUSY, 409)
                return operation(kb, body)
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        except Exception as exc:
            return _err(exc, 400, action="save")

    def _classify_primary(project, old_rel, target_sub, kind, ticket):
        # Keep annotation and document paths together. Do not re-parse a private transcript.
        studio = active_engine.studio_store
        with review_index.lock, studio._lock:
            root, _ = _resolve_scope_root(active_engine, "primary", project, require_writable=True)
            src = check_unlinked(root / old_rel, root)
            dest = check_unlinked(root / target_sub / src.name, root)
            new_rel = _canonical_rel_path(dest, root)
            if ticket is not None:
                with src.open("rb") as stream:
                    actual = materials.ticket(classification_key, project, src.name, stream)
                if not isinstance(ticket, str) or not ticket.isascii() or not hmac.compare_digest(actual, ticket):
                    raise InputProblem("重新识别后文件已变化，请再次识别并核对。")
            if old_rel == new_rel:
                studio.set_material_kind(project, old_rel, kind)
                review_index.prune()
                return {"ok": True, "new_rel_path": old_rel, "type_only": True}
            if dest.exists() or dest.is_symlink():
                raise InputProblem("目标子库已有同名文件，请先核对。原件没有移动。")
            if studio._conn.execute(
                    "SELECT 1 FROM review_documents WHERE project=? AND relative_path=? AND active=1",
                    (project, new_rel)).fetchone():
                raise InputProblem("目标位置有另一份文稿的校对记录，请先核对，原件没有移动。")
            studio.check_destination("primary", project, new_rel)
            evidence_store.check_move(studio._conn, "primary", project, old_rel, new_rel)
            before_stamp = source_stamp(src.stat())
            old_src = str(src.resolve())
            dest.parent.mkdir(parents=True, exist_ok=True)
            safe_move(src, dest)
            migrated = False
            try:
                with active_engine.primary_store.relocate_primary(
                        project, old_src, str(dest.resolve()), new_rel, before_stamp, source_stamp(dest.stat())) as synced:
                    studio.move_annotation("primary", project, old_rel, new_rel, material_kind=kind)
                    migrated = True
            except Exception:
                if not src.exists():
                    safe_move(dest, src)
                if migrated:
                    studio.move_annotation("primary", project, new_rel, old_rel)
                raise
            # The corrected index is refreshed lazily by the next search.
            review_index.prune()
            transcriptions.on_transcript_moved(project, old_rel, new_rel)
            return {"ok": True, "old_rel_path": old_rel, "new_rel_path": new_rel,
                    "moved_companions": [], "index_preserved": synced}

    async def api_file_move(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(exc, 400, action="save")
        # Serialize the full mutation, including companions, with preview/start.
        async with review_jobs.lock if kb == "primary" else contextlib.nullcontext():
            return await anyio.to_thread.run_sync(_change_files, kb, _move_file_group, body)

    def _move_file_group(kb, body) -> JSONResponse:
        project = str(body.get("project", ""))
        rel_path_raw = body.get("rel_path", "")
        target_sub_kb_raw = str(body.get("target_sub_kb", ""))
        try:
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            if not isinstance(rel_path_raw, str) or not rel_path_raw.strip():
                return _err("请先选择要处理的资料。")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            src = check_unlinked(root / rel_in, root)
            companions = _find_companions(src, root)
            if not src.exists() or not src.is_file():
                return _err("找不到原文件。请确认它是否已移动，再刷新列表。", 404)
            old_rel = _canonical_rel_path(src, root)

            target_sub = _sanitize_sub_kb(target_sub_kb_raw)
            dest_dir = check_unlinked(root / target_sub if target_sub else root, root)
            dest = check_unlinked(dest_dir / src.name, root)
            kind = body.get("material_kind", "")
            if kind:
                if kb != "primary" or companions or not materials.supported(src.name):
                    raise InputProblem("只能调整本项目文字材料的类型。")
                materials.validate_kind(kind, _canonical_rel_path(dest, root))
            if dest.resolve() == src.resolve() and not kind:
                return JSONResponse({"ok": True, "new_rel_path": old_rel})
            if dest.exists() and dest.resolve() != src.resolve():
                return _err("目标子库已存在同名文件。请先核对文件，或选择其他子库。", 409)

            if any((dest_dir / comp.name).exists() or (dest_dir / comp.name).is_symlink() for comp in companions):
                return _err("目标子库已存在同名关联文件，请先检查。", 409)
            if kb == "primary":
                paths = [old_rel, *(_canonical_rel_path(c, root) for c in companions)]
                if review_jobs.uses_material(project, paths):
                    return _err("清洗正在使用这份资料或关联文件，请等任务完成或停止后再归类。", 409)
                if not companions:
                    return JSONResponse(_classify_primary(
                        project, old_rel, target_sub, kind, body.get("ticket")))
            studio = active_engine.studio_store
            with studio._lock:
                for moving in [src, *companions]:
                    studio.check_destination(kb, project, _canonical_rel_path(dest_dir / moving.name, root))
                evidence_store.check_move(studio._conn, kb, project, old_rel, _canonical_rel_path(dest, root))
            dest_dir.mkdir(parents=True, exist_ok=True)
            paths = [(src, dest)] + [(c, dest_dir / c.name) for c in companions]
            updates = [(_canonical_rel_path(a, root), _canonical_rel_path(b, root)) for a, b in paths]

            def undo_move(current, previous):
                if check_unlinked(previous, root).exists():
                    raise InputProblem("原位置已被占用。请核对原件和配套文件，再重新同步。")
                safe_move(check_unlinked(current, root), previous)

            with contextlib.ExitStack() as rollback:
                for source, destination in paths:
                    if check_unlinked(destination, root).exists():
                        raise InputProblem("目标位置有同名文件，未覆盖原件。")
                    safe_move(check_unlinked(source, root), destination)
                    rollback.callback(undo_move, destination, source)
                studio.move_annotations(kb, project, updates)
                rollback.pop_all()
            new_rel = updates[0][1]
            moved_companions = [new for old, new in updates[1:]]
            if kb == "primary":
                review_index.prune()
                transcriptions.on_transcript_moved(project, old_rel, new_rel)
            for source, _ in paths:
                active_engine.get_store(kb).delete_document_by_source(str(source))

            return JSONResponse(
                {
                    "ok": True,
                    "old_rel_path": old_rel,
                    "new_rel_path": new_rel,
                    "moved_companions": moved_companions,
                }
            )
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_file_trash(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(exc, 400, action="save")
        # Serialize the full mutation, including companions, with preview/start.
        async with review_jobs.lock if kb == "primary" else contextlib.nullcontext():
            return await anyio.to_thread.run_sync(_change_files, kb, _trash_file_group, body)

    def _trash_file_group(kb, body) -> JSONResponse:
        project = str(body.get("project", ""))
        rel_path_raw = body.get("rel_path", "")
        try:
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            if not isinstance(rel_path_raw, str) or not rel_path_raw.strip():
                return _err("请先选择要处理的资料。")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            target = check_unlinked(root / rel_in, root)
            companions = _find_companions(target, root)
            if not target.exists() or not target.is_file():
                return _err("找不到这份文件。请确认文件是否已移动，再刷新列表。", 404)
            canonical_rel = _canonical_rel_path(target, root)
            eff_project = project if kb == "primary" else ""
            preserve = kb == "primary" and materials.supported(target.name)

            def remove_file():
                if not target.is_file() or check_unlinked(target, root) != target:
                    raise InputProblem("文件位置已变化，请刷新后重试。")
                digest = compute_file_sha256(target) if preserve else ""
                moved = move_to_macos_trash(target, trash_dir_override=trash_dir_override)
                active_engine.get_store(kb).delete_document_by_source(str(target))
                active_engine.studio_store.delete_annotation(
                    kb=kb, relative_path=canonical_rel, project=eff_project, archive_digest=digest)
                if kb == "primary":
                    review_index.prune()
                return moved

            def remove_transcript():
                with review_index.lock, active_engine.studio_store._lock:
                    if _resolve_scope_root(active_engine, kb, project, require_writable=True)[0] != root:
                        raise InputProblem("项目位置已变化，请刷新后重试。")
                    return remove_file()

            if kb == "primary":
                paths = [canonical_rel, *(_canonical_rel_path(c, root) for c in companions)]
                if review_jobs.uses_material(project, paths):
                    return _err("清洗正在使用这份资料或关联文件，请等任务完成或停止后再移除。", 409)
            if preserve:
                trashed_to = remove_transcript()
            else:
                trashed_to = remove_file()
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
                    "message": (f"已移入{trash_label}。将相同原件恢复到原位置后同步，可恢复原有校对记录。"
                                if preserve else f"已移入{trash_label}并清理旧索引。"),
                }
            )
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_bibliography(request: Request) -> JSONResponse:
        if request.headers.get("x-paperrag-library") != library["id"]:
            return _err("无法确认题录所属的资料库。请刷新页面后再核对。", 409)
        try:
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > 12 * 1024 * 1024:
                    return _err("书目文件或所选内容过大，请分批操作。", 413)
                data.extend(chunk)
            try:
                body = json.loads(data)
            except (ValueError, RecursionError):
                return _err("未能读到本次核对内容，请重新预览。")
            if not isinstance(body, dict):
                return _err("请检查题录操作。")
            result = await anyio.to_thread.run_sync(
                bibliographies.run, active_engine, request.path_params["action"], body
            )
            return JSONResponse(result, headers={"Cache-Control":"no-store"})
        except Exception as exc:
            return _err(exc, action="save")

    async def api_annotations_put(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        # Older readers send an unscoped keepalive PUT on exit. Never apply it to a restored library.
        if "reading_position" in body and request.headers.get("x-paperrag-library") != library["id"]:
            return _err("无法确认阅读位置所属的资料库。请刷新窗口后再继续。", 409)
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(exc, 400, action="save")

        raw_project = body.get("project")
        if raw_project is not None and not isinstance(raw_project, str):
            return _err("请重新选择一手资料项目。")
        project = (raw_project or "").strip() if kb == "primary" else ""

        rel_raw = (
            body.get("relative_path")
            if body.get("relative_path") is not None
            else body.get("rel_path")
        )
        if not isinstance(rel_raw, str) or not rel_raw.strip():
            return _err("请先选择要标注的资料。")
        rel_path = normalize_relative_path(rel_raw)
        if not rel_path or ".." in rel_path.split("/"):
            return _err("找不到要标注的资料。请刷新列表后重新选择。")

        tags_raw = body.get("tags")
        if tags_raw is not None:
            if not isinstance(tags_raw, list) or not all(isinstance(t, str) for t in tags_raw):
                return _err("请检查标签，多项标签之间用逗号分隔。")
            if kb == "primary" and {source_roles.DRAFT, source_roles.INCLUDE} <= {t.strip() for t in tags_raw}:
                return _err("「作者旧稿」和「原始资料」不能同时选择。请核对检索用途后保存。")

        for field_name in ("title", "year_or_date", "author_or_role", "note", "reading_note"):
            val = body.get(field_name)
            if val is not None and not isinstance(val, str):
                return _err("标注内容格式不对。请检查标题、日期、作者、备注和阅读笔记。")

        title_val = body.get("title")
        year_or_date = body.get("year_or_date")
        author_or_role = body.get("author_or_role")
        note_val = body.get("note")
        reading_note_val = body.get("reading_note")
        reading_pos_val = body.get("reading_position")
        if reading_pos_val is not None and not isinstance(reading_pos_val, dict):
            return _err("阅读位置格式不对，请刷新页面后重试。")

        read_status = body.get("read_status")
        if read_status is not None:
            if not isinstance(read_status, str):
                return _err("请重新选择阅读状态。")
            read_status = read_status.strip()
            if read_status and read_status not in VALID_READ_STATUSES:
                return _err("请重新选择阅读状态。")
            read_status = read_status or None

        clean_status = body.get("clean_status")
        if clean_status is not None:
            if not isinstance(clean_status, str):
                return _err("请重新选择清洗状态。")
            clean_status = clean_status.strip()
            if clean_status and clean_status not in VALID_CLEAN_STATUSES:
                return _err("请重新选择清洗状态。")
            clean_status = clean_status or None

        try:
            # Late saves from an old reader must not recreate a removed OCR companion.
            root, _ = _resolve_scope_root(active_engine, kb, project)
            if not check_unlinked(root / rel_path, root).is_file():
                raise InputProblem("原件已移动或不存在。请刷新后重新打开资料。")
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
                reading_note=reading_note_val,
                reading_position=reading_pos_val,
            )
            return JSONResponse({"ok": True, "annotation": ann})
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_subkb_create(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(exc, 400, action="save")
        return await anyio.to_thread.run_sync(_change_files, kb, _create_subkb, body)

    def _create_subkb(kb, body) -> JSONResponse:
        project = str(body.get("project", ""))
        sub_kb_raw = str(body.get("sub_kb", ""))
        description = str(body.get("description", ""))
        try:
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            sub_kb = _sanitize_sub_kb(sub_kb_raw)
            if not sub_kb:
                return _err("子知识库名称不能为空。")
            if kb == "primary" and source_roles.output_folder([sub_kb]):
                # Re-check under the same project mutation guard as mkdir.
                # Do not overwrite a description, even on a repeated request.
                previous = source_roles.output_folder(
                    f.name for f in root.iterdir() if not f.is_symlink() and not f.is_junction() and f.is_dir()
                )
                if previous:
                    return JSONResponse({"ok": True, "sub_kb": previous, "reused": True})
            target_dir = check_unlinked(root / sub_kb, root)
            target_dir.mkdir(parents=True, exist_ok=True)
            setting = active_engine.studio_store.upsert_sub_kb_setting(
                kb=kb,
                project=(project if kb == "primary" else ""),
                sub_kb=sub_kb,
                description=description,
            )
            return JSONResponse({"ok": True, "sub_kb": sub_kb, "setting": setting})
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_subkb_settings_put(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(exc, 400, action="save")
        project = str(body.get("project", "")) if kb == "primary" else ""
        try:
            _resolve_scope_root(active_engine, kb, project)
            sub_kb = _sanitize_sub_kb(str(body.get("sub_kb", "")))
            if not sub_kb:
                return _err("请先选择一个子库。")
            desc_raw = body.get("description")
            if desc_raw is not None and isinstance(desc_raw, (dict, list)):
                return _err("请用文字填写子库说明。")
            setting = active_engine.studio_store.upsert_sub_kb_setting(
                kb=kb,
                project=project,
                sub_kb=sub_kb,
                description=str(desc_raw) if desc_raw is not None else None,
            )
            return JSONResponse({"ok": True, "setting": setting})
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_subkb_rename(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(exc, 400, action="save")
        project = str(body.get("project", ""))
        try:
            _resolve_scope_root(active_engine, kb, project, require_writable=True)
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        except ValueError as exc:
            return _err(exc, 400, action="save")
        try:
            old_sub = _sanitize_sub_kb(str(body.get("old_sub_kb", "")))
            new_sub = _sanitize_sub_kb(str(body.get("new_sub_kb", "")))
        except ValueError as exc:
            return _err(exc, 400, action="save")
        if not old_sub or not new_sub:
            return _err("原名称和新名称均不能为空。")
        if old_sub == new_sub:
            return _err("新旧子库名称相同。")

        def _do_subkb_rename() -> JSONResponse:
            with _mutation_lock(kb) as owns:
                if not owns:
                    return _err(sync_locks.MUTATION_BUSY, 409)
                root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
                if kb == "primary" and review_jobs.uses_material(project, [old_sub], folder=True):
                    return _err("清洗正在使用这个子库中的资料，请等任务完成或停止后再重命名。", 409)
                src_dir = check_unlinked(root / old_sub, root)
                dst_path = root / new_sub
                check_unlinked(dst_path, root)
                if not src_dir.exists() or not src_dir.is_dir():
                    return _err("找不到原子库。请刷新后重新选择。", 404)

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
                    return _err("已有同名子库。请换个名称。", 409)

                studio = active_engine.studio_store
                with studio._lock:
                    studio.check_destination(kb, project, new_sub, folder=True)
                    evidence_store.check_move(studio._conn, kb, project, old_sub, new_sub, folder=True)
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
                if kb == "primary":
                    review_index.prune()
                    transcriptions.on_transcript_moved(project, old_sub, new_sub, folder=True)
                return JSONResponse(
                    {
                        "ok": True,
                        "old_sub_kb": old_sub,
                        "new_sub_kb": new_sub,
                        "updated_documents": updated_docs,
                    }
                )

        try:
            async with review_jobs.lock if kb == "primary" else contextlib.nullcontext():
                return await anyio.to_thread.run_sync(_do_subkb_rename)
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_subkb_delete(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(exc, 400, action="save")
        return await anyio.to_thread.run_sync(_change_files, kb, _delete_subkb, body)

    def _delete_subkb(kb, body) -> JSONResponse:
        project = str(body.get("project", ""))
        try:
            root, _ = _resolve_scope_root(active_engine, kb, project, require_writable=True)
            sub_kb = _sanitize_sub_kb(str(body.get("sub_kb", "")))
            if not sub_kb:
                return _err("请先选择一个子库。")
            target_dir = check_unlinked(root / sub_kb, root)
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
            if kb == "primary":
                review_index.prune()
            return JSONResponse(
                {
                    "ok": True,
                    "deleted_sub_kb": sub_kb,
                    "cleaned_references": cleaned_refs,
                }
            )
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_project_create(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        raw_name = str(body.get("project", ""))
        apply_template = bool(body.get("apply_template", True))
        return await anyio.to_thread.run_sync(_create_project, raw_name, apply_template)

    def _create_project(raw_name, apply_template):
        try:
            proj = validate_project_name(raw_name)
            with _project_mutation(proj) as owns:
                if not owns:
                    return _err(sync_locks.MUTATION_BUSY, 409)
                active_engine.reload_config_if_changed()
                if active_engine.config.has_mounted_name(proj):
                    return _err(InputProblem("这个项目名已存在，请换一个名称。", "project"), 409)
                proj_dir = active_engine.config.primary_dir / proj
                try:
                    proj_dir.mkdir(parents=True, exist_ok=False)
                except FileExistsError:
                    return _err(InputProblem("这个项目名已存在，请换一个名称。", "project"), 409)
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
            return _err(exc, 400, action="save")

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
            return _err(exc, 400, action="mount")

        def _do_mount() -> JSONResponse:
            with _project_mutation(proj) as owns:
                if not owns:
                    return _err(sync_locks.MUTATION_BUSY, 409)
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
            return _err(exc, 400, action="mount")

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
            if body.get("purpose") == "backup":
                backup_dirs.add(str(resolved))
            return JSONResponse(
                {
                    "ok": True,
                    "cancelled": False,
                    "directory": str(resolved),
                    "suggested_project": _suggest_project_name_from_dir(resolved),
                }
            )
        except Exception as exc:
            return _err(exc, 400, action="pick")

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
            return _err(exc, 400, action="save")

        if old_proj == new_proj:
            return _err("新旧项目名称相同")

        if transcriptions.busy(old_proj):
            return _err("该项目有录音正在转写或排队。请先到通知中心停止或取消排队，等当前片段返回后再改名。", 409)

        def _do_project_rename() -> JSONResponse:
            with _project_mutation(old_proj) as owns:
                if owns and review_runtime.active(active_engine, old_proj):
                    return _err(review_runtime.BUSY, 409)
                if not owns:
                    return _err(sync_locks.MUTATION_BUSY, 409)
                active_engine.reload_config_if_changed()
                projects = active_engine.config.resolve_primary_projects()
                if old_proj not in projects:
                    return _err("找不到这个项目。请刷新后重新选择。", 404)

                studio = active_engine.studio_store
                with studio._lock:
                    if studio._conn.execute("SELECT 1 FROM evidence_spaces WHERE project=?", (new_proj,)).fetchone():
                        return _err("目标名称已有研究记录，请换一个名称。", 409)
                is_external = old_proj in active_engine.config.mounted_primary_projects
                if is_external:
                    if new_proj in projects or (active_engine.config.primary_dir / new_proj).exists():
                        return _err("目标项目名称已存在，请换一个名称。", 409)
                    ext_dir = rename_mounted_primary_project(
                        active_engine.config.config_path, old_proj, new_proj
                    )
                    active_engine.reload_config_if_changed()
                    updated_docs = active_engine.primary_store.rename_project_references(
                        old_proj, new_proj
                    )
                    active_engine.studio_store.rename_project_references(old_proj, new_proj)
                    review_index.prune()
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
                    return _err("找不到项目文件夹。请检查文件夹位置，再刷新。", 404)

                if active_engine.config.has_mounted_name(new_proj):
                    return _err("已有同名的项目或文件夹，请换一个名称。", 409)

                is_case_only = False
                if dst_path.exists():
                    try:
                        is_case_only = os.path.samefile(src_dir, dst_path)
                    except OSError:
                        is_case_only = False

                if (new_proj in projects or dst_path.exists()) and not is_case_only:
                    return _err("已有同名的项目或文件夹，请换一个名称。", 409)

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
                review_index.prune()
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
            return _err(exc, 409, action="save")
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_project_delete(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        raw_proj = str(body.get("project", "")).strip()
        try:
            proj = validate_project_name(raw_proj)
        except Exception as exc:
            return _err(exc, 400, action="save")

        if transcriptions.busy(proj):
            return _err("该项目有录音正在转写或排队。请先到通知中心停止或取消排队，等当前片段返回后再移除。", 409)

        def _do_delete() -> JSONResponse:
            with _project_mutation(proj) as owns:
                if owns and review_runtime.active(active_engine, proj):
                    return _err(review_runtime.BUSY, 409)
                if not owns:
                    return _err(sync_locks.MUTATION_BUSY, 409)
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
                    review_index.prune()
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
                review_index.prune()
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
            return _err(exc, 403, action="save")
        except Exception as exc:
            return _err(exc, 400, action="save")

    async def api_gaps_get(request: Request) -> JSONResponse:
        kb_raw = request.query_params.get("kb")
        if kb_raw is not None and kb_raw.strip():
            try:
                kb_valid = _validate_kb(kb_raw, allow_all=True, default="all")
            except ValueError as exc:
                return _err(exc, 400, action="gap")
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
                return _err("请重新选择一手资料项目。")
            # For theory KB, forcibly clear project to prevent orphan theory gaps.
            eff_project = str(raw_proj or "").strip() if kb == "primary" else ""
            suggestion = body.get("suggestion_id")
            if suggestion is not None and (raw_src != "ai" or not isinstance(suggestion, str)
                                           or not re.fullmatch(r"[0-9]{1,20}-[0-9]{1,6}", suggestion)):
                return _err("建议记录已失效，请重新打开诊断结果。")
            root, _ = _resolve_scope_root(active_engine, kb, eff_project)
            destination = gap_destination(root, sub_kb)
            if destination != sub_kb and raw_src != "ai":
                return _err("这个子库已不存在。请刷新后重新选择。")
            if not str(body.get("title") or "").strip():
                return _err(InputProblem("请填写缺少的资料。", "title"))
            item = active_engine.studio_store.add_gap(
                import_key=suggestion,
                kb=kb,
                project=eff_project,
                sub_kb=destination,
                title=str(body.get("title", "")),
                note=str(body.get("note", "")),
                source="ai" if raw_src == "ai" else "human",
            )
            return JSONResponse({"ok": True, "item": item}, status_code=200 if item.get("already_added") else 201)
        except Exception as exc:
            return _err(exc, 400, action="gap")

    async def api_gaps_patch(request: Request) -> JSONResponse:
        gap_id = int(request.path_params["gap_id"])
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            title_raw = body.get("title")
            if title_raw is not None and (not isinstance(title_raw, str) or not title_raw.strip()):
                return _err(InputProblem("请填写缺少的资料，标题不能留空。", "title"))
            note_raw = body.get("note")
            sub_kb_raw = body.get("sub_kb")
            for fname, val in (("title", title_raw), ("note", note_raw), ("sub_kb", sub_kb_raw)):
                if val is not None and isinstance(val, (dict, list)):
                    return _err("请检查缺口的内容和备注，再试一次。")
            clean_sub = (
                _sanitize_sub_kb(str(sub_kb_raw))
                if (sub_kb_raw is not None and str(sub_kb_raw).strip())
                else ("" if sub_kb_raw is not None else None)
            )
            if clean_sub:
                current = active_engine.studio_store.get_gap(gap_id)
                if not current:
                    return _err("这条缺口已不存在。请刷新清单。", 404)
                root, _ = _resolve_scope_root(active_engine, current["kb"], current["project"])
                if gap_destination(root, clean_sub) != clean_sub:
                    return _err("这个子库已不存在。请刷新后重新选择。")
            updated = active_engine.studio_store.update_gap(
                gap_id,
                title=str(title_raw) if title_raw is not None else None,
                note=str(note_raw) if note_raw is not None else None,
                status=str(body["status"]) if body.get("status") is not None else None,
                sub_kb=clean_sub,
            )
            if not updated:
                return _err("这条缺口已不存在。请刷新清单。", 404)
            return JSONResponse({"ok": True, "item": updated})
        except Exception as exc:
            return _err(exc, 400, action="gap")

    async def api_gaps_delete(request: Request) -> JSONResponse:
        gap_id = int(request.path_params["gap_id"])
        deleted = active_engine.studio_store.delete_gap(gap_id)
        if not deleted:
            return _err("这条缺口已不存在。请刷新清单。", 404)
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
            return _err(exc, 400, action="sync")
        project = body.get("project")
        if project == "":
            project = None
        req_tid = _get_client_task_id(request, body)
        background = body.get("background", False)
        if type(background) is not bool and background != "auto":
            return _err("请选择是否在后台执行。")
        try:
            options = dict(
                kb=kb, project=project, source="studio", force_reindex=body.get("force", False),
                request_id=body.get("request_id"), retry_task_id=body.get("retry_task_id"),
                preferred_id=req_tid if req_tid and not task_tracker.get_task(req_tid) else None,
            )
            if background:
                data = await anyio.to_thread.run_sync(
                    lambda: sync_jobs.submit(active_engine, background=background, executor=sync_executor, **options)
                )
                return JSONResponse(data, headers={"Cache-Control": "no-store"})
            tid, created = await anyio.to_thread.run_sync(lambda: sync_jobs.reserve(active_engine, **options))
            snapshot = await anyio.to_thread.run_sync(lambda: sync_jobs.query(active_engine, task_id=tid))
            if not created:
                snapshot.update(reused=True, already_running=snapshot["task"]["status"] == "running",
                                stage=snapshot["task"]["stage"],
                                message="已找到同一同步任务，请在通知中心查看进度和结果。")
                return JSONResponse(snapshot)
        except Exception as exc:
            return _err(exc, action="sync")
        # The blocking API retains its SSE stream and final response for older Studio clients.
        info = snapshot["task"]
        task = task_tracker.start_task(
            "sync", info["title"], steps=[("scan", "扫描文件变动"), ("sync", "解析与向量化入库")],
            task_id=tid, meta=info["meta"],
        )
        all_libraries = info["meta"]["kb"] == "all"
        callbacks = {
            "theory": _make_sync_cb(task.task_id, 2, 50 if all_libraries else 100),
            "primary": _make_sync_cb(task.task_id, 50 if all_libraries else 2, 100),
        }
        task_settled = False

        def _do_sync():
            sync_jobs.execute(active_engine, tid, lambda library, evt: callbacks[library](evt))
            data = sync_jobs.query(active_engine, task_id=tid)
            if data["task"]["status"] == "error":
                raise InputProblem(data["task"]["error"])
            return data["report"]

        try:
            report = await anyio.to_thread.run_sync(_do_sync)
            added = sum(r.get("added_count", 0) for r in report.values())
            repaired = report.get("theory", {}).get("bibliography_repaired", 0)
            bib = f"，更新 {repaired} 份存量题录" if repaired else ""
            updated = sum(r.get("updated_count", 0) for r in report.values())
            deleted = sum(r.get("deleted_count", 0) for r in report.values())
            issues = [entry for rep in report.values() for entry in sync_issues(rep)]
            failures = sum(1 for item in issues if item["kind"] == "errors")
            feedback = _finish(
                task.task_id, issues=issues,
                notice=(f"同步未完成，{failures} 份失败" if failures else "同步后有资料需要检查")
                + f"。新增 {added} 份、更新 {updated} 份、清理 {deleted} 份{bib}"
                + (f"，{len(issues) - failures} 条提醒" if len(issues) > failures else ""),
                summary=f"已同步，新增 {added} 份、更新 {updated} 份、清理 {deleted} 份{bib}",
                detail=f"新增 {added}，更新 {updated}，清理 {deleted}{bib}",
                meta_update={"no_changes": not (added or updated or deleted or repaired or issues)},
            )
            task_settled = True
            return JSONResponse({"ok": True, "task_id": tid, "report": report, "feedback": feedback})
        except Exception as exc:
            task_tracker.fail_task(task.task_id, explain(exc, "sync"))
            task_settled = True
            return _err(exc, 400, action="sync")
        finally:
            if not task_settled:
                task_tracker.fail_task(task.task_id, "任务已取消或异常中断")

    async def api_sync_jobs(request: Request) -> JSONResponse:
        args = request.query_params
        try:
            if "task_id" in args or "request_id" in args:
                payload = await anyio.to_thread.run_sync(lambda: sync_jobs.query(
                    active_engine, task_id=args.get("task_id"), request_id=args.get("request_id")))
            else:
                payload = {"ok": True, "tasks": await anyio.to_thread.run_sync(sync_jobs.recent, active_engine)}
            return JSONResponse(payload, headers={"Cache-Control":"no-store"})
        except InputProblem as exc:
            return _err(exc, 404)
        except Exception as exc:
            return _err(exc, action="sync")

    async def api_sync_progress(request: Request) -> JSONResponse:
        return JSONResponse(task_tracker.legacy_sync_progress())

    async def api_search(request: Request) -> Response:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), allow_all=True, default="theory")
        except ValueError as exc:
            return _err(exc, 400, action="search")
        query = str(body.get("query", "")).strip()
        mode = str(body.get("mode", "hybrid"))
        raw_top_k = body.get("top_k")
        try:
            top_k = int(raw_top_k) if raw_top_k is not None else 8
        except (TypeError, ValueError, OverflowError):
            return _err("检索条数应为大于零的整数，请重新填写。")
        if top_k < 1 or isinstance(raw_top_k, bool) or (
            isinstance(raw_top_k, float) and raw_top_k != top_k
        ):
            return _err("检索条数应为大于零的整数，请重新填写。")
        top_k = min(top_k, 50)
        exact_phrase = body.get("exact_phrase")
        if exact_phrase is not None and not isinstance(exact_phrase, str):
            return _err("精确短语必须为文本。")
        exact_phrase = (exact_phrase or "").strip() or None
        try:
            validate_query(query, exact_phrase)
        except InputProblem as exc:
            return _err(exc, 400, action="search")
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
        cancelled = threading.Event()
        preview = None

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
                    stage_label="正在核对更多相关片段" if evt.get("expanded") else "正在核对相关片段",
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

        draft_scope = body.get("draft_scope", "exclude")
        if draft_scope not in ("exclude", "include", "only") or (draft_scope == "only" and kb != "primary"):
            task_tracker.fail_task(tid, "仅查旧稿时请选择一手资料库。")
            return _err("请核对检索范围。仅查旧稿时请选择一手资料库。")
        selected_index = None if body.get("edition") == "original" else review_index

        def _do_search():
            t_start = time.perf_counter()
            if kb == "all":
                question = evidence_order.question(
                    query, exact_phrase, body.get("doc_filter"), active_engine.config.retrieval.prefer_evidence
                )
                fetch_k = (recall_size(top_k, active_engine.config.reranker.candidate_multiplier)
                           if use_rr_expected else max(5, top_k) if question else top_k)
                reserve = [] if use_rr_expected else None
                followups = {} if use_rr_expected else None
                t_th: dict[str, Any] = {}
                t_pr: dict[str, Any] = {}
                theory_hits = active_engine.search_theory(
                    query=query,
                    top_k=fetch_k,
                    topic=None,
                    doc_filter=(body.get("doc_filter") or None),
                    tag=(body.get("tag") or None),
                    mode=mode,
                    exact_phrase=exact_phrase,
                    rerank=False,
                    progress_cb=_search_cb,
                    timing_out=t_th, reserve=reserve, followups=followups,
                    defer_evidence=True,
                )
                if cancelled.is_set():
                    return []
                primary_hits = active_engine.search_primary(
                    review_index=selected_index, draft_scope=draft_scope,
                    query=query,
                    project=(body.get("project") or None),
                    sub_kb=None,
                    top_k=fetch_k,
                    doc_filter=(body.get("doc_filter") or None),
                    tag=(body.get("tag") or None),
                    clean_status=(body.get("clean_status") or None),
                    mode=mode,
                    exact_phrase=exact_phrase,
                    rerank=False,
                    progress_cb=_search_cb,
                    timing_out=t_pr, reserve=reserve, followups=followups,
                    defer_evidence=True,
                )
                if t_pr.get("drafts_excluded"):
                    timing_info["drafts_excluded"] = True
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
                if not use_rr_expected:
                    priority = active_engine.config.retrieval.primary_priority
                    cleaned = (active_engine.studio_store.cleaned_primary_keys(project=body.get("project") or None)
                               if priority.enabled and primary_hits and theory_hits else None)
                    merged = merge_recall(theory_hits, primary_hits, fetch_k, mode, priority, cleaned)
                    return evidence_order.prefer_evidence(question, merged, timing_info)[:top_k]
                merged = sorted([*theory_hits, *primary_hits], key=lambda h: -h.score)
                rerank_start = time.perf_counter()
                ranked = active_engine._apply_rerank(
                    query, merged, top_k, _search_cb, reserve=reserve, mode=mode, followups=followups,
                    preview=preview, cancelled=cancelled, stats=timing_info, evidence_query=question,
                )
                timing_info.update(
                    rerank_ms=round((time.perf_counter() - rerank_start) * 1000, 1),
                    total_ms=round((time.perf_counter() - t_start) * 1000, 1),
                )
                return ranked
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
                    timing_out=timing_info, preview=preview, cancelled=cancelled,
                )
            return active_engine.search_primary(
                review_index=selected_index, draft_scope=draft_scope,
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
                timing_out=timing_info, preview=preview, cancelled=cancelled,
            )

        def _payload(hits, phase):
            source_roles.verify_hits(active_engine.studio_store, hits)
            return {
                "ok": True, "phase": phase,
                "task_id": tid,
                "kb": kb,
                "reranked": any(h.rerank_score is not None for h in hits),
                "count": len(hits),
                "timing_ms": {k: v for k, v in timing_info.items() if k != "drafts_excluded"},
                "drafts_excluded": timing_info.get("drafts_excluded", False),
                "hits": [
                    {
                        "kb": h.kb,
                        "chunk_id": h.chunk_id,
                        "review_version": h.review_version,
                        "review_stale": h.review_stale,
                        "draft_label": source_roles.LABELS.get(h.draft_basis, ""),
                        "segment_id": h.segment_id,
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
                        "citations": scan_pages.hit_citations(active_engine, h),
                        "scan_pdf": h.relative_path.rsplit(".", 2)[0] + ".pdf"
                        if h.relative_path.lower().endswith((".oxr.md", ".ocr.md"))
                        and re.search(r"\bPDF p\.\d+", h.location)
                        and Path(str(h.source_path).rsplit(".", 2)[0] + ".pdf").is_file() else None,
                        "content": h.content,
                        "score": h.score,
                        "vector_score": h.vector_score,
                        "bm25_rank": h.bm25_rank,
                        "rerank_score": h.rerank_score,
                    }
                    for h in hits
                ],
            }

        def _execute():
            try:
                hits = _do_search()
                if cancelled.is_set():
                    raise InterruptedError()
                result = _payload(hits, "final")
                task_tracker.finish_task(
                    tid, summary=f"命中 {len(hits)} 条（{timing_info['total_ms']:.0f} ms）",
                    meta_update={"timing_ms": timing_info},
                )
                return JSONResponse(result)
            except Exception as exc:
                if cancelled.is_set():
                    task_tracker.fail_task(tid, "检索已停止")
                    return _err("检索已停止")
                task_tracker.fail_task(tid, explain(exc, "search"))
                return _err(exc, 400, action="search")

        if body.get("progressive") is not True or not use_rr_expected:
            return await anyio.to_thread.run_sync(_execute)

        async def frames():
            nonlocal preview
            send, receive = anyio.create_memory_object_stream(2)

            def initial(hits):
                # Freeze the preview before scores are assigned in the worker.
                frame = JSONResponse(_payload(hits, "preview")).body
                anyio.from_thread.run_sync(send.send_nowait, frame)

            async def produce():
                async with send:
                    result = await anyio.to_thread.run_sync(_execute, abandon_on_cancel=True)
                    await send.send(result.body)

            preview = initial
            async with anyio.create_task_group() as group:
                group.start_soon(produce)
                try:
                    async with receive:
                        async for frame in receive:
                            yield frame + b"\n"
                finally:
                    cancelled.set()
                    group.cancel_scope.cancel()

        return StreamingResponse(frames(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    adjusting_models = False

    async def api_settings_performance(request: Request) -> JSONResponse:
        nonlocal adjusting_models
        if request.headers.get("x-paperrag-library") != library["id"]:
            return _err("无法确认当前工作台，请刷新后再操作。", 409)
        if request.method == "GET":
            body = {"action": "status"}
        else:
            body, err = await _read_json_dict(request)
            if err is not None:
                return err
        if adjusting_models:
            return _err("本机正在调整检索模型。请等本次操作结束。", 409)
        adjusting_models = True
        try:
            from paper_rag.model_loading import manage

            result = await anyio.to_thread.run_sync(manage, active_engine, body)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except Exception as exc:
            return _err(exc, 400, action="save" if body.get("action") == "save" else "search")
        finally:
            adjusting_models = False

    async def api_settings_reranker_put(request: Request) -> JSONResponse:
        if adjusting_models:
            return _err("请等本机模型操作完成再切换精排。", 409)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        if "enabled" not in body:
            return _err("请重新选择是否开启精排。")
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
            return _err(exc, 400, action="save")

    from paper_rag import mcp_check
    checking_mcp = False

    async def api_settings_mcp_check(request: Request) -> JSONResponse:
        """Check only the local installation shown in this workspace."""
        nonlocal checking_mcp
        if request.headers.get("x-paperrag-library") != library["id"]:
            return _err("当前窗口的资料库无法确认，请刷新后再检查连接。", 409)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        if set(body) - {"mode", "symptom", "observed"}:
            return _err("请选择连接权限和遇到的问题，可选附上助手连接回执。")
        if checking_mcp:
            return _err("本机正在检查连接，请等待这次检查结束。", 409)
        checking_mcp = True
        try:
            cfg = active_engine.config
            result = await mcp_check.diagnose(cfg.config_path, **body, active=cfg)
            return JSONResponse(result, headers={"Cache-Control":"no-store"})
        except InputProblem as exc:
            return _err(exc)
        finally:
            checking_mcp = False

    async def api_settings_mcp(request: Request) -> JSONResponse:
        """Build copyable snippets for this installation without exporting model credentials."""
        mode = request.query_params.get("mode", "read")
        if mode not in ("read", "full"):
            return _err("不支持的 MCP 权限模式。")
        spec = mcp_check.local_spec(active_engine.config.config_path, mode)
        command, args, env = spec["command"], spec["args"], spec["env"]
        lines = [
            "[mcp_servers.paper-rag]",
            "command = " + json.dumps(str(command), ensure_ascii=False),
            "args = " + json.dumps(args),
            "",
            "[mcp_servers.paper-rag.env]",
            *(f"{key} = " + json.dumps(value, ensure_ascii=False) for key, value in env.items()),
        ]
        return JSONResponse({
            "json": json.dumps({"mcpServers": {"paper-rag": spec}}, ensure_ascii=False, indent=2),
            "toml": "\n".join(lines) + "\n",
        }, headers={"Cache-Control": "no-store"})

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
        if provider in PROVIDER_PRESETS:
            base_url = base_url or PROVIDER_PRESETS[provider]["base_url"]
            model = model or PROVIDER_PRESETS[provider]["model"]
        clear_api_key = body.get("clear_api_key", False)
        if not isinstance(clear_api_key, bool):
            return _err("清除密钥必须明确选择是或否。")
        raw_key = body.get("api_key")
        api_key_arg: str | None
        if raw_key is None:
            api_key_arg = None
        elif isinstance(raw_key, str):
            api_key_arg = raw_key.strip() or None
        else:
            return _err("密钥格式不对，请重新粘贴。", 400)
        try:
            timeout_sec = _parse_int_param(
                body.get("timeout_seconds"), "timeout_seconds", default=120
            )
            assert timeout_sec is not None
            model_endpoint(provider, base_url, model)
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
            return _err(exc, 400, action="model")

    async def api_settings_llm_test(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        active_engine.reload_config_if_changed()
        cur_llm = active_engine.config.llm
        provider = str(body.get("provider") or cur_llm.provider or "deepseek").strip()
        preset = PROVIDER_PRESETS.get(provider)
        if not preset:
            return _err("不支持该 AI 接口类型。")
        same_provider = provider == cur_llm.provider
        base_url = str(body.get("base_url", cur_llm.base_url if same_provider else preset["base_url"])).strip()
        model = str(body.get("model", cur_llm.model if same_provider else preset["model"])).strip()
        raw_key_val = body.get("api_key")
        if raw_key_val is not None and not isinstance(raw_key_val, str):
            return _err("密钥格式不对，请重新粘贴。", 400)
        raw_key = (raw_key_val or "").strip()
        # Never send the stored key to an endpoint other than the one it was saved for.
        if not raw_key and (not same_provider or base_url.rstrip("/") != cur_llm.base_url.rstrip("/")):
            return _err(InputProblem("服务地址已更改，请填写对应的密钥（API Key）后再测试。", "api_key"))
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
            return _err(exc, 400, action="model")

    async def _summarize_one(
        kb: str, project: str, rel_path_raw: str, llm_cfg: LlmConfig, *,
        indexed_map=None, overwrite: bool = True, expected_root: Path | None = None,
        approved: SummarySource | None = None,
    ) -> dict | None:
        rel_in = _prepare_rel_path_for_fs(rel_path_raw)
        root, _ = _resolve_scope_root(active_engine, kb, project)
        if expected_root is not None and (root != expected_root or active_engine.config.llm != llm_cfg):
            raise SummaryTargetChanged("资料范围或模型配置已更改。")
        if any(part.startswith(".") for part in Path(rel_in).parts) or Path(rel_in).is_absolute():
            raise PermissionError("请选择知识库内的资料。")
        target = _assert_within_root(root / rel_in, root)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError("文件不存在")
        if target.suffix.lower() not in SUPPORTED_EXTENSIONS or (
            target.suffix.lower() == ".json" and not is_transcript_json_path(target)
        ):
            raise InputProblem("此格式无法生成摘要。请先转换为文档或文本。")
        rel_path = _canonical_rel_path(target, root)

        eff_proj = project if kb == "primary" else ""
        ann = active_engine.studio_store.get_annotation(
            kb=kb, relative_path=rel_path, project=eff_proj
        )
        if not overwrite and ann.get("ai_summary", "").strip():
            return None
        store = active_engine.get_store(kb)
        if indexed_map is None:
            indexed_map = store.get_indexed_documents(project=project or None)
        effective_target = target
        derived_rel = None
        if target.suffix.lower() == ".pdf":
            derived_rel = find_valid_derived_text(target, root, active_engine.get_store(kb), project)
            if derived_rel:
                effective_target = _assert_within_root(root / derived_rel, root)

        if (approved is not None
                and summary_revision(root, rel_path, derived_rel, approved.published,
                                     ann.get("page_revision", "")) != approved.revision):
            raise SummaryTargetChanged()

        def file_signature(path: Path) -> tuple[int, int, int]:
            stat = path.stat()
            return stat.st_ino, stat.st_size, stat.st_mtime_ns

        signature = file_signature(effective_target)
        original = file_signature(target)
        idx_rec = indexed_map.get(str(effective_target))
        if approved is not None and idx_rec and idx_rec.get("file_hash") != approved.digests[-1]:
            # A stale index entry is not proof of what the user selected, even if file times match.
            idx_rec = None
        if idx_rec and (idx_rec.get("source_stamp") != source_stamp(effective_target.stat())
                        if idx_rec.get("source_stamp") else float(idx_rec["file_mtime"]) != effective_target.stat().st_mtime):
            # Unsynced edits must never send stale indexed text.
            idx_rec = None
        excerpt_text = ""
        doc_title = ann.get("title") or target.stem
        doc_author = ann.get("author_or_role", "")
        sub_kb = Path(rel_path).parent.as_posix()
        if sub_kb == ".":
            sub_kb = ""

        published = (await anyio.to_thread.run_sync(review.published, project, rel_path)
                     if kb == "primary" else None)
        if approved is not None and (published["version"] if published else None) != approved.published:
            raise SummaryTargetChanged()
        if published:
            excerpt_text = "\n\n".join(passage(seg) for seg in published["segments"])
        elif idx_rec:
            doc_title = ann.get("title") or str(idx_rec.get("title") or doc_title)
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
                doc_title = ann.get("title") or parsed.title or doc_title
                doc_author = doc_author or parsed.author or ""
                excerpt_text = "\n\n".join(b.text for b in parsed.blocks).strip()

        if not excerpt_text:
            raise InputProblem("没有读到正文。请先同步资料，若是扫描件请先识别文字。")

        if file_signature(effective_target) != signature or file_signature(target) != original:
            raise FileNotFoundError("资料已变化，请核对后重试。")
        active_engine.reload_config_if_changed()
        if active_engine.config.llm != llm_cfg:
            raise SummaryTargetChanged("模型配置已变更，请重新确认。")

        def send_summary():
            if approved is not None:
                latest = active_engine.studio_store.get_annotation(kb, rel_path, eff_proj)
                current = SummarySource.capture(root, rel_path, approved.published, latest, approved.revision,
                                                active_engine.get_store(kb), project)
                if (current != approved or _resolve_scope_root(active_engine, kb, project)[0] != root
                        or SummarySource.bibliography(ann) != approved.metadata
                        or active_engine.config.llm != llm_cfg
                        or (kb == "primary" and review.published_keys().get((project, rel_path)) != approved.published)):
                    raise SummaryTargetChanged()
            return generate_document_summary(
                llm_cfg,
                title=doc_title,
                kb=kb,
                sub_kb=sub_kb,
                author=doc_author,
                year=ann.get("year_or_date", ""),
                excerpt_text=excerpt_text,
                transport_fn=llm_transport_override,
            )

        summary = await anyio.to_thread.run_sync(send_summary)
        if not summary.strip():
            raise InputProblem("没有收到有效的摘要。请稍后重试或更换模型。")
        if file_signature(target) != original or file_signature(effective_target) != signature:
            raise FileNotFoundError("资料已变化，未写入旧版本摘要。")
        if kb == "primary" and review.published_keys().get((project, rel_path)) != (
            published["version"] if published else None
        ):
            raise SummaryTargetChanged("校对版本已更改，未保存旧版摘要。")
        if _resolve_scope_root(active_engine, kb, project)[0] != root:
            raise SummaryTargetChanged("资料目录已更改，未存储摘要。")
        if not overwrite and active_engine.studio_store.get_annotation(kb, rel_path, eff_proj)["ai_summary"]:
            return None
        now_iso = datetime.now(timezone.utc).isoformat()
        updated_ann = active_engine.studio_store.upsert_annotation(
            kb=kb,
            project=eff_proj,
            relative_path=rel_path,
            ai_summary=summary,
            ai_summary_model=llm_cfg.model,
            ai_summary_updated_at=now_iso,
        )
        return {"ok": True, "ai_summary": summary, "model": llm_cfg.model,
                "updated_at": now_iso, "annotation": updated_ann}

    async def api_ai_summarize_doc(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"), default="theory")
        except ValueError as exc:
            return _err(exc, 400, action="file")
        project = str(body.get("project", "")).strip()
        rel_path_raw = body.get("rel_path", "")
        if not isinstance(rel_path_raw, str) or not rel_path_raw.strip():
            return _err("请先选择要处理的资料。")

        active_engine.reload_config_if_changed()
        llm_cfg = active_engine.config.llm
        if not llm_cfg.is_configured:
            return _err(
                "尚未配置 AI 模型接口，请先在左下角「扩展与设置 → AI 模型接口」中配置服务和模型。",
                400,
            )

        if kb == "primary" and body.get("confirm_primary") is not True:
            return _err("生成一手资料摘要前需确认发送正文节选。", 403)
        try:
            return JSONResponse(await _summarize_one(kb, project if kb == "primary" else "", rel_path_raw, llm_cfg))
        except FileNotFoundError:
            return _err("文件可能已更改或移动。请刷新后重新选择资料。", 404)
        except PermissionError as exc:
            return _err(exc, 403, action="file")
        except Exception as exc:
            return _err(exc, 400, action="file")

    async def api_batch_summarize(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"))
            project = str(body.get("project", "")).strip() if kb == "primary" else ""
            if kb == "primary" and body.get("confirm_primary") is not True:
                return _err("批量生成一手资料摘要前需确认发送范围。", 403)
            root, _ = _resolve_scope_root(active_engine, kb, project)
            cfg = active_engine.config.llm
            if not cfg.is_configured:
                return _err("请先在「扩展与设置」配置 AI 模型。")
            if "destination" in body and body["destination"] != {
                "provider": cfg.provider, "base_url": cfg.base_url, "model": cfg.model
            }:
                return _err("AI 模型设置已更改，请刷新后重新确认发送范围。", 409)
            model_endpoint(cfg.provider, cfg.base_url, cfg.model)
            scope = body.get("sub_kb", "")
            overwrite = body.get("overwrite", False)
            all_in_scope = body.get("all_in_scope", False)
            if not isinstance(scope, str) or type(overwrite) is not bool or type(all_in_scope) is not bool:
                return _err("请核对批量范围和覆盖选项。")
            concurrency = _parse_int_param(body.get("concurrency"), "concurrency", default=1, min_value=1, max_value=3)
            selected = body.get("paths")
            if all_in_scope:
                if not scope.strip() or selected is not None:
                    return _err("整库操作请选择一个明确的子库。")
            elif not isinstance(selected, list) or not selected:
                return _err("请先选择文献或子库。")
            files = await anyio.to_thread.run_sync(_summary_files, kb, project, scope)
            allowed = {item["relative_path"]: item["summary_revision"] for item in files}
            paths = ([item["relative_path"] for item in files] if all_in_scope else
                     list(dict.fromkeys(_prepare_rel_path_for_fs(path) for path in selected)))
            if not paths or not set(paths).issubset(allowed):
                return _err("所选资料不存在或超出当前子库，请刷新后重新选择。")
            listed = body.get("revisions", allowed)
            if not isinstance(listed, dict) or any(not allowed[p] or listed.get(p) != allowed[p] for p in paths):
                return _err("所选资料已变化，尚未发送。请刷新列表后重新选择。", 409)

            def capture_selection():
                published = review.published_keys() if kb == "primary" else {}
                return {
                    p: SummarySource.capture(root, p, published.get((project, p)),
                                             active_engine.studio_store.get_annotation(kb, p, project), allowed[p],
                                             active_engine.get_store(kb), project)
                    for p in paths
                }

            try:
                approved = await anyio.to_thread.run_sync(capture_selection)
            except (OSError, SummaryTargetChanged):
                return _err("无法核对所选资料，尚未发送。请刷新列表后重新选择。", 409)
            indexed_ref: list[dict | None] = [None]

            async def summarize(path: str) -> bool:
                if indexed_ref[0] is None:
                    indexed_ref[0] = await anyio.to_thread.run_sync(
                        lambda: active_engine.get_store(kb).get_indexed_documents(project=project or None)
                    )
                result = await _summarize_one(kb, project, path, cfg, indexed_map=indexed_ref[0],
                                              overwrite=overwrite, expected_root=root, approved=approved[path])
                return result is not None

            scope_key = (kb, project, tuple(sorted(paths)), bool(overwrite))
            task_id = batches.start(paths, concurrency, cfg.model, summarize, scope_key=scope_key)
            return JSONResponse({"ok": True, "task_id": task_id, "total": len(paths), "queued": batches.is_queued(task_id)}, status_code=202)
        except PermissionError as exc:
            return _err(exc, 403, action="save")
        except RuntimeError as exc:
            return _err(exc, 409, action="save")
        except ValueError as exc:
            return _err(exc, 400, action="save")

    async def api_cancel_batch(request: Request) -> JSONResponse:
        if not batches.cancel(request.path_params["task_id"]):
            return _err("该任务已结束或不存在。", 404)
        return JSONResponse({"ok": True})

    def _diagnosis_scope(data):
        kb = _validate_kb(data.get("kb"), allow_all=True, default="all")
        return {"kb": kb, "project": str(data.get("project", "")).strip(),
                "sub_kb": str(data.get("sub_kb", "")).strip()}

    async def api_ai_analyze_gaps(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            scope = _diagnosis_scope(body)
            plan = await anyio.to_thread.run_sync(plan_diagnosis, active_engine, scope, body)
            if request.url.path.endswith("/preview"):
                return JSONResponse(diagnoses.preview(plan, body.get("retry_id")))
            return JSONResponse({"task_id": diagnoses.start(plan, body)}, status_code=202)
        except Exception as exc:
            return _err(exc, action="model")

    async def api_cancel_diagnosis(request: Request) -> JSONResponse:
        try:
            diagnoses.stop(request.path_params["task_id"])
            return JSONResponse({"ok": True})
        except InputProblem as exc:
            return _err(exc, 409)

    async def api_ai_latest_report(request: Request) -> JSONResponse:
        try:
            scope = _diagnosis_scope(request.query_params)
            report = active_engine.studio_store.get_latest_ai_report(**scope)
            pending = active_engine.studio_store.get_latest_ai_report(**scope, pending=True)
            if pending:
                info = pending["coverage"]
                info.pop("fingerprint", None)
                pending["analyses"] = [part["writing_advice"] for part in info.pop("parts", {}).values()]
            task_id = request.query_params.get("task_id") or diagnoses.active(scope)
            task = task_tracker.get_task(task_id) if task_id else None
            if task and (task["kind"] != "gap_analysis" or task["meta"]["scope"] != scope):
                task = None
            return JSONResponse({"ok": True, "report": report, "pending": pending, "task": task})
        except Exception as exc:
            return _err(exc, action="save")

    async def api_file_oxr_parse(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(exc, 403, action="cloud")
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
                return _err("请先选择要处理的资料。")
            rel_in = _prepare_rel_path_for_fs(rel_path_raw)
            parsed_batch_pages = _parse_int_param(
                batch_pages, "batch_pages", allow_none=True, min_value=1
            )
            parsed_printed_start = _parse_int_param(
                printed_page_start, "printed_page_start", allow_none=True
            )
            target = _assert_within_root(root / rel_in, root)
            if not target.exists() or not target.is_file():
                return _err("找不到这份 PDF。请确认原文件还在，再刷新列表。", 404)
            if target.suffix.lower() != ".pdf":
                return _err("云端识别仅支持 PDF，请重新选择文件。")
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
                    retry_unavailable=body.get('retry_unavailable') is True,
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
                sync_report = await _sync_saved(kb, project, [output_rel], sync_cb)

            issues = sync_issues(sync_report, project=project, saved=[output_rel])
            feedback = _finish(
                tid,
                issues=issues, notice="已生成云端识别稿，请检查同步结果",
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
                    "feedback": feedback,
                    "sync_report": sync_report,
                }
            )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "cloud"))
                task_settled = True
            return _err(exc, 403, action="cloud")
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "cloud"))
                task_settled = True
            return _err(exc, 400, action="cloud")
        finally:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")

    async def api_file_local_ocr(request: Request) -> JSONResponse:
        try:
            _check_early_query_writable(request)
        except PermissionError as exc:
            return _err(exc, 403, action="ocr")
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
                return _err("请先选择要处理的资料。")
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
                return _err("找不到这份 PDF。请确认原文件还在，再刷新列表。", 404)
            if target.suffix.lower() != ".pdf":
                return _err("本地识别仅支持 PDF，请重新选择文件。")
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

            def protect_output(staged, pages):
                if target.with_suffix(".ocr.md").exists():
                    minimum = max(1, pages) * active_engine.config.parsing.auto_local_ocr_min_chars_per_page
                    if count_effective_ocr_chars(staged) < minimum:
                        raise InputProblem("识别出的文字太少，已保留已有识别稿。请核对扫描质量。")

            epoch = active_engine.studio_store.scan_epoch
            res = await anyio.to_thread.run_sync(
                lambda: parse_pdf_with_local_ocr(
                    target,
                    cache_dir=active_engine.config.model_cache_dir,
                    dpi=parsed_dpi,
                    batch_pages=parsed_batch_pages,
                    printed_page_start=parsed_printed_start,
                    progress_cb=_ocr_cb,
                    validate_output=protect_output,
                    ocr_images_fn=local_ocr_override,
                )
            )
            await anyio.to_thread.run_sync(scan_proof.store_ocr, active_engine.studio_store, kb, project,
                                           _canonical_rel_path(target,root), res, epoch)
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
                sync_report = await _sync_saved(kb, project, [output_rel], sync_cb,
                                                ocr_pair=(target, res.output_md))

            issues = sync_issues(sync_report, project=project, saved=[output_rel])
            feedback = _finish(
                tid,
                issues=issues, notice="已生成本地识别稿，请检查同步结果",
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
                    "feedback": feedback,
                    "sync_report": sync_report,
                }
            )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "ocr"))
                task_settled = True
            return _err(exc, 403, action="ocr")
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "ocr"))
                task_settled = True
            return _err(exc, 400, action="ocr")
        finally:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")

    async def api_page_ocr(request: Request) -> Response:
        if request.headers.get("x-paperrag-library") != library["id"]:
            return _err("请从当前资料库重新打开按页补扫。", 409)
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        action = body.get("action")
        job = None
        try:
            if action == "open":
                kb = _validate_kb(body.get("kb"))
                project = str(body.get("project", "")).strip() if kb == "primary" else ""
                root, ro = _resolve_scope_root(active_engine, kb, project)
                rel = _prepare_rel_path_for_fs(body.get("rel_path"))
                if any(part.startswith(".") for part in rel.split("/")) or Path(rel).is_absolute():
                    return _err("请选择资料库中的 PDF。", 400)
                result = await anyio.to_thread.run_sync(page_reviews.open, active_engine, kb, project, root, rel, ro)
            else:
                if action == "save":
                    job = task_tracker.start_task("page_ocr", "按页补扫", steps=[("save", "合并入库")],
                                                  task_id=_get_client_task_id(request, body),
                                                  stage_label="正在核对原件和页码", indeterminate=True)

                def on_save(stage, label):
                    task_tracker.update_task(job.task_id, stage=stage, stage_label=label, force=True)

                result = await anyio.to_thread.run_sync(
                    page_reviews.run, active_engine, body, _resolve_scope_root, on_save if job else None)
            if job:
                task_tracker.finish_task(job.task_id, summary=f"已补入 {len(body['pages'])} 页，可在原资料中检索")
            headers = {"Cache-Control": "no-store"}
            if isinstance(result, bytes):
                return Response(result, media_type="image/png", headers=headers)
            return JSONResponse(result, headers=headers)
        except Exception as exc:
            if job:
                task_tracker.fail_task(job.task_id, "补扫未保存。请核对原文件和本机检索设置后重试。")
            if isinstance(exc, FileNotFoundError):
                return _err(page_ocr.STALE, 409)
            if isinstance(exc, PermissionError):
                return _err("只读项目或链接文件不可修改。请在可写项目中选择原件。", 403)
            return _err(exc, 409 if str(exc) == page_ocr.STALE else 400, action="ocr")

    async def api_batch_local_ocr(request: Request) -> JSONResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        try:
            kb = _validate_kb(body.get("kb"))
            project = str(body.get("project", "")).strip() if kb == "primary" else ""
            root, is_ro = _resolve_scope_root(active_engine, kb, project)
            if is_ro:
                return _err("外部只读挂载目录不支持本地离线 OCR 落盘。请改用可写目录。", 403)
            if local_ocr_override is None and not is_local_ocr_available():
                return _err("当前电脑未检测到可用的本地离线 OCR 引擎，请改用云端 OXR 深度解析。", 400)

            raw_paths = body.get("paths")
            if not isinstance(raw_paths, list) or not raw_paths:
                return _err("请至少选择一份扫描 PDF。")
            if len(raw_paths) > 100:
                return _err("单批最多选择 100 份扫描 PDF，请分批处理。")

            overwrite = body.get("overwrite", False)
            scope = body.get("scope", "pending")
            if scope not in ("pending", "whole"):
                return _err("请选择仅识别待补扫页或整本识别。")
            listed = body.get("revisions")
            use_cloud = body.get("cloud_fallback", False)
            cloud_cfg = active_engine.config.oxr
            if type(use_cloud) is not bool or (use_cloud and (
                    scope != "pending" or overwrite or not isinstance(listed, dict)
                    or not _fallback_host() or body.get("confirmed_host") != _fallback_host()
                    or request.headers.get("x-paperrag-library") != library["id"])):
                return _err("请重新核对资料和云端接收地址，再授权按页补扫。", 409)
            if type(overwrite) is not bool or (listed is not None and not isinstance(listed, dict)):
                return _err("请刷新列表，重新选择要识别的 PDF。")
            parsed_dpi = _parse_int_param(body.get("dpi"), "dpi", default=180, min_value=120, max_value=300)
            parsed_batch_pages = _parse_int_param(
                body.get("batch_pages"), "batch_pages", default=10, min_value=1, max_value=25
            )

            clean_paths: list[str] = []
            seen: set[str] = set()
            for item in raw_paths:
                if not isinstance(item, str) or not item.strip():
                    continue
                rel_in = _prepare_rel_path_for_fs(item)
                target = check_unlinked(root / rel_in, root)
                if not target.is_file() or target.suffix.lower() != ".pdf":
                    return _err("所选 PDF 已变化或被移走。请刷新列表后重新选择。", 409)
                norm_rel = _canonical_rel_path(target, root)
                if norm_rel not in seen:
                    seen.add(norm_rel)
                    clean_paths.append(norm_rel)
            if not clean_paths:
                return _err("所选项目中没有可识别的 PDF 文件。")

            engine_label = get_local_ocr_engine_name() or (
                "Local Offline OCR" if local_ocr_override is not None else ""
            )
            min_cpp = active_engine.config.parsing.auto_local_ocr_min_chars_per_page

            changed = "PDF、识别稿或所在目录已变化。未保存本次识别结果，请刷新列表后重新选择。"

            def capture(rel):
                try:
                    if _resolve_scope_root(active_engine, kb, project, require_writable=True)[0] != root:
                        raise InputProblem(changed)
                    source = check_unlinked(root / rel, root)
                    dest = check_unlinked(source.with_suffix(".ocr.md"), root)
                    derived = find_valid_derived_text(source, root, active_engine.get_store(kb), project)
                    page_revision = active_engine.studio_store.get_annotation(kb, rel, project)["page_revision"]
                    revision = summary_revision(root, rel, derived, None, page_revision)
                    if listed is not None and listed.get(rel) != revision:
                        raise InputProblem(changed)
                    output_stamp = source_stamp(dest.stat()) if dest.exists() else None
                    digest = compute_file_sha256(source)
                    if summary_revision(root, rel, derived, None, page_revision) != revision:
                        raise InputProblem(changed)
                    return revision, digest, output_stamp
                except (OSError, ValueError):
                    raise InputProblem(changed) from None

            try:
                approved = await anyio.to_thread.run_sync(lambda: {p: capture(p) for p in clean_paths})
            except InputProblem:
                return _err(changed, 409)

            cloud_error = ""

            def fallback(path, number, verify):
                nonlocal cloud_error
                if cloud_error:
                    raise OperationProblem(cloud_error)
                def before_send():
                    verify()
                    if ocr_batches.stopping or active_engine.config.oxr != cloud_cfg:
                        raise OperationProblem("已停止后续云端请求，请核对剩余页。")
                try:
                    return recognize_visible_page(path, number, cloud_cfg, verify, oxr_transport_override,
                                                  before_send=before_send)
                except OperationProblem as exc:
                    cloud_error = str(exc)
                    raise

            def recognize(rel, progress_cb):
                def validate_selection():
                    if capture(rel) != approved[rel]:
                        raise InputProblem(changed)

                validate_selection()
                target = root / rel
                if not overwrite and find_valid_derived_text(target, root, active_engine.get_store(kb), project) is not None:
                    return None
                if scope == "pending":
                    result = page_ocr.draft_batch(
                        active_engine, kb, project, root, rel, approved[rel][1],
                        validate_selection, progress_cb, local_ocr_override, parsed_batch_pages, parsed_dpi,
                        fallback if use_cloud else None)
                    if result is not None:
                        return result

                def validate(staged, pages):
                    chars = count_effective_ocr_chars(staged)
                    if capture(rel) != approved[rel]:
                        raise InputProblem(changed)
                    if chars < max(1, pages) * min_cpp:
                        raise InputProblem("识别出的文字太少，已保留已有资料。请核对扫描质量后重试。")

                epoch = active_engine.studio_store.scan_epoch
                result = parse_pdf_with_local_ocr(
                    target, cache_dir=active_engine.config.model_cache_dir, dpi=parsed_dpi,
                    batch_pages=parsed_batch_pages, progress_cb=progress_cb,
                    ocr_images_fn=local_ocr_override, validate_output=validate,
                )
                scan_proof.store_ocr(active_engine.studio_store,kb,project,rel,result,epoch)
                return result

            async def _run_one(rel: str, progress_cb: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
                res = await anyio.to_thread.run_sync(recognize, rel, progress_cb)
                if res is None:
                    return {"status": "skipped"}
                if isinstance(res, dict):
                    return res
                progress_cb({"substage": "syncing", "page_count": res.total_pages, "recognized_pages": res.recognized_pages})
                output_rel = res.output_md.relative_to(root).as_posix()
                report = await _sync_saved(kb, project, [output_rel], progress_cb,
                                           ocr_pair=(root / rel, res.output_md))
                if not report.get("saved_searchable_count"):
                    return {"status": "failed", "reason": "识别稿已保存，尚未更新检索。请运行增量同步，无需重新识别。"}
                return {"status": "succeeded", "output_rel_path": output_rel}

            job_id = ocr_batches.start(
                clean_paths,
                cloud_fallback=use_cloud,
                doc_ids=await anyio.to_thread.run_sync(lambda: [
                    (active_engine.get_store(kb).indexed_source(str((root / rel).resolve())) or {}).get("doc_id")
                    for rel in clean_paths
                ]),
                engine_label=engine_label,
                kb=kb,
                project=project,
                overwrite=overwrite,
                run_one=_run_one,
            )
            return JSONResponse({
                "ok": True,
                "task_id": job_id,
                "total": len(clean_paths),
                "engine": engine_label,
                "queued": ocr_batches.is_queued(job_id),
            })
        except PermissionError as exc:
            return _err(exc, 403, action="ocr")
        except RuntimeError as exc:
            return _err(exc, 409, action="ocr")
        except Exception as exc:
            return _err(exc, 400, action="ocr")

    async def api_cancel_batch_local_ocr(request: Request) -> JSONResponse:
        task_id = str(request.path_params.get("task_id", "")).strip()
        if not task_id:
            return _err("缺少任务编号。")
        stopped = ocr_batches.cancel(task_id)
        return JSONResponse({"ok": True, "stopping": stopped})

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
                        with anyio.CancelScope(shield=True):
                            await anyio.to_thread.run_sync(_remove_pdf_upload, tmp_path)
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
            raise ValueError("没有读到完整的操作信息。请刷新页面后再试。") from exc
        if not isinstance(body, dict):
            raise ValueError("操作信息不完整。请刷新页面后再试。")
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
            return _err(exc, 400, action="pdf")
        finally:
            if tmp_cleanup:
                with anyio.CancelScope(shield=True):
                    await anyio.to_thread.run_sync(_remove_pdf_upload, tmp_cleanup)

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
                sync_report = await _sync_saved(kb, project, [saved_rel], sync_cb)

            issues = sync_issues(sync_report, project=project, saved=[saved_rel])
            feedback = _finish(
                tid,
                issues=issues, notice="切分文件已保存，请检查同步结果",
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
                    "feedback": feedback,
                    "sync_report": sync_report,
                }
            )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "pdf"))
                task_settled = True
            return _err(exc, 403, action="pdf")
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "pdf"))
                task_settled = True
            return _err(exc, 400, action="pdf")
        finally:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, "任务已取消或异常中断")
            if reserved_dest is not None:
                reserved_dest.unlink(missing_ok=True)
            if tmp_cleanup:
                with anyio.CancelScope(shield=True):
                    await anyio.to_thread.run_sync(_remove_pdf_upload, tmp_cleanup)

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
                        raise InputProblem("这份 RIS 文件没有内容。请重新导出题录后再选择。")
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
                raise ValueError("没有读到完整的操作信息。请刷新页面后再试。") from exc
            if not isinstance(payload, dict):
                raise ValueError("操作信息不完整。请刷新页面后再试。")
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
                raise InputProblem("找不到这份 RIS 文件。请重新选择导出的文件，或检查填写的位置。", "local_path")
            if ris_path.suffix.lower() not in {".ris", ".txt"}:
                raise ValueError("仅支持导入 .ris（或 Zotero 导出的 .txt）书目文件。")
            ris_text = decode_ris_bytes(ris_path.read_bytes())
            if not ris_text.strip():
                raise InputProblem("这份 RIS 文件没有内容。请重新导出题录后再选择。")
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
            return _err(exc, 400, action="ris")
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

            def copy_attachments():
                with _get_dest_lock(dest_dir):
                    return import_ris_records(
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

            result = await anyio.to_thread.run_sync(copy_attachments)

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
                sync_report = await _sync_saved(kb, project, result["saved"] + result["skipped_duplicates"], sync_cb)

            issues = sync_issues(sync_report, project=project, saved=result["saved"] + result["skipped_duplicates"])
            sync_count = len(issues)
            issues.extend({"file": item["title"], "reason": item["reason"], "kind": "import"} for item in result["errors"])
            issues.extend({"file": name, "reason": "没有找到附件，可选择生成摘要卡。", "kind": "skipped"}
                          for name in result["skipped_no_file"])
            feedback = _finish(
                tid,
                issues=issues, notice=(f"已保存 {len(result['saved'])} 份，未完成 {len(result['errors'])} 条，"
                 f"重复 {len(result['skipped_duplicates'])} 条，无附件跳过 {len(result['skipped_no_file'])} 条"
                 + (f"，同步需检查 {sync_count} 份" if sync_count else "")),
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
                    "feedback": feedback,
                    "sync_report": sync_report,
                }
            )
        except PermissionError as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "ris"))
                task_settled = True
            return _err(exc, 403, action="ris")
        except Exception as exc:
            if task_started and not task_settled:
                task_tracker.fail_task(tid, explain(exc, "ris"))
                task_settled = True
            return _err(exc, 400, action="ris")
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
                    return _err("快照格式不受支持。请重新加载采集插件后再试。", 415)
                if not re.fullmatch(r"[0-9]{1,8}", size) or int(size) > MAX_REQUEST:
                    return _err("快照过大或无法确认大小，未保存。请关闭联网补图，或打开单篇文章再试。", 413)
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
                    return _err("快照内容不完整，未保存。请刷新文章页面后重新采集。")

            if kb not in ("theory", "primary"):
                return _err("请重新选择理论文献库或一手资料库中的子库。", 400)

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
                authors_list = [a.strip() for a in re.split(r"[;；、,，]+", raw_authors) if a.strip()]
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
                        volume=str(meta.get("volume") or ""),
                        issue=str(meta.get("issue") or ""),
                        pages=str(meta.get("pages") or ""),
                        snippet=str(meta.get("snippet") or ""),
                        platform=str(meta.get("platform") or ""),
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
                    sync_report = await _sync_saved(kb, project, [res["relative_path"]])
                    if sync_issues(sync_report, project=project, saved=[res["relative_path"]]):
                        res["sync_warning"] = "文件已保存，但检索内容需要检查。请在工作台中查看这份资料。"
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
                            _finish(
                                tid, issues=sync_issues(rep.to_dict(), project=project, saved=[res["relative_path"]]),
                                notice="浏览器采集已保存，请检查同步结果",
                                summary=f"浏览器采集入库完成（{res['filename']}）",
                                detail=f"新增 {len(rep.added)} · 警告 {len(rep.warnings)}",
                            )
                            bg_settled = True
                        except Exception as exc:
                            task_tracker.fail_task(tid, "采集文件已保存，同步未完成。" + explain(exc, "sync"))
                            bg_settled = True
                        finally:
                            if not bg_settled:
                                task_tracker.fail_task(tid, "后台同步任务异常中断")

                    try:
                        clipper_sync_executor.submit(_bg_sync)
                    except BaseException as exc:
                        res["sync_warning"] = "文件已保存，后台同步未能启动。请在工作台点击「立即增量同步双库」。"
                        task_tracker.fail_task(tid, res["sync_warning"])
                    else:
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
            return _err(exc, 403, action="clip")
        except FileNotFoundError as exc:
            return _err(exc, 404, action="clip")
        except Exception as exc:
            return _err(exc, 400, action="clip")

    async def api_clipper_reveal_extension(request: Request) -> JSONResponse:
        ext_dir = _resolve_extension_dir()
        if not ext_dir.exists() or not ext_dir.is_dir():
            return _err("找不到采集插件。请重新解压完整安装包，再打开插件目录。", 404)
        try:
            if reveal_handler_override is not None:
                reveal_handler_override(ext_dir)
            else:
                reveal_in_file_manager(ext_dir, mode="open")
            return JSONResponse({"ok": True, "path": str(ext_dir)})
        except Exception as exc:
            return _err(exc, 400, action="open")

    routes = [
        Route("/api/evidence/{action:path}", api_evidence, methods=["POST"]),
        Route("/", index_page, methods=["GET"]),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/overview", api_overview, methods=["GET"]),
        Route("/api/files", api_files, methods=["GET"]),
        Route("/api/file/preview", api_file_preview, methods=["GET"]),
        Route("/api/backup/list", api_backup_list, methods=["POST"]),
        Route("/api/backup/run", api_backup_run, methods=["POST"]),
        Route("/api/file/scan-proof", api_scan_proof, methods=["POST"]),
        Route("/api/file/scan-citation", api_scan_citation, methods=["POST"]),
        Route("/api/settings/scan-cache", api_scan_cache, methods=["GET", "POST"]),
        Route("/api/file/locate-page", api_file_locate_page, methods=["POST"]),
        Route("/api/file/raw", api_file_raw, methods=["GET"]),
        Route("/api/file/snapshot", api_file_snapshot, methods=["GET"]),
        Route("/api/file/reveal", api_file_reveal, methods=["POST"]),
        Route("/api/file/classify", api_material_preview, methods=["POST"]),
        Route("/api/file/upload", api_file_upload, methods=["POST"]),
        Route("/api/transcription/bound-audio", api_transcription_bound_audio, methods=["GET"]),
        Route("/api/transcription/{action:str}", api_transcription, methods=["POST"]),
        Route("/api/file/move", api_file_move, methods=["POST"]),
        Route("/api/file/trash", api_file_trash, methods=["POST"]),
        Route("/api/file/oxr-parse", api_file_oxr_parse, methods=["POST"]),
        Route("/api/file/local-ocr", api_file_local_ocr, methods=["POST"]),
        Route("/api/file/page-ocr", api_page_ocr, methods=["POST"]),
        Route("/api/ocr/batch", api_batch_local_ocr, methods=["POST"]),
        Route("/api/ocr/batch/{task_id:str}/cancel", api_cancel_batch_local_ocr, methods=["POST"]),
        Route("/api/pdf/inspect-toc", api_pdf_inspect_toc, methods=["POST"]),
        Route("/api/pdf/slice-import", api_pdf_slice_import, methods=["POST"]),
        Route("/api/ris/preview", api_ris_preview, methods=["POST"]),
        Route("/api/ris/import", api_ris_import, methods=["POST"]),
        Route("/api/bibliography/{action:str}", api_bibliography, methods=["POST"]),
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
        Route("/api/sync/jobs", api_sync_jobs, methods=["GET"]),
        Route("/api/sync/progress", api_sync_progress, methods=["GET"]),
        Route("/api/search", api_search, methods=["POST"]),
        Route("/api/settings/reranker", api_settings_reranker_put, methods=["PUT"]),
        Route("/api/settings/performance", api_settings_performance, methods=["GET", "POST"]),
        Route("/api/settings/mcp", api_settings_mcp, methods=["GET"]),
        Route("/api/settings/mcp/check", api_settings_mcp_check, methods=["POST"]),
        Route("/api/settings/llm", api_settings_llm_get, methods=["GET"]),
        Route("/api/settings/llm", api_settings_llm_put, methods=["PUT"]),
        Route("/api/settings/llm/test", api_settings_llm_test, methods=["POST"]),
        Route("/api/ai/summarize-doc", api_ai_summarize_doc, methods=["POST"]),
        Route("/api/ai/summarize-batch", api_batch_summarize, methods=["POST"]),
        Route("/api/ai/summarize-batch/{task_id:str}/cancel", api_cancel_batch, methods=["POST"]),
        Route("/api/ai/analyze-gaps/preview", api_ai_analyze_gaps, methods=["POST"]),
        Route("/api/ai/analyze-gaps/{task_id:str}/cancel", api_cancel_diagnosis, methods=["POST"]),
        Route("/api/ai/analyze-gaps", api_ai_analyze_gaps, methods=["POST"]),
        Route("/api/ai/latest-report", api_ai_latest_report, methods=["GET"]),
        Route("/api/review-eval/{action:str}", api_review_eval, methods=["POST"]),
        Route("/api/privacy/{action:str}", api_privacy, methods=["POST"]),
        Route("/api/consistency/{action:str}", api_consistency, methods=["POST"]),
        Route("/api/review/{action:str}", api_review, methods=["POST"]),
        Route("/api/cleaning/overview", api_cleaning_overview, methods=["GET"]),
        Route("/api/clipper/targets", api_clipper_targets, methods=["GET", "POST"]),
        Route("/api/clipper/import", api_clipper_import, methods=["POST"]),
        Route(_SNAPSHOT_PATH, api_clipper_import, methods=["POST"]),
        Route("/api/clipper/reveal-extension", api_clipper_reveal_extension, methods=["POST"]),
    ]

    if WEB_ASSETS_DIR.exists():
        routes.append(
            Mount("/assets", app=_NoCacheStaticFiles(directory=str(WEB_ASSETS_DIR)), name="assets")
        )

    async def periodic_backup(stop):
        delay = 30
        while not stop.is_set():
            with anyio.move_on_after(delay):
                await stop.wait()
            if stop.is_set():
                return
            delay = 60
            if library["busy"] or library["requests"] or task_tracker.snapshot()["active"] or review_jobs.running:
                continue
            try:
                if not backup.due(active_engine.config):
                    continue
            except Exception:
                logger.warning("Automatic backup schedule unavailable")
                delay = 3600
                continue
            library["busy"] = True
            tid = task_tracker.start_task("backup", "定期轻量备份", steps=[]).task_id
            def progress(stage, done, total):
                task_tracker.update_task(tid, stage_label=stage, current=done or 0, total=total or 0,
                                         percent=100*done/total if total else None, indeterminate=not total)
            try:
                active_engine.reload_config_if_changed()
                def guarded_backup():
                    with sync_jobs.transfer_guard(active_engine):
                        return backup.automatic(active_engine.config, progress)
                name = await anyio.to_thread.run_sync(guarded_backup)
                task_tracker.finish_task(tid, summary="定期备份已校验", detail=name)
            except Exception:
                task_tracker.fail_task(tid, "定期备份未完成，请检查磁盘和资料目录。将在一小时后重试。")
                delay = 3600
            finally:
                library["busy"] = False

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette):
        stop = anyio.Event()
        try:
            async with anyio.create_task_group() as group:
                group.start_soon(periodic_backup, stop)
                try:
                    yield
                finally:
                    stop.set()
        finally:
            await anyio.to_thread.run_sync(lambda: sync_executor.shutdown(wait=True))
            await transcriptions.close()
            await evaluations.close()
            await privacy.close()
            await consistency.close()
            await review_jobs.close()
            review_index.close()
            await diagnoses.close()
            await batches.close()
            await ocr_batches.close()
            # A running import can still be using SQLite and the embedding model.
            # Drain it off the event loop before releasing those native resources.
            await anyio.to_thread.run_sync(
                lambda: clipper_sync_executor.shutdown(wait=True, cancel_futures=True)
            )
            if owns_engine:
                active_engine.close()

    starlette_app = Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(_RequestFeedback), Middleware(_LibraryGate, state=library)])
    starlette_app.state.clipper_sync_executor = clipper_sync_executor
    starlette_app.state.task_tracker = task_tracker
    return _ClipperCorsMiddleware(starlette_app, _resolve_extension_dir())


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

    try:
        cfg = load_config(args.config)
    except Exception as exc:
        print(explain(exc, "config"), file=sys.stderr)
        raise SystemExit(1) from None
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
        logging.error("工作台启动未完成。请检查配置和安装文件，再重新启动。")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
