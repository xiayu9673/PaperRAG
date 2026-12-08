#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

# 清除可能因网络传输附加的隔离属性，免去弹窗拦截
/usr/bin/xattr -dr com.apple.quarantine "$DIR" >/dev/null 2>&1 || true

./install.sh || {
  echo ""
  echo "安装过程出现提示或错误，请查看上方日志。"
}

echo ""
read -r -p "按回车键退出此窗口..."
