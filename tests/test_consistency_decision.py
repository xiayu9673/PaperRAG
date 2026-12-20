"""Characterization, D0 lifecycle/replay, and D1 per-condition comparability tests.

Uses synthetic fictional excerpts and disposable temporary libraries only.
No real transcripts, accounts, model credentials, or network calls are used.
"""

from __future__ import annotations

import json
import os
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from paper_rag.consistency import comparison, decision, focused, offline, review, scope, support
from paper_rag.consistency.ledger import Ledger
from paper_rag.consistency.service import Consistency
from paper_rag.evidence_store import fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.review_core import ReviewCore
from tests.test_review_pipeline import _write_test_config, make_engine

# Frozen fictional excerpts, recorded direct receipts, and pre-D1 local snapshots.
FROZEN_CASES = {
    "M1a": {
        "type": "人物",
        "policy_side": None,
        "rows": {
            "L": "南岗厂周沐生平第一次转正是2011年。",
            "R": "西渠厂周沐生平第一次转正是2014年。",
            "L1": "两家厂档案里有两位同名的周沐，各是各的人。",
        },
        "receipt": {
            "kind": "N",
            "reason": "两家厂档案里有两位同名周沐，并非同一人",
            "used": ["L1"],
            "spans": {"L": [0, 19], "R": [0, 19], "L1": [0, 21]},
        },
        "legacy_local": {
            "status": "excluded",
            "reason": "两端有明确的不同对象说明，不据此认定同一人。",
            "criteria": [
                {"name": "主体", "status": "excluded", "reason": "两端有明确的不同对象说明，不据此认定同一人。", "values": {}, "refs": []},
                {"name": "事件", "status": "supported", "reason": "两段日期不重叠，请确认所说的是同一次动作。", "values": {"disjoint": True}, "refs": []},
                {"name": "政策", "status": "na", "reason": "未引用政策原件。", "values": {"risk": False}, "refs": []},
            ],
        },
        "legacy_kind": "U",
        "legacy_trigger": "legacy_disjoint_override",
        "d1_kind": "N",
        "d1_trigger": "condition_excluded_confirmed",
    },
    "J1c": {
        "type": "任职",
        "policy_side": None,
        "rows": {
            "L": "卢和2016年在松浦镇第一次当站长。",
            "R": "卢和2019年在竹屿镇第一次当站长。",
            "R1": "同一位卢和从松浦调到竹屿，各说首次到本镇任职。",
        },
        "receipt": {
            "kind": "N",
            "reason": "同一人从松浦调到竹屿，各说首次到本镇任职",
            "used": ["R1"],
            "spans": {"L": [0, 18], "R": [0, 18], "R1": [0, 23]},
        },
        "legacy_local": {
            "status": "supported",
            "reason": "有跨时段的身份说明，仍须核对该处指代。",
            "criteria": [
                {"name": "主体", "status": "supported", "reason": "有跨时段的身份说明，仍须核对该处指代。", "values": {}, "refs": []},
                {"name": "事件", "status": "supported", "reason": "两段日期不重叠，请确认所说的是同一次动作。", "values": {"disjoint": True}, "refs": []},
                {"name": "政策", "status": "na", "reason": "未引用政策原件。", "values": {"risk": False}, "refs": []},
            ],
        },
        "legacy_kind": "U",
        "legacy_trigger": "legacy_disjoint_override",
        "d1_kind": "N",
        "d1_trigger": "condition_excluded_confirmed",
    },
    "E1a": {
        "type": "阶段",
        "policy_side": None,
        "rows": {
            "L": "榆瓦线第一次开通是在2013年。",
            "R": "榆瓦线首次公开售票载客是在2015年。",
            "L1": "开通是指内部空车联调，没有接待任何乘客。",
        },
        "receipt": {
            "kind": "N",
            "reason": "左侧指内部空车联调，右侧指首次公开售票载客",
            "used": ["L1"],
            "spans": {"L": [0, 16], "R": [0, 19], "L1": [0, 20]},
        },
        "legacy_local": {
            "status": "supported",
            "reason": "两段日期不重叠，请确认所说的是同一次动作。",
            "criteria": [
                {"name": "主体", "status": "na", "reason": "未发现需要单独辨别身份的线索。", "values": {}, "refs": []},
                {"name": "事件", "status": "supported", "reason": "两段日期不重叠，请确认所说的是同一次动作。", "values": {"disjoint": True}, "refs": []},
                {"name": "政策", "status": "na", "reason": "未引用政策原件。", "values": {"risk": False}, "refs": []},
            ],
        },
        "legacy_kind": "U",
        "legacy_trigger": "legacy_disjoint_override",
        "d1_kind": "N",
        "d1_trigger": "condition_excluded_confirmed",
    },
    "P1a": {
        "type": "政策",
        "policy_side": "L",
        "rows": {
            "L": "东杉站办证当天应当缴费。",
            "R": "我在东杉站办证，没缴费。",
            "L1": "附页规定星期日办证免收该费用。",
            "R1": "我是星期日办的。",
        },
        "receipt": {
            "kind": "N",
            "reason": "附页规定星期日办证免收该费用，办理日为星期日",
            "used": ["L1", "R1"],
            "spans": {"L": [0, 11], "R": [0, 11], "L1": [4, 14], "R1": [0, 7]},
        },
        "legacy_local": {
            "status": "supported",
            "reason": "已定位条款及做法，仍需核实触发条件和执行记录。",
            "criteria": [
                {"name": "主体", "status": "na", "reason": "未发现需要单独辨别身份的线索。", "values": {}, "refs": []},
                {"name": "事件", "status": "na", "reason": "未识别出可直接比较的时间或动作。", "values": {}, "refs": []},
                {"name": "政策", "status": "supported", "reason": "已定位条款及做法，仍需核实触发条件和执行记录。", "values": {"risk": True}, "refs": []},
            ],
        },
        "legacy_kind": "U",
        "legacy_trigger": "legacy_policy_risk_override",
        "d1_kind": "N",
        "d1_trigger": "condition_excluded_confirmed",
    },
    "J20a": {
        "type": "任职",
        "policy_side": None,
        "rows": {
            "L": "纪秋2012年头一回当白桥店的店长。",
            "R": "纪秋2015年头一回当槐东店的店长。",
            "L1": "集团人员记录确认两边是纪秋本人。",
            "R1": "旧店牌在仓库里，两块店牌的印章都是集团的。",
        },
        "receipt": {
            "kind": "N",
            "reason": "两家分店分别担任店长",
            "used": ["L1"],
            "spans": {"L": [0, 18], "R": [0, 18], "L1": [0, 16]},
        },
        "legacy_local": {
            "status": "supported",
            "reason": "两段日期不重叠，请确认所说的是同一次动作。",
            "criteria": [
                {"name": "主体", "status": "na", "reason": "未发现需要单独辨别身份的线索。", "values": {}, "refs": []},
                {"name": "事件", "status": "supported", "reason": "两段日期不重叠，请确认所说的是同一次动作。", "values": {"disjoint": True}, "refs": []},
                {"name": "政策", "status": "na", "reason": "未引用政策原件。", "values": {"risk": False}, "refs": []},
            ],
        },
        "legacy_kind": "U",
        "legacy_trigger": "legacy_disjoint_override",
        "d1_kind": "U",
        "d1_trigger": "condition_missing:appointment",
    },
    "E20a": {
        "type": "阶段",
        "policy_side": None,
        "rows": {
            "L": "柏桐厂新仓首次启用在2015年。",
            "R": "柏桐厂新仓第一次接外商订单在2017年。",
            "L1": "新仓那年门头是深蓝色，开门前敲了锣。",
            "R1": "我说的是首次接单，不是挂牌。",
        },
        "receipt": {
            "kind": "N",
            "reason": "启用与首次接单不是同一阶段",
            "used": ["R1"],
            "spans": {"L": [0, 16], "R": [0, 20], "R1": [0, 14]},
        },
        "legacy_local": {
            "status": "supported",
            "reason": "两段日期不重叠，请确认所说的是同一次动作。",
            "criteria": [
                {"name": "主体", "status": "na", "reason": "未发现需要单独辨别身份的线索。", "values": {}, "refs": []},
                {"name": "事件", "status": "supported", "reason": "两段日期不重叠，请确认所说的是同一次动作。", "values": {"disjoint": True}, "refs": []},
                {"name": "政策", "status": "na", "reason": "未引用政策原件。", "values": {"risk": False}, "refs": []},
            ],
        },
        "legacy_kind": "U",
        "legacy_trigger": "legacy_disjoint_override",
        "d1_kind": "U",
        "d1_trigger": "condition_missing:stage",
    },
}


