"""Synthetic codebook maintenance and cross-round adjudication in Studio."""

import hashlib
import json
import zipfile
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.embedder import LocalEmbedder
from paper_rag.qualitative.nearby import rank, signals
from paper_rag.web_server import create_app
from tests.test_backup import archive_path, restore, run
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_qualitative_ai import Assistant, plan, reply
from tests.test_qualitative_comparison import Fieldwork
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine


class Tidy(Fieldwork):
    def op(self, name, **args):
        return self.call("qa/tidy/" + name, **args)

    def preview(self, kind, selected=None, **kw):
        return self.op(
            "prepare", kind=kind, serial=self.book()["serial"], selected=selected, **kw
        )

    def commit(self, p):
        return self.op("apply", ticket=p["ticket"], confirmed=True)

    def change(self, *a, **kw):
        return self.commit(self.preview(*a, **kw))

    def undo(self):
        return self.change(
            "undo",
            operation=next(
                x["id"] for x in self.op("catalog")["history"] if not x["undone"]
            ),
        )

    def compare(self, left, right):
        return self.op("compare", left=left, right=right)


def seed(s):
    return [s.save("甲.txt", k) for k in ("村名", "原来", "青何村")]


def trial(s, items, labels, finish=True):
    a = Assistant(s)
    p = plan(s, items=items)
    a.bind(p)
    if not finish:
        return a
    b = a.tool("get_analysis_batch")
    payload = reply(b)
    for row, u in zip(payload["units"], b["units"], strict=True):
        tag = labels[u["text"]]
        if tag == "?":
            row.update(outcome="uncertain", reason="材料不足")
        elif tag:
            name, definition, quote = tag
            start = u["text"].index(quote)
            row.update(
                outcome="suggest",
                proposals=[
                    {
                        "start": start,
                        "stop": start + len(quote),
                        "quote": quote,
                        "reason": "模拟",
                        "new": {"name": name, "definition": definition},
                    }
                ],
            )
    a.tool("submit_analysis_batch", **payload)
    a.tool("finish_analysis_task")
    return a


def rounds(s):
    items = seed(s)
    a = trial(
        s,
        items,
        {
            "村名": ("村名记录", "出现村名", "村名"),
            "原来": None,
            "青何村": ("曾用村名", "旧名", "青何村"),
        },
    )
    b = trial(
        s,
        list(reversed(items)),
        {
            "村名": ("记录村名", "提到村名", "村名"),
            "原来": None,
            "青何村": ("曾用村名", "旧名", "青何"),
        },
    )
    return a, b


def test_merge_preview_dedup_undo_keeps_later_decisions(library):
    e, c, _ = library
    s = Tidy(c, e.config)
    i, j, k = seed(s)
    a, b, dest = [s.create(n) for n in ("本人提交", "本人递交", "本人交件")]
    s.assign(i, a, b, dest, memo="共同")
    s.assign(j, a, b, memo="双重")
    s.assign(k, b, memo="单次")
    preview = s.preview("merge", [a, b], target=dest)
    assert (
        preview["overlap"] == 2 and preview["unique"] == 3 and preview["pending"] == 2
    )
    assert s.code(a)["state"] == "draft" and not s.op("catalog")["history"]
    assert s.request("qa/tidy/apply", ticket=preview["ticket"]).status_code == 409
    s.commit(preview)
    assert (
        s.request("qa/tidy/apply", ticket=preview["ticket"], confirmed=True).status_code
        == 409
    )
    assert s.code(dest)["count"] == 3 and s.code(dest)["pending"] == 2
    assert set(s.code(dest)["other_names"]) == {"本人提交", "本人递交"}
    s.mark(j, dest, "confirm", memo="单独复核")
    s.undo()
    assert s.code(a)["count"] == 2 and s.code(b)["count"] == 3
    assert s.code(dest)["count"] == 2 and not s.code(dest)["pending"]
    assert s.call("qa/item", id=j)["item"]["marks"]


