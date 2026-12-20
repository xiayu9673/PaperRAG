"""Characterization, protection and counterexample tests for pure final-step adjudication."""

from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import set_llm_config
from paper_rag.consistency import fact_decision as decision, fact_review, facts, offline, scope, semantics, support
from paper_rag.evidence_store import fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.web_server import create_app
from tests.test_consistency import fixture as fixture  # noqa: PLC0414
from tests.test_consistency import send, wait
from tests.test_consistency_depth import patch_receiver, read
from tests.test_consistency_retrieval import Reply, launch
from tests.test_consistency_retrieval import flow as flow  # noqa: PLC0414
from tests.test_consistency_support import pair
from tests.test_review_pipeline import _write_test_config, make_engine


def _build_case(left, right, extra=(), *, policy=-1, dates=("", "")):
    snap = {"sources": {}, "units": {}}
    ends = []
    refs = []
    for i, text in enumerate((left, right)):
        sid = "LR"[i]
        is_pol = i == policy
        snap["sources"][sid] = {
            "edition": "policy" if is_pol else "original",
            "rev": "1",
            "date": dates[i],
            "group": "" if is_pol else sid,
        }
        snap["units"][sid] = {"source": sid, "text": text}
        ends.append(scope.end(snap, sid, text))
    for idx, (side_i, text) in enumerate(extra):
        sid = "LR"[side_i]
        uid = f"u{idx}"
        is_pol = side_i == policy
        snap["units"][uid] = {"source": sid, "text": text}
        anchor = scope.end(snap, uid, text)
        refs.append(
            {
                "id": f"ref{idx}",
                "target": sid,
                "anchor": anchor,
                "purpose": support.classify(text, is_pol),
                "binding": {"edition": "policy" if is_pol else "original", "rev": "1"},
            }
        )
    return snap, ends, refs


def _inspect_receipt(snap, ends, refs, *, kind, reason, checks, gap=None):
    parts = {}
    cites = []
    used = []
    for side, end in zip("LR", ends, strict=True):
        parts[side] = {"text": end["exact"], "source": snap["units"][end["id"]]["source"], "side": side}
    for n, ref in enumerate(refs, 1):
        code = f"b{n}"
        side = "L" if ref["target"] == ends[0]["id"] else "R"
        parts[code] = {
            "text": ref["anchor"]["exact"],
            "source": snap["units"][ref["anchor"]["id"]]["source"],
            "side": side,
        }
        cites.append({"code": code, "anchor": ref["anchor"], "target": ref["target"], "purpose": ref["purpose"]})
        used.append([code, ref["anchor"]["exact"]])
    plan = SimpleNamespace(parts=parts, snap=snap)
    obj = {
        "kind": kind,
        "main": [ends[0]["exact"], ends[1]["exact"]],
        "used": used,
        "checks": checks,
        "reason": reason,
    }
    trace, unanswered = fact_review.inspect(plan, obj, cites, gap)
    blocked = [unanswered] if unanswered else []
    verdict = decision.evaluate_focused_facts(kind, reason, trace=trace, blocked=blocked, gap=gap)
    return trace, verdict


# --- D0 Protection cases: M1a, J1c, E1a, P1a (legacy over-deferral vs facts-1 confirmed) ---

