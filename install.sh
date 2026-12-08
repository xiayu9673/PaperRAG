#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# 个人rag知识库 (Paper RAG Studio) — 一键环境检测与自动安装脚本
# 用法:
#   ./install.sh              # 检测必备环境（缺则自动下载安装），建库并启动桌面软件
#   ./install.sh --check-only # 仅检测当前电脑环境与模型缓存，不做任何安装或修改
# ==============================================================================

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

CHECK_ONLY=0
SKIP_LAUNCH=0
for arg in "$@"; do
  case "$arg" in
    --check-only) CHECK_ONLY=1 ;;
    --no-launch) SKIP_LAUNCH=1 ;;
    -h|--help)
      echo "用法: ./install.sh [--check-only] [--no-launch]"
      exit 0
      ;;
  esac
done

# Common user bin paths (for uv, Homebrew on Apple Silicon & Intel)
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

log()  { printf "\033[1;34m[PaperRAG]\033[0m %s\n" "$*"; }
ok()   { printf "\033[1;32m  ✓\033[0m %s\n" "$*"; }
warn() { printf "\033[1;33m  !\033[0m %s\n" "$*"; }
err()  { printf "\033[1;31m  ✕\033[0m %s\n" "$*" >&2; }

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

  local tmp_dmg tmp_mnt app_src dest_app
  tmp_dmg="$(mktemp /tmp/googlechrome_XXXXXX.dmg)"
  tmp_mnt="$(mktemp -d /tmp/chrome_mount_XXXXXX)"
  TEMP_FILES+=("$tmp_dmg" "$tmp_mnt")

  curl -fL --progress-bar "https://dl.google.com/chrome/mac/universal/stable/GGRO/googlechrome.dmg" -o "$tmp_dmg"
  /usr/bin/hdiutil attach "$tmp_dmg" -mountpoint "$tmp_mnt" -nobrowse -quiet
  MOUNTED_VOLS+=("$tmp_mnt")

  app_src="$(find "$tmp_mnt" -maxdepth 2 -name "Google Chrome.app" -print -quit)"
  if [ -z "$app_src" ] || [ ! -d "$app_src" ]; then
    err "挂载的 DMG 中未找到 Google Chrome.app"
    return 1
  fi

  if [ -w "/Applications" ]; then
    dest_app="/Applications/Google Chrome.app"
  else
    mkdir -p "$HOME/Applications"
    dest_app="$HOME/Applications/Google Chrome.app"
  fi
  /usr/bin/ditto "$app_src" "$dest_app"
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
  log "正在唤起系统 Xcode Command Line Tools 安装弹窗，请在弹出窗口中点击「安装」..."
  xcode-select --install >/dev/null 2>&1 || true
  log "等待安装完成中（若暂时不需要本地离线 OCR，可输入 s 并按回车跳过此步）..."
  while true; do
    if xcode-select -p >/dev/null 2>&1 && command -v swiftc >/dev/null 2>&1; then
      ok "Xcode Command Line Tools 安装完成"
      return 0
    fi
    local skip_key=""
    if [ -t 0 ]; then
      read -r -t 4 skip_key || true
      if [ "$skip_key" = "s" ] || [ "$skip_key" = "S" ]; then
        warn "已跳过 Xcode Command Line Tools（核心检索与云端解析不受影响，后续需要离线 OCR 时运行 xcode-select --install 即可）"
        return 0
      fi
    else
      sleep 4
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
    install_chrome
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
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    UV_BIN="$(find_uv)"
    ok "uv 安装完成: $UV_BIN"
  fi
fi

if PY_INFO="$(check_python_312_plus)"; then
  ok "已就绪 Python >= 3.12: $PY_INFO"
else
  warn "未检测到 Python 3.12+"
  if [ "$CHECK_ONLY" -eq 0 ]; then
    log "正在通过 uv 下载安装 Python 3.12..."
    "$UV_BIN" python install 3.12
    ok "Python 3.12 安装完成"
  fi
fi

# ---- Check local model status (helpful in both check-only & install modes) ----
QWEN_ONNX="$PROJECT_DIR/knowledge_base/.cache/qwen3-onnx/onnx/model_int8.onnx"
RERANK_DIR="$PROJECT_DIR/knowledge_base/.cache/fastembed/models--onnx-community--bge-reranker-v2-m3-ONNX"

