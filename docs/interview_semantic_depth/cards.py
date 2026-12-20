"""Only fictional contrast variants. Labels and required evidence stay outside the judge input."""

import hashlib
import random
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCK = "bd8c2ec20e12e156bae13838e49fbb50eb4a91e3cdda6639c24d694288078ae3"


def cards():
    raw = (HERE / "novel.tsv").read_bytes()
    if hashlib.sha256(raw).hexdigest() != LOCK:
        raise ValueError("changed contrast questions")
    deck = []
    rnd = random.Random(621903)
    for line in raw.decode().splitlines():
        if not line or line.startswith("#"):
            continue
        code, left, right, x, y, fixed, side, kind, different, ok, missing, field = line.split("|")
        for text, label in [(different, kind), (ok, "N"), (missing, "U")]:
            # Every version contains the same number of slots. IDs have no semantic meaning.
            refs = [fixed, side + text]
            rnd.shuffle(refs)
            shown = dict(
                primary=[x, y],
                media=[left, right],
                rows={k: [v[0], v[1:]] for k, v in zip("ab", refs, strict=True)},
            )
            deck.append(
                (shown, dict(code=code, label=label, gap=[side, field] if label == "U" else ["-", "-"]))
            )
    rnd.shuffle(deck)
    assert len(deck) == 42
    return {str(i): row for i, row in enumerate(deck, 1)}


if __name__ == "__main__":
    for k, (shown, _) in cards().items():
        print(k, "".join(shown["media"]), *shown["primary"], *(v[0] + v[1] for v in shown["rows"].values()))
