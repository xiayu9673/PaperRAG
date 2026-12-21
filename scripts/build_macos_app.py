"""Build and install `Paper RAG Studio.app` for macOS Desktop & /Applications."""

from __future__ import annotations

import getpass
import os
import platform
import plistlib
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "个人rag知识库.app"
_SAFE_USER = re.sub(r"[^A-Za-z0-9_-]", "-", getpass.getuser() or "user").strip("-") or "user"
LAUNCH_AGENT_LABEL = f"local.{_SAFE_USER}.paper-rag-studio"
PORT = 8765


def _generate_icns(dest_icns: Path) -> None:
    """Render the unfolding-scroll vector mark to 1024x1024 RGBA and pack to .icns."""
    size = 1024
    svg = f"""<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" fill="none" xmlns="http://www.w3.org/2000/svg">
  <!-- macOS icon squircle backdrop (warm archival paper; solid fill for MuPDF SVG compatibility) -->
  <rect x="76" y="76" width="872" height="872" rx="196" fill="#faf8f4" stroke="#d6d0c4" stroke-width="10"/>
  <!-- Unfolding scroll mark (scaled 23x from 32x32 viewBox) -->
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

    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        specs = [
            (16, "icon_16x16.png"),
            (32, "icon_16x16@2x.png"),
            (32, "icon_32x32.png"),
            (64, "icon_32x32@2x.png"),
            (128, "icon_128x128.png"),
            (256, "icon_128x128@2x.png"),
            (256, "icon_256x256.png"),
            (512, "icon_256x256@2x.png"),
            (512, "icon_512x512.png"),
            (1024, "icon_512x512@2x.png"),
        ]
        for px, fname in specs:
            resized = img.resize((px, px), Image.Resampling.LANCZOS)
            resized.save(iconset / fname, format="PNG")
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(dest_icns)],
            check=True,
        )


def _get_app_version() -> str:
    """Read the real package version from `paper_rag.__version__` (with source fallback)."""
    src_dir = PROJECT_ROOT / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))
    try:
        from paper_rag import __version__ as pkg_version

        if isinstance(pkg_version, str) and pkg_version.strip():
            return pkg_version.strip()
    except Exception:
        pass
    init_py = src_dir / "paper_rag" / "__init__.py"
    if init_py.is_file():
        m = re.search(r'^__version__\s*=\s*"([^"]+)"', init_py.read_text(encoding="utf-8"), re.MULTILINE)
        if m:
            return m.group(1).strip()
    return "0.0.0"


def _build_desktop(macos_dir: Path) -> bool:
    """Use the built-in WebKit on Macs with a local compiler; keep the old fallback elsewhere."""
    if sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0]) < 12:
        return False
    if subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True).returncode:
        return False
    subprocess.run(
        ["/usr/bin/xcrun", "clang", "-fobjc-arc", "-O2", "-mmacosx-version-min=12.0",
         "-framework", "Cocoa", "-framework", "WebKit",
         str(Path(__file__).with_name("PaperRAGDesktop.m")), "-o", str(macos_dir / "PaperRAGDesktop")],
        check=True,
    )
    return True


def build_bundle(target_app_dir: Path) -> None:
    """Do not disturb an existing launcher if building or signing its replacement fails."""
    target_app_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target_app_dir.parent) as temp:
        prepared = Path(temp) / target_app_dir.name
        _write_bundle(prepared)
        _replace_entry(prepared, target_app_dir)


def _replace_entry(prepared: Path, target: Path) -> None:
    previous = prepared.parent / "previous"
    if target.exists() or target.is_symlink():
        target.rename(previous)
    try:
        prepared.rename(target)
    except OSError:
        if previous.exists() or previous.is_symlink():
            previous.rename(target)
        raise


def _write_bundle(target_app_dir: Path) -> None:

    macos_dir = target_app_dir / "Contents" / "MacOS"
    res_dir = target_app_dir / "Contents" / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)
    native = _build_desktop(macos_dir)

    # 1. Info.plist (generated via plistlib with real version from paper_rag.__version__)
    app_version = _get_app_version()
    info_plist_data = {
        "CFBundleName": "个人rag知识库",
        "CFBundleDisplayName": "个人rag知识库",
        "CFBundleIdentifier": LAUNCH_AGENT_LABEL,
        "CFBundleVersion": app_version,
        "CFBundleShortVersionString": app_version,
        "CFBundleExecutable": "PaperRAGDesktop" if native else "PaperRAGStudio",
        "CFBundleIconFile": "AppIcon",
        "CFBundlePackageType": "APPL",
        "LSUIElement": not native,
        "PaperRAGPort": PORT,
        "PaperRAGConfigPath": str(PROJECT_ROOT / "config.toml"),
        "NSHighResolutionCapable": True,
    }
    (target_app_dir / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info_plist_data))

    # 2. Custom Retina .icns icon
    _generate_icns(res_dir / "AppIcon.icns")

    # 3. Launcher script (shlex.quote prevents $VAR / backtick expansion in paths)
    studio_bin = PROJECT_ROOT / ".venv" / "bin" / "paper-rag-studio"
    config_file = PROJECT_ROOT / "config.toml"
    log_file = PROJECT_ROOT / "knowledge_base" / ".index" / "studio.log"
    chrome_profile_dir = PROJECT_ROOT / "knowledge_base" / ".cache" / "chrome_app_profile"

    launcher_script = f"""#!/usr/bin/env bash
