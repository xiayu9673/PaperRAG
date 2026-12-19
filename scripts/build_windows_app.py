"""Build multi-resolution Windows `.ico` icon, native WebView2 desktop shell, VBS fallbacks, and shortcuts."""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import io
import json
import os
import platform
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any
from zipfile import ZipFile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_TITLE = "个人rag知识库"
PORT = 8765

# Pinned official Microsoft-signed WebView2 NuGet package (net462 + native loaders).
WEBVIEW2_NUGET_VERSION = "1.0.2903.40"
WEBVIEW2_NUGET_URL = (
    f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/"
    f"{WEBVIEW2_NUGET_VERSION}/microsoft.web.webview2.{WEBVIEW2_NUGET_VERSION}.nupkg"
)
WEBVIEW2_NUGET_SHA256 = "ef128016dd1e51c59178c827ed5b8aa3322c57afa8675d930f8109505542ad74"
WEBVIEW2_SDK_FILES: dict[str, tuple[str, str]] = {
    "core_dll": (
        "lib/net462/Microsoft.Web.WebView2.Core.dll",
        "88a3b62f45225a811cdb85df6dfd95c2bff9a0e43e3b04f813b125eaca56cc9f",
    ),
    "winforms_dll": (
        "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
        "29fc954c3fde1749817d158f3dd5ebe9efd3b3ce9708d86092fb1e9f023a1cb0",
    ),
    "loader_x64": (
        "runtimes/win-x64/native/WebView2Loader.dll",
        "462b36fd1be6ca9f7563466a89e57c41ef4a4def3e0a84fa885d203aea4a3aaf",
    ),
    "loader_arm64": (
        "runtimes/win-arm64/native/WebView2Loader.dll",
        "cb561ae4537e39bba5dd8af1f648f189d9562b1003fd110a9e889ace527fb4e8",
    ),
    "loader_x86": (
        "runtimes/win-x86/native/WebView2Loader.dll",
        "6f59ad578fde1f65c44b6935dab0901f014b5268e056b930fb34c0919f1bf4b9",
    ),
}
_WEBVIEW2_CLIENT_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