if [ "$CHECK_ONLY" -eq 1 ]; then
  echo ""
  log "模型缓存检查:"
  [ -f "$QWEN_ONNX" ] && ok "Qwen3-Embedding-0.6B INT8 已就绪" || warn "Qwen3-Embedding-0.6B 尚未下载（正式安装时会自动下载约 600MB）"
  [ -d "$RERANK_DIR" ] && ok "bge-reranker-v2-m3-int8 已就绪" || warn "bge-reranker-v2-m3-int8 尚未下载（正式安装时会自动下载约 560MB）"
  echo ""
  ok "环境预检结束（--check-only 未修改任何文件）。"
  exit 0
fi

# ---- Step 4: uv sync virtual environment ----
echo ""
log "4/6 创建 Python 3.12 虚拟环境并安装核心依赖..."
if ! "$UV_BIN" sync --python 3.12 --no-dev; then
  warn "默认 PyPI 源连接异常，自动切换清华大学 PyPI 镜像重试..."
  UV_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple" "$UV_BIN" sync --python 3.12 --no-dev
fi
ok "Python 运行环境与依赖包安装完成"

# ---- Step 5: Ensure offline AI models cached ----
log "5/6 检测并预下载本地离线 AI 向量与重排模型..."
if [ -f "$QWEN_ONNX" ] && [ -d "$RERANK_DIR" ]; then
  ok "检测到本地离线模型缓存已完整存在，跳过联网下载"
else
  if ! curl -fsI --max-time 3 https://huggingface.co >/dev/null 2>&1; then
    export HF_ENDPOINT="https://hf-mirror.com"
    warn "直连 Hugging Face 较慢/受限，已自动启用国内镜像: $HF_ENDPOINT"
  fi
  "$PROJECT_DIR/.venv/bin/python" -c '
from pathlib import Path
from paper_rag.config import load_config
from paper_rag.embedder import LocalEmbedder
from paper_rag.reranker import LocalReranker

cfg = load_config(Path("config.toml"))
print("  -> 正在下载/校验向量模型:", cfg.embedding.model_name)
emb = LocalEmbedder(model_name=cfg.embedding.model_name, cache_dir=cfg.model_cache_dir)
_ = emb.embed_query("模型预热测试")
print("  -> 正在下载/校验重排模型:", cfg.reranker.model_name)
rr = LocalReranker(model_name=cfg.reranker.model_name, cache_dir=cfg.model_cache_dir)
_ = rr.score("测试", ["测试片段"])
print("  -> 双模型本地缓存准备完毕！")
'
  ok "本地 AI 模型预下载与校验完成"
fi

# ---- Step 6: Seed starter folders, build .app, load LaunchAgent ----
log "6/6 初始化知识库模板、生成桌面 App 并启动本地后台服务..."
"$PROJECT_DIR/.venv/bin/python" -c '
from pathlib import Path
from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine

cfg = load_config(Path("config.toml"))
cfg.ensure_directories()
eng = DualKnowledgeEngine(cfg)
try:
    eng.seed_theory_templates()
    eng.seed_primary_project_templates("default")
finally:
    eng.close()
'
"$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/scripts/build_macos_app.py"

SAFE_USER="$(/usr/bin/id -un | tr -c 'A-Za-z0-9_-' '-' | sed 's/^-*//;s/-*$//')"
[ -n "$SAFE_USER" ] || SAFE_USER="user"
LABEL="local.${SAFE_USER}.paper-rag-studio"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"
UID_NUM="$(/usr/bin/id -u)"

/bin/launchctl bootout "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
/bin/launchctl bootstrap "gui/$UID_NUM" "$PLIST_PATH"
/bin/launchctl kickstart -k "gui/$UID_NUM/$LABEL"

for _ in $(seq 1 30); do
  if /usr/bin/curl --noproxy '*' -fsS --max-time 1 "http://127.0.0.1:8765/api/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.3
done

if /usr/bin/curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:8765/api/health" >/dev/null 2>&1; then
  ok "本地后台服务已启动 (http://127.0.0.1:8765)"
else
  warn "后台服务启动稍慢，请查看日志: $HOME/Library/Logs/paper-rag-studio.log"
fi

APP_BUNDLE="/Applications/个人rag知识库.app"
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
  /usr/bin/open "$APP_BUNDLE" || true
fi