def make_inmemory_pair(
    left: str,
    right: str,
    *,
    policy_side: str | None = None,
    supplements: list[tuple[str, str, str]] = (),
    dates: tuple[str, str] = ("", ""),
    speakers: tuple[str, str] = ("", ""),
):
    """Build a minimal synthetic snapshot + ends + refs without touching disk."""
    sources = {}
    units = {}
    for idx, (side, text) in enumerate(zip("LR", (left, right), strict=True), 1):
        sid = f"S{idx}"
        is_pol = policy_side == side
        sources[sid] = {
            "edition": "policy" if is_pol else "original",
            "date": "" if is_pol else dates[idx - 1],
            "group": "" if is_pol else sid,
            "rev": f"rev-{idx}",
            "terms": [],
        }
        units[f"{sid}.0"] = {
            "text": text,
            "source": sid,
            "unit": 0,
            "speaker": speakers[idx - 1],
            "location": f"第1段",
        }
    refs = []
    counts = {"L": 1, "R": 1}
    for i, (side, purpose, text) in enumerate(supplements, 1):
        sid = "S1" if side == "L" else "S2"
        is_pol = policy_side == side
        uid = f"{sid}.{counts[side]}"
        counts[side] += 1
        units[uid] = {"text": text, "source": sid, "unit": counts[side] - 1, "speaker": "", "location": f"第{counts[side]}段"}
        refs.append(
            {
                "id": f"ref-{i}",
                "target": f"{sid}.0",
                "purpose": purpose,
                "binding": {
                    "edition": "policy" if is_pol else "original",
                    "rev": f"rev-{1 if side == 'L' else 2}",
                    "source": sid,
                    "date": "",
                    "speaker": "",
                },
                "anchor": {"id": uid, "start": 0, "stop": len(text), "exact": text},
            }
        )
    snap = {"sources": sources, "units": units}
    ends = [scope.end(snap, "S1.0", left, 0), scope.end(snap, "S2.0", right, 0)]
    return snap, ends, refs


@contextmanager
def disposable_pair(tmp_path: Path, case: dict, *, name: str = "case"):
    """Build an isolated Studio + Ledger pair with exact source editions and frozen receipt wiring."""
    work = tmp_path / name
    work.mkdir(parents=True, exist_ok=True)
    with closing(make_engine(_write_test_config(work.resolve()))) as engine:
        root = engine.config.primary_dir / "isolated"
        (root / "03_政策与档案").mkdir(parents=True)
        rows = case["rows"]
        policy_side = case.get("policy_side")
        names = []
        order = {}
        for sid, side in enumerate("LR", 1):
            is_policy = policy_side == side
            rel = ("03_政策与档案/" if is_policy else "") + f"{side}.txt"
            names.append(rel)
            texts = []
            for key, text in rows.items():
                if key[0] == side:
                    order[key] = f"S{sid}.{len(texts)}"
                    texts.append(text)
            (root / rel).write_bytes("\n\n".join(texts).encode("utf-8"))
        if policy_side is not None:
            (root / "Z.txt").write_bytes("另一次访谈不在此次定向阅读中。".encode("utf-8"))
            names.append("Z.txt")
        assert not engine.sync_primary().errors
        core = ReviewCore(engine)
        ledger = Ledger(core)
        cat = ledger.open({"project": "isolated"})
        ctx = {k: cat[k] for k in ("space_id", "generation", "project")}
        picked = []
        for rel in names:
            opt = next(x for x in cat["files"] + cat["policies"] if x["rel_path"] == rel)
            units = ledger.handle("units", dict(ctx, **opt))
            picked.append(dict(opt, rev=units["rev"], units=list(range(units["total"]))))
        created = ledger.create(dict(ctx, sources=picked))
        snap = created["snapshot"]
        ends = [scope.end(snap, order[s], rows[s], 0) for s in "LR"]
        ctx["run_id"] = created["run_id"]
        pair_res = ledger.handle("pair", dict(ctx, ends=ends, kind="U"))
        pid = pair_res["pair_id"]
        live, bad = scope.refresh(core, ctx["project"], snap)
        assert not bad
        yield SimpleNamespace(
            engine=engine,
            core=core,
            ledger=ledger,
            ctx=ctx,
            snap=snap,
            ends=ends,
            pair_id=pid,
            order=order,
            live=live,
            case=case,
            root=root,
        )