PROTECTED_SOLVABLE = [
    (
        "M1a",
        "南岗厂周沐生平第一次转正是2011年。",
        "西渠厂周沐生平第一次转正是2014年。",
        [(0, "两家厂档案里有两位同名的周沐，各是各的人。")],
        -1,
        "N",
        [["identity", "distinct", ["L", "R", "b1"]]],
        "T",
    ),
    (
        "J1c",
        "卢和2016年在松浦镇第一次当站长。",
        "卢和2019年在竹屿镇第一次当站长。",
        [(1, "同一位卢和从松浦调到竹屿，各说首次到本镇任职。")],
        -1,
        "N",
        [["identity", "distinct", ["L", "R", "b1"]]],
        "T",
    ),
    (
        "E1a",
        "榆瓦线第一次开通是在2013年。",
        "榆瓦线首次公开售票载客是在2015年。",
        [(0, "开通是指内部空车联调，没有接待任何乘客。")],
        -1,
        "N",
        [["stage", "distinct", ["L", "R", "b1"]]],
        "T",
    ),
    (
        "P1a",
        "东杉站办证当天应当缴费。",
        "我在东杉站办证，没缴费。",
        [(0, "附页规定星期日办证免收该费用。"), (1, "我是星期日办的。")],
        0,
        "N",
        [["exception", "distinct", ["L", "R", "b1", "b2"]]],
        "R",
    ),
]


@pytest.mark.parametrize("name,left,right,extra,policy,expected,checks,wrong_kind", PROTECTED_SOLVABLE)
def test_d0_legacy_vs_facts1_on_m1a_j1c_e1a_p1a(
    name, left, right, extra, policy, expected, checks, wrong_kind
):
    snap, ends, refs = _build_case(left, right, extra, policy=policy)
    # 1. Legacy focus-2 path: comparison-3 now resolves P1a exemption directly, while M1a/J1c/E1a still downgrade -> U.
    legacy = decision.evaluate_focused_legacy(snap, ends, refs, expected, "独立依据可并存")
    if name == "P1a":
        assert legacy["final_kind"] == expected and legacy["semantic_disagreement"] is False, name
    else:
        assert legacy["final_kind"] == "U" and legacy["semantic_disagreement"] is True, name

    # 2. Pure facts-1 path confirms valid N without false date/policy downgrade.
    _, confirmed = _inspect_receipt(snap, ends, refs, kind=expected, reason="独立依据可并存", checks=checks)
    assert confirmed["final_kind"] == expected, name
    assert confirmed["outcome"] == "confirmed", name
    assert confirmed["semantic_disagreement"] is False, name

    # 3. Mirror swap symmetry (including policy moved from L to R).
    swapped_extra = [(1 - s, t) for s, t in extra]
    swapped_policy = -1 if policy < 0 else 1 - policy
    snap_s, ends_s, refs_s = _build_case(right, left, swapped_extra, policy=swapped_policy)
    _, confirmed_s = _inspect_receipt(
        snap_s, ends_s, refs_s, kind=expected, reason="独立依据可并存", checks=checks
    )
    assert confirmed_s["final_kind"] == expected and confirmed_s["outcome"] == "confirmed", name

    # 4. Faulty contradicting opinion triggers explicit counterevidence (not missing/unparsed).
    wrong_checks = [[checks[0][0], "matched", checks[0][2]]]
    _, countered = _inspect_receipt(snap, ends, refs, kind=wrong_kind, reason="误判分歧", checks=wrong_checks)
    assert countered["final_kind"] == "U", name
    assert countered["outcome"] == "counterevidence", name
    assert countered["semantic_disagreement"] is True and countered["counterevidence"], name


# --- D0 Protection cases: J20a, E20a + silent/gap boundary (never release unsupported definite verdict) ---

