"""Local audio previews, one-use authorizations and resumable transcription."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time

import anyio
from starlette.responses import JSONResponse

from paper_rag.feedback import InputProblem, explain
from paper_rag.materials import validate_kind
from paper_rag.platform_utils import check_unlinked, write_recognition
from paper_rag.review_text import parse_transcript_json

from . import audio, filetrans, qwen

EXPIRED = "录音预览已过期或项目已变动。请重新选择录音，核对范围。"
CACHE = ".paper-rag-transcription"
TTL = 15 * 60
ENGINE_FLASH = "flash"
ENGINE_FILETRANS = "filetrans"
_HEX64 = re.compile(r"[a-f0-9]{64}")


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
) -> str:
    values = [project, audio_sha256, boundaries, mode, folder, model, workspace, speaker_count]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _model_for(engine: str) -> str:
    return filetrans.MODEL if engine == ENGINE_FILETRANS else qwen.MODEL


def _endpoint_for(engine: str, workspace: str) -> str:
    return filetrans.endpoint(workspace) if engine == ENGINE_FILETRANS else qwen.endpoint(workspace)


def _parse_engine(value: object) -> str:
    engine = str(value or ENGINE_FLASH).strip().lower()
    if engine not in (ENGINE_FLASH, ENGINE_FILETRANS):
        raise InputProblem("请选择分片转写或整段转写。")
    return engine


def _parse_mode(engine: str, value: object) -> str:
    mode = str(value or "").strip()
    allowed = ("dialect", "speakers", "both") if engine == ENGINE_FILETRANS else ("dialect", "speakers")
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
            engine = str(source.get("engine") or (ENGINE_FILETRANS if model == filetrans.MODEL else ENGINE_FLASH))
            matches.append({
                "path": rel.as_posix(),
                "name": path.name,
                "model": model,
                "engine": engine,
                "mode": str(source.get("mode") or ""),
            })
    return matches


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
    audio_sha256: str = ""
    duration_ms: int = 0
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

    def times(self) -> list[int]:
        if self.recording is not None:
            return [round(1000 * pos / audio.RATE) for pos in self.recording.boundaries]
        return [0, self.duration_ms]

    def close_audio(self) -> None:
        if self.recording is not None:
            self.recording.pcm.close()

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
                needs_key=not self.results and phase in ("ready", "submitted"),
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
            model=self.model,
            endpoint=_endpoint_for(self.engine, self.workspace),
            workspace=self.workspace,
            total=self.total,
            done=done,
            start_ms=start,
            duration_ms=times[-1],
            estimate=qwen.estimate((times[-1] - start) / 1000),
            can_start=True,
            needs_key=done < self.total,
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
            folder=self.folder,
            audio_sha256=self.audio_sha256,
            duration_ms=self.duration_ms,
            total=self.total,
            results=self.results,
        )
        if self.engine == ENGINE_FILETRANS:
            data["remote"] = dict(self.remote)
        write_recognition(path, json.dumps(data, ensure_ascii=False, separators=(",", ":")))

    def transcript(self) -> bytes:
        turns = [turn for entry in self.results for turn in entry["turns"]]
        if not turns:
            raise InputProblem("所有片段都未识别到文字。请检查音量与音轨，可在「录音转写」中放弃进度后重试。")
        source = {
            "model": self.model,
            "engine": self.engine,
            "mode": self.mode,
            "audio_sha256": self.audio_sha256,
            "clips": [{k: v for k, v in entry.items() if k != "turns"} for entry in self.results],
        }
        if self.speaker_count:
            source["speaker_count"] = self.speaker_count
        payload = dict(time_unit="ms", sentences=turns, source=source)
        content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        parse_transcript_json(content)
        return content.encode("utf-8")


class Transcriptions:
    def __init__(self, engine, tracker, sanitize_folder, safe_name, create_unique):
        self.engine, self.tracker = engine, tracker
        self.sanitize_folder, self.safe_name, self.create_unique = sanitize_folder, safe_name, create_unique
        self.previews: dict[str, Draft] = {}
        self.running: dict[str, Draft] = {}
        self.workers = set()
        self.preparing = False
        self.session_workspace = self.session_key = ""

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

    def _key(self, workspace: str) -> str:
        if self.session_workspace:
            return self.session_key if workspace == self.session_workspace else ""
        env_space = os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip()
        return os.environ.get("DASHSCOPE_API_KEY", "").strip() if env_space in ("", workspace) else ""

    def _settings(self) -> dict:
        space = self.session_workspace or os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip()
        if space.lower().startswith("sk-"):
            space = ""
        return dict(workspace=space, session=bool(self.session_workspace), key_configured=bool(self._key(space)))

    def _configure(self, data: dict) -> dict:
        if data.get("clear") is True:
            self.session_workspace = self.session_key = ""
        else:
            space = str(data.get("workspace", "")).strip()
            qwen.endpoint(space)
            key = data.get("key")
            if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,512}", key.strip()):
                raise InputProblem("请填写北京地域的千问 API Key。", "key")
            self.session_workspace, self.session_key = space, key.strip()
        # A saved preview must not silently start against another account.
        self.clear()
        return self._settings()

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
                engine = str(data.get("engine") or (ENGINE_FILETRANS if model == filetrans.MODEL else ENGINE_FLASH))
                remote = _normalize_remote(data.get("remote")) if engine == ENGINE_FILETRANS else None
                done = len(data["results"])
                pending.append(dict(
                    job=f.stem,
                    name=data["name"],
                    engine=engine,
                    model=model,
                    workspace=str(data.get("workspace") or ""),
                    mode=data["mode"],
                    speaker_count=data.get("speaker_count"),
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
        return dict(pending=pending, **self._settings())

    def _drop(self, token: str) -> None:
        draft = self.previews.pop(token, None)
        if draft:
            draft.close_audio()

    def _prepare(self, form, recording: audio.Recording, engine: str) -> Draft:
        project = str(form.get("project", ""))
        root = self._root(project)
        mode = _parse_mode(engine, form.get("mode", ""))
        speaker_count = _parse_speaker_count(engine, mode, form.get("speaker_count", ""))
        folder = self.sanitize_folder(str(form.get("folder", "")))
        if not folder:
            raise InputProblem("请为访谈稿选择子库。")
        validate_kind("interview", folder + "/稿.json")
        workspace = str(form.get("workspace", "")).strip()
        _endpoint_for(engine, workspace)
        title = Path(str(form["recording"].filename).replace("\\", "/")).stem
        name = self.safe_name((title.lstrip(". ")[:54].strip() or "访谈") + " · 转录稿.json")
        model = _model_for(engine)
        job = _identity(project, recording.sha256, recording.boundaries, mode, folder, model, workspace, speaker_count)
        resume = str(form.get("resume", "")).strip()
        # Preserve backward compatibility with Phase 1 Flash pending files.
        if engine == ENGINE_FLASH:
            legacy = _legacy_identity(recording.sha256, recording.boundaries, mode, folder)
            if resume == legacy or (not resume and not _snapshot(root, job).exists() and _snapshot(root, legacy).exists()):
                job = legacy
        if resume and resume != job:
            raise InputProblem("录音、转写模式、业务空间、参数或保存位置和上次不同。请重新核对原录音与选项。")
        prior, fingerprint, saved = _prior(root, job)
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
            remote=remote,
        )
        self._check(draft)
        if len(prior) > draft.total:
            raise InputProblem(EXPIRED)
        return draft

    def _prepare_direct_resume(self, project: str, job: str) -> Draft:
        root = self._root(project)
        saved, fingerprint = _load_pending(root, job)
        if saved is None:
            raise InputProblem("未找到这份待续的转写进度，可能已完成或已放弃。")
        model = str(saved.get("model") or qwen.MODEL)
        engine = _parse_engine(saved.get("engine") or (ENGINE_FILETRANS if model == filetrans.MODEL else ENGINE_FLASH))
        if engine != ENGINE_FILETRANS:
            raise InputProblem("分片转写续转需要重新选择原录音以核对内容。")
        remote = _normalize_remote(saved.get("remote"))
        results = saved["results"]
        if not results and remote["phase"] not in ("submitted", "uncertain", "failed"):
            raise InputProblem("这份整段转写尚未提交到云端，请重新选择原录音再开始。")
        mode = _parse_mode(engine, saved.get("mode", ""))
        speaker_count = _parse_speaker_count(engine, mode, saved.get("speaker_count"))
        folder = self.sanitize_folder(str(saved.get("folder", "")))
        if not folder:
            raise InputProblem("上次进度中的保存位置不可用。")
        validate_kind("interview", folder + "/稿.json")
        workspace = str(saved.get("workspace", "")).strip()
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
            async with request.form(max_files=1, max_fields=12) as form:
                item = form.get("recording")
                if not getattr(item, "filename", None):
                    raise InputProblem("请先选择一份录音。")
                engine = _parse_engine(form.get("engine") or hint_engine)
                if engine == ENGINE_FLASH and length > audio.MAX_BYTES + 65536:
                    raise InputProblem("录音超过 512 MB。请先在本机分段或压缩后再选择。")
                project = str(form.get("project", ""))
                root = self._root(project)
                _endpoint_for(engine, str(form.get("workspace", "")).strip())
                suffix = Path(item.filename).suffix.lower()
                recording = await anyio.to_thread.run_sync(
                    audio.prepare, item.file, suffix, engine == ENGINE_FILETRANS
                )
                draft = await anyio.to_thread.run_sync(self._prepare, form, recording, engine)
            result = await self._register_preview(draft, root)
            recording = None
            return result
        finally:
            if recording:
                recording.pcm.close()
            self.preparing = False

    async def _resume_preview(self, project: str, job: str) -> dict:
        if len(self.previews) >= 3:
            raise InputProblem("已有较多未关闭的转写预览。请先关闭其他预览，稍后再试。")
        draft = await anyio.to_thread.run_sync(self._prepare_direct_resume, project, job)
        root = self._root(project)
        return await self._register_preview(draft, root)

    async def handle(self, request, library: str):
        if (request.headers.get("x-paperrag-library") != library or
                (request.client and request.client.host not in ("testclient", "127.0.0.1", "::1"))):
            raise InputProblem("请从本机工作台重新打开录音转写。")
        action = request.path_params["action"]
        if action == "preview":
            result = await self._preview(request)
        else:
            data = await request.json()
            project = str(data.get("project", ""))
            token = str(data.get("token", ""))
            result = {"ok": True}
            if action == "settings":
                result = self._settings()
            elif action == "configure":
                result = self._configure(data)
            elif action == "list":
                result = await anyio.to_thread.run_sync(self._list, project)
                result["active"] = [
                    {"task_id": tid, "job": d.job, "engine": d.engine}
                    for tid, d in self.running.items()
                    if d.project == project
                ]
            elif action == "resume-preview":
                result = await self._resume_preview(project, str(data.get("job", "")))
            elif action == "cancel-preview":
                self._drop(token)
            elif action == "start":
                result = self._start(project, token, data)
            elif action == "stop":
                tid = str(data.get("task_id", ""))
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
                if any(d.project == project and d.job == job for d in self.running.values()):
                    raise InputProblem("请先停止当前转写任务后再放弃进度。")
                _snapshot(self._root(project), job).unlink(missing_ok=True)
            else:
                raise InputProblem("请重新核对录音和发送范围。")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    def _start(self, project: str, token: str, data: dict) -> dict:
        draft = self.previews.get(token)
        if not draft or draft.expires <= time.monotonic() or draft.project != project:
            raise InputProblem(EXPIRED)
        if data.get("confirmed") is not True:
            raise InputProblem("请先确认本次录音范围、接收方和费用。")
        if self.running:
            raise InputProblem("已有转写进行中。请等它完成或停止后再开始。")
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
        needs_key = (
            (not draft.results and draft.remote["phase"] in ("ready", "submitted"))
            if draft.engine == ENGINE_FILETRANS
            else len(draft.results) < draft.total
        )
        if needs_key and not re.fullmatch(r"[!-~]{1,512}", key):
            raise InputProblem("请填写北京地域的千问 API Key。", "key")
        if not draft.previous:
            draft.checkpoint(root)
        self.previews.pop(token)
        for other, pending in list(self.previews.items()):
            if pending.project == project and pending.job == draft.job:
                self._drop(other)
        title_prefix = "整段转写 · " if draft.engine == ENGINE_FILETRANS else "录音转写 · "
        tid = self.tracker.start_task(
            "transcription",
            title_prefix + draft.filename[:-5],
            steps=[],
            meta={
                "project": project,
                "job": draft.job,
                "engine": draft.engine,
                "remote_phase": draft.remote["phase"] if draft.engine == ENGINE_FILETRANS else "",
            },
        ).task_id
        self.running[tid] = draft
        task = asyncio.create_task(self._run(tid, draft, key))
        self.workers.add(task)
        task.add_done_callback(self.workers.discard)
        return {"task_id": tid, "job": draft.job, "engine": draft.engine}

    def _save(self, draft: Draft) -> tuple[str, bool, str]:
        with self.engine._primary_sync_lock:
            root = self._check(draft)
            content = draft.transcript()
            folder = check_unlinked(root / draft.folder, root)
            folder.mkdir(parents=True, exist_ok=True)
            dest, handle = self.create_unique(check_unlinked(folder, root), draft.filename)
            path = dest.relative_to(root).as_posix()
            try:
                with handle:
                    handle.write(content)
                self.engine.studio_store.set_material_kind(draft.project, path, "interview")
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            try:
                _snapshot(root, draft.job).unlink(missing_ok=True)
                stats = self.engine.sync_primary(project=draft.project)
                searchable = draft.project + "/" + path in stats.searchable
            except Exception:
                searchable = False
            return path, searchable, hashlib.sha256(content).hexdigest()

    async def _run_filetrans(self, tid: str, draft: Draft, key: str) -> bool:
        if draft.results:
            return True

        def report(label: str, percent: int | None = None) -> None:
            kwargs = {"stage_label": label, "meta_update": {"remote_phase": draft.remote["phase"]}}
            if percent is not None:
                kwargs["percent"] = max(0, min(98, percent))
            self.tracker.update_task(tid, **kwargs)

        async def save_checkpoint() -> None:
            root = self._check(draft)
            await anyio.to_thread.run_sync(draft.checkpoint, root)
            self.tracker.update_task(tid, meta_update={"remote_phase": draft.remote["phase"]})

        def ensure_current() -> None:
            self._check(draft)

        try:
            result = await filetrans.run(draft, key, report, save_checkpoint, ensure_current)
        except filetrans.Stopped:
            phase = draft.remote["phase"]
            if phase == "ready":
                self.tracker.finish_task(
                    tid,
                    summary="已停止上传",
                    stopped=True,
                    detail="本机已中止上传，未向千问提交整段任务。可重新选择原录音再试。",
                    meta_update={"remote_phase": phase},
                )
            elif phase == "submitted":
                self.tracker.finish_task(
                    tid,
                    summary="已暂停本机查询",
                    stopped=True,
                    detail=filetrans.PAUSED,
                    meta_update={"remote_phase": phase},
                )
            else:
                self.tracker.fail_task(tid, filetrans.UNKNOWN)
            return False

        draft.results.append(result)
        await anyio.to_thread.run_sync(draft.checkpoint, self._check(draft))
        return True

    async def _run(self, tid: str, draft: Draft, key: str) -> None:
        count, times = draft.total, draft.times()
        done = len(draft.results)
        try:
            if draft.engine == ENGINE_FILETRANS:
                completed = await self._run_filetrans(tid, draft, key)
                if not completed:
                    return
                done = len(draft.results)
            else:
                while done < count:
                    if draft.stopping:
                        self.tracker.update_task(tid, current=done, total=count, percent=100 * done / count)
                        self.tracker.finish_task(
                            tid,
                            summary="转写已停止",
                            stopped=True,
                            detail=f"已保存 {done}/{count} 片进度，可重新选取原录音继续。",
                        )
                        return
                    self._check(draft)
                    self.tracker.update_task(
                        tid,
                        stage_label=f"正在转写第 {done + 1} 片",
                        current=done,
                        total=count,
                        percent=100 * done / count,
                    )
                    wav = await anyio.to_thread.run_sync(draft.recording.clip, done)
                    if draft.stopping:
                        continue
                    self._check(draft)
                    result = await qwen.recognize(
                        wav, draft.workspace, key, draft.mode, done + 1,
                        times[done], times[done + 1] - times[done],
                    )
                    draft.results.append(result)
                    await anyio.to_thread.run_sync(draft.checkpoint, self._check(draft))
                    done += 1

            draft.saving = True
            self.tracker.update_task(
                tid, current=count, total=count, percent=99,
                stage_label="正在保存访谈稿并同步", meta_update={"stopping": True},
            )
            path, searchable, digest = await anyio.to_thread.run_sync(self._save, draft)
            usage = [r["usage"] for r in draft.results]
            tokens = sum(u["total_tokens"] for u in usage) if all("total_tokens" in u for u in usage) else None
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
            if tokens is not None:
                detail.append(f"成功请求回报 {tokens} Token")
            meta = dict(path=path, searchable=searchable, digest=digest, engine=draft.engine)
            if not searchable:
                meta["issues"] = [{"file": path, "reason": "访谈稿已保存。请在资料库重新同步后再检索。"}]
            self.tracker.finish_task(
                tid,
                summary="转写完成，可回听" if searchable else "已保存访谈稿，检索同步待检查",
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
                self.tracker.fail_task(tid, f"已保存 {done}/{count} 片进度。{message}")
        finally:
            draft.close_audio()
            self.running.pop(tid, None)

    def busy(self, project: str) -> bool:
        return any(d.project == project for d in self.running.values())

    def clear(self) -> None:
        for token in list(self.previews):
            self._drop(token)

    def switch(self, engine) -> None:
        self.clear()
        self.session_workspace = self.session_key = ""
        self.engine = engine

    async def close(self) -> None:
        self.clear()
        for draft in self.running.values():
            draft.stopping = True
            draft.stop_event.set()
        if self.workers:
            await asyncio.gather(*self.workers, return_exceptions=True)