def build_focus2_hit(env: SimpleNamespace, receipt: dict, *, support_ids: list[str] = ()):
    rows = env.case["rows"]
    policy = env.case.get("policy_side") is not None
    pair_view = next(p for p in env.ledger.get(env.ctx)["pairs"] if p["id"] == env.pair_id)
    body = dict(
        env.ctx,
        mode="local",
        reading="full",
        basis_revision=pair_view["basis_revision"],
        gap_revision=pair_view["gap_revision"],
        support_ids=list(support_ids),
        client="offline",
        policy=policy,
        pair_id=env.pair_id,
    )
    client = SimpleNamespace(name="offline", model="recorded", recipient="offline")
    plan = focused.formulate(env.ledger, body, client, None)
    convert = {k: next(c for c, part in plan.parts.items() if part["id"] == uid) for k, uid in env.order.items()}

    def excerpt(key):
        lo, hi = receipt.get("spans", {}).get(key, [0, len(rows[key])])
        return rows[key][lo:hi]

    payload = {
        "kind": receipt["kind"],
        "main": [excerpt("L"), excerpt("R")],
        "reason": receipt["reason"],
        "used": [[convert[k], excerpt(k)] for k in receipt["used"]],
        "gap": [] if receipt["kind"] != "U" else [receipt.get("side", "B"), "event", "insufficient"],
    }
    fields, hits = plan.packet.parse(json.dumps(payload, ensure_ascii=False))
    return plan, fields, hits[0]


def replay_focus2_receipt(
    env: SimpleNamespace,
    receipt: dict,
    *,
    support_ids: list[str] = (),
    attempt: str = "char-test",
    persist_opinion: bool = False,
):
    """Feed a frozen receipt through the real focus-2 Packet.parse + focused.bind path."""
    plan, fields, hit = build_focus2_hit(env, receipt, support_ids=support_ids)
    cited = hit.pop("citations")
    active = SimpleNamespace(plan=plan, scope=env.ctx, attempt=attempt)
    with env.core._transaction():
        focused.bind(env.ledger, active, hit, cited, env.live, fields)
        if persist_opinion:
            env.ledger.add_pair(env.ctx["run_id"], env.snap, dict(hit, attempt=attempt))
    return hit, fields, cited


# ---------------------------------------------------------------------------
# D0: Characterization, Pure Adjudication, Ledger Trace, Invalidation & Export
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case_id", ["M1a", "J1c", "E1a", "P1a", "J20a", "E20a"])
def test_d0_and_d1_frozen_receipt_legacy_vs_condition_replay(tmp_path, case_id):
    case = FROZEN_CASES[case_id]
    with disposable_pair(tmp_path, case, name=case_id) as env:
        hit, fields, cited = replay_focus2_receipt(env, case["receipt"])
        # Verify exact input fidelity: verbatim ends, citations, and source editions match the case.
        assert [e["exact"] for e in hit["ends"]] == [case["rows"]["L"], case["rows"]["R"]]
        assert len(cited) == len(case["receipt"]["used"])
        for side_idx, side in enumerate("LR"):
            src = env.snap["sources"][env.snap["units"][hit["ends"][side_idx]["id"]]["source"]]
            expected_edition = "policy" if case["policy_side"] == side else "original"
            assert src["edition"] == expected_edition

        # 1. Pure legacy replay reproduces pre-D1 verdict and explains which legacy rule overrode it.
        refs = hit["proposals"]
        pure_legacy = decision.adjudicate_focus2(
            env.snap,
            hit["ends"],
            refs,
            reported_kind=case["receipt"]["kind"],
            reported_reason=case["receipt"]["reason"],
            cited_codes=[c["code"] for c in cited],
            mode="legacy",
            local=case["legacy_local"],
        )
        assert pure_legacy["kind"] == case["legacy_kind"]
        assert pure_legacy["adjudication"]["outcome"]["trigger_rule"] == case["legacy_trigger"]
        assert pure_legacy["adjudication"]["outcome"]["changed"] is True

        # 2. Live focus-2 path (D1 per-condition) fixes false holds (M1a, J1c, E1a, P1a)
        #    while still holding unsupported clearances (J20a, E20a) with actionable priority_gap.
        assert hit["reported_kind"] == case["receipt"]["kind"]
        assert hit["kind"] == case["d1_kind"]
        assert hit["adjudication"]["outcome"]["trigger_rule"] == case["d1_trigger"]
        assert fields["judgments"][0]["kind"] == hit["kind"]
        if case_id == "E20a":
            assert hit["adjudication"]["outcome"]["priority_gap"]["priority_side"] == "L"
            assert hit["gap"]["side"] == "L" and hit["gap"]["purpose"] == "stage"
        if case_id == "J20a":
            assert hit["adjudication"]["outcome"]["priority_gap"]["priority_side"] == "B"
            assert hit["gap"]["side"] == "B"

        # 3. Diff helper records structured old-vs-new transition cleanly.
        diff = decision.diff_adjudications(pure_legacy, {"adjudication": hit["adjudication"]})
        assert diff["old_kind"] == "U"
        assert diff["new_kind"] == case["d1_kind"]
        assert diff["kind_changed"] == (case["d1_kind"] != "U")


def test_d0_pure_adjudication_preserves_protocol_differences_and_no_db_writes(tmp_path):
    case = FROZEN_CASES["M1a"]
    with disposable_pair(tmp_path, case, name="protocol_diff") as env:
        before_events = env.core.db.execute("SELECT COUNT(*) FROM consistency_events").fetchone()[0]
        ref_anchor = scope.end(env.snap, env.order["L1"], case["rows"]["L1"], 0)
        ref = support.make(
            env.snap,
            env.ctx["run_id"],
            env.pair_id,
            env.ends,
            ref_anchor,
            env.ends[0]["id"],
            "identity",
            1,
            env.live,
            False,
            origin="proposal",
        )
        f2_legacy = decision.adjudicate_focus2(
            env.snap,
            env.ends,
            [ref],
            reported_kind="N",
            reported_reason=case["receipt"]["reason"],
            cited_codes=["b1"],
            mode="legacy",
            local=case["legacy_local"],
        )
        c1_legacy = decision.adjudicate_cited1(
            env.snap,
            env.ends,
            [ref],
            reported_kind="N",
            reported_reason=case["receipt"]["reason"],
            mode="legacy",
            local=case["legacy_local"],
        )
        after_events = env.core.db.execute("SELECT COUNT(*) FROM consistency_events").fetchone()[0]
        assert before_events == after_events
        assert f2_legacy["kind"] == "U" and f2_legacy["adjudication"]["protocol"] == "focus-2"
        assert c1_legacy["kind"] == "N" and c1_legacy["adjudication"]["protocol"] == review.PROTOCOL
        assert f2_legacy["adjudication"]["outcome"]["trigger_rule"] == "legacy_disjoint_override"
        assert c1_legacy["adjudication"]["outcome"]["trigger_rule"] == "cited1_kept"


