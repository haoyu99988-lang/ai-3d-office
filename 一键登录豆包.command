#!/bin/zsh
export PATH="$HOME/.local/node/bin:$HOME/.local/bin:$PATH"
unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
export NO_PROXY="*"

clear
echo "============================================================"
echo "🚀 AI 3D 办公室 · 豆包 CLI 一键扫码登录助手"
echo "⚠️  请先在顶部菜单栏暂时关闭 Shadowrocket（或切到国内直连）"
echo "============================================================"
echo ""
echo ">>> 正在生成豆包登录二维码（会自动用「预览」弹出高清图片，用手机豆包或飞书扫码即可）..."

python3 - <<'PY'
import subprocess, os, re, sys
env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
env["PATH"] = os.path.expanduser("~/.local/node/bin") + ":" + os.path.expanduser("~/.local/bin") + ":" + env.get("PATH", "")
p = subprocess.Popen(
    [os.path.expanduser("~/.local/bin/doubao"), "login", "--qr=png"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, env=env
)
opened = False
try:
    for line in p.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        if not opened:
            m = re.search(r'(/[^\s"\']+\.png)', line)
            if m and os.path.exists(m.group(1)):
                subprocess.Popen(["open", "-a", "Preview", m.group(1)])
                print("📸 已用「预览」打开豆包二维码图片，请用手机豆包或飞书扫码确认！", flush=True)
                opened = True
    rc = p.wait()
    if rc == 0:
        print("\n✅ 豆包 CLI 扫码登录成功！")
    else:
        print(f"\n⚠️ 豆包登录退出码={rc}（如提示无法连接登录服务，请确认小火箭已临时关闭后重新双击本脚本）")
except KeyboardInterrupt:
    p.terminate()
    print("\n已取消。")
PY

echo ""
echo "============================================================"
echo "👉 1. 现在可以把 Shadowrocket（小火箭）重新打开了"
echo "👉 2. 回到 3D 办公室点一下「刷新扫描」，豆包立刻变绿「实机直连」！"
echo "============================================================"
read -k1 "?按任意键关闭本窗口..."
