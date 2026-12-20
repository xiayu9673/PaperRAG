"""End-to-end checks for exchange and independent judgments, synthetic data only."""

import base64
import io
import json
import zipfile

import pytest

from paper_rag.config import load_config
from paper_rag.qualitative import refi
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_backup import restore, run
from tests.test_qualitative_comparison import Fieldwork, example


def encoded(value):
    return base64.b64encode(value).decode("ascii")


class Desk(Fieldwork):
    def op(self, action, **kw):
        return self.write("exchange/" + action, **kw)

    def getfile(self, action, **kw):
        r = self.request("qa/" + action, serial=self.book()["serial"], **kw)
        assert r.status_code == 200, r.text[:230]
        return r.content

    def give(self, fmt, **kw):
        stage = self.op("export-preview", format=fmt, **kw)
        return self.getfile("exchange/export", confirmed=True, ticket=stage["ticket"])

    def receive(self, fmt, raw, **opts):
        v = self.op("preview", format=fmt, payload=encoded(raw), **opts)
        return self.op(
            "import", ticket=v["ticket"], confirmed=True, payload=encoded(raw)
        )

    def error(self, action, **kw):
        result = self.request("qa/" + action, serial=self.book()["serial"], **kw)
        assert result.status_code == 409, result.text[:200]
        return result.text


def other(e, c, name="Beta"):
    (e.config.primary_dir / name).mkdir()
    return Desk(c, e.config, name)


def test_codebook_exchange_preserves_identity_hierarchy_and_extras(library):
    e, c, _ = library
    s = Desk(c, e.config)
    root = s.create("归属与角色")
    leaf = s.create(
        "家庭 & 代办 𠮷",
        parent=root,
        definition="亲属“代交”<证明>",
        inclusion="纳入",
        exclusion="排除",
        example="私密例子",
        state="active",
    )
    public = s.give("qdc", codes=[leaf])
    assert "私密例子" not in public.decode() and "纳入" not in public.decode()
    data = refi.load(public, "qdc")
    assert len(data["codes"]) == 2 and data["codes"][1]["parent"] == refi.guid(root)
    raw = s.give("qdc", codes=[leaf], extras=True)
    t = other(e, c)
    assert t.receive("qdc", raw)["codes"] == 2
    child = t.book()["codes"][1]
    assert child["state"] == "active" and child["example"] == "私密例子"
    assert refi.load(
        t.give("qdc", codes=[child["id"]], extras=True), "qdc"
    ) == refi.load(raw, "qdc")
    t.error("exchange/preview", format="qdc", payload=encoded(raw))


@pytest.mark.parametrize("offset", refi.OFFSETS)
def test_qdpx_text_position_and_privacy(library, offset):
    e, c, _ = library
    s = Desk(c, e.config)
    root = e.config.primary_dir / "Alpha"
    raw = "甲𠮷e\u0301\r\n乙村说：去过。去过。\n\n后记（不提供）"
    doc = root / "重复.refi.txt"
    doc.write_bytes(raw.encode())
    p = s.prepare(doc.name, "去过。", unit=0)
    start = raw.rindex("去过。")
    i = s.call(
        "items", ticket=p["ticket"], start=start, stop=start + 3, exact="去过。"
    )["id"]
    a = s.create("重复表述", definition="去过")
    b = s.create("动词")
    s.assign(i, a, b, memo="不要外发的备忘")
    s.case("私人村名", [i])
    safe = s.give("qdpx", codes=[a, b], items=[i], cases="alias", offsets=offset)
    with zipfile.ZipFile(io.BytesIO(safe)) as z:
        payload = "".join(z.read(k).decode() for k in z.namelist())
        assert all(
            x not in payload
            for x in (
                "私人村名",
                "后记",
                "不要外发",
                "重复.refi.txt",
                "Alpha",
                "/Users/",
            )
        )
    blob = s.give(
        "qdpx",
        codes=[a, b],
        items=[i],
        cases="names",
        titles=True,
        full=True,
        offsets=offset,
    )
    source = refi.load(blob, "qdpx", offset)["sources"][0]
    assert source["text"] == raw and source["selections"][0]["start"] == start
    t = other(e, c)
    summary = t.receive("qdpx", blob, offsets=offset)
    assert summary["assignments"] == 2 and summary["cases"] == 1
    item = t.catalog()["items"][0]
    record = t.call("qa/item", id=item["id"])
    assert record["proof"]["valid"] and record["item"]["exact"] == "去过。"
    assert record["item"]["selector"]["start"] == start
    assert t.matrix()["counts"] == {"marks": 2, "items": 1, "sources": 1}
    assert doc.read_bytes() == raw.encode()


