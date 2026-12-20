"""Render only locked fictional statements and validated, compact public results."""

import json

from . import followup, silent
from .trial import HERE, load


def pack():
    source = json.loads((HERE / "scores.json").read_bytes())
    extra = json.loads((HERE / "additional.json").read_bytes())
    again = json.loads((HERE / "recheck.json").read_bytes())
    out = {}
    for name, label in [
        ("main", "主试"),
        ("reserve", "换措辞"),
        ("challenge", "角色与方向"),
        ("silent", "隐含缺项"),
    ]:
        qs, g = (
            load(name)
            if name in ("main", "reserve")
            else followup.read()
            if name == "challenge"
            else silent.read()
        )
        rows = []
        audit = json.loads((HERE / "counter.json").read_bytes()) if name == "silent" else {}
        for k, q in qs.items():
            if name == "challenge":
                preds = {m: info["rows"][k]["answer"] for m, info in extra.items()}
                flags = {m: info["rows"][k]["score"] for m, info in extra.items()}
            else:
                item = again["silent"]["rows"][k] if name == "silent" else source["codex-" + name]["rows"][k]
                preds = item["pred"]
                flags = item["score"]
                if name == "silent":
                    preds["audit"] = audit[k]["op"]
                    flags["audit"] = audit[k]["score"]
                if name == "reserve":
                    peer = source["antigravity-reserve"]["rows"][k]
                    preds["peer"] = peer["pred"]["plain"]
                    flags["peer"] = peer["score"]["plain"]
            models = {}
            for m in ("shipped", "native", "plain", "old", "check", "joint", "roles", "audit", "peer"):
                if m not in preds:
                    continue
                t = preds[m]
                models[m] = dict(
                    {
                        a: t[a]
                        for a in (
                            "kind",
                            "reason",
                            "who",
                            "side",
                            "used",
                            "spans",
                            "why",
                            "disagree",
                            "issues",
                        )
                        if a in t
                    },
                    why=t.get("why") or t.get("local", {}).get("why", ""),
                    ok=flags[m]["integrated"] if m != "shipped" else flags[m]["label"],
                )
            rows.append(dict(key=k, type=q["type"], truth=g[k], text=q["rows"], ops=models))
        out[name] = dict(label=label, rows=rows)
    return out


def render():
    return (
        (HERE / "viewer.tpl")
        .read_text(encoding="utf-8")
        .replace(
            "__DATA__", json.dumps(pack(), ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
        )
    )


if __name__ == "__main__":
    (HERE / "report.html").write_text(render(), encoding="utf-8")
