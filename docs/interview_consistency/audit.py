"""Independent read-only replay using only Python's standard library, not score.py or any provider."""

import ast
import json
import random
import re
from collections import Counter
from datetime import datetime
from hashlib import sha256
from itertools import combinations
from pathlib import Path

BASE = Path(__file__).resolve().parent


def once(items):
    d = dict(items)
    assert len(d) == len(items)
    return d


def read(f):
    return json.loads(f.read_text("utf8"), object_pairs_hook=once)


def hx(t):
    return sha256(t.encode("utf8")).hexdigest()


def filehash(f):
    return sha256(f.read_bytes()).hexdigest()


def dump(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def ordered(xs, key, r):
    order = sorted(xs)
    random.Random("interview-v1-" + key).shuffle(order)
    return order if r == 1 else list(reversed(order))


def prompt_strings():
    values = {}
    for st in ast.parse((BASE / "protocol.py").read_text("utf8")).body:
        if isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name):
            name = st.targets[0].id
            if name == "COMMON":
                values[name] = ast.literal_eval(st.value)
            if name in ("DISCOVER", "DECIDE"):
                assert isinstance(st.value, ast.BinOp) and st.value.left.id == "COMMON"
                values[name] = values["COMMON"] + ast.literal_eval(st.value.right)
    return values


def cases(folder, inputs):
    mapped = {}
    for ln in (folder / "cases.txt").read_text("utf8").splitlines():
        if ln.startswith("#"):
            p, title, difficulty, term = ln[1:].split("|")
            v = inputs[p]
            assert v["terms"] == [term.split(">")]
            units = {(u["doc"], u["text"]): i for i, u in v["units"].items()}
            assert len(units) == len(v["units"])
            pairs = mapped[p] = {"gold": {}, "topic": title, "level": difficulty}
            lines = []
            seen = set()

            def lookup(doc, text):
                key = units[doc, text.replace("[", "").replace("]", "")]
                seen.add(key)
                return key, re.findall(r"\[(.+?)\]", text)[0] if "[" in text else ""

            def insert(x, y, label, why):
                assert x[0] != y[0] and label in "VATCRUN"
                key = "~".join(sorted([x[0], y[0]]))
                assert key not in pairs["gold"]
                pairs["gold"][key] = {"label": label, "span": dict([x, y]), "why": why}
        elif ln.startswith("Z|"):
            _, doc, value = ln.split("|")
            lookup(doc, value)
        elif ln.startswith("+|"):
            _, n, doc, value, a, b, note = ln.split("|")
            z = lookup(doc, value)
            for t, code in zip(lines[int(n) - 1], (a, b), strict=True):
                insert(t, z, code, note)
        else:
            tag, docs, left, right, why = ln.split("|")
            a, b = lookup(docs[0], left), lookup(docs[1], right)
            lines.append((a, b))
            insert(a, b, tag, why)
    return mapped


