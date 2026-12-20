"""D2 tests for focus-3 protocol: structured condition citations, projection isolation,
high-risk recheck triggers, and bounded independent second-opinion verification.

Uses synthetic fictional excerpts and disposable temporary libraries only.
"""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import set_llm_config
from paper_rag.consistency import decision, focused, offline, scope
from paper_rag.feedback import InputProblem
from paper_rag.privacy.service import Board
from paper_rag.review_eval import transport
from paper_rag.web_server import create_app
from tests.test_consistency import send, wait
from tests.test_consistency_decision import FROZEN_CASES, disposable_pair
from tests.test_privacy import SECRET, Work


def _focus3_payload(
    *,
    kind: str,
    reason_code: str,
    person: str = "na",
    appointment: str = "na",
    event: str = "na",
    applicability: dict | None = None,
    main: list,
    used: list = (),
    conditions: list = (),
    reason: str = "已按条件核验",
    gap: list = (),
    conflict: list = (),
) -> str:
    return json.dumps(
        {
            "kind": kind,
            "reason_code": reason_code,
            "person": person,
            "appointment": appointment,
            "event": event,
            "applicability": applicability,
            "main": main,
            "used": list(used),
            "conditions": list(conditions),
            "reason": reason,
            "gap": list(gap),
            "conflict": list(conflict),
        },
        ensure_ascii=False,
    )


def _plan_v3(env, *, reading="full", support_ids=(), recheck_of=None, model="m1", recipient="r1"):
    pair_view = next(p for p in env.ledger.get(env.ctx)["pairs"] if p["id"] == env.pair_id)
    body = dict(
        env.ctx,
        protocol=focused.PROTOCOL_V3,
        mode="local",
        reading=reading,
        basis_revision=pair_view["basis_revision"],
        gap_revision=pair_view["gap_revision"],
        support_ids=list(support_ids),
        client="offline",
        policy=env.case.get("policy_side") is not None,
        pair_id=env.pair_id,
    )
    if recheck_of:
        body["recheck_of"] = recheck_of
    client = transport.Client("offline", model, recipient)
    return focused.formulate(env.ledger, body, client, None)


def test_d2_focus3_contract_valid_and_invalid_receipts(tmp_path):
    case = FROZEN_CASES["P1a"]
    with disposable_pair(tmp_path, case, name="f3_contract") as env:
        plan = _plan_v3(env)
        assert plan.preview()["protocol"] == "focus-3"
        msgs = plan.packet.messages()
        assert "reason_code" in msgs[0]["content"]
        # First round must not include local keyword-index cards or other opinions.
        user_payload = json.loads(msgs[1]["content"])
        assert set(user_payload) == {"main", "rows"}
        convert = {k: next(c for c, part in plan.parts.items() if part["id"] == uid) for k, uid in env.order.items()}
        rows = case["rows"]

        valid_raw = _focus3_payload(
            kind="N",
            reason_code="exempt",
            applicability={
                "policy_side": "L",
                "subject": "东杉站办证人员",
                "trigger": "星期日办证",
                "obligation": "当天缴费",
                "exception": "met",
            },
            main=[rows["L"], rows["R"]],
            used=[[convert["L1"], rows["L1"]], [convert["R1"], rows["R1"]]],
            conditions=[
                {
                    "facet": "policy",
                    "relation": "exclude",
                    "refs": [convert["L1"], convert["R1"]],
                    "note": "附页规定星期日免缴且办理日为星期日",
                }
            ],
            reason="满足星期日免缴例外要件",
        )
        fields, hits = plan.packet.parse(valid_raw)
        hit = hits[0]
        assert hit["protocol"] == "focus-3"
        assert hit["kind"] == "N"
        assert hit["focus3"]["reason_code"] == "exempt"
        assert len(hit["focus3"]["conditions"][0]["locations"]) == 2
        assert hit["focus3"]["conditions"][0]["locations"][0]["exact"] == rows["L1"]

        # 1. Reject incompatible kind + reason_code.
        with pytest.raises(InputProblem):
            plan.packet.parse(
                _focus3_payload(
                    kind="R",
                    reason_code="exempt",
                    applicability={"policy_side": "L", "subject": "人", "trigger": "日", "obligation": "缴", "exception": "met"},
                    main=[rows["L"], rows["R"]],
                    used=[[convert["L1"], rows["L1"]]],
                )
            )

        # 2. Reject wrong policy_side in applicability.
        with pytest.raises(InputProblem):
            plan.packet.parse(
                _focus3_payload(
                    kind="N",
                    reason_code="exempt",
                    applicability={"policy_side": "R", "subject": "人", "trigger": "日", "obligation": "缴", "exception": "met"},
                    main=[rows["L"], rows["R"]],
                    used=[[convert["L1"], rows["L1"]]],
                )
            )

        # 3. Reject unsourced bridge ref in conditions (code not in used!).
        with pytest.raises(InputProblem):
            plan.packet.parse(
                _focus3_payload(
                    kind="N",
                    reason_code="exempt",
                    applicability={"policy_side": "L", "subject": "人", "trigger": "日", "obligation": "缴", "exception": "met"},
                    main=[rows["L"], rows["R"]],
                    used=[[convert["L1"], rows["L1"]]],
                    conditions=[
                        {"facet": "policy", "relation": "exclude", "refs": [convert["R1"]], "note": "未引用的补证"}
                    ],
                )
            )

        # 4. Reject conflict citing an unreferenced code.
        with pytest.raises(InputProblem):
            plan.packet.parse(
                _focus3_payload(
                    kind="N",
                    reason_code="exempt",
                    applicability={"policy_side": "L", "subject": "人", "trigger": "日", "obligation": "缴", "exception": "met"},
                    main=[rows["L"], rows["R"]],
                    used=[[convert["L1"], rows["L1"]]],
                    conflict=[[convert["R1"], rows["R1"], "未在used中引用的反证"]],
                )
            )


