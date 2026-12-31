"""Cross-platform OS integration helpers for macOS, Windows, and Linux.

Isolates OS-specific behavior (Recycle Bin / Trash, file manager reveal,
native folder picker, Windows file-lock retries, console UTF-8, and
case-normalized path containment) so core RAG logic stays platform-agnostic.
"""

from __future__ import annotations

import base64
import gc
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, TypeVar

_T = TypeVar("_T")


def open_wal_database(path: Path) -> sqlite3.Connection:
    """Open one local store, retrying only SQLite's initial journal-mode race."""
    conn = sqlite3.connect(str(path), timeout=0.25, check_same_thread=False)
    deadline = time.monotonic() + 15
    delay = 0.01
    try:
        # Two fresh clients can both hold a read lock when switching to WAL.
        # SQLite may immediately return BUSY without running its busy handler.
        # No schema change, transaction or user write has started here.
        while True:
            try:
                conn.execute("PRAGMA journal_mode=WAL;").fetchone()
                break
            except sqlite3.OperationalError as exc:
                remaining = deadline - time.monotonic()
                if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) != sqlite3.SQLITE_BUSY or remaining <= 0:
                    raise
                time.sleep(min(remaining, delay))
                delay = min(0.25, delay * 2)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn
    except BaseException:
        conn.close()
        raise


def platform_labels(platform_name: str | None = None) -> dict[str, str]:
    """Return user-facing OS vocabulary for UI copy & feedback messages."""
    plat = platform_name or sys.platform
    if plat == "darwin":
        return {
            "os": "macos",
            "file_manager": "Finder",
            "trash_name": "废纸篓",
            "mod_key": "⌘",
        }
    if plat.startswith("win"):
        return {
            "os": "windows",
            "file_manager": "资源管理器",
            "trash_name": "回收站",
            "mod_key": "Ctrl+",
        }
    return {
        "os": "linux",
        "file_manager": "文件管理器",
        "trash_name": "回收站",
        "mod_key": "Ctrl+",
    }


def ensure_utf8_console() -> None:
    """Configure stdout/stderr to UTF-8 on Windows to avoid GBK garbling."""
    if not sys.platform.startswith("win"):
        return
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if callable(reconfig):
            try:
                reconfig(encoding="utf-8", errors="replace")
            except Exception:
                pass


class LinkedPathError(PermissionError):
    """Reject link operations before mutating the source or its metadata."""


def check_unlinked(path: Path, root: Path | None = None) -> Path:
    """Check the directory entry before resolving it, including broken links and junctions."""
    if root is None:
        parts = (path,)
    else:
        try:
            rel = path.absolute().relative_to(root.absolute())
        except ValueError:
            raise LinkedPathError() from None
        if ".." in rel.parts:
            raise LinkedPathError()
        parts = (root.joinpath(*rel.parts[:i]) for i in range(1, len(rel.parts) + 1))
    for item in parts:
        if item.is_symlink() or item.is_junction():
            raise LinkedPathError()
    if root is not None and not is_path_within(path, root):
        raise LinkedPathError()
    return path


def write_recognition(path: Path, text: str, *, before_replace: Callable[[Path], None] | None = None) -> None:
    """Replace a regular sidecar atomically, never writing through a link."""
    check_unlinked(path)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".recognition-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if before_replace is not None:
            before_replace(Path(name))
        check_unlinked(path)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def is_path_within(candidate: Path, root: Path) -> bool:
    """Return True if `candidate` resolves inside `root` (case-safe on Windows)."""
    try:
        cand_norm = os.path.normcase(str(candidate.resolve()))
        root_norm = os.path.normcase(str(root.resolve()))
        return os.path.commonpath([cand_norm, root_norm]) == root_norm
    except Exception:
        return False


def get_downloads_dir() -> Path:
    """Return the user's Downloads directory (honoring Windows Known Folders)."""
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes

            class _GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            # FOLDERID_Downloads = {374DE290-123F-4565-9164-39C4925E467B}
            folder_id = _GUID(
                0x374DE290,
                0x123F,
                0x4565,
                (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B),
            )
            p_path = ctypes.c_wchar_p()
            shell32 = ctypes.windll.shell32
            ole32 = ctypes.windll.ole32
            hr = shell32.SHGetKnownFolderPath(
                ctypes.byref(folder_id), 0, None, ctypes.byref(p_path)
            )
            if hr == 0 and p_path.value:
                res = Path(p_path.value).resolve()
                ole32.CoTaskMemFree(p_path)
                return res
        except Exception:
            pass
    return (Path.home() / "Downloads").resolve()


