"""Verify requests and parse archived, synthetic-only receipts, without calling a client."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from docs.interview_retrieval import agent_trial as trial
from docs.interview_retrieval import confirm, stretch
from docs.interview_retrieval.fixture import ROOT, build
from docs.interview_retrieval.score import model_rows
from docs.interview_semantics.long_review.corpus import cases, plans

from .cards import HERE, cards


@dataclass(frozen=True)
class Opinion:
    label: str
    picks: tuple[str, ...]
    gap: tuple[str, str] = ("-", "-")


@dataclass(frozen=True)
class Given:
    snapshot: dict
    pair: tuple[str, str]
    menu: tuple[str, ...]


@dataclass(frozen=True)
class Entry:
    suite: str
    name: str
    family: str
    given: Given
    gold: Opinion
    readings: dict[str, Opinion]


def prompt_case(shown):
    sources = {}
    units = {}
    for i, side in enumerate("LR"):
        is_policy = shown["media"][i] == "规"
        sources[side] = dict(
            edition="policy" if is_policy else "original",
            group="" if is_policy else side,
            date="",
            units=[side],
            rev="fictional",
            terms=[],
        )
        units[side] = dict(source=side, unit=0, text=shown["primary"][i])
    for uid, (side, line) in shown["rows"].items():
        s = sources[side]["units"]
        units[uid] = dict(source=side, unit=len(s), text=line)
        s.append(uid)
    return Given(dict(sources=sources, units=units, terms=False), ("L", "R"), tuple(shown["rows"]))


def novel():
    receipt = (HERE / "agent.tsv").read_bytes()
    if (
        hashlib.sha256(receipt).hexdigest()
        != "bba3057aa8cf18caf4a1e43ccc755f6ea16c6621f820bc94688549fd73821c96"
    ):
        raise ValueError("receipt changed")
    result = {}
    for line in receipt.decode().splitlines():
        if not line or line.startswith("#"):
            continue
        k, y, ids, g, why = line.split("|")
        assert k not in result and len(why) > 4 and y in {"C", "T", "R", "N", "U"}
        assert (g == "-") == (y != "U")
        result[k] = Opinion(y, tuple(ids), ("-", "-") if g == "-" else (g[:1], g[1:]))
    deck = cards()
    assert deck.keys() == result.keys()
    for k, (shown, truth) in deck.items():
        yield Entry(
            "contrast",
            k,
            truth["code"][0],
            prompt_case(shown),
            Opinion(truth["label"], tuple(shown["rows"]), tuple(truth["gap"])),
            {"equal": result[k]},
        )


def main_trial(costs):
    rows = {}
    for arm in ("full", "even", "search"):
        answers, costs["main/" + arm] = model_rows("codex", arm, trial.PANEL_ORDER)
        assert len(answers) == 64
        rows[arm] = {(v["task"], v["key"]): v for v in answers}
    for task in trial.PANEL_ORDER:
        snap, pairs, _, _, targets = build(*task)
        for k, e in pairs.items():
            p = targets[k]
            responses = {
                arm: Opinion(a["label"], tuple(a["picked"]), tuple(a["said"]))
                for arm in rows
                for a in [rows[arm][task, k]]
            }
            menu = tuple(rows["even"][task, k]["pool"])
            yield Entry(
                "main",
                task + "/" + k,
                k[0],
                Given(snap, tuple(e), menu),
                Opinion(p["label"], tuple(p["wanted"]), tuple(p["gap"])),
                responses,
            )


def last_answer(path, messages, costs, name):
    data = json.loads(path.read_bytes())
    trial.check(trial.digest(messages) == data["sha"])
    trial.check(data.get("model", data.get("requested")) == trial.CLIENTS["codex"])
    bucket = costs.setdefault(name, dict(requests=0, chars=0, seconds=0.0, reported=0))
    for res in data["attempts"]:
        bucket["requests"] += 1
        bucket["chars"] += len(messages[1]["content"])
        bucket["seconds"] = round(bucket["seconds"] + res["sec"], 3)
        bucket["reported"] += bool(res.get("reported"))
    last = data["attempts"][-1]
    trial.check(last["status"] == "ok")
    return last["raw"]


def transfer(costs):
    for site in "EF":
        snap, pairs, aliases, mapping, targets = confirm.material(site)
        rev = {v: k for k, v in aliases.items()}
        readings = {k: {} for k in pairs}
        menus = {}
        for arm in ("full", "even"):
            m, options = confirm.message(site, arm)
            raw = last_answer(confirm.path(site, arm), m, costs, "transfer/" + arm)
            answers = trial.parse(raw, arm, options)
            for n, k in mapping.items():
                label, ids, side, field = answers[n]
                readings[k][arm] = Opinion(label, tuple(rev[u] for u in ids), (side, field))
                if arm == "even":
                    menus[k] = tuple(rev[z] for z in options[n])
        for k, e in pairs.items():
            p = targets[k]
            yield Entry(
                "transfer",
                k,
                k[0],
                Given(snap, tuple(e), menus[k]),
                Opinion(p["label"], tuple(p["wanted"]), tuple(p["gap"])),
                readings[k],
            )


def far(costs):
    expected = {c.code: c.label for c in cases()}
    for site in (0, 1):
        docs = plans(site, "far")[0]
        units = {}
        sources = {}
        menus = {}
        readings = {}
        for i, lines in docs.items():
            sid = f"S{i + 1}"
            ids = [f"{sid}.{j}" for j in range(len(lines))]
            sources[sid] = dict(
                group=sid if i != 3 else "",
                edition="original" if i != 3 else "policy",
                units=ids,
                date="",
                rev="frozen",
                terms=[],
            )
            for j, key in enumerate(ids):
                units[key] = dict(source=sid, unit=j, text=lines[j])
        snap = dict(sources=sources, units=units, terms=False)
        for arm in ("whole", "short"):
            msgs, mapping, pairs, codes, msg = stretch.make(site, arm)
            rev = {v: k for k, v in codes.items()}
            raw = last_answer(ROOT / f"runs/stress-{arm}-{site}.json", msgs, costs, "far/" + arm)
            answers = stretch.parse_answer(raw, site, arm)
            for n, k in mapping.items():
                val = answers[n]
                vote = Opinion(val[0], tuple(rev[v] for v in val[1:] if v != "-"))
                readings.setdefault(k, {})["full" if arm == "whole" else "even"] = vote
                if arm == "short":
                    menus[k] = tuple(rev[z] for z in msg["rows"][n])
        for k, edges in pairs.items():
            yield Entry(
                "far",
                k,
                k[:3],
                Given(snap, tuple(s for s, _ in edges), menus[k]),
                Opinion(expected[k], tuple(a for _, a in edges)),
                readings[k],
            )


def load():
    costs = {}
    all_cases = [*novel(), *far(costs), *main_trial(costs), *transfer(costs)]
    assert len({(o.suite, o.name) for o in all_cases}) == 147
    for o in all_cases:
        given = o.given
        assert len(given.menu) <= 6 and len(set(given.menu)) == len(given.menu)
        assert not set(given.menu) & set(given.pair)
        for arm, p in o.readings.items():
            assert len(set(p.picks)) == len(p.picks) <= 2 and p.label in ("C", "T", "N", "U", "R")
            assert not set(given.pair) & set(p.picks)
            if arm in ("even", "equal"):
                assert set(p.picks) <= set(given.menu)
            both = {given.snapshot["units"][u]["source"] for u in given.pair}
            assert all(given.snapshot["units"][u]["source"] in both for u in p.picks)
    return all_cases, costs