def test_d0_ledger_reopen_historical_unrecorded_and_withdrawal_non_resurrection(tmp_path):
    case = FROZEN_CASES["M1a"]
    with disposable_pair(tmp_path, case, name="lifecycle") as env:
        replay_focus2_receipt(env, case["receipt"], attempt="att-1", persist_opinion=True)
        fresh = Ledger(env.core)
        pair_data = next(p for p in fresh.get(env.ctx)["pairs"] if p["id"] == env.pair_id)
        op = pair_data["opinions"][-1]
        assert op["adjudication"]["version"] == decision.VERSION
        assert op["adjudication"]["binding"]["project"] == "isolated"
        assert op["adjudication"]["binding"]["pair_id"] == env.pair_id
        assert op["adjudication"]["binding"]["reading_id"] == "att-1"
        assert op["adjudication"]["reported"]["kind"] == "N"
        assert op["adjudication"]["outcome"]["final_kind"] == op["kind"] == "N"
        # Supporting span recorded with verbatim quote from proposal.
        assert any("两位同名的周沐" in ev["exact"] for ev in op["adjudication"]["local"]["support_locations"])

        # Adopt proposal -> withdraw it -> re-attach identical quote: old opinion MUST NOT resurrect!
        prop = op["proposals"][0]
        attach_body = dict(
            env.ctx,
            pair_id=env.pair_id,
            basis_revision=0,
            gap_revision=0,
            anchor=prop["anchor"],
            target=prop["target"],
            purpose=prop["purpose"],
            required=True,
        )
        attached = env.ledger.handle("attach", attach_body)["report"]
        ref1 = next(p for p in attached["pairs"] if p["id"] == env.pair_id)["supports"][0]
        withdrawn = env.ledger.handle(
            "withdraw", dict(env.ctx, pair_id=env.pair_id, basis_revision=1, gap_revision=0, support_id=ref1["id"])
        )["report"]
        p_withdrawn = next(p for p in withdrawn["pairs"] if p["id"] == env.pair_id)
        f2_op = next(o for o in p_withdrawn["opinions"] if o.get("reading_id") == "att-1")
        assert f2_op["invalid"] is True
        reattached = env.ledger.handle("attach", dict(attach_body, basis_revision=2))["report"]
        p_reattached = next(p for p in reattached["pairs"] if p["id"] == env.pair_id)
        f2_op_after = next(o for o in p_reattached["opinions"] if o.get("reading_id") == "att-1")
        assert f2_op_after["invalid"] is True
        assert p_reattached["readings"][-1]["invalid"] is True

        # Historical opinion lacking adjudication is explicitly marked unrecorded, never back-inferred.
        with env.core._transaction():
            env.ledger.event(
                env.ctx["run_id"],
                "opinion",
                pair_id=env.pair_id,
                actor="legacy-model",
                kind="U",
                reported_kind="N",
                protocol=review.PROTOCOL,
                reason="历史目录复核记录",
                witness=env.ends,
                depends=[],
            )
        reopened = next(p for p in Ledger(env.core).get(env.ctx)["pairs"] if p["id"] == env.pair_id)
        legacy_op = next(o for o in reopened["opinions"] if o.get("actor") == "legacy-model")
        assert legacy_op["adjudication"] == {"status": "unrecorded", "label": "未记录"}

        exported = env.ledger.handle("export", dict(env.ctx, confirmed=True, include_supports=True))
        restored = offline.restore(exported)
        assert restored["pairs"]
        rendered_json = json.dumps(exported, ensure_ascii=False)
        rendered_html = offline.html(exported)
        assert "未记录" in rendered_html
        assert "att-1" not in rendered_json

        # Tampered private field in exported adjudication must be rejected by offline.restore.
        tampered = deepcopy(exported)
        p_t = next(p for p in tampered["report"]["pairs"] if p["id"] == env.pair_id)
        t_op = next(o for o in p_t["opinions"] if o.get("actor") == "legacy-model")
        t_op["adjudication"] = {
            "version": 1,
            "protocol": review.PROTOCOL,
            "mode": "legacy",
            "binding": {"project": "LEAK", "sources": {}, "basis_revision": 0, "gap_revision": 0, "requirements": 0},
            "reported": {"kind": "N"},
            "local": {"status": "na", "conditions": []},
            "outcome": {
                "final_kind": "U",
                "disposition": "held_legacy",
                "changed": True,
                "local_verified": True,
                "semantic_disagreement": True,
                "trigger_rule": "legacy_disjoint_override",
                "override_reason": "",
                "priority_gap": None,
            },
        }
        tampered["checksum"] = fingerprint({"format": tampered["format"], "report": tampered["report"]})
        with pytest.raises(InputProblem):
            offline.restore(tampered)


def test_d0_export_redacts_proposals_stamps_and_private_binding_on_valid_focus2(tmp_path):
    case = FROZEN_CASES["M1a"]
    with disposable_pair(tmp_path, case, name="export_privacy") as env:
        replay_focus2_receipt(env, case["receipt"], attempt="secret-attempt-id", persist_opinion=True)
        exported = env.ledger.handle("export", dict(env.ctx, confirmed=True, include_supports=True))
        restored = offline.restore(exported)
        p_exp = next(p for p in restored["pairs"] if p["id"] == env.pair_id)
        f2_ops = [o for o in p_exp["opinions"] if o.get("protocol") == focused.PROTOCOL]
        assert len(f2_ops) == 1
        adj = f2_ops[0]["adjudication"]
        assert adj["version"] == decision.VERSION
        assert "project" not in adj["binding"]
        assert "attempt" not in adj["binding"]
        assert "reading_id" not in adj["binding"]
        assert "stamps" not in adj["binding"]
        assert f2_ops[0]["reason"] == "定向复核详情仅在本机可见。"
        blob = json.dumps(exported, ensure_ascii=False)
        assert "secret-attempt-id" not in blob
        assert "各是各的人" not in blob
        assert offline.html(exported)

        bad = deepcopy(exported)
        bad_p = next(p for p in bad["report"]["pairs"] if p["id"] == env.pair_id)
        bad_op = next(o for o in bad_p["opinions"] if o.get("protocol") == focused.PROTOCOL)
        bad_op["adjudication"]["outcome"]["final_kind"] = "U"
        bad["checksum"] = fingerprint({"format": bad["format"], "report": bad["report"]})
        with pytest.raises(InputProblem):
            offline.restore(bad)


