"""Paired evidence vs. question-only paragraphs. Offline, no user workspace."""

from __future__ import annotations

import json
import tempfile
from contextlib import closing
from pathlib import Path
from time import perf_counter

from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from tests.test_rag_pipeline import _write_test_config

# Fixed before running the candidate. The answer may explicitly contradict
# the question. No titles, answer keywords or document filters in the query.
TRIALS = [
    (
        "夜航码头实际哪天恢复售票？",
        "夜航码头于八月十六日恢复售票。",
        "码头公告最初预计八月初开售，遇大雾延期。",
    ),
    ("谁支付了供暖站的改造费？", "供暖站的改造费由物业和业委会各承担一半。", "清单中房东只支付了清洁费。"),
    (
        "合作社是否同意交出库房钥匙？",
        "合作社拒绝交出库房钥匙，另请人值班。",
        "交接记录的移交对象只有车辆，没有库房钥匙。",
    ),
    ("村民凭什么证明早市摊位已经转让？", "两名村民出示已签字的摊位转让协议。", "早市管理处未收到过户申请。"),
    ("移栽补贴是否覆盖全部果农？", "今年移栽补贴仅面向参保果农。", "未参保的果农没有获得移栽补贴。"),
    ("哪些组没有接入新水管？", "南片两组没有接入新水管。", "水管完工验收单只包括北片。"),
    (
        "老街商铺为什么提前关门？",
        "街道施工封路后，老街商铺客流锐减，提前关门。",
        "店主说并非全部因为修路，店员短缺也有影响。",
    ),
    ("原来的巡查车由谁接管？", "交车单显示巡查车由镇消防队接管。", "镇治安队只借用过车，没有接管。"),
    ("农户怎样获知收购价格发生变化？", "农户从村口电子屏获知收购价格变动。", "收购站没有向农户逐一发短信。"),
    ("旧厂房今年有没有拆除？", "旧厂房今年没有拆除。", "档案中的拆除照片是上一年拍的，地点不同。"),
    ("免费班车停开的原因是什么？", "司机短缺导致免费班车停开。", "票款不足的传言未经核实，班车从未售票。"),
    ("奖学金是按月发放的吗？", "奖学金按学期转账发放。", "学生并未每个月收到奖学金。"),
]
PROMPTS = (
    "访谈提纲\n问题：{q}",
    "调查问卷　{q}（待填写）",
    "研究问题：{q}\n尚待访谈。",
    "{q} 这是待核问题，尚未作答。",
)
CONTROLS = [
    ("这份访谈提纲问了哪些问题？", "访谈提纲\n这份访谈提纲问了哪些问题？"),
    ("展馆开放了吗？", "展馆开放了吗？\n答：没有，周四才开。"),
    ("停工告示如何解释迟到？", "停工告示如何解释迟到？\n答复至今未收到。"),
    ("这个问题有人回答了吗？", "受访者：这个问题有人回答了吗？没人答过。"),
    ("人事安排何时确定？", "人事安排何时确定？受访者拒绝回答。"),
    ("问卷中对村民有什么提问？", "问卷中对村民有什么提问？\n（开放题）"),
]


def run(root, trials=TRIALS, prompts=PROMPTS, controls=CONTROLS):
    cfg = load_config(_write_test_config(root, Path("knowledge_base/.cache").resolve()))
    with closing(DualKnowledgeEngine(cfg)) as engine:
        docs = cfg.theory_dir
        for n, (question, answer, other) in enumerate(trials):
            for kind, text in enumerate((prompts[n % len(prompts)].format(q=question), answer, other)):
                (docs / f"R{n:02}-{kind}.txt").write_text(text, "utf8")
        for n, (question, text) in enumerate(controls):
            (docs / f"C{n:02}.txt").write_text(text, "utf8")
        assert not engine.sync_theory().errors
        for mode, rerank in (("keyword", False), ("hybrid", True)):
            scores = []
            for n, (q, *_) in enumerate([*trials, *controls]):
                start = perf_counter()
                hits = engine.search_theory(q, mode=mode, top_k=20, rerank=rerank)
                paths = [h.relative_path for h in hits]

                def rank(name):
                    return 1 + paths.index(name) if name in paths else None

                scores.append(
                    dict(
                        ms=round((perf_counter() - start) * 1000, 2),
                        ranks=[rank(f"R{n:02}-{k}.txt") for k in range(3)]
                        if n < len(trials)
                        else [rank(f"C{n - len(trials):02}.txt")],
                    )
                )
            a, b = scores[: len(trials)], scores[len(trials) :]
            print(
                json.dumps(
                    dict(
                        mode=mode,
                        trials=len(a),
                        controls=len(b),
                        evidence_first=sum(1 in r["ranks"][1:] for r in a),
                        question_first=sum(r["ranks"][0] == 1 for r in a),
                        evidence_at20=sum(bool(pos) for r in a for pos in r["ranks"][1:]),
                        controls_first=sum(r["ranks"] == [1] for r in b),
                        results=scores,
                    )
                ),
                flush=True,
            )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
