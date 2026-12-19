"""Real Windows WebView2 smoke test in a temporary installation on an isolated CI desktop.

Run explicitly, never on a researcher's interactive desktop. Only interact with
windows owned by the executable we start. No extension, account or user library.
"""
from __future__ import annotations

import ctypes
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Queue, Empty
import subprocess
import shutil
import venv
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from zipfile import ZipFile

from scripts import build_windows_app as builder

if sys.platform == "win32":
    import win32con as con
    import win32gui as gui
    import win32process
    import pythoncom
    from win32com.shell import shell
    from win32com.propsys import propsys, pscon


PAGE = b"""<!doctype html><meta charset="utf-8"><title>PaperRAG Windows fixture</title>
<button id="save" style="position:fixed;inset:0">Export</button>
<script>
const notify=what=>fetch('/test/'+what,{cache:'no-store'});
const revoke=URL.revokeObjectURL.bind(URL);
URL.revokeObjectURL=u=>{revoke(u);notify('released');};
async function tick(){
  const cmd=await (await notify('next')).text();
  if(cmd==='preview'){
    const a=document.createElement('a');
    a.href='/api/file/snapshot?kb=theory&rel_path=test.md';
    a.target='_blank';a.rel='noopener noreferrer';
    document.body.appendChild(a);a.click();a.remove();
  }
  setTimeout(tick,150);
}
document.querySelector('#save').onclick=async()=>{
    await notify('clicked');
    const a=document.createElement('a');
    a.download='check.md';a.href=URL.createObjectURL(new Blob(['local export'],{type:'text/markdown'}));
    document.body.appendChild(a);a.click();a.remove();
};
if(window.paperRagNativeDownloads && window.chrome?.webview) notify('native').then(tick);
else notify('browser');
</script>"""
ARCHIVE = b"""<!doctype html><title>Verified Archive</title>
<p>Saved page</p><script>fetch('/test/forbidden-script')</script>
<iframe src="/test/forbidden-frame"></iframe><img src="/test/forbidden-image">
<meta http-equiv="refresh" content="0.2;url=/test/forbidden-navigation">"""


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        path = self.path.split('?')[0]
        self.server.seen[path] += 1
        content_type = "text/plain"
        if path == "/api/health":
            content_type = "application/json"
            body = json.dumps(dict(ok=True, app="Paper RAG Studio", config_path=str(self.server.config))).encode()
        elif path == "/":
            body, content_type = PAGE, "text/html"
        elif path == "/api/file/snapshot":
            body, content_type = ARCHIVE, "text/html"
        elif path == "/test/next":
            try:
                body = self.server.commands.get_nowait().encode()
            except Empty:
                body = b""
        else:
            body = b""
        self.send_response(200)
        self.send_header("Content-Type",content_type+"; charset=utf-8")
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(body)


def windows(pid):
    found = []
    def record(hwnd, unused):
        if win32process.GetWindowThreadProcessId(hwnd)[1] == pid and gui.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    gui.EnumWindows(record,None)
    return found


def wait(proc, check, label, timeout=25):
    until = time.monotonic()+timeout
    while time.monotonic()<until:
        if proc.poll() is not None:
            raise AssertionError(f"Exited before {label}: {proc.returncode}")
        value = check()
        if value:
            return value
        time.sleep(.1)
    raise AssertionError(f"Timeout waiting for {label}, windows: "
                         f"{[(gui.GetClassName(w),gui.GetWindowText(w)) for w in windows(proc.pid)]}")


def shell_link(path):
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink,None,pythoncom.CLSCTX_INPROC_SERVER,shell.IID_IShellLink)
    link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path))
    return link


def install(root, compat=False):
    # The shell links are real, but redirected to the fixture instead of the runner's user folders.
    with patch.object(builder, "resolve_windows_desktop_dir", return_value=root/"Desktop"), \
            patch.dict(os.environ, APPDATA=str(root/"AppData")):
        return builder.install_windows_shortcuts(root,compat_browser=compat,allow_download=False)


