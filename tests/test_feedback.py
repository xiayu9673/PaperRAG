"""Cross-surface failure and recovery tests. All data is synthetic."""
import errno
import json
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from paper_rag import clipper, mcp_server, web_server
from paper_rag.config import load_config
from paper_rag.feedback import document_issue, explain
from paper_rag.indexer import DualKnowledgeEngine
from tests.clipper_support import clipper_headers
from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config


@pytest.fixture
def studio(tmp_path):
    cfg = load_config(_write_test_config(tmp_path))
    cfg.ensure_directories()
    engine = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder(),
                                 reranker=DeterministicTestReranker())
    engine.seed_primary_project_templates("survey")
    try:
        with TestClient(web_server.create_app(engine=engine)) as client:
            yield client, engine
    finally:
        engine.close()


@pytest.mark.parametrize("warning, label", [
    ("文本文件为空或仅包含空白字符。", "内容为空"),
    ("PDF 文件已加密", "需密码"),
    ("检测到 2/6 页疑似扫描图片无文字层", "扫描件"),
    ("第 4 页解析异常已跳过：synthetic-private", "部分未读取"),
    ("未能提取到可检索文本（可能为空白 PDF、纯扫描件或受加密保护）。", "未读到正文"),
])
def test_warning_classification_and_legacy_messages(warning, label):
    kind, messages = document_issue([warning])
    assert kind == label and messages
    assert "synthetic-private" not in str(messages)


def test_gap_targets_stay_in_existing_folders_of_selected_library(studio):
    client, engine = studio
    theory = engine.config.theory_dir
    parent = "01_核心理论"
    path = parent + "/建议分类"
    (theory / parent).mkdir(exist_ok=True)
    (engine.config.primary_dir / "survey" / path).mkdir(parents=True)
    ai = dict(kb="theory", sub_kb=path, title="补充文献", source="ai", suggestion_id="23-4")
    first = client.post("/api/gaps", json=ai).json()["item"]
    assert first["sub_kb"] == parent and first["status"] == "open"
    assert not (theory / path).exists()
    assert client.get("/api/gaps", params=dict(kb="theory", sub_kb=parent)).json()["gaps"] == [first]
    route = f"/api/gaps/{first['id']}"
    assert client.patch(route, json=dict(sub_kb=path, title="误改")).status_code == 400
    assert client.post("/api/gaps", json=dict(title="手工输入", sub_kb=path)).status_code == 400
    assert engine.studio_store.get_gap(first["id"]) == first
    other = dict(ai, kb="primary", project="survey", suggestion_id="23-5")
    assert client.post("/api/gaps", json=other).json()["item"]["sub_kb"] == path
    missing = dict(ai, sub_kb="不存在/建议", suggestion_id="23-6")
    assert client.post("/api/gaps", json=missing).json()["item"]["sub_kb"] == ""
    (theory / path).mkdir()
    repeated = client.post("/api/gaps", json=ai).json()["item"]
    assert repeated["already_added"] and repeated["sub_kb"] == parent
    assert client.patch(route, json=dict(sub_kb=path)).json()["item"]["sub_kb"] == path
    assert len(engine.studio_store.list_gaps()) == 3


def test_saved_files_survive_interrupted_sync(studio, monkeypatch):
    client, engine = studio

    def unavailable(*args, **kwargs):
        raise RuntimeError("raw internal exception synthetic-private")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "sync_primary", unavailable)
        result = client.post("/api/file/upload", data={"kb": "primary", "project": "survey", "auto_sync": "true"},
                             files={"files": ("note.md", b"test", "text/markdown")}).json()
    assert result["saved"] == ["note.md"] and result["sync_report"]["interrupted"]
    assert "同步中断" in result["feedback"]["message"]
    assert "synthetic-private" not in str(result)
    task = client.get("/api/tasks").json()["recent"][0]
    assert task["status"] == "attention" and task["meta"]["issues"] == result["feedback"]["issues"]
    assert "synthetic-private" not in str(task)
    assert (engine.config.primary_dir / "survey/note.md").read_text() == "test"
    retry = client.post("/api/sync", json={"kb": "primary", "project": "survey"}).json()
    assert retry["feedback"] is None and retry["report"]["primary"]["searchable_count"] == 1


def test_mixed_upload_and_other_document_failures(studio, monkeypatch):
    client, engine = studio
    (engine.config.theory_dir / "existing.docx").write_bytes(b"broken")
    original = web_server._open_unique_file_exclusive

    def write(dest, name):
        if name == "second.txt":
            raise OSError(errno.ENOSPC, "synthetic-private")
        return original(dest, name)

    monkeypatch.setattr(web_server, "_open_unique_file_exclusive", write)
    response = client.post("/api/file/upload", data={"kb": "theory", "auto_sync": "true"},
                           files=[("files", ("first.txt", b"saved")), ("files", ("second.txt", b"failed"))])
    result = response.json()
    assert result["saved"] == ["first.txt"]
    assert result["sync_report"]["saved_searchable_count"] == 1
    assert "1 份可检索" in result["feedback"]["message"]
    assert len(result["feedback"]["issues"]) == 1
    assert "磁盘空间不足" in result["feedback"]["issues"][0]["reason"]
    assert "existing.docx" not in str(result["feedback"])
    assert "synthetic-private" not in response.text
    assert not (engine.config.theory_dir / "second.txt").exists()