def test_d2_focus3_recheck_triggers_bounded_second_opinion_and_disagreement(tmp_path):
    # Use a case where local rules cannot verify (unrecognized phrasing), and assistant omits conditions -> triggers recheck!
    case = {
        "type": "阶段",
        "policy_side": None,
        "rows": {
            "L": "老粮仓屋顶最初铺的是青瓦。",
            "R": "老粮仓屋顶后来换成了铁皮瓦。",
            "L1": "铺青瓦是建仓时候的做法。",
            "R1": "换铁皮瓦是修缮后的做法。",
        },
    }
    with disposable_pair(tmp_path, case, name="f3_recheck") as env:
        plan1 = _plan_v3(env, model="first-model", recipient="provider-A")
        convert1 = {k: next(c for c, part in plan1.parts.items() if part["id"] == uid) for k, uid in env.order.items()}
        rows = case["rows"]
        # First reading gives definite N WITHOUT structured condition citations -> triggers recheck_recommended!
        raw1 = _focus3_payload(
            kind="N",
            reason_code="compatible_other",
            main=[rows["L"], rows["R"]],
            used=[[convert1["L1"], rows["L1"]], [convert1["R1"], rows["R1"]]],
            conditions=[],
            reason="前后两次屋顶改造可并存",
        )
        fields1, hits1 = plan1.packet.parse(raw1)
        hit1 = hits1[0]
        cited1 = hit1.pop("citations")
        active1 = SimpleNamespace(plan=plan1, scope=env.ctx, attempt="read-1")
        with env.core._transaction():
            focused.bind(env.ledger, active1, hit1, cited1, env.live, fields1)
            env.ledger.add_pair(env.ctx["run_id"], env.snap, dict(hit1, attempt="read-1"))

        assert hit1["kind"] == "N"
        out1 = hit1["adjudication"]["outcome"]
        assert out1["disposition"] == "kept_unverified_local"
        assert out1["local_verified"] is False
        assert out1["recheck_recommended"] is True
        assert "missing_condition_evidence" in out1["recheck_reasons"]

        # Second independent bounded recheck: fresh slot prefix, zero leakage of first opinion!
        plan2 = _plan_v3(env, recheck_of="read-1", model="second-model", recipient="provider-B")
        assert plan2.preview()["recheck"] is True
        msgs2 = plan2.packet.messages()
        wire2 = json.dumps(msgs2, ensure_ascii=False)
        assert "前后两次屋顶改造可并存" not in wire2
        assert "first-model" not in wire2
        assert "provider-A" not in wire2
        # Slot codes must be fresh and distinct from round-1 b1/b2.
        convert2 = {k: next(c for c, part in plan2.parts.items() if part["id"] == uid) for k, uid in env.order.items()}
        assert convert2["L1"] != convert1["L1"] and convert2["L1"].startswith("r")

        # Second model disagrees (says C fact_conflict) -> held as U with peer_recheck_disagreement!
        raw2 = _focus3_payload(
            kind="C",
            reason_code="fact_conflict",
            main=[rows["L"], rows["R"]],
            used=[[convert2["L1"], rows["L1"]]],
            conditions=[{"facet": "stage", "relation": "counter", "refs": ["L", "R"], "note": "屋顶材料说法相反"}],
            reason="两端对屋顶材料叙述相反",
        )
        fields2, hits2 = plan2.packet.parse(raw2)
        hit2 = hits2[0]
        cited2 = hit2.pop("citations")
        active2 = SimpleNamespace(plan=plan2, scope=env.ctx, attempt="read-2")
        with env.core._transaction():
            focused.bind(env.ledger, active2, hit2, cited2, env.live, fields2)
            env.ledger.add_pair(env.ctx["run_id"], env.snap, dict(hit2, attempt="read-2"))

        assert hit2["kind"] == "U"
        assert hit2["semantic_disagreement"] is True
        assert hit2["adjudication"]["outcome"]["trigger_rule"] == "peer_recheck_disagreement"
        assert hit2["adjudication"]["outcome"]["peer_agreement"] is False
        assert hit2["adjudication"]["outcome"]["recheck_recommended"] is False

        # Bounded: attempting a second recheck on read-1 or chaining off read-2 MUST be refused!
        with pytest.raises(InputProblem):
            _plan_v3(env, recheck_of="read-1", model="third-model", recipient="provider-C")
        with pytest.raises(InputProblem):
            _plan_v3(env, recheck_of="read-2", model="third-model", recipient="provider-C")

        # Export redacts focus3 private details and validates cleanly.
        exp = env.ledger.handle("export", dict(env.ctx, confirmed=True, include_supports=True))
        restored = offline.restore(exp)
        assert restored["pairs"]
        target_p = next(p for p in restored["pairs"] if p["id"] == env.pair_id)
        ops_blob = json.dumps(target_p["opinions"], ensure_ascii=False)
        assert "铺青瓦是建仓时候的做法" not in ops_blob
        assert "read-1" not in ops_blob and "read-2" not in ops_blob
        assert all("focus3" not in o for o in target_p["opinions"])


