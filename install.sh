#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# 个人rag知识库 (Paper RAG Studio) — 一键环境检测与自动安装脚本
# 用法:
#   ./install.sh              # 检测必备环境（缺则自动下载安装），建库并启动桌面软件
#   ./install.sh --check-only # 仅检测当前电脑环境与模型缓存，不做任何安装或修改
#   ./install.sh --init-config-only # 仅补齐缺失的本机配置
# ==============================================================================

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

CHECK_ONLY=0
INIT_CONFIG_ONLY=0
SKIP_LAUNCH=0
for arg in "$@"; do
  case "$arg" in
    --check-only) CHECK_ONLY=1 ;;
    --init-config-only) INIT_CONFIG_ONLY=1 ;;
    --no-launch) SKIP_LAUNCH=1 ;;
    -h|--help)
      echo "用法: ./install.sh [--check-only | --init-config-only] [--no-launch]"
      exit 0
      ;;
    *)
      echo "错误: 未知参数 '$arg'" >&2
      echo "用法: ./install.sh [--check-only | --init-config-only] [--no-launch]" >&2
      exit 2
      ;;
  esac
done

# Common user bin paths (for uv, Homebrew on Apple Silicon & Intel)
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

log()  { printf "\033[1;34m[PaperRAG]\033[0m %s\n" "$*"; }
ok()   { printf "\033[1;32m  ✓\033[0m %s\n" "$*"; }
warn() { printf "\033[1;33m  !\033[0m %s\n" "$*"; }
err()  { printf "\033[1;31m  ✕\033[0m %s\n" "$*" >&2; }

init_user_config() {
  local cfg="$PROJECT_DIR/config.toml" template="$PROJECT_DIR/config.example.toml"
  if [ -f "$cfg" ]; then
    ok "保留已有配置 config.toml"
  elif [ -e "$cfg" ] || [ -L "$cfg" ]; then
    err "config.toml 不是有效文件，请检查原配置。"
    return 1
  elif [ ! -f "$template" ]; then
    err "缺少 config.example.toml，请重新解压完整安装包。"
    return 1
  else
    cp -n "$template" "$cfg" 2>/dev/null || {
      err "无法创建设置文件。请确认安装文件夹可写，磁盘空间充足。"
      return 1
    }
    ok "已从 config.example.toml 生成默认配置文件 config.toml"
  fi
}

if [ "$INIT_CONFIG_ONLY" -eq 1 ]; then
  if [ "$CHECK_ONLY" -eq 1 ]; then
    err "--check-only 与 --init-config-only 不能同时使用。"
    exit 2
  fi
  init_user_config
  exit 0
fi

TEMP_FILES=()
MOUNTED_VOLS=()
cleanup() {
  for v in "${MOUNTED_VOLS[@]:-}"; do
    if [ -n "$v" ] && [ -d "$v" ]; then
      /usr/bin/hdiutil detach "$v" -quiet >/dev/null 2>&1 || true
    fi
  done
  for f in "${TEMP_FILES[@]:-}"; do
    if [ -n "$f" ] && [ -e "$f" ]; then
      rm -rf "$f" >/dev/null 2>&1 || true
    fi
  done
}
trap cleanup EXIT

find_chrome_or_edge() {
  for p in \
    "/Applications/Google Chrome.app" \
    "$HOME/Applications/Google Chrome.app" \
    "/Applications/Microsoft Edge.app" \
    "$HOME/Applications/Microsoft Edge.app"; do
    if [ -d "$p" ]; then
      echo "$p"
      return 0
    fi
  done
  return 1
}

find_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  for p in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv"; do
    if [ -x "$p" ]; then
      echo "$p"
      return 0
    fi
  done
  return 1
}