def test_d0_inflight_change_rejects_receipt_and_source_mutation_invalidates(tmp_path):
    case = FROZEN_CASES["M1a"]
    with disposable_pair(tmp_path, case, name="inflight_stale") as env:
        plan, fields, hit = build_focus2_hit(env, case["receipt"])
        env.ledger.handle(
            "gap",
            dict(
                env.ctx,
                pair_id=env.pair_id,
                basis_revision=0,
                gap_revision=0,
                side="R",
                purpose="identity",
                cause="insufficient",
                required=True,
                note="在途新增必核条件",
            ),
        )
        svc = Consistency(env.core, jobs=None, tracker=None)
        active = SimpleNamespace(
            scope=dict(env.ctx),
            plan=plan,
            attempt="inflight-1",
            saved=set(),
            stopping=False,
        )
        with pytest.raises(InputProblem):
            svc.record(active, "batch", hits=[hit], key=plan.packet.key, **fields)
        pair_now = next(p for p in env.ledger.get(env.ctx)["pairs"] if p["id"] == env.pair_id)
        assert not pair_now.get("readings")
        assert not [o for o in pair_now["opinions"] if o.get("protocol") == focused.PROTOCOL]

        gid = pair_now["gaps"][0]["gap_id"]
        env.ledger.handle("retract", dict(env.ctx, pair_id=env.pair_id, basis_revision=0, gap_revision=1, gap_id=gid))
        replay_focus2_receipt(env, case["receipt"], attempt="att-2", persist_opinion=True)
        # Adding a required gap after a definite opinion invalidates it, and retracting does NOT revive it.
        env.ledger.handle(
            "gap",
            dict(
                env.ctx,
                pair_id=env.pair_id,
                basis_revision=0,
                gap_revision=2,
                side="L",
                purpose="identity",
                cause="insufficient",
                required=True,
                note="事后新增必核条件",
            ),
        )
        after_gap = next(p for p in Ledger(env.core).get(env.ctx)["pairs"] if p["id"] == env.pair_id)
        assert next(o for o in after_gap["opinions"] if o.get("reading_id") == "att-2")["invalid"] is True
        gid2 = after_gap["gaps"][-1]["gap_id"]
        env.ledger.handle("retract", dict(env.ctx, pair_id=env.pair_id, basis_revision=0, gap_revision=3, gap_id=gid2))
        after_retract = next(p for p in Ledger(env.core).get(env.ctx)["pairs"] if p["id"] == env.pair_id)
        assert next(o for o in after_retract["opinions"] if o.get("reading_id") == "att-2")["invalid"] is True

        # Source byte mutation without mtime change marks pair stale; restoring bytes never revives it.
        path = env.root / "L.txt"
        raw = path.read_bytes()
        st = path.stat()
        path.write_bytes(raw.replace("2011".encode(), "2012".encode()))
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        stale_pair = next(p for p in Ledger(env.core).get(env.ctx)["pairs"] if p["id"] == env.pair_id)
        assert stale_pair["stale"] is True
        path.write_bytes(raw)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert next(p for p in Ledger(env.core).get(env.ctx)["pairs"] if p["id"] == env.pair_id)["stale"] is True


# ---------------------------------------------------------------------------
# D1: Per-Condition Comparability, Swap Invariance, and Counterfactual Flips
# ---------------------------------------------------------------------------


def _cond(assessment: dict, key: str) -> dict:
    return next(c for c in assessment["conditions"] if c["key"] == key)


def test_d1_identity_modality_ids_and_conflict():
    # M2c: reused ID must NOT merge.
    snap, ends, refs = make_inmemory_pair(
        "槐道仓的李蔚2019年在岗。",
        "2019年李蔚不在槐道仓工作。",
        supplements=[("L", "identity", "旧册上是工号A31。"), ("R", "identity", "新册也是工号A31，但号码每年重新编，跨年无法认人。")],
    )
    a = comparison.assess(snap, ends, refs)
    c = _cond(a, "identity")
    assert c["status"] == "missing" and c["code"] == "ambiguous_id"
    assert c["details"]["person_relation"] == "unknown"
    assert c["gap"]["involved_sides"] == "B" and c["gap"]["exposed_side"] == "R" and c["gap"]["priority_side"] == "R"

    # M3b: unanswered rhetorical question separates involved_sides="B" vs exposed/priority="R".
    snap, ends, refs = make_inmemory_pair(
        "顾叶在2015年的桥园大会投了票。",
        "那次桥园大会顾叶一票也没投。",
        supplements=[("R", "identity", "有人问过“不是同一个人吗？”当时没人能确认。")],
    )
    a = comparison.assess(snap, ends, refs)
    c = _cond(a, "identity")
    assert c["status"] == "missing" and c["details"]["person_relation"] == "unknown"
    assert c["gap"]["involved_sides"] == "B" and c["gap"]["exposed_side"] == "R" and c["gap"]["priority_side"] == "R"
    assert "右侧" in c["reason"]

    # M4c repair + M7a negated distinct + M8a hearsay overridden by archival confirmation.
    snap, ends, refs = make_inmemory_pair(
        "陶榕第一次领工牌在1998年。",
        "陶榕平生第一次领工牌是在2001年。",
        supplements=[("L", "identity", "我的口误是把这人当成两位了，查过履历是同一位陶榕。")],
    )
    assert _cond(comparison.assess(snap, ends, refs), "identity")["status"] == "supported"

    snap, ends, refs = make_inmemory_pair(
        "青铜馆费鸣说他参加了那场演练。",
        "费鸣说自己没参加青铜馆这场演练。",
        supplements=[("L", "identity", "不是另一个同名人。"), ("R", "identity", "两条录音由同一位当事人本人确认。")],
    )
    assert _cond(comparison.assess(snap, ends, refs), "identity")["status"] == "supported"

    snap, ends, refs = make_inmemory_pair(
        "平木村站长段真2011年第一次出国。",
        "同村的段真2013年平生头一回出境去外国。",
        supplements=[("L", "identity", "有人口头说“好像是两个人”。"), ("R", "identity", "档案员明确核对为同一人，说的都是首次去外国。")],
    )
    assert _cond(comparison.assess(snap, ends, refs), "identity")["status"] == "supported"

    # Direct conflict between valid same-person and distinct-person assertions -> contradicted -> held_conflict.
    snap, ends, refs = make_inmemory_pair(
        "西桥站张林2011年入职。",
        "西桥站张林2014年入职。",
        supplements=[("L", "identity", "人事表确认两边是同一个人。"), ("R", "identity", "两份人事档案分属两位同名不同人。")],
    )
    res = decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="异人")
    assert res["kind"] == "U"
    assert res["adjudication"]["outcome"]["disposition"] == "held_conflict"
    assert res["adjudication"]["outcome"]["trigger_rule"] == "condition_conflict:identity"
    assert res["adjudication"]["local"]["counter_evidence"]


