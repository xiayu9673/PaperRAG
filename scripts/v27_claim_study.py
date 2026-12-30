"""Controlled local J1/J2/J3 and R1/R5/R6/R7 study. Only synthetic corpora.

Use python -m scripts.v27_claim_study serve --out NEW_DIR --cache knowledge_base/.cache.
Each participant gets just one generated instruction file. Never share the key
or the source fixture. An independent evaluator can use the shuffled blind pack.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import secrets
import shlex
import socketserver
import sys
import tempfile
import time
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from scripts.v27_claim_tasks import TASKS, corpus
from scripts.v27_route_tasks import TASKS as ROUTES, codebook

VERDICTS = ("支持", "仅部分支持", "反驳", "证据不足")
FLEX = ("text", "keyword", "semantic", "hybrid", "rank")
ALLOWED = {"J1": FLEX, "J2": (), "J3": (), "R1": ("text",), "R5": ("rank",), "R6": FLEX, "R7": ("keyword",)}
PROJECT = "研究样本"
SEED = 27051


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def lines(docs):
    return {
        f"{doc}:{i}": text
        for doc, body in docs.items()
        for i, text in enumerate(body.splitlines(), 1)
        if text.strip()
    }


def route_cases():
    cases = [
        dict(
            id=i,
            claim=t.question,
            required=[k + ":1" for k in ids],
            strongest=t.conclusion,
            change=t.caveat,
            counter=[],
            category="原题",
        )
        for i, (t, ids) in enumerate(zip(ROUTES, codebook(), strict=True), 1)
    ]
    for n, query in [
        (7, "榆湾渡口规定与六月早班实际刷卡是否完全相符？有无具体例外？"),
        (19, "竹岙热线八月工单上报情况和居民满意度可以画等号吗？注意短答与改口。"),
        (20, "鹭屿夜校首夜出勤如何？找出不利证据并判断转载的独立性。"),
        (28, "槐礁村堤巡当天的两场实际安排如何？核对档案代码再判断。"),
    ]:
        cases.append(dict(TASKS[n - 1], id=len(cases) + 1, claim=query))
    return cases


def plans():
    for rep in (1, 2):
        for arm in ("J1", "J2", "J3") if rep == 1 else ("J3", "J2", "J1"):
            yield arm, rep, TASKS[:6]
    for rep in (1, 2):
        for group in (TASKS[6:18], TASKS[18:]):
            for arm in ("J1", "J2", "J3") if rep == 1 else ("J3", "J2", "J1"):
                yield arm, rep, group
    for rep in (1, 2):
        for arm in ("R1", "R5", "R6", "R7") if rep == 1 else ("R7", "R6", "R5", "R1"):
            yield arm, rep, route_cases()


def direct_inputs(task, arm, rnd, raw):
    ids = set(task["required"])
    if arm == "J3":
        ids.update(task["distractors"])
    # Adjacent lines of long transcripts are displayed unchanged.
    for k in list(ids):
        doc, n = k.split(":")
        for i in (int(n) - 1, int(n) + 1):
            if f"{doc}:{i}" in raw:
                ids.add(f"{doc}:{i}")
    ids = sorted(ids)
    rnd.shuffle(ids)
    return {k: raw[k] for k in ids}


def plan_inputs(arm, rep, tasks, raw):
    rnd = random.Random(SEED + rep)
    values = []
    for t in tasks:
        row = dict(id=t["id"], question=t["claim"])
        if not ALLOWED[arm]:
            row["materials"] = direct_inputs(t, arm, rnd, raw)
        values.append(row)
    return values


def answer_ok(arm, tasks, answer):
    if not isinstance(answer, dict) or set(answer) != {str(t["id"]) for t in tasks}:
        return False
    for item in answer.values():
        if not isinstance(item, dict) or not isinstance(item.get("refs"), list):
            return False
        if not all(isinstance(x, str) and re.fullmatch(r"[FT]\d{2}:\d{1,3}", x) for x in item["refs"]):
            return False
        for k in ("text", "change") if arm.startswith("J") else ("text",):
            if not isinstance(item.get(k), str) or not 1 <= len(item[k]) <= 150:
                return False
        if arm.startswith("J") and item.get("verdict") not in VERDICTS:
            return False
    return True


class Session:
    def __init__(self, arm, rep, tasks, path, raw, count):
        self.arm, self.rep, self.tasks, self.path = arm, rep, tasks, path
        self.inputs = plan_inputs(arm, rep, tasks, raw)
        self.count = count
        self.limit = 1850 * len(tasks)
        self.cap = 4 * len(tasks)
        self.seconds = 45 * len(tasks)
        self.used = self.calls = 0
        self.started = None
        self.done = False

    def call(self, cmd, tool):
        if self.done:
            return {"error": "本次已交卷"}
        start = time.monotonic()
        if self.started is None and cmd != ["start"]:
            return {"error": "请先运行 start"}
        self.started = self.started or start
        if start - self.started > self.seconds:
            return {"error": "超时未交卷"}
        usage = self.count(cmd)
        if self.used + usage > self.limit:
            return {"error": "超预算", "left": self.limit - self.used}
        row = dict(method=cmd[0], action=cmd[:1], delivered={})
        if cmd == ["start"]:
            if self.used:
                return {"error": "题目已发放"}
            out = {"tasks": self.inputs}
            row["delivered"] = {k: v for item in self.inputs for k, v in item.get("materials", {}).items()}
        elif cmd[0] == "finish":
            try:
                answers = json.loads(cmd[1])
            except (ValueError, IndexError):
                answers = {}
            if answer_ok(self.arm, self.tasks, answers):
                row["answers"] = answers
                self.done = True
                out = {"submitted": True}
            else:
                out = {"format_error": "请核对题号、字段、判定、字数和出处格式。用原题号重新提交。"}
        else:
            if self.calls >= self.cap:
                return {"error": "请提交当前结果"}
            self.calls += 1
            row["action"] = cmd
            if not ALLOWED[self.arm] or cmd[0] not in (*ALLOWED[self.arm], "read", "catalog"):
                out = {"error": "此方法不在本次开放范围内"}
            else:
                out, meta = tool(cmd)
                row["stats"] = meta
            if self.used + usage + self.count(out) > self.limit - 235 * len(self.tasks):
                out = {"error": "保留作答额度，未交付本次结果"}
            row["delivered"] = out.get("lines", {})
        self.used += usage + self.count(out)
        end = time.monotonic()
        row.update(
            elapsed=round(end - self.started, 4),
            handler=round(end - start, 4),
            used=self.used,
            response=out if "lines" not in out else {"total": out.get("total")},
        )
        with self.path.open("a", encoding="utf8") as f:
            print(json.dumps(row, ensure_ascii=False), file=f)
        return dict(out, left=self.limit - self.used, calls_left=self.cap - self.calls)


class StudyTools:
    """Only expose rows from scoped, version-checked MCP results or explicit reads."""

    def __init__(self, engine):
        from paper_rag import mcp_server

        self.engine = engine
        self.docs = corpus()
        self.raw = lines(self.docs)
        reg = mcp_server.create_server(PROJECT)._tool_manager.list_tools()
        self.search = next(t.fn for t in reg if t.name == "search_primary")
        self.versions = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in self.docs.items()}
        self.clock = Counter()

    def check(self, doc):
        if doc not in self.docs:
            raise ValueError("文件不在合成样本中")
        target = self.engine.config.primary_dir / PROJECT / (doc + ".txt")
        if hashlib.sha256(target.read_bytes()).hexdigest() != self.versions[doc]:
            raise ValueError("样本变更")

    def trace(self, sql):
        low = " ".join(sql.lower().split())
        if "chunks_fts match " in low:
            self.clock["fts"] += 1
        if low.startswith("select c.chunk_id") and "order by c.doc_id asc, c.chunk_index asc" in low:
            self.clock["fallback"] += 1

    def __call__(self, cmd):
        from paper_rag import indexer

        kind = cmd[0]
        if kind == "catalog":
            return {"files": sorted(self.docs)}, {}
        if kind == "read":
            hits = {}
            for source in cmd[1:4]:
                doc, _, pos = source.partition(":")
                self.check(doc)
                body = self.docs[doc].splitlines()
                lo = int(pos) if pos else 1
                if lo < 1 or lo > len(body):
                    raise ValueError("无对应行")
                for n in range(lo, min(lo + 4, len(body) + 1)):
                    hits[f"{doc}:{n}"] = body[n - 1]
            return {"lines": hits}, {}
        if len(cmd) not in (2, 3) or not cmd[1].strip() or len(cmd[1]) > 180:
            raise ValueError("请给一条查询")
        offset = int(cmd[2]) if len(cmd) == 3 else 0
        if not 0 <= offset <= 44:
            raise ValueError("偏移范围为 0 至 44")
        kwargs = dict(query=cmd[1], edition="original", max_bytes=60000)
        if kind == "text":
            kwargs["mode"] = "literal"
        else:
            kwargs.update(
                mode="hybrid" if kind == "rank" else kind,
                top_k=6 + offset,
                rerank=kind == "rank",
                group_by_source=False,
            )
        self.clock.clear()
        db = self.engine.primary_store._conn
        db.set_trace_callback(self.trace)
        try:
            with (
                patch.object(indexer, "_call_embed_query", wraps=indexer._call_embed_query) as embedding,
                patch.object(indexer, "_call_rerank_score", wraps=indexer._call_rerank_score) as scoring,
            ):
                data = json.loads(self.search(**kwargs))
                self.clock.update(vector=embedding.call_count, rerank=scoring.call_count)
        finally:
            db.set_trace_callback(None)
        if kind in ("keyword", "text") and (self.clock["vector"] or self.clock["rerank"]):
            raise RuntimeError("路径混入模型")
        if "hits" not in data:
            raise RuntimeError(str(data.get("error", "MCP 未完成")))
        hits = {}
        # Literal offsets and ranked chunk labels are mapped back to the
        # exact, untrimmed synthetic lines. Never manufacture a quoted span.
        for h in data["hits"][offset : offset + 6]:
            doc = Path(h["relative_path"]).stem
            self.check(doc)
            text = self.docs[doc]
            if "line_start" in h:
                lo, hi = h["line_start"], h["line_end"]
            else:
                nums = re.findall(r"\d+", h["location"])
                lo, hi = (int(nums[0]), int(nums[-1])) if nums else (1, 1)
                if len(text.splitlines()) > 1 and not nums:
                    raise ValueError("缺行号")
            for n in range(lo, hi + 1):
                key = f"{doc}:{n}"
                if key in self.raw:
                    hits[key] = self.raw[key]
        return dict(
            lines=hits,
            total=data["total"],
            more=bool(data.get("next_cursor"))
            or data["total"] > offset + 6
            or (kind != "text" and len(data["hits"]) == offset + 6),
        ), dict(self.clock)


def instructions(which, session):
    methods = {
        "text": "连续正文逐字匹配",
        "keyword": "分词关键词排序（允许自行使用相关词、同义词、缩写或译词）",
        "semantic": "向量语义",
        "hybrid": "关键词与向量混合",
        "rank": "混合加精排",
    }
    common = f"""这是一项独立、虚构的学术资料研究。只通过以下本地命令查询你被分配的材料。不要读取其他文件、任务、日志、工具定义、资料库、网络，不得委派或改动文件。每个文件代号对应固定稿本，冒号后为行号，例如 F01:1。