check_python_312_plus() {
  for py in python3 python3.13 python3.12 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12; do
    if command -v "$py" >/dev/null 2>&1; then
      if "$py" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
        echo "$("$py" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")') ($py)"
        return 0
      fi
    fi
  done
  local uv_bin
  if uv_bin="$(find_uv)"; then
    local found_py
    if found_py="$("$uv_bin" python find ">=3.12" 2>/dev/null || true)"; then
      if [ -n "$found_py" ] && [ -x "$found_py" ]; then
        echo "$("$found_py" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")') ($found_py)"
        return 0
      fi
    fi
  fi
  return 1
}

install_chrome() {
  log "正在为当前电脑自动安装 Google Chrome（独立桌面窗口所需）..."
  if command -v brew >/dev/null 2>&1; then
    if brew install --cask google-chrome; then
      ok "已通过 Homebrew 安装 Google Chrome"
      return 0
    fi
    warn "Homebrew 安装未成功，尝试从 Google 官方直接下载安装包..."
  fi

  local tmp_root tmp_dmg tmp_mnt app_src dest_app
  tmp_root="$(mktemp -d "${TMPDIR:-/tmp}/paper-chrome.XXXXXXXX")" || return 1
  TEMP_FILES+=("$tmp_root")
  tmp_dmg="$tmp_root/GoogleChrome.dmg"
  tmp_mnt="$tmp_root/mount"
  mkdir "$tmp_mnt" || return 1

  if ! curl -fL --progress-bar "https://dl.google.com/chrome/mac/universal/stable/GGRO/googlechrome.dmg" -o "$tmp_dmg"; then
    warn "Google Chrome 安装包下载失败"
    return 1
  fi
  if ! /usr/bin/hdiutil attach "$tmp_dmg" -mountpoint "$tmp_mnt" -nobrowse -quiet; then
    warn "Google Chrome DMG 镜像挂载失败"
    return 1
  fi
  MOUNTED_VOLS+=("$tmp_mnt")

  app_src="$(find "$tmp_mnt" -maxdepth 2 -name "Google Chrome.app" -print -quit)"
  if [ -z "$app_src" ] || [ ! -d "$app_src" ]; then
    warn "挂载的 DMG 中未找到 Google Chrome.app"
    return 1
  fi

  if [ -w "/Applications" ]; then
    dest_app="/Applications/Google Chrome.app"
  else
    mkdir -p "$HOME/Applications"
    dest_app="$HOME/Applications/Google Chrome.app"
  fi
  if ! /usr/bin/ditto "$app_src" "$dest_app"; then
    warn "复制 Google Chrome.app 到 $dest_app 失败"
    return 1
  fi
  /usr/bin/xattr -dr com.apple.quarantine "$dest_app" >/dev/null 2>&1 || true
  /usr/bin/hdiutil detach "$tmp_mnt" -quiet >/dev/null 2>&1 || true
  ok "已安装 Google Chrome 至 $dest_app"
}

ensure_xcode_clt() {
  if xcode-select -p >/dev/null 2>&1 && command -v swiftc >/dev/null 2>&1; then
    ok "Xcode Command Line Tools 与 swiftc 已就绪"
    return 0
  fi
  warn "未检测到 Xcode Command Line Tools（用于本地离线 Mac Vision OCR 文字识别）"
  if [ "$CHECK_ONLY" -eq 1 ]; then
    return 1
  fi
  if [ ! -t 0 ]; then
    warn "当前为非交互终端，自动跳过等待 Xcode Command Line Tools 安装（核心检索不受影响；后续需要离线 OCR 时请手动运行 xcode-select --install）"
    return 0
  fi
  log "正在唤起系统 Xcode Command Line Tools 安装弹窗，请在弹出窗口中点击「安装」..."
  xcode-select --install >/dev/null 2>&1 || true
  log "等待安装完成中（若暂时不需要本地离线 OCR，可输入 s 并按回车跳过此步）..."
  while true; do
    if xcode-select -p >/dev/null 2>&1 && command -v swiftc >/dev/null 2>&1; then
      ok "Xcode Command Line Tools 安装完成"
      return 0
    fi
    local skip_key=""
    read -r -t 4 skip_key || true
    if [ "$skip_key" = "s" ] || [ "$skip_key" = "S" ]; then
      warn "已跳过 Xcode Command Line Tools（核心检索与云端解析不受影响，后续需要离线 OCR 时运行 xcode-select --install 即可）"
      return 0
    fi
  done
}

