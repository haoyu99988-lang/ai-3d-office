#!/bin/zsh
# 一键恢复 WorkBuddy·千问 (qwen4-max) 与 Kimi (kimi-k3.2-flash) 无头直连
unset CODEBUDDY_FORCE_HEADLESS_BUNDLE
unset CODEBUDDY_FORCE_LITE_WB_BUNDLE
export PATH="$HOME/.local/node/bin:$HOME/.local/bin:$PATH"

clear
echo "================================================================="
echo "🚀 WorkBuddy·千问 + Kimi 联合授权修复向导（一次登录，双工位恢复）"
echo "================================================================="
echo "👉 原因：腾讯 CodeBuddy CLI OAuth 凭证已过期（401），导致"
echo "   WorkBuddy (qwen4-max) 与 Kimi (kimi-k3.2-flash) 同时断连。"
echo ""
echo "👉 请按以下 3 步操作（约 20 秒）："
echo "   1. 若弹出“Do you trust the files in this folder?”，直接按【回车】"
echo "   2. 进入交互界面后，输入  /login  并按【回车】，在弹出的浏览器点同意授权"
echo "   3. 看到登录成功提示后，输入  /exit  或按 Ctrl+C 退出，下面将自动实机验通！"
echo "================================================================="
echo ""

cd "$HOME/Downloads/AI_3D_Office" || cd /tmp
"$HOME/.local/bin/codebuddy"

echo ""
echo "🔍 正在实机验通 WorkBuddy (qwen4-max) 与 Kimi (kimi-k3.2-flash)..."
echo -n "  [1/2] WorkBuddy·千问 (qwen4-max): "
WB_OUT=$("$HOME/.local/bin/codebuddy" -p --model qwen4-max --tools "" --no-session-persistence "只回复：OK" 2>&1)
if echo "$WB_OUT" | grep -qi "401\|Authentication required"; then
  echo "❌ 仍未授权（$WB_OUT）"
else
  echo "✅ 直连恢复！回复：$WB_OUT"
  rm -f "$HOME/.workbuddy/auth/workbuddy-desktop.info.logged-out" 2>/dev/null || true
fi

echo -n "  [2/2] Kimi 调研专家 (kimi-k3.2-flash): "
KM_OUT=$("$HOME/.local/bin/codebuddy" -p --model kimi-k3.2-flash --tools "" --no-session-persistence "只回复：OK" 2>&1)
if echo "$KM_OUT" | grep -qi "401\|Authentication required"; then
  echo "❌ 仍未授权（$KM_OUT）"
else
  echo "✅ 直连恢复！回复：$KM_OUT"
fi

echo ""
echo "🎉 完成！按任意键关闭此窗口。"
read -k 1
