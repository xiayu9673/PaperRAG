"""Phase 10. Identical denominators, revocable citations and bounded delivery."""

import json
import os

from paper_rag.evidence_resolver import Resolver
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_evidence_workbench import scan_quote
from tests.test_qualitative_comparison import Fieldwork, cell, example
from tests.test_review_pipeline import approve, post


def compare(s, **query):
    full = s.matrix(**query)
    packet = s.call("qa/overview", **query)
    grid = packet["matrix"]
    assert not packet["catalog"]["items"]
    for k in (
        "counts",
        "matched",
        "filters",
        "columns",
        "examined",
        "excluded",
        "totals",
        "unassigned",
        "read_pending",
    ):
        assert full[k] == grid[k]
    for row, condensed in zip(full["rows"], grid["rows"], strict=True):
        assert (
            row["case_id"] == condensed["case_id"]
            and row["counts"] == condensed["counts"]
        )
        for a, b in zip(row["cells"], condensed["cells"], strict=True):
            assert "evidence" not in b
            assert all(a[k] == v for k, v in b.items() if k != "basis" or b["summary"])
    return full, grid


def page(s, grid, case, code, n=0):
    return s.write(
        "drill",
        ticket=grid["screen"],
        targets=[{"case_id": case, "code_id": code, "page": n}],
    )