def test_tree_atomic_rollback_and_stale_plans(library):
    e, c, _ = library
    s = Tidy(c, e.config)
    root = s.create("一级")
    child = s.create("二级", root)
    x = s.create("其他")
    target = s.create("归档")
    assert (
        s.request(
            "qa/tidy/prepare",
            serial=s.book()["serial"],
            kind="arrange",
            selected=[x, root],
            parent_id=child,
        ).status_code
        == 409
    )
    assert s.code(x)["rev"] == 1 and s.code(root)["rev"] == 1
    old = s.preview("arrange", [x, child], parent_id=target, state="active")
    s.create("改变序号")
    assert (
        s.request("qa/tidy/apply", ticket=old["ticket"], confirmed=True).status_code
        == 409
    )
    s.change("arrange", [x, child], parent_id=target, state="active")
    assert s.code(child)["parent_id"] == target and s.code(x)["state"] == "active"
    s.undo()
    assert s.code(child)["parent_id"] == root and s.code(x)["state"] == "draft"
    s.change("archive", [root, child])
    assert s.code(child)["state"] == s.code(root)["state"] == "archived"
    s.undo()
    assert s.code(child)["state"] == "draft"
    s.change("arrange", [child, x], state="active")
    s.apply("edit", child, name="后续改动")
    op = s.op("catalog")["history"][0]
    assert (
        s.request(
            "qa/tidy/prepare",
            kind="undo",
            operation=op["id"],
            serial=s.book()["serial"],
        ).status_code
        == 409
    )
    assert s.code(x)["state"] == "active"


def test_keep_apart_and_cache_only(library, tmp_path):
    e, c, _ = library
    s = Tidy(c, e.config)
    a = s.create("本人递交材料")
    b = s.create("自己提交材料")
    assert s.op("near", semantic=True)["fallback"]
    assert s.op("near")["pairs"]
    s.change("distinct", [a, b], reason="须分清主体")
    assert not s.op("near")["pairs"] and s.op("near")["ignored"] == 1
    s.apply("edit", b, definition="本人具体提交材料")
    assert s.op("near")["pairs"]
    assert "否定或豁免" in signals({"name": "必须本人到场"}, {"name": "不必本人到场"})
    with pytest.raises(FileNotFoundError):
        LocalEmbedder(cache_dir=tmp_path / "missing").cached_code_vectors(["测试"])
    assert not (tmp_path / "missing").exists()
    candidates = [{"id": "a", "name": "村里帮忙"}, {"id": "b", "name": "他人代办"}]
    assert rank(candidates, lambda _: [[0.5, 0.5], [0.5, 0.5]])[0][0]["left"] == "a"


def test_align_by_position_and_normalize_without_approval(library):
    e, c, _ = library
    s = Tidy(c, e.config)
    a, b = rounds(s)
    m = s.compare(a.task, b.task)
    assert (
        m["common"] == m["comparable"] == 3 and m["positive"] == 2 and m["mapped"] == 0
    )
    assert m["counts"] == {"同处异码": 1, "引文范围不同": 1, "双方均未编码": 1}
    r = next(x for x in m["rows"] if x["text"] == "村名")
    args = {
        "left": a.task,
        "right": b.task,
        "anchor": r["anchor"],
        "rev": 0,
        "basis": r["basis"],
        "decision": "采用左侧",
        "reason": "界定更清楚",
    }
    s.op("resolve", **args)
    assert s.request("qa/tidy/resolve", **args).status_code == 409
    reverse = next(x for x in s.compare(b.task, a.task)["rows"] if x["text"] == "村名")
    assert reverse["reviewed"] and reverse["history"][0]["decision"] == "采用右侧"
    dest = s.create("地名")
    keys = [r[k]["codes"][0]["alias"] for k in ("left", "right")]
    s.change("map", keys, target=dest, tasks=[a.task, b.task])
    assert not s.code(dest)["count"]
    assert all(not x["history"] for x in a.detail()["candidates"])
    assert a.detail()["candidates"][0]["recommended"] == dest
    m = s.compare(a.task, b.task)
    assert m["exact"] == 0 and m["mapped"] == 1 and m["positive"] == 2
    row = next(x for x in m["rows"] if x["text"] == "村名")
    assert row["needs_review"] and not row["reviewed"]
    s.change("unlink", keys)
    assert s.compare(a.task, b.task)["mapped"] == 0
    s.undo()
    assert s.compare(a.task, b.task)["mapped"] == 1
    s.apply("edit", dest, definition="改为只认现名")
    assert not a.detail()["candidates"][0]["recommended"]
    assert all(not x["valid"] for x in s.op("catalog")["aliases"])


