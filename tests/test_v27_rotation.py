"""Mechanical checks with opaque tokens, independent of any research task."""
from __future__ import annotations

import asyncio

import pytest

from scripts import v27_rotation as rotation


def fixture(root, event=None):
    data = root / "data"
    (data / "sources").mkdir(parents=True)
    data.chmod(0o700)
    cases = {}
    for code in ("X", "Y"):
        content = code + " token"
        filename = f"{code}.txt"
        (data / "sources" / filename).write_text(content, "utf8")
        cases[code] = dict(id=code, question="token", required=[[code]], event=event or code, counter=[],
                           docs={code: dict(file=filename, text=content, page=1)})
    rotation.write_once(data / "key.json", cases)
    (data / "tasks.txt").write_text("X token\nY token\n", "utf8")
    (data / "audit.md").write_text("fixture", "utf8")
    rotation.write_once(data / "manifest.json", {p.relative_to(data).as_posix(): rotation.digest(p.read_bytes())
                                                  for p in data.rglob("*") if p.is_file()})
    return data


def test_reject_same_event(tmp_path):
    with pytest.raises(ValueError, match="event"):
        rotation.validate(fixture(tmp_path.resolve(), "shared"))


def test_require_frozen_manifest(tmp_path):
    data = fixture(tmp_path.resolve())
    (data / "sources/X.txt").write_text("changed", "utf8")
    with pytest.raises(ValueError, match="manifest"):
        rotation.validate(data)


def test_bound_response():
    pin = dict(kb="primary", relative_path="X/f", edition="original", layout="l", revision="r")
    plan = dict(files={"X/f": dict(pin=pin)})
    for args, response in [
        (dict(sub_kb="Y", edition="original"), pin),
        (dict(sub_kb="X", edition="original"), pin | dict(revision="new")),
        (dict(sub_kb="X", edition="original"), pin | dict(layout="new")),
        (dict(sub_kb="X", edition="original"), pin | dict(relative_path="Y/f")),
    ]:
        with pytest.raises(ValueError):
            rotation.check_reply(plan, "X", "search_primary", args, dict(project=rotation.PROJECT, hits=[response]))


def test_synthetic_stdio(tmp_path, capsys):
    root = tmp_path.resolve()
    data, run = fixture(root), root / "run"
    rotation.prepare(data, run, data / "audit.md")
    seal = rotation.load(run / "seal.json")
    for action in ("search", "read"):
        asyncio.run(rotation.fetch(run, seal["plan"], "probe", action, ["X"]))
        result = capsys.readouterr().out
        assert "X token" in result and "Y token" not in result
    assert not (run / "reader.jsonl").exists()
    with pytest.raises(FileExistsError):
        rotation.prepare(data, run, data / "audit.md")
    (run / "config.toml").write_text("changed", encoding="utf8")
    with pytest.raises(ValueError, match="configuration"):
        rotation.verify(run, seal["plan"])


def test_retirement_no_reuse_or_retroactive_score_change(tmp_path):
    data = fixture(tmp_path.resolve())
    cases = rotation.validate(data)
    rotation.check_rotation(data, cases)
    rotation.retire(data, ["X"])
    with pytest.raises(ValueError, match="overlapping"):
        rotation.check_rotation(data, cases)
    with pytest.raises(ValueError, match="overlapping"):
        rotation.check_rotation(data, {"Z": cases["X"] | {"event": "another"}})
    rotation.check_rotation(data, {"Y": cases["Y"]})
    rotation.check_rotation(data, {"X": cases["X"]}, fixed=True)
    with pytest.raises(ValueError, match="fixed"):
        rotation.check_rotation(data, cases, fixed=True)
    assert rotation.validate(data) == cases
    with pytest.raises(FileExistsError):
        rotation.retire(data, ["X"])
    score = tmp_path / "score.json"
    rotation.write_once(score, {"n": 0})
    with pytest.raises(FileExistsError):
        rotation.write_once(score, {"n": 1})
    assert rotation.load(score) == {"n": 0}


def test_visible_text_not_full_chunk():
    from scripts.v27_rotation_score import audit, summarize

    pin = dict(kb="primary", relative_path="X/f", edition="original", layout="l", revision="r")
    plan = dict(files={"X/f": dict(pin=pin)})
    item = dict(id="X", question="abc", required=[["a", "b"]], counter=["a"],
                docs={"a": dict(file="f", page=1, text="abc"), "b": dict(file="g", page=1, text="def")})
    chunk = dict(chunk_index=0, location="L1", page_start=None, page_end=None, content="abc")
    entry = dict(blocks=[dict(page=1, text="abc")], chunks=[chunk])
    inventory = dict(files={"X/f": entry, "X/g": dict(blocks=[], chunks=[])})
    hit = pin | dict(location="L1", chunk_index=0, offset=0, text="ab")
    body = dict(project=rotation.PROJECT, hits=[hit])
    call = dict(id="X", action="search", stamp="s", tool="search_primary",
                arguments=rotation.search_args("X", "abc"), body=rotation.dump(body), elapsed_ms=1)
    result = audit(item, plan, inventory, [call], "s")
    assert result["pool"]["ranked"] == ["a"] and result["pool"]["initial"] == []
    response = dict(id="X", seen=["a"], cited=["a"])
    scored = summarize(item, result, response)
    assert scored["groups"]["cited"] == 0 and "check_undelivered_cited" in scored["flags"]
    hit["text"] = "abc"
    call["body"] = rotation.dump(body)
    result = audit(item, plan, inventory, [call], "s")
    assert summarize(item, result, response)["groups"]["cited"] == 1
    for key, value in [("text", "xyz"), ("location", "L2"), ("chunk_index", 1), ("offset", -1)]:
        fake = body | {"hits": [hit | {key: value}]}
        invalid = audit(item, plan, inventory, [call | {"body": rotation.dump(fake)}], "s")
        assert not invalid["pool"]["delivered"] and invalid["errors"]


