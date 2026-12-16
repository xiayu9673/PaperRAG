#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

# 清除可能因网络传输附加的隔离属性，免去弹窗拦截
/usr/bin/xattr -dr com.apple.quarantine "$DIR" >/dev/null 2>&1 || true

result=0
./install.sh || result=$?
if [ "$result" -ne 0 ]; then
  echo "安装未完成。请按上方提示处理后重新双击安装。"
  echo "如需请人协助，请只提供失败步骤，遮住姓名、路径和密钥。"
fi

echo ""
read -r -p "按回车键退出此窗口..." || true
exit "$result"