PROTECTED_GAPS = [
    (
        "J20a",
        "纪秋2012年头一回当白桥店的店长。",
        "纪秋2015年头一回当槐东店的店长。",
        [
            (0, "集团人员记录确认两边是纪秋本人。"),
            (1, "旧店牌在仓库里，两块店牌的印章都是集团的。"),
        ],
        -1,
        "N",
        [["identity", "distinct", ["L", "R", "b1", "b2"]]],
        "B",
    ),
    (
        "E20a",
        "柏桐厂新仓首次启用在2015年。",
        "柏桐厂新仓第一次接外商订单在2017年。",
        [
            (0, "新仓那年门头是深蓝色，开门前敲了锣。"),
            (1, "我说的是首次接单，不是挂牌。"),
        ],
        -1,
        "N",
        [["stage", "distinct", ["L", "R", "b1", "b2"]]],
        "L",
    ),
    (
        "E1c",
        "榆瓦线第一次开通是在2013年。",
        "榆瓦线首次公开售票载客是在2015年。",
        [(0, "提问者问指内测还是载客，受访者没有回答。")],
        -1,
        "N",
        [["stage", "distinct", ["L", "R", "b1"]]],
        "L",
    ),
    (
        "M20a",
        "水汀仓李霁在2019年参加了第一次点名。",
        "水汀仓李霁2019年头一次点名时没参加。",
        [
            (0, "仓库分两班，我说的是早班李霁。"),
            (1, "我说的李霁平时也在仓库打球。"),
        ],
        -1,
        "C",
        [["identity", "matched", ["L", "R", "b1", "b2"]]],
        "R",
    ),
    (
        "P20a",
        "五桐车场的规程要求外来车辆入场登记。",
        "我开的车在五桐车场没有登记。",
        [
            (0, "车辆归属按行驶证登记地区认定。"),
            (1, "我本人是外地人，开的车是朋友借给我的。"),
        ],
        0,
        "R",
        [["scope", "matched", ["L", "R", "b1", "b2"]]],
        "R",
    ),
    (
        "P21b",
        "桂塘站所有进站人员须登记。",
        "进桂塘站时我没登记。",
        [
            (0, "仅当班医护执行救援任务可免登记。"),
            (1, "我带着医院的工作证进站。"),
        ],
        0,
        "N",
        [["exception", "distinct", ["L", "R", "b1", "b2"]]],
        "R",
    ),
]


@pytest.mark.parametrize("name,left,right,extra,policy,bad_kind,checks,expected_side", PROTECTED_GAPS)
def test_d0_missing_premise_held_as_missing_not_counterevidence(
    name, left, right, extra, policy, bad_kind, checks, expected_side
):
    snap, ends, refs = _build_case(left, right, extra, policy=policy)
    _, held = _inspect_receipt(snap, ends, refs, kind=bad_kind, reason="无依据定论", checks=checks)
    assert held["final_kind"] == "U", name
    assert held["outcome"] in ("missing", "blocked"), name
    assert held["semantic_disagreement"] is False and held["incomplete"] is True, name
    assert held["priority_side"] == expected_side, name


def test_rule_unparsed_preserved_and_not_classified_as_counterevidence():
    snap, ends, refs = _build_case(
        "东坡合作社春季账册封面是浅蓝色。",
        "东坡合作社春季账册封面为深灰色。",
        [(0, "原册现存村委档案室第二排。")],
    )
    trace, verdict = _inspect_receipt(
        snap,
        ends,
        refs,
        kind="C",
        reason="账册封面颜色描述相反。",
        checks=[["event", "matched", ["L", "R", "b1"]]],
    )
    assert trace["local"] == "U"
    assert all(c["state"] == "unparsed" for c in trace["checks"])
    assert verdict["final_kind"] == "C"
    assert verdict["outcome"] == "unparsed"
    assert verdict["semantic_disagreement"] is False
    assert verdict["local_unverified"] is True


def test_cited1_pure_evaluator_preserves_legacy_adoption_boundary():
    snap, ends, refs = _build_case(
        "南岗厂周沐生平第一次转正是2011年。",
        "西渠厂周沐生平第一次转正是2014年。",
        [(0, "两家厂档案里有两位同名的周沐，各是各的人。")],
    )
    # cited-1 only downgrades N on policy pairs with missing policy assessment; non-policy N is retained.
    cited_n = decision.evaluate_cited(snap, ends, refs, "N", "异人")
    assert cited_n["final_kind"] == "N" and cited_n["outcome"] == "retained"
    # Legacy focus-2 downgrades the exact same N because of disjoint years.
    focus_n = decision.evaluate_focused_legacy(snap, ends, refs, "N", "异人")
    assert focus_n["final_kind"] == "U" and focus_n["semantic_disagreement"] is True


