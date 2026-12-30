"""Local-only, controlled assistant experiment on fictional texts.

Run from the isolated worktree via python -m scripts.v27_trial --out NEW_DIR
--cache knowledge_base/.cache. A private socket accepts only the displayed tool
vocabulary and a per-run token. No project, path or external service is exposed.
The supervisor distributes one capability to each independent assistant.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import secrets
import socketserver
import tempfile
import time
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path

from scripts.v27_route_tasks import TASKS, codebook, corpus

ROUTES = {"R1": ("text",), "R5": ("rank",), "R6": ("text", "keyword", "semantic", "hybrid", "rank")}
REQUESTS, VISIBLE, DEADLINE = 16, 7000, 240
MODES = {"rank": "hybrid", "semantic": "semantic", "hybrid": "hybrid", "keyword": "keyword"}


def run_id():
    return secrets.token_hex(12)


def report(folder):
    """Evaluate source recovery only. Interpretation is reviewed separately."""
    gold = codebook()
    scores = []
    for f in sorted(folder.glob("*.jsonl")):
        rows = [json.loads(r) for r in f.read_text(encoding="utf8").splitlines()]
        if not rows:
            continue
        calls = [r for r in rows if r["cmd"][0] != "finish"]
        answered = rows[-1]["cmd"][0] == "finish" and "answers" in rows[-1]
        answers = rows[-1]["answers"] if answered else {}
        seen = {item[0] for c in calls for item in c["delivered"]}
        first = next(
            (r["elapsed"] for r in calls if any(i[0] in ids for i in r["delivered"] for ids in gold)), None
        )
        by_question = []
        for question, expected in enumerate(gold, 1):
            cited = set(answers.get(str(question), {}).get("sources", []))
            valid = cited & seen
            by_question.append(
                dict(
                    expected=expected,
                    cited=sorted(cited),
                    retrieved=sorted(set(expected) & seen),
                    missing=sorted(set(expected) - valid),
                    unobserved=sorted(cited - seen),
                    other=sorted(valid - set(expected)),
                )
            )
        routes = [r["cmd"][0] for r in calls if r["cmd"][0] in MODES or r["cmd"][0] == "text"]
        metrics = dict(
            session=f.stem,
            finished=answered,
            calls=len(calls),
            paths=dict(Counter(routes)),
            switches=sum(a != b for a, b in zip(routes, routes[1:])),
            requests_repeated=len(calls) - len({tuple(c["cmd"]) for c in calls}),
            first_evidence_s=first,
            tool_s=round(sum(r["tool_s"] for r in calls), 4),
            elapsed_s=rows[-1]["elapsed"],
            visible=rows[-1]["used"],
            recovered=sum(len(q["expected"]) - len(q["missing"]) for q in by_question),
            complete=sum(not q["missing"] for q in by_question),
            issues=sum(len(q["unobserved"]) for q in by_question),
            details=by_question,
        )
        scores.append(metrics)
    return scores


def blind_pack(folder):
    """Shuffle by individual answer. Do not distribute the key or service logs."""
    entries = []
    for path in sorted(folder.glob("*.jsonl")):
        for line in path.read_text(encoding="utf8").splitlines():
            record = json.loads(line)
            if "answers" in record:
                entries.extend(
                    (int(number), path.stem, reply) for number, reply in record["answers"].items()
                )
    random.Random(47310).shuffle(entries)
    pack = dict(
        tasks=[
            dict(question=t.question, expected=t.conclusion, limits=t.caveat, required=ids)
            for t, ids in zip(TASKS, codebook(), strict=True)
        ],
        sources={key: text for key, (_, text) in corpus().items()},
        replies=[dict(id=i, question=q, **r) for i, (q, _, r) in enumerate(entries, 1)],
    )
    return pack, [key for _, key, _ in entries]


class Run:
    def __init__(self, arm, path, counter):
        self.arm, self.log, self.count = arm, path, counter
        self.used, self.calls, self.start, self.done = 0, 0, None, False

    def perform(self, command, execute):
        if self.done:
            return {"error": "已结束"}
        t = time.monotonic()
        self.start = self.start or t
        if t - self.start > DEADLINE:
            return {"error": "超时，未完成"}
        cost = self.count(command)
        finishing = command[0] == "finish"
        if self.used + cost > VISIBLE or (not finishing and self.calls >= REQUESTS):
            return {"error": "超出预算", "left": VISIBLE - self.used}
        record = {"cmd": command[:1] if finishing else command, "delivered": []}
        if finishing:
            try:
                ans = json.loads(command[1])
                assert set(ans) == {str(i) for i in range(1, 7)}
                for v in ans.values():
                    assert isinstance(v["sources"], list) and all(isinstance(i, str) for i in v["sources"])
                    assert isinstance(v["finding"], str) and len(v["finding"]) <= 130
            except (ValueError, KeyError, TypeError, IndexError, AssertionError):
                return {"error": "需要 1 至 6 的对象，每项含 sources 数组与 finding 字符串，单项不超130字"}
            self.done = True
            record["answers"] = ans
            result = {"submitted": True}
        else:
            self.calls += 1
            result = execute(command, ROUTES[self.arm])
            if self.used + cost + self.count(result) > VISIBLE - 650:
                result = {"error": "预留作答预算，未交付本次结果"}
            record["delivered"] = result.get("hits", [])
        self.used += cost + self.count(result)
        record.update(
            tool_s=round(time.monotonic() - t, 5),
            used=self.used,
            elapsed=round(time.monotonic() - self.start, 3),
            response=result,
        )
        with self.log.open("a", encoding="utf8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
        return dict(result, calls_left=REQUESTS - self.calls, visible_left=VISIBLE - self.used)


def make_tools(engine, scope):
    from paper_rag.research import literal

    docs = corpus()

    def invoke(cmd, routes):
        method, *args = cmd
        if method == "catalog":
            return dict(sources=sorted(docs))
        if method == "read" and 1 <= len(args) <= 3 and all(i in docs for i in args):
            cat = scope.catalog("primary")
            hits = []
            for key in args:
                info = cat.resolve(key + ".txt", edition="original")
                text = scope.path("primary", info["relative_path"]).read_text()
                hits.append([key, 1, text])
            cat.validate()
            return dict(hits=hits)
        if method not in routes or not (1 <= len(args) <= 2) or not 0 < len(args[0].strip()) <= 130:
            return dict(error="可用检索方式", methods=routes)
        query = args[0]
        start = int(args[1]) if len(args) == 2 else 0
        if not 0 <= start <= 60:
            return dict(error="起点超出范围")
        if method == "text":
            cat = scope.catalog("primary")
            entries, cursor = [], None
            while True:
                page = literal.search(cat, query, edition="original", max_bytes=60000, cursor=cursor)
                entries.extend(page["hits"])
                cursor = page.get("next_cursor")
                if not cursor:
                    break
            ids = list(dict.fromkeys(r["relative_path"][:-4] for r in entries))
            value = dict(occurrences=page["total"], partial=page.get("partial", False))
        else:
            mode = MODES[method]
            clock = {}
            batch = engine.search_primary(
                query,
                project=scope.project,
                mode=mode,
                rerank=method == "rank",
                top_k=min(start + 5, 50),
                timing_out=clock,
            )
            ids = [r.relative_path[:-4] for r in batch]
            value = {}
        # Every source is exactly one short original line. Same display for all routes.
        hits = [[key, 1, docs[key][1]] for key in ids[start : start + 5]]
        return dict(value, hits=hits)

    def execute(cmd, routes):
        scope.ensure()
        result = invoke(cmd, routes)
        scope.ensure()
        return result

    return execute


def serve(folder, cache, copies):
    from tokenizers import Tokenizer
    from scripts.evaluate_v27_research import engine_for
    from paper_rag.review_core import ReviewCore
    from paper_rag.review_index import ReviewIndex
    from paper_rag.research.catalog import Scope

    folder.mkdir(exist_ok=False, parents=True, mode=0o700)
    tok = Tokenizer.from_file(str(cache / "qwen3-onnx" / "tokenizer.json"))
    count = lambda o: len(tok.encode(json.dumps(o, ensure_ascii=False), add_special_tokens=False).ids)
    with ExitStack() as stack:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp")))
        engine = stack.enter_context(closing(engine_for(tmp, cache)))
        root = engine.config.primary_dir / "样本甲"
        root.mkdir(exist_ok=True)
        for key, (_, text) in corpus().items():
            (root / (key + ".txt")).write_text(text, encoding="utf8")
        assert not engine.sync_primary().errors
        core = ReviewCore(engine)
        index = stack.enter_context(closing(ReviewIndex(engine, core)))
        execute = make_tools(engine, Scope(engine, core, index, root.name))
        endpoint = str(tmp / "trial.sock")
        for mode in ROUTES["R6"]:
            r = execute([mode, "合成预热"], ROUTES["R6"])
            assert "hits" in r
        runs = {}
        config = []
        for n in range(copies):
            for arm in ("R1", "R5", "R6") if n % 2 == 0 else ("R6", "R5", "R1"):
                label, token = secrets.token_hex(3), run_id()
                runs[token] = Run(arm, folder / (label + ".jsonl"), count)
                config.append(dict(label=label, token=token, arm=arm, round=n + 1))

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    token, cmd = json.loads(self.rfile.readline(32000))
                    out = runs[token].perform(cmd, execute)
                except Exception as e:
                    out = {"error": type(e).__name__}
                self.wfile.write(json.dumps(out, ensure_ascii=False).encode() + b"\n")

        with socketserver.UnixStreamServer(endpoint, Handler) as srv:
            srv.timeout = 1
            (folder / "runs.json").write_text(
                json.dumps(
                    dict(socket=endpoint, runs=config, tasks=[x.question for x in TASKS]),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            end = time.monotonic() + 1800
            while (
                time.monotonic() < end
                and not (folder / "stop").exists()
                and any(not v.done for v in runs.values())
            ):
                srv.handle_request()
            pack, labels = blind_pack(folder)
            (folder / "assessment.json").write_text(
                json.dumps(pack, ensure_ascii=False, indent=1), encoding="utf8"
            )
            (folder / "match.json").write_text(json.dumps(labels), encoding="utf8")
            (folder / "scores.json").write_text(json.dumps(report(folder), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--cache", type=Path)
    p.add_argument("--copies", type=int, default=2)
    p.add_argument("--score", action="store_true")
    a = p.parse_args()
    if a.score:
        print(json.dumps(report(a.out), ensure_ascii=False, indent=2))
    else:
        if not a.cache or os.environ.get("HF_HUB_OFFLINE") != "1" or not 1 <= a.copies <= 10:
            p.error("Requires a complete offline cache, 1–10 replicas and HF_HUB_OFFLINE=1")
        serve(a.out, a.cache.resolve(), a.copies)
