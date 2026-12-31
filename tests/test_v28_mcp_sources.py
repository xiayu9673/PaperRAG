"""General and project connections must agree on explicitly classified evidence."""

import json
import re

from tests.test_v27_compact_delivery import _isolated, _tools, project as project


def test_typed_written_source_cannot_supply_speaker_or_raw_transcript(tmp_path, project):
    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        for kind in ("fieldnote", "fieldnotes", "policy", "minutes", "report", "other", "interview"):
            path = root / (kind + ".txt")
            path.write_text("受访者：渡口暂停。", "utf8")
            engine.studio_store.set_material_kind("Alpha", path.name, kind)
        assert not engine.sync_primary().errors
        search = _tools(project)["search_primary"]

        def hits(**kw):
            raw = search(query="渡口暂停", mode="keyword", project="Alpha", rerank=False, top_k=20, **kw)
            if project:
                return {hit["relative_path"] for hit in json.loads(raw)["hits"]}
            return set(re.findall(r"^### .*?\(`([^`]+)`\)", raw, re.M))

        assert hits(source_tier="fieldnotes") == {"fieldnote.txt", "fieldnotes.txt"}
        assert hits(source_tier="policy") == {"policy.txt"}
        assert hits(source_tier="raw_transcript") == {"interview.txt"}
        assert hits(speaker="受访者") == {"interview.txt"}
        assert len(hits()) == 7
        exact = json.loads(search(query="渡口", project="Alpha", mode="literal", speaker="受访者"))
        assert [hit["relative_path"] for hit in exact["hits"]] == ["interview.txt"]
        assert not exact["unread"] and not exact["partial"]
        assert exact["scanned"] == 1 and exact["excluded_by_type"] == 6


def test_directory_hints_do_not_cross_read_or_reinterpret_offset(tmp_path, project):
    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        (root / "已存").mkdir(parents=True)
        (root / "已存" / "材料.txt").write_text("正文。", "utf8")
        assert not engine.sync_primary().errors
        (root / "未同步").mkdir()
        (root / "未同步" / "保密.txt").write_text("未索引正文。", "utf8")
        tools = _tools(project)
        listing = tools["list_primary_sources"]
        data = json.loads(listing(project="Alpha", sub_kb="未同步", keyword="无匹配"))
        assert data["empty_reason"] == "no_match" and "同步" in data["next_action"]
        assert "保密" not in str(data) and "未索引正文" not in str(data)
        last = json.loads(listing(project="Alpha", sub_kb="已存", offset=2))
        assert last["documents"] == [] and last["total_count"] == 1 and "empty_reason" not in last
