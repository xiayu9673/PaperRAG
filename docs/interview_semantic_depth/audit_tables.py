"""Check the Markdown against the exact saved numerators instead of relying on rounded rates."""

import json
import re

from .cards import HERE as root


def read(key):
    return json.loads((root / (key + ".json")).read_bytes())


def audit():
    data = read("scores")["sets"]
    extra = read("followup")["experiments"]
    t = (root / "README.md").read_text()
    for doc in [root.parent / "CROSS_INTERVIEW_SEMANTIC_DEPTH.md", *root.glob("*.md")]:
        for rel in re.findall(r"\]\(([^)]+)\)", doc.read_text()):
            if "://" in rel:
                continue
            nxt = doc.parent / rel.partition("#")[0]
            assert nxt.exists(), (doc.name, rel)
    rows = [
        ln.strip("|").split("|") for ln in t.splitlines() if ln.startswith("|") and re.search(r"\|\d+\|", ln)
    ]
    assert len(rows) == 27, len(rows)
    for i, tag in enumerate(
        [
            "native",
            "native+",
            "full/same",
            "search/agent",
            "even/agent",
            "full/agent",
            "even/gate",
            "full/gate",
            "full/joint",
            "main/even",
            "main/full",
        ]
    ):
        if i < 9:
            s = data["main"]["scores"][tag]
            p = data["main"]["both_versions"][tag]
        else:
            s = extra[tag]["scores"]["narrow"]
            p = extra[tag]["paired"]["narrow"]
        assert list(map(int, rows[i][1:])) == [s[k] for k in ["label", "passed", "unsafe", "overdefer"]] + [
            p
        ], tag
    for row, key in zip(
        rows[11:17],
        ["far/full", "far/even", "transfer/full", "transfer/even", "contrast/equal", "held/equal"],
        strict=True,
    ):
        s, arm = key.split("/")
        q = extra[key]["scores"]
        a = q if s == "held" else data[s]["scores"]
        assert list(map(int, row[1:])) == [
            a[k]["passed"] for k in ("native", "native+", arm + "/agent", arm + "/gate", arm + "/joint")
        ] + [q["narrow"]["passed"]], key
    for row, k in zip(rows[17:24], "QBCPSIH", strict=True):
        a = data["contrast"]["seven"][k]
        assert list(map(int, row[1:])) == [
            a[j]["passed"] for j in ("native", "native+", "equal/agent", "equal/gate")
        ] + [
            sum(
                x["modes"]["narrow"]["passed"]
                for x in read("followup_rows")["contrast/equal"]
                if x["group"] == k
            )
        ], k
    for row, k in zip(rows[24:], ["far", "main", "transfer"], strict=True):
        a = read("checks")["menus"][k]["totals"]
        assert list(map(int, row[1:])) == [a[j] for j in ("default", "prior", "two_one", "one_two", "append")]
    print("PASS 27 quantitative rows and local references")


if __name__ == "__main__":
    audit()