通过 functions.exec 用 tools.exec_command 调用以下命令。最先运行
{which} start
从首次调用起 {session.seconds} 秒内完成。可见工具输入、返回和答案共限 {session.limit} 个本地分词单位，剩余量见 left。每项只引与你判断有关的实际取得的材料，允许保留证据分歧，找不到可靠出处不能猜造。
"""
    if ALLOWED[session.arm]:
        common += f"""
你可以自主决定检索顺序、查询语言和改写、扩词、缩写、译词，或按需读原文。可用检索方法为 {"，".join(f"{v}（{methods[v]}）" for v in ALLOWED[session.arm])}。
{which} 方法 '查询文字'
每次返回最多6个命中片段所在行。重复行合并，total为该次选取的范围，more表示可以试着续查，排名限定在最多50个片段。可在查询末尾空格加偏移数字6或12等。另可用 {which} catalog 看文件代号，{which} read F01:1 F02:1 从指定行起读4行（一次最多3份）。共可检索或查阅 {session.cap} 次。不必用满额度，可把几条命令放入一次调用中。
"""
    else:
        common += (
            "\n请仅按 start 提供的各题材料判断，当前不开放额外查询。先后次序不代表其用途或权威程度。\n"
        )
    if session.arm.startswith("J"):
        common += """\n逐题审核研究主张。verdict 选 支持、仅部分支持、反驳、证据不足 之一。若有直接相反事实使关键陈述不成立选反驳。部分独立子判断成立、延伸判断未证实选仅部分支持。若无法确定核心事实选证据不足。text 写可入论文的最强有据陈述，含重要限定或反例。change 写何种可核查的新信息会改变判定。每字段不超过150字。"""
        example = {"verdict": "证据不足", "refs": ["F01:1"], "text": "……", "change": "……"}
    else:
        common += """\n逐题回答研究问题。text 写简要结论、必要事实和适用边界，每条不超过150字。"""
        example = {"refs": ["F01:1"], "text": "……"}
    return (
        common
        + f"""