def test_scope_clipper_sync_to_just_saved_file(studio):
    client, engine = studio
    (engine.config.theory_dir / "other.docx").write_bytes(b"broken")
    result = client.post("/api/clipper/import", headers=clipper_headers(), json={
        "kb": "theory", "sync_mode": "inline", "auto_sync": True, "metadata": {"title": "模拟文献"},
    }).json()
    assert result["ok"] and result["sync_report"]["errors"]
    assert not result.get("sync_warning")
    assert result["sync_report"]["saved_searchable_count"] == 1


def test_download_cleanup_does_not_claim_success_or_leak_path(tmp_path, caplog):
    original = tmp_path / "synthetic-private.pdf"
    original.write_bytes(b"local example")

    def denied(path):
        raise PermissionError(str(path))

    moved, message = clipper._try_trash_source(original, True, denied)
    assert not moved and original.exists()
    assert "已保存" in message and "手动清理" in message
    assert "synthetic-private" not in message + caplog.text


def test_safe_fallbacks_for_unexpected_failures(studio, monkeypatch, caplog):
    client, engine = studio

    def fault(*args, **kwargs):
        raise RuntimeError("synthetic-private: api_key=demo http://example.invalid?token=test")

    monkeypatch.setattr(engine, "get_studio_overview", fault)
    response = client.get("/api/overview")
    assert response.status_code == 500 and response.json()["user_message"]
    assert "synthetic-private" not in response.text + caplog.text
    monkeypatch.setattr(mcp_server, "_engine", engine)
    server = mcp_server.create_server()
    tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
    payload = json.loads(tools["list_kb_overview"]())
    assert not payload["ok"] and "synthetic-private" not in str(payload)
    assert "synthetic-private" not in explain(RuntimeError("synthetic-private"), "ocr")


def test_replayed_suggestion_is_distinct_from_manual_entries(studio):
    client, engine = studio
    item = {"kb": "theory", "title": "线索", "source": "ai", "suggestion_id": "54-1"}
    first = client.post("/api/gaps", json=item)
    second = client.post("/api/gaps", json=item)
    assert first.status_code == 201 and second.status_code == 200
    assert second.json()["item"]["already_added"]
    assert first.json()["item"]["id"] == second.json()["item"]["id"]
    assert "import_key" not in first.text
    for _ in range(2):
        assert client.post("/api/gaps", json={"title": "线索"}).status_code == 201
    assert len(engine.studio_store.list_gaps()) == 3


