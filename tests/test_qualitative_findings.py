"""Isolated timeline, competing explanations, snapshots and findings exports."""

import csv
import hashlib
import io
import json
import zipfile

import pytest
from docx import Document

from paper_rag.config import load_config
from tests.test_backup import archive_path, restore, run
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_qualitative_comparison import Fieldwork, example, summary
from tests.test_review_pipeline import approve, post


def process(s, k):
    return next(r for r in s.call("qa/process")["records"] if r["id"] == k)


def preview(s, **opts):
    return s.write("results-preview", settings=opts, title="走访与政策比较")


def render(s, view, fmt="md", **kw):
    return s.request(
        "qa/results-render", ticket=view["ticket"], fmt=fmt, confirmed=True, **kw
    )


def freeze(s, view):
    return s.call("qa/snapshot-save", ticket=view["ticket"], confirmed=True)["id"]


def proposal(s, first, second, x):
    event = s.write(
        "process-save",
        kind="event",
        title="开通代办点",
        cases=[x],
        place="镇中心",
        claims=[
            {"id": first, "start": "2019", "when": "一九年"},
            {"id": second, "start": "2020-03", "when": "二〇年三月"},
        ],
    )
    group = s.write(
        "process-save",
        kind="contest",
        title="为何少跑",
        cases=[x],
        alternatives=[
            {
                "title": "委托转移",
                "mechanism": "有人代送",
                "decision": "暂予保留",
                "gap": "核查台账",
                "events": [event["id"]],
                "evidence": [
                    {"id": first, "role": "支持", "reason": "明确说到代交"},
                    {"id": second, "role": "反例"},
                ],
            },
            {
                "title": "流程简化",
                "prediction": "材料变少",
                "evidence": [{"id": first, "role": "限定"}],
            },
        ],
    )
    return event["id"], group["id"]


def test_date_precision_order_ambiguous_and_cycles(library):
    engine, client, _ = library
    s = Fieldwork(client, engine.config)
    i, j, _p, _a, _b, x, _y = example(s)
    event, group = proposal(s, i, j, x)
    t = process(s, event)
    assert t["time"]["conflict"] and t["time"]["label"] == "2019 / 2020-03"
    other = s.write(
        "process-save",
        kind="event",
        title="讨论",
        claims=[{"id": i, "when": "去年雨季"}],
        after=[event],
    )["id"]
    assert process(s, other)["time"]["first"] is None
    serial = s.book()["serial"]
    assert (
        s.request(
            "qa/process-save", serial=serial, **dict(t, after=[other])
        ).status_code
        == 409
    )
    for fields in [
        {"start": "2023-02-29"},
        {"start": "2024-06", "end": "2024-05"},
        {"start": "2022-13"},
        {"end": "2021"},
        {"start": "01:10:00"},
    ]:
        assert (
            s.request("qa/process-save", serial=serial, **dict(t, **fields)).status_code
            == 409
        )
    assert s.book()["serial"] == serial
    valid = dict(
        t, start="2020-02-29", end="2020-05", claims=[{"id": j, "start": "2020"}]
    )
    s.write("process-save", **valid)
    assert not process(s, event)["time"]["conflict"]
    assert process(s, group)["stale_events"] == [event]
    assert not preview(s, process=[group])["ticket"]
    assert (
        s.request(
            "qa/process-save", serial=s.book()["serial"], **process(s, group)
        ).status_code
        == 409
    )
    s.write("process-save", reviewed=True, **process(s, group))
    assert preview(s, process=[group])["ticket"]
    assert (
        s.call("qa/process-history", id=event)["versions"][1]["claims"] == t["claims"]
    )


