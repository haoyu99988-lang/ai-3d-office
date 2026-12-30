#!/bin/bash
export PATH="$HOME/.local/node/bin:$HOME/.local/bin:$PATH"
export MUSE_NO_AUTO_UPDATE=1

# 自动检测当前系统是否开启了代理（用新加坡手机热点直连时不设代理，开小火箭时自动继承）
HTTP_EN=$(scutil --proxy | awk '/HTTPEnable/{print $3}')
HTTP_HOST=$(scutil --proxy | awk '/HTTPProxy/{print $3}')
HTTP_PORT=$(scutil --proxy | awk '/HTTPPort/{print $3}')
if [ "$HTTP_EN" = "1" ] && [ -n "$HTTP_HOST" ] && [ -n "$HTTP_PORT" ]; then
  export HTTP_PROXY="http://${HTTP_HOST}:${HTTP_PORT}"
  export HTTPS_PROXY="http://${HTTP_HOST}:${HTTP_PORT}"
  echo "🌐 检测到系统代理已开启：${HTTPS_PROXY}"
else
  unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy
  echo "📶 当前无系统代理，将通过当前网络（如新加坡热点）直连 Meta..."
fi

clear
echo "=========================================================="
echo "🚀 Meta 官方 Muse Code CLI 一键登录助手"
echo "👉 看到 8 位授权码后按【回车】打开浏览器，点 Approve 即可"
echo "✅ 登录成功后凭据会保存在 ~/.config/muse/auth.json"
echo "   之后回到 3D 办公室点击「刷新扫描」，Muse 即自动变绿直连！"
echo "=========================================================="
echo ""
"$HOME/.local/bin/muse" login
echo ""
echo "🎉 如果上面显示 Signed in，现在可以直接关闭此窗口了。"
read -n 1 -s -r -p "按任意键退出..."
