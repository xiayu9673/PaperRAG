"""A citation can travel with a library, but the grant must not."""
import pytest

from paper_rag.config import load_config
from paper_rag.research.reading import pin
from tests.test_backup import library as library
from tests.test_backup import restore, run
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_review_pipeline import approve, post, search


@pytest.mark.parametrize("light", (False, True))
def test_citations_survive_recovery_not_grants(library, light):
    engine, client, _ = library
    s = Studio(client, engine.config)
    config_file = engine.config.config_path
    path = engine.config.theory_dir / "定义.md"
    path.write_text("只有一次试行。", encoding="utf8")
    assert not engine.sync_theory().errors
    post(client, "confirm", approve(client))
    book = s.call("research/create", title="迁移测试")["id"]
    call = connection(client, s, book)
    refs = []
    for kb, q in [("theory", "只有一次试行。"), ("primary", "青河村")]:
        h = call("search_" + kb, query=q, mode="keyword", rerank=False)["hits"][0]
        ref = dict(pin(h), quote=q)
        result = call("verify_quotes", quotes=[ref], kb=kb)["results"][0]
        assert result["verified"]
        refs.append(dict(ref, proof=result["proof"]))
    entry = call("save_research_entry", kind="claim", request_id="r1",
                 data=dict(title="跨库", statement="试行", references=refs))
    s.call("research/decision", book=book, decision="accepted", entry_id=entry["id"],
           request_id="h1", confirmed=True)
    restore(client, run(client, "create", light=light))
    assert call("get_research_brief")["authorized"] is False
    restored = Studio(client, load_config(config_file))
    other = connection(client, restored, book)
    first = other("get_research_brief")["entries"][0]
    assert first["decision"] == "accepted"
    assert {e["reason"] for e in first["issues"]} <= {"pending_index"}, first["issues"]
    if light:
        # A light archive deliberately omits the raw indexes.
        assert client.post("/api/sync", json={"kb": "all"}, headers=restored.headers).is_success
    # The replaceable confirmed index is lazily rebuilt on normal Studio search.
    assert search(client, "青河村")
    after = other("get_research_brief")["entries"][0]
    assert after["state"] == "accepted", after
    for ref in refs:
        assert other("verify_quotes", quotes=[ref], kb=ref["kb"])["verified"] == 1


@pytest.mark.parametrize("light", (False, True))
def test_restore_to_separate_install_with_originals(library, tmp_path, light):
    from contextlib import closing

    from starlette.testclient import TestClient

    from paper_rag.web_server import create_app
    from tests.test_backup import pick
    from tests.test_rag_pipeline import _write_test_config
    from tests.test_review_pipeline import make_engine

    engine, client, _ = library
    studio = Studio(client, engine.config)
    post(client, "confirm", approve(client))
    book = studio.call("research/create", title="迁移后的研究本")["id"]
    call = connection(client, studio, book)
    src = call("search_primary", query="青河村", mode="keyword", rerank=False)["hits"][0]
    q = dict(pin(src), quote="青河村")
    q["proof"] = call("verify_quotes", quotes=[q])["results"][0]["proof"]
    item = call("save_research_entry", kind="fact", request_id="x",
                data=dict(title="核地名", statement="原名", references=[q]))
    assert item["id"]
    archive = run(client, "create", light=light)
    target = tmp_path / "独立安装"
    target.mkdir()
    cfg = _write_test_config(target)
    with closing(make_engine(cfg)) as second, TestClient(
        create_app(engine=second, directory_picker_override=lambda **kw: kw["initial_dir"])
    ) as other:
        assert second.studio_store.research_library_id() != engine.studio_store.research_library_id()
        args = {}
        if light:
            args["sources"] = {
                "primary": pick(other, engine.config.primary_dir),
                "theory": pick(other, engine.config.theory_dir),
            }
        assert restore(other, archive, **args)["switched"]
        reopened = Studio(other, load_config(cfg))
        if light:
            assert other.post("/api/sync", json={"kb": "all"}, headers=reopened.headers).is_success
        assert search(other, "青河村")
        fresh = connection(other, reopened, book)
        assert fresh("verify_quotes", quotes=[q])["verified"] == 1
        assert fresh("get_research_brief")["entries"][0]["state"] == "ai_proposed"