def test_isolation_and_archive(library):
    engine, client, _ = library
    s = Fieldwork(client, engine.config)
    i, j, _p, _a, _b, x, _y = example(s)
    event, group = proposal(s, i, j, x)
    snap = freeze(s, preview(s, process=[group, event]))
    (engine.config.primary_dir / "其它").mkdir()
    t = Fieldwork(client, engine.config, "其它")
    assert t.call("qa/process")["records"] == []
    for action, payload in (
        ("snapshot", {"id": snap}),
        ("process-history", {"id": event}),
        ("results-preview", {"settings": {"process": [group]}}),
        ("process-save", {"kind": "event", "title": "跨界", "claims": [{"id": i}]}),
        ("snapshot-delete", {"id": snap, "confirmed": True}),
    ):
        assert (
            t.request("qa/" + action, **payload, serial=t.book()["serial"]).status_code
            == 409
        )
    before = preview(s, process=[group, event])
    assert (
        t.request(
            "qa/snapshot-save", ticket=before["ticket"], confirmed=True
        ).status_code
        == 409
    )
    s.write("process-archive", id=event, rev=1, confirmed=True, archived=True)
    assert not preview(s, process=[group])["ticket"]
    assert render(s, before).status_code == 409
    s.write("process-archive", id=event, rev=2, confirmed=True, archived=False)
    assert process(s, group)["stale_events"] == [event]
    assert not s.write("results-preview", snapshot_id=snap)["ticket"]
    s.write("snapshot-delete", id=snap, confirmed=True)
    assert s.request("qa/snapshot", id=snap).status_code == 409
    assert process(s, event)["rev"] == 3


@pytest.mark.parametrize("fmt", ["md", "docx", "csv"])
def test_privacy_and_render_same_checked_preview(library, fmt):
    engine, client, _ = library
    s = Fieldwork(client, engine.config)
    i, j, p, _a, _b, x, _y = example(s)
    event, group = proposal(s, i, j, x)
    s.write("summary", **summary(s.matrix(), x, p))
    n = s.write("note", title="私人反思", body="不公开联络方式", items=[i], cases=[x])[
        "id"
    ]
    default = preview(s, matrix=True, process=[event, group])

    def exported(v):
        r = render(s, v, fmt, settings={"quotes": True, "names": True})
        assert r.is_success and "no-store" in r.headers["cache-control"]
        if fmt == "docx":
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                assert b'TargetMode="External"' not in z.read(
                    "word/_rels/document.xml.rels"
                )
            return "\n".join(p.text for p in Document(io.BytesIO(r.content)).paragraphs)
        return r.content.decode("utf-8-sig")

    text = exported(default)
    for hidden in (
        "甲村",
        "青何村",
        "私人反思",
        "需核实谁承担代办成本",
        "甲.txt",
        "source-secret",
    ):
        assert hidden not in text
    assert (
        "时间有分歧" in text
        and "流程简化" in text
        and "反例" in text
        and "2019-01-01" not in text
    )
    opts = {
        "matrix": True,
        "process": [group, event],
        "notes": [n],
        "quotes": True,
        "names": True,
        "summaries": True,
        "layout": "论点",
    }
    v = preview(s, **opts)
    text = exported(v)
    for visible in (
        "青何村",
        "甲村",
        "需核实谁承担代办成本",
        "不公开联络方式",
        "开通代办点",
        "核查台账",
        "赋码依据",
    ):
        assert visible in text
    assert v["report"]["matrix"]["counts"] == {"items": 2, "sources": 1, "marks": 3}
    snap = freeze(s, v)
    frozen = s.call("qa/snapshot", id=snap)["report"]
    assert frozen == v["report"] and "青何村" not in json.dumps(
        frozen, ensure_ascii=False
    )
    check = s.write("results-preview", snapshot_id=snap)
    assert check["comparison"]["same"] and exported(check) == text
    assert (
        s.request("qa/results-render", fmt=fmt, ticket=check["ticket"]).status_code
        == 409
    )
    (engine.config.primary_dir / "Alpha" / "甲.txt").write_text("资料换版", "utf8")
    assert render(s, check, fmt).status_code == 409
    after = s.write("results-preview", snapshot_id=snap)
    assert (
        not after["comparison"]["same"] and not after["ticket"] and not after["quotes"]
    )
    assert after["comparison"]["sources"]["removed"] == 2
    assert "不公开联络方式" not in str(after["report"])