def _retry_on_windows_lock(op: Callable[[], _T], attempts: int = 4) -> _T:
    delays = (0.1, 0.2, 0.3)
    for idx in range(attempts):
        try:
            return op()
        except PermissionError:
            if idx >= attempts - 1 or not sys.platform.startswith("win"):
                raise
            gc.collect()
            time.sleep(delays[min(idx, len(delays) - 1)])
    raise RuntimeError("Unreachable retry fallthrough")


def safe_move(src: Path, dest: Path) -> Path:
    """Move `src` to `dest`, retrying briefly if Windows holds a transient file lock."""
    def move():
        check_unlinked(src)
        check_unlinked(dest)
        return shutil.move(str(src), str(dest))
    _retry_on_windows_lock(move)
    return dest


def safe_unlink(path: Path) -> None:
    """Unlink `path` if present, retrying briefly on transient Windows locks."""
    if not path.exists():
        return
    _retry_on_windows_lock(lambda: path.unlink(missing_ok=True))


def _windows_recycle_bin(resolved: Path) -> None:
    """Send `resolved` to the Windows Recycle Bin via Shell32 SHFileOperationW."""
    import ctypes
    from ctypes import wintypes

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    fo_delete = 0x0003
    fof_silent = 0x0004
    fof_noconfirmation = 0x0010
    fof_allowundo = 0x0040
    fof_noerrorui = 0x0400

    op = _SHFILEOPSTRUCTW()
    op.wFunc = fo_delete
    # Double null-terminated path string required by SHFileOperationW
    op.pFrom = f"{resolved}\0\0"
    op.fFlags = fof_allowundo | fof_noconfirmation | fof_silent | fof_noerrorui

    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0 or resolved.exists():
        raise PermissionError(
            f"无法将该项移入 Windows 回收站（错误码 {rc}），请先关闭正在占用该文件的预览程序后重试。"
        )


def _unique_trash_dest(trash_dir: Path, resolved: Path) -> Path:
    """Choose a collision-free destination inside `trash_dir` so existing trashed files are never overwritten."""
    dest = trash_dir / resolved.name
    if not dest.exists() and not dest.is_symlink():
        return dest
    ts = int(time.time())
    for i in range(1, 10_000):
        cand = trash_dir / f"{resolved.stem}_{ts}_{i}{resolved.suffix}"
        if not cand.exists() and not cand.is_symlink():
            return cand
    return trash_dir / f"{resolved.stem}_{ts}_{time.time_ns()}{resolved.suffix}"


