"""Paired, offline MCP deliveries. Counts UTF-8 text, not a client's bill.

Only generated records are indexed. The same fixtures can be used from the
stdio CLI and registered-tool tests without providing any personal corpus.
"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from tests.test_v27_compact_delivery import _isolated, _tools
from tests.test_v27_table_delivery import _one_chunk

FIRST = "早班轮渡初报恢复，日运六十人次。"
SCOPE = "试行范围只限持卡职工，学生不在列。"
CHANGE = "截至四月底的更正撤销了初报，实际并未通航。"
COUNTER = "对岸值班员记录早班轮渡仍然停运。"
LEAD = "晚班末次试航由护航队负责。"
LAW = "码头记录将获批写成通航，复核后更正为许可已撤回。"
FILLER = "船员整理了值班簿。"
ARTICLE = FIRST + FILLER * 88 + SCOPE + "请按顺序归档。" * 87 + CHANGE
OTHER = COUNTER + "登记本另册存档。" * 117 + LEAD
QUOTED = "“" + ("行前反复说明办法。" * 76) + "我没有承诺开航。”"
LONG = "档案留有原话。" + QUOTED + "此处不构成口头许可。"


def seed(engine):
    _one_chunk(engine)
    for root in (engine.config.theory_dir, engine.config.primary_dir / "Alpha"):
        root.mkdir(exist_ok=True)
        selected = root / "水运"
        selected.mkdir()
        for name, value in (
            ("初报", ARTICLE),
            ("核查", OTHER),
            ("口述", LONG),
            ("连查", "逐日班次EX，逐日班次EX。" * 80 + "例外：当月未按班次EX执行。"),
            ("台账", "停航回执已送交。\n\n" + FILLER * 172 + "\n\n" + LAW),
        ):
            (selected / f"{name}.txt").write_text(value, "utf8")
        for n in range(20):
            branch = root / f"背景资料{n:02}"
            branch.mkdir()
            (branch / "通知.md").write_text(f"公示第 {n} 批，待公布。", "utf8")
    other = engine.config.primary_dir / "Beta" / "水运"
    other.mkdir(parents=True)
    (other / "初报.txt").write_text("不得出现的另一个项目的早班轮渡。", "utf8")
    (engine.config.primary_dir / "Alpha" / "旧稿").mkdir()
    (engine.config.primary_dir / "Alpha" / "旧稿" / "论文初稿.md").write_text(
        "作者推测早班轮渡将恢复。", "utf8"
    )
    assert not engine.sync_theory().errors and not engine.sync_primary().errors


def workload():
    return [
        (
            "ranked",
            "search_theory",
            dict(
                query="早班轮渡",
                queries=["晚班末次"],
                topic="水运",
                top_k=2,
                mode="keyword",
                rerank=False,
                group_by_source=True,
            ),
        ),
        (
            "primary",
            "search_primary",
            dict(
                project="Alpha",
                query="早班轮渡",
                queries=["晚班末次"],
                sub_kb="水运",
                top_k=2,
                mode="keyword",
                rerank=False,
                group_by_source=True,
            ),
        ),
        (
            "correction",
            "search_theory",
            dict(query="停航回执", top_k=1, doc_filter="台账", mode="keyword", rerank=False),
        ),
        (
            "quote",
            "search_primary",
            dict(project="Alpha", query="原话", top_k=1, doc_filter="口述", mode="keyword", rerank=False),
        ),
        (
            "positions",
            "search_theory",
            dict(mode="literal", doc_filter="连查", query="班次EX", max_bytes=8192),
        ),
        (
            "sources",
            "search_primary",
            dict(project="Alpha", mode="literal", literal_view="sources", query="班次EX", max_bytes=8192),
        ),
        ("overview", "list_kb_overview", dict(project="Alpha")),
    ]


def measure(call, detail, name, tool, args):
    args = dict(args)
    if detail != "auto":
        args["detail"] = detail
    start = perf_counter()
    pages = []
    seen = set()
    for _ in range(200):
        text = call(tool, args)
        assert "另一个项目" not in text
        pages.append(text)
        if not text.startswith("{"):
            break
        data = json.loads(text)
        assert data.get("ok") is not False and not data.get("error"), str(data)[:140]
        if detail == "brief" and name != "overview":
            assert data.get("detail") == "brief" and len(text.encode()) <= args.get("max_bytes", 8192)
        token = data.get("next_cursor")
        if not token:
            break
        assert token not in seen
        seen.add(token)
        args.update(cursor=token)
    else:
        raise AssertionError("Pagination did not terminate")
    return dict(
        name=name,
        detail=detail,
        pages=len(pages),
        ms=round(1000 * (perf_counter() - start), 1),
        first_chars=len(pages[0]),
        first_bytes=len(pages[0].encode()),
        chars=sum(map(len, pages)),
        content_bytes=sum(len(p.encode()) for p in pages),
    )


def run(folder):
    with _isolated(folder) as e:
        seed(e)
        for selected in (None, "Alpha"):
            tools = _tools(selected)

            def call(name, args, tools=tools):
                return tools[name](**args)

            for name, tool, params in workload():
                for mode in ("auto", "brief"):
                    print(
                        json.dumps(dict(locked=bool(selected), **measure(call, mode, name, tool, params))),
                        flush=True,
                    )


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        run(Path(tmp).resolve())
