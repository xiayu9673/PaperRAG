"""Rebuild all decisions from immutable structured receipts, validate the two quotations in Studio."""

from __future__ import annotations

import sys
from collections import Counter

from .dataset import ROOT, extract, studio, universe, write
from .native import shortlist
from .protocol import MODELS, RUNS, Session, encode, filehash, insist, read, sha, verify

TYPES = "VATCRU"


def ratio(n, d):
    return round(n / d, 5) if d else None


def outcome(client, s):
    files = sorted((ROOT / "runs").glob(f"{client}-r{s.rep}-{s.project}-{s.stage}-*.json"))
    attempts = []
    result = None
    for j, f in enumerate(files, 1):
        r = read(f)
        insist(r["attempt"] == j <= 2 and result is None)
        insist(
            r["project"] == s.project
            and r["rep"] == s.rep
            and r["client"] == client
            and r["model"] == MODELS[client]
        )
        insist(
            r["request"] == sha(encode(s.messages())) and r["stage"] == s.stage and r["selected"] == s.chosen
        )
        insist(s.unique() == r["units"] and r["chars"] == s.charcount())
        attempts.append({k: v for k, v in r.items() if k not in ("reply", "invalid_reply", "selected")})
        if r["status"] == "ok":
            result = s.normalize(r["reply"])
        if r.get("invalid_reply") is not None:
            try:
                s.normalize(r["invalid_reply"])
            except (TypeError, ValueError, KeyError):
                pass
            else:
                raise AssertionError("wrongly rejected receipt")
    return result, attempts


def evidence(project, link, decision, units, sources, ref):
    if decision[0] == "N":
        return None
    tag, left, right, why = decision
    endpoints = []
    for k, quote in zip(link.split("~"), [left, right], strict=True):
        u = units[k]
        src = sources[project, u["doc"]]
        original = src.unit(u["unit"])["text"]
        insist(original == u["text"] and src.project == project)
        start = original.find(quote)
        end = start + len(quote)
        ok = bool(quote.strip()) and start >= 0 and original.find(quote, start + 1) < 0
        span = ref["span"].get(k)
        endpoints.append(
            {
                "key": k,
                "quote": quote,
                "ok": ok,
                "start": start if ok else None,
                "stop": end if ok else None,
                "contains": (span in quote and ok) if span else None,
            }
        )
        if ok:
            record = src.selection(u["unit"], start, end)
            location = src.resolve(record, context=True)
            insist(location["valid"] and record["exact"] == quote)
            endpoints[-1]["location"] = location["location"]
    return dict(
        label=tag,
        why=why,
        ends=endpoints,
        valid=all(e["ok"] for e in endpoints),
        exact_focus=all(e["contains"] for e in endpoints),
    )


def evaluate(p, d, method, menu, decisions, attempts, sources):
    truth = d["gold"]
    units = d["units"]
    pairs = universe(units)
    insist(set(truth) <= set(pairs) and set(menu) <= set(pairs))
    complete = decisions is not None
    result = {}
    quotes = 0
    if complete:
        insist(set(menu) == set(decisions))
    for k in sorted(set(truth) | set(menu)):
        ref = truth.get(k, {"label": "N", "span": {}, "why": "未指定关联的背景对，需检查是否为漏标。"})
        value = (decisions or {}).get(k, ["N"])
        opinion = evidence(p, k, value, units, sources, ref)
        result[k] = dict(
            ref=ref["label"],
            preset=k in truth,
            considered=k in menu,
            processed=complete and k in menu,
            output=opinion,
            valid=opinion["label"] if opinion and opinion["valid"] else "N",
        )
        if opinion:
            quotes += sum(len(e["quote"]) for e in opinion["ends"])
    unique = set(i for r in attempts for i in r["units"])

    def total(k):
        return sum((r.get("usage") or {}).get(k) or 0 for r in attempts)

    return dict(
        p=p,
        method=method,
        total=len(pairs),
        complete=complete,
        rows=result,
        candidates=len(menu),
        work=dict(
            requests=len(attempts),
            bad=sum(r["status"] != "ok" for r in attempts),
            seconds=round(sum(r.get("seconds", 0) for r in attempts), 3),
            chars=sum(r["chars"] for r in attempts),
            unique=len(unique),
            text_total=sum(len(u["text"]) for u in units.values()),
            unique_chars=sum(len(units[k]["text"]) for k in unique),
            input=total("input_tokens"),
            output=total("output_tokens"),
            cache=total("cache_tokens"),
            usage_missing=sum(not r.get("usage") for r in attempts),
            quotes=quotes,
        ),
        attempts=attempts,
    )