def verify_records(folder, inputs, native, wide=False):
    prompts = prompt_strings()
    files = list((folder / "runs").glob("*.json")) + list((folder / "union" / "runs").glob("*.json"))
    if wide:
        files = [f for f in (BASE / "wide" / "runs").glob("*.json") if read(f)["project"] in inputs]
    observations = {}
    calls = Counter()
    requested = {}
    bad = []
    for file in sorted(files, key=lambda f: (read(f)["stage"] != "find", f.name)):
        v = read(file)
        p, r, m = v["project"], v["rep"], v["client"]
        job = v["stage"] if file.parent.parent.name != "union" else "union"
        units = inputs[p]["units"]
        token = m, r, p
        if wide:
            job = "wide"
        candidates = v["selected"]
        assert v["model"] == dict(codex="gpt-6.3-astra", antigravity="gemini-4-neon-high")[m]
        assert v.get("reported") in (None, v["model"])
        assert datetime.fromisoformat(v["end"]) >= datetime.fromisoformat(v["start"])
        payload = dict(terms=inputs[p]["terms"])
        if job == "find":
            payload["lines"] = [[i, units[i]["doc"], units[i]["text"]] for i in ordered(units, p, r)]
            assert candidates is None and sorted(units) == v["units"]
        else:
            native_set = set(native[p]["menu"])
            goal = (
                set(requested[token])
                if job == "agent"
                else native_set
                if job in ("joint", "wide")
                else native_set.union(requested[token])
            )
            if wide:
                f = native[p]["features"]
                goal = set()
                for unit in units:
                    opts = [key for key in f if unit in key.split("~")]
                    goal.update(sorted(opts, key=lambda x: (-f[x]["vec"], x))[:2])
                assert sorted(goal) == read(BASE / "wide/scope.json")["menus"][p]
            assert len(candidates) == len(goal) and set(candidates) == goal
            body = payload["pairs"] = []
            refs = {}
            for j, k in enumerate(ordered(candidates, p + "-pairs", r), 1):
                a, b = k.split("~")
                if (int(hx(p + k)[:4], 16) + r) % 2 == 1:
                    a, b = b, a
                q = "x%02d" % j
                refs[q] = (a, b)
                body.append([q, units[a]["doc"], units[a]["text"], units[b]["doc"], units[b]["text"]])
            assert set(v["units"]) == {i for pair in refs.values() for i in pair}
        req = [
            {"role": "system", "content": prompts["DISCOVER" if job == "find" else "DECIDE"]},
            {"role": "user", "content": dump(payload)},
        ]
        assert v["request"] == hx(dump(req)) and not re.search(
            "NOT_GRANTED|待移除占位|/private/|/Users/", dump(req)
        )
        assert v["chars"] == sum(
            len(x[2]) + (len(x[4]) if len(x) > 3 else 0) for x in payload.get("lines", payload.get("pairs"))
        )
        calls[m, v["status"]] += 1
        if v["status"] != "ok":
            bad.append(file.name)
            assert v["status"] == "invalid" and any(len(x) not in (1, 4) for x in v["invalid_reply"].values())
            continue
        answer = v["reply"]
        if job == "find":
            assert token not in requested and sorted(answer["seen"]) == sorted(units)
            pairs = ["~".join(sorted(k)) for k in answer["request_pairs"]]
            assert len(pairs) == len(set(pairs)) and len(pairs) <= len(units)
            requested[token] = pairs
        else:
            assert answer.keys() == refs.keys()
            k = token + (job,)
            assert k not in observations
            observations[k] = {}
            for name, item in answer.items():
                a, b = refs[name]
                key = "~".join(sorted((a, b)))
                if item == ["N"]:
                    observations[k][key] = ["N"]
                else:
                    label, x, y, note = item
                    assert label in ("V", "A", "T", "C", "R", "U") and note.strip()
                    observations[k][key] = [label, x, y, note] if a < b else [label, y, x, note]
    return observations, requested, calls, bad