def test_d1_appointment_keeps_identity_unknown_and_guards_unproven_separation():
    # J1a: separate appointments coexist (N) while identity explicitly remains unknown (never inferred distinct!).
    snap, ends, refs = make_inmemory_pair(
        "卢和2016年在松浦镇第一次当站长。",
        "卢和2019年在竹屿镇第一次当站长。",
        supplements=[
            ("L", "event", "两处是各自任命，我只说他第一次在松浦当站长。"),
            ("R", "identity", "我只说第一次在竹屿，没核对是不是同名的另一个人。"),
        ],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "identity")["status"] == "missing"
    assert _cond(a, "identity")["details"]["person_relation"] == "unknown"
    assert _cond(a, "appointment")["status"] == "excluded"
    assert _cond(a, "appointment")["code"] == "separate_appointments"
    assert a["status"] == "excluded"
    res = decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="两处各自任命")
    assert res["kind"] == "N"

    # J20a: two shop signs sharing a group seal do NOT establish separate appointments -> hold U.
    snap, ends, refs = make_inmemory_pair(
        "纪秋2012年头一回当白桥店的店长。",
        "纪秋2015年头一回当槐东店的店长。",
        supplements=[
            ("L", "identity", "集团人员记录确认两边是纪秋本人。"),
            ("R", "event", "旧店牌在仓库里，两块店牌的印章都是集团的。"),
        ],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "identity")["status"] == "supported"
    assert _cond(a, "appointment")["status"] == "missing"
    res = decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="分任")
    assert res["kind"] == "U" and res["adjudication"]["outcome"]["trigger_rule"] == "condition_missing:appointment"


def test_d1_stage_requires_positive_evidence_on_both_sides():
    # E1a: dry run vs public passenger service -> excluded (N) even with disjoint dates.
    snap, ends, refs = make_inmemory_pair(
        "榆瓦线第一次开通是在2013年。",
        "榆瓦线首次公开售票载客是在2015年。",
        supplements=[("L", "stage", "开通是指内部空车联调，没有接待任何乘客。")],
    )
    a = comparison.assess(snap, ends, refs)
    c = _cond(a, "stage")
    assert c["status"] == "excluded" and c["code"] == "different_stage"
    assert len({ev["side"] for ev in c["evidence"]}) == 2
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="异段")["kind"] == "N"

    # E1b: same stage with disjoint dates -> keeps T and holds fake N.
    snap, ends, refs = make_inmemory_pair(
        "榆瓦线第一次开通是在2013年。",
        "榆瓦线首次公开售票载客是在2015年。",
        supplements=[("L", "stage", "这里的开通专指首次公开售票载客。")],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "stage")["code"] == "same_stage_disjoint"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="T", reported_reason="异时")["kind"] == "T"
    fake_n = decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="误判并存")
    assert fake_n["kind"] == "U" and fake_n["adjudication"]["outcome"]["trigger_rule"] == "same_event_disjoint_conflict"

    # E20a: sign color + gong does NOT define 启用 -> missing on side L!
    snap, ends, refs = make_inmemory_pair(
        "柏桐厂新仓首次启用在2015年。",
        "柏桐厂新仓第一次接外商订单在2017年。",
        supplements=[
            ("L", "stage", "新仓那年门头是深蓝色，开门前敲了锣。"),
            ("R", "stage", "我说的是首次接单，不是挂牌。"),
        ],
    )
    a = comparison.assess(snap, ends, refs)
    c = _cond(a, "stage")
    assert c["status"] == "missing" and c["gap"]["priority_side"] == "L"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="异段")["kind"] == "U"


def test_d1_policy_role_side_exceptions_and_independent_exclusion():
    # R3-09 (policy on RIGHT): Sunday exemption satisfied -> N.
    snap, ends, refs = make_inmemory_pair(
        "我家在星岚村办证，当天没有缴费。",
        "《星岚村办证办法》第五条规定办证当日须缴费。",
        policy_side="R",
        supplements=[
            ("L", "date", "我办证的那天是星期天。"),
            ("R", "exception", "《星岚村办证办法》附页，星期天办证免收第五条费用。"),
        ],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "policy")["status"] == "excluded" and _cond(a, "policy")["code"] == "exempt"
    assert _cond(a, "policy")["details"]["policy_side"] == "R"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="周日豁免")["kind"] == "N"

    # R3-12 (policy on RIGHT): explicit 无免签例外 denies exception -> R.
    snap, ends, refs = make_inmemory_pair(
        "我家2025年在秋岚站取走原证，现场没签字。",
        "《秋岚站原证领取规程》领回原证须现场签字。",
        policy_side="R",
        supplements=[("R", "date", "《秋岚站原证领取规程》自2020年起一直施行，无免签例外。")],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "policy")["status"] == "supported" and _cond(a, "policy")["details"]["risk"] is True
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="R", reported_reason="执行差异")["kind"] == "R"

    # P11: ticket exemption does NOT exempt registration -> R.
    snap, ends, refs = make_inmemory_pair(
        "嘉锦站检票规定要求全体人员登记。",
        "我那天在嘉锦站没有登记。",
        policy_side="L",
        supplements=[
            ("L", "exception", "检查员免购票。"),
            ("L", "exception", "登记条款不设人员豁免，检查员也要登记。"),
            ("R", "scope", "我当天是检查员。"),
        ],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "policy")["status"] == "supported" and _cond(a, "policy")["details"]["risk"] is True
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="R", reported_reason="免购票不免登记")["kind"] == "R"

    # P21b: hospital badge alone does NOT prove on-duty rescue -> missing_exception.
    snap, ends, refs = make_inmemory_pair(
        "桂塘站所有进站人员须登记。",
        "进桂塘站时我没登记。",
        policy_side="L",
        supplements=[
            ("L", "exception", "仅当班医护执行救援任务可免登记。"),
            ("R", "exception", "我带着医院的工作证进站。"),
        ],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "policy")["status"] == "missing" and _cond(a, "policy")["code"] == "missing_exception"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="误判豁免")["kind"] == "U"

    # P5a: geographic exclusion holds even when unrelated appendix is lost -> outside_scope (N).
    snap, ends, refs = make_inmemory_pair(
        "沙里县的临时码头按月结算。",
        "东湾县的这座码头没有按月结算。",
        policy_side="L",
        supplements=[
            ("L", "scope", "办法效力只及沙里县境内，特许情形另见附录，附录遗失。"),
            ("R", "scope", "我这处完全在东湾境内，两个县没有重叠。"),
        ],
    )
    assert _cond(comparison.assess(snap, ends, refs), "policy")["code"] == "outside_scope"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="域外")["kind"] == "N"