set -euo pipefail

URL="http://127.0.0.1:{PORT}"
HEALTH_URL="$URL/api/health"
STUDIO_BIN={shlex.quote(str(studio_bin))}
CONFIG_PATH={shlex.quote(str(config_file))}
LOG_FILE={shlex.quote(str(log_file))}
LABEL={shlex.quote(LAUNCH_AGENT_LABEL)}
UID_NUM="$(/usr/bin/id -u)"

mkdir -p "$(dirname "$LOG_FILE")"

START_MODE="${{1:-}}"
studio_ready() {{
  local health
  health="$(/usr/bin/curl --noproxy '*' -fsS --max-time 1 "$HEALTH_URL" 2>/dev/null)" || return 1
  if printf '%s' "$health" | "${{STUDIO_BIN%/*}}/python" -I -S -c '
import json, os, sys
try:
    data = json.load(sys.stdin)
    actual = data.get("config_path")
    expected = sys.argv[1]
    valid = (data.get("ok") is True and data.get("app") == "Paper RAG Studio"
             and isinstance(actual, str) and os.path.isabs(actual)
             and os.path.isfile(expected)
             and os.path.realpath(actual) == os.path.realpath(expected))
except (ValueError, AttributeError, OSError):
    valid = False
sys.exit(0 if valid else 1)
' "$CONFIG_PATH" 2>/dev/null; then
    return 0
  fi
  # A responding service of unknown identity must never be opened or replaced.
  if [ "$START_MODE" != "--ensure-backend" ]; then
    /usr/bin/osascript -e 'display dialog "无法确认当前后台连接的是这份知识库。请关闭其他安装目录的后台，再从当前目录重新启动。" with title "未打开知识库" buttons {{"关闭"}}' >/dev/null 2>&1 || true
  fi
  exit 2
}}

# Start local lightweight Paper RAG Studio backend if not already running (100% offline)
if ! studio_ready; then
  /bin/launchctl kickstart "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
  for _ in $(seq 1 15); do
    if studio_ready; then
      break
    fi
    sleep 0.2
  done
fi

if ! studio_ready; then
  export PAPER_RAG_CONFIG="$CONFIG_PATH"
  export HF_HUB_OFFLINE=1
  export HF_HUB_DISABLE_PROGRESS_BARS=1
  export HF_HUB_DISABLE_XET=1
  nohup "$STUDIO_BIN" --host 127.0.0.1 --port {PORT} --config "$CONFIG_PATH" >>"$LOG_FILE" 2>&1 </dev/null &
  for _ in $(seq 1 40); do
    if studio_ready; then
      break
    fi
    sleep 0.2
  done
fi