def test_condensed_parity_filters_denominators_and_cell_summary(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    _, second, parent, a, b, x, y = example(s)
    s.case("未访谈")
    s.save("甲.txt", "青何")
    for f in (
        {},
        {"direct": True},
        {"relation": "亲历"},
        {"formal": True},
        {"kind": "缺省"},
        {"intersect": a, "range": "case"},
        {"search": {"without": [a], "absence": "item"}},
        {"search": {"phrase": "原来"}},
    ):
        full, g = compare(s, filters=f, columns=[parent, a, b])
        assert g["unassigned"] == 1
        if g["rows"]:
            card = page(s, g, x, b)["cells"][0]
            for k in ("basis", "counts", "blocked", "evidence", "witnesses"):
                other = cell(full, x, b)[k]
                if isinstance(card[k], list):
                    assert sorted(card[k], key=lambda r: r["id"]) == sorted(
                        other, key=lambda r: r["id"]
                    )
                else:
                    assert card[k] == other
    _, g = compare(s, cases=[y])
    assert g["unassigned"] == 1
    assert not s.request(
        "qa/drill",
        serial=g["serial"],
        ticket=g["screen"],
        targets=[{"case_id": x, "code_id": parent}],
    ).is_success
    _, g = compare(s)
    c = page(s, g, x, parent)["cells"][0]
    s.write(
        "summary",
        ticket=g["ticket"],
        case_id=x,
        code_id=parent,
        basis=c["basis"],
        title="材料",
        body="按原句而非编码次数",
    )
    compare(s)
    s.mark(second, b, "withdraw")
    _, now = compare(s)
    assert cell(now, x, parent)["outdated"]
    assert s.book()["serial"] > g["serial"]


def test_byte_edit_even_with_restored_mtime_and_old_ticket(library, monkeypatch):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    _, _, p, _, _, x, _ = example(s)
    calls = []
    original = Resolver.resolve

    def seen(*args, **kw):
        calls.append(1)
        return original(*args, **kw)

    monkeypatch.setattr(Resolver, "resolve", seen)
    g = s.call("qa/overview")["matrix"]
    assert len(calls) == 2
    assert (
        s.call("qa/overview")["matrix"]["signature"] == g["signature"]
        and len(calls) == 2
    )
    path = e.config.primary_dir / "Alpha" / "甲.txt"
    st = path.stat()
    original_bytes = path.read_bytes()
    path.write_bytes(original_bytes.replace("青何村".encode(), "新村庄".encode()))
    assert path.stat().st_size == st.st_size
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert s.call("qa/overview")["matrix"]["counts"]["items"] == 0 and len(calls) > 2
    body = {
        "serial": g["serial"],
        "ticket": g["screen"],
        "targets": [{"case_id": x, "code_id": p}],
    }
    assert not s.request("qa/drill", **body).is_success
    assert not s.request("qa/matrix", serial=g["serial"], proof=g["proof"]).is_success
    path.write_bytes(original_bytes)
    assert s.call("qa/overview")["matrix"]["counts"]["items"] == 2
    path.rename(path.with_suffix(".moved"))
    assert s.call("qa/overview")["matrix"]["counts"]["items"] == 0


def test_stream_pages_proof_and_scope(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    qs = [f"模拟原句第{i:03}处" for i in range(103)]
    (e.config.theory_dir / "对照.txt").write_text("\n\n".join(qs), "utf8")
    keys = [s.save("对照.txt", q, "theory") for q in qs]
    code = s.create("资料")
    for k in keys:
        s.assign(k, code)
    x = s.case("单一案例", keys)
    response = s.request("qa/overview-stream")
    frames = [json.loads(z) for z in response.iter_lines()]
    assert any(z.get("step") == "核对原句" for z in frames)
    assert qs[0] not in response.text
    grid = frames[-1]["result"]["matrix"]
    all_ids = []
    for i, size in enumerate([50, 50, 3]):
        data = page(s, grid, x, code, i)
        assert len(data["items"]) == size
        c = data["cells"][0]
        assert c["pages"] == 3 and c["counts"]["items"] == 103
        all_ids.extend(x["id"] for x in c["evidence"])
    assert all_ids == keys
    for n in (-1, True, 3):
        assert not s.request(
            "qa/drill",
            serial=grid["serial"],
            ticket=grid["screen"],
            targets=[{"case_id": x, "code_id": code, "page": n}],
        ).is_success
    z = Fieldwork(client, e.config, "")
    assert not z.request(
        "qa/drill",
        serial=z.book()["serial"],
        ticket=grid["screen"],
        targets=[{"case_id": x, "code_id": code}],
    ).is_success
    s.mark(keys[0], code, "withdraw")
    assert not s.request(
        "qa/drill",
        serial=grid["serial"],
        ticket=grid["screen"],
        targets=[{"case_id": x, "code_id": code}],
    ).is_success


def test_no_stale_confirmed_or_scanned_material(library):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    doc = approve(client)
    version = post(client, "confirm", doc)["published_id"]
    old = s.save("甲.txt", "青何村", edition="original")
    new = s.save("甲.txt", "青河村", edition="confirmed", review_version=version)
    code = s.create("核验")
    for k in (old, new):
        s.assign(k, code)
    x = s.case("村名", [old, new])
    _, g = compare(s)
    assert page(s, g, x, code)["items"][0]["id"] == new
    post(client, "unconfirm", doc)
    assert not s.request(
        "qa/drill",
        serial=g["serial"],
        ticket=g["screen"],
        targets=[{"case_id": x, "code_id": code}],
    ).is_success
    _, g = compare(s)
    assert page(s, g, x, code)["items"][0]["id"] == old
    scan, ref, proof = scan_quote(s, client)
    s.assign(scan, code)
    y = s.case("对读", [scan])
    _, g = compare(s)
    assert page(s, g, y, code)["items"][0]["id"] == scan
    assert client.post(
        "/api/file/scan-citation", json=dict(ref, action="revoke", token=proof["token"])
    ).is_success
    _, current = compare(s)
    assert not cell(current, y, code)["counts"]["items"]
    assert not s.request(
        "qa/drill",
        serial=g["serial"],
        ticket=g["screen"],
        targets=[{"case_id": y, "code_id": code}],
    ).is_success


def test_single_case_drill_still_guards_other_sources(library, monkeypatch):
    e, client, _ = library
    s = Fieldwork(client, e.config)
    a = e.config.theory_dir / "额外记录甲.txt"
    b = e.config.theory_dir / "额外记录乙.txt"
    a.write_text("首份访谈", encoding="utf8")
    b.write_text("另一场访谈", encoding="utf8")
    code = s.create("访谈")
    first = s.save(a.name, "首份访谈", "theory")
    second = s.save(b.name, "另一场访谈", "theory")
    for k in (first, second):
        s.assign(k, code)
    x = s.case("甲", [first])
    y = s.case("乙", [second])
    calls = []
    resolve = Resolver.resolve

    def observed(self, item, **kw):
        calls.append(item["id"])
        return resolve(self, item, **kw)

    monkeypatch.setattr(Resolver, "resolve", observed)
    _, g = compare(s)
    calls.clear()
    assert page(s, g, x, code)["items"][0]["id"] == first
    assert calls == [first]
    targets = [{"case_id": k, "code_id": code} for k in (x, y)]
    both = s.write("drill", ticket=g["screen"], targets=targets)
    assert len(both["cells"]) == 2 and len(both["items"]) == 2
    b.write_text("内容有更改", encoding="utf8")
    assert not s.request(
        "qa/drill", serial=g["serial"], ticket=g["screen"], targets=targets[:1]
    ).is_success


def test_closing_instructions_surfaces():
    from pathlib import Path

    from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT

    root = Path(__file__).resolve().parents[1]
    for text in [
        README_MAC_TEST_TXT,
        README_MAC_FULL_TXT,
        *[
            (root / f).read_text("utf8")
            for f in (
                "README.md",
                "USAGE.md",
                "安装与体验指南.md",
                "docs/CHANGELOG_2026-12-20_v2.3.0.md",
                ".github/workflows/release.yml",
            )
        ],
    ]:
        for term in ("研究步骤", "添加并下一句", "继续上次", "重新核对"):
            assert term in text, term
    ci = (root / ".github/workflows/ci.yml").read_text("utf8")
    assert all(step in ci for step in ("browser_scale_e2e", "browser_closing_e2e"))
