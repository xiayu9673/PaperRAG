"""Original project stdio server with offline timing and ranking observations."""
from __future__ import annotations

import inspect
import json
import os
import sys
from unittest.mock import patch


def run(project, role):
    from huggingface_hub import constants
    from paper_rag import mcp_server
    from paper_rag.model_cache import default_cache_status

    if (role not in ("probe", "reader") or not constants.HF_HUB_OFFLINE
            or os.environ.get("PAPER_RAG_MCP_READ_ONLY") != "1"):
        raise ValueError("require offline read-only session")
    engine = mcp_server.get_engine()
    if not all(default_cache_status(engine.config.model_cache_dir).values()):
        raise ValueError("missing local models")
    root = engine.config.config_path.parent
    server = mcp_server.create_server(project)
    handlers = {t.name: t.fn for t in server._tool_manager.list_tools()}
    defaults = {name: param.default for name, param in inspect.signature(handlers["search_primary"]).parameters.items()
                if param.default is not inspect.Parameter.empty}
    search = engine.search_primary

    def traced(*args, **kwargs):
        metrics = {}
        hits = search(*args, **kwargs, timing_out=metrics)
        observation = dict(sub_kb=kwargs["sub_kb"], defaults=defaults, engine_top_k=kwargs["top_k"],
                           timings=metrics, embedding=engine.embedder.model_name,
                           reranker=engine.reranker.model_name,
                           results=[dict(path=h.relative_path, chunk=h.chunk_index, vector=h.vector_rank,
                                         lexical=h.bm25_rank, rerank=h.rerank_score) for h in hits])
        log = root / (role + "-engine.jsonl")
        if log.is_symlink():
            raise ValueError("unexpected link")
        with log.open("a", encoding="utf8") as stream:
            print(json.dumps(observation, ensure_ascii=False), file=stream)
        return hits

    with patch.object(engine, "search_primary", traced):
        server.run(transport="stdio")


if __name__ == "__main__":
    run(*sys.argv[1:])