# Do not show a browser connection error when startup did not complete.
while ! studio_ready; do
  # Native Studio owns its recovery sheet. Only the browser fallback needs a dialog here.
  if [ "${{1:-}}" = "--ensure-backend" ]; then exit 1; fi
  choice="$(/usr/bin/osascript -e 'button returned of (display dialog "工作台还没有启动。请稍等片刻再检查。若仍未启动，请关闭其他版本的工作台并重新运行安装程序。" with title "个人rag知识库" buttons {{"关闭", "查看详情", "重新检查"}} default button "重新检查")' 2>/dev/null)" || exit 1
  case "$choice" in
    "重新检查") sleep 1 ;;
    "查看详情")
      /usr/bin/osascript -e 'display dialog "这台电脑上的知识库服务没有回应。请确认安装文件夹没有被移动，并检查磁盘空间。若需要重新安装，请保留原配置和知识库文件夹。" with title "启动检查" buttons {{"返回"}}' >/dev/null 2>&1 || exit 1 ;;
    *) exit 1 ;;
  esac
done

# The foreground WKWebView owns the window and the Dock icon.
if [ "${{1:-}}" = "--ensure-backend" ]; then
  exit 0
fi

# Open in standalone Chrome App window only on the browser fallback path.
CHROME_APP=""
for cand in "/Applications/Google Chrome.app" "$HOME/Applications/Google Chrome.app"; do
  if [ -d "$cand" ]; then
    CHROME_APP="$cand"
    break
  fi
done
EDGE_APP=""
for cand in "/Applications/Microsoft Edge.app" "$HOME/Applications/Microsoft Edge.app"; do
  if [ -d "$cand" ]; then
    EDGE_APP="$cand"
    break
  fi
done
APP_PROFILE_DIR={shlex.quote(str(chrome_profile_dir))}
mkdir -p "$APP_PROFILE_DIR"
touch "$APP_PROFILE_DIR/First Run"

if [ -n "$CHROME_APP" ]; then
  /usr/bin/open -na "$CHROME_APP" --args \
    --user-data-dir="$APP_PROFILE_DIR" \
    --app="$URL" \
    --window-size=1360,880 \
    --no-first-run \
    --no-default-browser-check \
    --disable-session-crashed-bubble
elif [ -n "$EDGE_APP" ]; then
  /usr/bin/open -na "$EDGE_APP" --args \
    --user-data-dir="$APP_PROFILE_DIR" \
    --app="$URL" \
    --window-size=1360,880 \
    --no-first-run \
    --no-default-browser-check \
    --disable-session-crashed-bubble
else
  /usr/bin/open "$URL"
