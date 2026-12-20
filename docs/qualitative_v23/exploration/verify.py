"""Synthetic parity checks. No assistant, user library or external data."""

import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from paper_rag.evidence_routes import Evidence
from paper_rag.qualitative.comparison import conditions
from paper_rag.review_core import ReviewCore
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

HERE = Path(__file__).resolve().parent
PANELS = [
    (
        "甲",
        "远",
        [
            ("材料交给村干部后，镇上的那一趟我就不用去了。", "代少"),
            ("窗口要补一张照片，我又去了一次。", "补"),
            ("家里人帮我递材料，还得请假。", "费"),
        ],
    ),
    (
        "乙",
        "近",
        [
            ("我亲自做了认证，村干部只帮忙递了表。", "代"),
            ("那天我在单位请假陪母亲去窗口。", "费"),
            ("第二回少跑了一趟，少跑的原因我说不好。", "少"),
        ],
    ),
    (
        "丙",
        "远",
        [
            ("两次补件是干部送到镇上的。", "代补"),
            ("家里雇车送资料，这次花了不少钱。", "费"),
            ("办这件事前后总共用了半天。", "负"),
        ],
    ),
    (
        "丁",
        "近",
        [
            ("村干部把表拿走以后，我就没再跑镇里。", "代少"),
            ("第一次少跑了，可我帮家里办事要请假。", "少费"),
            ("后来又通知我补件。", "补"),
        ],
    ),
]
LABELS = {
    "负": "办事负担",
    "代": "干部代办",
    "少": "本人少跑",
    "补": "需要补件",
    "费": "家庭负担",
}


def seed(engine, project):
    api = Evidence(engine, ReviewCore(engine))
    folder = engine.config.primary_dir / project
    folder.mkdir(exist_ok=True)
    opened = api.handle("open", {"project": project})
    scope = {k: opened[k] for k in ("project", "space_id", "generation")}

    def call(action, **kw):
        return api.handle(action, {**scope, **kw})

    def write(action, **kw):
        return call("qa/" + action, serial=call("qa/book")["serial"], **kw)

    codes = {}
    cases = {}
    items = {}
    for key, name in LABELS.items():
        codes[key] = write(
            "create",
            name=name,
            parent_id=codes["负"] if key in "补费" else None,
            state="active" if key != "费" else "draft",
        )["id"]
    for village, distance, rows in PANELS:
        name = village + "村 · 走访记录.txt"
        (folder / name).write_text("\n\n".join(x for x, labels in rows), "utf8")
        links = []
        for n, (text, labels) in enumerate(rows, 1):
            p = call(
                "prepare",
                kb="primary",
                source_project=project,
                rel_path=name,
                hint=text,
            )
            item = call(
                "items",
                ticket=p["ticket"],
                start=p["start"],
                stop=p["stop"],
                exact=text,
                coding={
                    "serial": call("qa/book")["serial"],
                    "codes": [{"id": codes[k], "rev": 1} for k in labels],
                },
            )["id"]
            items[village + str(n)] = item
            links.append({"id": item, "relation": "亲历"})
        cases[village] = write(
            "case",
            name=village + "村",
            kind="村庄",
            period="设点后",
            attributes=[{"name": "区位", "value": distance}],
            items=links,
        )["id"]
    write(
        "case",
        name="旁证",
        kind="对照组",
        items=[{"id": items["甲1"], "relation": "被提及"}],
    )
    for title, start, which in [
        ("首次村级递交", "2021", "甲1"),
        ("收到补件通知", "2022-02", "甲2"),
        ("第二次入户", "", "乙3"),
    ]:
        write(
            "process-save",
            kind="event",
            title=title,
            start=start,
            claims=[{"id": items[which]}],
        )
    return write, codes, cases, items


def fixture_maps(write, codes, items):
    def link(a, b, role, why, source, status="有依据", refrole="支持"):
        return {
            "left": "code:" + codes[a],
            "right": "code:" + codes[b],
            "relation": role,
            "why": why,
            "decision": status,
            "refs": [{"id": items[source], "role": refrole}],
        }

    write(
        "diagram/save",
        title="代办如何改变家庭出行？",
        kind="mechanism",
        confirmed=True,
        edges=[
            link(
                "代",
                "少",
                "促成",
                "甲村受访者将自己少跑一趟归因于村干部代送材料。",
                "甲1",
            ),
            link(
                "少",
                "费",
                "抑制",
                "申请人少跑后，家庭的时间支出也会减少吗？还要核实其他成员的误工。",
                "丁2",
                "待核假设",
                "可能反例",
            ),
            link(
                "补",
                "少",
                "抑制",
                "需要补件时，原先减少的往返可能重新出现。",
                "甲2",
                "待核假设",
                "限定",
            ),
        ],
    )
    write(
        "diagram/save",
        title="代办、补件与办事负担",
        kind="concept",
        confirmed=True,
        edges=[
            link("负", "费", "上下位", "家庭支出是办事负担的一个侧面。", "丙2"),
            link(
                "负",
                "补",
                "上下位",
                "补交材料可能占用时间。",
                "甲2",
                "待核假设",
                "待核",
            ),
            link(
                "代",
                "补",
                "相关",
                "同一句中谈到了代送与补件，仍需另查两者的关系。",
                "丙1",
                "待核假设",
                "待核",
            ),
        ],
    )


def run(engine):
    write, codes, cases, items = seed(engine, "Example")
    labels = {v: k for k, v in items.items()}
    result = []
    for q, whom, which, view, unit, criteria in json.loads(
        (HERE / "examples.json").read_text()
    ):
        if "intersect" in criteria:
            criteria["intersect"] = codes[criteria["intersect"]]
        if "also" in criteria:
            criteria["also"] = [codes[k] for k in criteria["also"]]
        manual = write(
            "matrix",
            cases=[cases[k] for k in whom],
            columns=[codes[k] for k in which],
            filters=criteria,
        )
        proposal = write("explore/draft", question=q)
        query = {k: proposal[k] for k in ("view", "unit", "query")}
        confirm = write("explore/preview", plan=query)
        measured = write("explore/run", ticket=confirm["ticket"], confirmed=True)[
            "result"
        ]

        def snapshot(m):
            return {
                (r["case_id"], cell["code_id"]): [
                    cell["counts"],
                    cell["empty"],
                    sorted(v["id"] for v in cell["evidence"]),
                    sorted(v["id"] for v in cell["witnesses"]),
                ]
                for r in m["rows"]
                for cell in r["cells"]
            }

        checks = {
            "view": query["view"] == view,
            "unit": query["unit"] == unit,
            "filters": measured["filters"] == conditions(criteria),
            "counts": manual["counts"] == measured["counts"],
            "cells": snapshot(measured) == snapshot(manual),
            "columns": set(measured["columns"]) == set(manual["columns"]),
        }
        result.append(
            {
                "question": q,
                "checks": checks,
                "actual": measured["counts"],
                "hits": sorted(
                    {
                        labels[x["id"]]
                        for r in measured["rows"]
                        for cell in r["cells"]
                        for x in cell["evidence"]
                    }
                ),
            }
        )
    return result


if __name__ == "__main__":
    with (
        TemporaryDirectory() as t,
        closing(make_engine(_write_test_config(Path(t)))) as engine,
    ):
        rows = run(engine)
        (HERE / "results.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2) + "\n", "utf8"
        )
        print(
            "queries",
            len(rows),
            "matched",
            sum(all(x["checks"].values()) for x in rows),
        )
        for r in rows:
            if not all(r["checks"].values()):
                print(r["question"], r["checks"])