def check_browser(root,server,config):
    with patch.object(builder,"PORT",server.server_port):
        compat=install(root,compat=True)
    assert compat["mode"]=="compat"
    for place in ("desktop_lnk","start_menu_lnk"):
        lnk=shell_link(compat[place])
        assert Path(lnk.GetPath(0)[0]).name.lower()=="wscript.exe"
        assert "launch_studio_windows.vbs" in lnk.GetArguments()
    assert config.read_text(encoding="utf-8")=="# synthetic only\n"
    print("PASS: switched existing installation back to browser mode, original config preserved",flush=True)
    venv.EnvBuilder(with_pip=False).create(root/".venv")
    shutil.copy2(builder.__file__,root/"scripts"/"build_windows_app.py")
    launch = ["cscript.exe","//Nologo",str(compat["launcher_vbs"]),"/quiet"]
    probe = [str(root/".venv"/"Scripts"/"python.exe"),"-I","-S",str(root/"scripts"/"build_windows_app.py"),
             "--verify-backend",str(server.server_port)]
    server.config = root/"other.toml"
    server.config.touch()
    assert subprocess.run(probe,timeout=10).returncode == 2
    denied=subprocess.run(launch,timeout=20)
    print("Mismatched config:",denied.returncode,dict(server.seen),flush=True)
    assert denied.returncode==2 and not server.seen["/test/browser"],denied.returncode
    server.config=config
    assert subprocess.run(probe,timeout=10).returncode == 0
    subprocess.run(launch,timeout=20,check=True)
    until=time.monotonic()+30
    while not server.seen["/test/browser"] and time.monotonic()<until:
        time.sleep(.1)
    assert server.seen["/test/browser"],"Edge/Chrome did not load test page"
    def close_test_browser(w,unused):
        if gui.GetWindowText(w).startswith("PaperRAG Windows fixture") and gui.GetClassName(w)=="Chrome_WidgetWin_1":
            gui.PostMessage(w,con.WM_CLOSE,0,0)
        return True
    gui.EnumWindows(close_test_browser,None)
    print("PASS: real compatibility launcher refused other library and opened browser on correct one",flush=True)



def check_packaged_installer(parent):
    """Preflight a real extracted Lite package in a disposable folder."""
    from scripts.pack_windows_lite import build_windows_lite_zip

    package = parent/"Windows_Lite.zip"
    build_windows_lite_zip(package,project_root=builder.PROJECT_ROOT,include_models=False)
    with ZipFile(package) as z:
        z.extractall(parent)
    extracted = parent/"PaperRAG_Windows_Lite"
    cfg = extracted/"config.toml"
    assert not cfg.exists()
    cmd = ["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-File",str(extracted/"install.ps1")]
    for args in (["-CheckOnly"], ["-CheckOnly","-CompatBrowser"]):
        res = subprocess.run(cmd+args,cwd=extracted,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=45)
        assert res.returncode == 0 and b"WebView2" in res.stdout, res.stdout[-600:]
        assert not cfg.exists()
    subprocess.run(cmd+["-InitConfigOnly"],cwd=extracted,check=True,timeout=30)
    original = cfg.read_bytes()+b"\n# synthetic upgrade marker\n"
    cfg.write_bytes(original)
    subprocess.run(cmd+["-InitConfigOnly","-CompatBrowser"],cwd=extracted,check=True,timeout=30)
    assert cfg.read_bytes()==original
    print("PASS: extracted Lite installer, both preflight modes and configuration preservation",flush=True)


def exercise(root, server):
    config = root/"config.toml"
    root.mkdir()
    config.write_text("# synthetic only\n", encoding="utf-8")
    server.seen, server.commands, server.config = Counter(), Queue(), config
    # Exercise both paths even if one fails, then propagate the failure.
    try:
        check_browser(root,server,config)
    finally:
        server.config = config
        exercise_native(root,server,config)


