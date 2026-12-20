"""Synthetic fieldwork comparisons through the real, workspace-scoped endpoints."""

import hashlib
import json
import zipfile

import pytest

from paper_rag.config import load_config
from tests.test_backup import archive_path, restore, run
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_qualitative import Workspace
from tests.test_review_pipeline import approve, post


class Fieldwork(Workspace):
    def write(self, action, **data):
        return self.call("qa/" + action, serial=self.book()["serial"], **data)

    def case(self, name, items=(), **opts):
        return self.write(
            "case",
            name=name,
            kind="村庄",
            items=[{"id": k, "relation": "亲历"} for k in items],
            **opts,
        )["id"]

    def matrix(self, filters=None, **data):
        return self.write("matrix", filters=filters or {}, **data)

    def catalog(self):
        return self.call("qa/catalog")

    def record(self, target, identifier):
        return next(r for r in self.catalog()[target + "s"] if r["id"] == identifier)


def cell(m, case, code):
    return next(
        c
        for row in m["rows"]
        if row["case_id"] == case
        for c in row["cells"]
        if c["code_id"] == code
    )


def summary(m, case, code):
    c = cell(m, case, code)
    return {
        "ticket": m["ticket"],
        "case_id": case,
        "code_id": code,
        "basis": c["basis"],
        "title": "反例与解释",
        "body": "需核实谁承担代办成本",
    }


def example(s):
    first = s.save("甲.txt", "原来")
    second = s.save("甲.txt", "青何村")
    p = s.create("办事负担", state="active")
    a = s.create("本人少跑", p, state="active")
    b = s.create("干部代办", p)
    s.assign(first, a, b)
    s.assign(second, b)
    x = s.case(
        "甲村",
        [first, second],
        period="设点后",
        attributes=[
            {"name": "区位", "value": "远", "period": "设点前", "basis": "旧访谈"},
            {"name": "区位", "value": "近", "period": "设点后", "basis": "现场观察"},
        ],
    )
    y = s.write(
        "case", name="乙村", kind="村庄", items=[{"id": first, "relation": "被提及"}]
    )["id"]
    return first, second, p, a, b, x, y


