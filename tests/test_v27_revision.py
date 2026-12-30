"""Argument comparisons use fictional drafts. They never approve evidence."""

import base64
import json

import pytest
from paper_rag import mcp_server
from paper_rag.feedback import InputProblem
from paper_rag.research import revision, manuscript
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_research_word import sample


def md(text):
    return manuscript.parse(text.encode(), ".md")


def doc(text):
    return dict(suffix=".md", data=base64.b64encode(text.encode()).decode())


def compare(a, b, **kwargs):
    return revision.inspect(md(b), md(a), **kwargs)[0]


@pytest.mark.parametrize(
    "old,new,label",
    [
        ("本文关注农户如何协商？", "本文关注作业效率如何提高？", "研究问题"),
        ("本文认为资源通过互助实现共享。", "本文认为资源借助行政指令实现共享。", "机制解释"),
        ("村委会组织协商。", "合作社组织协商。", "主体"),
        ("自2022年起逐步开放。", "自2023年起逐步开放。", "时间与数量"),
        ("审批与进度相关。", "审批决定工程进度。", "因果强度"),
        ("部分受访村民认可。", "所有村民认可。", "适用范围"),
        ("议价未必有效。", "议价有效。", "否定与限定"),
        ("本组达标，但乙村除外。", "本组达标。", "反例与分歧"),
        ("甲组十二人领证。", "甲组十二人上岗。", "事实阶段"),
        ("统一采购。[^p]\n[^p]: 合成出处", "统一采购。", "出处缺失"),
        ("统一采购。[^p]\n[^p]: 甲地", "统一采购。[^p]\n[^p]: 乙地", "出处变化"),
        ("统一采购。[^p]\n[^p]: 甲地", "统一采购。[^p]", "出处缺失"),
        ("共同研究[2]。", "共同研究。", "出处缺失"),
    ],
)
def test_risk_prompts_only(old, new, label):
    findings = compare(old, new)
    assert any(label in f["flags"] for f in findings)
    assert all(f["status"] == "待作者判断" for f in findings)


def test_unmatched_focus_deleted_counter_and_no_fake_alignment():
    old = "原有材料。\n制度执行依赖村民协商。\n但第三组没有参加。\n末段。"
    new = "末段。\n原有材料。\n另一项工作。"
    findings = compare(old, new, focus="制度执行依赖村民协商")
    assert findings[0]["focused"] and findings[0]["baseline_paragraph"] == 2
    assert findings[0]["paragraph"] is None and not findings[0]["current"]
    assert any("反例与分歧" in x["flags"] and x["baseline_paragraph"] == 3 for x in findings)


def test_stable_reorder_notes_and_duplicates_are_not_shifts():
    a = "本文认为仍需回访。[^a]\n证据。\n证据。\n[^a]: 会议记录。"
    b = "证据。\n证据。\n本文认为仍需回访。[^7]\n[^7]: 会议记录。"
    assert not compare(a, b)
    assert not compare(a, a)
    assert not compare("资料见国发[2024]12号。", "资料见国发[2024]12号！")
    assert not compare(
        "样本。\n参考文献\n[1] 郭甲. 研究[J]. 期刊, 2022.",
        "样本。\n参考文献\n[1] 郭甲. 研究[J]. 期刊, 2023.",
    )


@pytest.mark.parametrize("a", ["无相同文字。", "共同原句。\n共同原句。", "共同原句，另一句。共同原句。"])
def test_focus_must_be_unique(a):
    with pytest.raises(InputProblem, match="唯一"):
        compare(a, "当前正文。", focus="共同原句")


def test_word_footnote_changes_and_context():
    a, b = [manuscript.parse(sample(swap=x), ".docx") for x in (False, True)]
    rows, summary = revision.inspect(b, a, focus="部分村庄议事")
    assert rows[0]["focused"] and "出处变化" in rows[0]["flags"]
    assert summary["focus_paragraph"] == 1 and rows[0]["previous_sources"] == 2
    assert "私密" not in str(rows)
    assert revision.inspect(a, None) == ([], None)
    with pytest.raises(InputProblem):
        revision.inspect(a, None, focus="跨稿")


