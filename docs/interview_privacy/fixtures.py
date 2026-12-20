"""Fixed fictional data only. No user document input and no network."""

import hashlib
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIGEST = "ad3c32246a257ee2807e00fe30663feaebd03e62ac7ce56418d84d69cb8f819f"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf8")


def corpus():
    data = (HERE / "cases.txt").read_bytes()
    if sha(data) != DIGEST:
        raise ValueError("Fixture changed")
    projects = {}
    for line in data.decode().splitlines():
        if line.startswith("# "):
            name = line[2:]
            docs, labels = {}, []
            projects[name] = (docs, labels)
            continue
        doc, sentence = line.split(" ", 1)
        key = doc + "." + str(1 + sum(i[0] == doc for i in docs))
        pos = 0
        text = ""
        for m in re.finditer(r"\[(P[0-9]|[ILOBQK])\|([^\[\]]+?)\]", sentence):
            text += sentence[pos : m.start()]
            labels.append((key, len(text), len(text) + len(m[2]), m[1]))
            text += m[2]
            pos = m.end()
        docs[key] = text + sentence[pos:]
        assert not set(docs[key]) & set("[]|〔〕")
    assert list(projects) == list("ABCDEFGH") and all(len(x) == 9 for x, y in projects.values())
    return projects


def person(k):
    return k.startswith("P") and k != "P0"