def test_partial_one_sided_missing_scope_manual_and_stale(library):
    e, c, _ = library
    s = Tidy(c, e.config)
    i, j, k = seed(s)
    a = trial(
        s,
        [i, j, k],
        {"村名": ("名称", "现有名称", "村名"), "原来": None, "青何村": "?"},
    )
    b = trial(s, [j, i], {"村名": None, "原来": ("时间", "过去", "原来")})
    m = s.compare(a.task, b.task)
    assert m["common"] == 2 and m["union"] == 3 and m["comparable"] == 2
    assert m["counts"] == {"范围不重合": 1, "仅左侧编码": 1, "仅右侧编码": 1}
    assert s.compare(a.task, "manual")["comparable"] == 0
    dest = s.create("名称", definition="现有名称")
    s.assign(i, dest)
    assert s.compare(a.task, "manual")["comparable"] == 1
    z = trial(s, [i, j, k], {}, False)
    assert s.compare(a.task, z.task)["counts"] == {"回交未齐": 3}
    (e.config.primary_dir / "Beta").mkdir()
    other = Tidy(c, e.config, "Beta")
    assert (
        other.request("qa/tidy/compare", left=a.task, right=b.task).status_code == 409
    )
    assert other.request("qa/tidy/quotes", codes=[dest]).status_code == 409
    (e.config.primary_dir / "Alpha" / "甲.txt").write_text("替换后", "utf8")
    assert s.compare(a.task, b.task)["comparable"] == 0


