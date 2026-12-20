"""A deterministic, synthetic stress probe of project search. No private corpus or models."""
from collections import Counter

from paper_rag.privacy import detect, identity


def probe():
    result = Counter()
    # Independently seed the detector's failure mode without assuming a model will
    # make this mistake on every platform. No family, station or place is real.
    for first, alias in (("13", "小池"), ("２０", "渡工9号"), ("１９", "小麦苗"), ("07:33", "阿墨")):
        state = identity.initial()
        source = first + " " + alias
        items = []
        for v in [first, alias]:
            a = source.index(v)
            pos = {"field": "text", "unit": 0, "start": a, "stop": a + len(v), "exact": v}
            items.append(identity.mark(state, pos, "person"))
        state["docs"]["seed"] = {"marks": items, "scan_done": True, "stale": False, "units": [{"text": source}]}
        for j in range(2):
            rows = []
            for i in range(240):
                label = alias if i % 37 == 0 else "经办人员"
                line = f"{label}在07:33核对材料，2019年有{13+j}户，2024年金额为{1300+i}元。"
                rows.append({"text": line})
                result["turns"] += 1
                result["intended_repetitions"] += int(label == alias)
            state["docs"][str(j)] = {"marks": [], "scan_done": True, "stale": False, "units": rows}
        detect.sweep(state, include_checked=False)
        assert state["docs"]["seed"]["marks"] == items and not state["links"]
        for j in ("0", "1"):
            for hit in state["docs"][j]["marks"]:
                assert hit["choice"] == "pending"
                text = state["docs"][j]["units"][hit["unit"]]["text"]
                assert text[hit["start"] : hit["stop"]] == hit["exact"]
                result["repetitions" if hit["exact"] == alias else "unwanted"] += 1
    return result


if __name__ == "__main__":
    print(dict(probe()))
