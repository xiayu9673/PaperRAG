"""Studio-only, replaceable index of *confirmed* interview editions.

No review content is inserted into either raw collection. Index rows point to
a published revision and stable segment, never a byte position in the raw file.
"""
from __future__ import annotations

import math
import sqlite3
import threading
from contextlib import closing

from paper_rag.chunker import TextChunk
from paper_rag.feedback import InputProblem
from paper_rag.indexer import _call_embed_documents, compute_file_sha256, source_stamp
from paper_rag.platform_utils import check_unlinked
from paper_rag.reading import STALE
from paper_rag.ranking import prefer_identifier
from paper_rag.store import (
    MIN_CANDIDATES, KnowledgeBaseStore, build_fts5_query, fts_terms,
    normalize_nfc, reserve_candidates,
)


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


def _keyword_order(hits, lexical, tokens, query, stores):
    """BM25 across raw and published passages without fitting IDF to the best hits."""
    terms = fts_terms(query)
    if not terms or len({bool(hits[i].review_version) for i in lexical}) < 2:
        # Only one contributing FTS index: its native order already uses full statistics.
        return lexical
    (nr, raw), (nc, confirmed) = (store.keyword_frequencies(terms) for store in stores)
    # Positive BM25 IDF. Even very common words can distinguish a full match
    # from a passage repeating only one of the query terms.
    weights = {t: math.log((nr + nc + 1) / (raw.get(t, 0) + confirmed.get(t, 0) + 0.5))
               for t in terms}
    # Use a fixed-size head from each index for length normalization. Every
    # search fetches at least 30 per index. Do not scan the corpus for lengths.
    lengths = [tokens[i].count(" ") + 1 for i in lexical if hits[i].bm25_rank <= MIN_CANDIDATES]
    mean = sum(lengths) / len(lengths)

    phrase = query.strip().casefold()
    title_hits = {}

    def score(i):
        words = tokens[i].split()
        norm = 1.2 * (0.25 + 0.75 * len(words) / mean)
        value = 0.0
        complete = True
        for word, weight in weights.items():
            tf = words.count(word)
            if tf:
                value += weight * tf / (tf + norm)
            else:
                complete = False
        # Only treat an exact title as passage evidence when the body itself
        # contains the query. Titles are prepended to *every* chunk in FTS.
        hit = hits[i]
        if len(terms) > 1 and phrase in hit.title.casefold() and phrase in hit.content.casefold():
            key = hit.project, hit.relative_path
            if key not in title_hits or value > title_hits[key][0]:
                title_hits[key] = value, i
        return complete, value

    ranked = sorted(lexical, key=score, reverse=True)
    if title_hits:
        # A repeated title should not occupy the whole first page of results.
        first = {i for _, i in title_hits.values()}
        ranked.sort(key=lambda i: i not in first)
    return ranked


def _merge_candidates(hits, tokens, query, mode, config, top_k, reserve=None, *, stores=None):
    """Rank candidates in one space. Separate FTS databases have different IDF statistics."""
    dense = sorted((i for i, h in enumerate(hits) if h.vector_score is not None),
                   key=lambda i: -hits[i].vector_score)
    lexical = [i for i, h in enumerate(hits) if h.bm25_rank is not None]
    if lexical and stores and mode == "keyword" and reserve is None:
        lexical = _keyword_order(hits, lexical, tokens, query, stores)
    elif lexical and query.strip() and (fts := build_fts5_query(query)):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE VIRTUAL TABLE pool USING fts5(terms, tokenize='unicode61')")
            db.executemany("INSERT INTO pool(rowid,terms) VALUES(?,?)", ((i+1, tokens[i]) for i in lexical))
            ranked = [row[0]-1 for row in db.execute(
                "SELECT rowid FROM pool WHERE pool MATCH ? ORDER BY bm25(pool), rowid", (fts,))]
        # Substring fallback must still work for punctuation-only or untokenized hits.
        present = set(ranked)
        lexical = ranked + [i for i in lexical if i not in present]
    for rank, i in enumerate(dense, 1):
        hits[i].vector_rank = rank
    for rank, i in enumerate(lexical, 1):
        hits[i].bm25_rank = rank
    for h in hits:
        vector = config.vector_weight / (config.rrf_k + h.vector_rank) if h.vector_rank else 0
        keyword = config.bm25_weight / (config.rrf_k + h.bm25_rank) if h.bm25_rank and mode != "semantic" else 0
        h.score = vector + keyword
    hits.sort(key=lambda h: (-h.score, h.vector_rank or float("inf"), h.bm25_rank or float("inf")))
    prefer_identifier(hits)
    result, seen = [], set()
    for hit in hits:
        key = hit.review_version, hit.segment_id
        if hit.review_version:
            if key in seen:
                continue
            seen.add(key)
        hit.score = round(hit.score, 6)
        if hit.vector_score is not None:
            hit.vector_score = round(hit.vector_score, 4)
        result.append(hit)
        if len(result) == top_k and reserve is None:
            break
    if reserve is not None:
        reserve.extend(reserve_candidates(result, top_k, lambda hit: hit.bm25_rank))
    return result[:top_k]