def test_d2_missing_premise_never_recommends_second_model_and_projected_copy_isolates_local_check(tmp_path):
    # 1. Missing premise (E20a) must hold U and NEVER recommend asking a second model on the same missing evidence.
    case = FROZEN_CASES["E20a"]
    with disposable_pair(tmp_path, case, name="f3_no_recheck_on_missing") as env:
        plan = _plan_v3(env)
        convert = {k: next(c for c, part in plan.parts.items() if part["id"] == uid) for k, uid in env.order.items()}
        rows = case["rows"]
        raw = _focus3_payload(
            kind="N",
            reason_code="different_stage",
            event="different_stage",
            main=[rows["L"], rows["R"]],
            used=[[convert["R1"], rows["R1"]]],
            conditions=[{"facet": "stage", "relation": "exclude", "refs": ["R", convert["R1"]], "note": "右侧指首次接单"}],
            reason="启用与首次接单不是同一阶段",
        )
        fields, hits = plan.packet.parse(raw)
        hit = hits[0]
        cited = hit.pop("citations")
        active = SimpleNamespace(plan=plan, scope=env.ctx, attempt="miss-1")
        with env.core._transaction():
            focused.bind(env.ledger, active, hit, cited, env.live, fields)
        assert hit["kind"] == "U"
        assert hit["adjudication"]["outcome"]["disposition"] == "held_missing"
        assert hit["adjudication"]["outcome"]["recheck_recommended"] is False

    # 2. Projected anonymized copy: local focus-3 assessment uses ONLY the approved projected copy (never raw names!).
    proj_case = {
        "type": "人物",
        "policy_side": None,
        "rows": {
            "L": "南岗厂周沐生平第一次转正是2011年。",
            "R": "西渠厂周沐生平第一次转正是2014年。",
            "L1": "两家厂档案里有两位同名的周沐，各是各的人。",
        },
    }
    with disposable_pair(tmp_path, proj_case, name="f3_projected") as env:
        vault_root = tmp_path / "f3_projected" / "vault"
        board = Board(env.core, root=vault_root)
        env.ledger.privacy = board
        w = Work(board, "isolated")
        cat = env.ledger.open({"project": "isolated"})
        w.ask("add", sources=cat["files"], scan=False)
        for doc_id, doc in list(w.data["docs"].items()):
            for i, u in enumerate(doc["units"]):
                pos = u["text"].find("周沐")
                if pos >= 0:
                    w.ask(
                        "edit",
                        doc=doc_id,
                        unit=i,
                        field="text",
                        kind="person",
                        choice="mask",
                        start=pos,
                        stop=pos + 2,
                        exact="周沐",
                    )
            w.approve(doc_id)
        session = w.ctx["session"]
        body = dict(
            env.ctx,
            protocol=focused.PROTOCOL_V3,
            mode="local",
            reading="full",
            projected=True,
            privacy_session=session,
            basis_revision=0,
            gap_revision=0,
            client="offline",
            policy=False,
            pair_id=env.pair_id,
        )
        plan = focused.formulate(env.ledger, body, transport.Client("offline", "m", "r"), board)
        wire = json.dumps(plan.packet.messages(), ensure_ascii=False)
        assert "周沐" not in wire and "〔人物临时" in wire
        convert = {k: next(c for c, part in plan.parts.items() if part["id"] == uid) for k, uid in env.order.items()}
        # Model quotes using the projected text only!
        raw = _focus3_payload(
            kind="N",
            reason_code="distinct_person",
            person="distinct",
            main=[plan.parts["L"]["text"], plan.parts["R"]["text"]],
            used=[[convert["L1"], plan.parts[convert["L1"]]["text"]]],
            conditions=[
                {"facet": "identity", "relation": "exclude", "refs": [convert["L1"]], "note": "两位同名各是各的人"}
            ],
            reason="档案明确说明并非同一人",
        )
        fields, hits = plan.packet.parse(raw)
        hit = hits[0]
        cited = hit.pop("citations")
        active = SimpleNamespace(plan=plan, scope=env.ctx, attempt="proj-1")
        with env.core._transaction():
            focused.bind(env.ledger, active, hit, cited, env.live, fields)
            env.ledger.add_pair(env.ctx["run_id"], env.snap, dict(hit, attempt="proj-1"))
        # Witness is mapped back to local original coordinates, while local assessment saw only projected wording!
        assert hit["kind"] == "N"
        assert "周沐" in hit["witness"][0]["exact"]
        adj_ev = hit["adjudication"]["local"]["support_locations"]
        assert adj_ev and all("周沐" not in ev["exact"] and "〔人物临时" in ev["exact"] for ev in adj_ev)
        board.close()


