"""Fresh synthetic questions, unmarked prompts, negative evidence and mixed editions.

Use only the existing offline test cache. No user library, recorder or API.
"""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.model_cache import default_cache_status
from paper_rag.review_core import ReviewCore
from paper_rag.review_index import ReviewIndex
from tests.test_rag_pipeline import _write_test_config

ITEMS = [
    ("河砂许可何时发放？", "河砂许可是七月份办下来的。", "五月的河砂许可申请只是收件。"),
    ("修桥款由谁保管？", "修桥款在托管户，由会计保管。", "包工队没有保管修桥款。"),
    ("薄荷收购是否按等级定价？", "今年薄荷收购按三等定价。", "去年的薄荷收购没有分等。"),
    ("林区巡防有没有夜班？", "林区巡防冬季有夜班。", "夏季林区巡防没有夜班。"),
    ("食堂每天提供多少份午餐？", "食堂工作日每天准备六十份午餐。", "周六食堂只有三十份午餐。"),
    ("拦河闸是否全部更换？", "拦河闸主闸门已经更换。", "拦河闸的侧门仍未更换。"),
    ("养蚕补贴如何到账？", "养蚕补贴转至登记户的银行卡。", "有两户养蚕补贴仍未到账。"),
    ("渡船船票能否改签？", "渡船船票开航前可改签。", "开航后渡船船票不能改签。"),
    ("楼道照明为什么停用？", "楼道照明检修时暂时断电。", "楼道照明停用与欠费无关。"),
    ("水厂是否完成验收？", "水厂只有机房完成验收。", "水厂送水管线尚未验收。"),
    ("大棚租金由谁收取？", "大棚租金由合作社收取。", "两间私有大棚租金仍由农户自收。"),
    ("志愿课堂在哪天上课？", "志愿课堂在星期一上课。", "节日志愿课堂移到星期三上课。"),
]
CONTROLS = [
    ("试乘资格怎么分配？", "试乘资格怎么分配？\n答：以抽签结果为准。"),
    ("冷链运费由谁垫付？", "冷链运费由谁垫付？\n访员记录：受访者沉默十二秒。"),
    ("河湾组还收水费吗？", "河湾组还收水费吗？\n她拒绝回答，不能当作不收费。"),
    ("问卷中如何询问耕地租期？", "调查问卷　问卷中如何询问耕地租期？"),
    ("访谈提纲对养老院提了哪些问题？", "访谈提纲对养老院提了哪些问题？"),
    ("这个登记站还开放吗？", "这个登记站还开放吗？来人摇头，随即改口说只周二开放。"),
]


def run(root):
    os.environ["HF_HUB_OFFLINE"] = "1"
    cache = Path("knowledge_base/.cache").resolve()
    assert all(default_cache_status(cache).values())
    cfg = load_config(_write_test_config(root, cache))
    with closing(DualKnowledgeEngine(cfg)) as e:
        core = ReviewCore(e)
        folder = cfg.primary_dir / "Scale"
        folder.mkdir()
        for i, (q, yes, no) in enumerate(ITEMS):
            text = "访谈提纲　" + q if i % 2 == 0 else q
            for kind, value in enumerate((text, yes, no)):
                if kind == 1:
                    value = "说话人 1 00:00:01\n在浅岗。" + value
                (folder / f"{i}-{kind}.txt").write_text(value, "utf8")
        for i, (_, value) in enumerate(CONTROLS):
            (folder / f"c{i}.txt").write_text(value, "utf8")
        assert not e.sync_primary().errors
        for i in range(len(ITEMS)):
            args = dict(project="Scale", rel_path=f"{i}-1.txt")
            data = core.handle("open", args)
            args.update(version=data["version"])
            core.handle(
                "propose",
                dict(
                    **args,
                    segment_id=data["segments"][0]["id"],
                    type="entity",
                    target="corrected",
                    original="浅岗",
                    suggestion="前岗",
                    reason="合成核验",
                ),
            )
            item = core.handle("open", args)["proposals"][0]
            core.handle("decide", dict(**args, id=item["id"], status="approved"))
            core.handle("confirm", args)
        with closing(ReviewIndex(e, core)) as index:
            assert len(index.refresh("Scale")) == len(ITEMS)
            for route in ("keyword", "hybrid"):
                for edition in ("auto", "original"):
                    for preferred in (False, True):
                        e.config.retrieval = replace(e.config.retrieval, prefer_evidence=preferred)
                        rows = []
                        for i, (query, *_) in enumerate(ITEMS + CONTROLS):
                            hits = e.search_primary(
                                query,
                                project="Scale",
                                mode=route,
                                top_k=20,
                                rerank=route == "hybrid",
                                review_index=index if edition == "auto" else None,
                            )
                            listed = [h.relative_path for h in hits]
                            assert all(h.project == "Scale" for h in hits)
                            assert not ("浅岗" if edition == "auto" else "前岗") in "".join(
                                h.content for h in hits
                            )

                            def rank(name):
                                return listed.index(name) + 1 if name in listed else None

                            rows.append(
                                [rank(f"{i}-{k}.txt") for k in range(3)]
                                if i < len(ITEMS)
                                else [rank(f"c{i - len(ITEMS)}.txt")]
                            )
                        for category, tests in (
                            ("marked", rows[: len(ITEMS) : 2]),
                            ("plain", rows[1 : len(ITEMS) : 2]),
                        ):
                            print(
                                json.dumps(
                                    dict(
                                        route=route,
                                        edition=edition,
                                        prefer=preferred,
                                        category=category,
                                        evidence_first=sum(1 in r[1:] for r in tests),
                                        outline_first=sum(r[0] == 1 for r in tests),
                                        evidence20=sum(bool(r[1]) for r in tests),
                                        counter20=sum(bool(r[2]) for r in tests),
                                        protected_first=sum(r == [1] for r in rows[len(ITEMS) :]),
                                        ranks=tests,
                                    )
                                ),
                                flush=True,
                            )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp))