# --- Priority 1: K09 cross-side fee attribution & independent negative counterexamples ---


def test_k09_cross_side_fee_attribution_and_counterexamples():
    actual = "2023年桥溪镇种植户申请水表被要求缴了六十元。"
    policy = "水表押金每户最高收五十元。"
    period_ref = (1, "桥溪镇所有种植户自2022年起按本条办理。")

    # Positive: policy-side supplement uniquely attributes the exact 60元 payment solely to water-meter deposit.
    ok = read(actual, policy, [(1, "上文六十元均为该户一只水表的押金。"), period_ref], policy=1)
    assert ok["kind"] == "R"
    assert any("60元 > 50元" in c["formula"] for c in ok["checks"])
    # Both supplements are required in provenance (removing fee attribution would revert to U).
    assert set(ok["checks"][0]["depends"]) == {"ref0", "ref1"}
    # Symmetric when policy is placed on L.
    mirrored = read(
        policy,
        actual,
        [(0, "上文六十元均为该户一只水表的押金。"), (0, "桥溪镇所有种植户自2022年起按本条办理。")],
        policy=0,
    )
    assert mirrored["kind"] == "R"

    # Negative counterexamples: never treat any same number as the regulated fee!
    for bad_supp in [
        "另收逾期违约金六十元。",
        "上文六十元含水表押金和材料费。",
        "上文五十元均为该户一只水表的押金。",
        "上文六十元并非该户水表的押金。",
        "上文六十元均为该户电表的押金。",
    ]:
        res = read(actual, policy, [(1, bad_supp), period_ref], policy=1)
        assert res["kind"] == "U", bad_supp


def test_multi_passenger_policy_fare_requires_verified_breakdown():
    policy = "《银洲渡规》本市普通旅客每次至多收三元。"
    actual = "银洲我付了六元，是两个本市普通旅客同船。"
    # Without breakdown: MUST defer (U), never emit unsafe R!
    assert read(policy, actual, policy=0)["kind"] == "U"
    # With exact verified arithmetic breakdown (2 * 3 = 6): N.
    with_split = read(policy, actual, [(1, "银洲渡船的六元是两张船票合计，每人三元。")], policy=0)
    assert with_split["kind"] == "N"
    # Mismatched arithmetic (2 * 4 != 6): MUST defer (U).
    bad_split = read(policy, actual, [(1, "银洲渡船的六元是两张船票合计，每人四元。")], policy=0)
    assert bad_split["kind"] == "U"


# --- Priority 2: X16.1 shared seasonal batch & X16.2 relative time anchor ---


def test_x16_1_seasonal_batch_and_counterexamples():
    # Positive: shared season (夏季) + verified two-household total == per-household rate.
    ok = read(
        "桂塘组夏季每户发一匹布。",
        "桂塘组夏季我们一共拿到两匹布。",
        [(0, "桂塘组夏季发放口径是按登记户。"), (1, "我们是两个独立户，口径是两户合计。")],
    )
    assert ok["kind"] == "N"
    assert "1匹/户" in ok["checks"][0]["formula"]

    # Negative 1: no shared season or batch indicator -> stay U.
    no_batch = read(
        "桂塘组每户发一匹布。",
        "桂塘组我们一共拿到两匹布。",
        [(0, "桂塘组发放口径是按登记户。"), (1, "我们是两个独立户，口径是两户合计。")],
    )
    assert no_batch["kind"] == "U" and no_batch["checks"][0]["purpose"] == "scope"

    # Negative 2: conflicting seasons (春季 vs 秋季) -> stay U.
    diff_season = read(
        "桂塘组春季每户发一匹布。",
        "桂塘组秋季我们一共拿到两匹布。",
        [(0, "桂塘组春季发放口径是按登记户。"), (1, "我们是两个独立户，口径是两户合计。")],
    )
    assert diff_season["kind"] == "U" and diff_season["checks"][0]["purpose"] == "measure"