class ConfirmedOnly:
    """Keep both the initial candidate set and any rerank followups on the confirmed index."""

    def __init__(self, index):
        self.index = index

    def search(self, **options):
        return self.index.search(confirmed_only=True, **options)


class ReviewIndex:
    def __init__(self, engine, core):
        self.engine = engine
        self.core = core
        self.lock = threading.RLock()
        self.store = KnowledgeBaseStore(engine.config.index_dir / "corrected.db", "primary",
                                        engine.config.retrieval)

    def close(self):
        self.store.close()

    def _stamp(self, path):
        cfg = self.engine.config.primary_chunking
        # Older corrected indexes lack overlap. Refresh only the affected derived
        # records on first use, including after a chunk setting change.
        return f"turns-v2:{cfg.chunk_size}:{cfg.chunk_overlap}:{source_stamp(path.stat())}"

    def ready(self, project, rel, path, version):
        """Check persisted search data, including after a previous interrupted refresh."""
        record = self.store.indexed_source(str(path.resolve()))
        return bool(record and (record["project"], record["relative_path"]) == (project, rel)
                    and record["file_hash"] == version and record["source_stamp"] == self._stamp(path)
                    and self.store.get_meta("embedding_model") == self.engine.embedder.model_name
                    and self.store.has_search_rows(record["doc_id"], version))

    def _put(self, project, rel, path, stamp, published, progress_cb=None):
        engine = self.engine
        ann = engine.studio_store.get_annotation("primary", rel, project)
        chunks = []
        cfg = engine.config.primary_chunking
        size = cfg.chunk_size
        stride = max(1, size - cfg.chunk_overlap)
        for seg in published["segments"]:
            text = passage(seg)
            # A long monologue can span several embeddings, all with a single
            # segment identity. Never assign these slices separate approvals.
            for i in range(0, len(text), stride):
                part = text[i:i+size]
                if part.strip():
                    chunks.append(TextChunk(len(chunks), part, seg["id"], location(seg)))
                if i + size >= len(text):
                    break
        if not chunks:
            raise InputProblem("校对稿没有可检索的文字。请检查修改记录。")
        embeddings = _call_embed_documents(engine.embedder, [c.content for c in chunks], progress_cb)
        self.store.ensure_embedding_model(engine.embedder.model_name, embeddings.shape[1], force_reset=True)
        if self._stamp(path) != stamp or self.core.published_keys().get((project, rel)) != published["version"]:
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

    def refresh(self, project=None, only=None, progress_cb=None):
        with self.lock:
            engine = self.engine
            engine.reload_config_if_changed()
            self.store.retrieval_cfg = engine.config.retrieval
            self.prune()
            keys = self.core.published_keys()
            roots = engine.config.resolve_primary_projects()
            current = self.store.get_indexed_documents(project=project)
            broken = self.store.incomplete_documents() if current else frozenset()
            valid = {}
            for (proj, rel), ver in keys.items():
                if (project and project != proj) or (only and rel != only) or proj not in roots:
                    continue
                try:
                    path = check_unlinked(roots[proj] / rel, roots[proj]).resolve()
                    stamp = self._stamp(path)
                    record = current.get(str(path))
                    if (not record or record["doc_id"] in broken or record["file_hash"] != ver or record["source_stamp"] != stamp
                            or self.store.get_meta("embedding_model") != engine.embedder.model_name
                            or (only and not self.ready(proj, rel, path, ver))):
                        doc = self.core.published(proj, rel)
                        if not doc or doc["version"] != ver:
                            raise InputProblem(STALE)
                        self._put(proj, rel, path, stamp, doc, progress_cb)
                    if only and not self.ready(proj, rel, path, ver):
                        raise InputProblem("校对稿的检索更新未完成，请重试。")
                    valid[proj, rel] = ver
                except (InputProblem, OSError):
                    if only:
                        raise
                    # No silent fallback to an obsolete indexed copy.
                    continue
            return valid

    @staticmethod
    def _synced_replacement(root, record, confirmed_digest):
        """Fall back only if a different, fully indexed original is still on disk."""
        if not root or not record["source_stamp"] or record["file_hash"] == confirmed_digest:
            return False
        try:
            path = check_unlinked(root / record["relative_path"], root)
            return (str(path.resolve()) == record["source_path"]
                    and path.is_file() and source_stamp(path.stat()) == record["source_stamp"]
                    and compute_file_sha256(path) == record["file_hash"]
                    and source_stamp(path.stat()) == record["source_stamp"])
        except OSError:
            return False

    def search(self, *, prepared=None, confirmed_only=False, **options):
        with self.lock:
            # A research session may supply only revisions already checked for
            # publication, file identity and index completeness. Never repair on read.
            published = self.core.published_sources() if prepared is None else prepared
            raw = self.engine.primary_store
            if not published:
                return [] if confirmed_only else raw.search(**options)
            project = options.get("project")
            valid = self.refresh(project) if prepared is None else {
                key: ver for key, (ver, _) in published.items()
            }
            allowed = options.pop("allowed_doc_keys", None)
            # Exclude superseded records *before* top-k and before reranking.
            roots = self.engine.config.resolve_primary_projects()
            keys, replacements = set(), set()
            if prepared is not None and allowed is not None and not confirmed_only:
                # The locked catalog already verified each allowed key. Keep the
                # filtered set instead of reading the entire project a second time.
                keys = allowed.difference(valid)
                originals = ()
            else:
                originals = () if confirmed_only else raw.get_indexed_documents(project).values()
            for record in originals:
                key = record["project"], record["relative_path"]
                if key in valid or allowed is not None and key not in allowed:
                    continue
                if key in published:
                    if not self._synced_replacement(roots.get(key[0]), record, published[key][1]):
                        continue
                    replacements.add(key)
                keys.add(key)
            reviewed = set(valid)
            if allowed is not None:
                reviewed.intersection_update(allowed)
            original_tokens, corrected_tokens = {}, {}
            hits = raw.search(**options, allowed_doc_keys=keys,
                              fusion_tokens=original_tokens if reviewed else None) if keys else []
            for hit in hits:
                hit.review_stale = (hit.project, hit.relative_path) in replacements
            if not reviewed:
                return hits
            corrected = self.store.search(**options, allowed_doc_keys=reviewed, fusion_tokens=corrected_tokens)
            tokens = [original_tokens.get(h.chunk_id, "") for h in hits]
            for hit in corrected:
                hit.review_version = valid[hit.project, hit.relative_path]
                hit.segment_id = hit.section
                hit.section = "忠实校对稿"
                tokens.append(corrected_tokens.get(hit.chunk_id, ""))
            if options.get("focus") is not None:
                # The collector now sees the final segment and publication IDs.
                return hits + corrected
            return _merge_candidates(hits + corrected, tokens, options["query"], options.get("mode","hybrid"),
                                     self.engine.config.retrieval, options["top_k"], options.get("reserve"),
                                     stores=(raw, self.store) if not options.get("exact_phrase") else None)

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
