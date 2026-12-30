"""A synthetic, anonymous DOCX footnote through Studio review and handover."""

import base64

from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_review_pipeline import post
from tests.test_v27_anchors import BODY, SOURCE, word_bytes


def manuscript(*lines, definitions, table=()):
    raw = word_bytes(*lines, definitions=definitions, table=table)
    return dict(suffix=".docx", data=base64.b64encode(raw).decode("ascii"))


def test_word_paraphrase_studio_approval_and_withdrawal(library):
    engine, client, _ = library
    root = engine.config.primary_dir / "Alpha"
    a, b, record = "第一组上月只办过一回。", "我们组还没有办过。", "测试期只安排一场演练。"
    (root / "访谈甲.txt").write_text("说话人 1 00:01:20\n" + a, "utf8")
    (root / "访谈乙.txt").write_text("说话人 1 00:01:10\n" + b, "utf8")
    (root / "当日纪要.md").write_text("# 安排\n\n" + record, "utf8")
    assert not engine.sync_primary().errors
    s = Studio(client, engine.config)
    review = dict(project="Alpha", rel_path="访谈甲.txt")
    review["version"] = post(client, "open", review)["version"]
    publication = post(client, "confirm", review)["published_id"]
    evidence = [
        s.save("访谈甲.txt", a, edition="confirmed", review_version=publication, memo="内部备忘"),
        s.save("访谈乙.txt", b, edition="original"),
        s.save("当日纪要.md", record, edition="original"),
    ]
    book = s.call("research/create", title="试行与推广", works=["正文", "简报"])["id"]
    proposal = dict(
        book=book, kind="paraphrase", request_id="sample",
        data=dict(
            title="试行安排", statement="两组都试过。", work="正文", excerpt=BODY,
            note_id="1", paragraph="1", evidence=[dict(id=uid, role="支持") for uid in evidence],
        ),
    )
    candidate = s.call("research/propose", **proposal)
    assert candidate["submitted_as"] == "ai_proposed" and not candidate["repeated"]
    assert s.call("research/propose", **proposal)["repeated"]
    original = manuscript(BODY + "[^1]", definitions={1: SOURCE})
    current = manuscript("新增背景[^1]", "补充说明", "甲村已普遍执行。[^2]",
                         definitions={1: "其他注释", 2: SOURCE}, table=[3])

    def audit(document, **options):
        return s.call("research/audit", book=book, work="正文", document=document, **options)

    pending = audit(original)
    assert pending["bindings"][0]["decision"] == "ai_proposed"
    edits = dict(title="试行边界", statement="仅第一组试过一次。", roles=["支持", "反例", "限定"])
    decision = dict(book=book, entry_id=candidate["id"], confirmed=True,
                    request_id="author", decision="accepted", edits=edits)
    assert not s.call("research/decision", **decision)["repeated"]
    assert s.call("research/decision", **decision)["repeated"]
    context = dict(book=book, entry_id=candidate["id"])
    assert a in s.call("research/context", **context, number=1)["text"]
    approved = audit(original)
    assert approved["version"] != pending["version"]
    binding, = approved["bindings"]
    assert binding["entry"] == candidate["id"] and binding["title"] == edits["title"]
    assert binding["text_match"] and binding["status"] == "located"
    assert binding["roles"] == edits["roles"] and binding["decision"] == "accepted"
    assert s.call("query")["total"] == 3
    assert not s.call("research/audit", book=book, work="简报", document=current)["bindings"]
    moved = audit(current, baseline=original)
    updated, = moved["bindings"]
    assert updated["paragraph"] == 3 and updated["note_id"] == "2" and updated["table"]
    assert updated["available"] == [1, 2, 3] and updated["status"] == "review"
    assert "扩大" in str(updated["warnings"]) and not updated["text_match"]

    post(client, "unconfirm", review)
    latest = audit(current, baseline=original)
    assert latest["version"] != moved["version"] and latest["affected"]
    assert not s.request("research/context", **context, number=1).is_success
    assert b in s.call("research/context", **context, number=2)["text"]
    changed, = latest["bindings"]
    assert changed["decision"] == "accepted" and changed["state"] == "needs_recheck"
    assert changed["available"] == [2, 3] and [i["number"] for i in changed["issues"]] == [1]
    assert changed["roles"] == edits["roles"] and "扩大" in str(changed["warnings"])
    assert all(value not in str(latest) for value in (a, b, record, "内部备忘", *evidence))

    reviewer = connection(client, s, book, readonly=True, manuscript=latest["version"])
    shared = reviewer("audit_manuscript_citations", version=latest["version"], section="bindings")
    assert shared["bindings"] == [changed]
    received, = reviewer("get_research_brief")["entries"]
    assert received["state"] == "needs_recheck" and received["statement"] == edits["statement"]
    assert "excerpt" not in received and "original" not in received
    s.call("research/revoke")
    assert not reviewer("audit_manuscript_citations", version=latest["version"],
                        section="bindings")["authorized"]
    saved, = s.call("research/brief", book=book)["entries"]
    assert saved["statement"] == edits["statement"] and saved["original"]["statement"] == "两组都试过。"
    assert saved["paragraph"] == "1" and saved["note_id"] == "1" and saved["excerpt"] == BODY
    assert [ref["evidence_id"] for ref in saved["references"]] == evidence
