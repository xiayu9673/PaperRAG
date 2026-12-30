"""A persistent evidence space is not a credential for a reconnected volume."""

from pathlib import Path

import pytest

from paper_rag import evidence_output, evidence_store
from paper_rag.evidence_routes import Evidence
from paper_rag.feedback import InputProblem
from tests.test_review_core import review as review


def remount(monkeypatch, root):
    stat = Path.stat

    class Renumbered:
        def __init__(self, current):
            self.current = current
            self.st_dev = current.st_dev + 13

        def __getattr__(self, field):
            return getattr(self.current, field)

    def changed(path, **kwargs):
        current = stat(path, **kwargs)
        return Renumbered(current) if path.is_relative_to(root) else current

    monkeypatch.setattr(Path, "stat", changed)


@pytest.mark.parametrize("analysis", [False, True], ids=["evidence", "analysis"])
@pytest.mark.parametrize("when", ["preview", "active", "inflight"])
def test_remount_expires_preview_and_grant(review, monkeypatch, analysis, when):
    # Use the same portable identity even on a test host without macOS volume IDs.
    monkeypatch.setattr(evidence_store, "_volume_uuid", lambda _: "same-volume")
    api = Evidence(review.engine, review)
    root = review.engine.config.resolve_primary_projects()["外部"]
    path = root / "外部记录.md"
    phrase = "只试行了一次"
    path.write_text("受访者：" + phrase + "。", encoding="utf8")
    scope = api.handle("open", {"project": "外部"})

    def call(action, **kwargs):
        return api.handle(action, {**scope, **kwargs})

    data = call("prepare", kb="primary", rel_path=path.name, source_project="外部",
                edition="original", hint=phrase)
    start = data["text"].index(phrase)
    key = call("items", ticket=data["ticket"], start=start, stop=start + len(phrase),
               exact=phrase)["id"]

    def preview(session):
        if analysis:
            code = api.handle("analysis-bridge", dict(session=session, tool="claim_analysis_task"))
            plan = call("qa/ai/preview", recipient="模拟助手", question="试行几次？", items=[key])
            return dict(code=code["connection_code"], ticket=plan["ticket"], confirmed=True)
        code = call("bridge", session=session, tool="list_evidence")["message"].split("连接码 ")[1][:10]
        plan = call("output/preview", ids=[key])
        return dict(code=code, ticket=plan["ticket"], confirmed=True, quotes=True)

    def grant(session, args):
        if analysis:
            task = call("qa/ai/grant", **args)["id"]
            return lambda: api.handle("analysis-bridge", dict(
                session=session, tool="get_analysis_batch", task=task
            ))
        call("grant", **args)
        return lambda: call("bridge", session=session, tool="get_evidence", id=key)

    first = "a" * 64
    pending = preview(first)
    if when != "preview":
        read = grant(first, pending)
    if when == "inflight":
        target, method = (api.analysis, "_tool") if analysis else (evidence_output, "collect")
        original = getattr(target, method)

        def disconnect_after_read(*args, **kwargs):
            result = original(*args, **kwargs)
            monkeypatch.setattr(target, method, original)
            remount(monkeypatch, root)
            return result

        monkeypatch.setattr(target, method, disconnect_after_read)
    else:
        remount(monkeypatch, root)
    if when == "preview":
        with pytest.raises(InputProblem):
            grant(first, pending)
        assert pending["ticket"] not in api.tickets
    elif analysis or when == "inflight":
        with pytest.raises(InputProblem):
            read()
        assert first not in (api.analysis.live if analysis else api.grants)
        if analysis:
            assert not api.store._conn.execute("SELECT 1 FROM qa_deliveries").fetchone()
    else:
        assert read()["authorized"] is False
        assert first not in api.grants

    # A fresh authorization still works against the same saved excerpt.
    assert call("resolve", id=key)["proof"]["valid"]
    second = "b" * 64
    assert phrase in str(grant(second, preview(second))())