def metrics(reports):
    if not reports:
        return None
    rows = [r for v in reports for r in v["rows"].values()]
    wanted = [r for r in rows if r["ref"] != "N"]
    findings = [r for r in rows if r["output"]]
    correct = [r for r in wanted if r["valid"] == r["ref"]]
    proposed = [r for r in wanted if r["considered"]]
    verified = [r for r in findings if r["output"]["valid"]]

    def linked(t):
        return [r for r in wanted if r["ref"] in t]

    by_label = {}
    for typ in TYPES:
        target = linked(typ)
        hit = sum(r["valid"] == typ for r in target)
        count = sum(r["output"]["label"] == typ for r in findings)
        by_label[typ] = dict(
            n=len(target),
            candidates=sum(r["considered"] for r in target),
            hit=hit,
            alerts=count,
            fp=count - hit,
            fn=len(target) - hit,
        )
    work = {k: round(sum(r["work"][k] for r in reports), 3) for k in reports[0]["work"]}
    good = len(correct)
    gold = len(wanted)
    sent = len(findings)
    return dict(
        n=gold,
        projects=len(reports),
        complete=sum(v["complete"] for v in reports),
        universe=sum(v["total"] for v in reports),
        candidates=sum(v["candidates"] for v in reports),
        proposed=len(proposed),
        alerts=sent,
        valid=len(verified),
        invalid=sent - len(verified),
        paired=sum(r["valid"] != "N" for r in wanted),
        tp=good,
        fn=gold - good,
        fp=sent - good,
        recall=ratio(good, gold),
        precision=ratio(good, sent),
        f1=ratio(2 * good, gold + sent),
        lost_before=gold - len(proposed),
        lost_after=len(proposed) - good,
        focus=sum(r["output"]["exact_focus"] for r in correct),
        critical=len(linked("TC")),
        critical_ok=sum(r["valid"] == r["ref"] for r in linked("TC")),
        critical_miss=sum(r["valid"] == "N" for r in linked("TC")),
        critical_fp=sum(r["valid"] in "TC" and r["ref"] != r["valid"] for r in rows),
        hard_n=sum(r["ref"] == "N" and r["preset"] for r in rows),
        hard_false=sum(r["ref"] == "N" and r["preset"] for r in verified),
        background_false=sum(not r["preset"] for r in verified),
        clean_false=sum(r["valid"] != "N" for v in reports if v["p"] == "08" for r in v["rows"].values()),
        by_label=by_label,
        work=work,
    )


def combine(agent, joint):
    # Exploratory re-use of two independently run arms. No oracle choosing a better label.
    union = {}
    abstain = 0
    for key in sorted(set(agent["rows"]) | set(joint["rows"])):
        l = agent["rows"].get(key)
        r = joint["rows"].get(key)
        base = l or r
        lv = l["valid"] if l else "N"
        rv = r["valid"] if r else "N"
        v = lv if rv == "N" else rv if lv == "N" or lv == rv else "?"
        abstain += int(v == "?")
        union[key] = [base["ref"], v]
    return dict(
        p=agent["p"],
        n=sum(t[0] != "N" for t in union.values()),
        hits=sum(a == b != "N" for a, b in union.values()),
        prompts=sum(b != "N" for a, b in union.values()),
        false=sum(a == "N" and b != "N" for a, b in union.values()),
        defer=abstain,
        missTC=sum(a in "TC" and b == "N" for a, b in union.values()),
    )