def move_to_trash(path: Path, trash_dir_override: Path | None = None) -> Path:
    """Safely move a file or directory to the system Trash / Recycle Bin."""
    check_unlinked(path)
    resolved = path.parent.resolve() / path.name
    if not resolved.exists():
        raise FileNotFoundError(f"File does not exist: {resolved}")

    if trash_dir_override is not None:
        trash_dir_override.mkdir(parents=True, exist_ok=True)
        dest = _unique_trash_dest(trash_dir_override, resolved)
        return safe_move(resolved, dest)

    if sys.platform == "darwin":
        escaped = str(resolved).replace("\\", "\\\\").replace('"', '\\"')
        try:
            res = subprocess.run(
                [
                    "osascript",
                    "-e",
                    f'tell application "Finder" to delete POSIX file "{escaped}"',
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0 and not resolved.exists():
                return Path.home() / ".Trash" / resolved.name
        except (subprocess.TimeoutExpired, OSError):
            pass

        trash_dir = Path.home() / ".Trash"
        trash_dir.mkdir(parents=True, exist_ok=True)
        dest = _unique_trash_dest(trash_dir, resolved)
        return safe_move(resolved, dest)

    if sys.platform.startswith("win"):
        _retry_on_windows_lock(lambda: _windows_recycle_bin(resolved))
        return Path("RecycleBin") / resolved.name

    # Linux / FreeDesktop fallback
    xdg_trash = Path.home() / ".local" / "share" / "Trash" / "files"
    xdg_trash.mkdir(parents=True, exist_ok=True)
    dest = _unique_trash_dest(xdg_trash, resolved)
    return safe_move(resolved, dest)


def reveal_in_file_manager(target: Path, mode: str = "reveal") -> None:
    """Reveal a file or open a folder/file using the native OS file manager."""
    resolved = target.resolve()
    if sys.platform == "darwin":
        cmd = (
            ["open", "-R", str(resolved)]
            if (mode == "reveal" and resolved.is_file())
            else ["open", str(resolved)]
        )
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return

    if sys.platform.startswith("win"):
        if mode == "reveal" and resolved.is_file():
            # Pass a raw command line string (without shell=True) so Win32
            # CreateProcessW preserves literal quotes around paths containing
            # commas/spaces without list2cmdline escaping quotes to `\"`.
            quoted_target = str(resolved).replace('"', "")
            subprocess.Popen(
                f'explorer /select,"{quoted_target}"',
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            os.startfile(str(resolved))  # type: ignore[attr-defined]
        return

    open_target = resolved.parent if (mode == "reveal" and resolved.is_file()) else resolved
    subprocess.Popen(
        ["xdg-open", str(open_target)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _pick_directory_windows(prompt: str, default_dir: str) -> Path | None:
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # The script is fixed. Windows transmits Unicode through the subprocess environment.
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$dlg.Description = $env:PAPERRAG_FOLDER_PROMPT; "
        "$dlg.ShowNewFolderButton = $false; "
        "if ($env:PAPERRAG_FOLDER_START) { $dlg.SelectedPath = $env:PAPERRAG_FOLDER_START }; "
        "if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
        "{ Write-Output ([Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($dlg.SelectedPath))) }"
    )
    encoded_script = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    ps_err = ""
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-EncodedCommand", encoded_script],
            env={**os.environ, "PAPERRAG_FOLDER_PROMPT": prompt, "PAPERRAG_FOLDER_START": default_dir},
            capture_output=True,
            text=True,
            encoding="ascii",
            errors="replace",
            timeout=300,
            creationflags=creation_flags,
        )
    except (FileNotFoundError, OSError) as exc:
        ps_err = str(exc)
    else:
        if res.returncode == 0:
            chosen_b64 = res.stdout.strip()
            if not chosen_b64:
                return None
            chosen_raw = base64.b64decode(chosen_b64).decode("utf-8").strip()
            if not chosen_raw:
                return None
            chosen = Path(chosen_raw).resolve()
            if not chosen.is_dir():
                raise RuntimeError(f"所选路径不是有效文件夹：{chosen}")
            return chosen
        ps_err = (res.stderr or "").strip()

    # Fallback to Tkinter if available
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            picked = filedialog.askdirectory(
                title=prompt,
                initialdir=default_dir or str(Path.home()),
            )
        finally:
            root.destroy()
        if not picked:
            return None
        chosen = Path(picked).resolve()
        if not chosen.is_dir():
            raise RuntimeError(f"所选路径不是有效文件夹：{chosen}")
        return chosen
    except Exception as exc:
        raise RuntimeError(
            f"无法打开系统文件夹选择器：{ps_err or exc}，请直接粘贴本地文件夹路径。"
        ) from exc


def pick_local_directory_native(
    *, prompt: str = "选择要只读挂载的本地文件夹", initial_dir: str = ""
) -> Path | None:
    """Open the native OS folder chooser dialog and return the chosen directory or None."""
    default_dir = ""
    raw_init = (initial_dir or "").strip()
    if raw_init:
        try:
            cand = Path(raw_init).expanduser()
            if cand.is_dir():
                default_dir = str(cand.resolve())
            elif cand.parent.is_dir():
                default_dir = str(cand.parent.resolve())
        except Exception:
            default_dir = ""
    if not default_dir:
        desktop_dir = Path.home() / "Desktop"
        default_dir = str(desktop_dir if desktop_dir.is_dir() else Path.home())

    if sys.platform == "darwin":
        script = (
            "on run argv\n"
            "  set promptText to item 1 of argv\n"
            "  set defaultPath to item 2 of argv\n"
            "  activate\n"
            '  if defaultPath is not "" then\n'
            "    set chosen to choose folder with prompt promptText default location (POSIX file defaultPath)\n"
            "  else\n"
            "    set chosen to choose folder with prompt promptText\n"
            "  end if\n"
            "  return POSIX path of chosen\n"
            "end run\n"
        )
        res = subprocess.run(
            ["osascript", "-e", script, prompt, default_dir],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if res.returncode != 0:
            err_text = (res.stderr or "").strip()
            if "-128" in err_text or "user canceled" in err_text.lower():
                return None
            raise RuntimeError(
                f"无法打开系统文件夹选择器：{err_text or '请直接粘贴目录路径'}"
            )

        chosen_raw = res.stdout.strip()
        if not chosen_raw:
            return None
        chosen = Path(chosen_raw).resolve()
        if not chosen.is_dir():
            raise RuntimeError(f"所选路径不是有效文件夹：{chosen}")
        return chosen

    if sys.platform.startswith("win"):
        return _pick_directory_windows(prompt, default_dir)

    raise RuntimeError("当前系统暂不支持唤起系统文件夹选择器，请直接粘贴本地目录路径。")