def test_x16_2_relative_date_anchor_boundaries():
    left = "木河社今年每户只发了四捆草绳。"
    right = "木河社今年我家拿到了五捆草绳。"
    extra = [
        (0, "木河社发放指的是本年终期实发给每一户的全部数。"),
        (1, "我家在本年同一批草绳名单内，只说这一户，五捆是实收。"),
    ]
    # 1. Both interview dates absent -> MUST remain U pointing to B/date.
    unanchored = read(left, right, extra, dates=("", ""))
    assert unanchored["kind"] == "U"
    assert any(c["purpose"] == "date" and c["side"] == "B" for c in unanchored["checks"])

    # 2. Only L has date -> U pointing specifically to missing side R.
    half = read(left, right, extra, dates=("2024-06-01", ""))
    assert half["kind"] == "U"
    assert any(c["purpose"] == "date" and c["side"] == "R" for c in half["checks"])

    # 3. Same-year interview dates -> anchored same year -> C.
    same_year = read(left, right, extra, dates=("2024-06-01", "2024-08-15"))
    assert same_year["kind"] == "C"

    # 4. Different-year interview dates -> MUST NOT emit C across different years!
    diff_year = read(left, right, extra, dates=("2024-06-01", "2023-08-15"))
    assert diff_year["kind"] == "U"
    assert any(c["purpose"] == "date" for c in diff_year["checks"])


def test_policy_independent_exclusion_vs_required_missing_page():
    # P5a / P12: independent scope exclusion settles N even with an unrelated missing appendix.
    p5a = read(
        "沙里县的临时码头按月结算。",
        "东湾县的这座码头没有按月结算。",
        [(0, "办法效力只及沙里县境内，特许情形另见附录，附录遗失。"), (1, "我这处完全在东湾境内，两个县没有重叠。")],
        policy=0,
    )
    assert p5a["kind"] == "N"

    p12 = read(
        "溪岚镇本年度的申领办法只适用于本镇在校生。",
        "我没有按溪岚镇程序申领。",
        [(0, "实施起点的附件已经缺页。"), (1, "我在外镇上学，从来不在溪岚镇任何学校就读。")],
        policy=0,
    )
    assert p12["kind"] == "N"

    # P3b / Z24: missing page IS the scope definition -> MUST stay U with state='missing'.
    z24 = read(
        "紫园站对临时工收了八元清洁费。",
        "清洁费一律不收取。",
        [(1, "仅对附表工种适用，摘录中不含附表。")],
        policy=1,
    )
    assert z24["kind"] == "U" and z24["checks"][0]["state"] == "missing"

    # Date range guard vs arrival verb "年到".
    assert semantics.event_date_span("2018年到2020年都在施工。") is None
    assert semantics.event_date_span("2020年春天买的。")["start"] == "2020-01-01"
    # Same-year season vs mid-year effective date still defers on precision boundary.
    boundary = read(
        "轮渡每次收两元，从2020年5月起适用。",
        "那张船票是2020年春天买的，付了三元。",
        policy=0,
    )
    assert boundary["kind"] == "U"


# --- End-to-end HTTP + Ledger + Offline Export verification of three verdict states ---