def test_authority_and_redaction_before_display_or_mcp(library):
    engine, client, _ = library
    s = Studio(client, engine.config)
    book = s.call("research/create", title="论证边界")["id"]
    before = "本文认为部分甲姓名的反馈有帮助。[^1]\n但乙姓名持反对意见。\n[^1]: 私密材料"
    after = "本文认为所有人均受益。"
    body = dict(book=book, baseline=doc(before), document=doc(after), mask=["甲姓名", "乙姓名", "私密材料"])
    a = s.call("research/audit", **body, focus="部分甲姓名")
    assert all(x not in str(a) for x in body["mask"])
    assert a["revision"][0]["focused"] and "出处缺失" in str(a["revision"])
    assert a["revision_summary"]["baseline_count"] == 2
    assert not s.call("research/brief", book=book)["entries"]
    call = connection(client, s, book, readonly=True)
    tool = "audit_manuscript_citations"
    assert not call(tool, version=a["version"], section="revision")["ok"]
    call = connection(client, s, book, readonly=True, manuscript=a["version"])
    out = call(tool, version=a["version"], section="revision")
    assert out["revision"] == a["revision"] and "甲姓名" not in str(out)
    assert "revision" not in call(tool, version=a["version"], section="quotes")
    b = s.call("research/audit", **body)
    assert a["version"] != b["version"]
    assert not call(tool, version=a["version"], section="revision")["ok"]


def test_direct_clients_resume_exact_review(library, monkeypatch, tmp_path):
    engine, _, _ = library
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    monkeypatch.setattr(mcp_server, "_engine", engine)
    monkeypatch.setattr(mcp_server, "_review_bundle", None)
    a, b = tmp_path / "before.md", tmp_path / "after.md"
    a.write_text("\n".join(f"第{n}批只有少数家庭计划参会。" for n in range(20)), encoding="utf8")
    b.write_text("\n".join(f"第{n}批全部家庭均参会。" for n in range(20)), encoding="utf8")
    contents = a.read_bytes(), b.read_bytes()
    try:
        for project in (None, "Alpha"):
            fn = next(
                t.fn
                for t in mcp_server.create_server(project)._tool_manager.list_tools()
                if t.name == "audit_manuscript_citations"
            )
            params = dict(
                file_path=str(b),
                baseline_file_path=str(a),
                max_bytes=2400,
                section="revision",
                focus="第4批",
            )
            if not project:
                params["project"] = "Alpha"
            rows = []
            while True:
                data = json.loads(fn(**params))
                rows += data["revision"]
                if not data.get("next_cursor"):
                    break
                assert (
                    json.loads(fn(**dict(params, cursor=data["next_cursor"], focus="第5批")))["ok"] is False
                )
                params["cursor"] = data["next_cursor"]
            assert rows[0]["focused"] and len(rows) == data["total"]
            assert {x["baseline_paragraph"] for x in rows if x["baseline_paragraph"]} == set(range(1, 21))
            assert contents == (a.read_bytes(), b.read_bytes())
    finally:
        if mcp_server._review_bundle:
            mcp_server._review_bundle[2].close()


def test_shift_between_sentences_survives_wording_edit():
    first = "修建公路。[^1]实施供水。\n[^1]: 路桥合同"
    second = "修建公路。实施供水项目。[^1]\n[^1]: 路桥合同"
    assert "注释位置" in str(compare(first, second))
    assert not compare(first, first.replace("实施供水。", "实施供水计划草图。").replace("计划", "方案"))
    assert "研究问题" in str(compare("本文认为居民自愿参会。", "本文认为居民自愿参会？"))
    assert "机制解释" in str(compare("本文认为制度通过协商运行。", "本文认为制度通过考核运行。"))