echo "================================================================"
echo "  个人rag知识库 (Paper RAG Studio) — 环境检测与一键部署"
echo "================================================================"
echo "工作目录: $PROJECT_DIR"
echo ""

OS_NAME="$(uname -s)"
ARCH_NAME="$(uname -m)"
if [ "$OS_NAME" != "Darwin" ]; then
  warn "检测到当前系统为 $OS_NAME（本一键桌面安装包针对 macOS 优化）。"
  echo "在 Windows / Linux 上请安装 uv 后在当前目录运行："
  echo "  uv sync --python 3.12 --no-dev && uv run paper-rag-studio"
  exit 1
fi
ok "操作系统: macOS ($ARCH_NAME)"

AVAIL_GB="$(df -k "$PROJECT_DIR" | awk 'NR==2 {printf "%.1f", $4/1048576}')"
ok "当前磁盘可用空间: ${AVAIL_GB} GB（建议预留 >= 3 GB）"
echo ""

# ---- Step 1: Check / Install Xcode CLT ----
log "1/6 检测 Xcode Command Line Tools..."
ensure_xcode_clt || true

# ---- Step 2: Check / Install Chrome or Edge ----
log "2/6 检测 Google Chrome / Microsoft Edge..."
if BROWSER_APP="$(find_chrome_or_edge)"; then
  ok "已安装独立窗口浏览器: $BROWSER_APP"
else
  warn "未检测到 Google Chrome 或 Microsoft Edge"
  if [ "$CHECK_ONLY" -eq 0 ]; then
    if ! install_chrome; then
      warn "自动安装 Google Chrome 未成功，已降级继续安装（不影响核心后台，稍后可手动安装 Chrome/Edge 或直接用系统默认浏览器打开）"
    fi
  fi
fi

# ---- Step 3: Check / Install uv & Python 3.12+ ----
log "3/6 检测 uv 与 Python 3.12+..."
if UV_BIN="$(find_uv)"; then
  ok "已安装 uv: $UV_BIN ($("$UV_BIN" --version))"
else
  warn "未检测到 uv 包管理器"
  if [ "$CHECK_ONLY" -eq 0 ]; then
    log "正在下载安装 uv（自动托管 Python 3.12 与离线虚拟环境）..."
    if ! curl -Lsf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1; then
      err "安装工具下载失败。请检查网络后重新运行安装程序。"
      exit 1
    fi
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    UV_BIN="$(find_uv)" || { err "安装工具还未就绪。请关闭窗口，重新双击安装。"; exit 1; }
    ok "uv 安装完成: $UV_BIN"
  fi
fi

if PY_INFO="$(check_python_312_plus)"; then
  ok "已就绪 Python >= 3.12: $PY_INFO"
else
  warn "未检测到 Python 3.12+"
  if [ "$CHECK_ONLY" -eq 0 ]; then
    log "正在通过 uv 下载安装 Python 3.12..."
    if ! "$UV_BIN" python install 3.12 >/dev/null 2>&1; then
      warn "默认 Python 下载源连接异常，自动切换国内镜像重试..."
      if ! UV_PYTHON_INSTALL_MIRROR="https://registry.npmmirror.com/-/binary/python-build-standalone" "$UV_BIN" python install 3.12 >/dev/null 2>&1; then
        warn "主镜像重试失败，尝试备用高校镜像..."
        UV_PYTHON_INSTALL_MIRROR="https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone" "$UV_BIN" python install 3.12 >/dev/null 2>&1 || {
          err "运行环境下载未完成。请检查网络和磁盘空间后重试。"
          exit 1
        }
      fi
    fi
    ok "Python 3.12 安装完成"
  fi
fi