def test_xml_zip_policy_rejects_malformed_and_external_sources(library):
    e, c, _ = library
    s = Desk(c, e.config)
    s.error(
        "exchange/preview",
        format="qdc",
        payload=encoded(b"<!DOCTYPE CodeBook><CodeBook/>"),
    )
    for name, path in [
        ("../x.txt", "internal://x.txt"),
        ("sources/a.txt", "https://example.org/x.txt"),
        ("sources/a.txt", "internal://../x.txt"),
        ("sources/b.txt", "internal://a.txt"),
    ]:
        buff = io.BytesIO()
        with zipfile.ZipFile(buff, "w") as z:
            z.writestr(
                "project.qde",
                f'<Project xmlns="{refi.PROJECT}" name="test"><Sources><TextSource guid="t" plainTextPath="{path}"/></Sources></Project>',
            )
            z.writestr(name, "未授权")
        s.error("exchange/preview", format="qdpx", payload=encoded(buff.getvalue()))
    assert not s.catalog()["items"] and not s.book()["codes"]


def test_cancel_rebind_conflict_group_and_duplicate_guard(library):
    e, c, _ = library
    s = Desk(c, e.config)
    code = s.create("分类", definition="保留本地")
    raw = f'<CodeBook xmlns="{refi.BOOK}"><Codes><Code guid="oldCat" name="分类" isCodable="false"><Code guid="leaf" name="外来" isCodable="true"/></Code></Codes></CodeBook>'.encode()
    v = s.op("preview", format="qdc", payload=encoded(raw))
    assert v["renames"] and len(s.book()["codes"]) == 1
    s.error(
        "exchange/import", ticket=v["ticket"], payload=encoded(raw), confirmed=False
    )
    s.error(
        "exchange/import",
        ticket=v["ticket"],
        payload=encoded(raw + b" "),
        confirmed=True,
    )
    s.create("更新码本")
    s.error("exchange/import", ticket=v["ticket"], payload=encoded(raw), confirmed=True)
    s.receive("qdc", raw)
    assert s.code(code)["definition"] == "保留本地"
    group = next(x for x in s.book()["codes"] if x["category"])
    item = s.save("甲.txt", "原来")
    s.error("assign", id=item, rev=1, codes=[group])


def round_setup(s, people=2):
    first = s.save("甲.txt", "村名")
    second = s.save("甲.txt", "青何村")
    a = s.create("访问", definition="主动询问", example="机密示例")
    b = s.create("旧称")
    s.assign(first, a, memo="绝不外发")
    v = s.write(
        "panel/preview",
        people=people,
        title="内部研究",
        question="哪些是地名？",
        items=[first, second],
        codes=[a, b],
    )
    created = s.write("panel/create", ticket=v["ticket"], confirmed=True)
    return dict(**created, rev=1), a, b, first, second


def packet(s, frame, slot):
    html = s.getfile("panel/packet", **frame, slot=slot, confirmed=True).decode()
    assert (
        "绝不外发" not in html
        and "机密示例" not in html
        and "内部研究" not in html
        and "甲.txt" not in html
    )
    return json.loads(
        html.split('id="packet" type="application/json">')[1].split("</script>")[0]
    )


def ballot(entry, mark="K2", offset=0):
    a = {"state": "none", "marks": [], "reason": ""}
    b = {
        "state": "coded",
        "marks": [{"code": mark, "start": offset, "stop": 3}],
        "reason": "已复读",
    }
    return {
        "format": entry["format"],
        "slot": entry["slot"],
        "binding": entry["binding"],
        "panel": entry["panel"],
        "final": True,
        "answers": {"S1": a, "S2": b},
    }


def send(s, r, v):
    payload = encoded(json.dumps(v).encode())
    grant = s.write("panel/check", **r, payload=payload)
    s.write(
        "panel/accept", **r, ticket=grant["ticket"], confirmed=True, payload=payload
    )
    r["rev"] += 1


