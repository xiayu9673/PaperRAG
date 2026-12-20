"""Synthetic, offline checks of the human blind and the independent evaluator protocol."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import wave

import pytest

from paper_rag.feedback import InputProblem
from paper_rag.review_eval.align import digest, encode
from paper_rag.review_eval.pilot import (
    blind_form,
    blind_packets,
    compare,
    prepare,
    validate_ballot,
)
from paper_rag.review_eval.snapshot import snapshot


def fixtures(folder=None):
    cases = []
    for k in range(6):
        code = f"AD0000{k:02d}"
        checksum = digest([k])
        if folder:
            path = folder / (code + ".wav")
            with wave.open(str(path), "wb") as w:
                w.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                w.writeframes(b"\x00" * (16000 + k * 2))
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        snap = snapshot(
            project="PRIVATE_PROJECT",
            doc=code,
            version="SECRET_VERSION",
            segments=[
                {
                    "id": "s1",
                    "original": f"甲{k}没去。〔人名〕</script>",
                    "candidate": f"甲{k}没去。〔人名〕</script>",
                    "speaker": "发言人1",
                    "time": "00:00",
                },
                {"id": "s2", "original": "没走，没走", "candidate": "未走，没走", "time": "00:01"},
                {"id": "s3", "original": "〔隐去〕。", "candidate": "〔隐去〕。", "time": "00:02"},
            ],
        )
        cases.append({"snapshot": snap, "audio": checksum, "secret": "HIDDEN_AUTHOR"})
    return cases


def _result(cases, receipt, slot):
    data = receipt["slots"][slot]
    sample = blind_form(cases, slot, data["order"], data["nonce"])
    return {
        **sample,
        "final": True,
        "independent": True,
        "reviewer": "ID-" + slot,
        "samples": [
            {
                "code": g["code"],
                "audio": g["audio"],
                "listened": True,
                "rows": [{"index": i, "done": True, "marks": []} for i, _ in enumerate(g["rows"])],
            }
            for g in sample["samples"]
        ],
    }


def test_dual_blind_neither_receives_candidate_notes_nor_other_identity(tmp_path):
    cases = fixtures()
    path = tmp_path / "study"
    prepare(cases, path)
    receipt = json.loads((path / "配对凭据.json").read_text("utf8"))
    assert all(a != b for a, b in zip(receipt["slots"]["A"]["order"], receipt["slots"]["B"]["order"]))
    for slot, other in [("A", "B"), ("B", "A")]:
        html = (path / slot / "开始盲标.html").read_text("utf8")
        assert all(
            k not in html
            for k in (
                "PRIVATE_PROJECT",
                "HIDDEN_AUTHOR",
                "SECRET_VERSION",
                "未走",
                receipt["slots"][other]["nonce"],
            )
        )
        raw = re.search(r'id="input">(.*?)</script>', html).group(1)
        assert "<" not in raw and "</script>" in json.loads(raw)["samples"][0]["rows"][0]["source"]
        assert "connect-src 'none'" in html and "https://" not in html
    with pytest.raises(FileExistsError):
        prepare(cases, path)
    with pytest.raises(InputProblem):
        prepare(cases[:5], tmp_path / "small")
    with pytest.raises(InputProblem):
        prepare([cases[0]] * 6, tmp_path / "duplicate")
    a, b = (_result(cases, receipt, s) for s in "AB")
    report = compare(cases, receipt, a, b)
    assert report["paired_fields"] == 18 and report["excluded"] == 6
    assert report["span_f1"] is None and report["kappa"] is None
    mark = {
        "start": 0,
        "end": 1,
        "original": "没",
        "field": "body",
        "risk": "high",
        "action": "keep",
        "accepted": [],
    }
    for group in a["samples"]:
        group["rows"][1]["marks"] = [mark]
    for group in b["samples"][:3]:
        group["rows"][1]["marks"] = [mark]
    report = compare(cases, receipt, a, b)
    assert report["span_f1"] == pytest.approx(2 / 3)
    assert report["agreement"] == pytest.approx(15 / 18) and report["kappa"] == pytest.approx(4 / 7)
    assert report["high"] == 3 and len(report["disagreements"]) == 3
    assert report["status"] == "awaiting_adjudication"
    for altered in [
        dict(b, reviewer="id-a"),
        dict(b, nonce=a["nonce"]),
        dict(b, independent=False),
        dict(b, final=False),
    ]:
        with pytest.raises(InputProblem):
            compare(cases, receipt, a, altered)
    for fault in ("notListening", "missing", "wrongAudio", "masked", "swap"):
        test = copy.deepcopy(b)
        sample = test["samples"][0]
        if fault == "notListening":
            sample["listened"] = False
        if fault == "missing":
            sample["rows"][0]["done"] = False
        if fault == "wrongAudio":
            sample["audio"] = "wrong"
        if fault == "masked":
            sample["rows"][2]["marks"] = [dict(mark, original="〔")]
        if fault == "swap":
            sample["rows"].reverse()
        with pytest.raises(InputProblem):
            validate_ballot(cases, receipt, test, "B")


def test_blind_wire_scope_and_bad_response_never_credited():
    snap = fixtures()[0]["snapshot"]
    batches, excluded = blind_packets(snap, "nonce")
    assert excluded == ["s3"] and len(batches) == 1
    packet = batches[0]
    msg = encode(packet.messages())
    assert not any(
        k in msg for k in ["PRIVATE_PROJECT", "SECRET_VERSION", "AD0000", "00:01", "s1", "HIDDEN_AUTHOR"]
    )
    a, b = [r["visible"]["id"] for r in packet.rows]
    assert not packet.parse(encode({a: [], b: []}))
    points = packet.parse(encode({a: [], b: [["O", "没走", "未走", "原意待核"]]}))
    assert points[0]["start"] == 0 and points[0]["candidate"] == "未"
    for raw in [
        encode({a: []}),
        encode({a: [], b: [], "unknown": []}),
        encode({a: [], b: [["M", "没", "未", ""]]}),
        encode({a: [["U", "人名", "人名", "遮盖"]], b: []}),
        encode({a: [], b: [["P", "走", "走", "假"]]}),
        '{"' + a + '":[],"' + b + '":[],"' + a + '":[]}',
    ]:
        with pytest.raises(InputProblem):
            packet.parse(raw)
    repeated = snapshot(
        project="p", doc="d", version="v", segments=[{"id": "a", "original": "没没", "candidate": "没没"}]
    )
    pkt = blind_packets(repeated, "z")[0][0]
    with pytest.raises(InputProblem):
        pkt.parse(encode({pkt.rows[0]["visible"]["id"]: [["M", "没", "没", "重复"]]}))
    with pytest.raises(InputProblem):
        blind_packets(
            snapshot(
                project="p",
                doc="d",
                version="v",
                segments=[{"id": "a", "original": "某项", "candidate": "某事", "speaker": "未经脱敏的标签"}],
            ),
            "z",
        )