fi
"""
    launcher_path = macos_dir / "PaperRAGStudio"
    launcher_path.write_text(launcher_script, encoding="utf-8")
    launcher_path.chmod(launcher_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # Ad-hoc sign local bundle so macOS Finder/Gatekeeper launches smoothly
    subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", str(target_app_dir)],
        capture_output=True,
        check=True,
    )


def install_launch_agent() -> Path:
    """Install a standalone macOS LaunchAgent so Studio runs independently & offline."""
    agents_dir = Path.home() / "Library" / "LaunchAgents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    plist_path = agents_dir / f"{LAUNCH_AGENT_LABEL}.plist"

    # Keep LaunchAgent logs & WorkingDirectory outside ~/Desktop to avoid macOS launchd EX_CONFIG (78)
    logs_dir = Path.home() / "Library" / "Logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = str(logs_dir / "paper-rag-studio.log")

    python_bin = str(PROJECT_ROOT / ".venv" / "bin" / "python")
    config_file = str(PROJECT_ROOT / "config.toml")

    plist_data = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": [
            python_bin,
            "-m",
            "paper_rag.web_server",
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
            "--config",
            config_file,
        ],
        "WorkingDirectory": str(Path.home()),
        "EnvironmentVariables": {
            "PAPER_RAG_CONFIG": config_file,
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_PROGRESS_BARS": "1",
            "HF_HUB_DISABLE_XET": "1",
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        },
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        # Interactive avoids Apple Silicon Background QoS clamping (PRI=4T) onto E-cores,
        # keeping local ONNX embedding/reranking and OCR on full-speed performance cores.
        "ProcessType": "Interactive",
        "StandardOutPath": log_file,
        "StandardErrorPath": log_file,
    }
    with plist_path.open("wb") as f:
        plistlib.dump(plist_data, f)
    return plist_path


def resolve_applications_target(
    system_apps_dir: Path = Path("/Applications"),
    user_apps_dir: Path | None = None,
) -> Path:
    """Prefer `/Applications` when writable, otherwise fall back to `~/Applications`."""
    fallback_dir = user_apps_dir if user_apps_dir is not None else (Path.home() / "Applications")
    system_target = system_apps_dir / APP_NAME
    can_write_system = (
        system_apps_dir.is_dir()
        and os.access(system_apps_dir, os.W_OK | os.X_OK)
        and (not system_target.exists() or os.access(system_target, os.W_OK))
    )
    if can_write_system:
        return system_target
    fallback_dir.mkdir(parents=True, exist_ok=True)
    return fallback_dir / APP_NAME


def _retire_old_fallback(old: Path, installed: Path) -> None:
    """Archive only our own obsolete launcher for this exact installation."""
    if old.is_symlink() or not old.is_dir() or old.samefile(installed):
        return
    try:
        info = plistlib.loads((old / "Contents/Info.plist").read_bytes())
        if (not isinstance(info, dict) or info.get("CFBundleIdentifier") != LAUNCH_AGENT_LABEL or
                info.get("CFBundleExecutable") not in {"PaperRAGStudio", "PaperRAGDesktop"}):
            return
        launcher = old / "Contents/MacOS/PaperRAGStudio"
        if launcher.is_symlink() or not launcher.is_file():
            return
        # Older bundles have no config entry in Info.plist. Parse the literal assignment without executing it.
        line = next((v for v in launcher.read_text().splitlines() if v.startswith("CONFIG_PATH=")), "")
        value = shlex.split(line.removeprefix("CONFIG_PATH="))
        if len(value) != 1 or not Path(value[0]).is_absolute():
            return
        config = (PROJECT_ROOT / "config.toml").resolve()
        if Path(value[0]).resolve() != config or not config.is_file():
            return
        backup = Path(tempfile.mkdtemp(prefix=".PaperRAG-previous-", dir=old.parent))
        old.rename(backup / "launcher.backup")
        print(f"同一安装目录的旧启动器已备份至 {backup}")
    except (OSError, ValueError, plistlib.InvalidFileException):
        print("无法核实或移动用户应用程序目录中的旧启动器，已保留原副本。")


def install_app_bundles(
    system_apps_dir: Path = Path("/Applications"),
    user_apps_dir: Path | None = None,
    desktop_dir: Path | None = None,
) -> list[Path]:
    """Install one native app and a Desktop link so both open the same process."""
    fallback_dir = user_apps_dir if user_apps_dir is not None else (Path.home() / "Applications")
    resolved_desktop = desktop_dir if desktop_dir is not None else (Path.home() / "Desktop")
    installed: list[Path] = []

    apps_target = resolve_applications_target(system_apps_dir=system_apps_dir, user_apps_dir=fallback_dir)
    try:
        build_bundle(apps_target)
        installed.append(apps_target)
    except PermissionError:
        if apps_target.parent == system_apps_dir:
            fallback_dir.mkdir(parents=True, exist_ok=True)
            fallback_target = fallback_dir / APP_NAME
            print(f"No write permission for {apps_target}, falling back to {fallback_target}")
            build_bundle(fallback_target)
            installed.append(fallback_target)
        else:
            raise

    desktop_target = resolved_desktop / APP_NAME
    app = installed[0]
    if (app / "Contents" / "MacOS" / "PaperRAGDesktop").is_file():
        if app != desktop_target:
            resolved_desktop.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=resolved_desktop) as temp:
                link = Path(temp) / APP_NAME
                link.symlink_to(app, target_is_directory=True)
                _replace_entry(link, desktop_target)
    else:
        build_bundle(desktop_target)
    installed.append(desktop_target)
    if app.parent == system_apps_dir:
        _retire_old_fallback(fallback_dir / APP_NAME, app)
    return installed


def main() -> None:
    plist_path = install_launch_agent()
    print(f"Installed LaunchAgent: {plist_path}")
    for target in install_app_bundles():
        print(f"Installed: {target}")


if __name__ == "__main__":
    main()
