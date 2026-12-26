"""Local browser review endpoints and the restricted stdio bridge."""
from __future__ import annotations

import io
import json
import re
from urllib.parse import quote
from zipfile import ZipFile, ZIP_DEFLATED

import anyio
from starlette.responses import JSONResponse, Response, StreamingResponse

from paper_rag import review_batch
from paper_rag.feedback import InputProblem, validate_query
from paper_rag.indexer import compute_file_sha256
from paper_rag.platform_utils import check_unlinked
from paper_rag.review_policy import PolicyLibrary
from paper_rag.studio_db import is_policy_path


def project_export(engine, core, project):
    """Export in memory; never place a second transcript in a monitored folder."""
    data = core.handle("list", {"project": project})
    store = engine.studio_store
    buf = io.BytesIO()
    manifest = {"project": project, "terms": core.handle("terms", {"project": project})["terms"],
                "annotations": list(store.list_annotations("primary", project).values()),
                "reports": store.list_project_reports(project),
                "gaps": store.list_gaps(kb="primary", project=project), "files": []}
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as archive:
        indexed = {f["rel_path"]: f for f in data["files"]}
        for i, path in enumerate(core.history_paths(project), 1):
            file = indexed.get(path)
            body = {"project": project, "rel_path": path, "format": "md"}
            state = core.handle("open", body) if file else {"stale": True}
            if file:
                body["version"] = state["version"]
            manifest["files"].append({"number": i, "rel_path": path, "stale": state["stale"]})
            for target in ("history",) if state["stale"] else ("corrected", "readable", "history"):
                _, contents = core.export({**body, "target": target})
                archive.writestr(f"{i:04d}/{target}.md", contents)
        archive.writestr("项目清单.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return "项目校对记录.zip", buf.getvalue()


def evidence(engine, core, body):
    project = body["project"]
    query = str(body.get("query", "")).strip()
    validate_query(query)
    if not query:
        raise InputProblem("请输入核对词，例如政策名称、文件号或机构名。")
    state = core.handle("open", body)
    if state["version"] != body.get("version") or state["stale"]:
        raise InputProblem("原稿已变化，请重新核对。")
    if not any(s["id"] == body.get("segment_id") for s in state["segments"]):
        raise InputProblem("请先选中要核对的发言。")
    roots = engine.config.resolve_primary_projects()
    # Retrieve inside the archive first so general hits cannot crowd it out.
    library = PolicyLibrary(engine, project)
    hits = [dict(title=item["title"], location=item["location"], content=item["excerpt"],
                 rel_path=item["rel_path"], scan_pdf=item["scan_pdf"], project=project, kb="primary", authoritative=True,
                 doc_id=item["doc_id"], chunk_id=item["chunk_id"], chunk_index=item["chunk_index"])
            for item in library.search(query)]
    for kb, items in [
        ("primary", engine.search_primary(query, project=project, top_k=20, mode="keyword", rerank=False)),
        ("theory", engine.search_theory(query, top_k=12, mode="keyword", rerank=False)),
    ]:
        root = roots[project] if kb == "primary" else engine.config.theory_dir
        indexed = engine.get_store(kb).get_indexed_documents(project if kb == "primary" else None)
        seen = set()
        for hit in items:
            if hit.relative_path in seen or (kb == "primary" and (
                hit.project != project or hit.relative_path == body["rel_path"] or is_policy_path(hit.relative_path)
            )):
                continue
            try:
                path = check_unlinked(root / hit.relative_path, root)
                row = indexed.get(str(path.resolve()))
                if not row or row["doc_id"] != hit.doc_id or compute_file_sha256(path) != row["file_hash"]:
                    continue
            except (OSError, ValueError, PermissionError):
                continue
            seen.add(hit.relative_path)
            hits.append(dict(title=hit.title, location=hit.location, content=hit.content,
                             rel_path=hit.relative_path, project=hit.project, kb=kb, doc_id=hit.doc_id,
                             chunk_id=hit.chunk_id, chunk_index=hit.chunk_index))
            if len(seen) >= 6:
                break
    return {"hits": hits}


def review_endpoint(engine, core, index, jobs, read_json, error, transcriptions=None):
    async def publish_frames(body):
        # Long transcripts can take minutes. Keep the connection live and send
        # only numeric progress. A disconnect must not abandon a committing worker.
        finished = anyio.Event()
        position = (0, 0)
        result = None

        def progress(event):
            nonlocal position
            if event.get("event") == "embedding":
                position = (event["done"], event["total"])

        async def produce():
            nonlocal result
            try:
                data = await anyio.to_thread.run_sync(review_batch.publish_item, core, index, body, progress)
                result = JSONResponse(data)
            except Exception as exc:
                result = error(exc, 400, action="file" if isinstance(exc, (InputProblem, PermissionError)) else "save")
            finally:
                finished.set()

        async with anyio.create_task_group() as group:
            group.start_soon(produce)
            while not finished.is_set():
                with anyio.move_on_after(1):
                    await finished.wait()
                if not finished.is_set():
                    done, total = position
                    yield JSONResponse(dict(phase="preview", done=done, total=total)).body + b"\n"
        yield result.body + b"\n"

    def run(action, body):
        if action == "publish_preview":
            return review_batch.preview(core, index, body["project"])
        if action == "publish_item":
            return review_batch.publish_item(core, index, body)
        if action == "scan":
            return jobs.scan(body)
        if action == "project_export":
            return project_export(engine, core, body["project"])
        if action == "evidence":
            return evidence(engine, core, body)
        if action == "export":
            return core.export(body)
        if action in ("confirm", "unconfirm", "rebase"):
            with index.lock:
                response = core.handle(action, body)
                if action == "confirm":
                    try:
                        index.refresh(body["project"], body["rel_path"])
                    except Exception as exc:
                        raise InputProblem("已保存校对稿，索引更新未完成。请检查原件及检索模型，再重新检索。") from exc
                else:
                    index.prune()
                return response
        response = core.handle(action, body)
        if action == "open" and transcriptions is not None and isinstance(response, dict):
            response["audio_epoch"] = transcriptions.audio_epoch
            try:
                response["bound_audio"] = transcriptions.bound_audio_info(
                    body["project"], body.get("rel_path", ""),
                )
            except Exception:
                response["bound_audio"] = {"available": False}
        return response

    async def endpoint(request):
        action = request.path_params["action"]
        origin = request.headers.get("origin")
        local = request.client and request.client.host in ("127.0.0.1", "::1", "testclient")
        if action == "bridge":
            if not local or origin is not None or request.headers.get("sec-fetch-site"):
                return error("请从本机的清洗助手连接。", 403)
        elif not origin and not (request.client and request.client.host == "testclient"):
            return error("请在本机工作台打开一手资料清洗。", 403)
        body, err = await read_json(request, allow_empty=True)
        if err is not None:
            return err
        headers = {"Cache-Control": "no-store"}
        try:
            project = body.get("project")
            if action != "bridge" and action not in ("job_settings", "job_price"):
                if not isinstance(project, str) or not project.strip():
                    raise InputProblem("请先选择一个一手资料项目。")
                engine.reload_config_if_changed()
                if project not in engine.config.resolve_primary_projects():
                    raise InputProblem("该项目已不可用，请刷新后重新选择。")
            if action == "publish_item" and body.get("progressive") is True:
                return StreamingResponse(publish_frames(body), media_type="application/x-ndjson", headers=headers)
            if action.startswith("job_") or action == "bridge":
                body["_port"] = request.url.port or 8765
                result = await jobs.handle(action, body)
            else:
                result = await anyio.to_thread.run_sync(run, action, body)
            if action in ("export", "project_export"):
                name, data = result
                name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)
                headers.update({"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name),
                                "X-Content-Type-Options": "nosniff"})
                kind = ("application/zip" if name.endswith(".zip") else "text/markdown" if name.endswith(".md")
                        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                return Response(data, media_type=kind, headers=headers)
            return JSONResponse(result, headers=headers)
        except (PermissionError, InputProblem) as exc:
            return error(exc, 403 if isinstance(exc, PermissionError) else 400, action="file")
        except Exception as exc:
            return error(exc, 400, action="model" if action.startswith("job_") else "save")

    return endpoint
