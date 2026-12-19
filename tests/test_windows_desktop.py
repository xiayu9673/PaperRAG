"""Cross-platform contract, fallback, packaging, and Windows native compile tests for PaperRAGDesktop.cs."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CS_SOURCE = PROJECT_ROOT / "scripts" / "PaperRAGDesktop.cs"


def _strip_cs_comments_and_strings(source: str) -> str:
    """Strip C# comments, char literals, and regular/verbatim strings for syntax guard checks."""
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        # Line comment
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        # Block comment
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                i += 1
            i += 2
            continue
        # Verbatim string @"..."
        if ch == "@" and nxt == '"':
            out.append('""')
            i += 2
            while i < n:
                if source[i] == '"':
                    if i + 1 < n and source[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        # Interpolated string $"..." -> keep the $ marker so the C# 5.0 check catches it!
        if ch == "$" and nxt == '"':
            out.append('$"')
            i += 2
            continue
        # Regular string "..."
        if ch == '"':
            out.append('""')
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if source[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        # Char literal '.'
        if ch == "'":
            out.append("''")
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if source[i] == "'":
                    i += 1
                    break
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def test_cs_source_strictly_csharp_5_compatible() -> None:
    """Ensure PaperRAGDesktop.cs avoids C# 6+ syntax so .NET Framework 4.x csc.exe compiles cleanly."""
    assert CS_SOURCE.is_file(), f"Missing {CS_SOURCE}"
    raw = CS_SOURCE.read_text(encoding="utf-8")
    stripped = _strip_cs_comments_and_strings(raw)

    forbidden_patterns = [
        (r'\$"', "C# 6 interpolated string ($...)"),
        (r"\?\.", "C# 6 null-conditional operator (?.)"),
        (r"\?\[", "C# 6 null-conditional indexer (?[)"),
        (r"\?\?=", "C# 8 null-coalescing assignment (??=)"),
        (r"\bnameof\s*\(", "C# 6 nameof()"),
        (r"\bout\s+var\b", "C# 7 inline out var"),
        (r"\busing\s+var\b", "C# 8 using declaration"),
        (r"\busing\s+static\b", "C# 6 using static"),
        (r"\bSetHighDpiMode\b", ".NET Core-only Application.SetHighDpiMode"),
    ]
    for pattern, label in forbidden_patterns:
        assert not re.search(pattern, stripped), f"PaperRAGDesktop.cs uses unsupported {label}"


def test_cs_source_security_and_macos_parity_contracts() -> None:
    """Verify native Windows shell implements all required parity, isolation, and recovery contracts."""
    src = CS_SOURCE.read_text(encoding="utf-8")

    # 1. Native taskbar icon, AppUserModelID, HiDPI, single-instance activation
    for marker in (
        "SetCurrentProcessExplicitAppUserModelID",
        "RegisterWindowMessage",
        "AllowSetForegroundWindow",
        "SetForegroundWindow",
        "SetProcessDpiAwarenessContext",
        "WM_SETICON",
        "SystemInformation.IconSize",
        "SystemInformation.SmallIconSize",
        "IsWow64Process2",
        "CoreWebView2Environment.SetLoaderDllFolderPath",
        r'"Local\\PaperRAGDesktop_"',
        "ReleaseMutex",
    ):
        assert marker in src, f"Missing native window/single-instance marker: {marker}"

    # 2. Loopback-only, proxy bypass, strict /api/health + config_path validation, C# 5.0 Task.Run<HealthStatus>
    for marker in (
        "http://127.0.0.1:{0}/api/health",
        "req.Proxy = null;",
        "req.AllowAutoRedirect = false;",
        "AdditionalBrowserArguments = \"--no-proxy-server\"",
        '"Paper RAG Studio"',
        "GetFinalPathNameByHandle",
        "HealthStatus.WrongBackend",
        "Task.Run<HealthStatus>(",
        "catch (UriFormatException)",
    ):
        assert marker in src, f"Missing health/proxy/isolation marker: {marker}"

    # Ensure EvaluateMainNavigation never allows data:text/html under allowRecoveryDocument
    main_nav_block = src.split("EvaluateMainNavigation(")[1].split("EvaluateMainNewWindow(")[0]
    assert "data:text/html" not in main_nav_block, "EvaluateMainNavigation must not allow data:text/html"

    # 3. Snapshot preview window isolation (aligned with scripts/PaperRAGDesktop.m)
    snapshot_block = src.split("class SnapshotPreviewForm")[1].split("class MainStudioForm")[0]
    for marker in (
        "IsInPrivateModeEnabled = true;",
        "IsScriptEnabled = false;",
        "AreDefaultScriptDialogsEnabled = false;",
        "AreHostObjectsAllowed = false;",
        "IsWebMessageEnabled = false;",
        "AreDevToolsEnabled = false;",
        "EvaluateSnapshotNavigation",
        "EvaluateSnapshotNewWindow",
        "IsHtmlContentType",
        "e.Cancel = true;",
    ):
        assert marker in snapshot_block, f"Missing SnapshotPreviewForm isolation guardrail: {marker}"
    frame_nav_block = snapshot_block.split("private void OnFrameNavigationStarting(")[1].split("private void OnNewWindowRequested(")[0]
    assert "e.Cancel = true;" in frame_nav_block and "https" not in frame_nav_block, (
        "SnapshotPreviewForm.OnFrameNavigationStarting must unconditionally block all subframes"
    )

    # 4. Main window downloads, reload hook, maximized-window preservation, and ProcessFailed recovery
    main_block = src.split("class MainStudioForm")[1].split("class SelfTestRunner")[0]
    for marker in (
        "window.paperRagNativeDownloads=true;",
        "window.prepareStudioReload",
        "e.GetDeferral()",
        "BeginInvoke(",
        "SaveFileDialog",
        '".zip"',
        "CoreWebView2DownloadInterruptReason.UserCanceled",
        "URL.revokeObjectURL(",
        "CoreWebView2ProcessFailedKind.BrowserProcessExited",
        "CoreWebView2ProcessFailedKind.RenderProcessExited",
        "CoreWebView2ProcessFailedKind.RenderProcessUnresponsive",
        "CoreWebView2WebErrorStatus.OperationCanceled",
    ):
        assert marker in main_block, f"Missing MainStudioForm lifecycle/download/recovery marker: {marker}"

    restore_block = main_block.split("private void RestoreAndActivate()")[1].split("ProcessCmdKey")[0]
    min_block = restore_block.split("FormWindowState.Minimized")[1].split("Show();")[0]
    assert "SW_RESTORE" in min_block, "SW_RESTORE must only be called when WindowState == Minimized"

    # 5. Chinese recovery UI copy & postMessage retry/close wiring
    assert "postMessage('retry')" in src
    assert "postMessage('close')" in src
    assert "BuildRecoveryHtml" in src
    assert "BuildLoadingHtml" in src


def test_build_windows_app_aumid_and_config_json(tmp_path: Path) -> None:
    from scripts import build_windows_app

    dir_a = tmp_path / "知识库甲"
    dir_b = tmp_path / "知识库乙"
    dir_a.mkdir()
    dir_b.mkdir()
    cfg_a = dir_a / "config.toml"
    cfg_b = dir_b / "config.toml"
    cfg_a.write_text("", encoding="utf-8")
    cfg_b.write_text("", encoding="utf-8")

    aumid_a1 = build_windows_app.compute_app_user_model_id(cfg_a)
    aumid_a2 = build_windows_app.compute_app_user_model_id(cfg_a)
    aumid_b = build_windows_app.compute_app_user_model_id(cfg_b)
    assert aumid_a1 == aumid_a2
    assert aumid_a1.startswith("PaperRAG.Studio.")
    assert aumid_a1 != aumid_b

    out_json = dir_a / "knowledge_base" / ".cache" / "win_app" / "PaperRAGDesktop.json"
    written = build_windows_app.write_desktop_config(dir_a, out_json, port=8765)
    loaded = json.loads(out_json.read_text(encoding="utf-8"))
    assert loaded == written
    assert loaded["app_name"] == "个人rag知识库"
    assert loaded["port"] == 8765
    assert loaded["app_user_model_id"] == aumid_a1
    assert loaded["config_path"] == str(cfg_a.resolve())


def test_extract_webview2_sdk_sha256_verification(tmp_path: Path, monkeypatch) -> None:
    from scripts import build_windows_app

    # Build a synthetic .nupkg zip matching mocked expected hashes
    buf = io.BytesIO()
    fake_files = {
        "core_dll": ("lib/net462/Microsoft.Web.WebView2.Core.dll", b"core-bytes"),
        "winforms_dll": ("lib/net462/Microsoft.Web.WebView2.WinForms.dll", b"winforms-bytes"),
        "loader_x64": ("runtimes/win-x64/native/WebView2Loader.dll", b"loader-x64"),
        "loader_arm64": ("runtimes/win-arm64/native/WebView2Loader.dll", b"loader-arm64"),
        "loader_x86": ("runtimes/win-x86/native/WebView2Loader.dll", b"loader-x86"),
    }
    mocked_spec = {}
    with ZipFile(buf, "w") as zf:
        for key, (member, content) in fake_files.items():
            zf.writestr(member, content)
            mocked_spec[key] = (member, hashlib.sha256(content).hexdigest())
        zf.writestr("extra/ignored.txt", b"should not be extracted")

    nupkg = buf.getvalue()
    pkg_sha = hashlib.sha256(nupkg).hexdigest()
    monkeypatch.setattr(build_windows_app, "WEBVIEW2_SDK_FILES", mocked_spec)

    # 1. Valid package extracts only whitelisted files
    sdk_dir = tmp_path / "sdk"
    extracted = build_windows_app.extract_webview2_sdk(nupkg, sdk_dir, expected_sha256=pkg_sha)
    assert set(extracted.keys()) == set(fake_files.keys())
    assert not (sdk_dir / "extra" / "ignored.txt").exists()

    # 2. Cached verified SDK loads offline without download
    loaded = build_windows_app.ensure_webview2_sdk(tmp_path, sdk_dir=sdk_dir, allow_download=False)
    assert loaded == extracted

    # 3. Tampered archive hash is rejected
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        build_windows_app.extract_webview2_sdk(nupkg + b"x", tmp_path / "bad1", expected_sha256=pkg_sha)

    # 4. Tampered DLL on disk invalidates cache
    extracted["core_dll"].write_bytes(b"corrupted")
    with pytest.raises(RuntimeError, match="download is disabled"):
        build_windows_app.ensure_webview2_sdk(tmp_path, sdk_dir=sdk_dir, allow_download=False)


def _setup_mock_win_env(tmp_path: Path, monkeypatch):
    from scripts import build_windows_app

    root = tmp_path / "PaperRAG"
    root.mkdir(parents=True)
    (root / "config.toml").write_text("", encoding="utf-8")
    (root / "scripts").mkdir()

    desktop_dir = tmp_path / "Desktop"
    appdata_dir = tmp_path / "AppData" / "Roaming"
    desktop_dir.mkdir(parents=True)
    appdata_dir.mkdir(parents=True)

    shortcuts: list[dict[str, object]] = []

    def fake_create_shortcut(**kwargs):
        shortcuts.append(kwargs)
        p = Path(kwargs["shortcut_path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("fake-lnk", encoding="utf-8")

    monkeypatch.setattr(build_windows_app.sys, "platform", "win32")
    monkeypatch.setattr(build_windows_app, "generate_ico", lambda p: (p.parent.mkdir(parents=True, exist_ok=True), p.write_bytes(b"ico"), p)[2])
    monkeypatch.setattr(build_windows_app, "resolve_windows_desktop_dir", lambda: desktop_dir)
    monkeypatch.setattr(build_windows_app, "_create_windows_shortcut", fake_create_shortcut)
    monkeypatch.setenv("APPDATA", str(appdata_dir))
    monkeypatch.delenv("PAPERRAG_WIN_COMPAT_BROWSER", raising=False)
    return root, shortcuts


def test_install_windows_shortcuts_native_and_fallbacks(tmp_path: Path, monkeypatch) -> None:
    from scripts import build_windows_app

    # Case 1: Native WebView2 shell succeeds -> Desktop & Start Menu shortcuts target PaperRAGDesktop.exe
    root, shortcuts = _setup_mock_win_env(tmp_path / "native_case", monkeypatch)
    fake_sdk_root = tmp_path / "native_case" / "fake_sdk"
    fake_sdk_files: dict[str, Path] = {}
    for key, (rel, _) in build_windows_app.WEBVIEW2_SDK_FILES.items():
        p = fake_sdk_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(f"dll-{key}".encode("utf-8"))
        fake_sdk_files[key] = p

    fake_csc = tmp_path / "native_case" / "csc.exe"
    fake_csc.write_bytes(b"MZ")

    def fake_run(cmd, **kwargs):
        out_arg = next(a for a in cmd if str(a).startswith("/out:"))
        out_exe = Path(str(out_arg)[len("/out:") :])
        out_exe.write_bytes(b"MZ-fake-webview2-exe")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(build_windows_app, "detect_webview2_runtime", lambda: "131.0.2903.51")
    monkeypatch.setattr(build_windows_app, "find_csc_compiler", lambda: fake_csc)
    monkeypatch.setattr(build_windows_app, "ensure_webview2_sdk", lambda *a, **kw: fake_sdk_files)
    monkeypatch.setattr(build_windows_app.subprocess, "run", fake_run)

    res = build_windows_app.install_windows_shortcuts(root)
    assert res["mode"] == "native"
    assert Path(res["desktop_exe"]).is_file()
    assert Path(res["desktop_config"]).is_file()
    mode_meta = json.loads((root / "knowledge_base" / ".cache" / "win_app" / "desktop_mode.json").read_text(encoding="utf-8"))
    assert mode_meta["mode"] == "native"

    desktop_sc = [s for s in shortcuts if str(s["shortcut_path"]).endswith("个人rag知识库.lnk")]
    assert len(desktop_sc) == 2
    for sc in desktop_sc:
        assert str(sc["target_path"]).endswith("PaperRAGDesktop.exe")
        assert sc["arguments"] == ""
        assert str(sc["app_user_model_id"]).startswith("PaperRAG.Studio.")

    startup_sc = [s for s in shortcuts if str(s["shortcut_path"]).endswith("PaperRAGStudioBackend.lnk")]
    assert len(startup_sc) == 1
    assert "start_backend_hidden.vbs" in str(startup_sc[0]["arguments"])

    # Case 2: Explicit --compat-browser -> shortcuts point to wscript.exe + launch_studio_windows.vbs
    root2, shortcuts2 = _setup_mock_win_env(tmp_path / "compat_flag", monkeypatch)
    res2 = build_windows_app.install_windows_shortcuts(root2, compat_browser=True)
    assert res2["mode"] == "compat"
    desktop_sc2 = [s for s in shortcuts2 if str(s["shortcut_path"]).endswith("个人rag知识库.lnk")]
    assert len(desktop_sc2) == 2
    for sc in desktop_sc2:
        assert str(sc["target_path"]).lower().endswith("wscript.exe")
        assert "launch_studio_windows.vbs" in str(sc["arguments"])

    # Case 3: Missing WebView2 Runtime -> graceful compat fallback
    root3, shortcuts3 = _setup_mock_win_env(tmp_path / "no_runtime", monkeypatch)
    monkeypatch.setattr(build_windows_app, "detect_webview2_runtime", lambda: None)
    res3 = build_windows_app.install_windows_shortcuts(root3)
    assert res3["mode"] == "compat"
    assert "WebView2 Runtime" in str(res3.get("fallback_reason", ""))
    assert any("launch_studio_windows.vbs" in str(s["arguments"]) for s in shortcuts3)

    # Case 4: csc.exe compile failure -> graceful compat fallback
    root4, shortcuts4 = _setup_mock_win_env(tmp_path / "compile_fail", monkeypatch)
    monkeypatch.setattr(build_windows_app, "detect_webview2_runtime", lambda: "131.0.2903.51")
    monkeypatch.setattr(build_windows_app, "find_csc_compiler", lambda: fake_csc)
    monkeypatch.setattr(
        build_windows_app.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="CS1001 syntax error"),
    )
    res4 = build_windows_app.install_windows_shortcuts(root4)
    assert res4["mode"] == "compat"
    assert "csc.exe compile failed" in str(res4.get("fallback_reason", ""))
    assert any("launch_studio_windows.vbs" in str(s["arguments"]) for s in shortcuts4)


def test_stage_runtime_assemblies_skips_identical_locked_dlls(tmp_path: Path, monkeypatch) -> None:
    """Upgrading while PaperRAGDesktop.exe holds locks on identical DLLs must not fail or downgrade."""
    from scripts import build_windows_app

    sdk_root = tmp_path / "sdk"
    sdk_files: dict[str, Path] = {}
    for key, (rel, _) in build_windows_app.WEBVIEW2_SDK_FILES.items():
        p = sdk_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(f"verified-dll-{key}".encode("utf-8"))
        sdk_files[key] = p

    target_dir = tmp_path / "win_app"
    build_windows_app._stage_runtime_assemblies(sdk_files, target_dir, "x64")

    # Simulate locked DLLs on disk during an in-place reinstall: shutil.copy2 would raise PermissionError.
    def deny_overwrite(src, dst):
        raise PermissionError(f"locked by running PaperRAGDesktop.exe: {dst}")

    monkeypatch.setattr(build_windows_app.shutil, "copy2", deny_overwrite)
    # Identical hashes must be skipped without calling shutil.copy2 or raising PermissionError.
    build_windows_app._stage_runtime_assemblies(sdk_files, target_dir, "x64")


def test_powershell_shortcut_and_aumid_pass_values_via_env_not_interpolation(tmp_path: Path, monkeypatch) -> None:
    """Paths with curly/single quotes must flow via subprocess env vars into fixed PowerShell scripts."""
    import base64
    import builtins
    from scripts import build_windows_app

    calls: list[dict[str, object]] = []

    def fake_run(cmd, **kwargs):
        calls.append({"cmd": cmd, "env": kwargs.get("env") or {}})
        # For shortcut creation, materialize the ASCII temp file so tmp_lnk.replace() succeeds.
        tmp_lnk = (kwargs.get("env") or {}).get("PAPERRAG_SC_TMP")
        if tmp_lnk:
            Path(tmp_lnk).write_bytes(b"fake-lnk")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    real_import = builtins.__import__

    def block_pywin32(name, *args, **kwargs):
        if name in {"pythoncom", "win32com", "win32com.shell"}:
            raise ImportError("forced PowerShell fallback for test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_pywin32)
    monkeypatch.setattr(build_windows_app.sys, "platform", "win32")
    monkeypatch.setattr(build_windows_app.subprocess, "run", fake_run)

    tricky_dir = tmp_path / "O'Brien‘s “PaperRAG” Dir"
    tricky_dir.mkdir(parents=True)
    shortcut_path = tricky_dir / "个人rag知识库.lnk"
    icon_path = tricky_dir / "AppIcon.ico"
    target_exe = tricky_dir / "PaperRAGDesktop.exe"
    aumid = "PaperRAG.Studio.0123456789abcdef"

    build_windows_app._create_windows_shortcut(
        shortcut_path=shortcut_path,
        target_path=str(target_exe),
        arguments="",
        working_dir=tricky_dir,
        icon_path=icon_path,
        description="个人rag知识库 — 测试‘引用’",
        app_user_model_id=aumid,
    )

    assert shortcut_path.is_file()
    assert len(calls) == 2
    for call in calls:
        cmd = call["cmd"]
        decoded_script = base64.b64decode(cmd[cmd.index("-EncodedCommand") + 1]).decode("utf-16-le")
        assert "O'Brien" not in decoded_script
        assert "\u2018" not in decoded_script
        assert "\u201c" not in decoded_script
        assert aumid not in decoded_script

    assert calls[0]["env"]["PAPERRAG_SC_TARGET"] == str(target_exe)
    assert calls[0]["env"]["PAPERRAG_SC_WORKDIR"] == str(tricky_dir)
    assert calls[1]["env"]["PAPERRAG_SC_PATH"] == str(shortcut_path)
    assert calls[1]["env"]["PAPERRAG_SC_AUMID"] == aumid


def test_install_ps1_webview2_and_packaging_and_ci_contracts(tmp_path: Path) -> None:
    from scripts.check_package import check_review_files
    from scripts.pack_windows_lite import build_windows_lite_zip

    # 1. install.ps1 BOM, CRLF, curly quotes, WebView2 detection, CheckOnly, CompatBrowser
    ps1_raw = (PROJECT_ROOT / "install.ps1").read_bytes()
    assert ps1_raw.startswith(b"\xef\xbb\xbf") and not ps1_raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf")
    assert b"\n" not in ps1_raw.replace(b"\r\n", b""), "install.ps1 must use CRLF line endings"
    ps1_text = ps1_raw.decode("utf-8-sig")
    for ch in ("\u201c", "\u201d", "\u2018", "\u2019", "\u201e", "\u201f"):
        assert ch not in ps1_text
    assert "$_.Exception.Message" not in ps1_text
    for marker in (
        "[switch]$CompatBrowser",
        "function Get-WebView2RuntimeVersion",
        "function Find-DotNetCsc",
        "F3017226-FE2A-4295-8BDF-00C3A9A7E4C5",
        "桌面外壳状态检查",
        "--compat-browser",
        "PaperRAGDesktop.exe",
        "desktop_mode.json",
    ):
        assert marker in ps1_text, f"install.ps1 missing marker: {marker}"

    # 2. Windows Lite package includes PaperRAGDesktop.cs and passes check_review_files
    win_zip = tmp_path / "PaperRAG_Windows_Lite.zip"
    build_windows_lite_zip(win_zip, project_root=PROJECT_ROOT, include_models=False)
    with ZipFile(win_zip, "r") as zf:
        check_review_files(zf, "PaperRAG_Windows_Lite", "Windows")
        names = set(zf.namelist())
        assert "PaperRAG_Windows_Lite/scripts/PaperRAGDesktop.cs" in names
        assert not any(n.lower().endswith((".exe", ".dll", ".vbs")) for n in names)

    # 3. CI workflow includes Windows native compile + --self-test verification and .cs text guardrail
    ci_text = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    parsed = yaml.safe_load(ci_text)
    steps = parsed["jobs"]["test"]["steps"]
    assert '".cs"' in ci_text
    win_compile_steps = [s for s in steps if "--compile-only" in str(s.get("run", ""))]
    assert len(win_compile_steps) == 1
    assert "--self-test" in str(win_compile_steps[0]["run"])


class _HealthFixtureHandler(BaseHTTPRequestHandler):
    mode = "healthy"
    config_path = ""

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        if self.path != "/api/health":
            self.send_error(404)
            return
        if self.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()
            return
        if self.mode == "wrong_app":
            payload = {"ok": True, "app": "Other Studio", "config_path": self.config_path}
        else:
            payload = {"ok": True, "app": "Paper RAG Studio", "config_path": self.config_path}
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _make_handler(mode: str, config_path: str):
    return type(
        f"_HealthHandler_{mode}",
        (_HealthFixtureHandler,),
        {"mode": mode, "config_path": config_path},
    )


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows .NET Framework 4.x csc.exe")
def test_windows_native_desktop_compile_and_selftest(tmp_path: Path) -> None:
    """Compile PaperRAGDesktop.cs with real Windows csc.exe and execute --self-test against HTTP fixtures."""
    from scripts import build_windows_app

    csc = build_windows_app.find_csc_compiler()
    if csc is None:
        pytest.skip(".NET Framework 4.x csc.exe is not available on this host")

    out_dir = tmp_path / "win_app"
    ico_path = build_windows_app.generate_ico(out_dir / "AppIcon.ico")
    allow_download = os.environ.get("GITHUB_ACTIONS", "").lower() == "true" or os.environ.get("PAPERRAG_ALLOW_NUGET_TEST") == "1"
    # Also allow reusing an already-cached SDK in repo or env without hitting the network.
    repo_sdk = PROJECT_ROOT / "knowledge_base" / ".cache" / "win_app" / "webview2_sdk" / build_windows_app.WEBVIEW2_NUGET_VERSION
    sdk_dir = repo_sdk if repo_sdk.is_dir() else None
    result = build_windows_app.build_native_desktop(
        PROJECT_ROOT,
        ico_path,
        output_dir=out_dir,
        sdk_dir=sdk_dir,
        allow_download=allow_download,
        check_runtime=False,
    )
    if result.get("mode") != "native" and not allow_download and "WebView2 SDK unavailable" in str(result.get("reason", "")):
        pytest.skip("WebView2 SDK not cached locally in offline test run")

    assert result["mode"] == "native", f"Compile failed: {result}"
    exe = Path(result["exe"])
    assert exe.is_file() and exe.stat().st_size > 10_000
    assert exe.read_bytes()[:2] == b"MZ"

    expected_cfg = tmp_path / "expected" / "config.toml"
    wrong_cfg = tmp_path / "other" / "config.toml"
    expected_cfg.parent.mkdir(parents=True)
    wrong_cfg.parent.mkdir(parents=True)
    expected_cfg.write_text("# expected\n", encoding="utf-8")
    wrong_cfg.write_text("# wrong\n", encoding="utf-8")

    ok_server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler("healthy", str(expected_cfg.resolve())))
    wrong_server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler("wrong_app", str(expected_cfg.resolve())))
    redir_server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler("redirect", str(expected_cfg.resolve())))
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (ok_server, wrong_server, redir_server)]
    for t in threads:
        t.start()
    try:
        proc = subprocess.run(
            [
                str(exe),
                "--self-test",
                "--port",
                str(ok_server.server_port),
                "--expected-config",
                str(expected_cfg),
                "--wrong-config",
                str(wrong_cfg),
                "--wrong-port",
                str(wrong_server.server_port),
                "--redirect-port",
                str(redir_server.server_port),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, f"PaperRAGDesktop.exe --self-test failed: {proc.stderr}\n{proc.stdout}"
        assert "SELF_TEST_OK" in proc.stdout
    finally:
        for s in (ok_server, wrong_server, redir_server):
            s.shutdown()
            s.server_close()
        for t in threads:
            t.join(timeout=5)


@pytest.mark.parametrize("mode", ["healthy", "wrong_app", "redirect", "wrong_path", "missing"])
def test_browser_health_guard_for_installed_project(tmp_path, mode):
    from scripts import build_windows_app as builder

    expected=tmp_path/"配置 + 工作"/"config.toml"
    expected.parent.mkdir()
    if mode != "missing":
        expected.write_text("# fixture",encoding="utf-8")
    other=tmp_path/"other.toml"
    other.write_text("# unrelated",encoding="utf-8")
    reported=other if mode=="wrong_path" else expected
    with ThreadingHTTPServer(("127.0.0.1",0),_make_handler(mode,str(reported))) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            assert builder.verify_backend(server.server_port,expected) is (mode=="healthy")
            tool=expected.parent/"scripts/build_windows_app.py"
            tool.parent.mkdir()
            tool.write_bytes(Path(builder.__file__).read_bytes())
            # VBS uses isolated Python. This check must not depend on UI or OCR packages.
            probe=subprocess.run([sys.executable,"-I","-S",str(tool),"--verify-backend",str(server.server_port)],
                                 capture_output=True,timeout=10)
            assert probe.returncode==(0 if mode=="healthy" else 2),probe.stderr
            assert not probe.stdout and not probe.stderr
        finally:
            server.shutdown()
            thread.join(5)
    _, launcher=builder.write_windows_launchers(expected.parent)
    text=launcher.read_text(encoding="utf-16")
    assert text.index("--verify-backend")<text.index("If browserExe <>")
    assert "http.Option(6) = False" in text


def test_missing_cache_offline_uses_compat_mode(tmp_path,monkeypatch):
    from scripts import build_windows_app as builder
    root,shortcuts=_setup_mock_win_env(tmp_path/"nocache",monkeypatch)
    monkeypatch.delenv("PAPERRAG_WEBVIEW2_SDK_DIR",raising=False)
    monkeypatch.setattr(builder,"detect_webview2_runtime",lambda:"158.0.0.1")
    monkeypatch.setattr(builder,"find_csc_compiler",lambda:root/"csc.exe")
    monkeypatch.setattr(builder,"_download_bytes",lambda *a,**k:pytest.fail("offline setup requested network"))
    result=builder.install_windows_shortcuts(root,allow_download=False)
    assert result["mode"]=="compat" and "SDK" in result["fallback_reason"]
    assert sum("launch_studio_windows.vbs" in s["arguments"] for s in shortcuts)==2
