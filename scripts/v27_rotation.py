"""Run a privately supplied, audited rotation through a read-only project MCP.

No fixtures or answers are shipped here. Use an external, owner-only directory.
prepare DATA RUN REVIEW creates a fresh directory. The reader launcher needs only
the questions, frozen source pins, chunk inventory and isolated index. Nothing in this
script adjusts retrieval defaults. The keyword probe uses a deterministic
index with no vector or reranking calls. Supply --cache to build a second
isolated index with the product's offline models and default retrieval settings.

Run from the source tree with PYTHONPATH=src:. and HF_HUB_OFFLINE=1.
Each private DATA version has tasks.txt (one ID and question per line), an
audit.md review packet, flat sources/*.txt or PDF files, key.json keyed by
case ID, and manifest.json mapping their relative paths to SHA-256. Each case
declares id, stable event, question, docs by record ID (file, page, text),
required (AND of OR groups) and counter (important exceptions). REVIEW is a
separate independent review record. Check its conclusions before preparing.

On POSIX, call RUN/probe search ID ... then RUN/probe read ID ... for transport
checks. A fresh assistant may use RUN/reader, RUN/reader find ID TERM or the
same search/read commands in any order. On other platforms use fetch RUN STAMP
ROLE with the plan hash from seal.json. Supply the reader only its launcher,
not access to the answer key. This is a protocol for cooperating local testers,
not a sandbox against another process with the same filesystem permissions.
Score with scripts/v27_rotation_score.py DATA RUN probe or reader.

Before targeted tuning, retire DATA ID ... . Keep new versions beside DATA.
Use --fixed only for a separate, already retired set. Event IDs must persist
through paraphrases and derivations. Recheck related cases manually if authors
renamed events. Never attribute a score change across different sets to tuning.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
from contextlib import closing

PROJECT = "offline-rotation"
PIN = ("kb", "relative_path", "edition", "revision", "layout")


def require(condition, why):
    if not condition:
        raise ValueError(why)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def load(path):
    return json.loads(path.read_text("utf8"))


def write_once(path, value):
    with path.open("x", encoding="utf8") as stream:
        stream.write(dump(value) + "\n")


def compact(text):
    return "".join(text.split())


def regular(base, name):
    p = base / name
    require(p.is_file() and p.resolve() == p and p.is_relative_to(base), "invalid file or link")
    return p.read_bytes()


def validate(data):
    """Check manifests before opening a source. Same-event variants stay together."""
    files = json.loads(regular(data, "manifest.json"))
    cases = json.loads(regular(data, "key.json"))
    expected = {"tasks.txt", "audit.md", "key.json"}
    owners, events, refs = {}, set(), set()
    for code, case in cases.items():
        require(re.fullmatch("[A-Za-z0-9_]{1,32}", code) and case["id"] == code, "bad id")
        event = case["event"].strip().casefold()
        require(event and event not in events, "repeated event")
        events.add(event)
        docs = case["docs"]
        groups = case["required"]
        require(groups and all(g and set(g) <= docs.keys() for g in groups), "invalid evidence groups")
        require(set(case["counter"]) <= docs.keys(), "invalid exception")
        for ref, row in docs.items():
            name = row["file"]
            require(ref not in refs and row["text"].strip(), "ambiguous reference")
            refs.add(ref)
            require(Path(name).name == name and Path(name).suffix in (".pdf", ".txt"), "bad file")
            rel = "sources/" + name
            expected.add(rel)
            require(owners.setdefault(files[rel], code) == code, "repeated source")
    require(cases and set(files) == expected, "manifest contents")
    for rel, sha in files.items():
        require(digest(regular(data, rel)) == sha, "manifest mismatch")
    tasks = (data / "tasks.txt").read_text("utf8").splitlines()
    require(all(f"{code} {item['question']}" in tasks for code, item in cases.items()), "task mismatch")
    return cases


def family(item, files):
    """Use stable event labels and content fingerprints across filename changes."""
    marks = {"event:" + compact(item["event"]).casefold()}
    for row in item["docs"].values():
        marks.add("file:" + files["sources/" + row["file"]])
        text = re.sub(r"^【[^】]+】", "", row["text"]).strip()
        marks.add("record:" + digest(compact(text).encode("utf8")))
    return marks


def retire(data, codes):
    """Keep the original version intact and register the entire family as fixed."""
    isolated(data)
    cases = validate(data)
    require(codes and set(codes) <= cases.keys(), "unknown retired id")
    registry = data.parent / "fixed"
    registry.mkdir(mode=0o700, exist_ok=True)
    require(not registry.is_symlink(), "invalid registry")
    isolated(registry)
    raw = regular(data, "manifest.json")
    signature, files = digest(raw), json.loads(raw)
    for code in sorted(set(codes)):
        item = cases[code]
        fingerprints = {"sources/" + row["file"]: files["sources/" + row["file"]]
                        for row in item["docs"].values()}
        write_once(registry / f"{signature}-{code}.json",
                   dict(dataset=signature, version=data.name, files=fingerprints,
                        marks=sorted(family(item, fingerprints)), case=item))


def check_rotation(data, cases, *, fixed=False):
    """Call before a fresh rotation. Historical scores remain independently readable."""
    registry = data.parent / "fixed"
    known = set()
    if registry.exists() or registry.is_symlink():
        require(not registry.is_symlink(), "invalid registry")
        isolated(registry)
        for path in registry.glob("*.json"):
            record = json.loads(regular(registry, path.name))
            require(set(record["marks"]) == family(record["case"], record["files"]), "fixed record changed")
            known.update(record["marks"])
    current = set()
    files = json.loads(regular(data, "manifest.json"))
    for item in cases.values():
        marks = family(item, files)
        require(bool(known & marks) == fixed, "fixed or overlapping family")
        require(not (current & marks), "overlapping family in the same set")
        current.update(marks)


def isolated(root):
    require(not root.resolve().is_relative_to(Path(__file__).resolve().parents[1]), "use a private external directory")
    if os.name == "posix":
        require(root.stat().st_uid == os.getuid() and not (root.stat().st_mode & 0o077), "private directory required")


def prepare(data, root, review, cache=None, *, fixed=False):
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_review_pipeline import make_engine
    from paper_rag.parsers import parse_document
    from paper_rag.research.catalog import Scope

    isolated(data)
    cases = validate(data)
    check_rotation(data, cases, fixed=fixed)
    require(review.is_file() and review.stat().st_size, "supply independent preflight record")
    root.mkdir(mode=0o700, exist_ok=False)
    isolated(root)
    if cache is None:
        config = _write_test_config(root)
        engine = make_engine(config)
    else:
        from huggingface_hub import constants
        from paper_rag.model_cache import default_cache_status
        from paper_rag.config import load_config
        from paper_rag.indexer import DualKnowledgeEngine

        require(constants.HF_HUB_OFFLINE and all(default_cache_status(cache).values()),
                "require offline mode and both local models")
        config = root / "config.toml"
        config.write_text('[paths]\ntheory_dir = "kb/theory"\nprimary_dir = "kb/primary"\n'
                          'index_dir = "kb/.index"\nmodel_cache_dir = ' + json.dumps(cache.as_posix())
                          + '\n[parsing]\nauto_local_ocr_enabled = false\n', "utf8")
        engine = DualKnowledgeEngine(load_config(config))
    plan = dict(fixed=fixed, product=cache is not None, config=digest(config.read_bytes()), questions={}, files={},
                tasks=(data / "tasks.txt").read_text("utf8"))
    freeze = dict(dataset=digest((data / "manifest.json").read_bytes()),
                  review=digest(review.read_bytes()), version=data.name, files={}, errors=[])
    with closing(engine):
        library = engine.config.primary_dir / PROJECT
        for code, case in cases.items():
            (library / code).mkdir(parents=True)
            plan["questions"][code] = case["question"]
            for name in sorted({d["file"] for d in case["docs"].values()}):
                rel = f"{code}/{name}"
                blob = regular(data, "sources/" + name)
                (library / rel).write_bytes(blob)
                plan["files"][rel] = dict(sha=digest(blob))
        report = engine.sync_primary()
        freeze["errors"] = list(map(str, report.errors))
        cat = Scope(engine, None, None, PROJECT).catalog("primary")
        for rel, row in plan["files"].items():
            source = library / rel
            parsed = parse_document(source)
            entry = freeze["files"][rel] = dict(
                blocks=[dict(page=b.page_start or 1, text=b.text) for b in parsed.blocks], chunks=[])
            if rel not in cat.names():
                freeze["errors"].append("not indexed: " + rel)
                continue
            info = cat.inspect(rel, "original")
            row["pin"] = {k: info[k] for k in PIN[:-1]} | dict(layout=cat.layout(info))
            count = info["chunk_count"]
            entry["chunks"] = [ch for index in range(0, count, 11)
                               for ch in cat.raw.get_chunk_context(info["doc_id"], index, 10)["chunks"]
                               if ch["chunk_index"] >= index]
            require(len(entry["chunks"]) == count, "index range mismatch")
    write_once(root / "inventory.json", freeze)
    plan["inventory"] = digest((root / "inventory.json").read_bytes())
    write_once(root / "plan.json", plan)
    stamp = digest((root / "plan.json").read_bytes())
    write_once(root / "seal.json", dict(plan=stamp, inventory=digest((root / "inventory.json").read_bytes())))
    if os.name == "posix":
        for role in ("reader", "probe"):
            command = [sys.executable, "-I", str(Path(__file__).resolve()), "fetch", str(root), stamp, role]
            launcher = root / role
            launcher.write_text('#!/bin/sh\nexec ' + shlex.join(command) + ' "$@"\n', "utf8")
            launcher.chmod(0o700)


def verify(root, stamp):
    isolated(root)
    raw = regular(root, "plan.json")
    require(digest(raw) == stamp, "changed plan")
    plan = json.loads(raw)
    require(digest(regular(root, "config.toml")) == plan["config"], "changed configuration")
    library = root / "kb" / "primary" / PROJECT
    for rel, desc in plan["files"].items():
        require(digest(regular(library, rel)) == desc["sha"], "changed source")
    require(all(not p.is_symlink() for p in (root / "kb").rglob("*")), "unexpected link")
    require(set(plan["files"]) == {p.relative_to(library).as_posix()
                                   for p in library.rglob("*") if p.is_file()}, "changed source scope")
    return plan


def selected(plan, code, source, *, directory=False):
    rel = source["relative_path"]
    require(rel.startswith(code + "/") and rel in plan["files"], "wrong volume")
    pin = plan["files"][rel].get("pin")
    require(pin and all(source.get(k) == pin[k] for k in (PIN[:-1] if directory else PIN)), "wrong version")
    return pin


def read_args(plan, pin):
    return pin if plan.get("product") else dict(pin, max_bytes=60000, limit=30)


def directory_args(plan, code):
    return dict(sub_kb=code) if plan.get("product") else dict(sub_kb=code, max_bytes=60000)


def check_reply(plan, code, tool, args, body):
    """Only relay contents from the requested project, original edition and frozen layout."""
    require(body.get("project") == PROJECT and not body.get("next_cursor"), "wrong project or incomplete reply")
    if tool == "read_document_excerpt":
        pin = selected(plan, code, body["source"])
        require(body["layout_checked"] and args == read_args(plan, pin),
                "unbound reading")
        require(body.get("next_start_chunk") is None, "long document outside probe limits")
        return [(pin, p) for p in body["parts"] if "text" in p]
    require(args.get("sub_kb") == code and args.get("project", PROJECT) == PROJECT, "wrong scope")
    if tool == "list_primary_sources":
        for source in body["documents"]:
            selected(plan, code, source, directory=True)
        return []
    edition = args.get("edition", "auto")
    require(tool == "search_primary" and edition == ("auto" if plan.get("product") else "original"),
            "wrong tool or edition")
    hits=body["hits"]
    require(isinstance(hits,list) and body.get("delivered_count",len(hits))==len(hits),
            "inconsistent delivered count")
    if "selected_count" in body:
        require(body.get("offset",0)+len(hits)+body.get("omitted_count",0)==body["selected_count"]
                and body.get("total",body["selected_count"])==body["selected_count"],"inconsistent count")
    visible=[]
    seen=set()
    for hit in body["hits"]:
        pin=selected(plan, code, hit)
        children=hit.get("additional_hits", [])
        require(isinstance(children,list), "invalid additional hits")
        for part in [hit,*children]:
            require(isinstance(part,dict), "invalid fragment")
            if part is not hit:
                require("additional_hits" not in part and "pending_chunks" not in part
                        and all(part.get(key,pin[key])==pin[key] for key in PIN)
                        and part.get("project",PROJECT)==PROJECT, "wrong supplemental source")
                require(type(part.get("offset")) is int and type(part.get("truncated")) is bool,
                        "missing supplemental extent")
            # The synthetic exercise indexes original, unreviewed files only.
            require(part.get("segment_id","")=="" and part.get("project",PROJECT)==PROJECT,"wrong edition")
            key=pin["relative_path"],part["chunk_index"]
            require(key not in seen,"repeated fragment")
            seen.add(key)
            visible.append((pin,part))
    require(body.get("candidates",len(visible))>=len(visible),"inconsistent candidate count")
    return visible


def verified_parts(inventory, parts):
    """Validate transport coordinates without adding unseen bytes to the reply."""
    for pin, part in parts:
        index = part["chunk_index"]
        offset, text = part.get("offset", 0), part["text"]
        chunks = inventory["files"][pin["relative_path"]]["chunks"]
        require(type(index) is int and 0 <= index < len(chunks), "wrong chunk")
        chunk = chunks[index]
        require(chunk["chunk_index"] == index and chunk["location"] == part["location"]
                and all(part.get(k, chunk[k]) == chunk[k] for k in ("page_start", "page_end")), "wrong location")
        require(type(offset) is int and offset >= 0 and text
                and chunk["content"][offset:offset + len(text)] == text, "wrong quotation")
        if "truncated" in part:
            after=len(chunk["content"])-offset-len(text)
            require(part["truncated"] is bool(offset or after), "incorrect truncation")
            require(part.get("omitted_before",0)==offset and part.get("omitted_after",0)==after,
                    "incorrect omitted length")
    return parts


def search_args(code, question, *, custom=False, product=False):
    if product:
        return dict(query=question, sub_kb=code)
    return dict(query=question, sub_kb=code, edition="original", mode="keyword", rerank=False,
                group_by_source=True, detail="compact", top_k=6 if custom else 2, max_bytes=16384)


async def fetch(root, stamp, role, action, codes):
    from mcp import ClientSession, StdioServerParameters, stdio_client

    plan = verify(root, stamp)
    if not action:
        print(plan["tasks"])
        return
    raw = regular(root, "inventory.json")
    require(digest(raw) == plan["inventory"], "changed inventory")
    inventory = json.loads(raw)
    term = None
    if action == "find":
        require(len(codes) == 2, "find ID keyword")
        term = codes.pop().strip()
        require(1 <= len(term) <= 256, "invalid query")
    require(codes and set(codes) <= plan["questions"].keys(), "invalid volume")
    require(not (root / (role + "-score.json")).exists(), "scored run is closed")
    log = root / (role + ".jsonl")
    require(not log.is_symlink(), "invalid log")
    server_args = ["-I", "-m", "paper_rag.mcp_server", "--project", PROJECT]
    if plan.get("product"):
        server_args = ["-I", str(Path(__file__).resolve().with_name("v27_rotation_model.py")), PROJECT, role]
    params = StdioServerParameters(
        command=sys.executable, args=server_args,
        env={"PAPER_RAG_MCP_READ_ONLY": "1", "PAPER_RAG_CONFIG": str(root / "config.toml"),
             "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1"})
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(code, tool, args):
            start = time.monotonic()
            response = await session.call_tool(tool, args)
            elapsed = round((time.monotonic() - start) * 1000)
            row = dict(id=code, action=action, tool=tool, arguments=args, stamp=stamp,
                       elapsed_ms=elapsed, time_ns=time.time_ns())
            try:
                require(not response.is_error and len(response.content) == 1, "tool failure")
                raw = response.content[0].text
                body = json.loads(raw)
                parts = verified_parts(inventory, check_reply(plan, code, tool, args, body))
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                row.update(error=str(exc) if type(exc) is ValueError else type(exc).__name__)
                print(code, "读取未完成或范围校验未通过。", flush=True)
                body = {}
            else:
                row.update(body=raw)
                if not parts and tool != "list_primary_sources":
                    print(code, "无正文返回。", flush=True)
                for pin, part in parts:
                    print(code, pin["relative_path"], part["location"], part["text"], flush=True)
                if body.get("partial") or body.get("missing"):
                    print(code, "部分资料未能返回。", flush=True)
            with log.open("a", encoding="utf8") as stream:
                print(dump(row), file=stream)
            return body

        for code in codes:
            if action == "read":
                listing = await call(code, "list_primary_sources", directory_args(plan, code))
                for doc in listing.get("documents", []):
                    pin = selected(plan, code, doc, directory=True)
                    await call(code, "read_document_excerpt", read_args(plan, pin))
            else:
                opts = search_args(code, term or plan["questions"][code], custom=action == "find",
                                   product=plan.get("product", False))
                await call(code, "search_primary", opts)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--fixed", action="store_true", help="separate replay of a fully retired set")
    p.add_argument("--cache", type=Path, help="complete local Qwen and BGE model cache")
    for key in ("data", "root", "review"):
        p.add_argument(key, type=Path)
    p = sub.add_parser("retire", help="move whole event families to the fixed register")
    p.add_argument("data", type=Path)
    p.add_argument("codes", nargs="+")
    p = sub.add_parser("fetch")
    p.add_argument("root", type=Path)
    p.add_argument("stamp")
    p.add_argument("role", choices=["probe", "reader"])
    p.add_argument("action", nargs="?", choices=["search", "find", "read"])
    p.add_argument("codes", nargs="*")
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == "retire":
        retire(args.data.resolve(), args.codes)
    elif args.command == "prepare":
        prepare(args.data.resolve(), args.root.resolve(), args.review.resolve(),
                args.cache.resolve() if args.cache else None, fixed=args.fixed)
    else:
        asyncio.run(fetch(args.root.resolve(), args.stamp, args.role, args.action, args.codes))


if __name__ == "__main__":
    main()