# ---- Check local model status (helpful in both check-only & install modes) ----
# Verify required model files and their byte sizes, so a truncated download is not
# mistaken for a ready cache. Prints "<qwen> <bge>" as 0/1 flags.
model_cache_status() {
  local py="" uv_bin="${UV_BIN:-}" uv_py="" cfg_path="$PROJECT_DIR/config.toml"
  if [ -x "$PROJECT_DIR/.venv/bin/python" ]; then
    py="$PROJECT_DIR/.venv/bin/python"
  fi
  if [ -z "$py" ]; then
    for cand in python3.13 python3.12 python3; do
      if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
        py="$cand"; break
      fi
    done
  fi
  if [ -z "$py" ]; then
    [ -n "$uv_bin" ] || uv_bin="$(find_uv 2>/dev/null || true)"
    if [ -n "$uv_bin" ]; then
      uv_py="$("$uv_bin" python find ">=3.12" 2>/dev/null || true)"
      if [ -n "$uv_py" ] && [ -x "$uv_py" ]; then
        py="$uv_py"
      fi
    fi
  fi
  if [ -z "$py" ]; then echo "0 0"; return; fi
  if [ ! -f "$cfg_path" ] && [ -f "$PROJECT_DIR/config.example.toml" ]; then
    cfg_path="$PROJECT_DIR/config.example.toml"
  fi
  "$py" "$PROJECT_DIR/src/paper_rag/model_cache.py" "$cfg_path" 2>/dev/null \
    | "$py" -c 'import json,sys; d=json.load(sys.stdin); print(int(d["qwen"]), int(d["bge"]))' 2>/dev/null \
    || echo "0 0"
}

if [ "$CHECK_ONLY" -eq 1 ]; then
  read -r QWEN_OK BGE_OK <<<"$(model_cache_status)"
  echo ""
  log "模型缓存检查:"
  [ "$QWEN_OK" = "1" ] && ok "Qwen3-Embedding-0.6B INT8 已就绪" || warn "Qwen3-Embedding-0.6B 缓存不完整或尚未下载（正式安装时会自动下载约 600MB）"
  [ "$BGE_OK" = "1" ] && ok "bge-reranker-v2-m3-int8 已就绪" || warn "bge-reranker-v2-m3-int8 缓存不完整或尚未下载（正式安装时会自动下载约 560MB）"
  echo ""
  ok "环境预检结束（--check-only 未修改任何文件）。"
  exit 0
fi

init_user_config

# ---- Step 4: uv sync virtual environment ----
echo ""
log "4/6 创建 Python 3.12 虚拟环境并安装核心依赖..."
if ! "$UV_BIN" sync --python 3.12 --no-dev >/dev/null 2>&1; then
  warn "组件安装未完成，正在换一个下载地址重试…"
  UV_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple" "$UV_BIN" sync --python 3.12 --no-dev >/dev/null 2>&1 || {
    err "组件安装未完成。请检查网络、磁盘空间和安装目录的写入权限，再重新安装。"
    exit 1
  }
fi
ok "Python 运行环境与依赖包安装完成"

# ---- Step 5: Ensure offline AI models cached ----
log "5/6 检测并预下载本地离线 AI 向量与重排模型..."
read -r QWEN_OK BGE_OK <<<"$(model_cache_status)"
if [ "$QWEN_OK" = "1" ] && [ "$BGE_OK" = "1" ]; then
  ok "检测到本地离线模型缓存已完整存在，跳过联网下载"
else
  export HF_HUB_DOWNLOAD_TIMEOUT=120
  export HF_HUB_ETAG_TIMEOUT=30
  export HF_HUB_DISABLE_XET=1
  if ! curl -fsI --max-time 3 https://huggingface.co >/dev/null 2>&1; then
    export HF_ENDPOINT="https://hf-mirror.com"
    warn "直连 Hugging Face 较慢/受限，已自动启用国内镜像: $HF_ENDPOINT"
  fi
  if ! "$PROJECT_DIR/.venv/bin/python" -m paper_rag.cli --config "$PROJECT_DIR/config.toml" warmup; then
    err "本地检索模型尚未准备好。请检查网络后重试，或使用内置模型的 Full 完整包。"
    exit 1
  fi
  ok "本地 AI 模型预下载与校验完成"
