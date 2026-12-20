"""Post-hoc diagnostic. Perfect mention boundaries & types are supplied; links are never supplied."""

import asyncio
import json
import re
import sys
import time
from collections import Counter
from types import SimpleNamespace

from .experiment import COMMON, MODELS, check, fingerprint, runfile, unique
from .fixtures import HERE, corpus, write
from .native import features, local
from .score import evaluate, positions

PROMPT = (
    COMMON
    + """
这里已给出全部敏感处的占位符，只有 〔人数字〕 是需要分配代号的人名或人称，其他内容不可改。人物表给出每一处编号及其原始写法的等值组，同组也可能指不同人。阅读全文，判断哪些编号指同一人。只返回以人物表的占位符为键、代号为值的 JSON。格式举例 {"〔人1〕":"P1","〔人2〕":"P2"}。请勿输出其他键。"""
)


def make(name):
    docs, labels = corpus()[name]
    found = {k: [] for k in docs}
    for k, a, b, t in labels:
        if t != "K":
            found[k].append([a, b, t[0]])
    rows = {}
    table = {}
    refs = {}
    visible = set()
    items = features(docs, found)
    for k, s in docs.items():
        chunks = []
        i = 0
        for m, (key, a, b, t, w, _) in items.items():
            if k != key:
                continue
            mark = "〔" + ("人" if t == "P" else "遮") + m[1:]
            chunks.extend([s[i:a], mark])
            visible.update((k, j) for j in range(i, a))
            if t == "P":
                table[mark] = w
                refs[mark] = (k, a, b)
            i = b
        rows[k] = "".join(chunks) + s[i:]
        visible.update((k, j) for j in range(i, len(s)))
    assert not any(visible & positions(x) for x in labels if x[3] != "K")
    messages = [
        dict(role="system", content=PROMPT),
        dict(
            role="user",
            content=json.dumps(dict(rows=rows, table=table), ensure_ascii=False, separators=(",", ":")),
        ),
    ]
    return messages, refs, found


def parse(name, raw):
    _, refs, found = make(name)
    r = raw.strip()
    fence = chr(96) * 3
    if r.startswith(fence) and r.endswith(fence):
        r = r[3:-3].removeprefix("json").strip()
    ans = json.loads(r, object_pairs_hook=unique)
    check(isinstance(ans, dict) and set(ans) == set(refs))
    check(all(isinstance(v, str) and re.fullmatch(r"P[1-9]\d{0,3}", v) for v in ans.values()))
    return [(*ref, ans[m]) for m, ref in refs.items()] + [
        (k, a, b, t) for k, l in found.items() for a, b, t in l if t != "P"
    ]


async def live():
    from paper_rag.review_eval import transport

    client = "codex"
    driver = transport.resolve(None, client, MODELS[client])
    for name in corpus():
        path = runfile(client, "Z", name)
        if path.exists():
            continue
        msgs = make(name)[0]
        trials = []
        for n in range(2):
            t = time.monotonic()
            item = {}
            try:
                r, meta = await asyncio.wait_for(
                    transport.deliver(driver, SimpleNamespace(messages=lambda: msgs), None), 230
                )
                item.update(raw=r, reported=meta.get("reported"))
                parse(name, r)
                item["status"] = "ok"
            except Exception as exc:
                item.update(status="invalid" if "raw" in item else "transport", type=type(exc).__name__)
            item["sec"] = round(time.monotonic() - t, 2)
            print(name, n + 1, item["status"], item["sec"], flush=True)
            trials.append(item)
            if item["status"] == "ok":
                break
        write(
            path,
            dict(
                client=client,
                project=name,
                arm="Z",
                requested=MODELS[client],
                sha256=fingerprint(msgs),
                attempts=trials,
            ),
        )


def replay():
    total = {"local": Counter(), "agent": Counter()}
    details = {}
    for name, (docs, _) in corpus().items():
        messages, refs, found = make(name)
        r = json.loads(runfile("codex", "Z", name).read_bytes())
        assert (
            r["sha256"] == fingerprint(messages)
            and r["project"] == name
            and r["requested"] == MODELS["codex"]
        )
        assert len(r["attempts"]) in (1, 2)
        assert all(a["status"] != "ok" for a in r["attempts"][:-1])
        last = r["attempts"][-1]
        base = local(found, docs)
        choice = parse(name, last["raw"]) if last["status"] == "ok" else base
        details[name] = {}
        for k, sp in (("local", base), ("agent", choice)):
            score, errors = evaluate(name, sp)
            if k == "agent":
                score["valid"] += int(last["status"] == "ok")
                score["sec"] += sum(a["sec"] for a in r["attempts"])
                score["attempts"] += len(r["attempts"])
            total[k].update(score)
            details[name][k] = dict(counts=score, issues=errors)
    return dict(totals=total, projects=details)


if __name__ == "__main__":
    if sys.argv[1:] == ["--synthetic-only"]:
        asyncio.run(live())
    elif not sys.argv[1:]:
        result = replay()
        print(result["totals"])
        write(HERE / "ceiling.json", result)
    else:
        raise SystemExit("Invalid mode")
