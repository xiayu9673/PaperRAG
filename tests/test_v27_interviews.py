"""Regression probes for optional multi-interview retrieval. No personal data."""

import json

import pytest

from paper_rag.research import interviews
from tests.test_v27_compact_delivery import _isolated, _tools, project as project


@pytest.fixture(scope="module")
def registry(tmp_path_factory):
    with _isolated(tmp_path_factory.mktemp("facet")) as engine:
        folder = engine.config.primary_dir / "Alpha"
        folder.mkdir()
        (engine.config.primary_dir / "Beta").mkdir()
        p = "受访者 00:00:05\n轮值员坚称排班表没改动。"
        other = "受访者 00:00:08\n保管员说撤回了旧排班表。"
        for title, text in {
            "轮值员访谈": p,
            "保管员访谈": other,
            "摘要汇编": p + "\n" + other,
            "提问": "采访者：保管员和轮值员见过排班表吗？\n受访者：说不准。",
            "政策与档案/值班记录": "值班记录明确标了撤回，定稿没有签名。",
            **{f"摘编{i}": p for i in range(6)},
            "私人": "[批注 1] 保管员补充判断。",
        }.items():
            path = folder / (title + ".txt")
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, "utf8")
        (engine.config.primary_dir / "Beta" / "保管员访谈.txt").write_text(
            "保管员不在本项目。", "utf8"
        )
        assert not engine.sync_primary().errors
        yield {p: _tools(p)["search_primary"] for p in (None, "Alpha")}


def query(search, **args):
    opts = dict(
        project="Alpha",
        query="轮值员与保管员",
        mode="keyword",
        top_k=2,
        rerank=False,
        cross_interview=True,
        max_bytes=8192,
    )
    raw = search(**(opts | args))
    assert len(raw.encode()) <= args.get("max_bytes", 8192)
    assert "不在本项目" not in raw and "补充判断" not in raw
    return json.loads(raw)


def test_distinct_and_supplement(registry, project):
    search = registry[project]
    result = query(search)
    assert result["interview"]["queries"] == ["轮值员与保管员", "轮值员", "保管员"]
    assert {x["relative_path"] for x in result["hits"]} == {
        "轮值员访谈.txt",
        "保管员访谈.txt",
    }
    assert result["interview"]["not_visible"] == [1]
    assert result["delivered_count"] == 2
    more = query(search, queries=["轮值员", "保管员", "值班记录"], top_k=3)
    assert any("定稿没有签名" in x["text"] for x in more["hits"])
    assert more["query_count"] == 4
    one = query(search, doc_filter="轮值员访谈")
    assert one["delivered_count"] == 1 and one["interview"]["not_visible"] == [1, 3]
    assert not query(search, speaker="未知")["hits"]
    assert "error" in query(search, mode="literal")
    assert "error" in query(search, queries=["a", "b", "c", "d", "e", "f"])
    if not project:
        assert "error" in query(search, project=None)
    else:
        assert "error" in query(search, project="Beta")
    assert query(search, exact_phrase="轮值员")["query_count"] == 1


def test_budget_counts_only_delivered_rows(registry, project):
    data = query(registry[project], max_bytes=1550)
    assert data["next_cursor"] and data["delivered_count"] == 1
    second = query(registry[project], cursor=data["next_cursor"], max_bytes=1550)
    assert second["delivered_count"] == 1 and not second["next_cursor"]
    assert set(data["interview"]["not_visible"]) & set(
        second["interview"]["not_visible"]
    ) == {1}
    assert "error" in query(
        registry[project], cursor=data["next_cursor"], query="值班记录"
    )


def test_equal_copies_never_erase_disagreement():
    docs = ["甲.txt", "乙.txt", "丙.txt", "丁.txt"]
    texts = dict(
        zip(docs, ["结算12次。", "结算12次。", "没有结算12次。", "结算13次。"])
    )
    refs = {
        k: dict(relative_path=k, source_tier="unclassified", title=k, questions=[1])
        for k in docs
    }
    assert interviews.arrange(docs, refs, ["结算"], texts) == [
        docs[0],
        docs[2],
        docs[3],
        docs[1],
    ]
    assert interviews.expand(["原问", "自定问法"], None) == ["原问", "自定问法"]


def test_question_in_a_multiline_turn_is_not_a_response():
    text = "采访者 00:00:05\n保管员撤回旧排班表了吗？\n受访者 00:00:12\n不清楚。"
    assert "撤回" not in interviews._body(text)
    assert "不清楚" in interviews._body(text)
    docs = ["提问.txt", "回应.txt"]
    texts = {
        docs[0]: text,
        docs[1]: "受访者 00:00:05\n我就是保管员，排班表确实撤回了。",
    }
    refs = {
        k: dict(relative_path=k, source_tier="raw_transcript", title=k, questions=[1])
        for k in docs
    }
    assert interviews.arrange(docs, refs, ["保管员撤回旧排班表"], texts)[0] == docs[1]


