"""Personal configuration, pressure and latency controls. No model downloads."""

import threading
import time
import tomllib
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from paper_rag import backup, config, embedder, model_loading, resources
from paper_rag.feedback import InputProblem
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.reranker import LocalReranker
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config

URL = "/api/settings/performance"


@pytest.fixture
def runtime(tmp_path):
    path = _write_test_config(tmp_path)
    text = path.read_text().replace("idle_unload_seconds = 900", "idle_unload_seconds = 0", 1)
    if "[reranker]" in text:
        text = text.replace("idle_unload_seconds = 900", "idle_unload_seconds = 217")
    else:
        text += "\n[reranker]\nidle_unload_seconds = 217\n"
    path.write_text(text + "\n[other]\nsecret = 'local-test'\n")
    with closing(DualKnowledgeEngine(config.load_config(path))) as engine:
        yield engine


def test_restore_custom_timers_after_new_instance_and_partial_change(runtime):
    e = runtime
    path = e.config.config_path
    old = tomllib.loads(path.read_text())
    original = [e.config.embedding.idle_unload_seconds, e.config.reranker.idle_unload_seconds]
    assert original[0] == 0 and original[1] != 0
    with closing(DualKnowledgeEngine(config.load_config(path))) as second:
        for profile, seconds in config.RESIDENCY_SECONDS.items():
            report = model_loading.manage(e, dict(action="save", changes=dict(residency=profile)))
            assert report["residency"] == profile
            assert report["configured"] == original
            assert report["reranker"]["timeout"] == report["embedding"]["timeout"] == seconds
            second.reload_config_if_changed()
            assert second.embedder.residency()["timeout"] == seconds
            assert not second.embedder.is_loaded
        config.set_performance(path, {"long_recall": "chapters"})
        config.set_performance(path, {"residency": "configured"})
        for server in [e, second]:
            r = model_loading.manage(server, dict(action="status"))
            assert [r["embedding"]["timeout"], r["reranker"]["timeout"]] == original
            assert r["long_recall"] == server.theory_store.retrieval_cfg.long_recall == "chapters"
        updated = tomllib.loads(path.read_text())
        assert updated.pop("performance") == dict(long_recall="chapters", residency="configured")
        assert updated == old


def test_preload_only_cache_and_explicit_release(runtime, monkeypatch):
    e = runtime
    config.set_reranker_enabled(e.config.config_path, False)
    monkeypatch.setattr(resources, "memory_pressure", lambda: False)
    state = dict(qwen=False, bge=True)
    monkeypatch.setattr(model_loading, "default_cache_status", lambda folder: state)
    seen = []

    def load(*args, cached_only=False, **kw):
        assert cached_only
        seen.append("embed")
        return object()

    def load_rr(*args, cached_only=False, **kw):
        assert cached_only
        seen.append("rerank")
        return object()

    monkeypatch.setattr(embedder, "_Qwen3OnnxBackend", load)
    monkeypatch.setattr(LocalReranker, "_load_backend", load_rr)

    def request(op):
        return model_loading.manage(e, dict(action=op))

    assert not request("warm")["embedding"]["loaded"]
    assert not seen
    state["qwen"] = True
    assert request("warm")["embedding"]["loaded"]
    assert not request("warm")["reranker"]["loaded"]
    assert seen == ["embed"]
    config.set_reranker_enabled(e.config.config_path, True)
    assert request("warm")["reranker"]["loaded"]
    assert seen == ["embed", "rerank"]
    result = request("release")
    assert not result["embedding"]["loaded"] and not result["reranker"]["loaded"]
    monkeypatch.setattr(resources, "memory_pressure", lambda: True)
    with pytest.raises(InputProblem):
        request("warm")
    assert len(seen) == 2


@pytest.mark.parametrize("model", [LocalReranker, embedder.LocalEmbedder])
def test_busy_model_and_cancelled_timer_owner(model, monkeypatch):
    m = model(idle_unload_seconds=900)
    monkeypatch.setattr(resources, "memory_pressure", lambda: True)
    done = threading.Event()
    try:
        with m._lock:
            m._model = object()
            m._last_used_at = time.monotonic() - 15
            m._schedule_idle_check()
            old = m._timer
            m.update_idle_unload_seconds(3600)
            current = m._timer
            assert old is not current
            m._maybe_unload(old)
            assert m._timer is current and m.is_loaded
            t = threading.Thread(target=lambda: (m._maybe_unload(current), done.set()))
            t.start()
            assert not done.wait(0.04)
            assert m.is_loaded
            m._last_used_at = time.monotonic()
        t.join(2)
        assert done.is_set() and m.is_loaded
        m._last_used_at -= 15
        m._maybe_unload()
        assert not m.is_loaded and m.release_reason == "pressure"
        m._model = object()
        m.update_idle_unload_seconds(0)
        m._maybe_unload()
        assert m.is_loaded and not m._timer
        m.update_idle_unload_seconds(1)
        m._maybe_unload()
        assert not m.is_loaded and m.release_reason == "idle"
    finally:
        m.unload()


def test_studio_performance_scoped_and_whitelisted(runtime):
    e = runtime
    path = e.config.config_path
    before = path.read_bytes()
    hdr = {"X-PaperRAG-Library": backup.workspace(e.config)}
    with TestClient(create_app(engine=e)) as client:
        assert client.get(URL).status_code == 409
        assert client.post(URL, json={"action": "warm"}).status_code == 409
        for body in (
            {},
            {"action": "save", "changes": {}},
            {"action": "save", "changes": {"residency": 0}},
            {"action": "save", "changes": {"residency": "custom", "other": True}},
            {"action": "warm", "url": "https://example.invalid"},
            {"action": "save", "changes": {"long_recall": "all"}},
            {"action": "reset-all"},
        ):
            response = client.post(URL, json=body, headers=hdr)
            assert response.status_code == 400, response.text
        assert before == path.read_bytes()
        assert "local-test" not in client.get(URL, headers=hdr).text
        saved = client.post(URL, json=dict(action="save", changes=dict(residency="writing30")), headers=hdr)
        assert saved.json()["embedding"]["timeout"] == 1800
        assert client.post(URL, json=dict(action="release"), headers=hdr).is_success
        assert client.get(URL, headers=hdr).json()["residency"] == "writing30"
