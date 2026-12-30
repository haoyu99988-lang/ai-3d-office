#!/bin/zsh
# 一键休眠关闭 AI 协同办公室（释放全部本地进程与内存，有任务时再按需唤起）
echo "🌙 正在休眠关闭 AI 协同办公室本地服务..."
PIDS=$(lsof -iTCP:8765 -sTCP:LISTEN -t 2>/dev/null)
if [ -n "$PIDS" ]; then
  kill $PIDS 2>/dev/null
  echo "  ✅ 已关闭 8765 端口服务进程 ($PIDS)"
else
  echo "  ℹ️ 办公室服务当前未运行"
fi
pkill -f "AI_3D_Office/watch_shared_wakeup.py" 2>/dev/null && echo "  ✅ 已停止后台共享文件夹监听器" || true
echo ""
echo "✨ 已进入零耗电休眠状态！需要协同办公时双击「启动3D办公室.command」即可秒开。"
sleep 2