def generate_ico(dest_ico: Path) -> Path:
    """Render the unfolding-scroll vector mark to a multi-size Windows `.ico` file."""
    import pymupdf
    from PIL import Image

    size = 1024
    svg = f"""<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" fill="none" xmlns="http://www.w3.org/2000/svg">
  <rect x="76" y="76" width="872" height="872" rx="196" fill="#faf8f4" stroke="#d6d0c4" stroke-width="10"/>
  <g transform="translate(144 144) scale(23)">
    <path d="M5.4 10.6C9.1 10.3 11.0 12.6 10.8 16.8C10.6 20.6 11.8 23.4 14.9 25.2C11.0 24.6 8.5 21.5 8.3 17.2C8.2 14.0 7.3 12.0 5.4 10.6Z" fill="#3b668c"/>
    <path d="M15.0 25.2C12.5 21.0 13.8 15.6 18.3 10.8C20.2 8.7 21.6 6.4 22.0 4.0C23.7 7.1 22.7 11.0 19.8 14.5C16.7 18.1 15.2 21.5 15.6 24.9Z" fill="#b45309"/>
    <path d="M16.2 22.6C16.2 19.3 17.9 16.1 21.2 13.7C22.8 12.6 24.4 11.8 26.0 11.5C24.3 13.5 22.7 15.2 20.7 17.1C18.7 19.0 17.2 20.8 16.2 22.6Z" fill="#0f766e"/>
    <g transform="translate(21.4 22.0) rotate(-38)">
      <rect x="-5.2" y="-2.4" width="10.4" height="4.8" rx="2.4" fill="#faf8f4" stroke="#b45309" stroke-width="1.1"/>
      <ellipse cx="-3.0" cy="0" rx="1.6" ry="2.4" fill="#fef3c7" stroke="#b45309" stroke-width="1.05"/>
      <circle cx="-3.0" cy="0" r="0.6" fill="#b45309"/>
    </g>
  </g>
</svg>"""
    doc = pymupdf.open(stream=svg.encode("utf-8"), filetype="svg")
    pix = doc[0].get_pixmap(alpha=True)
    doc.close()
    img = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)
    if img.size != (size, size):
        img = img.resize((size, size), Image.Resampling.LANCZOS)
    if img.getbbox() is None:
        raise RuntimeError("Rendered SVG icon is unexpectedly blank")

    dest_ico.parent.mkdir(parents=True, exist_ok=True)
    img.save(
        str(dest_ico),
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return dest_ico


def compute_app_user_model_id(config_path: Path) -> str:
    """Compute a deterministic per-installation AppUserModelID matching PaperRAGDesktop.cs."""
    try:
        normalized = str(config_path.resolve())
    except OSError:
        normalized = str(config_path)
    digest = hashlib.sha256(normalized.strip().lower().encode("utf-8")).hexdigest()[:16]
    return f"PaperRAG.Studio.{digest}"


def detect_windows_arch() -> str:
    """Return the native Windows architecture key ('arm64', 'x64', or 'x86')."""
    env_arch = (
        os.environ.get("PROCESSOR_ARCHITEW6432")
        or os.environ.get("PROCESSOR_ARCHITECTURE")
        or platform.machine()
        or ""
    ).strip().lower()
    if "arm64" in env_arch or "aarch64" in env_arch:
        return "arm64"
    if env_arch in {"x86", "i386", "i686"}:
        return "x86"
    return "x64"


def find_csc_compiler() -> Path | None:
    """Locate Windows' built-in .NET Framework 4.x C# compiler (`csc.exe`)."""
    if not sys.platform.startswith("win"):
        return None
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidates = [
        sys_root / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe",
        sys_root / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def detect_webview2_runtime() -> str | None:
    """Return installed Evergreen WebView2 Runtime version on Windows, or None."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return None

    locations = [
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_GUID}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_GUID}"),
        (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_GUID}"),
    ]
    for hive, subkey in locations:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _ = winreg.QueryValueEx(key, "pv")
                version = str(value or "").strip()
                if version and version != "0.0.0.0":
                    return version
        except OSError:
            continue
    return None


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_verified_sdk_dir(sdk_dir: Path) -> dict[str, Path] | None:
    """Return verified SDK file paths from `sdk_dir`, or None if incomplete/tampered."""
    if not sdk_dir.is_dir():
        return None
    resolved: dict[str, Path] = {}
    for key, (rel_inside, expected_sha) in WEBVIEW2_SDK_FILES.items():
        candidate = sdk_dir / Path(rel_inside)
        if not candidate.is_file():
            return None
        if _file_sha256(candidate) != expected_sha:
            return None
        resolved[key] = candidate
    return resolved


def extract_webview2_sdk(
    nupkg_bytes: bytes,
    dest_dir: Path,
    *,
    expected_sha256: str = WEBVIEW2_NUGET_SHA256,
) -> dict[str, Path]:
    """Verify SHA-256 of the official WebView2 `.nupkg` and extract only whitelisted DLLs."""
    actual_pkg_sha = hashlib.sha256(nupkg_bytes).hexdigest()
    if actual_pkg_sha != expected_sha256:
        raise ValueError(
            f"WebView2 NuGet SHA-256 mismatch: expected {expected_sha256}, got {actual_pkg_sha}"
        )

    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted: dict[str, Path] = {}
    dest_resolved = dest_dir.resolve()
    with ZipFile(io.BytesIO(nupkg_bytes), "r") as zf:
        for key, (member_name, expected_member_sha) in WEBVIEW2_SDK_FILES.items():
            raw = zf.read(member_name)
            actual_member_sha = hashlib.sha256(raw).hexdigest()
            if actual_member_sha != expected_member_sha:
                raise ValueError(
                    f"WebView2 SDK file {member_name} SHA-256 mismatch: "
                    f"expected {expected_member_sha}, got {actual_member_sha}"
                )
            target = (dest_resolved / Path(member_name)).resolve()
            if not target.is_relative_to(dest_resolved):
                raise ValueError(f"Unsafe archive entry path: {member_name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_target = target.with_suffix(target.suffix + ".tmp")
            tmp_target.write_bytes(raw)
            tmp_target.replace(target)
            extracted[key] = target
    return extracted


def _download_bytes(url: str, timeout: int = 30) -> bytes:
    """Download HTTPS bytes using certifi CA bundle when available."""
    context = ssl.create_default_context()
    try:
        import certifi

        context = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    req = urllib.request.Request(url, headers={"User-Agent": "PaperRAG-Desktop-Builder/2.1"})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        return resp.read()


def ensure_webview2_sdk(
    cache_dir: Path,
    *,
    sdk_dir: Path | None = None,
    allow_download: bool = True,
) -> dict[str, Path]:
    """Locate verified local Microsoft.Web.WebView2 SDK assemblies, or download & cache once."""
    env_override = os.environ.get("PAPERRAG_WEBVIEW2_SDK_DIR", "").strip()
    search_dirs: list[Path] = []
    if sdk_dir is not None:
        search_dirs.append(sdk_dir)
    if env_override:
        search_dirs.append(Path(env_override))
    versioned_cache = cache_dir / "webview2_sdk" / WEBVIEW2_NUGET_VERSION
    search_dirs.append(versioned_cache)

    for candidate_dir in search_dirs:
        verified = _load_verified_sdk_dir(candidate_dir)
        if verified is not None:
            return verified

    if not allow_download:
        raise RuntimeError("WebView2 SDK cache not present and network download is disabled.")

    nupkg_bytes = _download_bytes(WEBVIEW2_NUGET_URL, timeout=30)
    return extract_webview2_sdk(nupkg_bytes, versioned_cache)


def write_desktop_config(
    project_root: Path,
    dest_json: Path,
    *,
    port: int = PORT,
    backend_vbs: Path | None = None,
    launcher_vbs: Path | None = None,
) -> dict[str, Any]:
    """Write UTF-8 JSON runtime config read by `PaperRAGDesktop.exe`."""
    resolved_root = project_root.resolve()
    config_path = resolved_root / "config.toml"
    pythonw_exe = resolved_root / ".venv" / "Scripts" / "pythonw.exe"
    python_exe = resolved_root / ".venv" / "Scripts" / "python.exe"
    chosen_python = pythonw_exe if pythonw_exe.is_file() else python_exe
    resolved_backend = backend_vbs or (resolved_root / "scripts" / "start_backend_hidden.vbs")
    resolved_launcher = launcher_vbs or (resolved_root / "scripts" / "launch_studio_windows.vbs")
    user_data_dir = dest_json.parent / "webview2_profile"

    payload: dict[str, Any] = {
        "app_name": APP_TITLE,
        "app_user_model_id": compute_app_user_model_id(config_path),
        "port": int(port),
        "project_root": str(resolved_root),
        "config_path": str(config_path),
        "backend_script": str(resolved_backend),
        "python_exe": str(chosen_python),
        "user_data_dir": str(user_data_dir),
        "compat_launcher": str(resolved_launcher),
    }
    dest_json.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=dest_json.parent, delete=False) as temp:
        temp.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    try:
        Path(temp.name).replace(dest_json)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    return payload


def _copy_if_changed(src: Path, dst: Path) -> None:
    """Copy `src` to `dst` unless `dst` already exists with identical SHA-256 (avoids locked-DLL overwrite)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and _file_sha256(dst) == _file_sha256(src):
        return
    shutil.copy2(src, dst)


def _stage_runtime_assemblies(sdk_files: dict[str, Path], target_dir: Path, arch: str) -> None:
    """Copy verified WebView2 managed and native loader DLLs beside `PaperRAGDesktop.exe`."""
    target_dir.mkdir(parents=True, exist_ok=True)
    _copy_if_changed(sdk_files["core_dll"], target_dir / "Microsoft.Web.WebView2.Core.dll")
    _copy_if_changed(sdk_files["winforms_dll"], target_dir / "Microsoft.Web.WebView2.WinForms.dll")

    loader_key = f"loader_{arch}"
    if loader_key not in sdk_files:
        loader_key = "loader_x64"
    _copy_if_changed(sdk_files[loader_key], target_dir / "WebView2Loader.dll")

    for rid, key in (("win-x64", "loader_x64"), ("win-arm64", "loader_arm64"), ("win-x86", "loader_x86")):
        rid_dir = target_dir / "runtimes" / rid / "native"
        _copy_if_changed(sdk_files[key], rid_dir / "WebView2Loader.dll")


def build_native_desktop(
    project_root: Path,
    ico_path: Path,
    *,
    output_dir: Path | None = None,
    sdk_dir: Path | None = None,
    allow_download: bool = True,
    check_runtime: bool = True,
    backend_vbs: Path | None = None,
    launcher_vbs: Path | None = None,
    port: int = PORT,
) -> dict[str, Any]:
    """Compile native `PaperRAGDesktop.exe` via Windows' built-in `.NET 4.x csc.exe`.

    Never raises on missing prerequisites or build failure; returns `{"mode": "compat", "reason": ...}`
    so callers can seamlessly fall back to the legacy Edge/Chrome VBS launcher.
    """
    if not sys.platform.startswith("win"):
        return {"mode": "compat", "reason": "non-windows host"}

    runtime_ver = detect_webview2_runtime() if check_runtime else "skipped"
    if check_runtime and not runtime_ver:
        return {"mode": "compat", "reason": "WebView2 Runtime not installed"}

    csc_exe = find_csc_compiler()
    if csc_exe is None:
        return {"mode": "compat", "reason": ".NET Framework 4.x csc.exe not found"}

    cs_source = Path(__file__).with_name("PaperRAGDesktop.cs")
    if not cs_source.is_file():
        return {"mode": "compat", "reason": f"Missing C# source: {cs_source}"}

    win_app_dir = output_dir or (project_root / "knowledge_base" / ".cache" / "win_app")
    win_app_dir.mkdir(parents=True, exist_ok=True)

    try:
        sdk_files = ensure_webview2_sdk(
            win_app_dir,
            sdk_dir=sdk_dir,
            allow_download=allow_download,
        )
    except Exception as exc:
        return {"mode": "compat", "reason": f"WebView2 SDK unavailable: {exc}"}

    arch = detect_windows_arch()
    target_exe = win_app_dir / "PaperRAGDesktop.exe"
    target_cfg = win_app_dir / "PaperRAGDesktop.json"

    try:
        with tempfile.TemporaryDirectory(dir=win_app_dir) as tmp:
            tmp_exe = Path(tmp) / "PaperRAGDesktop.exe"
            cmd = [
                str(csc_exe),
                "/nologo",
                "/utf8output",
                "/target:winexe",
                "/platform:anycpu",
                "/optimize+",
                f"/win32icon:{ico_path}",
                f"/out:{tmp_exe}",
                "/r:System.dll",
                "/r:System.Core.dll",
                "/r:System.Drawing.dll",
                "/r:System.Windows.Forms.dll",
                "/r:System.Runtime.Serialization.dll",
                "/r:System.Xml.dll",
                f"/r:{sdk_files['core_dll']}",
                f"/r:{sdk_files['winforms_dll']}",
                str(cs_source),
            ]
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creation_flags,
            )
            if res.returncode != 0 or not tmp_exe.is_file() or tmp_exe.stat().st_size == 0:
                detail = (res.stderr or res.stdout or "").strip()
                return {
                    "mode": "compat",
                    "reason": f"csc.exe compile failed (exit {res.returncode}): {detail}",
                }

            _stage_runtime_assemblies(sdk_files, win_app_dir, arch)
            if ico_path.resolve() != (win_app_dir / "AppIcon.ico").resolve():
                _copy_if_changed(ico_path, win_app_dir / "AppIcon.ico")
            try:
                tmp_exe.replace(target_exe)
            except PermissionError:
                if not target_exe.is_file() or _file_sha256(tmp_exe) != _file_sha256(target_exe):
                    return {"mode": "compat", "reason": "Close the previous desktop window and rerun setup."}
            cfg_data = write_desktop_config(
                project_root,
                target_cfg,
                port=port,
                backend_vbs=backend_vbs,
                launcher_vbs=launcher_vbs,
            )
            return {
                "mode": "native",
                "exe": target_exe,
                "config": target_cfg,
                "app_user_model_id": cfg_data["app_user_model_id"],
                "webview2_runtime": runtime_ver,
                "arch": arch,
            }
    except Exception as exc:
        return {"mode": "compat", "reason": f"Native desktop build failed: {exc}"}


def verify_backend(port: int, config_file: Path) -> bool:
    """Check the final loopback response before opening a compatibility browser.

    This path runs under the installation's python -I -S, with no proxy,
    redirects, network dependencies or exposure of the configuration contents.
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/api/health", headers={"Cache-Control": "no-store"})
        response = conn.getresponse()
        if response.status != 200:
            return False
        raw = response.read(65537)
        if len(raw) > 65536:
            return False
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("ok") is not True or data.get("app") != "Paper RAG Studio":
            return False
        actual = data.get("config_path")
        return (isinstance(actual, str) and Path(actual).is_absolute() and config_file.is_file()
                and config_file.resolve(strict=True) == Path(actual).resolve(strict=True))
    except (OSError, ValueError, http.client.HTTPException, RuntimeError):
        return False
    finally:
        conn.close()


def write_windows_launchers(project_root: Path) -> tuple[Path, Path]:
    """Write silent VBScript wrappers for starting backend & standalone app window."""
    scripts_dir = project_root / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)

    pythonw_exe = project_root / ".venv" / "Scripts" / "pythonw.exe"
    python_exe = project_root / ".venv" / "Scripts" / "python.exe"
    config_file = project_root / "config.toml"
    log_dir = project_root / "knowledge_base" / ".index"
    profile_dir = project_root / "knowledge_base" / ".cache" / "edge_chrome_app_profile"

    backend_vbs = scripts_dir / "start_backend_hidden.vbs"
    backend_vbs.write_text(
        f'''Option Explicit
Dim shell, fso, pyExe, cmd, cfgPath, logDir
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

logDir = "{str(log_dir)}"
If Not fso.FolderExists(logDir) Then
  shell.Run "cmd /c mkdir """ & logDir & """", 0, True
End If

If fso.FileExists("{str(pythonw_exe)}") Then
  pyExe = "{str(pythonw_exe)}"
Else
  pyExe = "{str(python_exe)}"
End If

cfgPath = "{str(config_file)}"
shell.Environment("Process")("PAPER_RAG_CONFIG") = cfgPath
shell.Environment("Process")("HF_HUB_OFFLINE") = "1"
shell.Environment("Process")("HF_HUB_DISABLE_PROGRESS_BARS") = "1"
shell.Environment("Process")("HF_HUB_DISABLE_XET") = "1"
shell.Environment("Process")("PYTHONUTF8") = "1"

shell.CurrentDirectory = "{str(project_root)}"
cmd = """" & pyExe & """ -m paper_rag.web_server --host 127.0.0.1 --port {PORT} --config """ & cfgPath & """"
shell.Run cmd, 0, False
''',
        encoding="utf-16",
    )

    launcher_vbs = scripts_dir / "launch_studio_windows.vbs"
    launcher_vbs.write_text(
        f'''Option Explicit
Dim shell, fso, url, healthUrl, i, http, backendScript, profileDir
Dim edgeCands, chromeCands, c, browserExe, args, choice, probe, valid
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

url = "http://127.0.0.1:{PORT}"
healthUrl = url & "/api/health"
backendScript = "{str(backend_vbs)}"
profileDir = "{str(profile_dir)}"

Function IsServerHealthy()
  On Error Resume Next
  Set http = CreateObject("WinHttp.WinHttpRequest.5.1")
  http.setProxy 1
  http.Option(6) = False
  http.setTimeouts 400, 400, 400, 600
  http.open "GET", healthUrl, False
  http.send
  IsServerHealthy = False
  If Err.Number = 0 Then
    If http.Status = 200 And InStr(http.responseText, "Paper RAG Studio") > 0 Then
      If Err.Number = 0 Then IsServerHealthy = True
    End If
  End If
  Err.Clear
End Function

If Not IsServerHealthy() Then
  If WScript.Arguments.Named.Exists("quiet") Then WScript.Quit 1
  If Not fso.FileExists(backendScript) Or Not fso.FileExists("{str(python_exe)}") Then
    MsgBox "找不到工作台的启动文件。请确认安装文件夹没有被移动，再运行双击安装程序。", vbExclamation, "个人rag知识库"
    WScript.Quit 1
  End If
  shell.Run "wscript.exe """ & backendScript & """", 0, False
  For i = 1 To 40
    WScript.Sleep 300
    If IsServerHealthy() Then Exit For
  Next
End If

Do Until IsServerHealthy()
  choice = MsgBox("工作台还没有启动。请稍等片刻，点「重试」重新检查。" & vbCrLf & _
      "如果仍未启动，请关闭其他版本的工作台，检查磁盘空间后重新运行安装程序。", _
      vbRetryCancel + vbExclamation, "个人rag知识库")
  If choice <> vbRetry Then WScript.Quit 1
  WScript.Sleep 1000
Loop

probe = """{str(python_exe)}"" -I -S ""{str(scripts_dir / 'build_windows_app.py')}"" --verify-backend {PORT}"
valid = False
On Error Resume Next
If shell.Run(probe, 0, True) = 0 Then
  If Err.Number = 0 Then valid = True
End If
On Error GoTo 0
If Not valid Then
  If WScript.Arguments.Named.Exists("quiet") Then WScript.Quit 2
  MsgBox "无法确认当前后台连接的是这份知识库。请先关闭其他安装目录的后台，再重新打开。", vbExclamation, "个人rag知识库"
  WScript.Quit 2
End If

If Not fso.FolderExists(profileDir) Then
  shell.Run "cmd /c mkdir """ & profileDir & """", 0, True
End If

edgeCands = Array( _
  shell.ExpandEnvironmentStrings("%ProgramFiles(x86)%\\Microsoft\\Edge\\Application\\msedge.exe"), _
  shell.ExpandEnvironmentStrings("%ProgramFiles%\\Microsoft\\Edge\\Application\\msedge.exe"), _
  shell.ExpandEnvironmentStrings("%LocalAppData%\\Microsoft\\Edge\\Application\\msedge.exe") _
)
chromeCands = Array( _
  shell.ExpandEnvironmentStrings("%ProgramFiles%\\Google\\Chrome\\Application\\chrome.exe"), _
  shell.ExpandEnvironmentStrings("%ProgramFiles(x86)%\\Google\\Chrome\\Application\\chrome.exe"), _
  shell.ExpandEnvironmentStrings("%LocalAppData%\\Google\\Chrome\\Application\\chrome.exe") _
)

browserExe = ""
For Each c In edgeCands
  If fso.FileExists(c) Then
    browserExe = c
    Exit For
  End If
Next
If browserExe = "" Then
  For Each c In chromeCands
    If fso.FileExists(c) Then
      browserExe = c
      Exit For
    End If
  Next
End If

If browserExe <> "" Then
  args = "--user-data-dir=""" & profileDir & """ --app=" & url & " --window-size=1360,880 --no-first-run --no-default-browser-check --disable-session-crashed-bubble --disable-sync --disable-signin-interception"
  If LCase(fso.GetFileName(browserExe)) = "msedge.exe" Then
    args = args & " --disable-features=msImplicitSignin"
  End If
  shell.Run """" & browserExe & """ " & args, 1, False
Else
  shell.Run url, 1, False
End If
''',
        encoding="utf-16",
    )
    return backend_vbs, launcher_vbs


def _try_set_shortcut_aumid_pywin32(shortcut: Any, app_user_model_id: str) -> None:
    """Best-effort set System.AppUserModel.ID on a pywin32 IShellLink COM object."""
    if not app_user_model_id:
        return
    try:
        from win32com.propsys import propsys, pscon  # type: ignore[import-not-found]

        store = shortcut.QueryInterface(propsys.IID_IPropertyStore)
        store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(app_user_model_id))
        store.Commit()
    except Exception:
        pass


_PS_SET_AUMID_SCRIPT = (
    "try { "
    "$code = @'\n"
    "using System;\n"
    "using System.Runtime.InteropServices;\n"
    "public static class PaperRagShortcutAumid {\n"
    "  [StructLayout(LayoutKind.Sequential, Pack = 4)]\n"
    "  public struct PROPERTYKEY { public Guid fmtid; public uint pid; }\n"
    "  [StructLayout(LayoutKind.Sequential)]\n"
    "  public struct PROPVARIANT {\n"
    "    public ushort vt;\n"
    "    public ushort wReserved1;\n"
    "    public ushort wReserved2;\n"
    "    public ushort wReserved3;\n"
    "    public IntPtr ptr;\n"
    "    public IntPtr ptr2;\n"
    "  }\n"
    "  [ComImport, Guid(\"00021401-0000-0000-C000-000000000046\")]\n"
    "  private class CShellLink {}\n"
    "  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid(\"0000010b-0000-0000-C000-000000000046\")]\n"
    "  private interface IPersistFile {\n"
    "    void GetClassID(out Guid pClassID);\n"
    "    [PreserveSig] int IsDirty();\n"
    "    void Load([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, uint dwMode);\n"
    "    void Save([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, [MarshalAs(UnmanagedType.Bool)] bool fRemember);\n"
    "    void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string pszFileName);\n"
    "    void GetCurFile([MarshalAs(UnmanagedType.LPWStr)] out string ppszFileName);\n"
    "  }\n"
    "  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid(\"886d8eeb-8cf2-4446-8d02-cdba1dbdcf99\")]\n"
    "  private interface IPropertyStore {\n"
    "    uint GetCount(out uint cProps);\n"
    "    uint GetAt(uint iProp, out PROPERTYKEY pkey);\n"
    "    uint GetValue(ref PROPERTYKEY key, out PROPVARIANT pv);\n"
    "    uint SetValue(ref PROPERTYKEY key, ref PROPVARIANT pv);\n"
    "    uint Commit();\n"
    "  }\n"
    "  [DllImport(\"ole32.dll\")]\n"
    "  private static extern int PropVariantClear(ref PROPVARIANT pvar);\n"
    "  public static void Apply(string lnkPath, string aumid) {\n"
    "    object link = new CShellLink();\n"
    "    try {\n"
    "      IPersistFile pf = (IPersistFile)link;\n"
    "      pf.Load(lnkPath, 2);\n"
    "      IPropertyStore store = (IPropertyStore)link;\n"
    "      PROPERTYKEY key = new PROPERTYKEY { fmtid = new Guid(\"9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3\"), pid = 5 };\n"
    "      PROPVARIANT pv = new PROPVARIANT { vt = 31, ptr = Marshal.StringToCoTaskMemUni(aumid) };\n"
    "      try {\n"
    "        store.SetValue(ref key, ref pv);\n"
    "        store.Commit();\n"
    "        pf.Save(lnkPath, true);\n"
    "      } finally {\n"
    "        PropVariantClear(ref pv);\n"
    "      }\n"
    "    } finally {\n"
    "      Marshal.FinalReleaseComObject(link);\n"
    "    }\n"
    "  }\n"
    "}\n"
    "'@; "
    "Add-Type -TypeDefinition $code -ErrorAction Stop; "
    "[PaperRagShortcutAumid]::Apply($env:PAPERRAG_SC_PATH, $env:PAPERRAG_SC_AUMID); "
    "} catch { }"
)

_PS_CREATE_SHORTCUT_SCRIPT = (
    "$ws = New-Object -ComObject WScript.Shell; "
    "$sc = $ws.CreateShortcut($env:PAPERRAG_SC_TMP); "
    "$sc.TargetPath = $env:PAPERRAG_SC_TARGET; "
    "$sc.Arguments = $env:PAPERRAG_SC_ARGS; "
    "$sc.WorkingDirectory = $env:PAPERRAG_SC_WORKDIR; "
    "$sc.IconLocation = ($env:PAPERRAG_SC_ICON + ',0'); "
    "$sc.Description = $env:PAPERRAG_SC_DESC; "
    "$sc.Save()"
)


def _try_set_shortcut_aumid_powershell(shortcut_path: Path, app_user_model_id: str) -> None:
    """Best-effort set System.AppUserModel.ID on an existing `.lnk` using static PowerShell + env vars."""
    if not app_user_model_id or not sys.platform.startswith("win"):
        return
    encoded_cmd = base64.b64encode(_PS_SET_AUMID_SCRIPT.encode("utf-16-le")).decode("ascii")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(
        ["powershell", "-NoProfile", "-EncodedCommand", encoded_cmd],
        env={
            **os.environ,
            "PAPERRAG_SC_PATH": str(shortcut_path),
            "PAPERRAG_SC_AUMID": str(app_user_model_id),
        },
        check=False,
        capture_output=True,
        creationflags=creation_flags,
    )


def _create_windows_shortcut(
    *,
    shortcut_path: Path,
    target_path: str,
    arguments: str,
    working_dir: Path,
    icon_path: Path,
    description: str,
    app_user_model_id: str = "",
) -> None:
    shortcut_path.parent.mkdir(parents=True, exist_ok=True)

    # Prefer native Unicode COM IShellLinkW + IPersistFile via pywin32 so Chinese
    # shortcut names and Chinese paths work on English & non-Chinese Windows locales.
    try:
        import pythoncom  # type: ignore[import-not-found]
        from win32com.shell import shell as win32_shell  # type: ignore[import-not-found]

        shortcut = pythoncom.CoCreateInstance(
            win32_shell.CLSID_ShellLink,
            None,
            pythoncom.CLSCTX_INPROC_SERVER,
            win32_shell.IID_IShellLink,
        )
        shortcut.SetPath(str(target_path))
        shortcut.SetArguments(str(arguments))
        shortcut.SetWorkingDirectory(str(working_dir))
        shortcut.SetIconLocation(str(icon_path), 0)
        shortcut.SetDescription(str(description))
        _try_set_shortcut_aumid_pywin32(shortcut, app_user_model_id)
        persist = shortcut.QueryInterface(pythoncom.IID_IPersistFile)
        persist.Save(str(shortcut_path), 0)
        return
    except ImportError:
        pass

    # Fallback: WScript.Shell converts non-ASCII .lnk filenames via system ANSI codepage
    # (turning Chinese into `???.lnk` on English Windows), so save to an ASCII temp file
    # and rename using Unicode-safe Path.replace(). Pass all dynamic values via env vars
    # so single quotes and PowerShell 5.1 curly quotes can never break script parsing.
    tmp_lnk = shortcut_path.parent / f"_paperrag_tmp_{os.getpid()}.lnk"
    encoded_cmd = base64.b64encode(_PS_CREATE_SHORTCUT_SCRIPT.encode("utf-16-le")).decode("ascii")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        ["powershell", "-NoProfile", "-EncodedCommand", encoded_cmd],
        env={
            **os.environ,
            "PAPERRAG_SC_TMP": str(tmp_lnk),
            "PAPERRAG_SC_TARGET": str(target_path),
            "PAPERRAG_SC_ARGS": str(arguments),
            "PAPERRAG_SC_WORKDIR": str(working_dir),
            "PAPERRAG_SC_ICON": str(icon_path),
            "PAPERRAG_SC_DESC": str(description),
        },
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creation_flags,
    )
    if res.returncode != 0:
        tmp_lnk.unlink(missing_ok=True)
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(
            f"CreateShortcut failed for {shortcut_path} (exit {res.returncode}): {detail}"
        )
    tmp_lnk.replace(shortcut_path)
    if app_user_model_id:
        _try_set_shortcut_aumid_powershell(shortcut_path, app_user_model_id)


def resolve_windows_desktop_dir() -> Path:
    """Resolve the real Windows Desktop path via SHGetKnownFolderPath(FOLDERID_Desktop).

    Handles OneDrive-redirected Desktop folders cleanly and falls back to `Path.home() / 'Desktop'`.
    """
    fallback = Path.home() / "Desktop"
    if not sys.platform.startswith("win"):
        return fallback
    try:
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_uint32),
                ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        # FOLDERID_Desktop: {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
        folder_id_desktop = _GUID(
            0xB4BFCC3A,
            0xDB2C,
            0x424C,
            (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41),
        )
        path_ptr = ctypes.c_void_p()
        sh_get = ctypes.windll.shell32.SHGetKnownFolderPath
        sh_get.argtypes = [
            ctypes.POINTER(_GUID),
            wintypes.DWORD,
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        sh_get.restype = ctypes.c_long
        hr = sh_get(ctypes.byref(folder_id_desktop), 0, None, ctypes.byref(path_ptr))
        try:
            if hr == 0 and path_ptr.value:
                resolved = ctypes.wstring_at(path_ptr.value)
                if resolved:
                    return Path(resolved)
        finally:
            if path_ptr.value:
                co_free = ctypes.windll.ole32.CoTaskMemFree
                co_free.argtypes = [ctypes.c_void_p]
                co_free(path_ptr.value)
    except Exception:
        pass
    return fallback


def install_windows_shortcuts(
    project_root: Path = PROJECT_ROOT,
    *,
    compat_browser: bool = False,
    sdk_dir: Path | None = None,
    allow_download: bool = True,
) -> dict[str, Any]:
    """Generate icon, native WebView2 shell (with VBS fallback), and Windows shortcuts."""
    win_app_dir = project_root / "knowledge_base" / ".cache" / "win_app"
    ico_path = generate_ico(win_app_dir / "AppIcon.ico")
    backend_vbs, launcher_vbs = write_windows_launchers(project_root)

    force_compat = compat_browser or os.environ.get("PAPERRAG_WIN_COMPAT_BROWSER", "").strip() == "1"
    if not sys.platform.startswith("win"):
        return {
            "ico": ico_path,
            "backend_vbs": backend_vbs,
            "launcher_vbs": launcher_vbs,
            "mode": "compat",
        }

    native_info: dict[str, Any]
    if force_compat:
        native_info = {"mode": "compat", "reason": "requested --compat-browser"}
    else:
        native_info = build_native_desktop(
            project_root,
            ico_path,
            output_dir=win_app_dir,
            sdk_dir=sdk_dir,
            allow_download=allow_download,
            backend_vbs=backend_vbs,
            launcher_vbs=launcher_vbs,
        )

    desktop_lnk = resolve_windows_desktop_dir() / f"{APP_TITLE}.lnk"
    appdata = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    start_menu_lnk = (
        appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_TITLE}.lnk"
    )
    startup_lnk = (
        appdata
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / "PaperRAGStudioBackend.lnk"
    )

    wscript_exe = str(
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wscript.exe"
    )

    if native_info.get("mode") == "native":
        entry_target = str(native_info["exe"])
        entry_args = ""
        entry_aumid = str(native_info.get("app_user_model_id", ""))
    else:
        entry_target = wscript_exe
        entry_args = f'"{launcher_vbs}"'
        entry_aumid = ""

    for sc_path in (desktop_lnk, start_menu_lnk):
        _create_windows_shortcut(
            shortcut_path=sc_path,
            target_path=entry_target,
            arguments=entry_args,
            working_dir=project_root,
            icon_path=ico_path,
            description=f"{APP_TITLE} — 本地双学术知识库桌面工作台",
            app_user_model_id=entry_aumid,
        )

    _create_windows_shortcut(
        shortcut_path=startup_lnk,
        target_path=wscript_exe,
        arguments=f'"{backend_vbs}"',
        working_dir=project_root,
        icon_path=ico_path,
        description=f"{APP_TITLE} 后台本地服务自启",
    )

    mode_meta = {
        "mode": native_info.get("mode", "compat"),
        "entry_target": entry_target,
        "app_user_model_id": entry_aumid,
        "fallback_reason": native_info.get("reason", ""),
    }
    (win_app_dir / "desktop_mode.json").write_text(
        json.dumps(mode_meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    result: dict[str, Any] = {
        "mode": native_info.get("mode", "compat"),
        "ico": ico_path,
        "backend_vbs": backend_vbs,
        "launcher_vbs": launcher_vbs,
        "desktop_lnk": desktop_lnk,
        "start_menu_lnk": start_menu_lnk,
        "startup_lnk": startup_lnk,
    }
    if native_info.get("mode") == "native":
        result["desktop_exe"] = native_info["exe"]
        result["desktop_config"] = native_info["config"]
        result["app_user_model_id"] = entry_aumid
    else:
        result["fallback_reason"] = native_info.get("reason", "")
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build Windows app icon, WebView2 desktop shell & shortcuts")
    parser.add_argument(
        "--ico-only",
        default="",
        help="Only generate the .ico icon to the specified path (useful in CI / cross-platform tests).",
    )
    parser.add_argument(
        "--compile-only",
        default="",
        help="Compile PaperRAGDesktop.exe into the given output directory without modifying shortcuts.",
    )
    parser.add_argument(
        "--compat-browser",
        action="store_true",
        help="Skip native WebView2 shell and point shortcuts to the legacy Edge/Chrome VBS launcher.",
    )
    parser.add_argument(
        "--webview2-sdk-dir",
        default="",
        help="Optional pre-cached directory containing verified Microsoft.Web.WebView2 SDK assemblies.",
    )
    parser.add_argument(
        "--no-download",
        action="store_true",
        help="Do not download Microsoft.Web.WebView2 NuGet package if not already cached.",
    )
    parser.add_argument("--verify-backend", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.verify_backend is not None:
        ok = verify_backend(args.verify_backend, PROJECT_ROOT / "config.toml")
        raise SystemExit(0 if ok else 2)


    if args.ico_only:
        out = generate_ico(Path(args.ico_only).expanduser().resolve())
        print(f"Generated ICO: {out}")
        return

    sdk_dir = Path(args.webview2_sdk_dir).expanduser().resolve() if args.webview2_sdk_dir else None
    if args.compile_only:
        out_dir = Path(args.compile_only).expanduser().resolve()
        ico = generate_ico(out_dir / "AppIcon.ico")
        res = build_native_desktop(
            PROJECT_ROOT,
            ico,
            output_dir=out_dir,
            sdk_dir=sdk_dir,
            allow_download=not args.no_download,
            check_runtime=False,
        )
        if res.get("mode") != "native":
            raise SystemExit(f"Native WebView2 compile failed: {res.get('reason', 'unknown error')}")
        print(f"Compiled native desktop shell: {res['exe']}")
        return

    created = install_windows_shortcuts(
        PROJECT_ROOT,
        compat_browser=args.compat_browser,
        sdk_dir=sdk_dir,
        allow_download=not args.no_download,
    )
    for k, v in created.items():
        print(f"Installed {k}: {v}")


if __name__ == "__main__":
    main()