def test_distinct_counts_roles_intersection_filters_and_denominator(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    first, second, p, a, b, x, y = example(s)
    empty = s.case("尚未访谈")
    topic = s.call("topics", title="如何代办")["id"]
    for title, role in (("减少本人往返", "支持"), ("工作量一定下降", "反例")):
        child = s.call("topics", title=title, parent_id=topic)["id"]
        s.call(
            "uses",
            item_id=first,
            topic_id=child,
            statement_rev=1,
            role=role,
            reason="不同论点",
            rev=0,
        )
    m = s.matrix(columns=[p, a, b])
    expected = {"items": 2, "sources": 1, "marks": 3}
    assert m["matched"] == 2 and len(m["rows"]) == 3
    assert m["counts"] == m["totals"][p] == cell(m, x, p)["counts"] == expected
    assert cell(m, y, p)["counts"] == {"items": 1, "sources": 1, "marks": 2}
    assert cell(m, empty, p)["empty"] == "尚未关联摘录"
    assert len(cell(m, x, p)["evidence"]) == 2
    assert s.matrix({"topic": topic})["counts"]["marks"] == 2
    assert s.matrix({"role": "反例", "topic": topic})["counts"]["items"] == 1
    assert s.matrix({"relation": "亲历"})["matched"] == 1
    assert s.matrix({"relation": "被提及"})["counts"]["marks"] == 2
    assert s.matrix({"direct": True})["counts"]["items"] == 0
    assert s.matrix({"formal": True})["counts"]["marks"] == 1
    assert s.matrix({"intersect": a}, columns=[b])["counts"]["items"] == 1
    assert (
        s.matrix({"attributes": [{"name": "区位", "value": "远", "period": "设点后"}]})[
            "rows"
        ]
        == []
    )
    filtered = s.matrix(
        {
            "attributes": [{"name": "区位", "value": "近", "period": "设点后"}],
            "period": "设点后",
        }
    )
    assert [r["case_id"] for r in filtered["rows"]] == [x]
    assert s.matrix({"attributes": [{"name": "区位", "value": ""}]})["matched"] == 1
    s.call("topics", id=child, rev=1, title="工作量或有下降")
    assert s.matrix({"role": "反例"})["counts"]["items"] == 0
    s.apply("edit", b, name="干部代办", definition="须有实际代交行为")
    assert s.matrix()["counts"]["marks"] == 1
    s.mark(second, b, "confirm")
    assert s.matrix()["counts"]["marks"] == 2


def test_notes_revisions_associations_archive_and_deletion(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    first, second, _p, _a, _b, x, y = example(s)
    s.write("relate", id=second, cases=[{"id": y, "relation": "对照材料"}])
    assert {l["id"] for l in s.record("case", x)["items"]} == {first}
    assert len(s.record("case", y)["items"]) == 2
    n = s.write(
        "note",
        title="疑问",
        kind="反思",
        body="私人想法不进入引文",
        items=[first, second],
        cases=[x, y],
    )
    assert s.call("qa/item", id=first)["item"]["notes"][0]["id"] == n["id"]
    assert "私人想法" not in str(s.call("output/preview", ids=[first], reasons=True))
    assert "疑问" not in str(s.call("query"))
    stale = s.book()["serial"]
    s.write(
        "note",
        **n,
        kind="反思",
        title="反例",
        body="保留另一种解释",
        items=[first],
        cases=[y],
    )
    assert (
        s.request("qa/note", serial=stale, **n, title="覆盖", body="覆盖").status_code
        == 409
    )
    history = s.call("qa/journal", target="note", id=n["id"])["versions"]
    assert len(history) == 2 and history[-1]["data"]["body"].startswith("私人")
    case = s.record("case", y)
    assert (
        s.request(
            "qa/archive",
            serial=s.book()["serial"],
            target="case",
            id=y,
            rev=case["rev"],
            archived=True,
        ).status_code
        == 409
    )
    archived = s.write(
        "archive", target="case", id=y, rev=case["rev"], archived=True, confirmed=True
    )
    assert s.matrix()["matched"] == 1
    s.write("archive", target="case", **archived, archived=False, confirmed=True)
    assert s.matrix()["matched"] == 2
    t = s.call("removal/preview", kind="item", id=first, rev=1)
    assert t["cases"] == 2 and t["notes"] == 1
    s.call("removal/confirm", ticket=t["ticket"])
    assert (
        s.record("note", n["id"])["missing"] == 1
        and not s.record("note", n["id"])["items"]
    )
    assert s.record("case", x)["missing"] == 1
    assert restore(client, run(client, "create"))["switched"]
    t = Fieldwork(client, load_config(e.config.config_path))
    assert t.record("case", x)["missing"] == 1 and t.matrix()["counts"]["items"] == 1


def test_cell_summary_bound_to_versions_and_filter_scope(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    _first, second, p, _a, b, x, _y = example(s)
    m = s.matrix()
    payload = summary(m, x, p)
    n = s.write("summary", **payload)
    assert s.request("qa/summary", serial=m["serial"], **payload).status_code == 409
    assert (
        s.request(
            "qa/note", serial=s.book()["serial"], **n, title="偷换摘要", body="绕过"
        ).status_code
        == 409
    )
    original = cell(s.matrix(), x, p)
    assert original["summary"] == n["id"] and not original["outdated"]
    assert cell(s.matrix({"relation": "亲历"}), x, p)["summary"] is None
    s.mark(second, b, "withdraw")
    m = s.matrix()
    assert cell(m, x, p)["outdated"] and cell(m, x, p)["counts"]["items"] == 1
    assert s.write("summary", **n, **summary(m, x, p))["rev"] == 2
    m = s.matrix()
    assert not cell(m, x, p)["outdated"]
    src = e.config.primary_dir / "Alpha" / "甲.txt"
    src.write_text("已被替换的内容", "utf8")
    assert (
        s.request(
            "qa/summary", serial=m["serial"], **summary(m, x, p), id=n["id"], rev=2
        ).status_code
        == 409
    )
    after = s.matrix()
    assert not after["counts"]["items"] and after["excluded"] == 2
    assert cell(after, x, p)["outdated"] and cell(after, x, p)["blocked"]


def test_isolation_duplicate_names_invalid_attributes_and_rollback(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    first, _second, p, _a, _b, x, _y = example(s)
    (e.config.primary_dir / "Beta").mkdir()
    t = Fieldwork(client, e.config, "Beta")
    k = t.case("甲村")
    serial = t.book()["serial"]
    for action, body in (
        ("note", {"title": "跨项目", "body": "正文", "cases": [x]}),
        ("note", {"title": "跨项目", "body": "正文", "items": [first]}),
        ("matrix", {"columns": [p]}),
        ("matrix", {"cases": [x]}),
        ("case", {"name": "另一个村", "items": [{"id": first, "relation": "亲历"}]}),
        ("journal", {"target": "case", "id": x}),
        ("case", {"name": "甲村"}),
        ("case", {"name": "新村", "attributes": [{"name": "区位"}] * 2}),
    ):
        assert t.request("qa/" + action, serial=serial, **body).status_code == 409
    assert t.book()["serial"] == serial and t.catalog()["items"] == []
    assert not t.catalog()["notes"] and len(t.catalog()["cases"]) == 1
    assert t.record("case", k)["name"] == "甲村"


def test_confirmed_version_preference_and_revoke(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    doc = approve(client)
    version = post(client, "confirm", doc)["published_id"]
    k = s.save("甲.txt", "青何村", edition="original")
    j = s.save("甲.txt", "青河村", edition="confirmed", review_version=version)
    tag = s.create("村名")
    for item in (j, k):
        s.assign(item, tag)
    x = s.case("地名", [k, j])
    assert [r["id"] for r in cell(s.matrix(), x, tag)["evidence"]] == [j]
    assert [
        r["id"] for r in cell(s.matrix({"edition": "original"}), x, tag)["evidence"]
    ] == [k]
    post(client, "unconfirm", doc)
    assert s.matrix({"edition": "confirmed"})["counts"]["items"] == 0
    assert [r["id"] for r in cell(s.matrix(), x, tag)["evidence"]] == [k]


@pytest.mark.parametrize("light", [True, False])
def test_backup_restore_cell_and_corrupt_history(library, light):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    _first, _second, p, _a, _b, x, _y = example(s)
    note = s.write("summary", **summary(s.matrix(), x, p))
    info = run(client, "create", light=light)
    assert info["format"] == "PaperRAG/4"
    assert restore(client, info)["switched"]
    t = Fieldwork(client, load_config(e.config.config_path))
    assert s.request("qa/catalog").status_code == 409
    row = cell(t.matrix(), x, p)
    assert row["summary"] == note["id"] and not row["outdated"]
    zpath = archive_path(info)
    with zipfile.ZipFile(zpath) as z:
        files = {name: z.read(name) for name in z.namelist()}
    name = "records/studio/qa_revisions"
    lines = files[name].splitlines()
    lines[0] = json.dumps({**json.loads(lines[0]), "snapshot": "{}"}).encode()
    files[name] = b"\n".join(lines) + b"\n"
    manifest = json.loads(files["manifest.json"])
    manifest["hashes"][name] = hashlib.sha256(files[name]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(zpath, "w") as z:
        for path, raw in files.items():
            z.writestr(path, raw)
    run(client, "inspect", 400, name=info["name"])
    assert t.matrix()["matched"] == 2


def test_archive_after_deleting_source_and_backup_roundtrip(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    first, _second, p, _a, _b, x, _y = example(s)
    n = s.write("summary", **summary(s.matrix(), x, p))
    request = s.call("removal/preview", kind="item", id=first, rev=1)
    s.call("removal/confirm", ticket=request["ticket"])
    for name, identifier in (("case", x), ("note", n["id"])):
        for hide in (True, False):
            r = s.record(name, identifier)
            s.write(
                "archive",
                target=name,
                id=identifier,
                rev=r["rev"],
                archived=hide,
                confirmed=True,
            )
            assert s.record(name, identifier)["missing"] == 1
    assert restore(client, run(client, "create"))["switched"]
    t = Fieldwork(client, load_config(e.config.config_path))
    assert t.record("note", n["id"])["missing"] == 1
    assert cell(t.matrix(), x, p)["outdated"]


def test_notes_only_backup_without_a_codebook(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    n = s.write("note", title="研究设计", kind="方法", body="先做参与式观察")
    backup = run(client, "create", light=True)
    assert backup["format"] == "PaperRAG/4"
    assert restore(client, backup)["switched"]
    t = Fieldwork(client, load_config(e.config.config_path))
    assert t.record("note", n["id"])["body"] == "先做参与式观察"
    assert t.catalog()["codes"] == [] and t.matrix()["counts"]["items"] == 0


def test_distinct_totals_against_independent_reference_for_120_excerpts(
    library, monkeypatch
):
    import time

    from paper_rag.evidence_resolver import Source

    e, client, _ = library
    s = Fieldwork(client, e.config)
    parent = s.create("总体")
    leaves = [s.create(name, parent) for name in ("本人往返", "代交", "跑空")]
    evidence = []
    expected = set()
    for doc in range(6):
        filename = f"补充资料{doc}.txt"
        quotes = [f"第{doc}份第{i:02}条，很难说一定少跑。𠮷" for i in range(20)]
        (e.config.theory_dir / filename).write_text("\n\n".join(quotes), "utf8")
        for i, q in enumerate(quotes):
            k = s.save(filename, q, "theory")
            codes = leaves[: 1 + i % 3]
            s.assign(k, *codes)
            evidence.append((k, doc, codes))
    groups = {}
    for n in range(6):
        subset = [
            (k, doc, c)
            for j, (k, doc, c) in enumerate(evidence)
            if j % 6 == n or j % 9 == 0
        ]
        case = s.case(f"调查点{n}", [k for k, doc, c in subset])
        groups[case] = {(k, doc, code) for k, doc, codes in subset for code in codes}
        expected.update(groups[case])
    called = []
    origin = Source.__init__

    def watch(self, *a, **kw):
        called.append(1)
        return origin(self, *a, **kw)

    monkeypatch.setattr(Source, "__init__", watch)
    start = time.perf_counter()
    m = s.matrix(columns=[parent, *leaves])
    print("Verified 120 excerpts in", round(time.perf_counter() - start, 3), "seconds")
    assert len(called) == 6

    def totals(ref):
        return {
            "items": len({x[0] for x in ref}),
            "sources": len({x[1] for x in ref}),
            "marks": len(ref),
        }

    assert m["counts"] == totals(expected) == {"items": 120, "sources": 6, "marks": 234}
    for r in m["rows"]:
        group = groups[r["case_id"]]
        assert r["counts"] == totals(group)
        for c in r["cells"]:
            subset = {entry for entry in group if c["code_id"] in (parent, entry[2])}
            assert c["counts"] == totals(subset)
            assert {
                (row["id"], code) for row in c["evidence"] for code in row["codes"]
            } == {(i, k) for i, _, k in subset}


def test_scan_rebind_and_matrix_reconfirmation(library):
    from tests.test_evidence_workbench import scan_quote

    engine, client, _ = library
    s = Fieldwork(client, engine.config)
    k, ref, proof = scan_quote(s, client)
    code = s.create("水渠")
    s.assign(k, code)
    case = s.case("县志", [k])
    s.write("summary", **summary(s.matrix(), case, code))
    endpoint = "/api/file/scan-citation"
    assert client.post(
        endpoint, json=dict(ref, action="revoke", token=proof["token"])
    ).is_success
    m = s.matrix()
    assert cell(m, case, code)["outdated"] and not m["counts"]["items"]
    fresh = client.post(
        endpoint, json=dict(ref, action="confirm", page=1, quote=proof["quote"])
    ).json()["citations"][0]
    s.call("recheck", id=k, rev=1, proof=fresh["token"], confirmed=True)
    assert not s.matrix()["counts"]["items"]
    s.mark(k, code, "confirm")
    current = cell(s.matrix(), case, code)
    assert current["outdated"] and current["counts"]["items"] == 1


def test_external_project_deletion_removes_private_history(tmp_path):
    from contextlib import closing

    from starlette.testclient import TestClient

    from paper_rag.config import add_mounted_primary_project
    from paper_rag.web_server import create_app
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_review_pipeline import make_engine

    external = tmp_path / "现场"
    external.mkdir()
    src = external / "来访.txt"
    original = "访谈原话不得更改。".encode()
    src.write_bytes(original)
    config = _write_test_config(tmp_path)
    add_mounted_primary_project(config, "挂载测试", external)
    with (
        closing(make_engine(config)) as engine,
        TestClient(create_app(engine=engine)) as client,
    ):
        s = Fieldwork(client, engine.config, "挂载测试")
        code = s.create("事项")
        k = s.save(src.name, "访谈原话")
        s.assign(k, code)
        case = s.case("匿名案例", [k])
        s.write("summary", **summary(s.matrix(), case, code))
        impact = s.call("impact")
        assert impact["notes"] == impact["cases"] == 1
        assert client.post(
            "/api/project/delete", json={"project": "挂载测试", "confirmed": True}
        ).is_success
        for name in (
            "qa_cases",
            "qa_notes",
            "qa_revisions",
            "qa_note_items",
            "qa_case_links",
            "qa_note_cases",
        ):
            assert not engine.studio_store._conn.execute(
                f"SELECT 1 FROM {name} WHERE space_id=?", (s.scope["space_id"],)
            ).fetchone()
        assert list(external.iterdir()) == [src] and src.read_bytes() == original


def test_confirmed_quote_two_argument_roles_and_restored_matrix(library):
    engine, client, _ = library
    s = Fieldwork(client, engine.config)
    d = approve(client)
    v = post(client, "confirm", d)["published_id"]
    k = s.save("甲.txt", "青河村", edition="confirmed", review_version=v)
    p = s.create("村名")
    s.assign(k, s.create("现用名", p), s.create("曾用名待查", p))
    for title, role in (("村名记载", "支持"), ("自古未改", "反例")):
        topic = s.call("topics", title=title)["id"]
        s.call(
            "uses",
            topic_id=topic,
            item_id=k,
            role=role,
            rev=0,
            statement_rev=1,
            reason="合成判断",
        )
    x = s.case("本村", [k])
    c = cell(s.matrix(), x, p)
    assert c["counts"] == {"items": 1, "marks": 2, "sources": 1}
    assert len(c["evidence"][0]["roles"]) == 2
    assert "青何村" in s.call("qa/item", id=k)["proof"]["original"]
    before = run(client, "create")
    preview = s.call("output/preview", ids=[k])
    post(client, "unconfirm", d)
    assert not s.matrix()["counts"]["items"]
    assert (
        s.request("output/render", ticket=preview["ticket"], fmt="md").status_code
        == 409
    )
    assert restore(client, before)["switched"]
    t = Fieldwork(client, load_config(engine.config.config_path))
    assert cell(t.matrix(), x, p)["counts"] == c["counts"]
    assert t.call("qa/item", id=k)["proof"]["valid"]


def test_comparison_copy_and_packaging_are_consistent():
    from pathlib import Path

    from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT

    root = Path(__file__).resolve().parents[1]
    pages = [
        "USAGE.md",
        "安装与体验指南.md",
        ".github/workflows/release.yml",
        "src/paper_rag/web/comparison.js",
        "docs/CHANGELOG_2026-12-20_v2.3.0.md",
    ]
    for copy in [
        README_MAC_FULL_TXT,
        README_MAC_TEST_TXT,
        *((root / n).read_text("utf8") for n in pages),
    ]:
        for label in ("案例与属性", "研究备忘", "证据矩阵"):
            assert label in copy