def test_mask_includes_markdown_note_marker(library):
    engine, client, _ = library
    s = Studio(client, engine.config)
    book = s.call("research/create", title="遮蔽核对")["id"]
    before = "本文认为密名甲[^1]未上岗。\n[^1]: 证据"
    after = "本文认为密名甲正式上岗。"
    out = s.call(
        "research/audit", book=book, baseline=doc(before), document=doc(after), mask=["密名甲[^1]"]
    )
    assert out["revision"] and "密名甲" not in str(out)
    call = connection(client, s, book, readonly=True, manuscript=out["version"])
    for section in ("changes", "revision", "quotes", "bindings"):
        got = call("audit_manuscript_citations", version=out["version"], section=section)
        assert section in got and "密名甲" not in str(got)


def test_long_selected_claim_and_deleted_excerpt():
    prefix = "研究过程由小组记录。" * 44
    first = "上文。" + prefix + "仅个别村民受益。"
    second = "下文。" + prefix + "所有村民均受益。"
    row = compare(first, second, focus="仅个别村民受益")[0]
    assert "仅个别" in row["prior"] and "所有村民" in row["current"]
    assert "仅个别" in compare(first, "其他内容。", focus="仅个别村民受益")[0]["prior"]


def test_cited_bibliography_changes_but_uncited_changes_ignored():
    old = "试行调查[1]。\n参考文献\n[1] 林晓. 乡村管理[J]. 学报, 2021."
    assert "出处变化" in str(compare(old, old.replace("林晓", "王和")))
    assert "出处缺失" in str(compare("参见林晓（2021）。", "参见当地资料。"))


def test_mask_across_markers_and_overlaps(library):
    engine, client, _ = library
    s = Studio(client, engine.config)
    b = s.call("research/create", title="边界检查")["id"]
    old = "本文认为密名[^t]甲仍可能受益。\n[^t]: 核验"
    current = "本文认为甲乙丙丁均已受益。"
    r = s.call(
        "research/audit",
        book=b,
        baseline=doc(old),
        document=doc(current),
        mask=["密名甲", "甲乙丙", "乙丙丁"],
    )
    assert all(x not in str(r["revision"]) for x in ("密名", "丁", "甲乙"))


def test_isolate_same_manuscript_across_books_and_focus(library):
    engine, client, _ = library
    s = Studio(client, engine.config)
    one = s.call("research/create", title="甲研究")["id"]
    two = s.call("research/create", title="乙研究")["id"]
    args = dict(baseline=doc("研究发现仅部分居民受益。"), document=doc("研究发现所有居民受益。"))
    r1 = s.call("research/audit", book=one, focus="部分居民", **args)
    r2 = s.call("research/audit", book=two, focus="部分居民", **args)
    r3 = s.call("research/audit", book=two, focus="部分居民受益", **args)
    assert len({r["version"] for r in (r1, r2, r3)}) == 3
    client2 = connection(client, s, two, readonly=True, manuscript=r3["version"])
    for r in (r1, r2):
        assert (
            client2("audit_manuscript_citations", version=r["version"], section="revision")["ok"] is False
        )


def test_masked_source_delta_is_local_to_selected_drafts(library):
    engine, client, _ = library
    studio = Studio(client, engine.config)
    b = studio.call("research/create", title="来源对照")["id"]
    old = "实际到岗待核[^1]。\n[^1]: 旧单 甲姓名"
    new = "已核到岗[^1]。\n[^1]: 新单 乙姓名"
    report = studio.call(
        "research/audit", book=b, baseline=doc(old), document=doc(new), mask=["甲姓名", "乙姓名"]
    )
    rows = report["revision"]
    assert any("旧单" in row["removed_sources"] for row in rows)
    assert any("新单" in row["added_sources"] for row in rows)
    assert not any(x in str(report) for x in ("甲姓名", "乙姓名"))
