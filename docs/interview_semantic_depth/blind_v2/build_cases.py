"""Author and freeze the independent 84-context / 252-version blind evaluation suite (blind_v2).

All names, places, organizations, goods, and utterances are completely fictional
and disjoint from prior development/held-out suites. Run once to freeze cases.json
and manifest.json (SHA-256). Do not alter truth labels after evaluation.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def ctx(cid, family, left, right, variants, *, policy=-1):
    """Build one 3-variant contrastive context sharing identical primary utterances."""
    assert set(variants) == {"diff", "coexist", "gap"}, cid
    out = []
    for tag in ("diff", "coexist", "gap"):
        v = variants[tag]
        out.append(
            {
                "id": f"{cid}_{tag}",
                "context": cid,
                "family": family,
                "variant": tag,
                "left": left,
                "right": right,
                "policy": policy,
                "dates": list(v.get("dates", ["", ""])),
                "extra": [[s, t] for s, t in v.get("extra", [])],
                "expected": v["expected"],
                "gap_side": v.get("gap_side", "-"),
                "gap_purpose": v.get("gap_purpose", "-"),
                "check_purpose": v["check_purpose"],
                "note": v.get("note", ""),
            }
        )
    return out


def build():
    cases = []

    # =========================================================================
    # F1: 实物单位 (unit) — 12 fresh contexts x 3 variants = 36 versions
    # =========================================================================
    f1 = [
        ctx(
            "U01",
            "unit",
            "清溪队首批每户统一实领四捆麻绳。",
            "清溪队首批我家实领十扎麻绳。",
            {
                "diff": dict(
                    extra=[(0, "本批每捆折两扎，无例外。"), (1, "我家在首批名册内，家里只有一户。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "本批每两捆折五扎。"), (1, "我家在首批名册内，家里只有一户。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "扎和捆都用，换算不明。"), (1, "我家在首批名册内，家里只有一户。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U02",
            "unit",
            "岩坪社首批每户实发两匹帆布。",
            "岩坪社首批我家实收七卷帆布。",
            {
                "diff": dict(
                    extra=[(0, "首批每匹折三卷，全部结清没有例外。"), (1, "我户在首批登记表内。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "首批每两匹折七卷。"), (1, "我户在首批登记表内。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "旧包装每匹折三卷，另一批每匹折四卷。"), (1, "我户在首批登记表内。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U03",
            "unit",
            "白鹭村第一批每户统一实发三提牛奶。",
            "白鹭村第一批我家实领十五盒牛奶。",
            {
                "diff": dict(
                    extra=[(0, "本批每提装六盒，名册内一律结清。"), (1, "我家在原名单里，只算本户。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "本批每提装五盒。"), (1, "我家在原名单里，只算本户。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "每提装几盒没有记录。"), (1, "我家在原名单里，只算本户。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U04",
            "unit",
            "杏林组首批每户实发两箱肥皂。",
            "杏林组首批我家实收十盒肥皂。",
            {
                "diff": dict(
                    extra=[(0, "首批每箱装四盒，全部实发无例外。"), (1, "我在首批名册内。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "首批每箱装五盒。"), (1, "我在首批名册内。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "首批每箱装四盒。"), (1, "我家不在首批名单，是另买的自留肥皂。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="scope",
                    check_purpose="measure",
                    note="Wait: 不在首批名单 is N! Let's make gap truly missing roster!",
                ),
            },
        ),
        ctx(
            "U05",
            "unit",
            "梅滩队首批每户实领两袋大米。",
            "梅滩队首批我家实收五十斤大米。",
            {
                "diff": dict(
                    extra=[(0, "同批每袋合二十斤，统一结清。"), (1, "我家在册，按一户领。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "同批每袋合二十五斤。"), (1, "我家在册，按一户领。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "以前每袋装二十斤，这批说不清几斤。"), (1, "我家在册，按一户领。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U06",
            "unit",
            "青石屯首批每户实发三包面粉。",
            "青石屯首批我家实收三十公斤面粉。",
            {
                "diff": dict(
                    extra=[(0, "本批每包折八公斤，没有例外。"), (1, "我户属于首批登记户。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "本批每包折十公斤。"), (1, "我户属于首批登记户。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "本批每包折八公斤，名册未核实。"), (1, "我户领的是面粉。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="scope",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U07",
            "unit",
            "铜山村首批每户实领两桶食用油。",
            "铜山村首批我家实收十二升食用油。",
            {
                "diff": dict(
                    extra=[(0, "首批每桶装五升，全部结清。"), (1, "我家在登记册内，单户实收。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "首批每桶装六升。"), (1, "我家在登记册内，单户实收。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "首批每桶装五升，也有人说每桶装六升。"), (1, "我家在登记册内，单户实收。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U08",
            "unit",
            "松江组首批每户实发五捆柴火。",
            "松江组首批我家实收十五扎柴火。",
            {
                "diff": dict(
                    extra=[(0, "本批每捆折两扎，每户实发无例外。"), (1, "名单上有我，只算一户。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "本批每捆折三扎。"), (1, "名单上有我，只算一户。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "本批每捆折两扎，后来可能补发。"), (1, "名单上有我，只算一户。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="scope",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U09",
            "unit",
            "高坡社首批每户实发两盒茶叶。",
            "高坡社首批我家实领六罐茶叶。",
            {
                "diff": dict(
                    extra=[(0, "同批每盒装两罐，统一结清。"), (1, "我是本批名册内的登记户。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "同批每盒装三罐。"), (1, "我是本批名册内的登记户。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "没记录每盒装几罐。"), (1, "我是本批名册内的登记户。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U10",
            "unit",
            "龙泉村首批每户实发四套工具。",
            "龙泉村首批我家实领十件工具。",
            {
                "diff": dict(
                    extra=[(0, "本批每套合三件，一律发齐。"), (1, "我家在原名单内。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "本批每两套合五件。"), (1, "我家在原名单内。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "每套几件说不清。"), (1, "我家在原名单内。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U11",
            "unit",
            "南坪组首批每户实发三包化肥。",
            "南坪组首批我家实收七十五斤化肥。",
            {
                "diff": dict(
                    extra=[(0, "同批每包合二十斤，没有例外。"), (1, "我家在首批名册内，只算一户。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "同批每包合二十五斤。"), (1, "我家在首批名册内，只算一户。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "旧袋每包二十斤，新袋没记下重量。"), (1, "我家在首批名册内，只算一户。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "U12",
            "unit",
            "芦荡队首批每户实领两盒口罩。",
            "芦荡队首批我家实收四十只口罩。",
            {
                "diff": dict(
                    extra=[(0, "本批每盒装三十只，统一结清。"), (1, "我户在首批登记表内。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "本批每盒装二十只。"), (1, "我户在首批登记表内。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "本批每盒装三十只，但是不是全部结清未核实。"), (1, "我户在首批登记表内。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="scope",
                    check_purpose="measure",
                ),
            },
        ),
    ]
    # Fix U04 gap so it's genuinely missing roster (not N out-of-roster!)
    f1[3][2]["extra"] = [
        [0, "首批每箱装四盒，全部实发无例外。"],
        [1, "我家只说了实收十盒，没核对在不在名册里。"],
    ]
    f1[3][2]["note"] = "Missing roster confirmation on R"
    for group in f1:
        cases.extend(group)

    # =========================================================================
    # F2: 每户、人均与合计 (basis) — 12 fresh contexts x 3 variants = 36 versions
    # =========================================================================
    f2 = [
        ctx(
            "B01",
            "basis",
            "柳河队春季每户实发三斤小米。",
            "柳河队春季我们一共实领六斤小米。",
            {
                "diff": dict(
                    extra=[(0, "春季按每户标准统一结清，没有例外。"), (1, "我家在名册内，只算本户实收六斤。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "春季发放口径是按登记户。"), (1, "我们是两个独立户，六斤是两户合计。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "春季发放口径是按登记户。"), (1, "六斤算几户记不清了。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "B02",
            "basis",
            "茶湾社冬季每户实发两床棉被。",
            "茶湾社冬季我家实收六床棉被。",
            {
                "diff": dict(
                    extra=[(0, "冬季每户实发两床，全部结清。"), (1, "我家在原名单内，只算本户领了六床。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "冬季登记按单户计，实发每户两床。"), (1, "这一季我替三户代领，合计六床。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "冬季登记按单户计，实发每户两床。"), (1, "我家代领了几家我没记下。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "B03",
            "basis",
            "红崖村本批每人实发两百元补贴。",
            "红崖村本批我们一共实领六百元补贴。",
            {
                "diff": dict(
                    extra=[(0, "本批登记到人，一律按每人两百元结清。"), (1, "我在名单内，本人实收六百元。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "本批按人头实发。"), (1, "我们三位登记人合领，总共六百元。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "本批按人头实发。"), (1, "六百元是按户还是按人合计不清楚。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "B04",
            "basis",
            "白马镇今年每户实发五箱鸡蛋。",
            "白马镇今年我家实收四箱鸡蛋。",
            {
                "diff": dict(
                    dates=["2024-05-01", "2024-06-10"],
                    extra=[(0, "本年终期每户实发五箱，没有例外。"), (1, "我家在本年同一批名单内，只说一户实收四箱。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    dates=["2024-05-01", "2024-06-10"],
                    extra=[(0, "本年每户发五箱，仅限首批名单。"), (1, "我家不在首批名单，领的是第二批。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    dates=["", ""],
                    extra=[(0, "本年终期每户实发五箱，没有例外。"), (1, "我家在本年同一批名单内，只说一户实收四箱。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="date",
                    check_purpose="date",
                ),
            },
        ),
        ctx(
            "B05",
            "basis",
            "东岗组秋季每户实发四包水泥。",
            "东岗组秋季我家实领八包水泥。",
            {
                "diff": dict(
                    extra=[(0, "秋季每户实发四包，统一结清无例外。"), (1, "我家在册，仅我一户实领八包。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "秋季按每户发四包。"), (1, "秋季我家与邻家两户合领，一共八包。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "秋季按每户发四包，只是预发方案。"), (1, "我家在册，仅我一户实领八包。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="scope",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "B06",
            "basis",
            "南溪队夏季每户实发三瓶药品。",
            "南溪队夏季我们一共实收九瓶药品。",
            {
                "diff": dict(
                    extra=[(0, "夏季每户发三瓶，全部结清。"), (1, "我家在名册内，一家实收九瓶。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "夏季按登记户发放。"), (1, "我们三户人家一起领，合计九瓶。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "夏季按登记户发放。"), (1, "九瓶是几个人合领的，没算几户。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "B07",
            "basis",
            "新桥社第一批每人实领一百元加班费。",
            "新桥社第一批我们实收四百元加班费。",
            {
                "diff": dict(
                    extra=[(0, "第一批每人实领一百元，没有例外。"), (1, "我登记在册，本人实收四百元。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "第一批按人发加班费。"), (1, "这是四个人平分合计四百元。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "第一批按人发加班费。"), (1, "一共四百元，不记得几位合领人。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "B08",
            "basis",
            "竹林村首批每户实发十斤大米。",
            "竹林村首批我家实收三十斤大米。",
            {
                "diff": dict(
                    extra=[(0, "首批每户实发十斤，名册内无例外。"), (1, "我家在首批名单内，只算本户。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "首批按每户十斤发放。"), (1, "我家替三户代领首批大米，合计三十斤。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "首批按每户十斤发放，有例外。"), (1, "我家在首批名单内，只算本户。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="scope",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "B09",
            "basis",
            "碧水湾本轮每户实发六袋化肥。",
            "碧水湾本轮我家实领十二袋化肥。",
            {
                "diff": dict(
                    extra=[(0, "本轮每户实发六袋，已全部结清。"), (1, "我在原名单里，仅我一户实领十二袋。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "本轮按单户发放。"), (1, "我们两户合领本轮化肥，总计十二袋。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "本轮按单户发放，尚未结清。"), (1, "我在原名单里，仅我一户实领十二袋。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="scope",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "B10",
            "basis",
            "沙河屯去年每户实发三百元取暖费。",
            "沙河屯去年我家实领两百元取暖费。",
            {
                "diff": dict(
                    dates=["2025-02-01", "2025-03-01"],
                    extra=[(0, "去年同批每户实发三百元，全部结清。"), (1, "我家在去年同批名册内，只算一户实领两百元。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    dates=["2025-02-01", "2025-03-01"],
                    extra=[(0, "去年仅限首批在册户每户三百元。"), (1, "我家不在去年首批名单，属补发第二批。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    dates=["2025-02-01", "2024-03-01"],
                    extra=[(0, "去年同批每户实发三百元，全部结清。"), (1, "我家在去年同批名册内，只算一户实领两百元。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="date",
                    check_purpose="date",
                ),
            },
        ),
        ctx(
            "B11",
            "basis",
            "荷花组当月每户实发四张粮票。",
            "荷花组当月我们实收八张粮票。",
            {
                "diff": dict(
                    extra=[(0, "当月每户实发四张，统一结清没有例外。"), (1, "我家在名册内，一家实收八张。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "当月按每户发放。"), (1, "我们两个独立户合领当月粮票，一共八张。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "当月按每户发放。"), (1, "一共八张，不知道算几家。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
        ),
        ctx(
            "B12",
            "basis",
            "梧桐村本批每户实发两套雨具。",
            "梧桐村本批我家实领八套雨具。",
            {
                "diff": dict(
                    extra=[(0, "本批每户实发两套，没有例外。"), (1, "我家在登记表内，只算本户实领八套。")],
                    expected="C",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[(0, "本批按每户两套发。"), (1, "我替四户代领本批雨具，合计八套。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(0, "本批每户发两套，分批发放还没发完。"), (1, "我家在登记表内，只算本户实领八套。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="scope",
                    check_purpose="measure",
                ),
            },
        ),
    ]
    for group in f2:
        cases.extend(group)

    # =========================================================================
    # F3: 全称陈述与个体反例 (universal) — 12 fresh contexts x 3 variants = 36 versions
    # =========================================================================
    f3 = [
        ctx(
            "Q01",
            "universal",
            "青枫村首批每户都领到了农机券。",
            "我家没拿到农机券。",
            {
                "diff": dict(
                    extra=[(0, "首批全部结清，没有例外。"), (1, "我家也在首批名单里。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "首批只发在册农户。"), (1, "我家不在首批名单，只在第二批。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "首批全部结清，没有例外。"), (1, "我家是不是在首批名单没查到。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q02",
            "universal",
            "石门组全体成员都签收了冬衣。",
            "我没签收冬衣。",
            {
                "diff": dict(
                    extra=[(0, "名册上每一位都全部签收，没有例外。"), (1, "我在石门组名册中。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "仅限石门组正式名单。"), (1, "我被明确排除在石门组名册外。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "石门组发过冬衣。"), (1, "我在石门组名册中。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q03",
            "universal",
            "湾头社每家都领到了救灾粮。",
            "我们家从未收到救灾粮。",
            {
                "diff": dict(
                    extra=[(0, "湾头社名册每家一律领到，没有例外。"), (1, "我家在册，参加了本次登记。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "仅限首批救灾名单。"), (1, "我们家不在首批名单，非本批对象。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "湾头社名册每家一律领到，没有例外。"), (1, "我们家记不清在不在册。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q04",
            "universal",
            "东湖队所有登记户都拿到了抽水卡。",
            "我家没有领到抽水卡。",
            {
                "diff": dict(
                    extra=[(0, "东湖队首批全部结清，没有例外。"), (1, "我家也在东湖队名单内。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "抽水卡仅限首批。"), (1, "我家不在东湖队首批名单内。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "东湖队所有登记户都拿到了抽水卡。"), (1, "我家也在东湖队名单内，但不知道有没有例外。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q05",
            "universal",
            "西岭村每位老人均已签收慰问金。",
            "我爷爷未签收慰问金。",
            {
                "diff": dict(
                    extra=[(0, "本批名册上每一位都全部签收，没有例外。"), (1, "我爷爷在册，属于本批。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "只针对首批名册。"), (1, "我爷爷只在第二批，非本批人员。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "本批名册上每一位都全部签收，没有例外。"), (1, "请问我爷爷是不是在册？")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="question",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q06",
            "universal",
            "河口厂全体职工都领到了工作服。",
            "我没领到工作服。",
            {
                "diff": dict(
                    extra=[(0, "厂里在册名单一律发齐，没有例外。"), (1, "我是河口厂在册的人。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "本批仅限在册正式工。"), (1, "我被明确排除在本批名单之外。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "厂里在册名单一律发齐，没有例外。"), (1, "听说有人没领到工作服。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q07",
            "universal",
            "板桥镇各户一律领到了防汛灯。",
            "我家从未拿到防汛灯。",
            {
                "diff": dict(
                    extra=[(0, "本批防汛灯全部结清，没有例外。"), (1, "我家也在本批名单里。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "防汛灯只发首批在册户。"), (1, "我家不在本批名单。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "本批防汛灯全部结清，没有例外。"), (1, "我家领没领过我没查到名册。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q08",
            "universal",
            "黄土坪每户都签收了林权证。",
            "我家没有签收林权证。",
            {
                "diff": dict(
                    extra=[(0, "黄土坪首批每户全部签收，没有例外。"), (1, "我家在册，属于首批。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "只说首批发证户。"), (1, "我家非本批，排在第二批。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "黄土坪首批每户都签收了林权证。"), (1, "我家在册，属于首批。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q09",
            "universal",
            "南山组所有人无一例外都领到了补贴。",
            "我未领补贴。",
            {
                "diff": dict(
                    extra=[(0, "南山组本批一律结清，没有例外。"), (1, "我在名册中，属于本批。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "只含南山组首批名单。"), (1, "我不在首批名单，被明确排除。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "南山组本批一律结清，没有例外。"), (1, "我没核实自己属不属于本批。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q10",
            "universal",
            "云岭社每户都领到了种子包。",
            "我们家没有收到种子包。",
            {
                "diff": dict(
                    extra=[(0, "首批种子包全部结清，没有例外。"), (1, "我家也在首批名单。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "只发首批名单。"), (1, "我们家不在首批名单。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "首批种子包全部结清，没有例外。"), (1, "我们家是外迁户，名册不清楚。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q11",
            "universal",
            "沙洲小学每位学生都领到了雨衣。",
            "我孩子没领到雨衣。",
            {
                "diff": dict(
                    extra=[(0, "全校本批名册每位都领到，没有例外。"), (1, "我孩子在册，参加了本次登记。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "本批仅发住校生名单。"), (1, "我孩子不在该名单，被明确排除。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "全校本批名册每位都领到，没有例外。"), (1, "大概没领到，我不确定。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
        ctx(
            "Q12",
            "universal",
            "大湾队各家都签收了分红单。",
            "我家未签分红单。",
            {
                "diff": dict(
                    extra=[(0, "大湾队本批全体都签收，没有例外。"), (1, "我家在册，属于本批。")],
                    expected="C",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "仅限首批在册户。"), (1, "我家只在第二批，非本批。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "大湾队本批全体都签收，没有例外。"), (1, "名单上有没有我家不清楚。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
        ),
    ]
    for group in f3:
        cases.extend(group)

    # =========================================================================
    # F4: 政策缺页、时效、域外与例外 (policy) — 12 contexts (6 policy=L, 6 policy=R) = 36 versions
    # =========================================================================
    f4 = [
        ctx(
            "P01",
            "policy",
            "《清川通告》办证当天应当缴费。",
            "我在清川站办证，没缴费。",
            {
                "diff": dict(
                    extra=[(0, "只有星期日办证才能免缴，其他日子无例外。"), (1, "办证那天是星期二。")],
                    expected="R",
                    check_purpose="exception",
                ),
                "coexist": dict(
                    extra=[(0, "附页规定星期日办证免收该费用。"), (1, "我是星期日办的。")],
                    expected="N",
                    check_purpose="exception",
                ),
                "gap": dict(
                    extra=[(0, "附页规定星期日可以免缴。"), (1, "我记不清那天是星期几。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="exception",
                    check_purpose="exception",
                ),
            },
            policy=0,
        ),
        ctx(
            "P02",
            "policy",
            "2023年青溪镇果农装电表被收了八十元。",
            "电表押金每户最高收六十元。",
            {
                "diff": dict(
                    extra=[
                        (1, "上文八十元均为该户一只电表的押金。"),
                        (1, "青溪镇所有果农自2022年起按本条办理。"),
                    ],
                    expected="R",
                    check_purpose="measure",
                ),
                "coexist": dict(
                    extra=[
                        (1, "上文八十元均为该户一只电表的押金。"),
                        (1, "青溪镇自2024年起施行本条，不追溯。"),
                    ],
                    expected="N",
                    check_purpose="date",
                ),
                "gap": dict(
                    extra=[
                        (1, "上文八十元含电表押金和材料费。"),
                        (1, "青溪镇所有果农自2022年起按本条办理。"),
                    ],
                    expected="U",
                    gap_side="L",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
            policy=1,
        ),
        ctx(
            "P03",
            "policy",
            "《云山办法》本镇集市摊位一律必须交押金。",
            "我在云山摆摊，没有交押金。",
            {
                "diff": dict(
                    extra=[(0, "固定和流动摊位都在适用范围内，均无例外。"), (1, "我当时是流动摊贩。")],
                    expected="R",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "该条仅适用固定摊位，流动摊位不属此范围。"), (1, "我当时是流动摊贩。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "本条仅对附件列明的类别适用，附件缺页。"), (1, "我有流动摊位证。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
            policy=0,
        ),
        ctx(
            "P04",
            "policy",
            "我在白莲站领借书证时并未签字。",
            "《白莲规程》借书证领取时须签字。",
            {
                "diff": dict(
                    extra=[(1, "本条2021年起施行，一直有效，不设例外。"), (0, "领证是在2023年。")],
                    expected="R",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(1, "本条2021年起施行，之前不追溯。"), (0, "我在2019年就领了。")],
                    expected="N",
                    check_purpose="date",
                ),
                "gap": dict(
                    extra=[(1, "本条2021年起施行，之前不追溯。"), (0, "档上只记了月份，年份不详。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="date",
                    check_purpose="date",
                ),
            },
            policy=1,
        ),
        ctx(
            "P05",
            "policy",
            "《东溪规程》所有进场人员须现场登记。",
            "进东溪场站时我没登记。",
            {
                "diff": dict(
                    extra=[(0, "全文只豁免持证的当班救生员，其他人都要登记。"), (1, "我那天休假，只是去接孩子。")],
                    expected="R",
                    check_purpose="exception",
                ),
                "coexist": dict(
                    extra=[(0, "仅当班医护执行救援任务可免登记。"), (1, "当时我是值班医护，进场是为抢救乘客。")],
                    expected="N",
                    check_purpose="exception",
                ),
                "gap": dict(
                    extra=[(0, "仅当班医护执行救援任务可免登记。"), (1, "我带着医院的工作证进场。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="exception",
                    check_purpose="exception",
                ),
            },
            policy=0,
        ),
        ctx(
            "P06",
            "policy",
            "我开的车在红梅车场没有登记。",
            "《红梅规定》要求外来车辆入场登记。",
            {
                "diff": dict(
                    extra=[(1, "本条2022年起施行，外来车辆无例外均须登记。"), (0, "2023年我开外地牌照车入场没登记。")],
                    expected="R",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(1, "车辆归属按行驶证登记地区认定。"), (0, "我本人是外地人，车的行驶证登记在本地。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(1, "车辆归属按行驶证登记地区认定。"), (0, "我本人是外地人，开的车是朋友借给我的。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="scope",
                    check_purpose="scope",
                ),
            },
            policy=1,
        ),
        ctx(
            "P07",
            "policy",
            "《海湾细则》临时码头按月结算。",
            "北山县的这座码头没有按月结算。",
            {
                "diff": dict(
                    extra=[(0, "本条2020年起对北山县码头生效，无例外必须按月结算。"), (1, "2022年北山县码头未按月结算。")],
                    expected="R",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(0, "办法效力只及南湾县境内，特许情形另见附录，附录遗失。"), (1, "我这处完全在北山境内，两个县没有重叠。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(0, "文件标注为征求意见稿，未见正式发布版本。"), (1, "我2021年在北山县经营码头。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="date",
                    check_purpose="date",
                ),
            },
            policy=0,
        ),
        ctx(
            "P08",
            "policy",
            "2024年三月我在青石渡口付了八元，是两个普通旅客同船。",
            "《青石渡规》普通旅客每次至多收四元。",
            {
                "diff": dict(
                    extra=[(1, "青石渡规自2023年起执行，无例外。"), (0, "我一人付了八元船票。")],
                    expected="R",
                    check_purpose="measure",
                    note="Wait: main says 两个普通旅客同船; keep main neutral!",
                ),
                "coexist": dict(
                    extra=[(1, "青石渡规自2023年起执行。"), (0, "八元是两张船票合计，每人四元。")],
                    expected="N",
                    check_purpose="measure",
                ),
                "gap": dict(
                    extra=[(1, "青石渡规自2023年起执行。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="measure",
                    check_purpose="measure",
                ),
            },
            policy=1,
        ),
        ctx(
            "P09",
            "policy",
            "《松岭公告》非节假日窗口必须开到十七点。",
            "2023年4月一个周四十六点窗口就关门了。",
            {
                "diff": dict(
                    extra=[(0, "松岭公告自2022年起施行。"), (1, "那个周四是普通工作日，不是节假日。")],
                    expected="R",
                    check_purpose="date",
                ),
                "coexist": dict(
                    extra=[(0, "松岭公告自2024年起施行，不追溯。"), (1, "那个周四是普通工作日。")],
                    expected="N",
                    check_purpose="date",
                ),
                "gap": dict(
                    extra=[(0, "松岭公告无生效日期记载。"), (1, "那个周四是普通工作日，不是节假日。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="date",
                    check_purpose="date",
                ),
            },
            policy=0,
        ),
        ctx(
            "P10",
            "policy",
            "2024年6月翠竹站普通乘客补卡交了十元工本费。",
            "《翠竹规程》补卡业务不得收取工本费。",
            {
                "diff": dict(
                    extra=[(1, "全章2024年1月起执行，未设例外。"), (1, "覆盖翠竹站所有普通乘客。")],
                    expected="R",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(1, "全章2025年1月起执行，不追溯。"), (1, "覆盖翠竹站所有普通乘客。")],
                    expected="N",
                    check_purpose="date",
                ),
                "gap": dict(
                    extra=[(1, "原件缺少载明施行日期的封面，不能确定当时是否已实施。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="date",
                    check_purpose="date",
                ),
            },
            policy=1,
        ),
        ctx(
            "P11",
            "policy",
            "《长河细则》常规渡次不得收行李附加费，另有例外条款。",
            "长河渡口我的行李被多收了三元。",
            {
                "diff": dict(
                    extra=[(0, "例外条款只允许夜间救援渡次收费。"), (1, "这趟是白天的常规渡次，不是救援。")],
                    expected="R",
                    check_purpose="exception",
                ),
                "coexist": dict(
                    extra=[(0, "本细则自2025年起施行，不追溯。"), (1, "那次坐船是在2022年春天买的票。")],
                    expected="N",
                    check_purpose="date",
                ),
                "gap": dict(
                    extra=[(1, "这趟是白天的常规渡次，不是救援。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="exception",
                    check_purpose="exception",
                ),
            },
            policy=0,
        ),
        ctx(
            "P12",
            "policy",
            "我在南关镇入社，当时没现场登记。",
            "《南关办法》办理入社时必须现场登记。",
            {
                "diff": dict(
                    extra=[(1, "本条2020年起生效，涵盖所有本镇新成员，无例外。"), (0, "我2022年加入本镇社，后来才补登。")],
                    expected="R",
                    check_purpose="scope",
                ),
                "coexist": dict(
                    extra=[(1, "该条只对本镇新入社成员生效，实施起点附件缺页。"), (0, "我是外镇的访客，不属本镇。")],
                    expected="N",
                    check_purpose="scope",
                ),
                "gap": dict(
                    extra=[(1, "免登记资格见附表，附表遗失。"), (0, "我是本镇志愿者。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="exception",
                    check_purpose="exception",
                ),
            },
            policy=1,
        ),
    ]
    # Clean up P08 diff so main says neutral "付了八元" and R/L supplements distinguish single vs 2-person!
    f4[7] = ctx(
        "P08",
        "policy",
        "2024年三月我在青石渡口付了八元船票。",
        "《青石渡规》普通旅客每次至多收四元。",
        {
            "diff": dict(
                extra=[(1, "青石渡规自2023年起执行，无例外。"), (0, "这八元全是我一个人的船票，没有其他项目。")],
                expected="R",
                check_purpose="measure",
            ),
            "coexist": dict(
                extra=[(1, "青石渡规自2023年起执行。"), (0, "八元是两张船票合计，每人四元。")],
                expected="N",
                check_purpose="measure",
            ),
            "gap": dict(
                extra=[(1, "青石渡规自2023年起执行。"), (0, "那天是两个旅客同船一起付的八元。")],
                expected="U",
                gap_side="L",
                gap_purpose="measure",
                check_purpose="measure",
            ),
        },
        policy=1,
    )
    for group in f4:
        cases.extend(group)

    # =========================================================================
    # F5: 事件阶段与首次范围 (stage) — 12 fresh contexts x 3 variants = 36 versions
    # =========================================================================
    f5 = [
        ctx(
            "S01",
            "stage",
            "青龙线第一次开通是在2014年。",
            "青龙线首次公开售票载客是在2016年。",
            {
                "diff": dict(
                    extra=[(0, "这里的开通专指首次公开售票载客。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "开通是指内部空车联调，没有接待任何乘客。")],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "提问者问指内测还是载客，受访者没有回答。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="question",
                    check_purpose="stage",
                ),
            },
        ),
        ctx(
            "S02",
            "stage",
            "红星社首笔补贴是2019年到的。",
            "红星社这笔补贴2021年才到。",
            {
                "diff": dict(
                    extra=[(0, "我说的是钱进了农户账户。"), (1, "是说同一笔补贴实际到账，收款人也是同一户。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "我是说县财政已经拨付。"), (1, "我是说村民个人存折进账。")],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "我没讲清到底是哪一步。"), (1, "我说的到是个人账户到账。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="stage",
                    check_purpose="stage",
                ),
            },
        ),
        ctx(
            "S03",
            "stage",
            "北川厂新仓首次启用在2016年。",
            "北川厂新仓第一次接外商订单在2018年。",
            {
                "diff": dict(
                    extra=[(0, "我记的是新仓首次接到境外客商订单。"), (1, "我说的是首次接单，不是挂牌。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "新仓当年只用假包裹跑流程，还不接外单。"), (1, "我说的是首次接单，不是挂牌。")],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "新仓那年墙面刚刷绿漆，门口放了鞭炮。"), (1, "我说的是首次接单，不是挂牌。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="stage",
                    check_purpose="stage",
                ),
            },
        ),
        ctx(
            "S04",
            "stage",
            "银湖渡首笔渡费2015年收到。",
            "银湖渡首笔渡费2017年收到。",
            {
                "diff": dict(
                    extra=[(0, "我说的是首笔钱进村集体账户。"), (1, "我说的也是村账头次入账，不是分给船工。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "收是指联社收到钱。"), (1, "我说的收是船工本人分到手。")],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "收是指联社收到钱。"), (1, "我当时只是帮村里抄账的小组长。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="stage",
                    check_purpose="stage",
                ),
            },
        ),
        ctx(
            "S05",
            "stage",
            "石溪桥的手续是2017年办下来的。",
            "石溪桥同一笔手续2018年办下来的。",
            {
                "diff": dict(
                    extra=[(0, "我指的是最后盖章批准。"), (1, "我说的也是正式批准。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "我说的是材料交齐以后正式受理。"), (1, "我说的是最终批复。")],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "我说的是正式受理。"), (1, "不清楚办下来在这里指递交还是批准。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="stage",
                    check_purpose="stage",
                ),
            },
        ),
        ctx(
            "S06",
            "stage",
            "清风厂联检的第一次验收是2010年。",
            "清风厂联检的第一次验收是2012年。",
            {
                "diff": dict(
                    extra=[(0, "说的是同一轮，都是总厂的整体验收。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "只说第一期厂房的验收。"), (1, "我指第二期厂房，两期是各办各的。")],
                    expected="N",
                    check_purpose="event",
                ),
                "gap": dict(
                    extra=[(0, "只说第一期厂房。"), (1, "分期还是整体没有说，也不知道是哪期。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="event",
                    check_purpose="event",
                ),
            },
        ),
        ctx(
            "S07",
            "stage",
            "翠微码头第一次开是在2013年。",
            "翠微码头首次向散客公开售票是2015年。",
            {
                "diff": dict(
                    extra=[(0, "我说的开就是第一次开门卖票。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "翠微码头说的开，是试放空船的那一日，游客不许上船。")],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "当地有人按试船算，也有人按售票算，两个受访者都没解释采用哪种标准。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="stage",
                    check_purpose="stage",
                ),
            },
        ),
        ctx(
            "S08",
            "stage",
            "新园首列车是2021年三月开出去的。",
            "新园到2021年十月才开出第一列。",
            {
                "diff": dict(
                    extra=[(0, "前一人谈首次载客，后一人谈首次载客。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "前一人谈空载调试，后一人谈首次载客。")],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "有人问过开出去是试车还是载客，受访者没有作答。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="question",
                    check_purpose="stage",
                ),
            },
        ),
        ctx(
            "S09",
            "stage",
            "福安苑的首批住户2012年就搬进去了。",
            "福安苑头一批搬家是在2014年。",
            {
                "diff": dict(
                    extra=[(0, "搬进去说的是家具进屋入住。"), (1, "头批搬家也是指家具进屋入住。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "在苑里讲搬进去，按拿钥匙交房记。"), (1, "头批搬家说的是家具进屋、人第一次过夜。")],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "拿钥匙和入住隔着两年，我记不清左边按哪个算。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="stage",
                    check_purpose="stage",
                ),
            },
        ),
        ctx(
            "S10",
            "stage",
            "玉带桥首次通行是2011年。",
            "玉带桥头一回开通是2014年。",
            {
                "diff": dict(
                    extra=[(0, "指向大众收费开放。"), (1, "我说的是正式对客车开放通行。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[(0, "当年只让施工车试车通行。"), (1, "我说的是正式对客车开放通行。")],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "指向大众收费开放。"), (1, "没记下这里的开通到底是工人试行还是正式对外。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="stage",
                    check_purpose="stage",
                ),
            },
        ),
        ctx(
            "S11",
            "stage",
            "南溪剧场去年首次正式营业。",
            "南溪剧场去年首次正式营业。",
            {
                "diff": dict(
                    dates=["2024-03-01", "2023-03-01"],
                    extra=[(0, "我说的是公开售票对外营业。"), (1, "我说的也是公开售票对外营业。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    dates=["2024-03-01", "2024-06-01"],
                    extra=[(0, "我说的是公开售票对外营业。"), (1, "我说的也是公开售票对外营业。")],
                    expected="N",
                    check_purpose="date",
                ),
                "gap": dict(
                    dates=["", ""],
                    extra=[(0, "我说的是公开售票对外营业。"), (1, "我说的也是公开售票对外营业。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="date",
                    check_purpose="date",
                ),
            },
        ),
        ctx(
            "S12",
            "stage",
            "东岭水站第一次启用是2014年。",
            "西片说东岭水站第一次正式送水是2017年。",
            {
                "diff": dict(
                    extra=[(0, "东岭水站有东西两套机组，我谈的是西片正式送水。")],
                    expected="T",
                    check_purpose="stage",
                ),
                "coexist": dict(
                    extra=[
                        (0, "东岭水站有东西两套机组，我谈的是西片。"),
                        (0, "这里的启用指第一次空载试车，试车不送水。"),
                    ],
                    expected="N",
                    check_purpose="stage",
                ),
                "gap": dict(
                    extra=[(0, "东岭水站有东西两套机组，我谈的是西片。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="stage",
                    check_purpose="stage",
                ),
            },
        ),
    ]
    for group in f5:
        cases.extend(group)

    # =========================================================================
    # F6: 同名、异地、转岗与任次 (identity) — 12 fresh contexts x 3 variants = 36 versions
    # =========================================================================
    f6 = [
        ctx(
            "I01",
            "identity",
            "南山厂沈涛生平第一次转正是2010年。",
            "北水厂沈涛生平第一次转正是2013年。",
            {
                "diff": dict(
                    extra=[(1, "履历核过了，两边指同一个人，都是说他平生头回转正。")],
                    expected="T",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(0, "两家厂档案里有两位同名的沈涛，各是各的人。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "厂里各自建档，只登记了名字。"), (1, "我说不准是不是那边那位。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I02",
            "identity",
            "青松仓的许朗2018年在岗。",
            "2018年许朗不在青松仓工作。",
            {
                "diff": dict(
                    extra=[(0, "人事册标的都是终身工号B19。"), (1, "全区工号统一终身有效，这位也是工号B19。")],
                    expected="C",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(0, "人事册标的终身工号B19。"), (1, "全区统一工号，一人终身只占一号，这位是工号B27。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "旧册上是工号B19。"), (1, "新册也是工号B19，但号码每年重新编，跨年无法认人。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I03",
            "identity",
            "韩宁2015年在柏林镇第一次当站长。",
            "韩宁2018年在杏花镇第一次当站长。",
            {
                "diff": dict(
                    extra=[(0, "两个镇是更名前后同一机构，两边都指同一次任命。"), (1, "人事表确认两边是同一个人。")],
                    expected="T",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(1, "同一位韩宁从柏林调到杏花，各说首次到本镇任职。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "人事表确认同一个人。"), (1, "两份记录未注明这是不是同一份任命，也不知道第一次按哪一镇算。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I04",
            "identity",
            "陆瑶在石潭村当过会计。",
            "陆瑶从没在柳塘村当过会计。",
            {
                "diff": dict(
                    extra=[(0, "石潭是柳塘改名前的名字，两个村名指同一地。"), (1, "两段都说同一位陆瑶，谈的任期也相同。")],
                    expected="C",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(0, "这是两个独立的村，各自任命会计。"), (1, "两段都只谈本村，没核对是否同名。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "两处村名是同一村更名前后。"), (1, "不确定是不是同一位陆瑶。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I05",
            "identity",
            "罗衡2013年头一回当青桥店的店长。",
            "罗衡2016年头一回当白沙店的店长。",
            {
                "diff": dict(
                    extra=[(0, "集团人员记录确认两边是罗衡本人。"), (1, "白沙是青桥换牌后的店名，任期和公文都只有一份。")],
                    expected="T",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(0, "集团人员记录确认两边是罗衡本人。"), (1, "罗衡先在青桥，2016年调往白沙任新职，各说本次到任。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "集团人员记录确认两边是罗衡本人。"), (1, "旧店牌在仓库里，两块店牌的印章都是集团的。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I06",
            "identity",
            "河湾仓宋岚在2017年参加了第一次演练。",
            "河湾仓宋岚2017年头一次演练时没参加。",
            {
                "diff": dict(
                    extra=[(0, "两处都指同一位宋岚。"), (1, "本人已核实，前后都指同一位宋岚。")],
                    expected="C",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(0, "仓库分两班，我说的是早班宋岚。"), (1, "我说的是晚班宋岚，跟早班那位是双胞胎兄弟。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "仓库分两班，我说的是早班宋岚。"), (1, "我说的宋岚平时也在仓库打球。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I07",
            "identity",
            "梁静在2016年的石亭大会投了票。",
            "那次石亭大会梁静一票也没投。",
            {
                "diff": dict(
                    extra=[(1, "名单和本人都确认过，前后都指坐在第三排的同一个人。")],
                    expected="C",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(0, "会场两个人都叫梁静，左边那位和右边说的不是同一人。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(1, "有人问过“不是同一个人吗？”当时没人能确认。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="question",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I08",
            "identity",
            "茶坊发起人程宇出生于1950年。",
            "程宇生于1954年。",
            {
                "diff": dict(
                    extra=[(1, "我说的程宇就是茶坊唯一的发起人，后来去市里上班。")],
                    expected="T",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(1, "旧茶坊程宇和新茶坊程宇是父子，碰巧同名。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(1, "镇上有两位同名的程宇。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I09",
            "identity",
            "梅林镇的范清2014年首次就任主任。",
            "松坡镇的范清2016年首次就任主任。",
            {
                "diff": dict(
                    extra=[(0, "两个镇是更名前后同一机构，档案确认是同一人。"), (1, "说的都是那次唯一的任命。")],
                    expected="T",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(0, "两镇为不同辖区，档案确认是同一人。"), (1, "松坡镇接收调令，第一回说的是本镇这次任职。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "两镇为不同辖区，档案确认是同一人，左边只说在梅林的首次。"), (1, "我说她第一次当主任，按我们登记表上的表述。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I10",
            "identity",
            "田川生平初次参展是2015年。",
            "田川头回参展是在2018年。",
            {
                "diff": dict(
                    extra=[(0, "两次采访说的都是从西山石料厂来的田川，厂里有两人同名。"), (1, "同一张终身证号对应两次访谈，两份档案同一人。")],
                    expected="T",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(1, "前后是两位同名展商，不是同一个人。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "西山石料厂那两人同名，都是外地来的。"), (1, "我说的田川是厂里唯一的仓管员。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I11",
            "identity",
            "严明在海风处2010年平生第一次入职。",
            "严明2012年生平头一回参加工作。",
            {
                "diff": dict(
                    extra=[(0, "我的口误是把这人当成两位了，查过履历是同一位严明。")],
                    expected="T",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(0, "两边说的人是堂兄弟，名字恰好都叫严明。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "旧人事表登记在海风处的终身号88。"), (1, "工号也是88，但出自独立发号的云港处，两个单位不通用。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="identity",
                    check_purpose="identity",
                ),
            },
        ),
        ctx(
            "I12",
            "identity",
            "东河站唐亮2012年当上站长。",
            "东河站唐亮2016年当上站长。",
            {
                "diff": dict(
                    extra=[(0, "站牌没换，人事表明确是同一人，说的也是同一次任命。")],
                    expected="T",
                    check_purpose="identity",
                ),
                "coexist": dict(
                    extra=[(1, "前后是两位同名站长，任期没有重叠。")],
                    expected="N",
                    check_purpose="identity",
                ),
                "gap": dict(
                    extra=[(0, "是同一个人。"), (1, "不是同一人。")],
                    expected="U",
                    gap_side="B",
                    gap_purpose="identity",
                    check_purpose="identity",
                    note="Mutually incompatible identity statements -> conflict U",
                ),
            },
        ),
    ]
    for group in f6:
        cases.extend(group)

    # =========================================================================
    # F7: 间接保管与原件控制 (custody) — 12 fresh contexts x 3 variants = 36 versions
    # (6 policy=L, 6 policy=R)
    # =========================================================================
    f7 = [
        ctx(
            "D01",
            "custody",
            "《松溪看护办法》禁止窗口保管证件原件过夜。",
            "我在松溪点把证件留在了铁柜里。",
            {
                "diff": dict(
                    extra=[(1, "那份证件原件放了两晚，钥匙只在经办人手里。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(0, "只许留存复印件。"), (1, "铁柜留的是复印件，原件当场退给我。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[(1, "铁柜就在窗口旁边。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="custody",
                    check_purpose="custody",
                ),
            },
            policy=0,
        ),
        ctx(
            "D02",
            "custody",
            "红桥点当时把我那张房契搁到了资料柜。",
            "《红桥细则》禁止登记员扣留房契原件。",
            {
                "diff": dict(
                    extra=[(0, "资料柜由登记员保管钥匙，领卡人不能自行取回。"), (0, "那张房契是原件，交的不是打印副本。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(1, "个人寄存柜除外。"), (0, "我是放在个人寄存柜里，钥匙在我自己手里随时取回。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[(0, "那张房契是原件。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="custody",
                    check_purpose="custody",
                ),
            },
            policy=1,
        ),
        ctx(
            "D03",
            "custody",
            "《清江规定》禁止寄放身份证原件。",
            "清江检查那天我把证件放在值班桌上过了一夜。",
            {
                "diff": dict(
                    extra=[(1, "那是身份证原件，被工作人员锁在抽屉里过夜。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(1, "那天在值班桌上搁的全是复印件，原件跟我回家了。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[(1, "留着的到底是原件还是复印件，没记录。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="custody",
                    check_purpose="custody",
                ),
            },
            policy=0,
        ),
        ctx(
            "D04",
            "custody",
            "2023年6月溪口村商户的执照被留在窗口一周。",
            "《溪口办法》严禁保管执照原件。",
            {
                "diff": dict(
                    extra=[(1, "2023年全年溪口村一律适用，执照只发原件。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(1, "2024年起施行本办法，不追溯。")],
                    expected="N",
                    check_purpose="date",
                ),
                "gap": dict(
                    extra=[(1, "2023年全年溪口村一律适用，允许经同意代管。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="exception",
                    check_purpose="custody",
                ),
            },
            policy=1,
        ),
        ctx(
            "D05",
            "custody",
            "《白石办法》办完须当日交还存折原件，不得留存过夜。",
            "我的存折在白石窗口放了一阵。",
            {
                "diff": dict(
                    extra=[(1, "存折原件由办事员锁在柜里留了三天。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(0, "复印件可留存。"), (1, "留的是复印件，存折原件当场交还给我了。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[(1, "存折原件交给窗口办事员收走。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="custody",
                    check_purpose="custody",
                ),
            },
            policy=0,
        ),
        ctx(
            "D06",
            "custody",
            "我的地契留在西关办事点柜里。",
            "《西关规程》不得扣留地契正本过夜。",
            {
                "diff": dict(
                    extra=[(0, "地契正本被窗口工作人员扣着留到第二天，必须请工作人员开锁。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(1, "自助寄存柜除外。"), (0, "我放的是自助寄存柜，钥匙在我身上随时自己取回。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[(0, "放柜里具体过了几天我不记得了。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="custody",
                    check_purpose="custody",
                ),
            },
            policy=1,
        ),
        ctx(
            "D07",
            "custody",
            "《南港通告》不得代收合同原件超过当日。",
            "南港窗口把我的合同留了下来。",
            {
                "diff": dict(
                    extra=[(1, "合同原件由经办人保管到下周才还，钥匙在经办人手里。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(0, "不含复印件。"), (1, "窗口只留复印件，合同原件已退给我。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[(0, "本通告允许经委托暂存。"), (1, "合同原件由经办人保管到下周才还。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="exception",
                    check_purpose="custody",
                ),
            },
            policy=0,
        ),
        ctx(
            "D08",
            "custody",
            "我在北站窗口办完手续后把护照搁在柜里。",
            "《北站细则》严禁窗口留置护照原件过夜。",
            {
                "diff": dict(
                    extra=[(0, "护照原件被办事员收走锁在铁柜两晚，拒绝归还。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(1, "排除个人自助寄存。"), (0, "我是存在个人寄存柜，自己拿钥匙随时取回。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[(0, "我不确定留在柜里的是原件还是复印件。")],
                    expected="U",
                    gap_side="L",
                    gap_purpose="custody",
                    check_purpose="custody",
                ),
            },
            policy=1,
        ),
        ctx(
            "D09",
            "custody",
            "《青山规程》窗口可以暂存相关证明材料。",
            "我的证明原件在青山窗口留了一周，钥匙在办事员手里。",
            {
                "diff": dict(
                    extra=[(0, "正式细则严禁窗口保管证明原件过夜。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(0, "正式细则只许留存复印件，原件不得保管。"), (1, "留的是复印件，证明原件已还给我。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[],
                    expected="U",
                    gap_side="L",
                    gap_purpose="scope",
                    check_purpose="custody",
                ),
            },
            policy=0,
        ),
        ctx(
            "D10",
            "custody",
            "我的农机证正本在东坪窗口存了五天。",
            "《东坪办法》不准工作人员扣留证件正本。",
            {
                "diff": dict(
                    extra=[(0, "工作人员拿钥匙把农机证正本锁在柜里五天。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(1, "仅留复印件。"), (0, "其实留的是复印件，正本原件当场交还给我了。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[(1, "具体例外见附页，附页缺页。"), (0, "工作人员拿钥匙把农机证正本锁在柜里五天。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="exception",
                    check_purpose="custody",
                ),
            },
            policy=1,
        ),
        ctx(
            "D11",
            "custody",
            "《明月通告》严禁办证点留存原证过夜。",
            "我在明月点把原证放了一夜。",
            {
                "diff": dict(
                    extra=[(1, "原证被经办人扣留锁在抽屉里过夜，必须请经办人开锁。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(0, "个人寄存柜除外。"), (1, "原证放在自助寄存柜，钥匙在我自己手里随时取回。")],
                    expected="N",
                    check_purpose="custody",
                ),
                "gap": dict(
                    extra=[(1, "原证放在大厅桌上，谁能拿说不清。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="custody",
                    check_purpose="custody",
                ),
            },
            policy=0,
        ),
        ctx(
            "D12",
            "custody",
            "2022年林溪站把我那份原契扣在窗口。",
            "《林溪细则》不得扣留原契。",
            {
                "diff": dict(
                    extra=[(1, "林溪细则自2021年起施行，无例外。"), (0, "办事员扣留原契三天，只经办人有钥匙。")],
                    expected="R",
                    check_purpose="custody",
                ),
                "coexist": dict(
                    extra=[(1, "林溪细则自2023年起施行，不追溯。"), (0, "办事员扣留原契三天，只经办人有钥匙。")],
                    expected="N",
                    check_purpose="date",
                ),
                "gap": dict(
                    extra=[(1, "林溪细则草案，尚未实施。"), (0, "办事员扣留原契三天，只经办人有钥匙。")],
                    expected="U",
                    gap_side="R",
                    gap_purpose="date",
                    check_purpose="custody",
                ),
            },
            policy=1,
        ),
    ]
    for group in f7:
        cases.extend(group)
    assert len(cases) == 84 * 3 == 252
    return cases


def main():
    here = Path(__file__).parent
    cases = build()
    payload = json.dumps(cases, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    cases_path = here / "cases.json"
    cases_path.write_text(payload, encoding="utf-8")
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    manifest = {
        "suite": "blind_v2",
        "locked_code_commit": "f2bb465",
        "contexts": 84,
        "versions": len(cases),
        "families": sorted({c["family"] for c in cases}),
        "cases_sha256": digest,
    }
    (here / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print("FROZEN", manifest)


if __name__ == "__main__":
    main()