def exercise_native(root,server,config):
    result = install(root)
    assert result["mode"]=="native",result.get("fallback_reason")
    exe = result["desktop_exe"]
    builder.write_desktop_config(root,result["desktop_config"],port=server.server_port)
    for place in ("desktop_lnk","start_menu_lnk"):
        link = shell_link(result[place])
        assert Path(link.GetPath(0)[0]).samefile(exe)
        assert Path(link.GetIconLocation()[0]).samefile(result["ico"])
        key = link.QueryInterface(propsys.IID_IPropertyStore).GetValue(pscon.PKEY_AppUserModel_ID)
        assert key.GetValue()==result["app_user_model_id"],str(key)
    assert "start_backend_hidden.vbs" in shell_link(result["startup_lnk"]).GetArguments()
    print("PASS: real Desktop/Start menu shortcuts, AppUserModelID, icon, and backend startup target",flush=True)
    proc = subprocess.Popen([str(exe)],cwd=root)
    try:
        seen = server.seen
        wait(proc,lambda:seen["/test/native"],"WebView2 page and native bridge",timeout=50)
        hwnd=wait(proc,lambda:next((w for w in windows(proc.pid) if gui.GetWindowText(w)==builder.APP_TITLE),0),
                  "main window")
        assert gui.SendMessage(hwnd,con.WM_GETICON,con.ICON_BIG,0)
        gui.ShowWindow(hwnd,con.SW_MINIMIZE)
        wait(proc,lambda:gui.IsIconic(hwnd),"minimized")
        subprocess.run([str(exe)],check=True,timeout=15)
        wait(proc,lambda:not gui.IsIconic(hwnd),"second launch restored previous window")
        assert len(windows(proc.pid))==1 and seen["/test/native"]==1
        print("PASS: WebView2 loaded, native icon, minimized window restored by second launch",flush=True)

        server.commands.put("preview")
        preview=wait(proc,lambda:next((w for w in windows(proc.pid) if "Verified Archive" in gui.GetWindowText(w)),0),
                     "snapshot rendered in separate view")
        time.sleep(1)
        assert seen["/api/file/snapshot"]==1, dict(seen)
        assert not [k for k in seen if k.startswith("/test/forbidden")],dict(seen)
        gui.PostMessage(preview,con.WM_CLOSE,0,0)
        wait(proc,lambda:not gui.IsWindow(preview) and gui.IsWindowVisible(hwnd),"closed preview only")
        print("PASS: isolated snapshot, scripts, frames and second navigations blocked, main still open",flush=True)

        def dialog():
            return next((w for w in windows(proc.pid) if gui.GetClassName(w)=="#32770"),0)
        # Use a real pointer activation in the fixture WebView, as in Studio.
        # Two scripted automatic downloads do not simulate two export clicks.
        def export(number):
            targets=[]
            def child(w,unused):
                if gui.GetClassName(w)=="Chrome_RenderWidgetHostHWND" and gui.IsWindowVisible(w):
                    targets.append(w)
                return True
            gui.EnumChildWindows(hwnd,child,None)
            assert targets, "No WebView2 rendering surface"
            point=(100<<16)|100
            gui.PostMessage(targets[0],con.WM_MOUSEMOVE,0,point)
            gui.PostMessage(targets[0],con.WM_LBUTTONDOWN,con.MK_LBUTTON,point)
            gui.PostMessage(targets[0],con.WM_LBUTTONUP,0,point)
            wait(proc,lambda:seen["/test/clicked"]==number,"WebView2 export click",timeout=8)
        export(1)
        cancel=wait(proc,dialog,"cancel dialog")
        gui.PostMessage(cancel,con.WM_COMMAND,con.IDCANCEL,0)
        wait(proc,lambda:not dialog() and seen["/test/released"]==1,"cancel without error and release blob")
        print("PASS: native Save As cancel released the first download",flush=True)
        export(2)
        save=wait(proc,dialog,"save dialog")
        def edits():
            choices=[]
            def child(w,unused):
                if gui.IsWindowVisible(w) and gui.GetClassName(w)=="Edit":
                    choices.append(w)
                return True
            gui.EnumChildWindows(save,child,None)
            return choices
        send=ctypes.windll.user32.SendMessageW
        send.argtypes=[ctypes.c_void_p,ctypes.c_uint,ctypes.c_size_t,ctypes.c_void_p]
        send.restype=ctypes.c_ssize_t
        def read_edit(w):
            buf=ctypes.create_unicode_buffer(1024)
            send(w,con.WM_GETTEXT,len(buf),buf)
            return buf.value
        edit=wait(proc,lambda:next((e for e in edits() if "check" in read_edit(e).lower()),0),
                  "save name field containing suggested filename")
        dest=root/"verified.md"
        time.sleep(.4)
        # Send editing messages instead of assigning the dialog's display text.
        # The Windows shell file picker tracks typed edits via EN_CHANGE.
        gui.SendMessage(edit,con.EM_SETSEL,0,-1)
        for ch in str(dest):
            send(edit,con.WM_CHAR,ord(ch),1)
        time.sleep(.4)
        assert read_edit(edit)==str(dest),read_edit(edit)
        gui.PostMessage(gui.GetDlgItem(save,con.IDOK),con.BM_CLICK,0,0)
        try:
            wait(proc,lambda:dest.is_file(),"file written to chosen path",timeout=12)
            wait(proc,lambda:seen["/test/released"]==2,"download URL released",timeout=10)
        finally:
            print("Download status",dict(seen),"file exists",dest.exists(),flush=True)
            for base in (root, Path.home()/"Documents", Path.home()/"Downloads", Path.cwd()):
                if base.is_dir():
                    print("Export candidates:",base.name,[(p.name,p.stat().st_size) for p in base.iterdir()
                          if p.is_file() and p.name.lower().startswith(("check","verified"))],flush=True)
        assert dest.read_bytes()==b"local export"
        print("PASS: native Save As cancellation and successful export, byte-for-byte",flush=True)
        gui.PostMessage(hwnd,con.WM_CLOSE,0,0)
        assert proc.wait(timeout=15)==0
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
    restored=install(root,compat=True)
    assert "launch_studio_windows.vbs" in shell_link(restored["desktop_lnk"]).GetArguments()
    assert config.read_text(encoding="utf-8")=="# synthetic only\n"
    print("PASS: native -> browser rollback preserved original configuration",flush=True)


if __name__=="__main__":
    if sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true":
        raise SystemExit("Only run on an isolated Windows CI desktop")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, ThreadingHTTPServer(("127.0.0.1",0),Fixture) as server:
        th=threading.Thread(target=server.serve_forever,daemon=True)
        th.start()
        try:
            exercise(Path(tmp)/"PaperRAG 中文",server)
            check_packaged_installer(Path(tmp))
        finally:
            server.shutdown()
            th.join(5)