def test_windows_launch_failure_stops_before_browser(tmp_path):
    from scripts.build_windows_app import write_windows_launchers
    _, launcher = write_windows_launchers(tmp_path)
    script = launcher.read_text(encoding="utf-16")
    retry = script.index("Do Until IsServerHealthy()")
    assert retry < script.index("If choice <> vbRetry Then WScript.Quit 1") < script.index("If browserExe <>")
    assert "工作台还没有启动" in script and "重新检查" in script
    installer = (Path(__file__).resolve().parents[1] / "install.ps1").read_text(encoding="utf-8-sig")
    assert "$_.Exception.Message" not in installer and "Stop-PaperRagSetup" in installer


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS launcher shell")
def test_mac_launch_failure_stops_before_browser(tmp_path, monkeypatch):
    from scripts import build_macos_app
    monkeypatch.setattr(build_macos_app, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(build_macos_app, "_generate_icns", lambda p: p.write_bytes(b"icon"))
    bundle = tmp_path / "test.app"
    build_macos_app.build_bundle(bundle)
    info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    if int(build_macos_app.platform.mac_ver()[0].split(".")[0]) >= 12:
        assert info["CFBundleExecutable"] == "PaperRAGDesktop"
        assert info["LSUIElement"] is False
        assert info["CFBundleIconFile"] == "AppIcon"
        desktop = bundle / "Contents/MacOS/PaperRAGDesktop"
        assert b"WebKit.framework" in subprocess.check_output(["otool", "-L", str(desktop)])
        subprocess.run(["codesign", "--verify", "--strict", str(bundle)], check=True)
    script = (bundle / "Contents/MacOS/PaperRAGStudio").read_text()
    # Exercise the generated startup control flow without starting a real service or browser.
    config = tmp_path / "config.toml"
    config.touch()
    alias = tmp_path / "链接.toml"
    alias.symlink_to(config)
    other = tmp_path / "old.toml"
    other.touch()
    bindir = tmp_path / ".venv/bin"
    bindir.mkdir(parents=True)
    (bindir / "python").symlink_to(sys.executable)
    source = script[:script.index("# Open in standalone")]
    source = source.replace("/usr/bin/curl", "fake_probe").replace("/usr/bin/osascript", "fake_dialog")
    source = source.replace("/bin/launchctl", "fake_start").replace("nohup ", "fake_start ")
    source = """
fake_probe() { printf '%s' "$RESPONSE"; }
fake_dialog() { echo 关闭; }
fake_start() { touch "$MARKER"; }
""" + source + "\necho ready\n"
    marker = tmp_path / "started"
    good = {"app": "Paper RAG Studio", "ok": True, "config_path": str(config)}
    for body, expected in [(good, 0), (dict(good, config_path=str(alias)), 0),
                           (dict(good, config_path=str(other)), 2), (dict(good, config_path=None), 2),
                           (dict(good, ok=False), 2), (dict(good, app="other"), 2),
                           ({"app":"Paper RAG Studio","ok":True}, 2), ([], 2), ("bad JSON", 2)]:
        env = {"RESPONSE": body if isinstance(body, str) else json.dumps(body), "MARKER": str(marker)}
        run = subprocess.run(["bash", "-c", source], env=env, capture_output=True, timeout=5)
        assert run.returncode == expected, (body, run.stderr)
        assert (b"ready" in run.stdout) == (expected == 0)
        assert not marker.exists()
        native = source.replace("echo 关闭", 'touch "$MARKER"')
        run = subprocess.run(["bash", "-c", native, "studio", "--ensure-backend"],
                             env=env, capture_output=True, timeout=5)
        assert run.returncode == expected and not run.stdout and not marker.exists()
    offline = source.replace("fake_probe() {", "fake_probe() { return 1; ").replace("sleep 0.2", ":")
    offline = offline.replace("echo 关闭", "echo dialog >&2; echo 关闭")
    run = subprocess.run(["bash", "-c", offline, "studio", "--ensure-backend"],
                         env=env, capture_output=True, timeout=5)
    assert run.returncode == 1 and not run.stderr, "Native recovery must not open a second dialog"


def test_mac_failed_build_keeps_installed_launcher(tmp_path, monkeypatch):
    from scripts import build_macos_app
    app = tmp_path / "Studio.app"
    app.mkdir()
    (app / "old").write_text("working")
    def fail_build(_):
        raise RuntimeError("compiler unavailable")
    monkeypatch.setattr(build_macos_app, "_build_desktop", fail_build)
    with pytest.raises(RuntimeError, match="compiler unavailable"):
        build_macos_app.build_bundle(app)
    assert (app / "old").read_text() == "working"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS desktop launcher")
def test_mac_native_desktop_and_applications_share_one_app(tmp_path, monkeypatch):
    from scripts import build_macos_app
    apps = tmp_path / "Applications"
    apps.mkdir()
    desktop = tmp_path / "Desktop"
    (desktop / build_macos_app.APP_NAME).mkdir(parents=True)

    def native_build(target):
        binary = target / "Contents/MacOS/PaperRAGDesktop"
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.touch()

    monkeypatch.setattr(build_macos_app, "build_bundle", native_build)
    for _ in range(2):
        app, link = build_macos_app.install_app_bundles(apps, tmp_path / "Fallback", desktop)
        assert link.is_symlink() and link.samefile(app)


@pytest.mark.parametrize("identity", ["same", "other", "unknown"] + ([] if sys.platform=="win32" else ["symlink"]))
def test_mac_upgrade_archives_only_verified_fallback(tmp_path, monkeypatch, identity):
    from scripts import build_macos_app as mac
    import shlex
    apps, user, desktop = [tmp_path / name for name in ("System", "User", "Desktop")]
    apps.mkdir()
    for folder in (tmp_path / "with space", tmp_path / "other"):
        folder.mkdir()
        (folder / "config.toml").touch()
    root = tmp_path/"with space"
    monkeypatch.setattr(mac, "PROJECT_ROOT", root)
    old = user/mac.APP_NAME
    folder = tmp_path/"linked" if identity == "symlink" else old
    (folder/"Contents/MacOS").mkdir(parents=True)
    if identity == "symlink":
        user.mkdir()
        old.symlink_to(folder, target_is_directory=True)
    (folder/"Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": mac.LAUNCH_AGENT_LABEL if identity != "unknown" else "other.app",
        "CFBundleExecutable": "PaperRAGDesktop"}))
    cfg = (tmp_path/"other" if identity=="other" else root)/"config.toml"
    (folder/"Contents/MacOS/PaperRAGStudio").write_text("CONFIG_PATH="+shlex.quote(str(cfg))+"\n")
    monkeypatch.setattr(mac, "build_bundle", lambda target: target.mkdir(parents=True))
    mac.install_app_bundles(apps,user,desktop)
    backups = list(user.glob(".PaperRAG-previous-*/launcher.backup"))
    if identity == "same":
        assert not old.exists() and len(backups) == 1 and (backups[0]/"Contents/Info.plist").exists()
    else:
        assert old.is_dir() and not backups