def build_report(partial=False):
    sealed = verify()
    insist(filehash(ROOT / "run.py") == sealed["runner"])
    native = read("native.json")
    results = {}
    scores = {}
    ceilings = {}
    explore = {}
    stable = {}
    with studio() as (_, core, data, sources):
        visible, ref, loc = extract(core, data, sources)
        assert (
            visible == read("inputs.json") and ref == read("reference.json") and loc == read("locations.json")
        )
        results["native"] = []
        for p, d in data.items():
            source = native["projects"][p]
            results["native"].append(
                evaluate(p, d, "native", source["menu"], source["verdicts"], [], sources)
            )
        for mode in ["lex", "vec", "score"]:
            for k in [1, 2, 3]:
                rows = []
                for p, d in data.items():
                    menu = shortlist(native["projects"][p]["features"], k, mode)
                    goals = {a: v for a, v in d["gold"].items() if v["label"] != "N"}
                    rows.append(
                        dict(
                            project=p,
                            n=len(menu),
                            covered=len(set(menu) & set(goals)),
                            total=len(goals),
                            missing=[x for x in goals if x not in menu],
                        )
                    )
                ceilings[mode + str(k)] = rows
        for client, rep, ns in RUNS:
            name = f"{client}-{rep}"
            ag = results[name + "-agent"] = []
            hy = results[name + "-joint"] = []
            combo = explore[name] = []
            for p0 in ns:
                p = f"{p0:02d}"
                stage = Session(p, rep, visible[p], "find")
                pick, receipts = outcome(client, stage)
                for k, links, prev, store in [
                    ("agent", pick, receipts, ag),
                    ("joint", native["projects"][p]["menu"], [], hy),
                ]:
                    if links == []:
                        declared, attempts = {}, []
                    elif links is None:
                        declared, attempts = None, []
                    else:
                        declared, attempts = outcome(client, Session(p, rep, visible[p], k, links))
                    if not partial and (
                        declared is None and (not attempts or attempts[-1]["status"] == "sent")
                    ):
                        raise ValueError("pending " + name + p + k)
                    store.append(evaluate(p, data[p], k, links or [], declared, prev + attempts, sources))
                if ag[-1]["complete"] and hy[-1]["complete"]:
                    combo.append(combine(ag[-1], hy[-1]))
        for src in sources.values():
            src.assert_current()
    for key, series in results.items():
        scores[key] = metrics(series)
        scores[key + "/stress"] = metrics([s for s in series if int(s["p"]) >= 5])
    for method in ["agent", "joint"]:
        count = Counter()
        for a, b in zip(results["codex-1-" + method], results["codex-2-" + method], strict=True):
            if not a["complete"] or not b["complete"]:
                continue
            for k in set(a["rows"]) | set(b["rows"]):
                x = a["rows"].get(k, {})
                y = b["rows"].get(k, {})
                count["menu_delta"] += x.get("considered", False) != y.get("considered", False)
                v = x.get("valid", "N")
                w = y.get("valid", "N")
                count["label_delta"] += v != w
                count["either"] += v != "N" or w != "N"
                count["both"] += v != "N" and w != "N"
        stable[method] = dict(count)
    return dict(results=results, scores=scores, ceilings=ceilings, combinations=explore, stability=stable)


def summary(obj):
    for k, r in obj["scores"].items():
        if k.endswith("/stress") and k.startswith("antigravity"):
            continue
        print(
            k,
            " ".join(
                f"{a}={r[a]}"
                for a in (
                    "complete",
                    "n",
                    "candidates",
                    "proposed",
                    "alerts",
                    "tp",
                    "fp",
                    "critical_ok",
                    "critical_fp",
                    "hard_false",
                    "background_false",
                    "invalid",
                    "focus",
                )
            ),
        )
    print(
        "candidate ceilings",
        [(a, sum(r["covered"] for r in d), sum(r["n"] for r in d)) for a, d in obj["ceilings"].items()],
    )


if __name__ == "__main__":
    partial = "--partial" in sys.argv
    result = build_report(partial)
    summary(result)
    if not partial and "--export" in sys.argv:
        write("scores.json", result)