def audit(folder):
    meta = read(folder / "frozen.json")
    for name, h in meta.get("sha", meta.get("files")).items():
        assert filehash(folder / name) == h
    if folder == BASE:
        assert meta["runner"] == filehash(folder / "run.py")
    else:
        assert meta["script"] == filehash(folder / "extra.py")
        assert meta["primary"] == read(BASE / "frozen.json")["stamp"]
    inputs = read(folder / "inputs.json")
    truth = cases(folder, inputs)
    assert truth == read(folder / "reference.json")
    loc = read(folder / "locations.json")
    native = read(folder / "native.json")["projects"]
    logs, picked, calls, bad = verify_records(folder, inputs, native)
    report = read(folder / "scores.json")
    scope = read(BASE / "wide/scope.json")
    assert scope["sha"] == filehash(BASE / "wide.py")
    assert scope["base" if folder == BASE else "extra"] == meta["stamp"]
    additional, _, extra, faults = verify_records(folder, inputs, native, True)
    assert not set(logs) & set(additional)
    logs.update(additional)
    calls.update(extra)
    bad.extend(faults)
    width = read(BASE / "wide/scores.json")
    for section in ("results", "scores"):
        report[section]["wide"] = width[section]["main" if folder == BASE else "dense"]
    assert len(loc) == sum(len(d["units"]) for d in inputs.values())
    assert len(logs) == sum(
        u["method"] != "native" and u["candidates"] > 0 for rr in report["results"].values() for u in rr
    )
    seen = set()
    ends = 0
    for branch, records in report["results"].items():
        stat = report["scores"][branch]
        c = Counter()
        for d in records:
            assert d["complete"]
            p = d["p"]
            units = inputs[p]["units"]
            gold = truth[p]["gold"]
            eligible = {
                "~".join(v)
                for v in combinations(sorted(units), 2)
                if units[v[0]]["doc"] != units[v[1]]["doc"] and any(units[i]["doc"] in "ABCD" for i in v)
            }
            assert gold.keys() <= eligible and native[p]["features"].keys() == eligible
            if branch == "native":
                answers = native[p]["verdicts"]
            else:
                who, rep, stage = branch.split("-") if "-" in branch else ("codex", "1", branch)
                lookup = who, int(rep), p, stage
                if lookup not in logs:
                    assert stage == "agent" and not picked[lookup[:3]]
                else:
                    seen.add(lookup)
                answers = logs.get(lookup, {})
            assert set(answers) <= eligible and set(d["rows"]) == set(gold) | set(answers)
            c["universe"] += len(eligible)
            c["candidates"] += len(answers)
            for key in eligible:
                gt = gold.get(key, {}).get("label", "N")
                answer = answers.get(key, ["N"])
                y = answer[0]
                c["n"] += gt != "N"
                c["alerts"] += y != "N"
                c["proposed"] += gt != "N" and key in answers
                c["critical"] += gt in "TC"
                if key not in d["rows"]:
                    continue
                saved = d["rows"][key]
                assert saved["ref"] == gt and saved["considered"] == (key in answers)
                if y == "N":
                    assert saved["output"] is None and saved["valid"] == "N"
                    continue
                out = saved["output"]
                assert out["label"] == y and out["why"] == answer[3]
                focus = True
                for i, snippet, e in zip(key.split("~"), answer[1:3], out["ends"], strict=True):
                    text = units[i]["text"]
                    occurrences = [m.start() for m in re.finditer("(?=" + re.escape(snippet) + ")", text)]
                    assert (
                        occurrences == [e["start"]] and text[e["start"] : e["stop"]] == e["quote"] == snippet
                    )
                    assert e["key"] == i and e["location"] == loc[p + "-" + i]["location"]
                    assert loc[p + "-" + i]["full_text_hash"] == hx(dump(text))
                    ends += 1
                    if key in gold:
                        focus &= gold[key]["span"][i] in snippet
                assert out["valid"] and y == saved["valid"]
                c["valid"] += 1
                c["tp"] += y == gt
                c["focus"] += y == gt and focus
                c["hard_false"] += gt == "N" and key in gold
                c["background_false"] += key not in gold
                c["critical_ok"] += gt in "TC" and y == gt
                c["critical_fp"] += y in "TC" and y != gt
        for metric in [
            "universe",
            "candidates",
            "alerts",
            "valid",
            "n",
            "tp",
            "proposed",
            "hard_false",
            "background_false",
            "critical",
            "critical_ok",
            "critical_fp",
            "focus",
        ]:
            assert c[metric] == stat[metric], (branch, metric, c[metric], stat[metric])
        assert c["alerts"] - c["tp"] == stat["fp"] and c["n"] - c["tp"] == stat["fn"]
    assert set(logs) == seen
    return {
        "panel": folder.name,
        "events": sum(calls.values()),
        "calls": {a + "/" + b: v for (a, b), v in calls.items()},
        "rejected": bad,
        "checked_endpoints": ends,
        "positions": len(loc),
    }


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("请启用断言")
    for root in [BASE, BASE / "dense"]:
        print(dump(audit(root)))