def test_three_way_blind_votes_partial_return_reveal_and_undo(library):
    e, c, _ = library
    s = Desk(c, e.config)
    r, a, b, _i, _j = round_setup(s, 3)
    packets = [packet(s, r, n) for n in range(3)]
    answers = [ballot(x, offset=int(k == 1)) for k, x in enumerate(packets)]
    assert len({x["slot"] for x in answers}) == 3
    s.error(
        "panel/check",
        **r,
        payload=encoded(json.dumps(dict(answers[0], final=False)).encode()),
    )
    s.error(
        "panel/check",
        **r,
        payload=encoded(json.dumps(dict(answers[0], answers={})).encode()),
    )
    send(s, r, answers[0])
    s.error("panel/check", **r, payload=encoded(json.dumps(answers[0]).encode()))
    hidden = s.write("panel/detail", **r)
    assert (
        hidden["received"] == 1
        and not hidden["comparison"]
        and "已复读" not in repr(hidden)
    )
    s.error("panel/reveal", **r, confirmed=True)
    send(s, r, answers[1])
    send(s, r, answers[2])
    assert not s.write("panel/detail", **r)["comparison"]
    s.write("panel/reveal", **r, confirmed=True)
    r["rev"] += 1
    report = s.write("panel/detail", **r)["comparison"]
    assert (
        report["stats"] == {"均未赋码": 1, "范围不同": 1} and len(report["pairs"]) == 3
    )
    assert s.code(b)["count"] == 0
    marks = answers[1]["answers"]["S2"]["marks"]
    s.error(
        "panel/decide",
        **r,
        item="S2",
        decision="采纳",
        reason="缺出处",
        marks=[{"code": "K1", "start": 1, "stop": 3}],
        confirmed=True,
    )
    v = s.write(
        "panel/decide",
        **r,
        item="S2",
        decision="采纳",
        reason="同意该范围",
        marks=marks,
        confirmed=True,
    )
    r["rev"] += 1
    assert len(v["effects"]) == 1 and s.code(b)["count"] == 1
    assert s.call("qa/item", id=v["effects"][0]["id"])["item"]["exact"] == "何村"
    s.write("panel/decide", **r, item="S2", decision="撤回", confirmed=True)
    assert not s.code(b)["count"] and s.code(a)["count"] == 1


def test_slot_rebind_and_revised_book(library):
    e, c, _ = library
    s = Desk(c, e.config)
    r, a, _b, _i, _j = round_setup(s)
    v = ballot(packet(s, r, 0))
    payload = encoded(json.dumps(v).encode())
    approval = s.write("panel/check", **r, payload=payload)
    altered = encoded(json.dumps(dict(v, slot=packet(s, r, 1)["slot"])).encode())
    s.error(
        "panel/accept", **r, payload=altered, ticket=approval["ticket"], confirmed=True
    )
    s.apply("edit", a, definition="变更")
    assert s.write("panel/detail", **r)["stale"]
    s.error("panel/check", **r, payload=payload)
    s.error("panel/packet", **r, slot=0, confirmed=True)


def test_cross_scope_denominator_source_and_revoke(library):
    e, c, _ = library
    s = Desk(c, e.config)
    t = other(e, c)
    (e.config.primary_dir / "Beta" / "甲.txt").write_text(
        "某人到镇里了，只有乙项目知道", "utf8"
    )
    _i, _j, _p, a, _b, x, y = example(s)
    k = t.save("甲.txt", "某人到镇里了")
    local = t.create("当事人到场")
    t.assign(k, local)
    z = t.case("非公开案例名", [k])
    s.error("cross/open", projects=["Alpha", "Beta"])
    opened = s.write(
        "cross/open", projects=["Alpha", "Beta"], texts=["Alpha"], confirmed=True
    )
    assert "某人到镇里了" not in repr(opened) and "非公开案例名" not in repr(opened)
    v = {
        "ticket": opened["ticket"],
        "cases": [[x, y], [z]],
        "columns": [[a], [local]],
        "names": ["到镇"],
        "mapped": True,
    }
    s.error("cross/compare", **dict(v, mapped=False))
    s.error("cross/compare", **dict(v, columns=[[local], [a]]))
    result = s.write("cross/compare", **v)
    assert (
        result["projects"][0]["matched"] == 2
        and result["projects"][0]["totals"][0]["items"] == 1
    )
    assert "某人到镇里了" not in repr(result)
    query = {"ticket": opened["ticket"], "result": result["result"]}
    assert (
        s.write("cross/detail", **query, index=0, row=0, column=0)["quotes"][0]["text"]
        == "原来"
    )
    s.error("cross/detail", **query, index=1, row=0, column=0)
    t.error("cross/detail", **query, index=0, row=0, column=0)
    csv = s.getfile("cross/export", **query, confirmed=True).decode("utf-8-sig")
    assert "某人到镇里" not in csv and "非公开案例名" not in csv and "Beta" in csv
    s.write("cross/revoke", ticket=opened["ticket"])
    s.error("cross/detail", **query, index=0, row=0, column=0)
    opened = s.write(
        "cross/open",
        projects=["Alpha", "Beta"],
        texts=["Alpha", "Beta"],
        confirmed=True,
    )
    v["ticket"] = opened["ticket"]
    result = s.write("cross/compare", **v)
    (e.config.primary_dir / "Beta" / "甲.txt").write_text("替换", "utf8")
    s.error(
        "cross/detail",
        ticket=v["ticket"],
        result=result["result"],
        index=1,
        row=0,
        column=0,
    )
    t.create("变化")
    s.error("cross/compare", **v)