def test_default_search_preserves_product_options_and_checks_trace(tmp_path):
    from scripts.v27_rotation_score import trace

    args = rotation.search_args("X", "token", product=True)
    assert args == {"query": "token", "sub_kb": "X"}
    plan = {"product": True, "files": {"X/f": {}}}
    row = dict(id="X", tool="search_primary",
               body=rotation.dump(dict(hits=[dict(relative_path="X/f", chunk_index=0)])))
    report = dict(sub_kb="X", defaults={}, timings=dict(cached_scores=0),
                  results=[dict(path="X/f", chunk=0, vector=1, rerank=0.5)])
    rotation.write_once(tmp_path / "probe-engine.jsonl", report)
    result = trace(tmp_path.resolve(), "probe", [row], plan)
    assert result["vector"] == result["reranked"] == result["returned"] == 1
    with pytest.raises(ValueError, match="scope"):
        trace(tmp_path.resolve(), "probe", [row | {"id": "Y"}], plan)


def test_score_must_not_borrow_undelivered_reader_records(tmp_path):
    from scripts.v27_rotation_score import score

    root = tmp_path.resolve()
    data, run = fixture(root), root / "run"
    rotation.prepare(data, run, data / "audit.md")
    seal = rotation.load(run / "seal.json")
    asyncio.run(rotation.fetch(run, seal["plan"], "probe", "read", ["X"]))
    (run / "reader.jsonl").write_text("", "utf8")
    rotation.write_once(run / "answers.jsonl", dict(id="X", seen=["X"], cited=["X"], answer="x"))
    assert score(data, run, "probe")["totals"]["delivered"]["supported"] == 1
    actual = score(data, run, "reader")
    assert actual["totals"]["delivered"]["supported"] == actual["totals"]["cited"]["supported"] == 0
    assert "check_undelivered_cited" in actual["details"]["X"]["flags"]
    rotation.write_once(run / "reader-score.json", actual)
    with pytest.raises(ValueError, match="closed"):
        asyncio.run(rotation.fetch(run, seal["plan"], "reader", "search", ["X"]))


def test_supplemental_proof_never_inherits_unseen_text_or_wrong_scope():
    from scripts.v27_rotation_score import audit
    pin = dict(kb="primary", relative_path="X/n", edition="original", layout="layout", revision="version")
    plan = dict(product=True, files={"X/n": dict(pin=pin)})
    item = dict(id="X",question="signal",required=[["a"],["b"]],
                docs={"a":dict(file="n",page=1,text="page"),"b":dict(file="n",page=1,text="note")})
    entry = dict(blocks=[dict(page=1,text="page note")],chunks=[
        dict(chunk_index=i,location=f"L{i+1}",content=t,page_start=None,page_end=None) for i,t in enumerate(["page","note"])])
    inventory=dict(files={"X/n":entry})
    extra=dict(chunk_index=1,location="L2",offset=0,text="note",truncated=False)
    def run(children):
        hit=dict(pin,chunk_index=0,location="L1",text="page",offset=0,truncated=False,additional_hits=children)
        call=dict(id="X",stamp="s",action="search",tool="search_primary",arguments=dict(query="signal",sub_kb="X"),
                  body=rotation.dump(dict(project=rotation.PROJECT,hits=[hit])),elapsed_ms=2)
        return audit(item,plan,inventory,[call],"s")
    assert run([extra])["ranks"]=={"a":1,"b":1}
    assert run([])["pool"]["delivered"]==["a"]
    assert run([dict(extra,text="not",truncated=True,omitted_after=1)])["pool"]["delivered"]==["a"]
    for wrong in ({"text":"wrong"}, {"relative_path":"X/z"}, {"layout":"old"},
                  {"project":"Other"}, {"revision":"new"}, {"offset":1}, {"truncated":True}):
        assert run([extra|wrong])["errors"]
    assert run([extra,extra])["errors"]


def test_scoring_stops_before_reading_a_run_if_controls_are_broken(tmp_path,monkeypatch):
    from scripts import v27_rotation_score as mod
    mod.scoring_gate()
    old=mod.summarize
    def constant(*args):
        result=old(*args)
        result["groups"]["cited"]=2
        return result
    monkeypatch.setattr(mod,"summarize",constant)
    with pytest.raises(ValueError,match="controls"):
        mod.score(tmp_path,tmp_path,"probe")


def test_same_words_on_another_page_are_not_delivery():
    from scripts.v27_rotation_score import matches
    item=dict(id="Q",docs=dict(a=dict(file="f.pdf",text="same",page=3)))
    entry=dict(blocks=[dict(page=n,text="same") for n in (2,3)])
    def test(first,last):
        return matches(item,"Q/f.pdf","same",entry=entry,chunk=dict(page_start=first,page_end=last))
    assert not test(2,2) and not test(2,3)
    assert test(3,3)=={"a"}
