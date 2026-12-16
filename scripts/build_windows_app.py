"""Build multi-resolution Windows `.ico` icon, hidden launchers, and Desktop/Startup shortcuts."""

from __future__ import annotations

import argparse
import base64
import os
import subprocess
import sys
from pathlib import Path

import pymupdf
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_TITLE = "个人rag知识库"
PORT = 8765


def generate_ico(dest_ico: Path) -> Path:
    """Render the unfolding-scroll vector mark to a multi-size Windows `.ico` file."""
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


def write_windows_launchers(project_root: Path) -> tuple[Path, Path]:
    """Write silent VBScript wrappers for starting backend & standalone app window."""
    scripts_dir = project_root / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)

    pythonw_exe = project_root / ".venv" / "Scripts" / "pythonw.exe"
    python_exe = project_root / ".venv" / "Scripts" / "python.exe"
    config_file = project_root / "config.toml"
    log_dir = project_root / "knowledge_base" / ".index"
    log_file = log_dir / "studio.log"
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
Dim edgeCands, chromeCands, c, browserExe, args, choice
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

url = "http://127.0.0.1:{PORT}"
healthUrl = url & "/api/health"
backendScript = "{str(backend_vbs)}"
profileDir = "{str(profile_dir)}"

Function IsServerHealthy()
  On Error Resume Next
  Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")
  http.setProxy 1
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


def _create_windows_shortcut(
    *,
    shortcut_path: Path,
    target_path: str,
    arguments: str,
    working_dir: Path,
    icon_path: Path,
    description: str,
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
        persist = shortcut.QueryInterface(pythoncom.IID_IPersistFile)
        persist.Save(str(shortcut_path), 0)
        return
    except ImportError:
        pass

    # Fallback: WScript.Shell converts non-ASCII .lnk filenames via system ANSI codepage
    # (turning Chinese into `???.lnk` on English Windows), so save to an ASCII temp file
    # and rename using Unicode-safe Path.replace().
    tmp_lnk = shortcut_path.parent / f"_paperrag_tmp_{os.getpid()}.lnk"
    esc = lambda s: s.replace("'", "''")
    ps_cmd = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{esc(str(tmp_lnk))}'); "
        f"$sc.TargetPath = '{esc(target_path)}'; "
        f"$sc.Arguments = '{esc(arguments)}'; "
        f"$sc.WorkingDirectory = '{esc(str(working_dir))}'; "
        f"$sc.IconLocation = '{esc(str(icon_path))},0'; "
        f"$sc.Description = '{esc(description)}'; "
        "$sc.Save()"
    )
    encoded_cmd = base64.b64encode(ps_cmd.encode("utf-16-le")).decode("ascii")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        ["powershell", "-NoProfile", "-EncodedCommand", encoded_cmd],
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


def install_windows_shortcuts(project_root: Path = PROJECT_ROOT) -> dict[str, Path]:
    """Generate icon, silent VBS launchers, Desktop/Start Menu/Startup shortcuts on Windows."""
    ico_path = generate_ico(project_root / "knowledge_base" / ".cache" / "win_app" / "AppIcon.ico")
    backend_vbs, launcher_vbs = write_windows_launchers(project_root)
    if not sys.platform.startswith("win"):
        return {"ico": ico_path, "backend_vbs": backend_vbs, "launcher_vbs": launcher_vbs}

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

    for sc_path in (desktop_lnk, start_menu_lnk):
        _create_windows_shortcut(
            shortcut_path=sc_path,
            target_path=wscript_exe,
            arguments=f'"{launcher_vbs}"',
            working_dir=project_root,
            icon_path=ico_path,
            description=f"{APP_TITLE} — 本地双学术知识库桌面工作台",
        )

    _create_windows_shortcut(
        shortcut_path=startup_lnk,
        target_path=wscript_exe,
        arguments=f'"{backend_vbs}"',
        working_dir=project_root,
        icon_path=ico_path,
        description=f"{APP_TITLE} 后台本地服务自启",
    )
    return {
        "ico": ico_path,
        "backend_vbs": backend_vbs,
        "launcher_vbs": launcher_vbs,
        "desktop_lnk": desktop_lnk,
        "start_menu_lnk": start_menu_lnk,
        "startup_lnk": startup_lnk,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build Windows app icon & shortcuts")
    parser.add_argument(
        "--ico-only",
        default="",
        help="Only generate the .ico icon to the specified path (useful in CI / cross-platform tests).",
    )
    args = parser.parse_args(argv)
    if args.ico_only:
        out = generate_ico(Path(args.ico_only).expanduser().resolve())
        print(f"Generated ICO: {out}")
        return
    created = install_windows_shortcuts(PROJECT_ROOT)
    for k, v in created.items():
        print(f"Installed {k}: {v}")


if __name__ == "__main__":
    main()