最终用一次命令交卷，单引号内为包含所有题的严格 JSON 对象，沿用实际题号。refs 为你用到的来源行编号数组（如 F01:1），无出处可用空数组。每个题号为字符串键，值参考以下格式，示例只含首题，提交时须包含全部题目。
{which} finish '{json.dumps({str(session.tasks[0]["id"]): example}, ensure_ascii=False)}'
看到 submitted 为 true 即成功。若报错核对后可再次提交。最终只向主会话报告交卷是否成功。
"""
    )


def serve(folder, cache):
    if os.environ.get("HF_HUB_OFFLINE") != "1":
        raise RuntimeError("offline only")
    from tokenizers import Tokenizer
    from scripts.evaluate_v27_research import engine_for, local_mcp

    folder.mkdir(exist_ok=False, parents=True, mode=0o700)
    tok = Tokenizer.from_file(str(cache / "qwen3-onnx" / "tokenizer.json"))

    def count(x):
        return len(tok.encode(json.dumps(x, ensure_ascii=False), add_special_tokens=False).ids)

    with ExitStack() as stack:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp")))
        eng = stack.enter_context(closing(engine_for(tmp, cache)))
        root = eng.config.primary_dir / PROJECT
        root.mkdir()
        docs = corpus()
        for k, text in docs.items():
            (root / (k + ".txt")).write_bytes(text.encode())
        start = time.monotonic()
        sync = eng.sync_primary()
        if sync.errors:
            raise RuntimeError(sync.errors)
        db = eng.primary_store._conn
        meta = dict(
            initial_sync_s=time.monotonic() - start,
            doc_count=len(docs),
            versions={k: hashlib.sha256(t.encode()).hexdigest() for k, t in docs.items()},
            fixture=digest([docs, TASKS, route_cases()]),
            tools=digest(Path(__file__).read_text()),
        )
        meta["vector_bytes"] = db.execute("SELECT sum(length(embedding)) FROM chunks").fetchone()[0]
        meta["fts_bytes"] = db.execute(
            "SELECT sum(pgsize) FROM dbstat WHERE name LIKE 'chunks_fts%'"
        ).fetchone()[0]
        # Rebuild one synthetic index record then restore original bytes. No personal files.
        sample = next(iter(docs))
        delta = []
        for body in (docs[sample] + " 对照", docs[sample]):
            (root / (sample + ".txt")).write_bytes(body.encode())
            tick = time.monotonic()
            if eng.sync_primary().errors:
                raise RuntimeError("incremental sync failed")
            delta.append(round(time.monotonic() - tick, 5))
        meta["one_file_sync_s"] = delta
        stack.enter_context(local_mcp(eng))
        os.environ["PAPER_RAG_MCP_READ_ONLY"] = "1"
        tools = StudyTools(eng)
        for method in FLEX:
            output, stats = tools([method, "榆湾渡口"])
            assert output["lines"], (method, output)
        per_round = {}
        runs = []
        endpoint = str(tmp / "study.sock")
        client = Path(__file__).with_name("v27_trial_client.py").resolve()
        if not client.exists():
            raise RuntimeError(client)
        for i, (arm, rep, tasks) in enumerate(plans(), 1):
            label = secrets.token_hex(5)
            key = secrets.token_hex(15)
            session = Session(arm, rep, tasks, folder / (label + ".jsonl"), tools.raw, count)
            per_round[key] = session
            if count(session.inputs) > session.limit - 250 * len(tasks):
                raise RuntimeError("truncated inputs")
            runs.append(
                dict(
                    order=i,
                    label=label,
                    arm=arm,
                    rep=rep,
                    ids=[t["id"] for t in tasks],
                    input_digest=digest(session.inputs),
                    visible_budget=session.limit,
                )
            )
            script = (folder / str(i)).resolve()
            script.write_text(
                "#!/bin/sh\nexec "
                + shlex.join([sys.executable, "-I", str(client), endpoint, key])
                + ' "$@"\n'
            )
            script.chmod(0o700)
            (folder / f"{i}.txt").write_text(instructions(script, session), encoding="utf8")

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    key, cmd = json.loads(self.rfile.readline(32000))
                    answer = per_round[key].call(cmd, tools)
                except Exception as e:
                    answer = dict(error=type(e).__name__)
                self.wfile.write(json.dumps(answer, ensure_ascii=False).encode() + b"\n")

        with socketserver.UnixStreamServer(endpoint, Handler) as srv:
            srv.timeout = 1
            save(folder / "index.json", dict(**meta, runs=runs))
            end = time.monotonic() + 5400
            while (
                time.monotonic() < end
                and not (folder / "stop").exists()
                and any(not v.done for v in per_round.values())
            ):
                srv.handle_request()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("serve",))
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--cache", required=True, type=Path)
    args = p.parse_args()
    serve(args.out.resolve(), args.cache.resolve())