fi

# ---- Step 6: Seed starter folders, build .app, load LaunchAgent ----
log "6/6 初始化知识库模板、生成桌面 App 并启动本地后台服务..."
"$PROJECT_DIR/.venv/bin/python" -m paper_rag.cli --config "$PROJECT_DIR/config.toml" seed-templates --project default >/dev/null 2>&1 || { err "无法初始化知识库。请检查安装目录是否可写。"; exit 1; }
"$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/scripts/build_macos_app.py" >/dev/null 2>&1 || {
  err "创建桌面应用未完成。请确认安装目录和桌面允许写入后再试。"
  exit 1
}

VENV_PY="$PROJECT_DIR/.venv/bin/python"
EXPECTED_VERSION="$("$VENV_PY" -c '
import re, sys
from pathlib import Path
text = Path(sys.argv[1]).read_text(encoding="utf-8")
m = re.search(r"__version__\s*=\s*\"([^\"]+)\"", text)
print(m.group(1) if m else "")
' "$PROJECT_DIR/src/paper_rag/__init__.py" 2>/dev/null || true)"

stop_detached_project_backend() {
  "$VENV_PY" - "$PROJECT_DIR" <<'PY'
import os
import re
import signal
import subprocess
import sys
import time

roots = {
    os.path.abspath(sys.argv[1]).rstrip("/"),
    os.path.realpath(sys.argv[1]).rstrip("/"),
}
boundary_res = [
    re.compile(rf'(^|[\s"\'=]){re.escape(r)}([/\\"\'\s]|$)')
    for r in roots if r
]
my_pid = os.getpid()
parent_pid = os.getppid()

out = subprocess.check_output(["/bin/ps", "-eo", "pid=,command="], text=True, errors="replace")
targets = []
for line in out.splitlines():
    line = line.strip()
    if not line:
        continue
    parts = line.split(None, 1)
    if len(parts) < 2:
        continue
    try:
        pid = int(parts[0])
    except ValueError:
        continue
    if pid in (my_pid, parent_pid):
        continue
    cmd = parts[1]
    is_studio = ("paper_rag.web_server" in cmd) or ("paper-rag-studio" in cmd)
    if is_studio and any(rx.search(cmd) for rx in boundary_res):
        targets.append(pid)

for pid in targets:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass

if targets:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        alive = []
        for pid in targets:
            try:
                os.kill(pid, 0)
                alive.append(pid)
            except OSError:
                pass
        if not alive:
            break
        time.sleep(0.15)
    for pid in targets:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    print(f"STOPPED:{','.join(str(p) for p in targets)}")
PY
}

port_8765_in_use() {
  "$VENV_PY" - <<'PY'
import socket, sys
for family, addr in ((socket.AF_INET, ("127.0.0.1", 8765)), (socket.AF_INET6, ("::1", 8765))):
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            if s.connect_ex(addr) == 0:
                sys.exit(0)
    except OSError:
        pass
sys.exit(1)
PY
}

probe_project_health() {
  "$VENV_PY" - "$PROJECT_DIR/config.toml" "$EXPECTED_VERSION" <<'PY'
import json
import os
import sys
import urllib.request

expected_cfg = os.path.realpath(sys.argv[1])
expected_ver = sys.argv[2]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open("http://127.0.0.1:8765/api/health", timeout=1.5) as resp:
        if resp.status != 200:
            print(f"HTTP_{resp.status}")
            sys.exit(2)
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
except Exception:
    print("UNREACHABLE")
    sys.exit(1)

if not isinstance(data, dict) or data.get("ok") is not True or data.get("app") != "Paper RAG Studio":
    print(f"FOREIGN_HTTP:{json.dumps(data, ensure_ascii=False)}")
    sys.exit(3)

actual_cfg_raw = str(data.get("config_path", "") or "")
actual_cfg = os.path.realpath(actual_cfg_raw) if actual_cfg_raw else ""
actual_ver = str(data.get("version", "") or "")
if actual_cfg != expected_cfg:
    print(f"CONFIG_MISMATCH:expected={expected_cfg} actual={actual_cfg}")
    sys.exit(4)
if expected_ver and actual_ver != expected_ver:
    print(f"VERSION_MISMATCH:expected={expected_ver} actual={actual_ver}")
    sys.exit(5)

print(f"OK:{actual_ver}")
sys.exit(0)
PY
}

