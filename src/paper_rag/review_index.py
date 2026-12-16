"""Studio-only, replaceable index of *confirmed* interview editions.

No review content is inserted into either raw collection. Index rows point to
a published revision and stable segment, never a byte position in the raw file.
"""
from __future__ import annotations

import threading

from paper_rag.chunker import TextChunk
from paper_rag.feedback import InputProblem
from paper_rag.indexer import source_stamp
from paper_rag.platform_utils import check_unlinked
from paper_rag.reading import STALE
from paper_rag.store import KnowledgeBaseStore, normalize_nfc


def passage(seg, original=False):
    speaker = seg["speaker"] if original else seg.get("corrected_speaker", seg["speaker"])
    content = seg["original" if original else "corrected"]
    return (speaker + "：" if speaker else "") + content


def location(seg):
    seconds = seg.get("start")
    if seconds is None:
        return seg["location"]
    h, remainder = divmod(int(seconds), 3600)
    m, s = divmod(remainder, 60)
    return f"{seg['location']} · {h:02}:{m:02}:{s:02}"


class ReviewIndex:
    def __init__(self, engine, core):
        self.engine = engine
        self.core = core
        self.lock = threading.RLock()
        self.store = KnowledgeBaseStore(engine.config.index_dir / "corrected.db", "primary",
                                        engine.config.retrieval)

    def close(self):
        self.store.close()

    def _put(self, project, rel, path, stamp, published):
        engine = self.engine
        ann = engine.studio_store.get_annotation("primary", rel, project)
        chunks = []
        size = engine.config.primary_chunking.chunk_size
        for seg in published["segments"]:
            text = passage(seg)
            # A long monologue can span several embeddings, all with a single
            # segment identity. Never assign these slices separate approvals.
            for i in range(0, len(text), size):
                part = text[i:i+size]
                if part.strip():
                    chunks.append(TextChunk(len(chunks), part, seg["id"], location(seg)))
        if not chunks:
            raise InputProblem("校对稿没有可检索的文字。请检查修改记录。")
        embeddings = engine.embedder.embed_documents([c.content for c in chunks])
        self.store.ensure_embedding_model(engine.embedder.model_name, embeddings.shape[1], force_reset=True)
        if source_stamp(path.stat()) != stamp or self.core.published_keys().get((project, rel)) != published["version"]:
            raise InputProblem(STALE)
        self.store.upsert_document(
            source_path=str(path), relative_path=rel, file_hash=published["version"],
            file_mtime=path.stat().st_mtime, source_stamp=stamp, title=ann.get("title") or path.stem,
            author=ann.get("author_or_role", ""), topic="", project=project, sub_kb=rel.rpartition("/")[0],
            page_count=0, warnings=[], chunks=chunks, embeddings=embeddings,
        )

    def prune(self):
        """Remove derived text on withdrawal, trash, rename and unmount."""
        with self.lock:
            current = self.core.published_keys()
            for path, record in self.store.get_indexed_documents().items():
                if current.get((record["project"], record["relative_path"])) != record["file_hash"]:
                    self.store.delete_document_by_source(path)

    def refresh(self, project=None, only=None):
        with self.lock:
            engine = self.engine
            engine.reload_config_if_changed()
            self.store.retrieval_cfg = engine.config.retrieval
            self.prune()
            keys = self.core.published_keys()
            roots = engine.config.resolve_primary_projects()
            current = self.store.get_indexed_documents(project=project)
            valid = {}
            for (proj, rel), ver in keys.items():
                if (project and project != proj) or (only and rel != only) or proj not in roots:
                    continue
                try:
                    path = check_unlinked(roots[proj] / rel, roots[proj]).resolve()
                    stamp = source_stamp(path.stat())
                    record = current.get(str(path))
                    if (not record or record["file_hash"] != ver or record["source_stamp"] != stamp
                            or self.store.get_meta("embedding_model") != engine.embedder.model_name):
                        doc = self.core.published(proj, rel)
                        if not doc or doc["version"] != ver:
                            raise InputProblem(STALE)
                        self._put(proj, rel, path, stamp, doc)
                    valid[proj, rel] = ver
                except (InputProblem, OSError):
                    if only:
                        raise
                    # No silent fallback to an obsolete indexed copy.
                    continue
            return valid

    def search(self, **options):
        with self.lock:
            published = self.core.published_keys()
            raw = self.engine.primary_store
            if not published:
                return raw.search(**options)
            project = options.get("project")
            valid = self.refresh(project)
            allowed = options.pop("allowed_doc_keys", None)
            # Exclude superseded records *before* top-k and before reranking.
            keys = {(r["project"], r["relative_path"]) for r in raw.get_indexed_documents(project).values()}
            keys.difference_update(published)
            if allowed is not None:
                keys.intersection_update(allowed)
            hits = raw.search(**options, allowed_doc_keys=keys) if keys else []
            reviewed = set(valid)
            if allowed is not None:
                reviewed.intersection_update(allowed)
            if reviewed:
                corrected = self.store.search(**options, allowed_doc_keys=reviewed)
                for hit in corrected:
                    hit.review_version = valid[hit.project, hit.relative_path]
                    hit.segment_id = hit.section
                    hit.section = "忠实校对稿"
                hits.extend(corrected)
            hits.sort(key=lambda h: (-h.score, not h.review_version))
            return hits[:options["top_k"]]

    def focus(self, project, rel, params):
        with self.lock:
            doc = self.core.published(project, rel)
            if not doc or doc["version"] != params.get("review_version"):
                raise InputProblem(STALE)
            try:
                idx = int(params["chunk_index"])
                offset = int(params.get("offset", 0))
                cid = int(params["chunk_id"])
                did = int(params["doc_id"])
                if not 0 <= idx < 2**31 or not 0 < did < 2**63 or abs(offset) > 10**7:
                    raise ValueError
                ctx = self.store.get_chunk_context(did, idx, window=0)
                if not ctx or ctx["project"] != project or ctx["relative_path"] != normalize_nfc(rel):
                    raise ValueError
                hit = ctx["chunks"][0]
                if hit["chunk_id"] != cid:
                    raise ValueError
                segments = doc["segments"]
                i = next(i for i, seg in enumerate(segments) if seg["id"] == hit["section"])
            except (StopIteration, IndexError, KeyError, ValueError, TypeError):
                raise InputProblem(STALE) from None
            seg = segments[i]
            left = max(i - 2 * max(0, -offset), 0)
            right = i + 1 + 2 * max(0, offset)
            return {
                "review_version": doc["version"], "segment_id": seg["id"],
                "location": location(seg), "text": passage(seg), "original": passage(seg, True),
                "before": "".join(passage(t) + "\n\n" for t in segments[max(0, left-2):left]),
                "after": "".join("\n\n" + passage(t) for t in segments[right:right+2]),
                "earlier": left > 2, "later": right + 2 < len(segments),
            }
