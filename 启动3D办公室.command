#!/bin/zsh
# 按需唤起 AI 协同办公室（零空闲 LLM Token 消耗；若已在运行则直接打开网页）
cd "$(dirname "$0")"
if lsof -iTCP:8765 -sTCP:LISTEN -t >/dev/null 2>&1; then
  echo "✅ AI 协同办公室已在运行，直接打开浏览器..."
  open "http://127.0.0.1:8765"
  exit 0
fi
echo "🚀 正在按需唤起 AI 协同办公室 (http://127.0.0.1:8765)..."
echo "💡 提示：本地服务空闲时消耗 0 Token；用完后双击「休眠关闭办公室.command」即可彻底释放内存。"
(sleep 2 && open "http://127.0.0.1:8765") &
PYTHON_BIN="/Library/Frameworks/Python.framework/Versions/3.10/bin/python3"
[ -x "$PYTHON_BIN" ] || PYTHON_BIN="$(command -v python3)"
"$PYTHON_BIN" -u server.py