def _mix(texts, membership, whole, limit, prompts):
    hits = {
        name: dict(
            relative_path=name,
            title=name,
            questions=qids,
            source_tier="policy" if name.startswith("档案") else "raw_transcript",
        )
        for name, qids in membership.items()
    }
    return interviews.arrange(
        list(texts), hits, prompts, texts, whole=whole, limit=limit
    )


def test_whole_question_archive_survives_competing_split_sources():
    rows = {
        "访谈甲": "检修员说修缮已开工。",
        "访谈乙": "轮机员说看见工人。",
        "档案": "栈桥修缮通知撤销，尚未开工。",
    }
    questions = {"访谈甲": [1, 2], "访谈乙": [1, 3], "档案": [1]}
    prompts = ["栈桥修缮进度", "检修员", "轮机员"]
    order = _mix(rows, questions, ["档案", "访谈甲", "访谈乙"], 2, prompts)
    assert order[0] == "档案" and order[1].startswith("访谈")
    assert set(order) == set(rows)
    # A secondary correction retained alongside the whole-question lead.
    order = _mix(rows, questions, ["访谈甲", "档案", "访谈乙"], 2, prompts)
    assert order[:2] == ["访谈甲", "档案"]
    # Words of rescission in an unrelated hit or in a prompt cannot force promotion.
    for noise in ("渡轮通告已撤销。", "采访者：修缮通知撤销了吗？\n受访者：没听说过。"):
        order = _mix(
            dict(rows, 档案=noise), questions, ["访谈甲", "档案", "访谈乙"], 2, prompts
        )
        assert set(order[:2]) == {"访谈甲", "访谈乙"}


def test_whole_semantic_lead_missing_literal_anchors():
    rows = {
        "甲": "现场主管说手续已递交。",
        "乙": "会计提到报销。",
        "档案": "上级已退件。",
    }
    order = _mix(
        rows,
        {"甲": [2], "乙": [3], "档案": [1]},
        ["档案"],
        2,
        ["能否动工", "主管", "会计"],
    )
    assert order[0] == "档案"


def test_primary_keys_flags_and_filter_scope(registry, project):
    search = registry[project]
    actual = query(search, query="值班记录", queries=["轮值员", "保管员"], top_k=2)
    assert actual["delivered_count"] == 2 and actual["interview"]["whole_outside"] == 0
    assert "定稿没有签名" in actual["hits"][0]["text"]
    limited = query(
        search, query="值班记录", queries=["保管员"], exclude_doc_filter="值班记录"
    )
    assert all("定稿没有签名" not in row["text"] for row in limited["hits"])
    assert (
        query(search, query="", queries=["轮值员", "保管员"])["interview"][
            "whole_outside"
        ]
        == 0
    )


def test_remote_correction_with_local_context_and_explicit_matches():
    from paper_rag.research.snippets import excerpt

    title = "查冷库验收进展"
    text = "库房巡检记录。" * 130 + "公告更正，冷库仍未验收。" + "后附备忘。" * 90
    focus = interviews.review_anchor(text, title)
    assert text[slice(*focus)] == "更正"
    preview = excerpt(text, 140, [title], focus=focus)
    assert "冷库仍未验收" in preview["text"] and not preview["visible_questions"]
    direct = excerpt(text, 140, [title], exact_phrase="库房巡检记录", focus=focus)
    assert "库房巡检记录" in direct["text"]
    assert not interviews.review_anchor("采访者：冷库是否验收？公告是否撤回？", title)
    assert not interviews.review_anchor("其他文件已撤回。", title)


def test_already_selected_whole_lead_does_not_discard_literal_denial():
    texts = {
        "甲": "配电员说维修员收到计划。",
        "乙": "每天正常上班。",
        "丙": "维修员说并未收到计划。",
    }
    keys = {"甲": [1, 2, 3], "乙": [2], "丙": [3]}
    order = _mix(texts, keys, ["甲"], 2, ["电站排班计划", "配电员", "维修员"])
    assert order[:2] == ["甲", "丙"]


def test_no_correction_hint_for_long_or_wrapped_interviewer_prompt():
    for sep in ("", "\r\n"):
        raw = (
            "山站开工尚需核实。"
            + "临时事项。" * 115
            + "\n采访者："
            + sep
            + "补充询问。" * 26
            + "关于山站批复，现在已撤回吗？\n值守员：不了解。"
        )
        assert interviews.review_anchor(raw, "山站动工时间") is None
        updated = raw + "\r\n受访者：山站批复已经撤回。"
        a, b = interviews.review_anchor(updated, "山站动工时间")
        assert updated[a:b] == "撤回" and a == updated.rindex("撤回")
