"""Integration across the two interview workbenches and the qualitative workspace.
Only synthetic transcripts and disposable study roots. No live credentials or model calls.
"""

import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import load_config
from paper_rag.web_server import create_app
from tests.test_backup import restore, run
from tests.test_consistency import FIRST, SECOND, add, start
from tests.test_consistency import fixture as fixture  # noqa: PLC0414
from tests.test_privacy import Work
from tests.test_privacy import setup_board as setup_board  # noqa: PLC0414
from tests.test_qualitative_ai import Assistant, plan
from tests.test_qualitative_comparison import Fieldwork, cell
from tests.test_qualitative_exchange import Desk
from tests.test_qualitative_findings import freeze, preview, render


@pytest.mark.parametrize("light", [True, False])
def test_saved_pair_is_one_set_of_evidence_through_coding_and_restore(
    fixture, tmp_path, monkeypatch, light
):
    ledger, core, scope, _, refs = fixture
    cfg = core.engine.config
    monkeypatch.setattr(backup, "default_folder", lambda: tmp_path / "backups")
    body, snap = start(fixture)
    pid = add(fixture, body, snap)["pair_id"]
    base = {
        **body,
        "pair_id": pid,
        "revision": 0,
        "title": "领取口径",
        "reason": "保留相反说法",
        "confirmed": True,
    }
    ledger.handle("decision", dict(base, choice="conflict", note="按原声保留两种说法"))
    decision = dict(base, revision=1, roles=["反例", "支持"])
    ledger.handle("promote", decision)
    with TestClient(
        create_app(engine=core.engine, privacy_root_override=tmp_path / "private")
    ) as client:
        s = Fieldwork(client, cfg)
        assert s.scope == scope
        entries = {i["quote"]: i["id"] for i in s.catalog()["items"]}
        assert set(entries) == {"没领过", SECOND}
        left, right = entries["没领过"], entries[SECOND]
        assert s.call("qa/item", id=left)["item"]["selector"]["start"] == FIRST.rindex(
            "没领过"
        )
        parent = s.create("领取经历")
        neg = s.create("否认领取", parent)
        pos = s.create("本人领过", parent)
        s.assign(left, neg)
        s.assign(right, pos)
        case = s.case("两次访谈", [left, right])
        ledger.handle("promote", decision)
        assert len(s.catalog()["items"]) == 2
        for k in (left, right):
            assert (
                ledger.handle("origins", dict(scope, item_id=k))["links"][0]["id"]
                == pid
            )
        before = s.call("qa/overview")
        assert before["matrix"]["counts"] == {"items": 2, "marks": 2, "sources": 2}
        assert (
            cell(s.matrix({"role": "反例"}), case, parent)["evidence"][0]["id"] == left
        )
        assert (
            cell(s.matrix({"role": "支持"}), case, parent)["evidence"][0]["id"] == right
        )
        saved = freeze(s, preview(s, matrix=True, quotes=True))
        archive = run(client, "create", light=light)
        core.handle("unconfirm", refs["甲"])
        assert not s.call("qa/item", id=left)["proof"]["valid"]
        assert s.call("qa/overview")["matrix"]["counts"]["items"] == 1
        assert not s.write("results-preview", snapshot_id=saved)["ticket"]
        assert restore(client, archive)["switched"]
        t = Fieldwork(client, load_config(cfg.config_path))
        assert not s.request("qa/overview").is_success
        assert t.write("results-preview", snapshot_id=saved)["comparison"]["same"]
        assert t.call("qa/overview")["matrix"]["counts"] == before["matrix"]["counts"]
        item = t.call("resolve", id=left)["item"]
        assert len(item["conflicts"]) == 1 and item["uses"][0]["role"] == "反例"
        # Replay ledgers stay at the original installation. No dangling link after restore.
        result = client.post(
            "/api/consistency/origins",
            headers=t.headers,
            json=dict(t.scope, item_id=left),
        )
        assert result.is_success and not result.json()["links"]


def test_private_replacements_are_not_a_second_draft_or_mcp_permission(
    setup_board, tmp_path
):
    board, _ = setup_board
    w = Work(board)
    w.add("甲")
    doc = next(iter(w.data["docs"]))
    marker = "PrivateOnlyAlias73"
    w.ask(
        "edit",
        doc=doc,
        unit=0,
        field="text",
        start=3,
        stop=6,
        exact="江墨兰",
        choice="general",
        kind="person",
        general=marker,
    )
    w.approve(doc)
    redacted = w.ask("preview", doc=doc, fmt="txt")
    assert marker in redacted["text"]
    engine = board.core.engine
    with TestClient(
        create_app(engine=engine, privacy_root_override=tmp_path / "private")
    ) as client:
        s = Desk(client, engine.config)
        k = s.save("甲.txt", "600元", edition="original")
        code = s.create("补贴金额")
        s.assign(k, code)
        s.case("案例甲", [k])
        assert s.call("qa/item", id=k)["item"]["exact"] == "600元"
        assert len(s.catalog()["items"]) == 1
        authorized = plan(s, items=[k], codes=[code])
        agent = Assistant(s)
        assert not agent.request("get_analysis_batch").is_success
        agent.bind(authorized)
        data = agent.tool("get_analysis_batch")
        assert [unit["text"] for unit in data["units"]] == ["600元"]
        assert not agent.request("get_review_batch").is_success
        assert not agent.request("privacy").is_success
        outgoing = json.dumps(data, ensure_ascii=False)
        assert marker not in outgoing and "江墨兰" not in outgoing
        view = preview(s, matrix=True, quotes=True)
        result = render(s, view)
        assert result.is_success and "600元" in result.text
        assert marker not in result.text and "江墨兰" not in result.text
        with ZipFile(BytesIO(s.give("qdpx", items=[k], codes=[code]))) as z:
            payload = b"".join(z.read(n) for n in z.namelist())
            assert marker.encode() not in payload and "江墨兰".encode() not in payload
        assert marker in w.ask("preview", doc=doc, fmt="txt")["text"]
