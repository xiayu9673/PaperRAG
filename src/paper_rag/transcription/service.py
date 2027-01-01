"""Local audio previews, one-use authorizations, batch/segment runs and resumable transcription."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import threading
import time
from typing import BinaryIO
from urllib.parse import quote

import anyio
from paper_rag.resources import Capacity, requested
from starlette.responses import JSONResponse, StreamingResponse, Response
from functools import lru_cache
from paper_rag.recognition_guard import identity

from paper_rag.feedback import InputProblem, explain
from paper_rag.materials import validate_kind
from paper_rag.platform_utils import check_unlinked, write_recognition
from paper_rag.review_text import parse_transcript_json
from paper_rag.studio_db import normalize_relative_path

from . import audio, crosscheck, doubao, filetrans, hunyuan, ledger, qwen, secrets_store

EXPIRED = "录音预览已过期或项目已变动。请重新选择录音，核对范围。"
CACHE = ".paper-rag-transcription"
AUDIO_CACHE = "audio"
TTL = 15 * 60
ENGINE_FLASH = "flash"
ENGINE_QWEN4 = "qwen4"
ENGINE_FILETRANS = "filetrans"
MAX_HOTWORDS = 200
MAX_BATCH_FILES = 50
MAX_QUEUED_TASKS = 20
_HEX64 = re.compile(r"[a-f0-9]{64}")
_BATCH_ID = re.compile(r"[a-f0-9]{16,32}")
_AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".m4a"})
_AUDIO_MIMES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4"}


def _stamp(path: Path) -> tuple:
    st = path.stat()
    return str(path), st.st_dev, st.st_ino


def _legacy_identity(audio_sha256: str, boundaries: list[int], mode: str, folder: str) -> str:
    values = [audio_sha256, boundaries, mode, folder, qwen.MODEL]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _identity(
    project: str,
    audio_sha256: str,
    boundaries: list[int],
    mode: str,
    folder: str,
    model: str,
    workspace: str,
    speaker_count: int | None,
    hotwords: list[str] | None = None,
) -> str:
    values: list = [project, audio_sha256, boundaries, mode, folder, model, workspace, speaker_count]
    if hotwords:
        values.append(sorted(hotwords))
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def _engine_from_model(model: str) -> str:
    if model == filetrans.MODEL:
        return ENGINE_FILETRANS
    if model == qwen.MODEL_V4:
        return ENGINE_QWEN4
    return ENGINE_FLASH


def _model_for(engine: str) -> str:
    if engine == ENGINE_FILETRANS:
        return filetrans.MODEL
    if engine == ENGINE_QWEN4:
        return qwen.MODEL_V4
    return qwen.MODEL


def _endpoint_for(engine: str, workspace: str) -> str:
    return filetrans.endpoint(workspace) if engine == ENGINE_FILETRANS else qwen.endpoint(workspace)


def _estimate_for(engine: str, seconds: float) -> list[float]:
    if engine == ENGINE_FILETRANS:
        return filetrans.estimate(seconds)
    return qwen.estimate(seconds, _model_for(engine))


def _clip_context(results: list[dict]) -> str:
    """Carry the tail of the latest completed clip as free context for Qwen-Audio-4-ASR."""
    # Silence is a boundary. Do not borrow a different, older speaker's line.
    return " ".join(str(results[-1].get("text") or "").split())[-320:] if results else ""


def _clip_options(engine: str, values, *, segment=False) -> dict:
    """Only these two choices can travel from a preview to a Qwen 4 request."""
    if engine != ENGINE_QWEN4:
        return {}
    scene = values.get("acoustic_scene", "far_field")
    if scene not in ("near_field", "far_field"):
        raise InputProblem("请重新选择录音场景。")
    carry = values.get("carry_context", True)
    if isinstance(carry, str) and carry in ("true", "false"):
        carry = carry == "true"
    if type(carry) is not bool:
        raise InputProblem("请核对是否附带上一片转写文字。")
    return {"acoustic_scene": scene, "carry_context": carry and not segment}


def _parse_engine(value: object) -> str:
    engine = str(value or ENGINE_FLASH).strip().lower()
    if engine not in (ENGINE_FLASH, ENGINE_QWEN4, ENGINE_FILETRANS):
        raise InputProblem("请选择整段转写、千问 4 ASR 分片转写或 Flash 分片转写。")
    return engine


def _parse_mode(engine: str, value: object) -> str:
    mode = str(value or "").strip()
    allowed = ("dialect", "speakers", "both") if engine in (ENGINE_FILETRANS, ENGINE_QWEN4) else ("dialect", "speakers")
    if mode not in allowed:
        raise InputProblem("请先选择转写方式。")
    return mode


def _parse_speaker_count(engine: str, mode: str, value: object) -> int | None:
    if engine != ENGINE_FILETRANS or mode not in ("speakers", "both"):
        return None
    raw = "" if value is None else str(value).strip()
    if not raw:
        return None
    if not re.fullmatch(r"\d{1,3}", raw):
        raise InputProblem("预计说话人数请填写 2 到 100 之间的整数，或留空自动识别。", "speaker_count")
    count = int(raw)
    if not 2 <= count <= 100:
        raise InputProblem("预计说话人数请填写 2 到 100 之间的整数，或留空自动识别。", "speaker_count")
    return count


def _default_remote() -> dict:
    return {"phase": "ready", "task_id": "", "submitted_at": 0}


def _normalize_remote(raw: object) -> dict:
    if not isinstance(raw, dict):
        return _default_remote()
    phase = str(raw.get("phase") or "ready")
    if phase not in ("ready", "uncertain", "submitted", "failed"):
        raise InputProblem("上次转写的云端进度已损坏。请检查本机文件或放弃进度。")
    task_id = str(raw.get("task_id") or "")
    submitted_at = raw.get("submitted_at")
    return {
        "phase": phase,
        "task_id": task_id,
        "submitted_at": submitted_at if type(submitted_at) is int and submitted_at >= 0 else 0,
    }


def _snapshot(root: Path, job: str) -> Path:
    if not _HEX64.fullmatch(job):
        raise InputProblem(EXPIRED)
    return check_unlinked(root / CACHE / (job + ".pending"), root)


def _batch_path(root: Path, batch_id: str) -> Path:
    if not _BATCH_ID.fullmatch(batch_id):
        raise InputProblem("批量任务标识无效。")
    return check_unlinked(root / CACHE / f"batch-{batch_id}.batch", root)


def _audio_dir(root: Path) -> Path:
    return check_unlinked(root / CACHE / AUDIO_CACHE, root)


def _audio_meta_path(root: Path, sha256: str) -> Path:
    if not _HEX64.fullmatch(sha256):
        raise InputProblem("录音校验标识无效。")
    return check_unlinked(root / CACHE / AUDIO_CACHE / f"{sha256}.binding", root)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=64)
def _verified_digest(path, stamp):
    with path.open("rb") as stream:
        if identity(os.fstat(stream.fileno())) != stamp:
            return None
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
        return actual if identity(os.fstat(stream.fileno())) == stamp else None


def _use_cached_digest():
    # File replacement and Windows timestamp aliases must not reuse a digest.
    return os.name != "nt"


def _playable(path, expected, *, keep=None):
    """Check the name and descriptor independently, then retain the checked handle.

    On Windows stat(path) and fstat(fd) need not expose identical metadata
    immediately after replacing a temporary recording. Never trust the name
    alone: verify the bytes read through the handle used for playback.
    """
    path_stamp = identity(path.stat())
    cached = _use_cached_digest()
    if cached and _verified_digest(path, path_stamp) != expected:
        return None
    with ExitStack() as opened:
        stream = opened.enter_context(path.open("rb"))
        handle_stamp = identity(os.fstat(stream.fileno()))
        if cached:
            if handle_stamp != path_stamp:
                return None
        elif (handle_stamp[:3] != path_stamp[:3]
              or hashlib.file_digest(stream, "sha256").hexdigest() != expected):
            return None
        if (identity(os.fstat(stream.fileno())) != handle_stamp
                or identity(path.stat()) != path_stamp or path.is_symlink()):
            return None
        if keep is not None:
            keep(stream)
            opened.pop_all()
        return handle_stamp


class _VerifiedAudio(StreamingResponse):
    """Stream the same file handle checked before response headers are sent."""
    def __init__(self, stream, stamp, start, end, status, mime, headers):
        self._stream = stream
        def read():
            stream.seek(start)
            left = end - start
            while left:
                chunk = stream.read(min(256 * 1024, left))
                if not chunk or identity(os.fstat(stream.fileno())) != stamp:
                    return
                left -= len(chunk)
                yield chunk
        super().__init__(read(), status_code=status, media_type=mime, headers=headers)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._stream.close()


def _transcript_audio_sha256(path: Path) -> str:
    if path.suffix.lower() != ".json" or path.is_symlink() or not path.is_file():
        return ""
    try:
        if path.stat().st_size > 16 * 1024 * 1024:
            return ""
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return ""
    source = data.get("source") if isinstance(data, dict) else None
    sha = str(source.get("audio_sha256") or "") if isinstance(source, dict) else ""
    return sha if _HEX64.fullmatch(sha) else ""


def _manual_binding_path(root: Path, rel_path: str) -> Path:
    norm_rel = normalize_relative_path(rel_path)
    if not norm_rel or any(part.startswith(".") for part in norm_rel.split("/")):
        raise InputProblem("缺少目标访谈稿路径。")
    key = hashlib.sha256(norm_rel.encode("utf-8")).hexdigest()
    audio_dir = _audio_dir(root)
    return check_unlinked(audio_dir / f"link_{key}.binding", audio_dir)


def _manual_link(root: Path, rel_path: str) -> dict | None:
    """Read a local pointer for maintenance. Playback must verify the source as well."""
    try:
        link_path = _manual_binding_path(root, rel_path)
        if not link_path.is_file() or link_path.is_symlink():
            return None
        data = json.loads(link_path.read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if normalize_relative_path(str(data.get("rel_path") or "")) != normalize_relative_path(rel_path):
        return None
    sha = data.get("audio_sha256")
    return data if isinstance(sha, str) and _HEX64.fullmatch(sha) else None


def _read_manual_binding_sha(root: Path, rel_path: str) -> str:
    return (_manual_link(root, rel_path) or {}).get("audio_sha256", "")


def _write_binding(path: Path, data: dict) -> None:
    write_recognition(path, json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def _remove_manual_ref(root: Path, sha256: str, rel_path: str) -> None:
    if not _HEX64.fullmatch(sha256):
        return
    norm_rel = normalize_relative_path(rel_path)
    try:
        meta_path = _audio_meta_path(root, sha256)
    except InputProblem:
        return
    if not meta_path.is_file() or meta_path.is_symlink():
        return
    try:
        meta = json.loads(meta_path.read_bytes())
    except (OSError, ValueError):
        return
    if not isinstance(meta, dict):
        return
    manual_paths = [
        str(x) for x in (meta.get("manual_paths") or [])
        if isinstance(x, str) and x and normalize_relative_path(x) != norm_rel
    ]
    if manual_paths != (meta.get("manual_paths") or []):
        meta["manual_paths"] = manual_paths
        write_recognition(meta_path, json.dumps(meta, ensure_ascii=False, separators=(",", ":")))


_AUDIO_WARNING = "访谈稿已保存。请打开该稿，点「关联录音」选择原文件，无需重新转写。"


def _persist_audio_binding(
    root: Path,
    *,
    sha256: str,
    name: str,
    suffix: str,
    stream: BinaryIO | None = None,
    source_path: str = "",
    rel_path: str = "",
    manual_rel_path: str = "",
) -> dict | None:
    """Persist local-only playback binding under hidden 0o700 .paper-rag-transcription/audio."""
    if not _HEX64.fullmatch(sha256):
        return None
    ext = suffix.lower() if suffix else ""
    if ext not in _AUDIO_SUFFIXES:
        return None
    cache_root = check_unlinked(root / CACHE, root)
    cache_root.mkdir(mode=0o700, exist_ok=True)
    audio_dir = _audio_dir(root)
    audio_dir.mkdir(mode=0o700, exist_ok=True)
    meta_path = _audio_meta_path(root, sha256)
    existing: dict = {}
    if meta_path.is_file() and not meta_path.is_symlink():
        try:
            loaded = json.loads(meta_path.read_bytes())
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}

    clean_name = Path(str(name or "").replace("\\", "/")).name.strip() or f"录音{ext}"
    stored = str(existing.get("stored") or "")
    saved_source = str(existing.get("source_path") or "")
    source_stamp = existing.get("source_stamp") if isinstance(existing.get("source_stamp"), list) else []

    if stream is not None:
        stored_name = f"{sha256}{ext}"
        dest = check_unlinked(audio_dir / stored_name, audio_dir)
        # Rebinding must repair a damaged cache even when the filename still matches.
        if not dest.is_file() or _file_sha256(dest) != sha256:
            stream.seek(0)
            fd, tmp_name = tempfile.mkstemp(prefix=".audio-", suffix=ext, dir=str(audio_dir))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as out:
                    os.chmod(tmp_path, 0o600)
                    digest = hashlib.sha256()
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                        out.write(chunk)
                if digest.hexdigest() != sha256:
                    raise InputProblem("录音内容已变化，请重新选择原文件。")
                os.replace(tmp_path, dest)
            except BaseException:
                tmp_path.unlink(missing_ok=True)
                raise
            finally:
                try:
                    stream.seek(0)
                except OSError:
                    pass
        stored = stored_name
    elif source_path:
        p = Path(source_path).expanduser().resolve()
        if p.is_file() and not p.is_symlink() and p.suffix.lower() in _AUDIO_SUFFIXES:
            st = p.stat()
            # A folder import keeps a reference. The file can change after preview.
            if _file_sha256(p) != sha256:
                raise InputProblem("录音内容已变化，请重新选择原文件。")
            saved_source = str(p)
            source_stamp = [int(st.st_size), int(st.st_mtime_ns)]
            ext = p.suffix.lower()
            clean_name = p.name

    if not stored and not saved_source:
        return None

    unlinked = [
        str(x) for x in (existing.get("unlinked_paths") or [])
        if isinstance(x, str) and x
    ]
    manual_paths = [
        str(x) for x in (existing.get("manual_paths") or [])
        if isinstance(x, str) and x
    ]
    norm_rel = normalize_relative_path(rel_path) if rel_path else ""
    if norm_rel and norm_rel in unlinked:
        unlinked = [x for x in unlinked if x != norm_rel]
    norm_manual = normalize_relative_path(manual_rel_path) if manual_rel_path else ""
    if norm_manual:
        if norm_manual in unlinked:
            unlinked = [x for x in unlinked if x != norm_manual]
        if norm_manual not in manual_paths:
            manual_paths.append(norm_manual)

    meta = {
        "sha256": sha256,
        "name": clean_name,
        "ext": ext,
        "stored": stored,
        "source_path": saved_source,
        "source_stamp": source_stamp,
        "unlinked_paths": unlinked,
        "manual_paths": manual_paths,
    }
    write_recognition(meta_path, json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
    return meta


def _maybe_prune_unbound_audio(root: Path, sha256: str) -> None:
    """Remove local cached audio copy if no transcript or pending job references it."""
    if not _HEX64.fullmatch(sha256):
        return
    try:
        meta_path = _audio_meta_path(root, sha256)
    except InputProblem:
        return
    if not meta_path.is_file() or meta_path.is_symlink():
        return
    try:
        meta = json.loads(meta_path.read_bytes())
    except (OSError, ValueError):
        return
    if not isinstance(meta, dict):
        return
    unlinked = set(str(x) for x in (meta.get("unlinked_paths") or []) if isinstance(x, str))
    # Check active manually bound transcripts in the project
    for mrel in (meta.get("manual_paths") or []):
        if not isinstance(mrel, str) or not mrel:
            continue
        norm_mrel = normalize_relative_path(mrel)
        if norm_mrel in unlinked:
            continue
        # A trashed transcript may return with its original bytes. Never prune its shared recording.
        if _read_manual_binding_sha(root, norm_mrel) == sha256:
            return
    # Check active transcripts in the project
    for match in _existing_transcripts(root, sha256):
        if normalize_relative_path(match["path"]) not in unlinked:
            return
    # Check pending checkpoints in .paper-rag-transcription
    cache_dir = check_unlinked(root / CACHE, root)
    if cache_dir.is_dir():
        for p in cache_dir.glob("*.pending"):
            if p.is_symlink() or not p.is_file():
                continue
            try:
                saved = json.loads(p.read_bytes())
                if isinstance(saved, dict) and saved.get("audio_sha256") == sha256:
                    return
            except (OSError, ValueError):
                continue
    stored = str(meta.get("stored") or "")
    if stored:
        try:
            audio_dir = _audio_dir(root)
            check_unlinked(audio_dir / stored, audio_dir).unlink(missing_ok=True)
        except (OSError, InputProblem):
            pass
    if unlinked:
        # Another transcript may reuse this SHA later. Forget the media location,
        # but never turn an explicit unlink back into an implicit association.
        _write_binding(meta_path, {"sha256": sha256, "unlinked_paths": sorted(unlinked)})
    else:
        meta_path.unlink(missing_ok=True)


def _load_pending(root: Path, job: str) -> tuple[dict | None, str]:
    path = _snapshot(root, job)
    if not path.exists():
        return None, ""
    raw = path.read_bytes()
    try:
        saved = json.loads(raw)
    except ValueError:
        raise InputProblem("上次转写的进度不完整。请先检查本机文件。") from None
    if not isinstance(saved, dict) or saved.get("id") != job or not isinstance(saved.get("results"), list):
        raise InputProblem("上次转写的进度不完整。请先检查本机文件。")
    return saved, hashlib.sha256(raw).hexdigest()


def _prior(root: Path, job: str) -> tuple[list, str, dict | None]:
    saved, fingerprint = _load_pending(root, job)
    if saved is None:
        return [], "", None
    return saved["results"], fingerprint, saved


def _existing_transcripts(root: Path, audio_sha256: str) -> list[dict]:
    """Scan saved transcripts in the same project for identical audio_sha256."""
    if not audio_sha256:
        return []
    needle = audio_sha256.encode("ascii")
    matches: list[dict] = []
    for path in sorted(root.rglob("*.json")):
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        if any(part.startswith(".") for part in rel.parts) or path.is_symlink():
            continue
        try:
            checked = check_unlinked(path, root)
            if not checked.is_file() or checked.stat().st_size > 16 * 1024 * 1024:
                continue
            raw = checked.read_bytes()
            if needle not in raw:
                continue
            data = json.loads(raw)
        except (OSError, ValueError, InputProblem):
            continue
        source = data.get("source") if isinstance(data, dict) else None
        if isinstance(source, dict) and source.get("audio_sha256") == audio_sha256:
            model = str(source.get("model") or "")
            engine = str(source.get("engine") or _engine_from_model(model))
            matches.append({
                "path": rel.as_posix(),
                "name": path.name,
                "model": model,
                "engine": engine,
                "mode": str(source.get("mode") or ""),
            })
    return matches


def _sum_usage(results: list[dict]) -> dict:
    keys = ("input_tokens", "output_tokens", "total_tokens", "duration")
    totals: dict[str, int] = {}
    for key in keys:
        vals = [r.get("usage", {}).get(key) for r in results if isinstance(r.get("usage"), dict)]
        ints = [v for v in vals if type(v) is int and v >= 0]
        if ints and len(ints) == len(results):
            totals[key] = sum(ints)
    return totals


def _is_account_stop_error(message: str) -> bool:
    return any(s in message for s in ("访问授权无效", "没有接受本次授权", "账户额度", "核对额度"))


def _scan_audio_folder(directory: Path) -> list[Path]:
    if not directory.exists() or not directory.is_dir():
        raise InputProblem("未找到所选录音文件夹，请重新选择。")
    resolved = directory.resolve()
    found: list[Path] = []
    for item in sorted(resolved.rglob("*")):
        try:
            rel = item.relative_to(resolved)
        except ValueError:
            continue
        if any(part.startswith(".") for part in rel.parts) or item.is_symlink():
            continue
        if item.is_file() and item.suffix.lower() in _AUDIO_SUFFIXES:
            found.append(item)
            if len(found) > MAX_BATCH_FILES:
                raise InputProblem(f"单次批量导入最多支持 {MAX_BATCH_FILES} 份录音，请分批选择。")
    if not found:
        raise InputProblem("所选文件夹中没有找到 MP3、M4A 或 WAV 录音文件。")
    return found


@dataclass
class Draft:
    recording: audio.Recording | None
    project: str
    folder: str
    filename: str
    mode: str
    workspace: str
    root_id: tuple
    job: str
    previous: str
    results: list
    engine: str = ENGINE_FLASH
    speaker_count: int | None = None
    hotwords: list[str] = field(default_factory=list)
    audio_sha256: str = ""
    duration_ms: int = 0
    source_audio_path: str = ""
    source_audio_name: str = ""
    clip_options: dict = field(default_factory=dict)
    remote: dict = field(default_factory=_default_remote)
    expires: float = field(default_factory=lambda: time.monotonic() + TTL)
    stopping: bool = False
    saving: bool = False
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)

    def __post_init__(self):
        if self.recording is not None:
            if not self.audio_sha256:
                self.audio_sha256 = self.recording.sha256
            if not self.duration_ms:
                self.duration_ms = round(1000 * self.recording.boundaries[-1] / audio.RATE)

    @property
    def model(self) -> str:
        return _model_for(self.engine)

    @property
    def total(self) -> int:
        if self.recording is not None:
            return len(self.recording.boundaries) - 1
        return 1

    @property
    def needs_key(self) -> bool:
        if self.engine == ENGINE_FILETRANS:
            return not self.results and self.remote["phase"] in ("ready", "submitted")
        return len(self.results) < self.total

    def times(self) -> list[int]:
        if self.recording is not None:
            return [round(1000 * pos / audio.RATE) for pos in self.recording.boundaries]
        return [0, self.duration_ms]

    def close_audio(self) -> None:
        if self.recording is not None:
            self.recording.close()

    def preview(self, token: str) -> dict:
        times = self.times()
        done = len(self.results)
        if self.engine == ENGINE_FILETRANS:
            phase = self.remote["phase"]
            needs_upload = not self.results and phase == "ready"
            can_start = bool(self.results) or phase in ("ready", "submitted")
            est = filetrans.estimate(self.duration_ms / 1000) if needs_upload else [0, 0]
            data = dict(
                token=token,
                job=self.job,
                name=self.filename,
                project=self.project,
                folder=self.folder,
                engine=self.engine,
                mode=self.mode,
                speaker_count=self.speaker_count,
                hotwords=list(self.hotwords),
                model=self.model,
                endpoint=_endpoint_for(self.engine, self.workspace),
                workspace=self.workspace,
                total=1,
                done=done,
                start_ms=0,
                duration_ms=self.duration_ms,
                estimate=est,
                remote_phase=phase,
                remote_task_id=self.remote["task_id"],
                submitted_at=self.remote["submitted_at"],
                can_start=can_start,
                needs_key=self.needs_key,
                temp_ttl_hours=filetrans.TEMP_TTL_HOURS,
                result_ttl_hours=filetrans.RESULT_TTL_HOURS,
                diarization_long_warning=(
                    self.mode in ("speakers", "both")
                    and self.duration_ms > filetrans.DIARIZATION_WARN_SECONDS * 1000
                ),
            )
            if self.recording is not None:
                data["upload_container"] = self.recording.container
                data["upload_bytes"] = self.recording.byte_size
            return data
        start = times[done]
        return dict(
            token=token,
            job=self.job,
            name=self.filename,
            project=self.project,
            folder=self.folder,
            engine=self.engine,
            mode=self.mode,
            speaker_count=None,
            hotwords=list(self.hotwords),
            model=self.model,
            endpoint=_endpoint_for(self.engine, self.workspace),
            workspace=self.workspace,
            total=self.total,
            done=done,
            start_ms=start,
            **self.clip_options,
            duration_ms=times[-1],
            estimate=_estimate_for(self.engine, (times[-1] - start) / 1000),
            can_start=True,
            needs_key=self.needs_key,
        )

    def checkpoint(self, root: Path) -> None:
        path = _snapshot(root, self.job)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        data = dict(
            id=self.job,
            name=self.filename,
            engine=self.engine,
            model=self.model,
            workspace=self.workspace,
            mode=self.mode,
            speaker_count=self.speaker_count,
            hotwords=list(self.hotwords),
            folder=self.folder,
            audio_sha256=self.audio_sha256,
            duration_ms=self.duration_ms,
            total=self.total,
            results=self.results,
            **self.clip_options,
        )
        if self.engine == ENGINE_FILETRANS:
            data["remote"] = dict(self.remote)
        write_recognition(path, json.dumps(data, ensure_ascii=False, separators=(",", ":")))

    def transcript(self) -> bytes:
        turns = [turn for entry in self.results for turn in entry["turns"]]
        if not turns:
            raise InputProblem("所有片段都未识别到文字。请检查音量与音轨，可在「录音转写」中放弃进度后重试。")
        source: dict = {
            "model": self.model,
            "engine": self.engine,
            "mode": self.mode,
            "audio_sha256": self.audio_sha256,
            **self.clip_options,
            "clips": [{k: v for k, v in entry.items() if k != "turns"} for entry in self.results],
        }
        if self.speaker_count:
            source["speaker_count"] = self.speaker_count
        if self.hotwords:
            source["hotwords"] = list(self.hotwords)
        payload = dict(time_unit="ms", sentences=turns, source=source)
        content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        parse_transcript_json(content)
        return content.encode("utf-8")


@dataclass
class SegmentDraft:
    wav: bytes
    project: str
    rel_path: str
    segment_id: str
    recording_name: str
    audio_sha256: str
    start_ms: int
    end_ms: int
    mode: str
    workspace: str
    hotwords: list[str]
    root_id: tuple
    engine: str = ENGINE_FLASH
    clip_options: dict = field(default_factory=dict)
    expires: float = field(default_factory=lambda: time.monotonic() + TTL)

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @property
    def model(self) -> str:
        return _model_for(self.engine)

    def preview(self, token: str) -> dict:
        return dict(
            token=token,
            project=self.project,
            rel_path=self.rel_path,
            segment_id=self.segment_id,
            name=self.recording_name,
            start_ms=self.start_ms,
            end_ms=self.end_ms,
            duration_ms=self.duration_ms,
            engine=self.engine,
            mode=self.mode,
            model=self.model,
            endpoint=qwen.endpoint(self.workspace),
            workspace=self.workspace,
            hotwords=list(self.hotwords),
            **self.clip_options,
            estimate=_estimate_for(self.engine, self.duration_ms / 1000),
        )


@dataclass
class CrossCheckDraft:
    wav: bytes
    project: str
    rel_path: str
    segment_id: str
    recording_name: str
    audio_sha256: str
    start_ms: int
    end_ms: int
    baseline_text: str
    baseline_speaker: str
    providers: list[str]
    speakers: bool
    root_id: tuple
    expires: float = field(default_factory=lambda: time.monotonic() + TTL)

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass
class CrossCheckSession:
    project: str
    rel_path: str
    segment_id: str
    report: dict
    root_id: tuple
    expires: float = field(default_factory=lambda: time.monotonic() + TTL)


@dataclass
class AssistDraft:
    project: str
    payload: dict
    root_id: tuple
    expires: float = field(default_factory=lambda: time.monotonic() + TTL)


@dataclass
class BatchItem:
    index: int
    name: str
    filename: str
    source_path: str = ""
    draft: Draft | None = None
    audio_sha256: str = ""
    duration_ms: int = 0
    job: str = ""
    requests: int = 0
    estimate: list[float] = field(default_factory=lambda: [0.0, 0.0])
    existing: list[dict] = field(default_factory=list)
    status: str = "pending"  # pending | done | skipped | failed | paused | uncertain
    error: str = ""
    path: str = ""
    remote_phase: str = ""
    receipt: dict = field(default_factory=dict)

    @property
    def runnable(self) -> bool:
        if self.receipt:
            return self.status != "done"
        return self.status in ("pending", "failed", "paused") and self.draft is not None

    def close_audio(self) -> None:
        if self.draft is not None:
            self.draft.close_audio()

    def to_manifest(self) -> dict:
        return dict(
            index=self.index,
            name=self.name,
            filename=self.filename,
            source_path=self.source_path,
            receipt=self.receipt,
            audio_sha256=self.audio_sha256,
            duration_ms=self.duration_ms,
            job=self.job,
            status=self.status,
            error=self.error,
            path=self.path,
            remote_phase=self.remote_phase,
        )

    def to_preview(self) -> dict:
        return dict(
            index=self.index,
            name=self.name,
            filename=self.filename,
            duration_ms=self.duration_ms,
            job=self.job,
            requests=self.requests,
            estimate=list(self.estimate),
            existing_count=len(self.existing),
            status=self.status,
            error=self.error,
            path=self.path,
            remote_phase=self.remote_phase,
        )


@dataclass
class BatchDraft:
    batch_id: str
    project: str
    folder: str
    engine: str
    mode: str
    speaker_count: int | None
    workspace: str
    hotwords: list[str]
    source_dir: str
    root_id: tuple
    items: list[BatchItem]
    clip_options: dict = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    expires: float = field(default_factory=lambda: time.monotonic() + TTL)
    stopping: bool = False
    manifest_digest: str = ""
    parallelism: int = 1
    active: dict[int, Draft] = field(default_factory=dict)
    capacity: Capacity | None = None
    _manifest_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def stop(self):
        self.stopping = True
        for draft in self.active.values():
            if not draft.saving:
                draft.stopping = True
                draft.stop_event.set()

    async def admit_clip(self, draft):
        """A pressure change applies between clips, not halfway through a paid request."""
        while self.capacity and not draft.stopping:
            available = self.capacity.current()
            if any(draft is v for v in list(self.active.values())[:available]):
                break
            await asyncio.sleep(0.15)

    def skip_duplicates(self) -> None:
        # Engine, mode, workspace, speakers and hotwords are common to this batch.
        # A prior partial or submitted job can also be opened via two file names.
        # Keep its progress on one item. Never issue a second poll or retry for that job.
        seen = {i.audio_sha256: i.name for i in self.items
                if i.receipt or i.status in ("done", "uncertain")}
        for item in self.items:
            if not item.runnable or not item.draft or not item.audio_sha256:
                continue
            if item.audio_sha256 not in seen:
                seen[item.audio_sha256] = item.name
                continue
            item.close_audio()
            item.draft = None
            item.status = "duplicate"
            item.error = f"与「{seen[item.audio_sha256]}」内容相同，本批跳过"
            item.requests = 0
            item.estimate = [0.0, 0.0]

    @property
    def model(self) -> str:
        return _model_for(self.engine)

    def close_audio(self) -> None:
        for item in self.items:
            item.close_audio()

    def save_manifest(self, root: Path) -> None:
        # A receipt is written from a save thread before publishing a transcript.
        # Never let a slower sibling replace it with an earlier manifest.
        with self._manifest_lock:
            self._write_manifest(root)

    def _write_manifest(self, root: Path) -> None:
        path = _batch_path(root, self.batch_id)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        payload = dict(
            batch_id=self.batch_id,
            project=self.project,
            folder=self.folder,
            engine=self.engine,
            model=self.model,
            mode=self.mode,
            speaker_count=self.speaker_count,
            workspace=self.workspace,
            hotwords=list(self.hotwords),
            source_dir=self.source_dir,
            created_at=self.created_at,
            **self.clip_options,
            items=[item.to_manifest() for item in self.items],
        )
        write_recognition(path, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    def preview(self, token: str) -> dict:
        runnable = [i for i in self.items if i.runnable]
        skipped = [i for i in self.items if i.status == "skipped"]
        done = [i for i in self.items if i.status == "done"]
        blocked = [i for i in self.items if i.status == "uncertain"]
        low = round(sum(i.estimate[0] for i in runnable), 5)
        high = round(sum(i.estimate[1] for i in runnable), 5)
        needs_key = any(i.draft.needs_key for i in runnable if i.draft is not None)
        return dict(
            token=token,
            batch_id=self.batch_id,
            project=self.project,
            folder=self.folder,
            engine=self.engine,
            model=self.model,
            endpoint=_endpoint_for(self.engine, self.workspace),
            workspace=self.workspace,
            mode=self.mode,
            speaker_count=self.speaker_count,
            hotwords=list(self.hotwords),
            source_dir=self.source_dir,
            **self.clip_options,
            total_files=len(self.items),
            runnable_count=len(runnable),
            done_count=len(done),
            skipped_count=len(skipped),
            blocked_count=len(blocked),
            duplicate_count=sum(1 for i in runnable if i.existing),
            batch_duplicate_count=sum(i.status == "duplicate" for i in self.items),
            recovery_count=sum(bool(i.receipt) for i in runnable),
            total_duration_ms=sum(i.duration_ms for i in runnable),
            total_requests=sum(i.requests for i in runnable),
            estimate=[low, high],
            needs_key=needs_key,
            can_start=bool(runnable),
            items=[i.to_preview() for i in self.items],
        )


@dataclass
class _QueuedJob:
    task_id: str
    kind: str  # "single" | "batch"
    project: str
    key: str
    draft: Draft | None = None
    batch: BatchDraft | None = None
    has_prior_checkpoint: bool = False


class Transcriptions:
    def __init__(
        self,
        engine,
        tracker,
        sanitize_folder,
        safe_name,
        create_unique,
        directory_picker=None,
        llm_transport=None,
        credential_store=None,
    ):
        self.engine, self.tracker = engine, tracker
        self.sanitize_folder, self.safe_name, self.create_unique = sanitize_folder, safe_name, create_unique
        self.directory_picker = directory_picker
        self.llm_transport = llm_transport
        self.credential_store = credential_store or secrets_store.default_store()
        self.previews: dict[str, Draft] = {}
        self.segment_previews: dict[str, SegmentDraft] = {}
        self.crosscheck_previews: dict[str, CrossCheckDraft] = {}
        self.crosscheck_sessions: dict[str, CrossCheckSession] = {}
        self.assist_previews: dict[str, AssistDraft] = {}
        self.batch_previews: dict[str, BatchDraft] = {}
        self.running: dict[str, Draft] = {}
        self.running_batches: dict[str, BatchDraft] = {}
        self.queue: deque[_QueuedJob] = deque()
        self._queue_worker: asyncio.Task | None = None
        self.audio_epoch = secrets.token_hex(16)
        self._audio_orders: dict[tuple[str, str], int] = {}
        self.workers = set()
        self.preparing = False
        self.session_workspace = self.session_key = ""
        self.session_hy_id = self.session_hy_key = self.session_hy_engine = ""
        self.session_db_key = self.session_db_resource = ""
        self._persisted_providers: set[str] = set()
        self._load_stored_credentials()

    def _queue_busy_count(self) -> int:
        return len(self.running) + len(self.running_batches) + len(self.queue)

    def _active_job_ids(self, project: str) -> set[str]:
        jobs: set[str] = set()
        for d in self.running.values():
            if d.project == project:
                jobs.add(d.job)
        for b in self.running_batches.values():
            if b.project == project:
                for it in b.items:
                    if it.job and it.status in ("pending", "failed", "paused"):
                        jobs.add(it.job)
        for q in self.queue:
            if q.project != project:
                continue
            if q.draft is not None:
                jobs.add(q.draft.job)
            if q.batch is not None:
                for it in q.batch.items:
                    if it.job and it.status in ("pending", "failed", "paused"):
                        jobs.add(it.job)
        return jobs

    def _active_batch_ids(self, project: str) -> set[str]:
        ids = {b.batch_id for b in self.running_batches.values() if b.project == project}
        for q in self.queue:
            if q.project == project and q.batch is not None:
                ids.add(q.batch.batch_id)
        return ids

    def _pop_queued(self, tid: str, project: str) -> _QueuedJob | None:
        for item in list(self.queue):
            if item.task_id == tid and item.project == project:
                self.queue.remove(item)
                return item
        return None

    def _cancel_all_queued(self, reason: str) -> None:
        while self.queue:
            entry = self.queue.popleft()
            if entry.draft is not None:
                entry.draft.close_audio()
            if entry.batch is not None:
                entry.batch.close_audio()
            if self.tracker is not None:
                self.tracker.finish_task(
                    entry.task_id,
                    summary="已取消排队",
                    stopped=True,
                    detail=reason,
                    meta_update={
                        "queued": False,
                        "cancelled_from_queue": True,
                        "has_pending": entry.has_prior_checkpoint,
                    },
                )

    def _enqueue_job(self, entry: _QueuedJob) -> None:
        self.queue.append(entry)
        if self._queue_worker is None or self._queue_worker.done():
            worker = asyncio.create_task(self._drain_queue())
            self._queue_worker = worker
            self.workers.add(worker)
            worker.add_done_callback(self.workers.discard)

    async def _drain_queue(self) -> None:
        try:
            while self.queue:
                entry = self.queue.popleft()
                if entry.kind == "single" and entry.draft is not None:
                    draft = entry.draft
                    tid = entry.task_id
                    self.running[tid] = draft
                    self.tracker.update_task(
                        tid,
                        stage="transcription",
                        stage_label="准备开始转写",
                        percent=0.0,
                        meta_update={"queued": False},
                        force=True,
                    )
                    await self._run(tid, draft, entry.key)
                elif entry.kind == "batch" and entry.batch is not None:
                    batch = entry.batch
                    tid = entry.task_id
                    self.running_batches[tid] = batch
                    self.tracker.update_task(
                        tid,
                        stage="transcription",
                        stage_label="准备开始批量转写",
                        percent=0.0,
                        meta_update={"queued": False},
                        force=True,
                    )
                    await self._run_batch(tid, batch, entry.key)
        finally:
            if self._queue_worker is asyncio.current_task():
                self._queue_worker = None

    def _cred_scope(self) -> str:
        cfg = getattr(self.engine, "config", None)
        cfg_path = getattr(cfg, "config_path", None) or getattr(cfg, "primary_dir", None)
        return secrets_store.scope_for_config(cfg_path)

    def _load_stored_credentials(self) -> None:
        self.session_workspace = self.session_key = ""
        self.session_hy_id = self.session_hy_key = self.session_hy_engine = ""
        self.session_db_key = self.session_db_resource = ""
        self._persisted_providers.clear()
        data = self.credential_store.load(self._cred_scope())
        if not isinstance(data, dict):
            return
        qw = data.get("qwen")
        if isinstance(qw, dict):
            raw_key = str(qw.get("key") or "").strip()
            raw_space = str(qw.get("workspace") or "").strip()
            if re.fullmatch(r"[!-~]{1,512}", raw_key):
                try:
                    space = qwen.normalize_workspace(raw_space)
                    qwen.endpoint(space)
                    self.session_workspace, self.session_key = space, raw_key
                    self._persisted_providers.add("qwen")
                except InputProblem:
                    pass
        hy = data.get("hunyuan")
        if isinstance(hy, dict):
            try:
                sid, skey = hunyuan._validate_credentials(hy.get("secret_id", ""), hy.get("secret_key", ""))
                eng = hunyuan._validate_engine(hy.get("engine_model", ""))
                self.session_hy_id, self.session_hy_key, self.session_hy_engine = sid, skey, eng
                self._persisted_providers.add("hunyuan")
            except InputProblem:
                pass
        db = data.get("doubao")
        if isinstance(db, dict):
            try:
                dkey, dres = doubao._validate_credentials(db.get("api_key", ""), db.get("resource_id", ""))
                self.session_db_key, self.session_db_resource = dkey, dres
                self._persisted_providers.add("doubao")
            except InputProblem:
                pass

    def _save_stored_credentials(self) -> None:
        payload: dict[str, dict[str, str]] = {}
        if self.session_key:
            payload["qwen"] = {"workspace": self.session_workspace, "key": self.session_key}
        if self.session_hy_id and self.session_hy_key:
            payload["hunyuan"] = {
                "secret_id": self.session_hy_id,
                "secret_key": self.session_hy_key,
                "engine_model": self.session_hy_engine or hunyuan.DEFAULT_ENGINE,
            }
        if self.session_db_key:
            payload["doubao"] = {
                "api_key": self.session_db_key,
                "resource_id": self.session_db_resource or doubao.DEFAULT_RESOURCE_ID,
            }
        scope = self._cred_scope()
        if not payload:
            self.credential_store.delete(scope)
            self._persisted_providers.clear()
            return
        if self.credential_store.save(scope, payload):
            self._persisted_providers = set(payload.keys())
        else:
            self._persisted_providers.clear()

    def _root(self, project: str) -> Path:
        self.engine.reload_config_if_changed()
        cfg = self.engine.config
        root = cfg.resolve_primary_projects().get(project)
        if not root or project in cfg.mounted_primary_projects:
            raise InputProblem("请选择可写的一手资料项目。外部挂载项目只供查阅。")
        return root

    def _check(self, draft: Draft) -> Path:
        root = self._root(draft.project)
        if _stamp(root) != draft.root_id:
            raise InputProblem(EXPIRED)
        dest = check_unlinked(root / draft.folder, root)
        if dest.exists() and not dest.is_dir():
            raise InputProblem("保存位置不可用。请检查项目中的同名文件。")
        return root

    def _check_root(self, project: str, root_id: tuple, folder: str = "") -> Path:
        root = self._root(project)
        if _stamp(root) != root_id:
            raise InputProblem(EXPIRED)
        if folder:
            dest = check_unlinked(root / folder, root)
            if dest.exists() and not dest.is_dir():
                raise InputProblem("保存位置不可用。请检查项目中的同名文件。")
        return root

    def _key(self, workspace: str) -> str:
        try:
            norm = qwen.normalize_workspace(workspace)
        except InputProblem:
            norm = str(workspace or "").strip()
        if self.session_key:
            return self.session_key if norm == self.session_workspace else ""
        env_raw = os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip()
        try:
            env_space = qwen.normalize_workspace(env_raw) if env_raw else ""
        except InputProblem:
            env_space = env_raw
        return os.environ.get("DASHSCOPE_API_KEY", "").strip() if env_space in ("", norm) else ""

    def _hunyuan_creds(self) -> tuple[str, str, str]:
        if self.session_hy_id and self.session_hy_key:
            return self.session_hy_id, self.session_hy_key, self.session_hy_engine or hunyuan.DEFAULT_ENGINE
        return (
            os.environ.get("TENCENTCLOUD_SECRET_ID", "").strip(),
            os.environ.get("TENCENTCLOUD_SECRET_KEY", "").strip(),
            os.environ.get("TENCENTCLOUD_ASR_ENGINE", "").strip() or hunyuan.DEFAULT_ENGINE,
        )

    def _doubao_creds(self) -> tuple[str, str]:
        if self.session_db_key:
            return self.session_db_key, self.session_db_resource or doubao.DEFAULT_RESOURCE_ID
        return (
            os.environ.get("VOLCENGINE_ASR_API_KEY", "").strip(),
            os.environ.get("VOLCENGINE_ASR_RESOURCE_ID", "").strip() or doubao.DEFAULT_RESOURCE_ID,
        )

    def _settings(self) -> dict:
        if self.session_key:
            space = self.session_workspace
        else:
            env_space = os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip()
            try:
                space = qwen.normalize_workspace(env_space) if env_space else ""
            except InputProblem:
                space = ""
        hy_id, hy_key, hy_eng = self._hunyuan_creds()
        db_key, db_res = self._doubao_creds()
        return dict(
            workspace=space,
            endpoint_host=qwen.host_for(space),
            session=bool(self.session_key),
            persisted="qwen" in self._persisted_providers,
            storage_label=self.credential_store.label if self.credential_store.persistent else "本次后台内存",
            key_configured=bool(self._key(space)),
            hunyuan={
                "configured": bool(hy_id and hy_key),
                "session": bool(self.session_hy_id),
                "persisted": "hunyuan" in self._persisted_providers,
                "secret_id_hint": (hy_id[:4] + "…" + hy_id[-3:]) if len(hy_id) >= 8 else "",
                "engine_model": hy_eng,
            },
            doubao={
                "configured": bool(db_key),
                "session": bool(self.session_db_key),
                "persisted": "doubao" in self._persisted_providers,
                "resource_id": db_res,
            },
        )

    def _configure(self, data: dict) -> dict:
        provider = str(data.get("provider") or "qwen").strip().lower()
        if provider == "qwen":
            if data.get("clear") is True:
                self.session_workspace = self.session_key = ""
            else:
                space = qwen.normalize_workspace(str(data.get("workspace", "")).strip())
                qwen.endpoint(space)
                raw_key = "" if data.get("key") is None else data.get("key")
                if isinstance(raw_key, str) and not raw_key.strip() and self.session_key:
                    self.session_workspace = space
                else:
                    if not isinstance(raw_key, str) or not re.fullmatch(r"[!-~]{1,512}", raw_key.strip()):
                        raise InputProblem("请填写北京地域的千问 API Key。", "key")
                    self.session_workspace, self.session_key = space, raw_key.strip()
        elif provider == "hunyuan":
            if data.get("clear") is True:
                self.session_hy_id = self.session_hy_key = self.session_hy_engine = ""
            else:
                raw_id = str(data.get("secret_id", "") or "").strip()
                raw_key = str(data.get("secret_key", "") or "").strip()
                eng = hunyuan._validate_engine(data.get("engine_model", ""))
                if not raw_id and not raw_key and self.session_hy_id and self.session_hy_key:
                    self.session_hy_engine = eng
                else:
                    sid, skey = hunyuan._validate_credentials(raw_id, raw_key)
                    self.session_hy_id, self.session_hy_key, self.session_hy_engine = sid, skey, eng
        elif provider == "doubao":
            if data.get("clear") is True:
                self.session_db_key = self.session_db_resource = ""
            else:
                raw_key = str(data.get("api_key", "") or "").strip()
                raw_res = data.get("resource_id", "")
                if not raw_key and self.session_db_key:
                    _, dres = doubao._validate_credentials(self.session_db_key, raw_res)
                    self.session_db_resource = dres
                else:
                    dkey, dres = doubao._validate_credentials(raw_key, raw_res)
                    self.session_db_key, self.session_db_resource = dkey, dres
        else:
            raise InputProblem("请选择支持的语音服务提供商。")
        self._save_stored_credentials()
        # A saved preview must not silently start against another account.
        self.clear()
        return self._settings()

    def _project_glossary(self, project: str) -> list[dict]:
        rows = self.engine.studio_store.list_cleaning_rules(project)
        seen: set[str] = set()
        terms: list[dict] = []
        for r in rows:
            if not r.get("enabled") or r.get("rule_type") != "entity_glossary":
                continue
            if r.get("relative_path") or (r.get("kind") or "") == "speaker":
                continue
            canonical = str(r.get("canonical_value") or "").strip()
            if not canonical or len(canonical) > 60 or canonical in seen:
                continue
            seen.add(canonical)
            terms.append({"id": r["id"], "term": canonical, "kind": str(r.get("kind") or "专名")})
            if len(terms) >= MAX_HOTWORDS:
                break
        return terms

    def _parse_hotwords(self, project: str, raw: object) -> list[str]:
        if raw is None or raw == "":
            return []
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except ValueError:
                raise InputProblem("所选热词格式无效，请重新勾选项目词表。") from None
        elif isinstance(raw, list):
            parsed = raw
        else:
            raise InputProblem("所选热词格式无效，请重新勾选项目词表。")
        if not isinstance(parsed, list):
            raise InputProblem("所选热词格式无效，请重新勾选项目词表。")
        if not parsed:
            return []
        allowed = {item["term"] for item in self._project_glossary(project)}
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in parsed:
            if not isinstance(item, str):
                raise InputProblem("所选热词格式无效，请重新勾选项目词表。")
            term = item.strip()
            if not term or len(term) > 60 or term not in allowed:
                raise InputProblem("所选热词须来自当前项目词表。请重新核对词表选择。")
            if term not in seen:
                seen.add(term)
                cleaned.append(term)
        if len(cleaned) > MAX_HOTWORDS:
            raise InputProblem(f"单次最多发送 {MAX_HOTWORDS} 个项目热词。")
        return sorted(cleaned)

    def _list_batches(self, root: Path) -> list[dict]:
        batches: list[dict] = []
        directory = check_unlinked(root / CACHE, root)
        for f in sorted(directory.glob("batch-*.batch")):
            bid = f.stem[len("batch-"):]
            if not _BATCH_ID.fullmatch(bid):
                continue
            try:
                data = json.loads(_batch_path(root, bid).read_bytes())
                if data.get("batch_id") != bid or not isinstance(data.get("items"), list):
                    continue
                items = data["items"]
                done = sum(1 for i in items if i.get("status") == "done")
                failed = sum(1 for i in items if i.get("status") in ("failed", "uncertain"))
                skipped = sum(1 for i in items if i.get("status") in ("skipped", "duplicate"))
                remaining = len(items) - done - skipped
                if remaining <= 0:
                    continue
                batches.append({
                    "batch_id": bid,
                    "engine": str(data.get("engine") or ENGINE_FLASH),
                    "mode": str(data.get("mode") or "dialect"),
                    "folder": str(data.get("folder") or ""),
                    "workspace": str(data.get("workspace") or ""),
                    "source_dir": str(data.get("source_dir") or ""),
                    "hotword_count": len(data.get("hotwords") or []),
                    "total": len(items),
                    "done": done,
                    "failed": failed,
                    "skipped": skipped,
                    "remaining": remaining,
                    "created_at": str(data.get("created_at") or ""),
                    "can_direct_resume": bool(data.get("source_dir")) or any(
                        i.get("remote_phase") == "submitted" and i.get("status") != "done" for i in items
                    ),
                })
            except (OSError, ValueError, TypeError, KeyError, InputProblem):
                continue
        return batches

    def _list(self, project: str) -> dict:
        root = self._root(project)
        pending = []
        directory = check_unlinked(root / CACHE, root)
        for f in sorted(directory.glob("*.pending")):
            if not _HEX64.fullmatch(f.stem):
                continue
            try:
                data = json.loads(_snapshot(root, f.stem).read_bytes())
                if data["id"] != f.stem:
                    continue
                model = str(data.get("model") or qwen.MODEL)
                engine = str(data.get("engine") or _engine_from_model(model))
                remote = _normalize_remote(data.get("remote")) if engine == ENGINE_FILETRANS else None
                done = len(data["results"])
                pending.append(dict(
                    job=f.stem,
                    **_clip_options(engine, data),
                    name=data["name"],
                    engine=engine,
                    model=model,
                    workspace=str(data.get("workspace") or ""),
                    mode=data["mode"],
                    speaker_count=data.get("speaker_count"),
                    hotwords=list(data.get("hotwords") or []),
                    folder=data["folder"],
                    done=done,
                    total=data["total"],
                    duration_ms=data.get("duration_ms", 0),
                    remote_phase=remote["phase"] if remote else "",
                    submitted_at=remote["submitted_at"] if remote else 0,
                    direct_resume=(
                        engine == ENGINE_FILETRANS
                        and (bool(done) or (remote is not None and remote["phase"] in ("submitted", "uncertain", "failed")))
                    ),
                ))
            except (OSError, ValueError, TypeError, KeyError, InputProblem):
                continue
        usage_summary = ledger.summarize(root, pending_items=pending)
        return dict(
            pending=pending,
            batches=self._list_batches(root),
            glossary=self._project_glossary(project),
            usage_runs=usage_summary["total_runs"],
            usage_risks=usage_summary["risk_count"],
            **self._settings(),
        )

    def _drop(self, token: str) -> None:
        draft = self.previews.pop(token, None)
        if draft:
            draft.close_audio()

    def _drop_segment(self, token: str) -> None:
        self.segment_previews.pop(token, None)

    def _drop_batch(self, token: str) -> None:
        batch = self.batch_previews.pop(token, None)
        if batch:
            batch.close_audio()

    def _drop_crosscheck(self, token: str) -> None:
        self.crosscheck_previews.pop(token, None)
        self.crosscheck_sessions.pop(token, None)
        self.assist_previews.pop(token, None)

    def _build_draft(
        self,
        *,
        project: str,
        root: Path,
        recording: audio.Recording,
        raw_filename: str,
        engine: str,
        mode: str,
        speaker_count: int | None,
        folder: str,
        workspace: str,
        hotwords: list[str],
        clip_options: dict,
        resume: str = "",
        source_path: str = "",
    ) -> Draft:
        title = Path(str(raw_filename).replace("\\", "/")).stem
        name = self.safe_name((title.lstrip(". ")[:54].strip() or "访谈") + " · 转录稿.json")
        model = _model_for(engine)
        job = _identity(
            project, recording.sha256, recording.boundaries, mode, folder,
            model, workspace, speaker_count, hotwords,
        )
        # Existing far-field, contextual recordings keep their original identity.
        # Changing either choice must not continue a different grant.
        if clip_options != _clip_options(engine, {}):
            job = hashlib.sha256(json.dumps([job, clip_options], sort_keys=True).encode()).hexdigest()
        # Preserve backward compatibility with Phase 1 Flash pending files.
        if engine == ENGINE_FLASH and not hotwords:
            legacy = _legacy_identity(recording.sha256, recording.boundaries, mode, folder)
            if resume == legacy or (not resume and not _snapshot(root, job).exists() and _snapshot(root, legacy).exists()):
                job = legacy
        if resume and resume != job:
            raise InputProblem("录音、转写模式、业务空间、热词、参数或保存位置和上次不同。请重新核对原录音与选项。")
        prior, fingerprint, saved = _prior(root, job)
        if saved and engine == ENGINE_QWEN4 and (
            saved.get("audio_sha256") != recording.sha256 or saved.get("model") != model
            or saved.get("mode") != mode or saved.get("workspace") != workspace
            or saved.get("folder") != folder or _clip_options(engine, saved) != clip_options
            or any(not isinstance(r, dict) or not isinstance(r.get("text"), str) for r in prior)
        ):
            raise InputProblem("上次转写的录音或选项不一致，未恢复进度。请核对原录音和转写设置。")
        remote = _normalize_remote(saved.get("remote")) if (saved and engine == ENGINE_FILETRANS) else _default_remote()
        draft = Draft(
            recording=recording,
            project=project,
            folder=folder,
            filename=name,
            mode=mode,
            workspace=workspace,
            root_id=_stamp(root),
            job=job,
            previous=fingerprint,
            results=prior,
            engine=engine,
            speaker_count=speaker_count,
            hotwords=hotwords,
            source_audio_path=source_path,
            clip_options=clip_options,
            source_audio_name=Path(str(raw_filename).replace("\\", "/")).name,
            remote=remote,
        )
        self._check(draft)
        if len(prior) > draft.total:
            raise InputProblem(EXPIRED)
        return draft

    def _prepare(self, form, recording: audio.Recording, engine: str) -> Draft:
        project = str(form.get("project", ""))
        root = self._root(project)
        mode = _parse_mode(engine, form.get("mode", ""))
        speaker_count = _parse_speaker_count(engine, mode, form.get("speaker_count", ""))
        hotwords = self._parse_hotwords(project, form.get("hotwords", ""))
        folder = self.sanitize_folder(str(form.get("folder", "")))
        if not folder:
            raise InputProblem("请为访谈稿选择子库。")
        validate_kind("interview", folder + "/稿.json")
        workspace = qwen.normalize_workspace(str(form.get("workspace", "")).strip())
        _endpoint_for(engine, workspace)
        return self._build_draft(
            project=project,
            root=root,
            recording=recording,
            raw_filename=form["recording"].filename,
            clip_options=_clip_options(engine, form),
            engine=engine,
            mode=mode,
            speaker_count=speaker_count,
            folder=folder,
            workspace=workspace,
            hotwords=hotwords,
            resume=str(form.get("resume", "")).strip(),
        )

    def _prepare_direct_resume(self, project: str, job: str) -> Draft:
        root = self._root(project)
        saved, fingerprint = _load_pending(root, job)
        if saved is None:
            raise InputProblem("未找到这份待续的转写进度，可能已完成或已放弃。")
        model = str(saved.get("model") or qwen.MODEL)
        engine = _parse_engine(saved.get("engine") or _engine_from_model(model))
        if engine != ENGINE_FILETRANS:
            raise InputProblem("分片转写续转需要重新选择原录音以核对内容。")
        remote = _normalize_remote(saved.get("remote"))
        results = saved["results"]
        if not results and remote["phase"] not in ("submitted", "uncertain", "failed"):
            raise InputProblem("这份整段转写尚未提交到云端，请重新选择原录音再开始。")
        mode = _parse_mode(engine, saved.get("mode", ""))
        speaker_count = _parse_speaker_count(engine, mode, saved.get("speaker_count"))
        hotwords = [str(t) for t in (saved.get("hotwords") or []) if isinstance(t, str) and t.strip()]
        folder = self.sanitize_folder(str(saved.get("folder", "")))
        if not folder:
            raise InputProblem("上次进度中的保存位置不可用。")
        validate_kind("interview", folder + "/稿.json")
        workspace = qwen.normalize_workspace(str(saved.get("workspace", "")).strip())
        _endpoint_for(engine, workspace)
        audio_sha256 = str(saved.get("audio_sha256") or "")
        duration_ms = saved.get("duration_ms")
        if not _HEX64.fullmatch(audio_sha256) or type(duration_ms) is not int or duration_ms <= 0:
            raise InputProblem("上次整段进度缺少原录音校验信息。请重新选择原录音或放弃进度。")
        filename = self.safe_name(str(saved.get("name") or "访谈 · 转录稿.json"))
        draft = Draft(
            recording=None,
            project=project,
            folder=folder,
            filename=filename,
            mode=mode,
            workspace=workspace,
            root_id=_stamp(root),
            job=job,
            previous=fingerprint,
            results=results,
            engine=engine,
            speaker_count=speaker_count,
            hotwords=hotwords,
            audio_sha256=audio_sha256,
            duration_ms=duration_ms,
            remote=remote,
        )
        self._check(draft)
        return draft

    async def _register_preview(self, draft: Draft, root: Path) -> dict:
        token = secrets.token_urlsafe(32)
        result = draft.preview(token)
        result["key_configured"] = bool(self._key(draft.workspace))
        existing = await anyio.to_thread.run_sync(_existing_transcripts, root, draft.audio_sha256)
        result["existing"] = existing
        result["repeated"] = bool(existing) or any(
            t["kind"] == "transcription" and t["meta"].get("path")
            and t["meta"].get("job") == draft.job and t["meta"].get("project") == draft.project
            for t in self.tracker.snapshot()["recent"]
        )
        busy = self._queue_busy_count()
        result["will_queue"] = busy > 0
        result["queue_busy_count"] = busy
        self.previews[token] = draft
        asyncio.get_running_loop().call_later(TTL, self._drop, token)
        return result

    async def _preview(self, request) -> dict:
        if self.preparing or len(self.previews) >= 3:
            raise InputProblem("本机正在准备录音。请先关闭其他转写预览，稍后再试。")
        self.preparing = True
        recording = None
        try:
            length = int(request.headers.get("content-length", "0"))
            if length <= 0:
                raise InputProblem("无法确认本机录音的大小。请从工作台重新选择文件。")
            hint_engine = _parse_engine(request.query_params.get("engine", ENGINE_FLASH))
            hint_max = audio.LONG_BYTES if hint_engine == ENGINE_FILETRANS else audio.MAX_BYTES
            if length > hint_max + 65536:
                raise InputProblem(
                    "整段转写单份录音最多 2 GB。请分开选择。" if hint_engine == ENGINE_FILETRANS
                    else "录音超过 512 MB。请先在本机分段或压缩后再选择。"
                )
            async with request.form(max_files=1, max_fields=16) as form:
                item = form.get("recording")
                if not getattr(item, "filename", None):
                    raise InputProblem("请先选择一份录音。")
                engine = _parse_engine(form.get("engine") or hint_engine)
                if engine != ENGINE_FILETRANS and length > audio.MAX_BYTES + 65536:
                    raise InputProblem("录音超过 512 MB。请先在本机分段或压缩后再选择。")
                project = str(form.get("project", ""))
                root = self._root(project)
                _endpoint_for(engine, str(form.get("workspace", "")).strip())
                suffix = Path(item.filename).suffix.lower()
                recording = await anyio.to_thread.run_sync(
                    lambda: audio.prepare(
                        item.file, suffix, engine == ENGINE_FILETRANS, keep_original=True,
                    )
                )
                draft = await anyio.to_thread.run_sync(self._prepare, form, recording, engine)
            result = await self._register_preview(draft, root)
            recording = None
            return result
        finally:
            if recording:
                recording.close()
            self.preparing = False

    async def _resume_preview(self, project: str, job: str) -> dict:
        if len(self.previews) >= 3:
            raise InputProblem("已有较多未关闭的转写预览。请先关闭其他预览，稍后再试。")
        draft = await anyio.to_thread.run_sync(self._prepare_direct_resume, project, job)
        root = self._root(project)
        return await self._register_preview(draft, root)

    def _bind_draft_audio(self, root: Path, draft: Draft, rel_path: str = "") -> None:
        """Persist local-only playback copy/reference for a confirmed transcription job."""
        try:
            rec = draft.recording
            if rec is not None and rec.original is not None and rec.original_suffix:
                _persist_audio_binding(
                    root,
                    sha256=draft.audio_sha256,
                    name=draft.source_audio_name or draft.filename,
                    suffix=rec.original_suffix,
                    stream=rec.original,
                    rel_path=rel_path,
                )
            elif draft.source_audio_path:
                _persist_audio_binding(
                    root,
                    sha256=draft.audio_sha256,
                    name=draft.source_audio_name or Path(draft.source_audio_path).name,
                    suffix=Path(draft.source_audio_path).suffix.lower(),
                    source_path=draft.source_audio_path,
                    rel_path=rel_path,
                )
            elif rel_path and _HEX64.fullmatch(draft.audio_sha256):
                # Direct resume after restart: clear any stale unlink marker for this newly saved transcript.
                meta_path = _audio_meta_path(root, draft.audio_sha256)
                if meta_path.is_file() and not meta_path.is_symlink():
                    meta = json.loads(meta_path.read_bytes())
                    unlinked = [x for x in (meta.get("unlinked_paths") or []) if x != normalize_relative_path(rel_path)]
                    if unlinked != meta.get("unlinked_paths"):
                        meta["unlinked_paths"] = unlinked
                        write_recognition(meta_path, json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
        except Exception:
            # Playback convenience must never fail saving a completed transcript.
            pass

    def _accept_audio_order(self, data) -> None:
        """The library write lock serializes arrivals. Keep the newest choice even if a file arrives late."""
        if "audio_epoch" not in data and "audio_order" not in data and "audio_writer" not in data:
            return  # Pre-existing local API callers without a browser session.
        version = str(data.get("version", ""))
        writer = str(data.get("audio_writer", ""))
        order = str(data.get("audio_order", ""))
        if (data.get("audio_epoch") != self.audio_epoch or not re.fullmatch("[0-9a-f]{32}", writer)
                or not version or not re.fullmatch("[0-9]{1,15}", order)):
            raise InputProblem("工作台已更新。请刷新窗口，核对访谈稿后重试。")
        key = (version, writer)
        if int(order) <= self._audio_orders.get(key, 0):
            raise InputProblem("已保留较新的录音选择。请重新打开访谈稿查看。")
        self._audio_orders[key] = int(order)

    def _binding_version(self, project: str, rel: str, digest: str) -> str:
        store = self.engine.studio_store
        with store._lock:
            row = store._conn.execute(
                "SELECT version, digest FROM review_documents WHERE project=? AND relative_path=? AND active=1",
                (project, rel),
            ).fetchone()
        if row and row["digest"] != digest:
            raise InputProblem("这份访谈稿已更改。请先重新打开并核对原件。")
        return row["version"] if row else ""

    def resolve_bound_audio(self, project: str, rel_path: str, *, keep=None) -> dict | None:
        """Resolve local-only bound recording for a transcript in a writable project."""
        if not project or not rel_path:
            return None
        self.engine.reload_config_if_changed()
        cfg = self.engine.config
        root = cfg.resolve_primary_projects().get(project)
        if not root or project in cfg.mounted_primary_projects:
            return None
        norm_rel = normalize_relative_path(rel_path)
        if not norm_rel or any(part.startswith(".") for part in norm_rel.split("/")):
            return None
        try:
            target = check_unlinked(root / norm_rel, root)
        except InputProblem:
            return None
        if not target.is_file() or target.is_symlink():
            return None
        sha = _transcript_audio_sha256(target)
        manual = False
        if not sha:
            link = _manual_link(root, norm_rel)
            if not link:
                return None
            # Older path-only links have no evidence that this is still the same interview.
            # Keep the cache for explicit re-binding. Never infer the pairing from today's file.
            digest = _file_sha256(target)
            if link.get("source_digest") != digest:
                return {"available": False, "needs_rebind": True}
            if link.get("source_version"):
                try:
                    if self._binding_version(project, norm_rel, digest) != link["source_version"]:
                        return {"available": False, "needs_rebind": True}
                except InputProblem:
                    return {"available": False, "needs_rebind": True}
            sha = link["audio_sha256"]
            manual = True
        if not sha:
            return None
        try:
            meta_path = _audio_meta_path(root, sha)
        except InputProblem:
            return None
        if not meta_path.is_file() or meta_path.is_symlink():
            return {"available": False, "audio_sha256": sha, "manual": manual}
        try:
            meta = json.loads(meta_path.read_bytes())
        except (OSError, ValueError):
            return {"available": False, "audio_sha256": sha, "manual": manual}
        if not isinstance(meta, dict):
            return {"available": False, "audio_sha256": sha, "manual": manual}
        unlinked = set(str(x) for x in (meta.get("unlinked_paths") or []) if isinstance(x, str))
        if norm_rel in unlinked:
            return {"available": False, "audio_sha256": sha, "unlinked": True, "manual": manual}

        audio_path: Path | None = None
        stamp = None
        stored = str(meta.get("stored") or "")
        if stored:
            try:
                audio_dir = _audio_dir(root)
                cand = check_unlinked(audio_dir / stored, audio_dir)
                if cand.is_file() and not cand.is_symlink() and cand.suffix.lower() in _AUDIO_SUFFIXES:
                    stamp = _playable(cand, sha, keep=keep)
                    if stamp:
                        audio_path = cand
            except (InputProblem, OSError):
                audio_path = None
        if audio_path is None and meta.get("source_path"):
            try:
                cand = Path(str(meta["source_path"]))
                if cand.is_absolute() and not cand.is_symlink() and cand.is_file() and cand.suffix.lower() in _AUDIO_SUFFIXES:
                    stamp = _playable(cand, sha, keep=keep)
                    if stamp:
                        audio_path = cand
            except OSError:
                audio_path = None
        if audio_path is None:
            return {"available": False, "audio_sha256": sha, "manual": manual}
        ext = audio_path.suffix.lower()
        return {
            "available": True,
            "audio_sha256": sha,
            "manual": manual,
            "path": audio_path,
            "name": str(meta.get("name") or audio_path.name),
            "ext": ext,
            "size": stamp[2],
            "verified_stamp": stamp,
            "mime": _AUDIO_MIMES.get(ext, "application/octet-stream"),
        }

    def bound_audio_info(self, project: str, rel_path: str) -> dict:
        resolved = self.resolve_bound_audio(project, rel_path)
        if not resolved:
            return {"available": False}
        if resolved.get("needs_rebind"):
            return {"available": False, "needs_rebind": True}
        info: dict = {
            "available": bool(resolved.get("available")),
            "audio_sha256": resolved.get("audio_sha256", ""),
            "manual": bool(resolved.get("manual")),
        }
        if resolved.get("unlinked"):
            info["unlinked"] = True
        if info["available"]:
            info["name"] = resolved["name"]
            info["ext"] = resolved["ext"]
            info["size"] = resolved["size"]
        return info

    def on_transcript_moved(self, project: str, old_rel: str, new_rel: str, *, folder=False) -> None:
        """Move the existing identity, never manufacture a proof for a path-only legacy link."""
        old, new = normalize_relative_path(old_rel), normalize_relative_path(new_rel)
        if not project or not old or not new or old == new:
            return

        def moved(rel):
            if not isinstance(rel, str):
                return rel
            if (folder and rel.startswith(old + "/")) or (not folder and rel == old):
                return new + rel[len(old):]
            return rel

        try:
            root = self._root(project)
            directory = _audio_dir(root)
            if not directory.is_dir():
                return
            # The index also contains explicit unlinks for native transcription JSON.
            for path in directory.glob("*.binding"):
                if path.is_symlink() or not path.is_file() or not _HEX64.fullmatch(path.stem):
                    continue
                try:
                    meta = json.loads(path.read_bytes())
                except ValueError:
                    continue
                if not isinstance(meta, dict) or meta.get("sha256") != path.stem:
                    continue
                changed = False
                for field_name in ("manual_paths", "unlinked_paths"):
                    refs = meta.get(field_name)
                    if not isinstance(refs, list):
                        continue
                    updated = []
                    for rel in refs:
                        if not isinstance(rel, str):
                            continue
                        dest = moved(rel)
                        if dest != rel and field_name == "manual_paths":
                            link = _manual_link(root, rel)
                            if not link or link["audio_sha256"] != path.stem:
                                continue
                            _write_binding(_manual_binding_path(root, dest), {**link, "rel_path": dest})
                            _manual_binding_path(root, rel).unlink(missing_ok=True)
                        updated.append(dest)
                    if updated != refs:
                        meta[field_name] = list(dict.fromkeys(updated))
                        changed = True
                if changed:
                    _write_binding(path, meta)
        except (OSError, InputProblem):
            # The file move is already committed. An unavailable binding must never undo that move.
            logging.getLogger(__name__).warning("Could not relocate local playback metadata")

    def serve_bound_audio(self, request, library: str):
        if request.client and request.client.host not in ("testclient", "127.0.0.1", "::1"):
            raise InputProblem("仅支持在本机工作台回听录音。")
        if request.query_params.get("lib") != library:
            raise InputProblem("工作台已切换资料库，请刷新后再回听。")
        project = str(request.query_params.get("project") or "")
        rel_path = str(request.query_params.get("rel_path") or "")
        with ExitStack() as handles:
            opened = []

            def keep(stream):
                handles.callback(stream.close)
                opened.append(stream)

            resolved = self.resolve_bound_audio(project, rel_path, keep=keep)
            response = self._audio_response(request, resolved, opened)
            if isinstance(response, _VerifiedAudio):
                handles.pop_all()  # response closes in finally, including disconnects
            return response

    @staticmethod
    def _audio_response(request, resolved, opened):
        expected = request.query_params.get("v")
        if not resolved or not resolved.get("available") or (expected and expected != resolved["audio_sha256"]):
            return JSONResponse({"error": "未找到已关联的本机录音。", "user_message": "未找到已关联的本机录音。"}, status_code=404)
        headers = {
            "Cache-Control": "no-store",
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(resolved['name'])}",
            "X-Content-Type-Options": "nosniff",
        }
        size = resolved["size"]
        start, end, status = 0, size, 200
        headers["Accept-Ranges"] = "bytes"
        raw = request.headers.get("range", "")
        match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", raw.strip(), re.I)
        if match and any(match.groups()) and "if-range" not in request.headers:
            a, b = match.groups()
            start = int(a) if a else max(0, size - int(b))
            end = min(size, int(b) + 1) if a and b else size
            if not 0 <= start < end:
                return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end-1}/{size}"
        headers["Content-Length"] = str(end - start)
        stream, = opened
        stamp = resolved["verified_stamp"]
        if identity(os.fstat(stream.fileno())) != stamp:
            return Response(status_code=404)
        return _VerifiedAudio(stream, stamp, start, end, status, resolved["mime"], headers)

    async def _bind_audio(self, request) -> dict:
        length = int(request.headers.get("content-length", "0"))
        if length <= 0:
            raise InputProblem("无法确认本机录音的大小，请重新选择录音。")
        if length > audio.LONG_BYTES + 65536:
            raise InputProblem("录音文件过大（超过 2 GB），请先在本地分段后再关联。")
        async with request.form(max_files=1, max_fields=8) as form:
            item = form.get("recording")
            if not getattr(item, "filename", None):
                raise InputProblem("请先选择一份录音文件。")
            project = str(form.get("project", "")).strip()
            rel_path = normalize_relative_path(str(form.get("rel_path", "")).strip())
            root = self._root(project)
            if not rel_path or any(part.startswith(".") for part in rel_path.split("/")):
                raise InputProblem("缺少目标访谈稿路径。")
            target = check_unlinked(root / rel_path, root)
            if not target.is_file() or target.is_symlink():
                raise InputProblem("未找到目标访谈稿。")
            digest = await anyio.to_thread.run_sync(_file_sha256, target)
            version = self._binding_version(project, rel_path, digest)
            if (form.get("source_digest", digest) != digest or form.get("version", version) != version):
                raise InputProblem("访谈稿已变化，请重新打开后再关联录音。")
            self._accept_audio_order(form)
            expected_sha = await anyio.to_thread.run_sync(_transcript_audio_sha256, target)
            suffix = Path(item.filename).suffix.lower()
            if suffix not in _AUDIO_SUFFIXES:
                raise InputProblem("仅支持 MP3、WAV 或 M4A 录音。")

            def _verify_and_save() -> dict:
                with tempfile.TemporaryFile() as tmp:
                    h = hashlib.sha256()
                    total = 0
                    while block := item.file.read(1024 * 1024):
                        total += len(block)
                        if total > audio.LONG_BYTES:
                            raise InputProblem("录音文件过大（超过 2 GB）。")
                        h.update(block)
                        tmp.write(block)
                    actual_sha = h.hexdigest()
                    if (_file_sha256(check_unlinked(target, root)) != digest
                            or self._binding_version(project, rel_path, digest) != version):
                        raise InputProblem("访谈稿已变化，请重新打开后再关联录音。")
                    if expected_sha:
                        if actual_sha != expected_sha:
                            return {"bound": False, "matched": False}
                        tmp.seek(0)
                        _persist_audio_binding(
                            root,
                            sha256=actual_sha,
                            name=Path(item.filename).name,
                            suffix=suffix,
                            stream=tmp,
                            rel_path=rel_path,
                        )
                        return {"bound": True, "matched": True, "manual": False, "bound_audio": self.bound_audio_info(project, rel_path)}

                    # External imported transcript (.srt/.vtt/.docx/.txt/.md/external .json): persist local manual link.
                    old_manual_sha = _read_manual_binding_sha(root, rel_path)
                    tmp.seek(0)
                    _persist_audio_binding(
                        root,
                        sha256=actual_sha,
                        name=Path(item.filename).name,
                        suffix=suffix,
                        stream=tmp,
                        manual_rel_path=rel_path,
                    )
                    link_path = _manual_binding_path(root, rel_path)
                    _write_binding(link_path, {"rel_path": rel_path, "audio_sha256": actual_sha,
                                              "source_digest": digest, "source_version": version})
                    if old_manual_sha and old_manual_sha != actual_sha:
                        _remove_manual_ref(root, old_manual_sha, rel_path)
                        _maybe_prune_unbound_audio(root, old_manual_sha)
                    return {"bound": True, "matched": True, "manual": True, "bound_audio": self.bound_audio_info(project, rel_path)}

            return await anyio.to_thread.run_sync(_verify_and_save)

    def _unbind_audio(self, project: str, data: dict) -> dict:
        root = self._root(project)
        rel_path = normalize_relative_path(str(data.get("rel_path", "")).strip())
        if not rel_path or any(part.startswith(".") for part in rel_path.split("/")):
            raise InputProblem("缺少目标访谈稿路径。")
        target = check_unlinked(root / rel_path, root)
        if "source_digest" in data:
            if (not target.is_file() or _file_sha256(target) != data["source_digest"]
                    or self._binding_version(project, rel_path, data["source_digest"]) != data.get("version")):
                raise InputProblem("访谈稿已变化，请重新打开后检查录音关联。")
        self._accept_audio_order(data)
        sha = _transcript_audio_sha256(target)
        manual_sha = _read_manual_binding_sha(root, rel_path)
        if manual_sha:
            _manual_binding_path(root, rel_path).unlink(missing_ok=True)
            _remove_manual_ref(root, manual_sha, rel_path)
            _maybe_prune_unbound_audio(root, manual_sha)
        if not sha:
            return {"ok": True}
        meta_path = _audio_meta_path(root, sha)
        if not meta_path.exists():
            # An unlink can arrive before the browser finishes sending a binding.
            check_unlinked(root / CACHE, root).mkdir(mode=0o700, exist_ok=True)
            _audio_dir(root).mkdir(mode=0o700, exist_ok=True)
            _write_binding(meta_path, {"sha256": sha, "unlinked_paths": [rel_path]})
        elif meta_path.is_file() and not meta_path.is_symlink():
            try:
                meta = json.loads(meta_path.read_bytes())
            except ValueError:
                raise InputProblem("无法读取录音关联记录。请重新关联原录音后再试。") from None
            if not isinstance(meta, dict):
                raise InputProblem("无法读取录音关联记录。请重新关联原录音后再试。")
            meta["unlinked_paths"] = list(dict.fromkeys([
                *(str(x) for x in (meta.get("unlinked_paths") or []) if isinstance(x, str) and x),
                rel_path,
            ]))
            _write_binding(meta_path, meta)
        _maybe_prune_unbound_audio(root, sha)
        return {"ok": True}

    async def _segment_preview(self, request) -> dict:
        if self.preparing or len(self.segment_previews) >= 3:
            raise InputProblem("本机正在准备局部录音。请稍后再试。")
        self.preparing = True
        try:
            length = int(request.headers.get("content-length", "0"))
            if length <= 0:
                raise InputProblem("无法确认本机录音的大小。请重新关联录音后再试。")
            if length > audio.MAX_BYTES + 65536:
                raise InputProblem("局部重转所选录音超过 512 MB。请先在本机裁切后再试。")
            async with request.form(max_files=1, max_fields=16) as form:
                item = form.get("recording")
                use_bound = str(form.get("use_bound_audio", "")).strip().lower() in ("1", "true", "yes")
                project = str(form.get("project", ""))
                root = self._root(project)
                rel_path = str(form.get("rel_path", "")).strip()
                segment_id = str(form.get("segment_id", "")).strip()
                if not rel_path or not segment_id:
                    raise InputProblem("缺少目标发言位置，请重新打开局部重转。")
                seg_engine = _parse_engine(form.get("engine", ENGINE_FLASH))
                if seg_engine == ENGINE_FILETRANS:
                    raise InputProblem("局部重转仅支持分片模型（千问 4 ASR 或 Flash）。")
                mode = _parse_mode(seg_engine, form.get("mode", "dialect"))
                workspace = qwen.normalize_workspace(str(form.get("workspace", "")).strip())
                qwen.endpoint(workspace)
                hotwords = self._parse_hotwords(project, form.get("hotwords", ""))
                try:
                    start_ms = int(round(float(form.get("start_ms", -1))))
                    end_ms = int(round(float(form.get("end_ms", -1))))
                except (TypeError, ValueError):
                    raise InputProblem("请填写有效的起止时间。") from None
                if getattr(item, "filename", None):
                    suffix = Path(item.filename).suffix.lower()
                    rec_name = Path(item.filename).name
                    wav, sha256, clamped_end = await anyio.to_thread.run_sync(
                        audio.extract_clip, item.file, suffix, start_ms, end_ms
                    )
                elif use_bound:
                    bound = await anyio.to_thread.run_sync(self.resolve_bound_audio, project, rel_path)
                    if not bound or not bound.get("available"):
                        raise InputProblem("请先在清洗页关联本机录音。")
                    rec_name = bound["name"]
                    def _extract_bound():
                        with bound["path"].open("rb") as stream:
                            clip = audio.extract_clip(stream, bound["ext"], start_ms, end_ms)
                        if clip[1] != bound["audio_sha256"]:
                            raise InputProblem("录音已变化，请重新关联原文件。")
                        return clip
                    wav, sha256, clamped_end = await anyio.to_thread.run_sync(_extract_bound)
                else:
                    raise InputProblem("请先在清洗页关联本机录音。")
                seg = SegmentDraft(
                    wav=wav,
                    project=project,
                    rel_path=rel_path,
                    segment_id=segment_id,
                    recording_name=rec_name,
                    audio_sha256=sha256,
                    start_ms=start_ms,
                    end_ms=clamped_end,
                    mode=mode,
                    workspace=workspace,
                    hotwords=hotwords,
                    root_id=_stamp(root),
                    engine=seg_engine,
                    clip_options=_clip_options(seg_engine, form, segment=True),
                )
            token = secrets.token_urlsafe(32)
            self.segment_previews[token] = seg
            asyncio.get_running_loop().call_later(TTL, self._drop_segment, token)
            res = seg.preview(token)
            res["key_configured"] = bool(self._key(seg.workspace))
            return res
        finally:
            self.preparing = False

    async def _segment_start(self, project: str, token: str, data: dict) -> dict:
        seg = self.segment_previews.get(token)
        if not seg or seg.expires <= time.monotonic() or seg.project != project:
            raise InputProblem(EXPIRED)
        if data.get("confirmed") is not True:
            raise InputProblem("请先确认局部重转时间范围与预估费用。")
        root = self._check_root(project, seg.root_id)
        if not isinstance(data.get("key", ""), str):
            raise InputProblem("请重新填写千问 API Key。", "key")
        key = data.get("key", "").strip() or self._key(seg.workspace)
        if not re.fullmatch(r"[!-~]{1,512}", key):
            raise InputProblem("请填写北京地域的千问 API Key。", "key")
        self.segment_previews.pop(token, None)
        est = _estimate_for(seg.engine, seg.duration_ms / 1000)
        try:
            if seg.engine == ENGINE_QWEN4:
                result = await qwen.recognize(
                    seg.wav, seg.workspace, key, seg.mode, 1,
                    seg.start_ms, seg.duration_ms,
                    model=seg.model,
                    hotwords=seg.hotwords or None,
                    acoustic_scene=seg.clip_options["acoustic_scene"],
                )
            elif seg.hotwords:
                result = await qwen.recognize(
                    seg.wav, seg.workspace, key, seg.mode, 1,
                    seg.start_ms, seg.duration_ms, hotwords=seg.hotwords,
                )
            else:
                result = await qwen.recognize(
                    seg.wav, seg.workspace, key, seg.mode, 1,
                    seg.start_ms, seg.duration_ms,
                )
        except Exception as exc:
            msg = str(exc) if isinstance(exc, InputProblem) else explain(exc, "save")
            rejected = isinstance(exc, qwen.Rejected)
            risk = "" if (_is_account_stop_error(msg) or rejected) else "局部重转请求未收到完整答复，可能已计费。"
            await anyio.to_thread.run_sync(
                lambda: ledger.append_entry(
                    root, kind="segment", recording_name=seg.recording_name, audio_sha256=seg.audio_sha256,
                    duration_ms=seg.duration_ms, range_ms=[seg.start_ms, seg.end_ms],
                    engine=seg.engine, model=seg.model, mode=seg.mode,
                    hotword_count=len(seg.hotwords), requests_planned=1, requests_sent=0 if rejected else 1,
                    estimate_cny=[0.0, 0.0] if rejected else est, usage={}, status="error", risk=risk,
                )
            )
            raise
        usage = result.get("usage") or {}
        await anyio.to_thread.run_sync(
            lambda: ledger.append_entry(
                root, kind="segment", recording_name=seg.recording_name, audio_sha256=seg.audio_sha256,
                duration_ms=seg.duration_ms, range_ms=[seg.start_ms, seg.end_ms],
                engine=seg.engine, model=seg.model, mode=seg.mode,
                hotword_count=len(seg.hotwords), requests_planned=1, requests_sent=1,
                estimate_cny=est, usage=usage, status="done",
            )
        )
        return {
            "segment_id": seg.segment_id,
            "rel_path": seg.rel_path,
            "start_ms": seg.start_ms,
            "end_ms": seg.end_ms,
            "engine": seg.engine,
            "model": seg.model,
            "mode": seg.mode,
            "hotwords": list(seg.hotwords),
            "text": result.get("text", ""),
            "turns": result.get("turns", []),
            "usage": usage,
            "estimate": est,
            "reported_cny": ledger.reported_cny(usage, model=seg.model),
        }

    def _build_batch_item(
        self,
        *,
        index: int,
        project: str,
        root: Path,
        stream,
        raw_name: str,
        source_path: str,
        engine: str,
        mode: str,
        speaker_count: int | None,
        folder: str,
        workspace: str,
        hotwords: list[str],
        clip_options: dict,
        expected_sha256: str = "",
    ) -> BatchItem:
        suffix = Path(raw_name).suffix.lower()
        try:
            rec = audio.prepare(
                stream,
                suffix,
                long_form=(engine == ENGINE_FILETRANS),
                keep_original=(not source_path),
            )
        except InputProblem as exc:
            return BatchItem(index=index, name=raw_name, filename="", source_path=source_path,
                             status="skipped", error=str(exc))
        try:
            if expected_sha256 and rec.sha256 != expected_sha256:
                rec.close()
                return BatchItem(index=index, name=raw_name, filename="", source_path=source_path,
                                 status="skipped", error="文件内容已变动，与原批量任务不一致。")
            draft = self._build_draft(
                project=project, root=root, recording=rec, raw_filename=raw_name,
                engine=engine, mode=mode, speaker_count=speaker_count,
                folder=folder, workspace=workspace, hotwords=hotwords,
                source_path=source_path, clip_options=clip_options,
            )
        except Exception as exc:
            rec.close()
            msg = str(exc) if isinstance(exc, InputProblem) else explain(exc, "save")
            return BatchItem(index=index, name=raw_name, filename="", source_path=source_path,
                             status="skipped", error=msg)
        preview = draft.preview("tmp")
        existing = _existing_transcripts(root, draft.audio_sha256)
        phase = draft.remote["phase"] if engine == ENGINE_FILETRANS else ""
        if engine == ENGINE_FILETRANS and not draft.results and phase in ("uncertain", "failed"):
            status = "uncertain"
            err = filetrans.UNKNOWN if phase == "uncertain" else filetrans.FAILED
        else:
            status = "pending"
            err = ""
        reqs = (1 if (phase == "ready" and not draft.results) else 0) if engine == ENGINE_FILETRANS else (draft.total - len(draft.results))
        return BatchItem(
            index=index,
            name=raw_name,
            filename=draft.filename,
            source_path=source_path,
            draft=draft,
            audio_sha256=draft.audio_sha256,
            duration_ms=draft.duration_ms,
            job=draft.job,
            requests=reqs,
            estimate=preview["estimate"],
            existing=existing,
            status=status,
            error=err,
            remote_phase=phase,
        )

    async def _register_batch_preview(self, batch: BatchDraft) -> dict:
        token = secrets.token_urlsafe(32)
        batch.skip_duplicates()
        self.batch_previews[token] = batch
        asyncio.get_running_loop().call_later(TTL, self._drop_batch, token)
        res = batch.preview(token)
        res["key_configured"] = bool(self._key(batch.workspace))
        busy = self._queue_busy_count()
        res["will_queue"] = busy > 0
        res["queue_busy_count"] = busy
        return res

    def _prepare_folder_batch(self, data: dict) -> BatchDraft:
        project = str(data.get("project", ""))
        root = self._root(project)
        engine = _parse_engine(data.get("engine", ENGINE_FLASH))
        mode = _parse_mode(engine, data.get("mode", "dialect"))
        clip_options = _clip_options(engine, data)
        speaker_count = _parse_speaker_count(engine, mode, data.get("speaker_count", ""))
        hotwords = self._parse_hotwords(project, data.get("hotwords", []))
        folder = self.sanitize_folder(str(data.get("folder", "")))
        if not folder:
            raise InputProblem("请为访谈稿选择子库。")
        validate_kind("interview", folder + "/稿.json")
        workspace = qwen.normalize_workspace(str(data.get("workspace", "")).strip())
        _endpoint_for(engine, workspace)
        source_dir_raw = str(data.get("source_dir", "")).strip()
        if not source_dir_raw:
            raise InputProblem("请先选择录音文件夹。")
        directory = Path(source_dir_raw).expanduser().resolve()
        audio_files = _scan_audio_folder(directory)
        items: list[BatchItem] = []
        try:
            for idx, fpath in enumerate(audio_files, 1):
                rel_name = fpath.relative_to(directory).as_posix()
                with fpath.open("rb") as stream:
                    item = self._build_batch_item(
                        index=idx, project=project, root=root, stream=stream,
                        raw_name=rel_name, source_path=str(fpath), clip_options=clip_options,
                        engine=engine, mode=mode, speaker_count=speaker_count,
                        folder=folder, workspace=workspace, hotwords=hotwords,
                    )
                items.append(item)
        except BaseException:
            for it in items:
                it.close_audio()
            raise
        return BatchDraft(
            batch_id=secrets.token_hex(8),
            project=project,
            folder=folder,
            engine=engine,
            mode=mode,
            speaker_count=speaker_count,
            workspace=workspace,
            hotwords=hotwords,
            source_dir=str(directory),
            root_id=_stamp(root),
            items=items,
            clip_options=clip_options,
        )

    async def _batch_upload_preview(self, request) -> dict:
        if self.preparing or len(self.batch_previews) >= 3:
            raise InputProblem("本机正在准备批量录音。请先关闭其他预览，稍后再试。")
        self.preparing = True
        items: list[BatchItem] = []
        try:
            hint_engine = _parse_engine(request.query_params.get("engine", ENGINE_FLASH))
            async with request.form(max_files=MAX_BATCH_FILES, max_fields=20) as form:
                uploads = [f for f in form.getlist("recording") if getattr(f, "filename", None)]
                if len(uploads) < 1:
                    raise InputProblem("请至少选择一份录音。")
                if len(uploads) > MAX_BATCH_FILES:
                    raise InputProblem(f"单次批量导入最多支持 {MAX_BATCH_FILES} 份录音，请分批选择。")
                project = str(form.get("project", ""))
                root = self._root(project)
                engine = _parse_engine(form.get("engine") or hint_engine)
                mode = _parse_mode(engine, form.get("mode", "dialect"))
                clip_options = _clip_options(engine, form)
                speaker_count = _parse_speaker_count(engine, mode, form.get("speaker_count", ""))
                hotwords = self._parse_hotwords(project, form.get("hotwords", ""))
                folder = self.sanitize_folder(str(form.get("folder", "")))
                if not folder:
                    raise InputProblem("请为访谈稿选择子库。")
                validate_kind("interview", folder + "/稿.json")
                workspace = qwen.normalize_workspace(str(form.get("workspace", "")).strip())
                _endpoint_for(engine, workspace)
                for idx, up in enumerate(uploads, 1):
                    item = await anyio.to_thread.run_sync(
                        lambda i=idx, u=up: self._build_batch_item(
                            index=i, project=project, root=root, stream=u.file,
                            raw_name=u.filename, source_path="", clip_options=clip_options,
                            engine=engine, mode=mode, speaker_count=speaker_count,
                            folder=folder, workspace=workspace, hotwords=hotwords,
                        )
                    )
                    items.append(item)
            batch = BatchDraft(
                batch_id=secrets.token_hex(8),
                project=project,
                folder=folder,
                engine=engine,
                mode=mode,
                speaker_count=speaker_count,
                workspace=workspace,
                hotwords=hotwords,
                source_dir="",
                root_id=_stamp(root),
                items=items,
                clip_options=clip_options,
            )
            items = []
            return await self._register_batch_preview(batch)
        finally:
            for it in items:
                it.close_audio()
            self.preparing = False

    def _prepare_batch_resume(self, project: str, batch_id: str) -> BatchDraft:
        root = self._root(project)
        path = _batch_path(root, batch_id)
        if not path.exists():
            raise InputProblem("未找到这份批量转写任务，可能已完成或已放弃。")
        try:
            manifest = path.read_bytes()
            data = json.loads(manifest)
            if data.get("batch_id") != batch_id or data.get("project") != project:
                raise ValueError
        except ValueError:
            raise InputProblem("批量任务进度文件已损坏，请放弃后重新选择。") from None
        engine = _parse_engine(data.get("engine", ENGINE_FLASH))
        mode = _parse_mode(engine, data.get("mode", "dialect"))
        clip_options = _clip_options(engine, data)
        speaker_count = _parse_speaker_count(engine, mode, data.get("speaker_count"))
        hotwords = [str(t) for t in (data.get("hotwords") or []) if isinstance(t, str) and t.strip()]
        folder = self.sanitize_folder(str(data.get("folder", "")))
        validate_kind("interview", folder + "/稿.json")
        workspace = qwen.normalize_workspace(str(data.get("workspace", "")).strip())
        _endpoint_for(engine, workspace)
        source_dir = str(data.get("source_dir") or "")
        items: list[BatchItem] = []
        try:
            for raw in data.get("items") or []:
                idx = int(raw.get("index", len(items) + 1))
                name = str(raw.get("name") or "")
                filename = str(raw.get("filename") or "")
                status = str(raw.get("status") or "pending")
                job = str(raw.get("job") or "")
                spath = str(raw.get("source_path") or "")
                sha = str(raw.get("audio_sha256") or "")
                if status == "done":
                    items.append(BatchItem(
                        index=idx, name=name, filename=filename, source_path=spath,
                        audio_sha256=sha, duration_ms=int(raw.get("duration_ms") or 0),
                        job=job, status="done", path=str(raw.get("path") or ""),
                    ))
                    continue
                if raw.get("receipt"):
                    items.append(BatchItem(
                        index=idx, name=name, filename=filename, source_path=spath,
                        audio_sha256=sha, duration_ms=int(raw.get("duration_ms") or 0),
                        job=job, status="recover", path=str(raw.get("path") or ""),
                        receipt=raw["receipt"],
                    ))
                    continue
                if status in ("skipped", "duplicate"):
                    items.append(BatchItem(
                        index=idx, name=name, filename=filename, source_path=spath,
                        status=status, error=str(raw.get("error") or ""),
                    ))
                    continue
                # Try direct Filetrans resume first if pending is submitted/uncertain/failed or has results
                if engine == ENGINE_FILETRANS and job and _snapshot(root, job).exists():
                    try:
                        draft = self._prepare_direct_resume(project, job)
                        preview = draft.preview("tmp")
                        phase = draft.remote["phase"]
                        item_status = "uncertain" if (not draft.results and phase in ("uncertain", "failed")) else "pending"
                        item_err = filetrans.UNKNOWN if phase == "uncertain" else (filetrans.FAILED if phase == "failed" else "")
                        items.append(BatchItem(
                            index=idx, name=name, filename=draft.filename, source_path=spath,
                            draft=draft, audio_sha256=draft.audio_sha256, duration_ms=draft.duration_ms,
                            job=draft.job, requests=0, estimate=preview["estimate"],
                            existing=_existing_transcripts(root, draft.audio_sha256),
                            status=item_status, error=item_err, remote_phase=phase,
                        ))
                        continue
                    except InputProblem:
                        pass
                if spath and Path(spath).is_file():
                    with Path(spath).open("rb") as stream:
                        item = self._build_batch_item(
                            index=idx, project=project, root=root, stream=stream,
                            raw_name=name, source_path=spath, engine=engine, mode=mode,
                            speaker_count=speaker_count, folder=folder, workspace=workspace,
                            hotwords=hotwords, expected_sha256=sha, clip_options=clip_options,
                        )
                    items.append(item)
                else:
                    items.append(BatchItem(
                        index=idx, name=name, filename=filename, source_path=spath,
                        audio_sha256=sha, duration_ms=int(raw.get("duration_ms") or 0),
                        job=job, status="skipped",
                        error="无法读取原录音文件。浏览器多选任务请重新选择录音或改用「选择录音文件夹…」。",
                    ))
        except BaseException:
            for it in items:
                it.close_audio()
            raise
        return BatchDraft(
            batch_id=batch_id,
            project=project,
            folder=folder,
            engine=engine,
            mode=mode,
            speaker_count=speaker_count,
            workspace=workspace,
            hotwords=hotwords,
            source_dir=source_dir,
            root_id=_stamp(root),
            items=items,
            clip_options=clip_options,
            created_at=str(data.get("created_at") or ""),
            manifest_digest=hashlib.sha256(manifest).hexdigest(),
        )

    def _batch_start(self, project: str, token: str, data: dict) -> dict:
        batch = self.batch_previews.get(token)
        if not batch or batch.expires <= time.monotonic() or batch.project != project:
            raise InputProblem(EXPIRED)
        if data.get("confirmed") is not True:
            raise InputProblem("请先确认批量录音范围、热词和预估费用。")
        if batch.batch_id in self._active_batch_ids(project):
            raise InputProblem("这份批量任务已在转写或排队中，请到通知中心查看，无需重复提交。")
        root = self._check_root(project, batch.root_id, batch.folder)
        runnable = [i for i in batch.items if i.runnable]
        if not runnable:
            raise InputProblem("没有可执行的录音项。请核对跳过或锁定原因。")
        active_jobs = self._active_job_ids(project)
        if any(i.job and i.job in active_jobs for i in runnable):
            raise InputProblem("所选录音中有任务已在转写或排队中，请勿重复提交。")
        for item in runnable:
            if item.draft:
                pending = _snapshot(root, item.job)
                if (_file_sha256(pending) if pending.is_file() else "") != item.draft.previous:
                    raise InputProblem("录音的转写进度已改变，请重新核对剩余范围。")
        if len(self.queue) >= MAX_QUEUED_TASKS:
            raise InputProblem(f"排队中的转写任务已达上限（{MAX_QUEUED_TASKS} 项）。请等前序任务完成后再添加。")
        if not isinstance(data.get("key", ""), str):
            raise InputProblem("请重新填写千问 API Key。", "key")
        key = data.get("key", "").strip() or self._key(batch.workspace)
        needs_key = any(i.draft.needs_key for i in runnable if i.draft is not None)
        if needs_key and not re.fullmatch(r"[!-~]{1,512}", key):
            raise InputProblem("请填写北京地域的千问 API Key。", "key")
        manifest = _batch_path(root, batch.batch_id)
        has_prior_manifest = manifest.exists()
        if (has_prior_manifest != bool(batch.manifest_digest)
                or (has_prior_manifest and _file_sha256(manifest) != batch.manifest_digest)):
            raise InputProblem("批量进度已经变化，请刷新后继续。")
        batch.parallelism = requested(data.get("parallelism", 1), len(runnable))
        queued_behind = self._queue_busy_count() > 0
        self.batch_previews.pop(token, None)
        tid = self.tracker.start_task(
            "transcription",
            f"批量转写 · {len(runnable)} 份录音",
            steps=[],
            stage="queued" if queued_behind else "transcription",
            stage_label="排队等待中" if queued_behind else "准备开始批量转写",
            indeterminate=queued_behind,
            meta={
                "project": project,
                "batch": True,
                "batch_id": batch.batch_id,
                "engine": batch.engine,
                "parallelism": batch.parallelism,
                "queued": queued_behind,
                "done_count": sum(1 for i in batch.items if i.status == "done"),
                "total_count": len(batch.items),
            },
        ).task_id
        self._enqueue_job(_QueuedJob(
            task_id=tid,
            kind="batch",
            project=project,
            key=key,
            batch=batch,
            has_prior_checkpoint=has_prior_manifest,
        ))
        return {"task_id": tid, "batch_id": batch.batch_id, "queued": queued_behind}

    async def _crosscheck_preview(self, request) -> dict:
        if self.preparing or len(self.crosscheck_previews) >= 3:
            raise InputProblem("本机正在准备多模型核验片段。请稍后再试。")
        self.preparing = True
        try:
            length = int(request.headers.get("content-length", "0"))
            if length <= 0:
                raise InputProblem("无法确认本机录音的大小。请重新关联录音后再试。")
            if length > audio.MAX_BYTES + 65536:
                raise InputProblem("多模型核验所选录音超过 512 MB。请先在本机裁切后再试。")
            async with request.form(max_files=1, max_fields=18) as form:
                item = form.get("recording")
                use_bound = str(form.get("use_bound_audio", "")).strip().lower() in ("1", "true", "yes")
                project = str(form.get("project", ""))
                root = self._root(project)
                rel_path = str(form.get("rel_path", "")).strip()
                segment_id = str(form.get("segment_id", "")).strip()
                if not rel_path or not segment_id:
                    raise InputProblem("缺少目标发言位置，请重新打开多模型核验。")
                raw_provs = form.get("providers", "[]")
                try:
                    parsed_provs = json.loads(raw_provs) if isinstance(raw_provs, str) else raw_provs
                except ValueError:
                    raise InputProblem("请至少选择一个核验模型（混元 Hy ASR 3.0 或豆包 2.0）。") from None
                if not isinstance(parsed_provs, list):
                    raise InputProblem("请至少选择一个核验模型（混元 Hy ASR 3.0 或豆包 2.0）。")
                providers = []
                for p in parsed_provs:
                    ps = str(p).strip().lower()
                    if ps not in ("hunyuan", "doubao"):
                        raise InputProblem("仅支持混元 Hy ASR 3.0 或豆包录音文件识别 2.0 作为交叉核验模型。")
                    if ps not in providers:
                        providers.append(ps)
                if not providers:
                    raise InputProblem("请至少勾选一个核验模型（混元 Hy ASR 3.0 或豆包 2.0）。")
                speakers = str(form.get("speakers", "")).strip().lower() in ("1", "true", "yes", "on")
                baseline_text = str(form.get("baseline_text", "")).strip()
                baseline_speaker = str(form.get("baseline_speaker", "")).strip()
                try:
                    start_ms = int(round(float(form.get("start_ms", -1))))
                    end_ms = int(round(float(form.get("end_ms", -1))))
                except (TypeError, ValueError):
                    raise InputProblem("请填写有效的起止时间。") from None
                if getattr(item, "filename", None):
                    suffix = Path(item.filename).suffix.lower()
                    rec_name = Path(item.filename).name
                    wav, sha256, clamped_end = await anyio.to_thread.run_sync(
                        audio.extract_clip, item.file, suffix, start_ms, end_ms
                    )
                elif use_bound:
                    bound = await anyio.to_thread.run_sync(self.resolve_bound_audio, project, rel_path)
                    if not bound or not bound.get("available"):
                        raise InputProblem("请先在清洗页关联本机录音。")
                    rec_name = bound["name"]
                    def _extract_bound_cc():
                        with bound["path"].open("rb") as stream:
                            clip = audio.extract_clip(stream, bound["ext"], start_ms, end_ms)
                        if clip[1] != bound["audio_sha256"]:
                            raise InputProblem("录音已变化，请重新关联原文件。")
                        return clip
                    wav, sha256, clamped_end = await anyio.to_thread.run_sync(_extract_bound_cc)
                else:
                    raise InputProblem("请先在清洗页关联本机录音。")
                if "hunyuan" in providers and (len(wav) > hunyuan.MAX_WAV_BYTES or (clamped_end - start_ms) > hunyuan.MAX_CLIP_SECONDS * 1000):
                    raise InputProblem(f"混元 Hy ASR 3.0 单次片段核验最多支持 {hunyuan.MAX_CLIP_SECONDS} 秒（5 MB），请缩小时间范围。")
                cc = CrossCheckDraft(
                    wav=wav,
                    project=project,
                    rel_path=rel_path,
                    segment_id=segment_id,
                    recording_name=rec_name,
                    audio_sha256=sha256,
                    start_ms=start_ms,
                    end_ms=clamped_end,
                    baseline_text=baseline_text,
                    baseline_speaker=baseline_speaker,
                    providers=providers,
                    speakers=speakers,
                    root_id=_stamp(root),
                )
            token = secrets.token_urlsafe(32)
            self.crosscheck_previews[token] = cc
            asyncio.get_running_loop().call_later(TTL, self._drop_crosscheck, token)
            settings = self._settings()
            prov_info = []
            for p in cc.providers:
                if p == "hunyuan":
                    prov_info.append({
                        "id": "hunyuan",
                        "label": "腾讯混元 Hy ASR 3.0",
                        "model": settings["hunyuan"]["engine_model"],
                        "endpoint": hunyuan.ENDPOINT,
                        "configured": settings["hunyuan"]["configured"],
                        "engine_model": settings["hunyuan"]["engine_model"],
                    })
                else:
                    prov_info.append({
                        "id": "doubao",
                        "label": "豆包录音文件识别 2.0",
                        "model": settings["doubao"]["resource_id"],
                        "endpoint": doubao.ENDPOINT,
                        "configured": settings["doubao"]["configured"],
                        "resource_id": settings["doubao"]["resource_id"],
                    })
            return {
                "token": token,
                "project": cc.project,
                "rel_path": cc.rel_path,
                "segment_id": cc.segment_id,
                "start_ms": cc.start_ms,
                "end_ms": cc.end_ms,
                "duration_ms": cc.duration_ms,
                "speakers": cc.speakers,
                "providers": prov_info,
                "policy_notice": crosscheck.POLICY_NOTICE,
            }
        finally:
            self.preparing = False

    async def _crosscheck_start(self, project: str, token: str, data: dict) -> dict:
        cc = self.crosscheck_previews.get(token)
        if not cc or cc.expires <= time.monotonic() or cc.project != project:
            raise InputProblem(EXPIRED)
        if data.get("confirmed") is not True:
            raise InputProblem("请先确认本次外发片段范围并分别授权所选核验模型。")
        auth_provs = data.get("authorized_providers")
        if not isinstance(auth_provs, list) or sorted(set(str(x) for x in auth_provs)) != sorted(cc.providers):
            raise InputProblem("请逐一确认授权所有已勾选的核验模型，未获单独授权的模型不会发送音频。")
        root = self._check_root(project, cc.root_id)

        hy_id = hy_key = hy_eng = ""
        db_key = db_res = ""
        if "hunyuan" in cc.providers:
            env_id, env_key, env_eng = self._hunyuan_creds()
            hy_id = str(data.get("hunyuan_id") or "").strip() or env_id
            hy_key = str(data.get("hunyuan_key") or "").strip() or env_key
            hy_eng = str(data.get("hunyuan_engine") or "").strip() or env_eng
            hunyuan._validate_credentials(hy_id, hy_key)
            hy_eng = hunyuan._validate_engine(hy_eng)
        if "doubao" in cc.providers:
            env_db_key, env_db_res = self._doubao_creds()
            db_key = str(data.get("doubao_key") or "").strip() or env_db_key
            db_res = str(data.get("doubao_resource") or "").strip() or env_db_res
            doubao._validate_credentials(db_key, db_res)

        self.crosscheck_previews.pop(token, None)
        provider_results: list[dict] = []
        errors: list[dict] = []

        for prov in cc.providers:
            try:
                if prov == "hunyuan":
                    hy_kwargs = dict(speakers=cc.speakers, offset_ms=cc.start_ms, duration_ms=cc.duration_ms)
                    if hy_eng != hunyuan.DEFAULT_ENGINE:
                        hy_kwargs["engine_model"] = hy_eng
                    res = await hunyuan.verify_clip(cc.wav, hy_id, hy_key, **hy_kwargs)
                else:
                    res = await doubao.verify_clip(
                        cc.wav, db_key, resource_id=db_res,
                        speakers=cc.speakers, offset_ms=cc.start_ms, duration_ms=cc.duration_ms,
                    )
                provider_results.append(res)
                await anyio.to_thread.run_sync(
                    lambda r=res, p=prov: ledger.append_entry(
                        root, kind="segment", recording_name=cc.recording_name, audio_sha256=cc.audio_sha256,
                        duration_ms=cc.duration_ms, range_ms=[cc.start_ms, cc.end_ms],
                        engine=p, model=r["model"], mode="speakers" if cc.speakers else "dialect",
                        hotword_count=0, requests_planned=1, requests_sent=1,
                        estimate_cny=[0.0, 0.0], usage=r.get("usage") or {}, status="done",
                    )
                )
            except Exception as exc:
                msg = str(exc) if isinstance(exc, InputProblem) else explain(exc, "save")
                rejected = isinstance(exc, (hunyuan.Rejected, doubao.Rejected))
                errors.append({
                    "provider": prov,
                    "label": "腾讯混元 Hy ASR 3.0" if prov == "hunyuan" else "豆包录音文件识别 2.0",
                    "error": msg,
                })
                await anyio.to_thread.run_sync(
                    lambda p=prov, rej=rejected: ledger.append_entry(
                        root, kind="segment", recording_name=cc.recording_name, audio_sha256=cc.audio_sha256,
                        duration_ms=cc.duration_ms, range_ms=[cc.start_ms, cc.end_ms],
                        engine=p, model=hy_eng if p == "hunyuan" else db_res,
                        mode="speakers" if cc.speakers else "dialect",
                        hotword_count=0, requests_planned=1, requests_sent=0 if rej else 1,
                        estimate_cny=[0.0, 0.0], usage={}, status="error",
                        risk="" if rej else "跨模型核验请求未返回完整答复，请核对对应云平台账单。",
                    )
                )

        if not provider_results:
            raise InputProblem("所选核验模型均未返回结果：" + "；".join(f"{e['label']}（{e['error']}）" for e in errors))

        report = crosscheck.align_and_diff(
            baseline_text=cc.baseline_text,
            baseline_speaker=cc.baseline_speaker,
            start_ms=cc.start_ms,
            end_ms=cc.end_ms,
            provider_results=provider_results,
        )
        check_token = secrets.token_urlsafe(32)
        self.crosscheck_sessions[check_token] = CrossCheckSession(
            project=cc.project,
            rel_path=cc.rel_path,
            segment_id=cc.segment_id,
            report=report,
            root_id=cc.root_id,
        )
        asyncio.get_running_loop().call_later(TTL, self._drop_crosscheck, check_token)
        llm_cfg = self.engine.config.llm
        return {
            "check_token": check_token,
            "report": report,
            "errors": errors,
            "llm_configured": llm_cfg.is_configured,
            "llm_model": llm_cfg.model if llm_cfg.is_configured else "",
        }

    def _crosscheck_assist_preview(self, project: str, data: dict) -> dict:
        check_token = str(data.get("check_token") or "")
        sess = self.crosscheck_sessions.get(check_token)
        if not sess or sess.expires <= time.monotonic() or sess.project != project:
            raise InputProblem("多模型核验对照会话已过期，请重新发起核验。")
        self._check_root(project, sess.root_id)
        include_ctx = data.get("include_context") is True
        ctx_b = str(data.get("context_before") or "") if include_ctx else ""
        ctx_a = str(data.get("context_after") or "") if include_ctx else ""
        payload = crosscheck.build_assistant_payload(
            sess.report, context_before=ctx_b, context_after=ctx_a,
        )
        assist_token = secrets.token_urlsafe(32)
        self.assist_previews[assist_token] = AssistDraft(
            project=project,
            payload=payload,
            root_id=sess.root_id,
        )
        asyncio.get_running_loop().call_later(TTL, self._drop_crosscheck, assist_token)
        self.engine.reload_config_if_changed()
        llm_cfg = self.engine.config.llm
        return {
            "assist_token": assist_token,
            "authorized_text": payload["authorized_text"],
            "divergent_models": payload["divergent_models"],
            "includes_context": payload["includes_context"],
            "has_substantive_divergence": sess.report["summary"]["has_substantive_divergence"],
            "llm_configured": llm_cfg.is_configured,
            "llm_provider": llm_cfg.provider,
            "llm_model": llm_cfg.model,
            "policy_notice": crosscheck.POLICY_NOTICE,
        }

    async def _crosscheck_assist_run(self, project: str, data: dict) -> dict:
        token = str(data.get("assist_token") or "")
        draft = self.assist_previews.get(token)
        if not draft or draft.expires <= time.monotonic() or draft.project != project:
            raise InputProblem("智能助手复核预览已过期，请重新核对发送范围。")
        if data.get("confirmed") is not True:
            raise InputProblem("请先确认只将所列差异原句与上下文发送给智能助手。")
        self._check_root(project, draft.root_id)
        self.assist_previews.pop(token, None)
        self.engine.reload_config_if_changed()
        cfg = self.engine.config.llm
        return await anyio.to_thread.run_sync(
            lambda: crosscheck.run_assistant_review(cfg, draft.payload, transport_fn=self.llm_transport)
        )

    async def handle(self, request, library: str):
        if (request.headers.get("x-paperrag-library") != library or
                (request.client and request.client.host not in ("testclient", "127.0.0.1", "::1"))):
            raise InputProblem("请从本机工作台重新打开录音转写。")
        action = request.path_params["action"]
        if action == "preview":
            result = await self._preview(request)
        elif action == "segment-preview":
            result = await self._segment_preview(request)
        elif action == "crosscheck-preview":
            result = await self._crosscheck_preview(request)
        elif action == "batch-preview":
            result = await self._batch_upload_preview(request)
        elif action == "bind-audio":
            result = await self._bind_audio(request)
        else:
            data = await request.json()
            project = str(data.get("project", ""))
            token = str(data.get("token", ""))
            result: dict = {"ok": True}
            if action == "settings":
                result = self._settings()
            elif action == "unbind-audio":
                result = await anyio.to_thread.run_sync(self._unbind_audio, project, data)
            elif action == "configure":
                result = self._configure(data)
            elif action == "list":
                result = await anyio.to_thread.run_sync(self._list, project)
                result["active"] = [
                    {"task_id": tid, "job": d.job, "engine": d.engine, "queued": False}
                    for tid, d in self.running.items() if d.project == project
                ] + [
                    {"task_id": tid, "batch_id": b.batch_id, "engine": b.engine, "batch": True, "queued": False}
                    for tid, b in self.running_batches.items() if b.project == project
                ] + [
                    (
                        {"task_id": q.task_id, "job": q.draft.job, "engine": q.draft.engine, "queued": True}
                        if q.kind == "single" and q.draft is not None
                        else {"task_id": q.task_id, "batch_id": q.batch.batch_id, "engine": q.batch.engine, "batch": True, "queued": True}
                    )
                    for q in self.queue if q.project == project
                ]
                result["queue_busy_count"] = self._queue_busy_count()
            elif action == "usage":
                root = self._root(project)
                listed = await anyio.to_thread.run_sync(self._list, project)
                result = await anyio.to_thread.run_sync(
                    lambda: ledger.summarize(root, pending_items=listed["pending"])
                )
            elif action == "pick-folder":
                self._root(project)
                if not self.directory_picker:
                    raise InputProblem("当前环境不支持系统文件夹选择，请直接多选录音文件。")
                try:
                    picked = await anyio.to_thread.run_sync(
                        lambda: self.directory_picker(prompt="选择包含访谈录音的文件夹", initial_dir="")
                    )
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    raise InputProblem("未能打开录音文件夹。请重试「选择文件夹」，也可以直接多选录音文件。") from None
                result = {"path": str(picked)} if picked else {"cancelled": True}
            elif action == "folder-preview":
                if self.preparing or len(self.batch_previews) >= 3:
                    raise InputProblem("本机正在准备批量录音。请先关闭其他预览，稍后再试。")
                self.preparing = True
                try:
                    batch = await anyio.to_thread.run_sync(self._prepare_folder_batch, data)
                    result = await self._register_batch_preview(batch)
                finally:
                    self.preparing = False
            elif action == "batch-resume-preview":
                batch = await anyio.to_thread.run_sync(self._prepare_batch_resume, project, str(data.get("batch_id", "")))
                result = await self._register_batch_preview(batch)
            elif action == "batch-start":
                result = self._batch_start(project, token, data)
            elif action == "batch-discard" and data.get("confirmed") is True:
                bid = str(data.get("batch_id", ""))
                if bid in self._active_batch_ids(project):
                    raise InputProblem("请先在通知中心暂停或取消排队后再放弃任务。")
                _batch_path(self._root(project), bid).unlink(missing_ok=True)
            elif action == "resume-preview":
                result = await self._resume_preview(project, str(data.get("job", "")))
            elif action == "cancel-preview":
                self._drop(token)
                self._drop_segment(token)
                self._drop_batch(token)
                self._drop_crosscheck(token)
            elif action == "start":
                result = self._start(project, token, data)
            elif action == "segment-start":
                result = await self._segment_start(project, token, data)
            elif action == "crosscheck-start":
                result = await self._crosscheck_start(project, token, data)
            elif action == "crosscheck-assist-preview":
                result = self._crosscheck_assist_preview(project, data)
            elif action == "crosscheck-assist-run":
                result = await self._crosscheck_assist_run(project, data)
            elif action == "stop":
                tid = str(data.get("task_id", ""))
                queued_entry = self._pop_queued(tid, project)
                if queued_entry is not None:
                    if queued_entry.draft is not None:
                        queued_entry.draft.close_audio()
                    if queued_entry.batch is not None:
                        queued_entry.batch.close_audio()
                    self.tracker.finish_task(
                        tid,
                        summary="已取消排队",
                        stopped=True,
                        detail="尚未开始转写，未外发音频、未产生费用。",
                        meta_update={
                            "queued": False,
                            "cancelled_from_queue": True,
                            "has_pending": queued_entry.has_prior_checkpoint,
                        },
                    )
                elif tid in self.running_batches:
                    batch = self.running_batches[tid]
                    if batch.project == project:
                        batch.stop()
                        self.tracker.update_task(
                            tid,
                            stage_label="正在暂停批量任务（等待当前步骤安全停下）",
                            meta_update={"stopping": True},
                        )
                else:
                    draft = self.running.get(tid)
                    if draft and draft.project == project and not draft.saving:
                        draft.stopping = True
                        draft.stop_event.set()
                        if draft.engine == ENGINE_FILETRANS:
                            phase = draft.remote["phase"]
                            label = (
                                "正在停止上传，未提交云端任务" if phase == "ready"
                                else "正在等待提交响应，不会自动重发" if phase == "uncertain"
                                else "正在暂停本机查询（云端任务可能继续运行）"
                            )
                        else:
                            label = "等待当前片段返回，后续请求已停止"
                        self.tracker.update_task(tid, stage_label=label, meta_update={"stopping": True})
            elif action == "discard" and data.get("confirmed") is True:
                job = str(data.get("job", ""))
                if job in self._active_job_ids(project):
                    raise InputProblem("请先在通知中心停止或取消排队后再放弃进度。")
                root = self._root(project)
                snap = _snapshot(root, job)
                old_sha = ""
                if snap.is_file() and not snap.is_symlink():
                    try:
                        old_sha = str(json.loads(snap.read_bytes()).get("audio_sha256") or "")
                    except (OSError, ValueError):
                        old_sha = ""
                snap.unlink(missing_ok=True)
                if old_sha:
                    _maybe_prune_unbound_audio(root, old_sha)
            else:
                raise InputProblem("请重新核对录音和发送范围。")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    def _start(self, project: str, token: str, data: dict) -> dict:
        draft = self.previews.get(token)
        if not draft or draft.expires <= time.monotonic() or draft.project != project:
            raise InputProblem(EXPIRED)
        if data.get("confirmed") is not True:
            raise InputProblem("请先确认本次录音范围、接收方和费用。")
        if draft.job in self._active_job_ids(project):
            raise InputProblem("这份录音已在转写或排队中，请到通知中心查看，无需重复提交。")
        if len(self.queue) >= MAX_QUEUED_TASKS:
            raise InputProblem(f"排队中的转写任务已达上限（{MAX_QUEUED_TASKS} 项）。请等前序任务完成后再添加。")
        root = self._check(draft)
        if _prior(root, draft.job)[1] != draft.previous:
            raise InputProblem("这份录音的进度已改变。请重新核对当前状态。")
        if draft.engine == ENGINE_FILETRANS and not draft.results:
            phase = draft.remote["phase"]
            if phase == "uncertain":
                raise InputProblem(filetrans.UNKNOWN)
            if phase == "failed":
                raise InputProblem(filetrans.FAILED)
        if not isinstance(data.get("key", ""), str):
            raise InputProblem("请重新填写千问 API Key。", "key")
        key = data.get("key", "").strip() or self._key(draft.workspace)
        needs_key = draft.needs_key
        if needs_key and not re.fullmatch(r"[!-~]{1,512}", key):
            raise InputProblem("请填写北京地域的千问 API Key。", "key")
        queued_behind = self._queue_busy_count() > 0
        self.previews.pop(token)
        for other, pending in list(self.previews.items()):
            if pending.project == project and pending.job == draft.job:
                self._drop(other)
        title_prefix = "整段转写 · " if draft.engine == ENGINE_FILETRANS else "录音转写 · "
        tid = self.tracker.start_task(
            "transcription",
            title_prefix + draft.filename[:-5],
            steps=[],
            stage="queued" if queued_behind else "transcription",
            stage_label="排队等待中" if queued_behind else "准备开始转写",
            indeterminate=queued_behind,
            meta={
                "project": project,
                "job": draft.job,
                "engine": draft.engine,
                "queued": queued_behind,
                "remote_phase": draft.remote["phase"] if draft.engine == ENGINE_FILETRANS else "",
            },
        ).task_id
        self._enqueue_job(_QueuedJob(
            task_id=tid,
            kind="single",
            project=project,
            key=key,
            draft=draft,
            has_prior_checkpoint=bool(draft.previous),
        ))
        return {"task_id": tid, "job": draft.job, "engine": draft.engine, "queued": queued_behind}

    @staticmethod
    def _receipt_id(batch: BatchDraft, item: BatchItem, digest: str) -> str:
        fields = [batch.project, batch.batch_id, item.index, item.job, item.path, item.audio_sha256, digest]
        return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:32]

    def _complete_batch_file(self, batch: BatchDraft, item: BatchItem) -> bool:
        # Called on first save and after interruption. No remote operation here.
        with self.engine._primary_sync_lock:
            root = self._check_root(batch.project, batch.root_id, batch.folder)
            receipt = item.receipt
            target = check_unlinked(root / item.path, root)
            if (target.parent != root / batch.folder or target.suffix.lower() != ".json"
                    or not target.is_file() or not _HEX64.fullmatch(item.audio_sha256)
                    or receipt.get("id") != self._receipt_id(batch, item, _file_sha256(target))
                    or _transcript_audio_sha256(target) != item.audio_sha256):
                raise InputProblem("已保存的成稿已移动或变更，请核对原稿。本次未重新发送录音。")
            self.engine.studio_store.set_material_kind(batch.project, item.path, "interview")
            ledger.append_entry(
                root, entry_id=receipt["id"], kind="batch", recording_name=item.filename.removesuffix(".json"),
                audio_sha256=item.audio_sha256, duration_ms=item.duration_ms,
                engine=batch.engine, model=batch.model, mode=batch.mode, hotword_count=len(batch.hotwords),
                range_ms=receipt["range_ms"], requests_planned=receipt["planned"],
                requests_sent=receipt["sent"], estimate_cny=receipt["estimate"],
                usage=receipt["usage"], status="done",
            )
            snapshot = _snapshot(root, item.job)
            if snapshot.is_file() and _file_sha256(snapshot) == receipt["checkpoint"]:
                snapshot.unlink()
            stats = self.engine.sync_primary(project=batch.project)
            if batch.project + "/" + item.path not in stats.searchable:
                raise InputProblem("成稿已保存，检索同步待重试。继续时只补同步。")
            try:
                info = self.bound_audio_info(batch.project, item.path)
                return bool(info.get("available") and info.get("audio_sha256") == item.audio_sha256)
            except Exception:
                return False

    def _save(self, draft: Draft, batch: BatchDraft | None = None,
              item: BatchItem | None = None, accounting: dict | None = None) -> dict:
        with self.engine._primary_sync_lock:
            root = self._check(draft)
            content = draft.transcript()
            folder = check_unlinked(root / draft.folder, root)
            folder.mkdir(parents=True, exist_ok=True)
            dest, handle = self.create_unique(check_unlinked(folder, root), draft.filename)
            path = dest.relative_to(root).as_posix()
            digest = hashlib.sha256(content).hexdigest()
            try:
                with handle:
                    if batch is not None:
                        # Reserve the exact output in the manifest before a completed file can
                        # become visible. The checkpoint remains until both file and ledger agree.
                        item.path = path
                        item.receipt = dict(accounting, id=self._receipt_id(batch, item, digest),
                                            checkpoint=_file_sha256(_snapshot(root, draft.job)))
                        batch.save_manifest(root)
                    handle.write(content)
                    if batch is not None:
                        handle.flush()
                        os.fsync(handle.fileno())
                if batch is None:
                    self.engine.studio_store.set_material_kind(draft.project, path, "interview")
            except BaseException:
                if item is not None:
                    item.receipt = {}
                    item.path = ""
                dest.unlink(missing_ok=True)
                raise
            if batch is not None:
                self._bind_draft_audio(root, draft, rel_path=path)
                bound = self._complete_batch_file(batch, item)
                return dict(path=path, searchable=True, audio_bound=bound, digest=digest)
            try:
                _snapshot(root, draft.job).unlink(missing_ok=True)
            except (OSError, InputProblem):
                # Cleanup is independent of both local playback and search.
                pass
            try:
                self._bind_draft_audio(root, draft, rel_path=path)
                info = self.bound_audio_info(draft.project, path)
                audio_bound = bool(info.get("available") and info.get("audio_sha256") == draft.audio_sha256)
            except Exception:
                audio_bound = False
            try:
                stats = self.engine.sync_primary(project=draft.project)
                searchable = draft.project + "/" + path in stats.searchable
            except Exception:
                searchable = False
            return dict(path=path, searchable=searchable, audio_bound=audio_bound,
                        digest=hashlib.sha256(content).hexdigest())

    async def _record_ledger(
        self,
        draft: Draft,
        *,
        kind: str,
        requests_planned: int,
        requests_sent: int,
        range_ms: list[int],
        estimate_cny: list[float],
        initial_done: int,
        status: str,
        risk: str = "",
    ) -> None:
        try:
            root = self._root(draft.project)
        except Exception:
            return
        # Only this attempt's receipts belong to this cost entry. Earlier
        # clips have already been recorded on stop or failure.
        usage = _sum_usage(draft.results[initial_done:])
        await anyio.to_thread.run_sync(
            lambda: ledger.append_entry(
                root,
                kind=kind,
                recording_name=draft.filename[:-5] if draft.filename.endswith(".json") else draft.filename,
                audio_sha256=draft.audio_sha256,
                duration_ms=draft.duration_ms,
                range_ms=range_ms,
                engine=draft.engine,
                model=draft.model,
                mode=draft.mode,
                hotword_count=len(draft.hotwords),
                requests_planned=requests_planned,
                requests_sent=requests_sent,
                estimate_cny=estimate_cny,
                usage=usage,
                status=status,
                risk=risk,
            )
        )

    async def _execute_draft(
        self,
        draft: Draft,
        key: str,
        *,
        kind: str,
        on_progress,
        batch: BatchDraft | None = None,
        item: BatchItem | None = None,
    ) -> tuple[str, dict]:
        """Run one draft to completion, stop, or exception; returns ('done'|'stopped', payload)."""
        if draft.needs_key and not re.fullmatch(r"[!-~]{1,512}", key):
            raise InputProblem("请填写北京地域的千问 API Key。", "key")
        count, times = draft.total, draft.times()
        initial_done = len(draft.results)
        initial_phase = draft.remote["phase"] if draft.engine == ENGINE_FILETRANS else ""
        sent = 0
        range_start = times[initial_done] if draft.engine != ENGINE_FILETRANS and initial_done < len(times) else 0
        range_end = times[-1]
        planned_est = (
            filetrans.estimate(draft.duration_ms / 1000)
            if (draft.engine == ENGINE_FILETRANS and initial_phase == "ready" and not draft.results)
            else _estimate_for(draft.engine, (range_end - range_start) / 1000)
            if (draft.engine != ENGINE_FILETRANS and initial_done < count)
            else [0.0, 0.0]
        )
        planned_reqs = (1 if (initial_phase == "ready" and not draft.results) else 0) if draft.engine == ENGINE_FILETRANS else (count - initial_done)

        try:
            if draft.engine == ENGINE_FILETRANS:
                if not draft.results:
                    async def save_checkpoint() -> None:
                        root = self._check(draft)
                        await anyio.to_thread.run_sync(draft.checkpoint, root)
                        on_progress(None, None, {"remote_phase": draft.remote["phase"]})

                    def report(label: str, percent: int | None = None) -> None:
                        on_progress(label, percent, {"remote_phase": draft.remote["phase"]})

                    try:
                        if batch and batch.parallelism > 1:
                            await batch.admit_clip(draft)
                        if draft.stopping:
                            raise filetrans.Stopped()
                        result = await filetrans.run(draft, key, report, save_checkpoint, lambda: self._check(draft))
                    except filetrans.Stopped:
                        phase = draft.remote["phase"]
                        submitted = phase in ("submitted", "uncertain") and initial_phase == "ready"
                        risk = (
                            filetrans.UNKNOWN if phase == "uncertain"
                            else filetrans.PAUSED if phase == "submitted"
                            else ""
                        )
                        await self._record_ledger(
                            draft, kind=kind, initial_done=initial_done, requests_planned=planned_reqs,
                            requests_sent=1 if submitted else 0, range_ms=[0, draft.duration_ms],
                            estimate_cny=planned_est if submitted else [0.0, 0.0],
                            status="uncertain" if phase == "uncertain" else "stopped", risk=risk,
                        )
                        return "stopped", {"phase": phase}
                    sent = 1 if initial_phase == "ready" else 0
                    draft.results.append(result)
                    await anyio.to_thread.run_sync(draft.checkpoint, self._check(draft))
            else:
                done = initial_done
                while done < count:
                    if batch and batch.parallelism > 1:
                        await batch.admit_clip(draft)
                    if draft.stopping:
                        await self._record_ledger(
                            draft, kind=kind, initial_done=initial_done, requests_planned=planned_reqs, requests_sent=sent,
                            range_ms=[range_start, times[done]],
                            estimate_cny=_estimate_for(draft.engine, (times[done] - range_start) / 1000),
                            status="stopped",
                        )
                        return "stopped", {"done": done, "total": count}
                    self._check(draft)
                    on_progress(f"正在转写第 {done + 1} 片", 100 * done / count, {"current": done, "total": count})
                    wav = await anyio.to_thread.run_sync(draft.recording.clip, done)
                    if batch and batch.parallelism > 1:
                        await batch.admit_clip(draft)
                    if draft.stopping:
                        continue
                    self._check(draft)
                    sent += 1
                    if draft.engine == ENGINE_QWEN4:
                        result = await qwen.recognize(
                            wav, draft.workspace, key, draft.mode, done + 1,
                            times[done], times[done + 1] - times[done],
                            model=draft.model,
                            hotwords=draft.hotwords or None,
                            context_text=(_clip_context(draft.results) or None) if draft.clip_options["carry_context"] else None,
                            acoustic_scene=draft.clip_options["acoustic_scene"],
                        )
                    elif draft.hotwords:
                        result = await qwen.recognize(
                            wav, draft.workspace, key, draft.mode, done + 1,
                            times[done], times[done + 1] - times[done], hotwords=draft.hotwords,
                        )
                    else:
                        result = await qwen.recognize(
                            wav, draft.workspace, key, draft.mode, done + 1,
                            times[done], times[done + 1] - times[done],
                        )
                    draft.results.append(result)
                    await anyio.to_thread.run_sync(draft.checkpoint, self._check(draft))
                    done += 1

            draft.saving = True
            on_progress("正在保存访谈稿并同步", 99, {"stopping": True, "current": count, "total": count})
            if batch is not None:
                accounting = dict(planned=planned_reqs, sent=sent, range_ms=[range_start, range_end],
                                  estimate=planned_est, usage=_sum_usage(draft.results[initial_done:]))
                saved = await anyio.to_thread.run_sync(self._save, draft, batch, item, accounting)
                return "done", saved
            saved = await anyio.to_thread.run_sync(self._save, draft)
            await self._record_ledger(
                draft, kind=kind, initial_done=initial_done, requests_planned=planned_reqs, requests_sent=sent,
                range_ms=[range_start, range_end], estimate_cny=planned_est, status="done",
            )
            return "done", saved
        except Exception as exc:
            if item is not None and item.receipt:
                raise  # Receipt reconciliation owns the only accounting entry.
            msg = str(exc) if isinstance(exc, InputProblem) else explain(exc, "save")
            phase = draft.remote["phase"] if draft.engine == ENGINE_FILETRANS else ""
            if batch and _is_account_stop_error(msg):
                # Stop admission before recording the error (which yields).
                batch.stop()
            if draft.engine == ENGINE_FILETRANS:
                sent_actual = 1 if (initial_phase == "ready" and phase in ("submitted", "uncertain", "failed")) else 0
                risk = (
                    filetrans.UNKNOWN if phase == "uncertain"
                    else filetrans.FAILED if phase == "failed"
                    else "" if _is_account_stop_error(msg)
                    else "整段查询中断，请继续查询原任务而非重新上传。" if phase == "submitted"
                    else ""
                )
            else:
                sent_actual = max(0, sent - 1) if isinstance(exc, qwen.Rejected) else sent
                risk = "" if (_is_account_stop_error(msg) or isinstance(exc, qwen.Rejected) or sent_actual == 0) else "部分分片请求未返回完整答复，已发出的片段可能已计费。"
            await self._record_ledger(
                draft, kind=kind, initial_done=initial_done, requests_planned=planned_reqs, requests_sent=sent_actual,
                range_ms=[range_start, range_end], estimate_cny=planned_est if sent_actual else [0.0, 0.0],
                status="uncertain" if phase == "uncertain" else "error", risk=risk,
            )
            raise

    async def _run(self, tid: str, draft: Draft, key: str) -> None:
        count = draft.total
        try:
            root = self._check(draft)
            if _prior(root, draft.job)[1] != draft.previous:
                raise InputProblem("这份录音的进度已改变。请重新核对当前状态。")
            if not draft.previous:
                await anyio.to_thread.run_sync(draft.checkpoint, root)
            await anyio.to_thread.run_sync(self._bind_draft_audio, root, draft)

            def on_progress(label, pct, extra):
                kwargs = {}
                if label is not None:
                    kwargs["stage_label"] = label
                if pct is not None:
                    kwargs["percent"] = max(0, min(99, pct))
                if "current" in extra:
                    kwargs["current"] = extra.pop("current")
                if "total" in extra:
                    kwargs["total"] = extra.pop("total")
                if extra:
                    kwargs["meta_update"] = extra
                if kwargs:
                    self.tracker.update_task(tid, **kwargs)

            outcome, info = await self._execute_draft(draft, key, kind="single", on_progress=on_progress)
            if outcome == "stopped":
                if draft.engine == ENGINE_FILETRANS:
                    phase = info["phase"]
                    if phase == "ready":
                        self.tracker.finish_task(
                            tid, summary="已停止上传", stopped=True,
                            detail="本机已中止上传，未向千问提交整段任务。可重新选择原录音再试。",
                            meta_update={"remote_phase": phase},
                        )
                    elif phase == "submitted":
                        self.tracker.finish_task(
                            tid, summary="已暂停本机查询", stopped=True,
                            detail=filetrans.PAUSED,
                            meta_update={"remote_phase": phase},
                        )
                    else:
                        self.tracker.fail_task(tid, filetrans.UNKNOWN)
                else:
                    done = info["done"]
                    self.tracker.update_task(tid, current=done, total=count, percent=100 * done / count)
                    self.tracker.finish_task(
                        tid, summary="转写已停止", stopped=True,
                        detail=f"已保存 {done}/{count} 片进度，可重新选取原录音继续。",
                    )
                return

            path, searchable = info["path"], info["searchable"]
            usage = [r["usage"] for r in draft.results]
            tokens = sum(u["total_tokens"] for u in usage) if all("total_tokens" in u for u in usage) else None
            billed_sec = sum(u["duration"] for u in usage) if all("duration" in u for u in usage) else None
            if draft.engine == ENGINE_FILETRANS:
                turns = [t for r in draft.results for t in r["turns"]]
                unlocated = sum(t.get("timing") == "unlocated" for t in turns)
                detail = [f"整段共 {len(turns)} 句，原始转录稿待校对"]
                if unlocated:
                    detail.append(f"{unlocated} 句缺少可靠时间码，请回听核对")
            else:
                coarse = sum(any(t["timing"] == "clip" for t in r["turns"]) for r in draft.results)
                empty = sum(not r["turns"] for r in draft.results)
                detail = [f"共 {count} 片，原始转录稿待校对"]
                if coarse:
                    detail.append(f"{coarse} 片只能定位到片头")
                if empty:
                    detail.append(f"{empty} 片未识别到文字")
            if draft.hotwords:
                detail.append(f"使用 {len(draft.hotwords)} 个项目热词")
            if draft.engine == ENGINE_QWEN4 and billed_sec is not None:
                detail.append(f"成功请求回报 {billed_sec} 秒")
            elif tokens is not None:
                detail.append(f"成功请求回报 {tokens} Token")
            meta = dict(info, engine=draft.engine)
            summary = "转写完成，可回听"
            if not searchable:
                summary = "已保存访谈稿，检索同步待检查"
                meta["issues"] = [{"file": path, "reason": "访谈稿已保存。请在资料库重新同步后再检索。"}]
            if not info["audio_bound"]:
                summary = "已保存访谈稿，录音待关联"
                meta.setdefault("issues", []).append({"file": path, "reason": _AUDIO_WARNING})
            self.tracker.finish_task(
                tid,
                summary=summary,
                detail=" · ".join(detail),
                meta_update=meta,
            )
        except Exception as exc:
            message = str(exc) if isinstance(exc, InputProblem) else explain(exc, "save")
            if draft.engine == ENGINE_FILETRANS:
                phase = draft.remote["phase"]
                prefix = (
                    "整段结果已取回但保存未完成。" if draft.results
                    else "已保留云端任务进度。" if phase == "submitted"
                    else ""
                )
                self.tracker.update_task(tid, meta_update={"remote_phase": phase})
                self.tracker.fail_task(tid, f"{prefix}{message}")
            else:
                self.tracker.fail_task(tid, f"已保存 {len(draft.results)}/{count} 片进度。{message}")
        finally:
            draft.close_audio()
            self.running.pop(tid, None)

    async def _run_batch(self, tid: str, batch: BatchDraft, key: str) -> None:
        total = len(batch.items)
        missing_audio = []
        try:
            root = self._check_root(batch.project, batch.root_id, batch.folder)
            await anyio.to_thread.run_sync(batch.save_manifest, root)
            runnable = [i for i in batch.items if i.runnable]
            batch.capacity = Capacity(self.engine, batch.parallelism)
            progress = {}
            pending = deque(enumerate(runnable, 1))
            active = set()

            async def process(pos, item):
                if batch.stopping:
                    item.status = "paused"
                    return
                if item.receipt:
                    try:
                        if not await anyio.to_thread.run_sync(self._complete_batch_file, batch, item):
                            missing_audio.append(item.path)
                        item.status, item.error = "done", ""
                    except Exception as exc:
                        item.status = "failed"
                        item.error = (
                            str(exc) if isinstance(exc, InputProblem) else "成稿待核对，请重试本机同步。"
                        )
                    await anyio.to_thread.run_sync(batch.save_manifest, root)
                    return
                draft = item.draft
                if draft is None:
                    return
                batch.active[pos] = draft

                def on_progress(label, pct, extra):
                    progress[pos] = max(progress.get(pos, 0), pct or 0)
                    done = sum(i.status == "done" for i in batch.items)
                    stage = f"第 {pos}/{len(runnable)} 份 · {item.name}" + (f" · {label}" if label else "")
                    reason = batch.capacity.reason
                    if reason:
                        stage += f" · {reason}，暂按单份处理"
                    self.tracker.update_task(
                        tid,
                        current=done,
                        total=total,
                        percent=min(99, sum(progress.values()) / max(len(runnable), 1)),
                        stage_label=stage,
                        meta_update={
                            "active_files": len(batch.active),
                            "done_count": done,
                            "parallelism": batch.parallelism,
                            "slow_reason": reason,
                        },
                    )

                try:
                    if not draft.previous:
                        await anyio.to_thread.run_sync(draft.checkpoint, root)
                    await anyio.to_thread.run_sync(self._bind_draft_audio, root, draft)
                    if batch.stopping:
                        item.status = "paused"
                        return
                    on_progress("准备发送", 0, {})
                    outcome, info = await self._execute_draft(
                        draft, key, kind="batch", on_progress=on_progress, batch=batch, item=item
                    )
                    if outcome == "stopped":
                        phase = info.get("phase", "")
                        item.remote_phase = phase
                        item.status = "uncertain" if phase == "uncertain" else "paused"
                        if phase == "uncertain":
                            item.error = filetrans.UNKNOWN
                        batch.stop()
                    else:
                        item.status, item.path, item.error = "done", info["path"], ""
                        progress[pos] = 100
                        if not info["audio_bound"]:
                            missing_audio.append(item.path)
                except Exception as exc:
                    msg = str(exc) if isinstance(exc, InputProblem) else explain(exc, "save")
                    phase = draft.remote["phase"] if draft.engine == ENGINE_FILETRANS else ""
                    item.remote_phase = phase
                    item.status = "uncertain" if phase == "uncertain" else "failed"
                    item.error = msg
                    if _is_account_stop_error(msg):
                        batch.stop()
                    elif batch.parallelism > 1:
                        batch.capacity.reduce("有转写请求未完成")
                finally:
                    draft.close_audio()
                    item.draft = None
                    batch.active.pop(pos, None)
                    await anyio.to_thread.run_sync(batch.save_manifest, root)

            try:
                while active or (pending and not batch.stopping):
                    while pending and not batch.stopping and len(active) < batch.capacity.current():
                        active.add(asyncio.create_task(process(*pending.popleft())))
                    if active:
                        finished, active = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                        errors = [t.exception() for t in finished if t.exception() is not None]
                        if errors:
                            raise errors[0]
            finally:
                if active:
                    batch.stop()
                    await asyncio.gather(*active, return_exceptions=True)

            if batch.stopping:
                for item in batch.items:
                    if item.status == "pending":
                        item.status = "paused"
                await anyio.to_thread.run_sync(batch.save_manifest, root)

            done_cnt = sum(1 for i in batch.items if i.status == "done")
            fail_cnt = sum(1 for i in batch.items if i.status in ("failed", "uncertain"))
            paused_cnt = sum(1 for i in batch.items if i.status == "paused")
            skip_cnt = sum(1 for i in batch.items if i.status == "skipped")
            duplicates = sum(i.status == "duplicate" for i in batch.items)
            issues = [
                {"file": i.name, "reason": i.error or "已暂停，可继续转写"}
                for i in batch.items if i.status in ("failed", "uncertain", "skipped")
            ]
            issues.extend({"file": path, "reason": _AUDIO_WARNING} for path in missing_audio)
            last_done = next((i.path for i in reversed(batch.items) if i.status == "done" and i.path), "")
            detail_parts = [f"已完成 {done_cnt}/{total} 份"]
            if missing_audio:
                detail_parts.append(f"录音待关联 {len(missing_audio)} 份")
            if fail_cnt:
                detail_parts.append(f"失败/待核对 {fail_cnt} 份")
            if paused_cnt:
                detail_parts.append(f"未开始 {paused_cnt} 份")
            if duplicates:
                detail_parts.append(f"同批重复已跳过 {duplicates} 份")
            if skip_cnt:
                detail_parts.append(f"跳过 {skip_cnt} 份")
            meta = {
                "batch": True,
                "batch_id": batch.batch_id,
                "done_count": done_cnt,
                "failed_count": fail_cnt,
                "paused_count": paused_cnt,
                "skipped_count": skip_cnt,
                "batch_duplicate_count": duplicates,
                "active_files": 0,
                "parallelism": batch.parallelism,
                "last_path": last_done,
            }
            if issues:
                meta["issues"] = issues

            if fail_cnt == 0 and paused_cnt == 0 and skip_cnt == 0:
                _batch_path(root, batch.batch_id).unlink(missing_ok=True)
                self.tracker.finish_task(
                    tid,
                    summary=(f"批量转写完成，{len(missing_audio)} 份录音待关联" if missing_audio
                             else f"批量转写完成，共 {done_cnt} 份"),
                    detail=" · ".join(detail_parts),
                    meta_update={**meta, "path": last_done},
                )
            elif batch.stopping and fail_cnt == 0:
                self.tracker.finish_task(
                    tid,
                    summary="批量转写已暂停",
                    stopped=True,
                    detail=" · ".join(detail_parts) + "，可在「录音转写」继续未完成项。",
                    meta_update=meta,
                )
            else:
                self.tracker.finish_task(
                    tid,
                    summary="批量转写部分完成，请检查未完成项",
                    detail=" · ".join(detail_parts),
                    meta_update=meta,
                )
        except Exception as exc:
            message = str(exc) if isinstance(exc, InputProblem) else explain(exc, "save")
            self.tracker.fail_task(tid, f"批量转写中断。{message}")
        finally:
            batch.close_audio()
            self.running_batches.pop(tid, None)

    def busy(self, project: str) -> bool:
        return (
            any(d.project == project for d in self.running.values())
            or any(b.project == project for b in self.running_batches.values())
            or any(q.project == project for q in self.queue)
        )

    def clear(self) -> None:
        for token in list(self.previews):
            self._drop(token)
        for token in list(self.segment_previews):
            self._drop_segment(token)
        for token in list(self.batch_previews):
            self._drop_batch(token)
        self.crosscheck_previews.clear()
        self.crosscheck_sessions.clear()
        self.assist_previews.clear()

    def switch(self, engine) -> None:
        self.audio_epoch = secrets.token_hex(16)
        self._audio_orders.clear()
        self._cancel_all_queued("已切换知识库，未开始的排队任务已取消。")
        self.clear()
        self.engine = engine
        self._load_stored_credentials()

    async def close(self) -> None:
        self._cancel_all_queued("后台正在关闭，未开始的排队任务已取消。")
        self.clear()
        for draft in self.running.values():
            draft.stopping = True
            draft.stop_event.set()
        for batch in self.running_batches.values():
            batch.stop()
        if self.workers:
            await asyncio.gather(*self.workers, return_exceptions=True)