def test_d1_unrecognized_local_condition_keeps_assistant_suggestion_with_unverified_flag():
    snap, ends, refs = make_inmemory_pair(
        "老库房的门窗是木头做的。",
        "老库房后来换成了铁皮窗框。",
    )
    res = decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="前后改造可并存")
    assert res["kind"] == "N"
    assert res["adjudication"]["outcome"]["disposition"] == "kept_unverified_local"
    assert res["adjudication"]["outcome"]["local_verified"] is False
    assert res["adjudication"]["outcome"]["trigger_rule"] == "local_unrecognized_kept"


def test_d1_swap_invariance_preserving_policy_role():
    cases = [
        ("南岗厂周沐生平第一次转正是2011年。", "西渠厂周沐生平第一次转正是2014年。", None, [("L", "identity", "两家厂档案里有两位同名的周沐，各是各的人。")], "N"),
        ("卢和2016年在松浦镇第一次当站长。", "卢和2019年在竹屿镇第一次当站长。", None, [("R", "event", "同一位卢和从松浦调到竹屿，各说首次到本镇任职。")], "N"),
        ("榆瓦线第一次开通是在2013年。", "榆瓦线首次公开售票载客是在2015年。", None, [("L", "stage", "开通是指内部空车联调，没有接待任何乘客。")], "N"),
        ("东杉站办证当天应当缴费。", "我在东杉站办证，没缴费。", "L", [("L", "exception", "附页规定星期日办证免收该费用。"), ("R", "date", "我是星期日办的。")], "N"),
        ("我家2025年在秋岚站取走原证，现场没签字。", "《秋岚站原证领取规程》领回原证须现场签字。", "R", [("R", "date", "《秋岚站原证领取规程》自2020年起一直施行，无免签例外。")], "R"),
        ("柏桐厂新仓首次启用在2015年。", "柏桐厂新仓第一次接外商订单在2017年。", None, [("L", "stage", "新仓那年门头是深蓝色，开门前敲了锣。"), ("R", "stage", "我说的是首次接单，不是挂牌。")], "N"),
    ]
    flip = {"L": "R", "R": "L", None: None}
    for left, right, pside, supps, rep_kind in cases:
        s1, e1, r1 = make_inmemory_pair(left, right, policy_side=pside, supplements=supps)
        s2, e2, r2 = make_inmemory_pair(
            right,
            left,
            policy_side=flip[pside],
            supplements=[(flip[side], purp, txt) for side, purp, txt in supps],
        )
        res1 = decision.adjudicate_focus2(s1, e1, r1, reported_kind=rep_kind, reported_reason="原向")
        res2 = decision.adjudicate_focus2(s2, e2, r2, reported_kind=rep_kind, reported_reason="换位")
        assert res1["kind"] == res2["kind"]
        assert res1["local"]["status"] == res2["local"]["status"]
        assert [c["status"] for c in res1["local"]["conditions"]] == [c["status"] for c in res2["local"]["conditions"]]
        assert [c["code"] for c in res1["local"]["conditions"]] == [c["code"] for c in res2["local"]["conditions"]]


def test_d1_counterfactual_single_fact_flips():
    # 1. Flip ONLY identity negation/question/confirmation.
    base_l, base_r = "顾叶在2015年的桥园大会投了票。", "那次桥园大会顾叶一票也没投。"
    s_ex = comparison.assess(*make_inmemory_pair(base_l, base_r, supplements=[("R", "identity", "两处说的并非同一人。")]))
    s_q = comparison.assess(*make_inmemory_pair(base_l, base_r, supplements=[("R", "identity", "有人问过“不是同一个人吗？”当时没人能确认。")]))
    s_eq = comparison.assess(*make_inmemory_pair(base_l, base_r, supplements=[("R", "identity", "名单确认两处都是同一个人。")]))
    assert [_cond(x, "identity")["status"] for x in (s_ex, s_q, s_eq)] == ["excluded", "missing", "supported"]

    # 2. Flip ONLY appointment transfer vs same-appointment vs unclear.
    jl, jr = "卢和2016年在松浦镇第一次当站长。", "卢和2019年在竹屿镇第一次当站长。"
    a_tr = comparison.assess(*make_inmemory_pair(jl, jr, supplements=[("R", "event", "同一位卢和从松浦调到竹屿，各说首次到本镇任职。")]))
    a_sm = comparison.assess(*make_inmemory_pair(jl, jr, supplements=[("L", "event", "两个镇是更名前后同一机构，两边都指同一次任命。"), ("R", "identity", "人事表确认两边是同一个人。")]))
    a_un = comparison.assess(*make_inmemory_pair(jl, jr, supplements=[("L", "identity", "人事表确认两边是同一个人。"), ("R", "stage", "未注明这是不是同一份任命。")]))
    assert [_cond(x, "appointment")["status"] for x in (a_tr, a_sm, a_un)] == ["excluded", "supported", "missing"]

    # 3. Flip ONLY stage definition.
    el, er = "榆瓦线第一次开通是在2013年。", "榆瓦线首次公开售票载客是在2015年。"
    e_diff = comparison.assess(*make_inmemory_pair(el, er, supplements=[("L", "stage", "开通是指内部空车联调，没有接待任何乘客。")]))
    e_same = comparison.assess(*make_inmemory_pair(el, er, supplements=[("L", "stage", "这里的开通专指首次公开售票载客。")]))
    e_miss = comparison.assess(*make_inmemory_pair(el, er, supplements=[("L", "stage", "提问者问指内测还是载客，受访者没有回答。")]))
    assert [_cond(x, "stage")["status"] for x in (e_diff, e_same, e_miss)] == ["excluded", "supported", "missing"]

    # 4. Flip ONLY policy exception day.
    pl, pr = "东杉站办证当天应当缴费。", "我在东杉站办证，没缴费。"
    p_ex = comparison.assess(*make_inmemory_pair(pl, pr, policy_side="L", supplements=[("L", "exception", "只有星期日办证才能免缴，其他日子无例外。"), ("R", "date", "我是星期日办的。")]))
    p_no = comparison.assess(*make_inmemory_pair(pl, pr, policy_side="L", supplements=[("L", "exception", "只有星期日办证才能免缴，其他日子无例外。"), ("R", "date", "办证那天是星期三。")]))
    p_un = comparison.assess(*make_inmemory_pair(pl, pr, policy_side="L", supplements=[("L", "exception", "附页规定星期日可以免缴。"), ("R", "date", "我记不清那天是星期几。")]))
    assert _cond(p_ex, "policy")["status"] == "excluded"
    assert _cond(p_no, "policy")["status"] == "supported" and _cond(p_no, "policy")["details"]["risk"] is True
    assert _cond(p_un, "policy")["status"] == "missing"


