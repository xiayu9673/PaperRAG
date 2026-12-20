"""Prepare a synthetic study in a new, isolated demonstration library only."""

from docs.qualitative_v23.exploration.verify import fixture_maps, seed

TITLE = "代办以后，谁还需要跑一趟？"


def study(engine):
    project = "代办与补件（合成）"
    area = engine.config.primary_dir / project
    if area.exists():
        raise ValueError("示例已存在，请勿覆盖原来的试用资料。")
    write, codes, cases, items = seed(engine, project)
    fixture_maps(write, codes, items)
    for title, question in [
        ("四村办事负担", "比较村庄的干部代办或本人少跑或需要补件或家庭负担，画热力图"),
        ("代办与少跑", "列出同一案例中同时出现干部代办和本人少跑的摘录"),
        ("补件时间", "按时间线查看需要补件"),
        ("哪些编码同时出现", "干部代办、本人少跑、需要补件、家庭负担的编码共现图"),
    ]:
        p = write("explore/draft", question=question)
        v = write("explore/preview", plan={k: p[k] for k in ("unit", "view", "query")})
        write("explore/run", ticket=v["ticket"], save=title, confirmed=True)
    note = write(
        "note",
        title="第一次少跑和全程少跑有区别",
        body="甲村有人代送，补件时本人又跑了一趟。丙村连补件也由干部代送。回查两句原话，再判断两村的差异。",
        items=[items["甲1"], items["甲2"], items["丙1"]],
        cases=[cases["甲"], cases["丙"]],
    )
    contest = write(
        "process-save",
        kind="contest",
        title="谁承担了后续工作？",
        cases=list(cases.values()),
        alternatives=[
            {
                "title": "代办减少本人首次出行",
                "mechanism": "首次由他人转交",
                "decision": "暂予保留",
                "gap": "核对补件程序",
                "evidence": [
                    {"id": items["甲1"], "role": "支持"},
                    {"id": items["甲2"], "role": "限定"},
                ],
            },
            {
                "title": "办理成本转移给亲属",
                "prediction": "家庭中有人额外请假",
                "gap": "区分申请人和陪同者",
                "evidence": [
                    {"id": items["甲3"], "role": "支持"},
                    {"id": items["丙1"], "role": "限定"},
                ],
            },
        ],
    )
    argument = write(
        "argument/save",
        title=TITLE,
        confirmed=True,
        points=[
            {
                "text": "有人代办，申请人就不需要再跑",
                "decision": "存在反例",
                "why": "甲村补交照片时本人再次出行。",
                "refs": [
                    {"id": items["甲1"], "role": "支持", "reason": "首次由人代交"},
                    {"id": items["甲2"], "role": "直接反例", "reason": "补件仍有往返"},
                ],
            },
            {
                "text": "本人少跑能降低家庭总负担",
                "decision": "需补证",
                "gap": "补访家庭成员，核算误工与车费。",
                "refs": [
                    {"id": items["丁2"], "role": "可能反例", "reason": "代办者请假"}
                ],
            },
        ],
    )
    view = write(
        "results-preview",
        title=TITLE,
        settings={
            "matrix": True,
            "notes": [note["id"]],
            "process": [contest["id"]],
            "arguments": [argument["id"]],
            "quotes": True,
            "names": True,
        },
    )
    assert not view["report"]["skipped"]
    snapshot = write("snapshot-save", ticket=view["ticket"], confirmed=True)
    assert write("results-preview", snapshot_id=snapshot["id"])["comparison"]["same"]
