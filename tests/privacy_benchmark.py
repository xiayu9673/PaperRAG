"""Local P1 diagnostic only. Takes a directory of public model files, never interview paths."""

import sys
import tempfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from docs.interview_privacy.fixtures import corpus
from docs.interview_privacy.score import evaluate
from paper_rag.privacy import detect, identity


def run(models, sweep=False):
    counts = Counter()
    for key, (rows, _) in corpus().items():
        spans = [(k, a, b, "X") for k, text in rows.items() for a, b, _, _ in detect.candidates(text, models)]
        if sweep:
            state = identity.initial()
            for k, text in rows.items():
                d = state["docs"][k] = {
                    "units": [{"text": text}],
                    "marks": [],
                    "checked": {},
                    "scan_done": True,
                    "stale": False,
                }
                for a, b, kind, _ in detect.candidates(text, models):
                    d["marks"].append(
                        identity.mark(
                            state,
                            {"unit": 0, "field": "text", "start": a, "stop": b, "exact": text[a:b]},
                            kind,
                        )
                    )
            detect.sweep(state, include_checked=False)
            spans = [(k, m["start"], m["stop"], "X") for k, d in state["docs"].items() for m in d["marks"]]
        score, errors = evaluate(key, spans)
        counts.update(score)
        print(key, [i[1] for i in errors if i[0] in ("整处漏脱", "部分漏脱", "伤及事实")])
    print(
        {
            k: counts[k]
            for k in (
                "all_miss",
                "direct_miss",
                "indirect_miss",
                "partial",
                "candidates",
                "extra",
                "damaged",
                "protected",
            )
        }
    )


def new_cases(engines):
    # A second, deliberately small set added after candidate discovery was implemented.
    examples = [
        ("我叫许南桥，档案工号EMP-DUMMY-86。", ["许南桥", "EMP-DUMMY-86"], []),
        ("我师傅从前在木栖中学教语文，姓许，大家叫他许老师。", ["木栖中学", "许老师"], ["教语文"]),
        ("后来许南桥调去乡里，2021年才办手续。", ["许南桥"], ["2021年"]),
        (
            "本子上写的电话是０００ ４３２１ ００７２，补贴不是800元。",
            ["０００ ４３２１ ００７２"],
            ["不是800元"],
        ),
        ("打款记录发给tty+rr@example.invalid，别写QQ号。", ["tty+rr@example.invalid"], ["打款记录"]),
        ("我家在雁沐村三组，住的是七排十一号。", ["雁沐村三组", "七排十一号"], []),
        ("大伙称我石榴姐，我对象原来是镇里唯一的手语翻译。", ["石榴姐", "镇里唯一的手语翻译"], []),
        ("另一个也叫许南桥的人在霜钟药店上班，他们不是同一人。", ["许南桥", "霜钟药店"], ["不是同一人"]),
        ("他出生于1980年11月3日，2008年9月考上招录岗位。", ["1980年11月3日"], ["2008年9月"]),
        ("她外号是春分，在纸上写着自家昵称青藤15。", ["春分", "青藤15"], []),
        ("春分以后每亩多收三十斤。", [], ["春分", "每亩多收三十斤"]),
        ("种粮补贴按《农业法》执行，名单里没写本人。", [], ["《农业法》", "没写本人"]),
    ]
    state = identity.initial()
    for i, (text, _, _) in enumerate(examples):
        state["docs"][i] = {
            "units": [{"text": text, "speaker": ""}],
            "marks": [],
            "checked": {},
            "stale": False,
            "scan_done": False,
            "progress": 0,
        }
        detect.scan(None, state, i, {"offset": 0}, engines)
    detect.sweep(state, include_checked=False)
    risk = []
    facts = []
    missing = []
    lost = []
    for i, (text, yes, no) in enumerate(examples):
        covered = set()
        for m in state["docs"][i]["marks"]:
            covered.update(range(m["start"], m["stop"]))
        for phrase in yes + no:
            assert text.count(phrase) == 1
            a = text.index(phrase)
            span = set(range(a, a + len(phrase)))
            if phrase in yes:
                risk.append(phrase)
                if not span <= covered:
                    missing.append(phrase)
            else:
                facts.append(phrase)
                if span & covered:
                    lost.append(phrase)
    print("additional", len(risk), "sensitive, missing", missing, "protected", len(facts), "lost", lost)


def main(source):
    with tempfile.TemporaryDirectory() as temp:
        cfg = SimpleNamespace(model_cache_dir=Path(temp).resolve())
        detect.install(cfg, source)
        engines = detect.models(cfg)
        assert len(engines) == 2
        new_cases(engines)
        for m in ({}, engines):
            print("Rules +", list(m))
            run(m)
        print("With project search")
        run(engines, sweep=True)
        state = identity.initial()
        line = (
            "一句普通叙述。" * 45 + "🙂我叫江墨兰，" + "另一次访谈。" * 110 + "邮件为demo@example.invalid。"
        )
        doc = state["docs"]["id"] = {
            "marks": [],
            "scan_done": False,
            "progress": 0,
            "units": [{"text": line, "speaker": ""}],
        }
        detect.scan(cfg, state, "id", {"offset": 0}, engines)
        for phrase in ("江墨兰", "demo@example.invalid"):
            assert any(phrase in m["exact"] for m in doc["marks"])
        assert all(line[m["start"] : m["stop"]] == m["exact"] for m in doc["marks"])
        print("Long turn", len(line), "code points, anchored")
        (cfg.model_cache_dir / "privacy-v1/x/config.json").write_bytes(b"invalid")
        assert len(detect.models(cfg)) == 1


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