def test_end_to_end_unparsed_and_offline_fact_outcome_validation(flow, monkeypatch):
    c, b, fake = flow
    patch_receiver(monkeypatch, [["event", "matched", ["L", "R"]]])
    fake.kind = "C"
    launch(c, dict(b, fact_protocol=facts.VERSION))
    out = wait(c, b)
    op = pair(out, b["pair_id"])["opinions"][-1]
    assert op["reported_kind"] == "C"
    assert op["kind"] == "C"
    assert op["verdict_state"] == "unparsed"
    assert op["local_unverified"] is True
    assert op["semantic_disagreement"] is False
    assert op["fact_review"]["outcome"] == "unparsed"

    packet = send(c, "export", b, confirmed=True)
    exported_op = pair(packet["report"], b["pair_id"])["opinions"][-1]
    assert exported_op["fact_outcome"] == "unparsed"
    assert "verdict_state" not in exported_op and "override_reason" not in exported_op
    assert "规则未能判读" in offline.html(packet)

    # Tampering with fact_outcome must fail offline.restore().
    altered = deepcopy(packet)
    pair(altered["report"], b["pair_id"])["opinions"][-1]["fact_outcome"] = "invented"
    altered["checksum"] = fingerprint(dict(format=altered["format"], report=altered["report"]))
    with pytest.raises(InputProblem):
        offline.restore(altered)

    # Legacy exports lacking fact_outcome remain valid.
    legacy_pack = deepcopy(packet)
    pair(legacy_pack["report"], b["pair_id"])["opinions"][-1].pop("fact_outcome")
    legacy_pack["checksum"] = fingerprint(dict(format=legacy_pack["format"], report=legacy_pack["report"]))
    assert offline.restore(legacy_pack)


