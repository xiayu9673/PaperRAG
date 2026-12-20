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

from . import audio, qwen

EXPIRED = "录音预览已过期或项目已变动。请重新选择录音，核对范围。"
CACHE = ".paper-rag-transcription"
TTL = 15 * 60


def _stamp(path):
    st = path.stat()
    return str(path), st.st_dev, st.st_ino


def _identity(recording: audio.Recording, mode: str, folder: str) -> str:
    values = [recording.sha256, recording.boundaries, mode, folder, qwen.MODEL]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _snapshot(root: Path, job: str):
    if not re.fullmatch(r"[a-f0-9]{64}", job):
        raise InputProblem(EXPIRED)
    return check_unlinked(root / CACHE / (job + ".pending"), root)


def _prior(root, job):
    path = _snapshot(root, job)
    if not path.exists():
        return [], ""
    raw = path.read_bytes()
    saved = json.loads(raw)
    if saved.get("id") != job or not isinstance(saved.get("results"), list):
        raise InputProblem("上次转写的进度不完整。请先检查本机文件。")
    return saved["results"], hashlib.sha256(raw).hexdigest()


@dataclass
class Draft:
    recording: audio.Recording
    project: str
    folder: str
    filename: str
    mode: str
    workspace: str
    root_id: tuple
    job: str
    previous: str
    results: list
    expires: float = field(default_factory=lambda: time.monotonic() + TTL)
    stopping: bool = False
    saving: bool = False

    @property
    def total(self):
        return len(self.recording.boundaries) - 1

    def times(self):
        return [round(1000 * pos / audio.RATE) for pos in self.recording.boundaries]

    def preview(self, token):
        times = self.times()
        start = times[len(self.results)]
        return dict(token=token, name=self.filename, project=self.project, folder=self.folder,
                    mode=self.mode, model=qwen.MODEL, endpoint=qwen.endpoint(self.workspace),
                    total=self.total, done=len(self.results), start_ms=start, duration_ms=times[-1],
                    estimate=qwen.estimate((times[-1] - start) / 1000))

    def checkpoint(self, root):
        path = _snapshot(root, self.job)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        data = dict(id=self.job, name=self.filename, mode=self.mode, folder=self.folder,
                    total=self.total, results=self.results)
        write_recognition(path, json.dumps(data, ensure_ascii=False, separators=(",", ":")))

    def transcript(self):
        turns = [turn for entry in self.results for turn in entry["turns"]]
        if not turns:
            raise InputProblem("所有片段都未识别到文字。请检查音量与音轨，可在「录音转写」中放弃进度后重试。")
        payload = dict(time_unit="ms", sentences=turns, source={
            "model": qwen.MODEL, "mode": self.mode, "audio_sha256": self.recording.sha256,
            "clips": [{k: v for k, v in entry.items() if k != "turns"} for entry in self.results],
        })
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

    def _root(self, project):
        self.engine.reload_config_if_changed()
        cfg = self.engine.config
        root = cfg.resolve_primary_projects().get(project)
        if not root or project in cfg.mounted_primary_projects:
            raise InputProblem("请选择可写的一手资料项目。外部挂载项目只供查阅。")
        return root

    def _check(self, draft):
        root = self._root(draft.project)
        if _stamp(root) != draft.root_id:
            raise InputProblem(EXPIRED)
        dest = check_unlinked(root / draft.folder, root)
        if dest.exists() and not dest.is_dir():
            raise InputProblem("保存位置不可用。请检查项目中的同名文件。")
        return root

    def _key(self, workspace):
        if self.session_workspace:
            return self.session_key if workspace == self.session_workspace else ""
        env_space = os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip()
        return os.environ.get("DASHSCOPE_API_KEY", "").strip() if env_space in ("", workspace) else ""

    def _settings(self):
        space = self.session_workspace or os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip()
        if space.lower().startswith("sk-"):
            space = ""
        return dict(workspace=space, session=bool(self.session_workspace), key_configured=bool(self._key(space)))

    def _configure(self, data):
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

    def _list(self, project):
        root = self._root(project)
        pending = []
        directory = check_unlinked(root / CACHE, root)
        for f in directory.glob("*.pending"):
            if not re.fullmatch("[a-f0-9]{64}", f.stem):
                continue
            try:
                data = json.loads(_snapshot(root, f.stem).read_bytes())
                if data["id"] != f.stem:
                    continue
                pending.append(dict(job=f.stem, name=data["name"], mode=data["mode"],
                                    folder=data["folder"], done=len(data["results"]), total=data["total"]))
            except (OSError, ValueError, TypeError, KeyError):
                continue
        return dict(pending=pending, **self._settings())

    def _drop(self, token):
        draft = self.previews.pop(token, None)
        if draft:
            draft.recording.pcm.close()

    def _prepare(self, form, recording):
        project = str(form.get("project", ""))
        root = self._root(project)
        mode = str(form.get("mode", ""))
        if mode not in ("dialect", "speakers"):
            raise InputProblem("请先选择转写方式。")
        folder = self.sanitize_folder(str(form.get("folder", "")))
        if not folder:
            raise InputProblem("请为访谈稿选择子库。")
        validate_kind("interview", folder + "/稿.json")
        workspace = str(form.get("workspace", "")).strip()
        qwen.endpoint(workspace)
        title = Path(str(form["recording"].filename).replace("\\", "/")).stem
        name = self.safe_name((title.lstrip(". ")[:54].strip() or "访谈") + " · 转录稿.json")
        job = _identity(recording, mode, folder)
        if form.get("resume") and form["resume"] != job:
            raise InputProblem("录音、方式或保存位置和上次不同。请重新选择同一份录音。")
        prior, fingerprint = _prior(root, job)
        draft = Draft(recording, project, folder, name, mode, workspace, _stamp(root),
                      job, fingerprint, prior)
        self._check(draft)
        if len(prior) > draft.total:
            raise InputProblem(EXPIRED)
        return draft

    async def _preview(self, request):
        if self.preparing or len(self.previews) >= 3:
            raise InputProblem("本机正在准备录音。请先关闭其他转写预览，稍后再试。")
        self.preparing = True
        recording = None
        try:
            length = int(request.headers.get("content-length", "0"))
            if length <= 0:
                raise InputProblem("无法确认本机录音的大小。请从工作台重新选择文件。")
            if length > audio.MAX_BYTES + 65536:
                raise InputProblem("录音超过 512 MB。请先在本机分段或压缩后再选择。")
            async with request.form(max_files=1, max_fields=8) as form:
                item = form.get("recording")
                if not getattr(item, "filename", None):
                    raise InputProblem("请先选择一份录音。")
                self._root(str(form.get("project", "")))
                qwen.endpoint(str(form.get("workspace", "")).strip())
                suffix = Path(item.filename).suffix.lower()
                recording = await anyio.to_thread.run_sync(audio.prepare, item.file, suffix)
                draft = await anyio.to_thread.run_sync(self._prepare, form, recording)
            token = secrets.token_urlsafe(32)
            result = draft.preview(token)
            result["key_configured"] = bool(self._key(draft.workspace))
            result["repeated"] = any(
                t["kind"] == "transcription" and t["meta"].get("path") and
                t["meta"].get("job") == draft.job and t["meta"].get("project") == draft.project
                for t in self.tracker.snapshot()["recent"])
            self.previews[token] = draft
            asyncio.get_running_loop().call_later(TTL, self._drop, token)
            recording = None
            return result
        finally:
            if recording:
                recording.pcm.close()
            self.preparing = False

    async def handle(self, request, library):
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
                result["active"] = [{"task_id": tid, "job": d.job} for tid, d in self.running.items()
                                    if d.project == project]
            elif action == "cancel-preview":
                self._drop(token)
            elif action == "start":
                result = self._start(project, token, data)
            elif action == "stop":
                tid = str(data.get("task_id", ""))
                draft = self.running.get(tid)
                if draft and draft.project == project and not draft.saving:
                    draft.stopping = True
                    self.tracker.update_task(tid, stage_label="等待当前片段返回，后续请求已停止",
                                             meta_update={"stopping": True})
            elif action == "discard" and data.get("confirmed") is True:
                job = str(data.get("job", ""))
                if any(d.project == project and d.job == job for d in self.running.values()):
                    raise InputProblem("请先停止转写，等当前片段返回后再放弃进度。")
                _snapshot(self._root(project), job).unlink(missing_ok=True)
            else:
                raise InputProblem("请重新核对录音和发送范围。")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    def _start(self, project, token, data):
        draft = self.previews.get(token)
        if not draft or draft.expires <= time.monotonic() or draft.project != project:
            raise InputProblem(EXPIRED)
        if data.get("confirmed") is not True:
            raise InputProblem("请先确认本次录音范围、接收方和费用。")
        if self.running:
            raise InputProblem("已有转写进行中。请等它完成或停止后再开始。")
        root = self._check(draft)
        if _prior(root, draft.job)[1] != draft.previous:
            raise InputProblem("这份录音的进度已改变。请重新选择录音，再核对剩余范围。")
        if not isinstance(data.get("key", ""), str):
            raise InputProblem("请重新填写千问 API Key。", "key")
        key = data.get("key", "").strip() or self._key(draft.workspace)
        if len(draft.results) < draft.total and not re.fullmatch(r"[!-~]{1,512}", key):
            raise InputProblem("请填写北京地域的千问 API Key。", "key")
        if not draft.previous:
            draft.checkpoint(root)
        self.previews.pop(token)
        for other, pending in list(self.previews.items()):
            if pending.project == project and pending.job == draft.job:
                self._drop(other)
        tid = self.tracker.start_task("transcription", "录音转写 · " + draft.filename[:-5],
                                      steps=[], meta={"project": project, "job": draft.job}).task_id
        self.running[tid] = draft
        task = asyncio.create_task(self._run(tid, draft, key))
        self.workers.add(task)
        task.add_done_callback(self.workers.discard)
        return {"task_id": tid, "job": draft.job}

    def _save(self, draft):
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

    async def _run(self, tid, draft, key):
        count, times = draft.total, draft.times()
        done = len(draft.results)
        try:
            while done < count:
                if draft.stopping:
                    self.tracker.update_task(tid, current=done, total=count, percent=100 * done / count)
                    self.tracker.finish_task(tid, summary="转写已停止", stopped=True,
                                             detail=f"已保存 {done}/{count} 片进度，可重新选取原录音继续。")
                    return
                self._check(draft)
                self.tracker.update_task(tid, stage_label=f"正在转写第 {done+1} 片",
                                         current=done, total=count, percent=100 * done / count)
                wav = await anyio.to_thread.run_sync(draft.recording.clip, done)
                if draft.stopping:
                    continue
                self._check(draft)
                result = await qwen.recognize(wav, draft.workspace, key, draft.mode, done + 1,
                                              times[done], times[done+1] - times[done])
                draft.results.append(result)
                await anyio.to_thread.run_sync(draft.checkpoint, self._check(draft))
                done += 1
            draft.saving = True
            self.tracker.update_task(tid, current=count, total=count, percent=99, stage_label="正在保存访谈稿并同步",
                                     meta_update={"stopping": True})
            path, searchable, digest = await anyio.to_thread.run_sync(self._save, draft)
            usage = [r["usage"] for r in draft.results]
            tokens = sum(u["total_tokens"] for u in usage) if all("total_tokens" in u for u in usage) else None
            coarse = sum(any(t["timing"] == "clip" for t in r["turns"]) for r in draft.results)
            empty = sum(not r["turns"] for r in draft.results)
            detail = [f"共 {count} 片，原始转录稿待校对"]
            if coarse:
                detail.append(f"{coarse} 片只能定位到片头")
            if empty:
                detail.append(f"{empty} 片未识别到文字")
            if tokens is not None:
                detail.append(f"成功请求回报 {tokens} Token")
            meta = dict(path=path, searchable=searchable, digest=digest)
            if not searchable:
                meta["issues"] = [{"file": path, "reason": "访谈稿已保存。请在资料库重新同步后再检索。"}]
            self.tracker.finish_task(tid, summary="转写完成，可回听" if searchable else "已保存访谈稿，检索同步待检查",
                                     detail=" · ".join(detail), meta_update=meta)
        except Exception as exc:
            message = str(exc) if isinstance(exc, InputProblem) else explain(exc, "save")
            self.tracker.fail_task(tid, f"已保存 {done}/{count} 片进度。{message}")
        finally:
            draft.recording.pcm.close()
            self.running.pop(tid, None)

    def busy(self, project):
        return any(d.project == project for d in self.running.values())

    def clear(self):
        for token in list(self.previews):
            self._drop(token)

    def switch(self, engine):
        self.clear()
        self.session_workspace = self.session_key = ""
        self.engine = engine

    async def close(self):
        self.clear()
        for draft in self.running.values():
            draft.stopping = True
        if self.workers:
            await asyncio.gather(*self.workers, return_exceptions=True)
