"""Compare two ways of reaching the same synthetic, version-pinned evidence.

The old route is allowed all prior optimisations, including multi-source
page reads and one batch of quotes. Both routes must actually deliver the
counterexamples before reporting bytes, latency or call count. No model.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import pymupdf

from tests.test_v27_compact_delivery import _isolated, _tools

TOPIC = "对照论文"
TOPICS = ["医保登记", "集市换证", "流动护理", "跨河交通", "学费减免", "租赁登记"]


def seed(e):
    folder = e.config.theory_dir / TOPIC
    folder.mkdir()
    (e.config.primary_dir / "Alpha").mkdir(exist_ok=True)
    expected = {}
    for n, subject in enumerate(TOPICS):
        path = folder / f"论文{n + 1}.pdf"
        claim = f"{subject}试点缩短了常住居民的等候时间。"
        boundary = "试点仅覆盖本组前三个月的记录。"
        contrary = f"第{n + 1}组外来人员仍需到场登记两次。"
        final = f"末次核实后剔除了{n + 2}份重复登记。"
        context = [
            (62, 30, 12, "《管理世界》2025年第3期"),
            (98, 98, 20, f"{subject}的实施范围及评价"),
            (208, 136, 14, "林甲  裴乙"),
            (60, 203, 12, "摘要：" + claim),
            (60, 225, 12, boundary),
            (60, 257, 11, "关键词：试点；服务可及性"),
            (60, 312, 13, "一、研究设计"),
            (60, 341, 11, "质性访谈与台账对照。"),
        ]
        chapters = [
            [(60, 54, 15, "二、方法选择"), (60, 136, 12, "样本通过现场观察获得。")],
            [(60, 52, 15, "三、比较与限制"), (60, 136, 12, contrary)],
            [(60, 135, 12, final)],
            [(60, 100, 13, "四、后续问题"), (60, 120, 11, "不应越章交付。")],
        ]
        first = 1
        if n % 2:
            first = 2
            content = [
                [(60, 110, 12, "期刊网络首发"), (60, 145, 11, "网络首发日期：2024年12月1日")],
                context,
                *chapters,
            ]
        else:
            content = [context, *chapters]
        with pymupdf.open() as pdf:
            for lines in content:
                page = pdf.new_page(width=600, height=800)
                for x, y, sz, t in lines:
                    page.insert_text((x, y), t, fontname="china-s", fontsize=sz)
            pdf.set_toc(
                [
                    [1, "研究设计", first],
                    [1, "研究方法", first + 1],
                    [1, "比较与限制", first + 2],
                    [1, "后续问题", first + 4],
                ]
            )
            pdf.save(path)
        expected[f"{TOPIC}/{path.name}"] = dict(
            claim=claim, boundary=boundary, counter=contrary, final=final, page=first
        )
    assert not e.sync_theory().errors
    return expected


def exercise(invoke, expected, *, batch, budget=8192):
    counts = Counter()
    sizes = []
    started = perf_counter()

    def ask(tool, **args):
        counts[tool] += 1
        text = invoke(tool, dict(max_bytes=budget, **args))
        sizes.append(len(text.encode()))
        assert sizes[-1] <= budget
        result = json.loads(text)
        assert not result.get("error"), str(result)[:180]
        return result

    def pages(tool, **kw):
        seen = set()
        while True:
            result = ask(tool, **kw)
            yield result
            if result.get("next_cursor"):
                assert result["next_cursor"] not in seen
                seen.add(result["next_cursor"])
                kw["cursor"] = result["next_cursor"]
            elif result.get("next_offset") is not None:
                kw.pop("cursor", None)
                kw["offset"] = result["next_offset"]
            else:
                return

    meta = {}
    abstracts = defaultdict(lambda: defaultdict(list))
    for result in pages("get_bibliography", topic=TOPIC, **({"include_abstracts": True} if batch else {})):
        for item in result["entries"]:
            rel = item["relative_path"]
            meta.setdefault(rel, {}).update(item)
            for span in item.get("abstracts", ()):
                assert span["origin"] == "publication"
                abstracts[rel][span["page"]].append(span["text"])
    assert set(meta) == expected.keys() and all(
        r["year"] == "2025" and r["issue"] == "3" for r in meta.values()
    )
    outlines = {}
    pins = {}
    if batch:
        pending = [
            {k: r[k] for k in ("relative_path", "edition", "revision", "layout")} for r in meta.values()
        ]
        while pending:
            packet = ask("get_document_outline", kb="theory", documents=pending)
            pending = []
            for rec in packet["documents"]:
                rel = rec["document"]["relative_path"]
                pins[rel] = rec["document"]
                outlines.setdefault(rel, []).extend(rec["sections"])
                if rec["next_cursor"]:
                    pending.append(dict(rec["document"], cursor=rec["next_cursor"]))
    else:
        for rel, item in meta.items():
            for packet in pages(
                "get_document_outline", kb="theory", relative_path=rel, revision=item["revision"]
            ):
                doc = packet["document"]
                pins[rel] = {k: doc[k] for k in ("relative_path", "edition", "revision", "layout")}
                outlines.setdefault(rel, []).extend(packet["sections"])

    def read(ranges, answers):
        pending = ranges
        for _ in range(100):
            result = ask("read_document_excerpt", kb="theory", ranges=pending)
            more = []
            for r in result["ranges"]:
                assert not r.get("missing") and r["status"] in ("partial", "complete"), r
                item = pending[r["range_index"]]
                if r["next_cursor"]:
                    more.append(dict(item, cursor=r["next_cursor"]))
                elif r.get("next_start_chunk") is not None:
                    more.append(
                        {
                            k: v
                            for k, v in dict(item, start_chunk=r["next_start_chunk"]).items()
                            if k != "cursor"
                        }
                    )
            for part in result["parts"]:
                ref = result["ranges"][part["range_index"]].get("source", part)
                rel = ref["relative_path"]
                assert all(ref[k] == v for k, v in pins[rel].items())
                answers[rel][part["page_start"]].append(part["text"])
            if not more:
                return
            pending = more
        raise AssertionError("read loop")

    if not batch:
        read([dict(doc, page_start=1, page_end=2) for doc in pins.values()], abstracts)
    selected = []
    for rel in pins:
        (row,) = [r for r in outlines[rel] if r["section"] == "比较与限制"]
        pos = (
            dict(section_filter=row["section"], section_index=row["section_index"])
            if batch
            else dict(page_start=row["page_start"], page_end=row["page_end"])
        )
        selected.append(dict(pins[rel], **pos))
    answers = defaultdict(lambda: defaultdict(list))
    read(selected, answers)
    quotes = []
    for rel, row in expected.items():
        pg = row["page"]
        summary = "".join(abstracts[rel][pg])
        assert row["claim"] in summary and row["boundary"] in summary
        assert row["counter"] in "".join(answers[rel][pg + 2])
        assert row["final"] in "".join(answers[rel][pg + 3])
        assert "不应越章" not in str(answers[rel])
        quotes.append(dict(pins[rel], quote=row["counter"], page=pg + 2))
    verified = []
    for response in pages("verify_quotes", kb="theory", quotes=quotes):
        verified.extend(response["results"])
    assert len(verified) == len(expected) and all(
        r["verified"] and r["status"] == "exact_match" for r in verified
    )
    return dict(
        batch=batch,
        ms=round((perf_counter() - started) * 1000, 2),
        calls=sum(counts.values()),
        bytes=sum(sizes),
        per_tool=dict(counts),
        checked=len(expected) * 4,
        verified=len(verified),
    )


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, _isolated(Path(tmp)) as e:
        expected = seed(e)
        for project in (None, "Alpha"):
            registry = _tools(project)
            for batch in (False, True):
                print(
                    json.dumps(
                        dict(
                            locked=bool(project),
                            **exercise(
                                lambda name, args, registry=registry: registry[name](**args),
                                expected,
                                batch=batch,
                            ),
                        )
                    )
                )
