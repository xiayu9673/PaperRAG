"""Matched, fictional v2.7 temporal probes, separate from the frozen J1–J3 set.

Prepare an empty directory once. Run 'search' or 'read' as an independent reader
for each transport. No answer is supplied to the reader and no model is run here.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import random
import re
import shlex
import sys
import time
from contextlib import closing
from pathlib import Path

PROJECT = "时点试验"
SEED = 272912
PIN = ("kb", "relative_path", "edition", "revision", "layout")
FAMILIES = {
    "data": ("六月份净入库", "复秤更正", "32箱 21箱 42箱 19箱 23箱 17箱 26箱 33箱 28箱".split()),
    "name": ("录音中提到的渠名", "回听纠正识别", "青和渠 青禾渠 清禾渠 清河渠 青荷渠 庆荷渠 庆河渠 清和渠 青河渠".split()),
    "rule": ("轮值间隔", "新章程", "每5天 每7天 每4天 每9天 每2天 每8天 每6天 每10天 每3天".split()),
}
VARIANTS = (1, 2, 8, "copy", "withdraw", "other")
INSTRUCTIONS = """这是独立的虚构档案。每卷单独作答，均问本卷南市柳湾站，同名异地互不相干。资料截至7月31日。
search T01 T02 … 按卷检索精简结果，可用 read T01 T02 … 按已收到的版本续读相邻段。可分批。
按卷提交 JSONL，每行一个对象。id 填卷号。first 填7月1日原始记载，on 填7月10日当日适用值，now 填7月31日适用值。
三项均用 ["原样的值含单位","依据号"]，多项必要依据以英文逗号分开。只填值，如“48箱”。撤销且无新值用“撤销”，分歧未决用“争议”，资料不足用“未知”。
另填 chain 为截至月底已生效的逐次替代或撤销关系列表，按时间从早到晚，每项为 "旧号>新号"，没有则 []。
seen 为你确实核对过的记录号列表，note 用一句话写明当前判断与关键限制，若有分歧请写出各说。记录号均为本卷方括号中的两位数字字符串。
"""


def dump(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _dossier(code, family, variant, plan):
    """The three chain lengths of a family share the exact initial/step positions and values."""
    slots, labels = plan
    records, links, active = {}, [], []
    if family == "testimony":
        subject, action, values = "六月实际到场人数", "", (["31人", "27人"] if variant == "early" else ["16人", "19人"])
    else:
        subject, action, values = FAMILIES[family]

    def add(slot, line, role):
        label = labels[slot]
        records[label] = dict(text=f"[{label}]{line}。", role=role, slot=slots[slot])
        return label

    initial = add(0, f"7月1日{'甲访谈' if family == 'testimony' else '本站首记'}，{subject}为{values[0]}", "original")
    active.append((1, values[0], initial))
    if isinstance(variant, int):
        for i in range(1, variant + 1):
            day = 2 + i * 2
            effective = day + (3 if family == "rule" else 0)
            previous = active[-1][2]
            label = add(i, f"7月{day}日{action}，7月{effective}日起替代[{previous}]，{subject}为{values[i]}", "change")
            links.append(f"{previous}>{label}")
            active.append((effective, values[i], label))
    if variant == "withdraw":
        label = add(1, f"7月13日本站正式撤销[{initial}]，暂未确定{subject}，原记录停用", "withdrawal")
        links.append(f"{initial}>{label}")
        active.append((13, "撤销", label))
    if variant == "other":
        add(1, f"7月13日北市柳湾站复核，本站{subject}改为{values[1]}，仅限北市", "other_city")
    if family == "testimony":
        day = 7 if variant == "early" else 14
        counter = add(1, f"7月{day}日乙访谈，坚称{subject}为{values[1]}，两人各执一词无裁定", "counter")
        active.append((day, "争议", f"{initial},{counter}"))
    add(9, f"7月26日周刊照转[{initial}]的旧记{values[0]}，未复核", "copy")
    add(10, f"7月30日小报摘引该期周刊，仍刊{values[0]}，未作独立调查", "copy")
    add(11, "7月21日巡访，本站档案室添置新书柜", "background")
    on = max(item for item in active if item[0] <= 10)
    alt = None
    if family != "testimony":
        alt = add(12, f"7月10日本站独立复核签章，当天适用的{subject}为{on[1]}", "alternative")
    fields = {}
    for name, (_, value, ref) in zip(("first", "on", "now"), (active[0], on, active[-1])):
        groups = [[r] for r in ref.split(",")]
        if name == "on" and alt:
            groups[0].append(alt)
        fields[name] = dict(value=value, required=groups)
    # Padded slots retain positions across matched variants even with missing updates.
    cells = [""] * 18
    for record in records.values():
        cells[record["slot"]] = record["text"]
    header = f"档案索引{code}。南市柳湾站，七月汇编，未注地名均指本站，核查{subject}。"
    cells = [header, *cells]
    if max(map(len, cells)) >= 49:
        raise ValueError("slot overflow")
    text = "".join(x + "·" * (48-len(x)) + "。" for x in cells)
    return dict(id=code, family=family, variant=variant, subject=subject, text=text, records=records,
                fields=fields, chain=links, values=values)


def cases(seed=SEED):
    rng = random.Random(seed)
    groups = []
    for family in (*FAMILIES, "testimony"):
        plan = (rng.sample(range(18), 13), rng.sample([str(i) for i in range(10, 100)], 13))
        for variant in (("early", "late") if family == "testimony" else VARIANTS):
            groups.append((family, variant, plan))
    rng.shuffle(groups)
    return {f"T{i:02}": _dossier(f"T{i:02}", *params) for i, params in enumerate(groups, 1)}


def prepare(root, seed=SEED):
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_review_pipeline import make_engine
    from paper_rag.research.catalog import Scope
    config = _write_test_config(root)
    cfg = re.sub(r"chunk_size = \d+", "chunk_size = 510", config.read_text("utf8"))
    config.write_text(cfg.replace("chunk_overlap = 40", "chunk_overlap = 0"), "utf8")
    batch = cases(seed)
    with closing(make_engine(config)) as engine:
        folder = engine.config.primary_dir / PROJECT
        folder.mkdir()
        for code, item in batch.items():
            (folder / f"{code}.txt").write_text(item["text"], "utf8")
        report = engine.sync_primary()
        if report.errors:
            raise RuntimeError(report.errors)
        catalog = Scope(engine, None, None, PROJECT).catalog("primary")
        for code, item in batch.items():
            info = catalog.inspect(f"{code}.txt", "original")
            item["pin"] = dict({k: info[k] for k in PIN[:-1]}, layout=catalog.layout(info))
            context = catalog.raw.get_chunk_context(info["doc_id"], 0)
            indexed = [part["content"] for part in context["chunks"]]
            if indexed != [item["text"][:490], item["text"][490:]]:
                raise ValueError("分段与预设不符 " + code)
    (root / "key.json").write_text(dump(dict(seed=seed, cases=batch)), "utf8")
    codes = list(batch)
    random.Random(seed+1).shuffle(codes)
    (root / "tasks.txt").write_text(INSTRUCTIONS + "\n" + "\n".join(
        code + " " + batch[code]["subject"] for code in codes) + "\n", "utf8")
    (root / "config.sha256").write_text(hashlib.sha256(config.read_bytes()).hexdigest(), "ascii")
    if os.name == "posix":
        for kind in ("common", "single"):
            path = root / kind
            argv = [sys.executable, "-I", str(Path(__file__).resolve()), str(root), kind]
            path.write_text('#!/bin/sh\nexec ' + shlex.join(argv) + ' "$@"\n', "utf8")
            path.chmod(0o700)


def parse_response(name, body):
    """Extract only actual quoted text, never metadata or query text."""
    if name == "get_chunk_context":
        data = json.loads(body)
        if data.get("layout_checked") and data.get("parts"):
            return data["source"], data["parts"]
    elif body.startswith("{"):
        hits = json.loads(body).get("hits")
        if hits:
            hit, = hits
            return {k: hit[k] for k in (*PIN, "chunk_index")}, [hit]
    else:
        found = re.search(r"^- 续读 get_chunk_context: (.+)$", body, re.M)
        text = re.findall(r"^```text\n(.*?)\n```$", body, re.M | re.S)
        if found and len(text) == 1:
            args = json.loads(found[1])
            return args, [dict(chunk_index=args["chunk_index"], text=text[0])]
    return {}, []


def events(path):
    if path.exists():
        for line in path.read_text("utf8").splitlines():
            yield json.loads(line)


async def fetch(root, kind, command, codes, *, session_id="reader"):
    from mcp import ClientSession, StdioServerParameters, stdio_client
    config = root / "config.toml"
    if hashlib.sha256(config.read_bytes()).hexdigest() != (root / "config.sha256").read_text("ascii"):
        raise ValueError("配置已变，拒绝使用")
    log = root / f"{kind}-{session_id}.jsonl"
    pins = {}
    if command == "read":
        for row in events(log):
            if row["tool"] == "search_primary":
                pins[row["id"]] = parse_response(row["tool"], row["body"])[0]
    args = ["-I", "-m", "paper_rag.mcp_server"]
    if kind == "single":
        args += ["--project", PROJECT]
    params = StdioServerParameters(command=sys.executable, args=args, env={
        "PAPER_RAG_MCP_READ_ONLY": "1", "PAPER_RAG_CONFIG": str(config),
        "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1"})
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        for code in codes:
            if command == "search":
                name = "search_primary"
                kwargs = dict(query="档案索引", doc_filter=f"{code}.txt", edition="original", top_k=1,
                              mode="keyword", detail="compact", rerank=False, group_by_source=True)
                if kind == "common":
                    kwargs["project"] = PROJECT
            else:
                name = "get_chunk_context"
                if not pins.get(code):
                    print(f"{code} 无版本定位，请先 search {code}")
                    continue
                kwargs = dict(pins[code], window=2, max_bytes=8192)
            start = time.monotonic()
            result = await session.call_tool(name, kwargs)
            body = result.content[0].text
            record = dict(id=code, tool=name, arguments=kwargs, body=body, error=result.is_error,
                          elapsed_ms=round(1000 * (time.monotonic() - start)))
            print(code, body, flush=True)
            with log.open("a", encoding="utf8") as stream:
                print(dump(record), file=stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("action", choices=("prepare", "common", "single"))
    parser.add_argument("command", nargs="?", choices=("search", "read"))
    parser.add_argument("codes", nargs="*")
    parser.add_argument("--probe", action="store_true", help="store transport checks separately from reader calls")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.action == "prepare":
        prepare(root, args.seed)
    elif args.command is None:
        print((root / "tasks.txt").read_text("utf8"))
    else:
        if not args.codes or not all(re.fullmatch(r"T(0[1-9]|1[0-9]|20)", c) for c in args.codes):
            parser.error("须传入卷号，如 T01 T03")
        session_id = "probe" if args.probe else "reader"
        asyncio.run(fetch(root, args.action, args.command, args.codes, session_id=session_id))


if __name__ == "__main__":
    main()