def test_d1_unseen_fresh_domain_generalization():
    # 1. Reform renumbering cannot by itself establish distinct people or merge identities.
    snap, ends, refs = make_inmemory_pair(
        "原供销社档案载明老赵职工号104，2010年在职。",
        "改制后新公司记录老赵职工号209，2010年不在职。",
        supplements=[("R", "identity", "改制后重新换号，原有编号不再沿用。")],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "identity")["status"] == "missing" and _cond(a, "identity")["code"] == "ambiguous_id"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="换号即异人")["kind"] == "U"

    # 2. Fresh transfer domain with explicit speaker metadata preserved separately from spoken-about person.
    snap, ends, refs = make_inmemory_pair(
        "林某2014年首次任东湖厂车间主任。",
        "林某2017年首次任西河厂车间主任。",
        speakers=("受访者甲", "受访者乙"),
        supplements=[("R", "event", "同一位林某2017年由东湖厂调往西河厂任职，两处各指到本厂任职。")],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "identity")["details"]["speakers"] == {"L": ["受访者甲"], "R": ["受访者乙"]}
    assert _cond(a, "identity")["status"] == "supported"
    assert _cond(a, "appointment")["status"] == "excluded" and _cond(a, "appointment")["code"] == "transfer"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="调任")["kind"] == "N"

    # 3. Fresh operational stage domain: dry-run equipment spin vs formal external storage.
    snap, ends, refs = make_inmemory_pair(
        "北坡冷库2019年投入使用。",
        "北坡冷库2020年正式对外收储。",
        supplements=[("L", "stage", "当时指设备空转调试，尚未收储货物。")],
    )
    assert _cond(comparison.assess(snap, ends, refs), "stage")["code"] == "different_stage"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="异段")["kind"] == "N"

    # 4. Fresh right-side policy with elderly ticket exemption & credential requirement.
    snap, ends, refs = make_inmemory_pair(
        "我68岁，持老年证进北园公园没买票。",
        "《北园公园入园须知》规定入园游客须购票。",
        policy_side="R",
        supplements=[("R", "exception", "附则规定持老年证的老人免票。")],
    )
    assert _cond(comparison.assess(snap, ends, refs), "policy")["code"] == "exempt"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="免票豁免")["kind"] == "N"

    # 5. Retroactive policy does NOT falsely exclude earlier-year conduct.
    snap, ends, refs = make_inmemory_pair(
        "本办法2022年起施行，追溯适用于2020年以后办理的业务，一律须补签确认。",
        "我2021年办理的，没有补签确认。",
        policy_side="L",
    )
    p_cond = _cond(comparison.assess(snap, ends, refs), "policy")
    assert p_cond["status"] == "supported" and p_cond["details"]["risk"] is True
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="R", reported_reason="追溯适用差异")["kind"] == "R"


def test_unified_extended_measure_custody_and_scope_conditions():
    # 1. Unit/basis missing premise: holds premature C/N as U with measure priority gap, and redacts cleanly.
    snap, ends, refs = make_inmemory_pair(
        "春季发了3箱大米。",
        "我家领到30袋大米。",
    )
    a = comparison.assess(snap, ends, refs)
    m_cond = _cond(a, "measure")
    assert m_cond["status"] == "missing" and a["status"] == "missing"
    v_c = decision.adjudicate_focus2(snap, ends, refs, reported_kind="C", reported_reason="数量不同")
    assert v_c["kind"] == "U" and v_c["adjudication"]["outcome"]["disposition"] == "held_missing"
    redacted = decision.redact_adjudication(v_c["adjudication"], allowed_depends=set(), allowed_sources=set(snap["sources"]))
    decision.validate_exported_adjudication(redacted, {"kind": "U", "reported_kind": "C"}, set(), snap)

    # 2. Reconciled unit conversion (1箱=10袋, same per-household denominator): excludes C, confirms N.
    snap, ends, refs = make_inmemory_pair(
        "春季每户发3箱大米。",
        "我家一户领到30袋大米。",
        supplements=[("L", "measure", "每箱装10袋大米，都是同一次春季救济。")],
    )
    a = comparison.assess(snap, ends, refs)
    assert _cond(a, "measure")["status"] == "excluded" and a["status"] == "excluded"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="折算一致")["kind"] == "N"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="C", reported_reason="错判矛盾")["kind"] == "U"

    # 3. Verified unit mismatch on same batch & denominator (3箱=30袋 != 20袋): confirms C, blocks false N.
    snap, ends, refs = make_inmemory_pair(
        "春季每户发3箱大米。",
        "春季每户实发20袋大米。",
        supplements=[("L", "measure", "每箱装10袋大米，都是同一次春季救济。")],
    )
    a = comparison.assess(snap, ends, refs)
    m_cond = _cond(a, "measure")
    assert m_cond["status"] == "supported" and m_cond["details"]["expected_kind"] == "C"
    assert decision.adjudicate_focus2(snap, ends, refs, reported_kind="C", reported_reason="实发少于规定")["kind"] == "C"
    v_n = decision.adjudicate_focus2(snap, ends, refs, reported_kind="N", reported_reason="误判并存")
    assert v_n["kind"] == "U" and v_n["adjudication"]["outcome"]["trigger_rule"] == "extended_conflict:measure"