def test_d2_focus3_end_to_end_http_api_with_capability_advertisement(tmp_path):
    case = FROZEN_CASES["M1a"]
    with disposable_pair(tmp_path, case, name="f3_http") as env:
        price = {"provider": "openai_compatible", "model": "sim-v3", "base_url": "https://offline.invalid/v1"}
        set_llm_config(env.engine.config.config_path, api_key="none", **price)

        calls = []

        def fake_llm(**params):
            calls.append(params["messages"])
            body = json.loads(params["messages"][1]["content"])
            row = body["rows"][0]
            return _focus3_payload(
                kind="N",
                reason_code="distinct_person",
                person="distinct",
                main=[body["main"]["L"][1], body["main"]["R"][1]],
                used=[[row[0], row[-1]]],
                conditions=[{"facet": "identity", "relation": "exclude", "refs": [row[0]], "note": "两位同名各是各的人"}],
                reason="两家厂档案明确为同名异人",
            )

        app = create_app(engine=env.engine, llm_transport_override=fake_llm)
        with TestClient(app, headers={"X-PaperRAG-Library": backup.workspace(env.engine.config)}) as client:
            assert client.post("/api/review/job_price", json=dict(price, input=1, output=1, currency="CNY")).is_success
            report = send(client, "get", env.ctx)
            assert "focus-3" in report["protocols"] and "focus-2" in report["protocols"]
            req = dict(
                env.ctx,
                pair_id=env.pair_id,
                basis_revision=0,
                gap_revision=0,
                protocol="focus-3",
                mode="local",
                reading="full",
                client="api",
            )
            grant = send(client, "preview", req)
            assert grant["protocol"] == "focus-3"
            send(client, "start", req, ticket=grant["ticket"], version=grant["version"], confirmed=True)
            after = wait(client, env.ctx)
            p = next(x for x in after["pairs"] if x["id"] == env.pair_id)
            op = p["opinions"][-1]
            assert op["protocol"] == "focus-3"
            assert op["kind"] == "N"
            assert op["focus3"]["reason_code"] == "distinct_person"
            assert op["adjudication"]["outcome"]["trigger_rule"] == "condition_excluded_confirmed"
            assert len(calls) == 1