SAFE_USER="$(/usr/bin/id -un | tr -c 'A-Za-z0-9_-' '-' | sed 's/^-*//;s/-*$//')"
[ -n "$SAFE_USER" ] || SAFE_USER="user"
LABEL="local.${SAFE_USER}.paper-rag-studio"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"
UID_NUM="$(/usr/bin/id -u)"

/bin/launchctl bootout "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
DETACHED_STOPPED="$(stop_detached_project_backend || true)"
if [ -n "$DETACHED_STOPPED" ]; then
  log "已停止本项目的旧版后台，正在更新。"
fi

for _ in $(seq 1 15); do
  if ! port_8765_in_use; then
    break
  fi
  sleep 0.2
done

if port_8765_in_use; then
  err "工作台的连接地址正被占用。请先关闭另一份 PaperRAG，再重新安装。"
  exit 1
fi

if ! /bin/launchctl bootstrap "gui/$UID_NUM" "$PLIST_PATH" 2>/dev/null ||
   ! /bin/launchctl kickstart -k "gui/$UID_NUM/$LABEL" 2>/dev/null; then
  err "工作台未能启动。请在系统设置中允许后台运行，然后重新安装。"
  exit 1
fi

HEALTH_STATUS="UNREACHABLE"
for _ in $(seq 1 30); do
  if HEALTH_STATUS="$(probe_project_health)"; then
    break
  fi
  sleep 0.3
done

if [[ "$HEALTH_STATUS" == OK:* ]]; then
  ok "本地后台服务已启动 (http://127.0.0.1:8765, v${HEALTH_STATUS#OK:})"
elif [[ "$HEALTH_STATUS" == CONFIG_MISMATCH:* || "$HEALTH_STATUS" == VERSION_MISMATCH:* || "$HEALTH_STATUS" == FOREIGN_HTTP:* ]]; then
  err "检测到其他版本的工作台。请关闭另一份 PaperRAG 后重试。"
  exit 1
elif port_8765_in_use; then
  err "工作台暂时没有回应。请稍后重新打开，确认没有同时运行另一份 PaperRAG。"
  exit 1
else
  err "桌面应用已创建，但工作台还没有启动。请稍后双击桌面图标重新检查。"
  exit 1
fi

APP_BUNDLE="/Applications/个人rag知识库.app"
[ -d "$HOME/Applications/个人rag知识库.app" ] && APP_BUNDLE="$HOME/Applications/个人rag知识库.app"
[ -d "$HOME/Desktop/个人rag知识库.app" ] && APP_BUNDLE="$HOME/Desktop/个人rag知识库.app"

echo ""
echo "================================================================"
echo "  安装成功！桌面已生成「个人rag知识库.app」"
echo "================================================================"
echo "1) 以后只需双击桌面「个人rag知识库」即可打开使用。"
echo "2) 如需接入 Codex / WorkBuddy / Antigravity / Claude 等 Agent，请在对应客户端 MCP 中填写："
echo ""
echo "   command: $PROJECT_DIR/.venv/bin/paper-rag-mcp"
echo "   env:"
echo "     PAPER_RAG_CONFIG = $PROJECT_DIR/config.toml"
echo "     HF_HUB_OFFLINE   = 1"
echo ""

if [ "$SKIP_LAUNCH" -eq 0 ] && [ -d "$APP_BUNDLE" ]; then
  log "正在为你打开「个人rag知识库」..."
  /usr/bin/open "$APP_BUNDLE" 2>/dev/null || warn "安装已完成，请双击桌面图标打开工作台。"
fi