def test_csv_safe_and_markdown_escaped(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    text = "=1+2\n![外链](https://example.org/img)\n<script>操作</script>𠮷"
    n = s.write("note", title="@命令", body=text)["id"]
    v = preview(s, notes=[n])
    rows = list(
        csv.reader(io.StringIO(render(s, v, "csv").content.decode("utf-8-sig")))
    )
    assert all(len(row) == 19 for row in rows)
    assert rows[-1][1] == "'@命令" and rows[-1][6] == "'" + text
    md = render(s, v).content.decode()
    assert "<script>" not in md and "![外链]" not in md and "𠮷" in md
    assert render(s, v, "html").status_code == 409


@pytest.mark.parametrize("light", [False, True])
def test_v5_roundtrip_history_deleted_quote_and_corruption(library, light):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, j, _p, _a, _b, x, _y = example(s)
    event, group = proposal(s, i, j, x)
    snap = freeze(s, preview(s, matrix=True, process=[event, group]))
    data = run(c, "create", light=light)
    assert data["format"] == "PaperRAG/5" and restore(c, data)["switched"]
    t = Fieldwork(c, load_config(e.config.config_path))
    assert t.write("results-preview", snapshot_id=snap)["comparison"]["same"]
    deletion = t.call("removal/preview", kind="item", id=i, rev=1)
    assert (deletion["process"], deletion["snapshots"]) == (2, 1)
    t.call("removal/confirm", ticket=deletion["ticket"])
    assert process(t, group)["missing"] == [i]
    assert not t.write("results-preview", snapshot_id=snap)["ticket"]
    assert restore(c, run(c, "create", light=light))["switched"]
    bad = archive_path(data)
    with zipfile.ZipFile(bad) as z:
        files = {p: z.read(p) for p in z.namelist()}
    f = "records/studio/qa_snapshots"
    files[f] = json.dumps({**json.loads(files[f]), "report": "{}"}).encode() + b"\n"
    manifest = json.loads(files["manifest.json"])
    manifest["hashes"][f] = hashlib.sha256(files[f]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(bad, "w") as z:
        for name, raw in files.items():
            z.writestr(name, raw)
    run(c, "inspect", 400, name=data["name"])


def test_removed_confirmed_quote_blocks_the_whole_dependent_finding(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    d = approve(c)
    version = post(c, "confirm", d)["published_id"]
    i = s.save("甲.txt", "青河村", edition="confirmed", review_version=version)
    j = s.save("甲.txt", "青何村", edition="original")
    x = s.case("本地", [i, j])
    event, group = proposal(s, i, j, x)
    v = preview(s, process=[group, event], quotes=True)
    post(c, "unconfirm", d)
    assert render(s, v).status_code == 409
    new = preview(s, process=[group, event], quotes=True)
    assert not new["ticket"] and not new["report"]["rows"] and not new["quotes"]


@pytest.mark.parametrize("mode", ["items", "sources", "marks", "presence", "summary"])
def test_wide_pivot_and_aggregate_denominator(library, mode):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    i, _j, p, _a, _b, x, _y = example(s)
    s.write("summary", **summary(s.matrix(), x, p))
    for label in ("流程", "位置", "制度", "交叉", "政策", "未知"):
        s.assign(i, s.create(label))
    v = preview(s, matrix=True, unit=mode, summaries=True)
    matrix = v["report"]["matrix"]
    assert matrix["counts"] == {"items": 2, "sources": 1, "marks": 9}
    doc = Document(io.BytesIO(render(s, v, "docx").content))
    assert len(doc.tables) == (4 if mode == "summary" else 2)
    expected = {
        "items": "2",
        "sources": "1",
        "marks": "9",
        "presence": "有",
        "summary": "2",
    }[mode]
    for t in doc.tables:
        assert len(t.rows) == 4 and t.rows[-1].cells[-1].text == expected
    assert render(s, v).text.count("| 案例 |") == len(doc.tables)


def test_unknown_time_and_dependency_do_not_expand_quote_scope(library):
    engine, client, _ = library
    s = Fieldwork(client, engine.config)
    i, j, _p, _a, _b, x, _y = example(s)
    ev = s.write(
        "process-save",
        kind="event",
        title="遇到补件",
        when="去年雨季",
        claims=[{"id": i}],
        cases=[x],
    )
    proposal = s.write(
        "process-save",
        kind="contest",
        title="解释差异",
        alternatives=[
            {"title": "窗口远", "events": [ev["id"]]},
            {"title": "手续繁琐", "evidence": [{"id": j, "role": "待核"}]},
        ],
    )
    only = preview(s, process=[proposal["id"]], quotes=True)
    assert set(only["quotes"]) == {j}
    both = preview(s, process=[proposal["id"], ev["id"]], quotes=True)
    assert set(both["quotes"]) == {i, j}
    text = render(s, both).text
    assert "去年雨季" in text and "时间未定" in text
    assert "未判断" in text


def test_snapshot_cannot_export_after_serial_or_filters_change(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    _i, _j, p, _a, b, x, _y = example(s)
    opts = {
        "matrix": True,
        "query": {"columns": [p], "cases": [x], "filters": {"intersect": b}},
    }
    v = preview(s, **opts)
    frozen = freeze(s, v)
    assert (
        s.request("qa/snapshot-save", ticket=v["ticket"], confirmed=True).status_code
        == 409
    )
    check = s.write("results-preview", snapshot_id=frozen)
    assert check["comparison"]["same"]
    assert render(s, check).is_success
    s.apply("edit", b, name="代办", definition="交给干部办理")
    assert render(s, check).status_code == 409
    new = s.write("results-preview", snapshot_id=frozen)
    assert not new["ticket"] and new["comparison"]["details"]
    old = s.call("qa/snapshot", id=frozen)
    assert old["report"]["matrix"]["counts"]["items"] == 2
    assert new["report"]["matrix"]["counts"]["items"] == 0


def test_frozen_page_changes_require_manual_verification(library):
    from tests.test_evidence_workbench import scan_quote

    e, client, _ = library
    s = Fieldwork(client, e.config)
    k, scope, proof = scan_quote(s, client)
    event = s.write(
        "process-save",
        kind="event",
        title="修渠开工",
        claims=[{"id": k, "start": "2010"}],
    )
    check = preview(s, process=[event["id"]])
    assert check["ticket"]
    api = "/api/file/scan-citation"
    assert client.post(
        api, json=dict(scope, action="revoke", token=proof["token"])
    ).is_success
    assert render(s, check).status_code == 409
    fresh = client.post(
        api, json=dict(scope, action="confirm", page=3, quote=proof["quote"])
    ).json()["citations"][0]
    s.call("recheck", id=k, rev=1, confirmed=True, proof=fresh["token"])
    old = process(s, event["id"])
    assert old["changed"] == [k] and not preview(s, process=[event["id"]])["ticket"]
    assert (
        s.request("qa/process-save", serial=s.book()["serial"], **old).status_code
        == 409
    )
    s.write("process-save", **old, reviewed=True)
    new = preview(s, process=[event["id"]])
    assert "PDF 第 3 页" in render(s, new).text


def test_process_records_and_snapshots_stay_on_host_for_external_mount(tmp_path):
    from contextlib import closing

    from starlette.testclient import TestClient

    from paper_rag.config import add_mounted_primary_project
    from paper_rag.web_server import create_app
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_review_pipeline import make_engine

    path = tmp_path / "研究现场"
    path.mkdir()
    doc = path / "原件.txt"
    raw = "多次试办。".encode()
    doc.write_bytes(raw)
    config = _write_test_config(tmp_path)
    add_mounted_primary_project(config, "试用", path)
    with closing(make_engine(config)) as e, TestClient(create_app(engine=e)) as client:
        s = Fieldwork(client, e.config, "试用")
        k = s.save(doc.name, "试办")
        r = s.write(
            "process-save", kind="event", title="窗口试运行", claims=[{"id": k}]
        )
        freeze(s, preview(s, process=[r["id"]]))
        assert s.call("impact")["process"] == 1 and s.call("impact")["snapshots"] == 1
        assert client.post(
            "/api/project/delete", json={"project": "试用", "confirmed": True}
        ).is_success
        for name in (
            "qa_process",
            "qa_process_items",
            "qa_snapshots",
            "qa_snapshot_items",
        ):
            assert not e.studio_store._conn.execute(
                f"SELECT 1 FROM {name} WHERE space_id=?", (s.scope["space_id"],)
            ).fetchone()
        assert list(path.iterdir()) == [doc] and doc.read_bytes() == raw


def test_findings_guides_match_studio():
    from pathlib import Path

    from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT

    root = Path(__file__).resolve().parents[1]
    web = root / "src/paper_rag/web"
    texts = [
        "README.md",
        "USAGE.md",
        "安装与体验指南.md",
        ".github/workflows/release.yml",
        "docs/CHANGELOG_2026-12-20_v2.3.0.md",
    ]
    for text in [
        README_MAC_FULL_TXT,
        README_MAC_TEST_TXT,
        "".join(
            (web / f).read_text("utf8")
            for f in ("process.js", "comparison.js", "findings.js")
        ),
        *((root / f).read_text("utf8") for f in texts),
    ]:
        for word in (
            "事件时间线",
            "竞争性解释",
            "快照与导出",
            "分析快照",
            "Word",
            "Markdown",
            "CSV",
        ):
            assert word in text, word