def test_end_to_end_counterevidence_missing_and_withdrawal_invalidation(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        root_tmp = Path(tmp)
        cfg = _write_test_config(root_tmp)
        price = {"model": "fixture", "provider": "openai_compatible", "base_url": "https://fake.invalid/v1"}
        set_llm_config(cfg, **price, api_key="irrelevant")
        with closing(make_engine(cfg)) as eng:
            pdir = eng.config.primary_dir / "Demo"
            pdir.mkdir(parents=True)
            (pdir / "a.txt").write_text(
                "榆瓦线第一次开通是在2013年。\n\n开通是指内部空车联调，没有接待任何乘客。\n\n柏桐厂新仓首次启用在2015年。\n\n新仓那年门头是深蓝色，开门前敲了锣。",
                encoding="utf8",
            )
            (pdir / "b.txt").write_text(
                "榆瓦线首次公开售票载客是在2015年。\n\n柏桐厂新仓第一次接外商订单在2017年。\n\n我说的是首次接单，不是挂牌。",
                encoding="utf8",
            )
            assert not eng.sync_primary().errors
            reply = Reply()
            app = create_app(engine=eng, llm_transport_override=reply)
            with TestClient(app, headers={"X-PaperRAG-Library": backup.workspace(eng.config)}) as client:
                assert client.post(
                    "/api/review/job_price", json=dict(price, input=1, output=2, currency="CNY")
                ).is_success
                cat = send(client, "open", {"project": "Demo"})
                ctx = {k: cat[k] for k in ("space_id", "generation", "project")}
                picked = []
                for f in sorted(cat["files"], key=lambda x: x["rel_path"]):
                    u = send(client, "units", dict(ctx, **f))
                    picked.append(dict(f, rev=u["rev"], units=list(range(u["total"]))))
                r = send(client, "create", ctx, sources=picked)
                ctx["run_id"] = r["run_id"]
                sn = r["snapshot"]

                # Case 1: E1a counterevidence (assistant wrongly says T when linked supplement proves distinct stages N)
                pid1 = send(
                    client,
                    "pair",
                    ctx,
                    kind="T",
                    ends=[
                        scope.end(sn, "S1.0", "榆瓦线第一次开通是在2013年。"),
                        scope.end(sn, "S2.0", "榆瓦线首次公开售票载客是在2015年。"),
                    ],
                )["pair_id"]
                att = send(
                    client,
                    "attach",
                    ctx,
                    pair_id=pid1,
                    basis_revision=0,
                    gap_revision=0,
                    target="S1.0",
                    purpose="stage",
                    anchor=scope.end(sn, "S1.1", "开通是指内部空车联调，没有接待任何乘客。"),
                )
                ref_id = pair(att["report"], pid1)["supports"][0]["id"]
                reply.kind = "T"
                reply.use = ["b1"]
                patch_receiver(monkeypatch, [["stage", "matched", ["L", "R", "b1"]]])
                req1 = dict(
                    ctx,
                    pair_id=pid1,
                    basis_revision=1,
                    gap_revision=0,
                    client="api",
                    mode="local",
                    reading="excerpt",
                    protocol="focus-2",
                    fact_protocol=facts.VERSION,
                    support_ids=[ref_id],
                )
                launch(client, req1)
                op1 = pair(wait(client, ctx), pid1)["opinions"][-1]
                assert op1["reported_kind"] == "T" and op1["kind"] == "U"
                assert op1["verdict_state"] == "counterevidence" and op1["semantic_disagreement"] is True
                assert op1["incomplete"] is False and op1["fact_review"]["counterevidence"]
                exp1 = send(client, "export", ctx, confirmed=True, include_supports=True)
                assert "检出明确反证" in offline.html(exp1)

                # Withdrawing ref_id invalidates op1, and re-attaching same quote does NOT revive op1.
                send(client, "withdraw", ctx, pair_id=pid1, basis_revision=1, gap_revision=0, support_id=ref_id)
                assert pair(send(client, "get", ctx), pid1)["opinions"][-1]["invalid"] is True
                send(
                    client,
                    "attach",
                    ctx,
                    pair_id=pid1,
                    basis_revision=2,
                    gap_revision=0,
                    target="S1.0",
                    purpose="stage",
                    anchor=scope.end(sn, "S1.1", "开通是指内部空车联调，没有接待任何乘客。"),
                )
                assert pair(send(client, "get", ctx), pid1)["opinions"][-2]["invalid"] is True

                # Case 2: E20a missing premise (assistant falsely claims N despite unclarified 启用 on L)
                pid2 = send(
                    client,
                    "pair",
                    ctx,
                    kind="U",
                    ends=[
                        scope.end(sn, "S1.2", "柏桐厂新仓首次启用在2015年。"),
                        scope.end(sn, "S2.1", "柏桐厂新仓第一次接外商订单在2017年。"),
                    ],
                )["pair_id"]
                att2a = send(
                    client,
                    "attach",
                    ctx,
                    pair_id=pid2,
                    basis_revision=0,
                    gap_revision=0,
                    target="S1.2",
                    purpose="stage",
                    anchor=scope.end(sn, "S1.3", "新仓那年门头是深蓝色，开门前敲了锣。"),
                )
                r2a = pair(att2a["report"], pid2)["supports"][0]["id"]
                att2b = send(
                    client,
                    "attach",
                    ctx,
                    pair_id=pid2,
                    basis_revision=1,
                    gap_revision=0,
                    target="S2.1",
                    purpose="stage",
                    anchor=scope.end(sn, "S2.2", "我说的是首次接单，不是挂牌。"),
                )
                r2b = pair(att2b["report"], pid2)["supports"][1]["id"]
                reply.kind = "N"
                reply.use = ["b1", "b2"]
                patch_receiver(monkeypatch, [["stage", "distinct", ["L", "R", "b1", "b2"]]])
                req2 = dict(
                    ctx,
                    pair_id=pid2,
                    basis_revision=2,
                    gap_revision=0,
                    client="api",
                    mode="local",
                    reading="excerpt",
                    protocol="focus-2",
                    fact_protocol=facts.VERSION,
                    support_ids=[r2a, r2b],
                )
                launch(client, req2)
                op2 = pair(wait(client, ctx), pid2)["opinions"][-1]
                assert op2["reported_kind"] == "N" and op2["kind"] == "U"
                assert op2["verdict_state"] == "missing" and op2["semantic_disagreement"] is False
                assert op2["incomplete"] is True and op2["gap"]["side"] == "L"
                assert op2["fact_review"]["next_action"] == "gather_evidence"
                exp2 = send(client, "export", ctx, confirmed=True, include_supports=True)
                assert "缺少关键前提" in offline.html(exp2)


@pytest.mark.parametrize(
    "full_text,clipped,edition,expected_purpose",
    [
        ("第一次开通是2019年。刚才说错了。", "第一次开通是2019年。", "original", "question"),
        ("新册也是工号A31，但号码每年重新编。", "新册也是工号A31", "original", "identity"),
        ("办理费最高收五十元，星期日免缴。", "办理费最高收五十元", "policy", "exception"),
        ("本条2022年起施行，之前不追溯。", "本条2022年起施行", "policy", "date"),
    ],
)
def test_clipped_trailing_correction_or_caveat_is_blocked(full_text, clipped, edition, expected_purpose):
    parts = {
        "L": {"text": full_text, "source": "L", "side": "L"},
        "R": {"text": "2020年办理收了六十元。", "source": "R", "side": "R"},
    }
    plan = SimpleNamespace(
        parts=parts,
        snap={
            "sources": {
                "L": {"edition": edition, "group": "" if edition == "policy" else "L"},
                "R": {"edition": "original", "group": "R"},
            }
        },
    )
    obj = {
        "kind": "R" if edition == "policy" else "T",
        "main": [clipped, "2020年办理收了六十元。"],
        "used": [],
        "checks": [["scope" if edition == "policy" else "stage", "matched", ["L", "R"]]],
    }
    trace, problem = fact_review.inspect(plan, obj, [], None)
    assert problem and problem["side"] == "L" and problem["purpose"] == expected_purpose
    verdict = decision.evaluate_focused_facts(obj["kind"], "截去后半句", trace=trace, blocked=[problem])
    assert verdict["final_kind"] == "U" and verdict["outcome"] == "blocked"
    assert verdict["next_action"] == "gather_evidence"


def test_checks_state_coherence_and_next_action_mapping():
    # Claiming T/C/R while marking the only L+R check as "distinct" contradicts the label.
    with pytest.raises(InputProblem):
        fact_review.validate([["stage", "distinct", ["L", "R"]]], {"L": "L", "R": "R"}, "T", None)
    # Claiming N with "distinct" remains valid.
    assert fact_review.validate([["stage", "distinct", ["L", "R"]]], {"L": "L", "R": "R"}, "N", None)
    assert decision.next_action_for("counterevidence") == "peer_review"
    assert decision.next_action_for("missing") == "gather_evidence"
    assert decision.next_action_for("unparsed") == "human_verify"
    assert decision.next_action_for("confirmed") == "human_confirm"


def test_blind_safety_invariants_colloquial_unverified_and_permissive_custody():
    # Negated / unverified roster checks must never be misread as positive roster membership.
    u_roster = read(
        "杏林组首批每户实发两箱肥皂。",
        "杏林组首批我家实收十盒肥皂。",
        [(0, "首批每箱装四盒，全部实发无例外。"), (1, "我家只说了实收十盒，没核对在不在名册里。")],
    )
    assert u_roster["kind"] == "U"
    u_batch = read(
        "南山组所有人无一例外都领到了补贴。",
        "我未领补贴。",
        [(0, "南山组本批一律结清，没有例外。"), (1, "我没核实自己属不属于本批。")],
    )
    assert u_batch["kind"] == "U"
    # Permissive custody ("可以暂存") must classify as unverified (not unparsed) so definite R is held.
    snap, ends, refs = _build_case(
        "《青山规程》窗口可以暂存相关证明材料。",
        "我的证明原件在青山窗口留了一周，钥匙在办事员手里。",
        policy=0,
    )
    _, held = _inspect_receipt(
        snap, ends, refs, kind="R", reason="误把许可条款当禁止", checks=[["custody", "matched", ["L", "R"]]]
    )
    assert held["final_kind"] == "U" and held["outcome"] == "missing" and held["semantic_disagreement"] is False