@pytest.mark.parametrize("light", [True, False])
def test_restore_roundtrip_and_modified_journal(library, light):
    e, c, _ = library
    s = Tidy(c, e.config)
    a, b = rounds(s)
    x = s.create("地名")
    y = s.create("地名记录")
    s.assign(seed(s)[0], y)
    r = s.compare(a.task, b.task)["rows"][0]
    s.change("map", [r["left"]["codes"][0]["alias"]], tasks=[a.task], target=x)
    s.change("merge", [y], target=x)
    r = s.compare(a.task, b.task)["rows"][0]
    s.op(
        "resolve",
        left=a.task,
        right=b.task,
        anchor=r["anchor"],
        basis=r["basis"],
        decision="同义",
        reason="核对过",
        rev=0,
    )
    package = run(c, "create", light=light)
    assert package["format"] == "PaperRAG/8"
    assert restore(c, package)["switched"]
    t = Tidy(c, load_config(e.config.config_path))
    assert t.compare(a.task, b.task)["reviewed"] == 1
    assert len(t.op("catalog")["aliases"]) == 1
    t.undo()
    assert t.code(y)["state"] == "draft"
    path = archive_path(package)
    with zipfile.ZipFile(path) as z:
        files = {name: z.read(name) for name in z.namelist()}
    key = "records/studio/qa_arrangements"
    row, *rest = files[key].splitlines()
    files[key] = (
        b"\n".join([json.dumps({**json.loads(row), "payload": "{}"}).encode(), *rest])
        + b"\n"
    )
    manifest = json.loads(files["manifest.json"])
    manifest["hashes"][key] = hashlib.sha256(files[key]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(path, "w") as z:
        for name, raw in files.items():
            z.writestr(name, raw)
    run(c, "inspect", 400, name=package["name"])


def test_project_alias_lookup_and_teardown_on_mount(tmp_path):
    from paper_rag.qualitative import AUDIT_TABLES

    folder = tmp_path / "外部"
    folder.mkdir()
    path = folder / "甲.txt"
    original = "村名是什么？\n\n原来叫青何村。".encode()
    path.write_bytes(original)
    cfg = _write_test_config(tmp_path)
    add_mounted_primary_project(cfg, "只读", folder)
    with (
        closing(make_engine(cfg)) as engine,
        TestClient(create_app(engine=engine)) as client,
    ):
        s = Tidy(client, engine.config, "只读")
        a, b = rounds(s)
        target = s.create("旧称")
        v = s.compare(a.task, b.task)["rows"][0]
        k = v["left"]["codes"][0]["alias"]
        s.change("map", [k], tasks=[a.task], target=target)
        v = s.compare(a.task, b.task)["rows"][0]
        s.op(
            "resolve",
            left=a.task,
            right=b.task,
            anchor=v["anchor"],
            basis=v["basis"],
            decision="保留差异",
            rev=0,
        )
        impact = s.call("impact")
        assert (
            impact["arrangements"]
            == impact["aliases"]
            == impact["reconciliations"]
            == 1
        )
        assert client.post(
            "/api/project/delete", json={"project": "只读", "confirmed": True}
        ).is_success
        for table in AUDIT_TABLES:
            assert not engine.studio_store._conn.execute(
                f"SELECT 1 FROM {table} WHERE space_id=?", (s.scope["space_id"],)
            ).fetchone()
        assert path.read_bytes() == original and list(folder.iterdir()) == [path]


def test_alias_is_exact_preserves_historical_evidence_after_task_deletion(library):
    e, c, _ = library
    s = Tidy(c, e.config)
    i, j, _ = seed(s)
    a = trial(
        s,
        [i, j],
        {"村名": ("名称", "村的名称", "村名"), "原来": ("名称", "历史名称", "原来")},
    )
    b = trial(s, [j, i], {"原来": None, "村名": ("地点", "归属地", "村名")})
    code = s.create("地名")
    found = s.op("near", tasks=[a.task])["pairs"][0]
    assert found["left"] != found["right"]
    row = s.compare(a.task, b.task)["rows"][0]
    key = row["left"]["codes"][0]["alias"]
    assert (
        s.request(
            "qa/tidy/prepare",
            serial=s.book()["serial"],
            kind="map",
            selected=[key],
            tasks=[b.task],
            target=code,
        ).status_code
        == 409
    )
    s.change("map", [key], target=code, tasks=[a.task])
    assert s.code(code)["other_names"] == ["名称"]
    assert [p["recommended"] for p in a.detail()["candidates"]] == [code, None]
    row = s.compare(a.task, b.task)["rows"][0]
    s.op(
        "resolve",
        left=a.task,
        right=b.task,
        anchor=row["anchor"],
        basis=row["basis"],
        decision="暂缓",
        rev=0,
    )
    assert not s.compare(a.task, b.task)["reviewed"]
    s.call("qa/ai/delete", task=a.task, confirmed=True, rev=a.detail()["rev"])
    assert not s.call("impact")["reconciliations"]
    assert s.op("catalog")["aliases"][0]["alias"] == key
    assert not s.code(code)["count"]
    s.undo()
    assert not s.op("catalog")["aliases"]


def test_repeated_text_offsets_and_manual_pending(library):
    e, c, _ = library
    s = Tidy(c, e.config)
    (e.config.primary_dir / "Alpha" / "乙.txt").write_text(
        "去了，去了，没再去。", "utf8"
    )
    item = s.save("乙.txt", "去了，去了，没再去。")

    def repeated(start):
        agent = Assistant(s)
        agent.bind(plan(s, items=[item]))
        batch = agent.tool("get_analysis_batch")
        data = reply(
            batch,
            [
                {
                    "start": start,
                    "stop": start + 2,
                    "quote": "去了",
                    "reason": "同一句里重复",
                    "new": {"name": "到场", "definition": "本人前往"},
                }
            ],
        )
        agent.tool("submit_analysis_batch", **data)
        agent.tool("finish_analysis_task")
        return agent

    first = repeated(0)
    second = repeated(3)
    assert s.compare(first.task, second.task)["counts"] == {"引文范围不同": 1}
    target = s.create("本人到场")
    source = s.create("到场")
    s.assign(item, source)
    s.change("merge", [source], target=target)
    assert s.compare(first.task, "manual")["counts"] == {"人工待复核": 1}
    s.mark(item, target, "confirm")
    assert s.compare(first.task, "manual")["comparable"] == 1


def test_one_long_group_is_counted_once_and_uncertainty_excluded(library):
    e, c, _ = library
    s = Tidy(c, e.config)
    whole = "甲" * 2500 + "。" + "乙" * 2200 + "。"
    (e.config.primary_dir / "Alpha" / "长.txt").write_text(whole, "utf8")
    item = s.save("长.txt", whole)

    def partial(uncertain):
        agent = Assistant(s)
        preview = plan(s, items=[item])
        assert len(preview["units"]) > 1
        agent.bind(preview)
        for key in preview["batches"]:
            batch = agent.tool("get_analysis_batch", batch=key)
            data = reply(batch)
            if uncertain:
                data["units"][-1]["outcome"] = "uncertain"
            agent.tool("submit_analysis_batch", **data)
        agent.tool("finish_analysis_task")
        return agent

    first, second = partial(True), partial(False)
    r = s.compare(first.task, second.task)
    assert r["common"] == r["union"] == 1 and not r["positive"]
    assert r["counts"] == {"存疑或缺上下文": 1}
    assert r["rows"][0]["text"] == whole


def test_search_finds_shared_passage_and_rules_without_common_name():
    rows = [
        {
            "id": "a",
            "name": "学徒",
            "definition": "在工作场所接受指导",
            "_anchors": {"one"},
        },
        {
            "id": "b",
            "name": "跟师",
            "definition": "在工作场所接受指导",
            "_anchors": set(),
        },
        {"id": "c", "name": "工厂", "definition": "规模", "_anchors": {"one"}},
    ]
    found, _ = rank(rows)
    assert {(p["left"], p["right"]) for p in found} == {("a", "b"), ("a", "c")}
    assert any("共用 1 处原句" in p["reasons"] for p in found)


def test_undo_cannot_replace_later_unlink(library):
    e, c, _ = library
    s = Tidy(c, e.config)
    a, b = rounds(s)
    code = s.create("旧名")
    other = s.create("曾用名")
    alias = s.compare(a.task, b.task)["rows"][0]["left"]["codes"][0]["alias"]
    s.change("map", [alias], target=code, tasks=[a.task])
    s.change("unlink", [alias])
    old = s.op("catalog")["history"][0]["id"]
    s.change("map", [alias], target=other, tasks=[a.task])
    s.change("unlink", [alias])
    assert (
        s.request(
            "qa/tidy/prepare", serial=s.book()["serial"], kind="undo", operation=old
        ).status_code
        == 409
    )
    assert s.op("catalog")["aliases"] == []
    s.undo()
    assert s.op("catalog")["aliases"][0]["code_id"] == other
    s.undo()
    s.undo()
    assert s.op("catalog")["aliases"][0]["code_id"] == code


def test_bookkeeping_instructions_across_surfaces():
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
        assert "近义" in text and "复核" in text and "码本" in text
    js = (root / "src/paper_rag/web/curation.js").read_text("utf8")
    assert all(
        term in js
        for term in (
            "近义概念",
            "码本整理",
            "一致性复核",
            "待复核",
            "归一后一致",
            "整理记录",
        )
    )
