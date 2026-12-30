"""Don't treat a ranked excerpt as confirmation that a proposal was implemented."""

import json
import pytest

from tests.test_v27_compact_delivery import PIN, _isolated, _tools, _read
from tests.test_v27_table_delivery import _one_chunk


@pytest.mark.parametrize(
    "mode,rerank", [("keyword", False), ("hybrid", False), ("hybrid", True)]
)
def test_action_recheck_preserves_same_source_locator_when_budget_changes(
    tmp_path, mode, rerank
):
    tail = "更正：拟开放的是次年安排。本月仅西院试开，东院并未启用。"
    subject = "河畔阅览室"
    records = [
        subject + "通报，拟于本月全面开放。" + ("另附办公用品登记单。" * 70) + tail,
        subject + "往年简报回顾。" + ("原有服务范围不变。" * 65),
        subject + "采购安排。" + ("拟增加座位。" * 100),
    ]
    with _isolated(tmp_path) as engine:
        _one_chunk(engine)
        folder = engine.config.primary_dir / "Alpha"
        folder.mkdir()
        for n, body in enumerate(records):
            (folder / f"entry-{n}.txt").write_text(body, encoding="utf8")
        assert not engine.sync_primary().errors
        tools = _tools("Alpha")
        found = []
        for limit in (1, 3):
            opts = dict(
                project="Alpha",
                query=subject + "实际开门情况",
                mode=mode,
                rerank=rerank,
                detail="auto",
                group_by_source=False,
                max_bytes=4700,
                top_k=limit,
            )
            page = {}
            rows = []
            while True:
                raw = tools["search_primary"](**opts, cursor=page.get("next_cursor"))
                assert len(raw.encode()) <= opts["max_bytes"]
                page = json.loads(raw)
                rows += page["hits"]
                if not page.get("next_cursor"):
                    break
            assert len(rows) == limit
            found.append(rows)
        assert len({r["relative_path"] for r in found[-1]}) == 3
        for hit in [*found[0], *found[1]]:
            if hit["relative_path"] != "entry-0.txt":
                continue
            if tail not in hit["text"]:
                assert hit["truncated"] and hit["omitted_after"] > 0
            request = {k: hit[k] for k in PIN}
            exact = _read(tools, dict(request, window=0))
            assert exact["parts"][0]["text"] == records[0]