@pytest.mark.parametrize("light", [True, False])
def test_binding_preserved_in_native_backup_only(library, light):
    e, c, _ = library
    s = Desk(c, e.config)
    t = other(e, c)
    r, a, b, i, j = round_setup(s)
    values = [ballot(packet(s, r, n)) for n in range(2)]
    send(s, r, values[0])
    t.receive("qdpx", s.give("qdpx", items=[i, j], codes=[a, b]))
    cross = s.write("cross/open", projects=["Alpha", "Beta"], texts=[], confirmed=True)
    archive = run(c, "create", light=light)
    assert archive["format"] == "PaperRAG/11"
    assert restore(c, archive)["switched"]
    s = Desk(c, load_config(e.config.config_path))
    assert s.write("panel/detail", **r)["received"] == 1
    s.error("cross/revoke", ticket=cross["ticket"])
    send(s, r, values[1])
    s.write("panel/reveal", **r, confirmed=True)
    assert s.write("panel/detail", **r)["comparison"]["stats"]["编码与范围一致"] == 1


def external(text, inner="", resources=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(
            "Project.qde",
            f'<Project xmlns="{refi.PROJECT}" name="外部">{inner}<Sources>{text}</Sources></Project>',
        )
        for k, v in (resources or {}).items():
            z.writestr(k, v)
    return out.getvalue()


def test_external_pdf_representation_and_embedded_text_with_mixed_line_breaks(library):
    e, c, _ = library
    s = Desk(c, e.config)
    embedded = '<TextSource guid="inline" name="记录"><PlainTextContent>换行&#13;\n后一处</PlainTextContent><PlainTextSelection guid="s1" startPosition="4" endPosition="7"/></TextSource>'
    pdf = '<PDFSource guid="pdf" name="志书"><Representation guid="transcript" plainTextPath="internal://source.txt"><PlainTextSelection guid="s2" startPosition="2" endPosition="7"/></Representation></PDFSource>'
    cases = '<Cases><Case name="案例甲" guid="case"><SourceRef targetGUID="pdf"/><SelectionRef targetGUID="s1"/></Case></Cases>'
    packet = external(
        pdf + embedded,
        cases,
        {"Sources/source.txt": "甲𠮷早年重新建村", "Sources/image.jpg": b"excluded"},
    )
    result = s.receive("qdpx", packet)
    assert result["sources"] == 2 and any("PDF" in k for k in result["losses"])
    assert {i["quote"] for i in s.catalog()["items"]} == {"后一处", "早年重新建"}
    assert len(s.catalog()["cases"][0]["items"]) == 2


def test_aborted_import_leaves_no_partial_files_or_metadata(library, monkeypatch):
    from paper_rag.evidence_store import Records
    from paper_rag.feedback import InputProblem

    e, c, _ = library
    s = Desk(c, e.config)
    i, j, _p, a, b, *_ = example(s)
    raw = s.give("qdpx", codes=[a, b], items=[i, j])
    t = other(e, c)
    orig = Records.save
    n = 0

    def interrupt_save(rec, *args, **kw):
        nonlocal n
        n += 1
        if n == 2:
            raise InputProblem("模拟写入失败")
        return orig(rec, *args, **kw)

    monkeypatch.setattr(Records, "save", interrupt_save)
    before = t.op("preview", format="qdpx", payload=encoded(raw))
    t.error(
        "exchange/import", ticket=before["ticket"], confirmed=True, payload=encoded(raw)
    )
    assert (
        not t.book()["codes"]
        and not t.catalog()["items"]
        and not t.op("imports")["rows"]
    )
    assert not list((e.config.primary_dir / "Beta").iterdir())
    original = t.receive("qdpx", raw)
    assert original["assignments"] == 3


def test_cross_scope_expiry_and_source_export_invalidation(library, monkeypatch):
    e, c, _ = library
    a = Desk(c, e.config)
    t = other(e, c)
    _i, j, _p, _b, d, _x, _y = example(a)
    grant = a.write("cross/open", projects=["Alpha", "Beta"], confirmed=True)
    a.error("cross/open", projects=["Alpha", "Beta"], texts=["Gamma"], confirmed=True)
    a.error("cross/open", projects=["Beta", "Alpha"], confirmed=True)
    t.error("cross/revoke", ticket=grant["ticket"])
    pre = a.op("export-preview", format="qdpx", items=[j], codes=[d])
    (e.config.primary_dir / "Alpha" / "甲.txt").write_text("已修改", "utf8")
    a.error("exchange/export", ticket=pre["ticket"], confirmed=True)
    assert a.call("impact")["refi_imports"] == 0
    from types import SimpleNamespace

    from paper_rag import evidence_routes

    later = evidence_routes.time.monotonic() + 901
    monkeypatch.setattr(
        evidence_routes, "time", SimpleNamespace(monotonic=lambda: later)
    )
    a.error("cross/revoke", ticket=grant["ticket"])


def test_offline_packet_escape_long_cohort_and_unsure(library):
    e, c, _ = library
    s = Desk(c, e.config)
    text = [f"第{i}个选择，含</script><有意义>。" for i in range(13)]
    (e.config.primary_dir / "Alpha" / "重复.txt").write_text("\n\n".join(text), "utf8")
    codes = [s.create(f"概念{i}") for i in range(11)]
    selected = [s.save("重复.txt", t) for t in text]
    pre = s.write(
        "panel/preview",
        codes=codes,
        items=selected,
        people=2,
        title="盲审",
        question="独立复查",
    )
    r = dict(**s.write("panel/create", ticket=pre["ticket"], confirmed=True), rev=1)
    for n in (0, 1):
        data = packet(s, r, n)
        assert [x["text"] for x in data["items"]] == text
        ans = {
            x["key"]: {
                "state": "unsure" if n else "none",
                "reason": "依据不足",
                "marks": [],
            }
            for x in data["items"]
        }
        send(s, r, dict(ballot(data), answers=ans))
    s.write("panel/reveal", **r, confirmed=True)
    assert s.write("panel/detail", **r)["comparison"]["stats"] == {"存疑": 13}


def test_mount_does_not_receive_unpacked_files(tmp_path):
    from contextlib import closing

    from starlette.testclient import TestClient

    from paper_rag.config import add_mounted_primary_project
    from paper_rag.web_server import create_app
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_review_pipeline import make_engine

    root = tmp_path / "只读"
    root.mkdir()
    path = root / "甲.txt"
    original = "村名是什么？\n\n原来叫青何村。".encode()
    path.write_bytes(original)
    cfg = _write_test_config(tmp_path)
    add_mounted_primary_project(cfg, "外部", root)
    with closing(make_engine(cfg)) as e, TestClient(create_app(engine=e)) as c:
        s = Desk(c, e.config, "外部")
        _r, a, b, i, j = round_setup(s)
        data = s.give("qdpx", items=[i, j], codes=[a, b])
        s.error("exchange/preview", format="qdpx", payload=encoded(data))
        assert s.call("impact")["panels"] == 1
        assert c.post(
            "/api/project/delete", json={"project": "外部", "confirmed": True}
        ).is_success
        assert path.read_bytes() == original and list(root.iterdir()) == [path]
        assert not e.studio_store._conn.execute("SELECT 1 FROM qa_panels").fetchone()


def test_exchange_instructions_surfaces():
    from pathlib import Path

    from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT

    root = Path(__file__).resolve().parents[1]
    for text in (
        README_MAC_FULL_TXT,
        README_MAC_TEST_TXT,
        *(
            (root / page).read_text("utf8")
            for page in [
                "README.md",
                "USAGE.md",
                "安装与体验指南.md",
                ".github/workflows/release.yml",
                "docs/CHANGELOG_2026-12-20_v2.3.0.md",
            ]
        ),
    ):
        for term in ("QDC", "QDPX", "独立编码", "跨项目比较"):
            assert term in text, term
    assert "browser_exchange_e2e" in (root / ".github/workflows/ci.yml").read_text(
        "utf8"
    )
