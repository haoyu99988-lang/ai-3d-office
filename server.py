#!/usr/bin/env python3
"""
AI 3D Office — Real Local Multi-AI Discovery, Live Invocation & Collaboration Server
Runs locally on http://127.0.0.1:8765
"""

import hmac
import ipaddress
import json
import os
import plistlib
import re
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, make_response, redirect, request, send_from_directory

import handoff_validator
import p0_core
import workspace_engine

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
WORKSPACE_DIR = BASE_DIR / "shared_workspace"
WORKSPACES_DIR = BASE_DIR / "workspaces"
WORKSPACE_ENGINE = workspace_engine.WorkspaceEngine(WORKSPACES_DIR)
CLAUDE_INBOX_DIR = WORKSPACE_DIR / "claude_inbox"
CLAUDE_OUTBOX_DIR = WORKSPACE_DIR / "claude_outbox"
AI_AGENT_SHARED_DIR = Path.home() / "Downloads" / "AI_Agent_Shared"
MUSE_INBOX_DIR = AI_AGENT_SHARED_DIR / "tasks" / "inbox"
MUSE_DONE_DIR = AI_AGENT_SHARED_DIR / "tasks" / "done"
MUSE_LOGS_DIR = AI_AGENT_SHARED_DIR / "logs"
SHARED_MEMORY_DIR = AI_AGENT_SHARED_DIR / "memory"
WORKING_MEMORY_FILE = SHARED_MEMORY_DIR / "working-memory.md"
GEMINI_INBOX_DIR = WORKSPACE_DIR / "gemini_inbox"
GEMINI_OUTBOX_DIR = WORKSPACE_DIR / "gemini_outbox"
for _d in (WORKSPACE_DIR, CLAUDE_INBOX_DIR, CLAUDE_OUTBOX_DIR, MUSE_INBOX_DIR, MUSE_DONE_DIR, MUSE_LOGS_DIR, SHARED_MEMORY_DIR, GEMINI_INBOX_DIR, GEMINI_OUTBOX_DIR):
    _d.mkdir(parents=True, exist_ok=True)
DUAL_SESSION_CONFIG_FILE = WORKSPACE_DIR / "dual_session_config.json"
PROTOCOL_FILE = WORKSPACE_DIR / "OFFICE_PROTOCOL.md"
MISSIONS_CACHE_FILE = WORKSPACE_DIR / ".missions_cache.json"
PROVIDERS_FILE = Path.home() / ".ai_3d_office_providers.json"
LAN_TOKEN_FILE = Path.home() / ".ai_3d_office_lan_token"
LAN_COOKIE_NAME = "office_lan_token"
CLAUDE_CLI_BIN = str(Path.home() / ".local" / "bin" / "claude")

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600

_LOOPBACK_HOSTS = {"127.0.0.1:8765", "localhost:8765", "127.0.0.1", "localhost"}
_LOOPBACK_ORIGINS = {"http://127.0.0.1:8765", "http://localhost:8765"}
_LAN_IP_CACHE = {"ip": None, "ts": 0.0}


def get_lan_token():
    """Return persistent high-entropy LAN mobile access token (stored 0600 outside workspace)."""
    env_tok = (os.environ.get("AI_OFFICE_LAN_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    if LAN_TOKEN_FILE.is_file():
        try:
            tok = LAN_TOKEN_FILE.read_text(encoding="utf-8").strip()
            if len(tok) >= 10:
                return tok
        except Exception:
            pass
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    raw = "".join(secrets.choice(alphabet) for _ in range(12))
    tok = f"{raw[:4]}-{raw[4:8]}-{raw[8:12]}"
    try:
        LAN_TOKEN_FILE.write_text(tok + "\n", encoding="utf-8")
        os.chmod(LAN_TOKEN_FILE, 0o600)
    except Exception:
        pass
    return tok


_RFC1918_NETS = (
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
)


def _is_true_rfc1918_lan(cand: str) -> bool:
    """Strictly accept RFC1918 Wi-Fi/Ethernet LAN IPs; reject VPN/Shadowrocket 198.18.0.0/15 & link-local."""
    try:
        ip_obj = ipaddress.ip_address((cand or "").strip())
        return ip_obj.version == 4 and any(ip_obj in net for net in _RFC1918_NETS)
    except Exception:
        return False


def get_lan_ip():
    """Detect real Wi-Fi/Ethernet RFC1918 LAN IPv4 (en0/en1 first to bypass Shadowrocket 198.18.x.x TUN)."""
    now = time.time()
    if now - _LAN_IP_CACHE["ts"] < 15.0 and _LAN_IP_CACHE["ip"]:
        return _LAN_IP_CACHE["ip"]
    detected = None
    for iface in ("en0", "en1", "en2", "en3"):
        try:
            r = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True, timeout=2)
            cand = (r.stdout or "").strip()
            if _is_true_rfc1918_lan(cand):
                detected = cand
                break
        except Exception:
            pass
    if not detected:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("192.168.0.1", 80))
                cand = s.getsockname()[0]
                if _is_true_rfc1918_lan(cand):
                    detected = cand
            finally:
                s.close()
        except Exception:
            pass
    _LAN_IP_CACHE["ip"] = detected
    _LAN_IP_CACHE["ts"] = now
    return detected


def _allowed_hosts_and_origins():
    hosts = set(_LOOPBACK_HOSTS)
    origins = set(_LOOPBACK_ORIGINS)
    lan_ip = get_lan_ip()
    if lan_ip:
        hosts.add(f"{lan_ip}:8765")
        hosts.add(lan_ip)
        origins.add(f"http://{lan_ip}:8765")
    return hosts, origins, lan_ip


def _is_lan_authenticated(expected_token):
    cookie_tok = (request.cookies.get(LAN_COOKIE_NAME) or "").strip()
    if cookie_tok and hmac.compare_digest(cookie_tok, expected_token):
        return True
    hdr_tok = (request.headers.get("X-Office-Token") or "").strip()
    if hdr_tok and hmac.compare_digest(hdr_tok, expected_token):
        return True
    return False


_LAN_PIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>AI 像素办公室 · 局域网安全口令</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0f172a;color:#f8fafc;font-family:-apple-system,"PingFang SC",sans-serif;padding:18px;}
.card{width:100%;max-width:360px;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:24px;box-shadow:0 20px 50px rgba(0,0,0,.45);}
h1{font-size:18px;margin:0 0 8px;}p{font-size:13px;color:#94a3b8;line-height:1.5;margin:0 0 16px;}
input{width:100%;box-sizing:border-box;padding:12px 14px;border-radius:10px;border:1px solid #475569;background:#0f172a;color:#f8fafc;font-size:16px;font-family:Menlo,monospace;letter-spacing:1px;text-transform:uppercase;}
button{margin-top:12px;width:100%;padding:12px;border-radius:10px;border:none;background:#3b82f6;color:#fff;font-size:15px;font-weight:600;cursor:pointer;}
#err{color:#fbbf24;font-size:12px;margin-top:10px;min-height:16px;}
</style></head><body><div class="card">
<h1>🔐 AI 像素办公室 · 局域网验证</h1>
<p>同 Wi-Fi 手机端访问需要输入 Mac 端「📱 手机直连」显示的 12 位安全口令（或直接扫码打开）。验证一次后自动免密记住。</p>
<form id="f"><input id="tok" placeholder="XXXX-XXXX-XXXX" autocomplete="off" required/><button type="submit">验证并进入工作室</button><div id="err"></div></form>
</div><script>
document.getElementById("f").onsubmit=async(e)=>{e.preventDefault();const err=document.getElementById("err");err.textContent="验证中...";
const r=await fetch("/api/mobile_auth",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({token:document.getElementById("tok").value.trim().toUpperCase()})});
if(r.ok){location.replace("/");}else{const d=await r.json().catch(()=>({}));err.textContent=d.error||"口令不正确，请核对 Mac 端二维码弹窗";}};
</script></body></html>"""


@app.before_request
def _enforce_local_origin_security():
    """P0-4 + Mobile LAN Gate: Block DNS rebinding, CSRF, and unauthenticated LAN access."""
    host = (request.host or "").strip().lower()
    allowed_hosts, allowed_origins, _ = _allowed_hosts_and_origins()
    if host not in allowed_hosts:
        return jsonify({"error": "禁止非本机/非本局域网 Host 访问"}), 403

    is_loopback = host in _LOOPBACK_HOSTS
    if not is_loopback:
        expected_token = get_lan_token()
        # Allow token query login ONLY on GET / (sets HttpOnly SameSite=Strict cookie & strips query string)
        if request.method == "GET" and request.path == "/":
            q_tok = (request.args.get("token") or "").strip().upper()
            if q_tok and hmac.compare_digest(q_tok, expected_token):
                resp = make_response(redirect("/", code=302))
                resp.set_cookie(
                    LAN_COOKIE_NAME,
                    expected_token,
                    httponly=True,
                    samesite="Strict",
                    max_age=30 * 24 * 3600,
                    path="/",
                )
                return resp
        # Allow mobile PIN verification endpoint itself (enforces POST JSON same-origin below)
        if request.path != "/api/mobile_auth" and not _is_lan_authenticated(expected_token):
            if request.method == "GET" and not request.path.startswith("/api/"):
                return make_response(_LAN_PIN_HTML, 401, {"Content-Type": "text/html; charset=utf-8"})
            return jsonify({"error": "局域网访问需要安全口令验证，请使用 Mac 端扫码链接或输入口令", "auth_required": True}), 401

    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        origin = (request.headers.get("Origin") or "").strip().lower()
        if origin and origin not in allowed_origins:
            return jsonify({"error": "禁止跨源 POST 请求"}), 403
        sec_fetch = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch and sec_fetch not in ("same-origin", "none"):
            return jsonify({"error": "禁止跨站请求 (Sec-Fetch-Site)"}), 403
        referer = (request.headers.get("Referer") or "").strip()
        if not origin and referer:
            parsed = urllib.parse.urlparse(referer)
            ref_origin = f"{parsed.scheme}://{parsed.netloc}".lower()
            if ref_origin not in allowed_origins:
                return jsonify({"error": "禁止跨源 Referer 请求"}), 403
        if (request.mimetype or "").lower() != "application/json":
            return jsonify({"error": "仅允许 application/json 请求（拒绝简单跨站表单/文本提交）"}), 403

# Global runtime state (thread-safe, re-entrant lock prevents nested-call deadlocks)
STATE_LOCK = threading.RLock()
STATE_VERSION = 1
_LAST_SHARED_SIG = ""

AGENT_RUNTIME = {}
CODEBUDDY_AUTH_STATE = {"expired": False, "verified": False}
ACTIVE_BEAMS = []
ACTIVITY_LOG = []
MISSIONS = {}
LAST_SCAN = {"timestamp": None, "agents": [], "summary": {}, "hardware": {}, "notes": []}

# P0 Core Singletons: 8GB M1 heavy-CLI concurrency budget (<=2) + Read-Only Shared Board + Decision Store
HEAVY_CLI_QUEUE = p0_core.HeavyCLIQueue(max_concurrent=2)
DECISION_STORE = p0_core.DecisionStore(WORKSPACE_DIR / ".decisions_state.json", AI_AGENT_SHARED_DIR)
SHARED_READER = p0_core.SharedOfficeReader(AI_AGENT_SHARED_DIR, DECISION_STORE)


def bump_state_version():
    global STATE_VERSION
    with STATE_LOCK:
        STATE_VERSION += 1
        return STATE_VERSION


def _compute_shared_dir_sig():
    parts = []
    for sub in ("tasks/inbox", "tasks/doing", "tasks/done", "memory", "logs"):
        d = AI_AGENT_SHARED_DIR / sub
        if d.is_dir() and not d.is_symlink():
            try:
                for p in sorted(d.glob("*.md")):
                    if p.is_file() and not p.is_symlink():
                        st = p.stat()
                        parts.append(f"{sub}/{p.name}:{int(st.st_mtime)}:{st.st_size}")
            except OSError:
                pass
    dec_file = WORKSPACE_DIR / ".decisions_state.json"
    if dec_file.is_file():
        try:
            st = dec_file.stat()
            parts.append(f"dec:{int(st.st_mtime)}:{st.st_size}")
        except OSError:
            pass
    return "|".join(parts)


def get_formatted_shared_office():
    snap = SHARED_READER.read_snapshot()
    label_map = {
        "phoenix.md": "Phoenix (Muse) 业务摘要",
        "antigravity.md": "Antigravity 本地状态摘要",
        "shared-facts.md": "双方共同事实",
        "working-memory.md": "全员共享工作记忆",
    }
    raw_mems = snap.get("memories") or {}
    mem_list = []
    if isinstance(raw_mems, dict):
        for fname in ("shared-facts.md", "phoenix.md", "antigravity.md", "working-memory.md"):
            info = raw_mems.get(fname)
            if not info:
                continue
            mt = datetime.fromtimestamp(info["mtime"]).strftime("%m-%d %H:%M") if info.get("mtime") else "未建档"
            mem_list.append(
                {
                    "filename": fname,
                    "label": label_map.get(fname, fname),
                    "exists": bool(info.get("exists")),
                    "mtime": mt,
                    "preview": (info.get("preview") or "")[:180],
                }
            )
    else:
        mem_list = raw_mems
    snap["memories"] = mem_list
    return snap

# Preset OpenAI-compatible endpoints for zero-desktop-app headless direct execution
PROVIDER_PRESETS = {
    "doubao": {
        "label": "火山方舟 豆包 API",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
        "default_model": "doubao-seed-2-1-pro-260628",
        "console_url": "https://console.volcengine.com/ark",
        "hint": "填模型名或方舟接入点 ep-xxx；也可先关小火箭运行「一键登录豆包.command」扫码直连",
    },
    "kimi": {
        "label": "Moonshot Kimi 官方 API（可选覆盖）",
        "base_url": "https://api.moonshot.cn/v1/chat/completions",
        "default_model": "kimi-k2.5",
        "console_url": "https://platform.moonshot.cn/console/api-keys",
        "hint": "当前已通过 CodeBuddy 路由免密直连 kimi-k3.2-flash；如需改走 Moonshot 官方 API 可在此填写",
    },
    "workbuddy": {
        "label": "腾讯混元 / OpenAI 兼容 API（可选覆盖）",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1/chat/completions",
        "default_model": "hunyuan-turbos-latest",
        "console_url": "https://console.cloud.tencent.com/hunyuan",
        "hint": "当前已通过 CodeBuddy CLI 免开 App 直连（内置 qwen4-max / glm-5.4 / deepseek-v4-pro）",
    },
    "claude": {
        "label": "Claude / OpenAI 兼容接口",
        "base_url": "https://api.openai.com/v1/chat/completions",
        "default_model": "claude-3-7-sonnet",
        "console_url": "https://console.anthropic.com/",
        "hint": "已打通 AGY 双会话真 Claude Opus；如需后台无窗口直连可绑 API 或登录 Claude CLI",
    },
    "muse": {
        "label": "Meta Model API (Muse Spark / Ember / Wonder)",
        "base_url": "https://api.meta.ai/v1/chat/completions",
        "default_model": "muse-spark-1.3",
        "console_url": "https://dev.meta.ai/",
        "hint": "在 dev.meta.ai 生成 API Key 填入即可免开 App 直连（推荐模型：muse-spark-1.3 或 muse-ember-1.1）",
    },
}

WORKBUDDY_NATIVE_CLI = os.path.expanduser("~/.local/bin/codebuddy")
KIMI_NATIVE_CLI = os.path.expanduser("~/.local/bin/kimi")
DOUBAO_NATIVE_CLI = os.path.expanduser("~/.local/bin/doubao")
QWEN_NATIVE_CLI = os.path.expanduser("~/.local/bin/qwen")
MUSE_NATIVE_CLI = os.path.expanduser("~/.local/bin/muse")
LOCAL_CLI_PATH_PREFIX = f"{os.path.expanduser('~/.local/node/bin')}:{os.path.expanduser('~/.local/bin')}"
WORKBUDDY_ELECTRON = "/Applications/WorkBuddy.app/Contents/MacOS/Electron"
WORKBUDDY_CLI_MJS = "/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs"


def cli_env():
    env = dict(os.environ)
    env["PATH"] = f"{LOCAL_CLI_PATH_PREFIX}:{env.get('PATH', '')}"
    return env


def muse_env():
    env = cli_env()
    env["MUSE_NO_AUTO_UPDATE"] = "1"
    # Let muse-bin use macOS native system proxy/HTTP2 directly; explicit HTTP_PROXY env vars cause transport resets with Shadowrocket
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    return env

# Canonical blueprint for our streamlined 6-seat AI 3D Office (Qianwen merged into WorkBuddy qwen4-max)
OFFICE_AGENTS = [
    {
        "id": "antigravity",
        "name": "Antigravity·Gemini",
        "zh_name": "Antigravity·Gemini",
        "genshin_role": "冰神造型 · 自动分派总控",
        "vendor": "Antigravity · Gemini 主脑",
        "role": "总控调度 & 自动分派中枢",
        "specialty": "全局拆解、自动分派、跨AI调度与工程定稿",
        "app_path": "/Applications/Antigravity.app",
        "app_name": "Antigravity",
        "proc_match": "/Applications/Antigravity.app",
        "icon": "/static/avatars/antigravity.jpg",
        "color": "#78d9ff",
        "accent": "#bae6fd",
        "wing": "north",
        "desk": {"x": 0.0, "z": -6.0, "rot": 0.0},
        "seat_role": "commander",
    },
    {
        "id": "codex",
        "name": "Codex",
        "zh_name": "Codex",
        "genshin_role": "木偶造型 · 核心工程 & 教案主笔",
        "vendor": "OpenAI (免开 App · gpt-6.3-astra xhigh)",
        "role": "核心工程 & 深度教案精校",
        "specialty": "高难度编程、算法推演、自动化测试与 ≤4 页精品教案主笔",
        "app_path": "/Applications/ChatGPT.app",
        "app_name": "ChatGPT",
        "proc_match": "ChatGPT",
        "cli_path": "/opt/homebrew/bin/codex",
        "icon": "/static/avatars/codex.jpg",
        "color": "#f59e0b",
        "accent": "#fcd34d",
        "wing": "north",
        "desk": {"x": -4.7, "z": -4.6, "rot": 0.72},
        "seat_role": "engineer",
    },
    {
        "id": "muse",
        "name": "Phoenix·Muse",
        "zh_name": "Phoenix·Muse",
        "genshin_role": "派蒙造型 · 飞书哨兵 & 管家",
        "vendor": "Meta Muse · Phoenix 管家 (共享看板)",
        "role": "飞书只读哨兵 & 每日 18:00 管家",
        "specialty": "每日 18:00 飞书 AI 课堂顾问读取、长期记忆、日程与共享看板自动接力",
        "app_path": "/Applications/Muse.app",
        "app_name": "Muse",
        "proc_match": "/Applications/Muse.app/Contents/MacOS/Muse",
        "icon": "/static/avatars/muse.jpg",
        "color": "#ffd992",
        "accent": "#fef08a",
        "wing": "north",
        "desk": {"x": 4.7, "z": -4.6, "rot": -0.72},
        "seat_role": "muse",
    },
    {
        "id": "claude",
        "name": "AGY·Claude",
        "zh_name": "AGY·Claude",
        "genshin_role": "丑角造型 · 红蓝终审 & 战略把关",
        "vendor": "Antigravity 双会话 (真 Claude Opus)",
        "role": "红蓝漏洞审计 & 质量终审",
        "specialty": "代码/架构红蓝评审、隐私审计、关键产出终审与长文精修",
        "app_path": "/Applications/Claude.app",
        "app_name": "Claude",
        "proc_match": "/Applications/Claude.app",
        "cli_path": CLAUDE_CLI_BIN,
        "icon": "/static/avatars/claude.jpg",
        "color": "#d9bb78",
        "accent": "#fde68a",
        "wing": "west",
        "desk": {"x": -6.4, "z": 0.8, "rot": 1.57},
        "seat_role": "analyst",
    },
    {
        "id": "workbuddy",
        "name": "WorkBuddy·千问",
        "zh_name": "WorkBuddy",
        "genshin_role": "薇斯纳造型 · 中文教研司令",
        "vendor": "腾讯 CodeBuddy CLI (直连 qwen4-max)",
        "role": "中文教研写作 & 办公流",
        "specialty": "免开 App 直连 qwen4-max / glm-5.4，承接中文教案、导学案与试题起草",
        "app_path": "/Applications/WorkBuddy.app",
        "app_name": "WorkBuddy",
        "proc_match": "/Applications/WorkBuddy.app/Contents/MacOS/Electron",
        "cli_path": WORKBUDDY_CLI_MJS,
        "icon": "/static/avatars/workbuddy.jpg",
        "color": "#34d399",
        "accent": "#6ee7b7",
        "wing": "east",
        "desk": {"x": 6.4, "z": 0.8, "rot": -1.57},
        "seat_role": "ops",
    },
    {
        "id": "doubao",
        "name": "豆包",
        "zh_name": "豆包",
        "genshin_role": "达妮卡造型 · 创意策划 & 实时情报",
        "vendor": "字节跳动 (免开 App · 豆包 2.2 Turbo)",
        "role": "创意策划 & 实时情报枢纽",
        "specialty": "豆包 2.2 Turbo 无头直连、课堂活动脑暴、精准文案与高效内务",
        "app_path": "/Applications/Doubao.app",
        "app_name": "Doubao",
        "proc_match": "/Applications/Doubao.app/Contents/MacOS/Doubao",
        "icon": "/static/avatars/doubao.jpg",
        "color": "#a78bfa",
        "accent": "#c4b5fd",
        "wing": "south",
        "desk": {"x": 3.6, "z": 5.6, "rot": -2.52},
        "seat_role": "creative",
    },
]

AGENTS_BY_ID = {a["id"]: a for a in OFFICE_AGENTS}


def now_str():
    return datetime.now().strftime("%H:%M:%S")


def add_log(kind, agent_id, message, detail=""):
    entry = {
        "id": uuid.uuid4().hex[:8],
        "time": now_str(),
        "ts": time.time(),
        "kind": kind,
        "agent_id": agent_id,
        "message": message,
        "detail": detail[:500] if detail else "",
    }
    with STATE_LOCK:
        ACTIVITY_LOG.insert(0, entry)
        del ACTIVITY_LOG[120:]
        bump_state_version()
    return entry


def set_agent_runtime(agent_id, **kwargs):
    with STATE_LOCK:
        cur = AGENT_RUNTIME.setdefault(
            agent_id,
            {
                "activity": "idle",
                "bubble": "",
                "last_output": "",
                "last_latency": None,
                "last_check": None,
                "live_verified": False,
                "handoff_pending": None,
            },
        )
        cur.update(kwargs)
        cur["updated_at"] = time.time()
        bump_state_version()


def emit_beam(from_id, to_id, color="#38bdf8", label="", ttl=8.0):
    beam = {
        "id": uuid.uuid4().hex[:8],
        "from": from_id,
        "to": to_id,
        "color": color,
        "label": label,
        "created_at": time.time(),
        "expires_at": time.time() + ttl,
    }
    with STATE_LOCK:
        now = time.time()
        ACTIVE_BEAMS[:] = [b for b in ACTIVE_BEAMS if b["expires_at"] > now]
        ACTIVE_BEAMS.append(beam)
        bump_state_version()
    return beam


def load_dual_session_config():
    if not DUAL_SESSION_CONFIG_FILE.exists():
        return {"enabled": False}
    try:
        return json.loads(DUAL_SESSION_CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"enabled": False}


def load_providers():
    if not PROVIDERS_FILE.exists():
        return {}
    try:
        return json.loads(PROVIDERS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_providers(data):
    PROVIDERS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(PROVIDERS_FILE, 0o600)
    except Exception:
        pass


def run_cmd(args, timeout=10, cwd=None, env=None):
    try:
        r = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=env,
        )
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except subprocess.TimeoutExpired:
        return -2, "", f"timeout after {timeout}s"
    except Exception as e:
        return -1, "", str(e)


def read_plist_info(app_path):
    p = Path(app_path) / "Contents" / "Info.plist"
    if not p.exists():
        return {"installed": False}
    try:
        with open(p, "rb") as f:
            pl = plistlib.load(f)
        return {
            "installed": True,
            "version": str(pl.get("CFBundleShortVersionString") or pl.get("CFBundleVersion") or "unknown"),
            "bundle_id": str(pl.get("CFBundleIdentifier") or ""),
        }
    except Exception:
        return {"installed": True, "version": "unknown", "bundle_id": ""}


def get_ps_snapshot():
    rc, out, _ = run_cmd(["ps", "-axo", "pid=,pcpu=,rss=,command="], timeout=6)
    rows = []
    if rc == 0:
        for line in out.splitlines():
            parts = line.strip().split(None, 3)
            if len(parts) == 4:
                try:
                    rows.append(
                        {
                            "pid": int(parts[0]),
                            "cpu": float(parts[1]),
                            "rss_mb": round(int(parts[2]) / 1024.0, 1),
                            "cmd": parts[3],
                        }
                    )
                except ValueError:
                    pass
    return rows


def safe_mtime_str(path_str):
    p = Path(os.path.expanduser(path_str))
    if not p.exists():
        return None
    try:
        return datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return None


def get_hardware_info():
    hw = {"chip": "Apple Silicon", "ram_gb": 8, "cores": 8}
    rc, out, _ = run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"], timeout=3)
    if rc == 0 and out:
        hw["chip"] = out
    rc, out, _ = run_cmd(["sysctl", "-n", "hw.memsize"], timeout=3)
    if rc == 0 and out.isdigit():
        hw["ram_gb"] = round(int(out) / (1024**3))
    rc, out, _ = run_cmd(["sysctl", "-n", "hw.ncpu"], timeout=3)
    if rc == 0 and out.isdigit():
        hw["cores"] = int(out)
    return hw


def get_codex_model():
    cfg = Path.home() / ".codex" / "config.toml"
    if not cfg.exists():
        return "codex-default"
    try:
        for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if s.startswith("model ="):
                return s.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return "codex-default"


def scan_ai_ecosystem():
    ps_rows = get_ps_snapshot()
    providers = load_providers()

    # Check Codex CLI
    codex_cli_ver = None
    codex_logged_in = False
    codex_login_detail = "未检测"
    if os.path.exists("/opt/homebrew/bin/codex"):
        rc, out, _ = run_cmd(["/opt/homebrew/bin/codex", "--version"], timeout=5)
        if rc == 0:
            codex_cli_ver = out
        rc2, out2, err2 = run_cmd(["/opt/homebrew/bin/codex", "login", "status"], timeout=6)
        combined = (out2 + " " + err2).strip()
        if rc2 == 0 and "logged in" in combined.lower():
            codex_logged_in = True
            codex_login_detail = combined
        else:
            codex_login_detail = combined or "未登录"

    # Check Claude CLI
    claude_cli_ver = None
    claude_cli_logged_in = False
    if os.path.exists(CLAUDE_CLI_BIN):
        rc, out, _ = run_cmd([CLAUDE_CLI_BIN, "--version"], timeout=5)
        if rc == 0:
            claude_cli_ver = out
        rc2, out2, _ = run_cmd([CLAUDE_CLI_BIN, "auth", "status"], timeout=6)
        try:
            st = json.loads(out2)
            claude_cli_logged_in = bool(st.get("loggedIn"))
        except Exception:
            claude_cli_logged_in = False

    # Check Doubao CLI login status (fast local session check + CLI status fallback)
    doubao_cli_logged_in = False
    doubao_cli_ver = None
    if os.path.exists(DOUBAO_NATIVE_CLI):
        rc_dv, out_dv, _ = run_cmd([DOUBAO_NATIVE_CLI, "--version"], timeout=5, env=cli_env())
        if rc_dv == 0 and out_dv:
            doubao_cli_ver = out_dv.splitlines()[0].strip()
        db_acct = Path.home() / "Library" / "Application Support" / "doubao_cli" / "doubao-cli-pc-login" / "account"
        if db_acct.exists() and (db_acct.is_dir() and any(db_acct.iterdir()) or (db_acct.is_file() and db_acct.stat().st_size > 10)):
            doubao_cli_logged_in = True
        else:
            rc_da, out_da, err_da = run_cmd([DOUBAO_NATIVE_CLI, "auth", "status"], timeout=5, env=cli_env())
            comb_da = (out_da + " " + err_da).lower()
            if rc_da == 0 and ("logged in" in comb_da or "已登录" in comb_da or "authenticated" in comb_da) and "not logged in" not in comb_da and "未登录" not in comb_da:
                doubao_cli_logged_in = True

    # Check Kimi CLI auth status
    kimi_cli_ver = None
    kimi_cli_logged_in = False
    if os.path.exists(KIMI_NATIVE_CLI):
        rc_kv, out_kv, _ = run_cmd([KIMI_NATIVE_CLI, "--version"], timeout=5, env=cli_env())
        if rc_kv == 0 and out_kv:
            kimi_cli_ver = f"kimi {out_kv.splitlines()[0].strip()}"
        for kp in (
            "~/.kimi-code/credentials.json",
            "~/.kimi-code/auth.json",
            "~/.kimi-code/oauth.json",
            "~/.kimi/credentials.json",
            "~/.kimi/auth.json",
            "~/.config/kimi-code/credentials.json",
        ):
            ep = Path(os.path.expanduser(kp))
            if ep.is_file() and ep.stat().st_size > 15:
                kimi_cli_logged_in = True
                break
        for kcfg_p in (Path.home() / ".kimi-code" / "config.toml", Path.home() / ".kimi" / "config.toml"):
            if not kimi_cli_logged_in and kcfg_p.is_file():
                txt = kcfg_p.read_text(encoding="utf-8", errors="ignore")
                if ("oauth" in txt.lower() or "api_key" in txt.lower() or "token" in txt.lower()) and len(txt.strip()) > 25:
                    kimi_cli_logged_in = True

    # Check Qwen CLI auth status
    qwen_cli_ver = None
    qwen_cli_logged_in = False
    if os.path.exists(QWEN_NATIVE_CLI):
        rc_qv, out_qv, _ = run_cmd([QWEN_NATIVE_CLI, "--version"], timeout=5, env=cli_env())
        if rc_qv == 0 and out_qv:
            qwen_cli_ver = f"qwen {out_qv.splitlines()[0].strip()}"
        for qp in ("~/.qwen/oauth_creds.json", "~/.qwen/credentials.json"):
            ep = Path(os.path.expanduser(qp))
            if ep.is_file() and ep.stat().st_size > 15:
                qwen_cli_logged_in = True
                break
        qset = Path.home() / ".qwen" / "settings.json"
        if not qwen_cli_logged_in and qset.is_file():
            try:
                qd = json.loads(qset.read_text(encoding="utf-8", errors="ignore"))
                if qd.get("security", {}).get("auth", {}).get("selectedType") or qd.get("selectedAuthType"):
                    qwen_cli_logged_in = True
            except Exception:
                pass

    # Check CodeBuddy native CLI login status once (powers WorkBuddy qwen4-max AND Kimi kimi-k3.2-flash!)
    cb_dir = Path.home() / ".codebuddy"
    cb_ls_dir = cb_dir / "local_storage"
    wb_logged_out_marker = Path.home() / ".workbuddy" / "auth" / "workbuddy-desktop.info.logged-out"
    codebuddy_auth_expired = bool(CODEBUDDY_AUTH_STATE.get("expired"))
    if not codebuddy_auth_expired and not CODEBUDDY_AUTH_STATE.get("verified") and wb_logged_out_marker.is_file():
        codebuddy_auth_expired = True
    codebuddy_cli_logged_in = (
        not codebuddy_auth_expired
        and os.path.exists(WORKBUDDY_NATIVE_CLI)
        and (
            (cb_dir / "user-state.json").is_file()
            or cb_ls_dir.exists()
            or any(Path(os.path.expanduser(p)).exists() for p in ("~/.codebuddy/auth.json", "~/.codebuddy/credentials.json"))
        )
    )
    # Standalone kimi-code CLI requires a paid Kimi Code subscription; prefer verified free CodeBuddy kimi-k3.2-flash unless KIMI_FORCE_STANDALONE=1
    if kimi_cli_logged_in and os.environ.get("KIMI_FORCE_STANDALONE") != "1" and codebuddy_cli_logged_in:
        kimi_cli_logged_in = False

    # Check Meta Muse Code CLI status
    muse_cli_ver = None
    muse_cli_oauth_present = False
    muse_cli_logged_in = False
    if os.path.exists(MUSE_NATIVE_CLI):
        rc_mv, out_mv, _ = run_cmd([MUSE_NATIVE_CLI, "--version"], timeout=5, env=muse_env())
        if rc_mv == 0 and out_mv:
            muse_cli_ver = out_mv.splitlines()[0].strip()
        for mp in ("~/.config/muse/auth.json", "~/.config/muse/credentials.json", "~/.muse/auth.json", "~/.muse/credentials.json"):
            ep = Path(os.path.expanduser(mp))
            if ep.is_file() and ep.stat().st_size > 20:
                muse_cli_oauth_present = True
                break
        if os.environ.get("META_API_KEY") or os.environ.get("MODEL_API_KEY"):
            muse_cli_logged_in = True
        elif muse_cli_oauth_present and os.environ.get("MUSE_CLI_FORCE_DIRECT") == "1":
            muse_cli_logged_in = True

    results = []
    for bp in OFFICE_AGENTS:
        aid = bp["id"]
        plist = read_plist_info(bp["app_path"])
        main_running = any(bp["proc_match"].lower() in r["cmd"].lower() for r in ps_rows)
        if main_running:
            app_prefix = bp["app_path"].lower() if aid != "codex" else bp["proc_match"].lower()
            matched = [
                r for r in ps_rows
                if app_prefix in r["cmd"].lower() and "crashpad_handler" not in r["cmd"].lower()
            ]
        else:
            matched = []
        running = main_running
        ram_mb = round(sum(r["rss_mb"] for r in matched), 1)
        cpu_pct = round(sum(r["cpu"] for r in matched), 1)
        proc_count = len(matched)

        custom_api = bool(providers.get(aid, {}).get("api_key"))
        custom_model = providers.get(aid, {}).get("model", "")

        logged_in = "unknown"
        login_label = "未检测到会话"
        callable_mode = "desktop_bridge"
        callable_label = "桌面桥接协同"
        model_info = ""
        cli_info = ""
        session_mtime = None

        if aid == "antigravity":
            logged_in = "yes"
            login_label = "已登录 · 当前主控会话"
            callable_mode = "orchestrator"
            callable_label = "总控中枢直连"
            model_info = "Gemini / Antigravity Hub"
            session_mtime = safe_mtime_str("~/.gemini/antigravity")

        elif aid == "codex":
            model_info = get_codex_model()
            cli_info = codex_cli_ver or "未安装 CLI"
            session_mtime = safe_mtime_str("~/.codex/auth.json")
            if codex_logged_in:
                logged_in = "yes"
                login_label = f"CLI 已登录 ({codex_login_detail})"
                callable_mode = "direct_cli"
                callable_label = "实机 CLI 直连调用"
            else:
                logged_in = "no"
                login_label = f"CLI 未登录 ({codex_login_detail})"
                callable_mode = "needs_login"
                callable_label = "待登录 CLI"

        elif aid == "muse":
            session_mtime = (
                safe_mtime_str("~/Library/Preferences/com.meta.endo.plist")
                or safe_mtime_str("~/Library/Application Support/Muse")
            )
            cli_info = muse_cli_ver or ""
            model_info = "Muse 原生语音 / 多模态客户端"
            if custom_api:
                logged_in = "yes"
                login_label = "Meta Model API 直连（免开桌面 App）"
                callable_mode = "direct_api"
                callable_label = "官方 API 免开App直连"
                model_info = custom_model or "muse-spark"
            elif muse_cli_logged_in:
                logged_in = "yes"
                login_label = "Muse Code CLI 已登录（免开 App）"
                callable_mode = "direct_cli"
                callable_label = "官方 CLI 免开App直连"
                model_info = muse_cli_ver or "muse-code CLI"
            elif running and muse_cli_oauth_present:
                logged_in = "session_active"
                login_label = "原生桌面运行中 · 已挂接 AI_Agent_Shared (inbox→done 自动监听)"
                callable_mode = "desktop_bridge"
                callable_label = "AI_Agent_Shared 共享看板自动桥接"
            elif running and session_mtime:
                logged_in = "session_active"
                login_label = "原生桌面运行中 · 已挂接 AI_Agent_Shared (inbox→done 自动监听)"
                callable_mode = "desktop_bridge"
                callable_label = "AI_Agent_Shared 共享看板自动桥接"
            elif running:
                logged_in = "session_active"
                login_label = "原生桌面运行中 · 已挂接 AI_Agent_Shared"
                callable_mode = "desktop_bridge"
                callable_label = "AI_Agent_Shared 共享看板自动桥接"
            else:
                logged_in = "session_saved" if (session_mtime or muse_cli_oauth_present) else "unknown"
                login_label = "已安装 · 支持唤醒 Muse + AI_Agent_Shared 自动看板"
                callable_mode = "desktop_bridge"
                callable_label = "AI_Agent_Shared 共享看板自动桥接"

        elif aid == "claude":
            cli_info = claude_cli_ver or "未安装 CLI"
            session_mtime = safe_mtime_str("~/Library/Application Support/Claude/Local Storage/leveldb")
            dual_cfg = load_dual_session_config()
            if claude_cli_logged_in:
                logged_in = "yes"
                login_label = "Claude Code CLI 已登录"
                callable_mode = "direct_cli"
                callable_label = "实机 CLI 直连调用"
                model_info = "Claude Code"
            elif custom_api:
                logged_in = "api_key"
                login_label = "已绑定 API 密钥"
                callable_mode = "direct_api"
                callable_label = "API 实机直连"
                model_info = custom_model or "Claude API"
            elif dual_cfg.get("enabled"):
                logged_in = "dual_session"
                login_label = "Antigravity 双会话已绑定 · 自动监听回传"
                callable_mode = "dual_session"
                callable_label = "AGY 双会话自动文件桥接"
                model_info = "AGY·Claude 独立会话 + 桌面端"
                running = True
            else:
                logged_in = "partial"
                login_label = "CLI 未登录 · 桌面端有历史会话"
                callable_mode = "needs_login"
                callable_label = "待登录 CLI / 桌面唤醒"
                model_info = "Claude Desktop + CLI"

        elif aid == "kimi":
            session_mtime = safe_mtime_str("~/Library/Application Support/kimi-desktop/Cookies")
            has_wb = Path(os.path.expanduser("~/.kimi-webbridge/identity.json")).exists()
            cli_info = kimi_cli_ver or ("codebuddy→kimi-k3.2-flash" if codebuddy_cli_logged_in else "")
            model_info = "Kimi Desktop" + (" + Slides" if has_wb else "")
            if custom_api:
                logged_in = "yes"
                login_label = "API 实机直连（免开桌面 App）"
                callable_mode = "direct_api"
                callable_label = "官方 API 免开App直连"
                model_info = custom_model or "kimi-k2.5"
            elif kimi_cli_logged_in:
                logged_in = "yes"
                login_label = "Kimi Code CLI 已登录（免开 App）"
                callable_mode = "direct_cli"
                callable_label = "官方 CLI 免开App直连"
                model_info = kimi_cli_ver or "kimi-code CLI"
            elif codebuddy_cli_logged_in:
                logged_in = "yes"
                login_label = "已直连 kimi-k3.2-flash（免开 App · CodeBuddy 通道）"
                callable_mode = "direct_cli"
                callable_label = "实机 CLI 免开App直连"
                model_info = "kimi-k3.2-flash (CodeBuddy 通道)"
            elif codebuddy_auth_expired:
                logged_in = "no"
                login_label = "CodeBuddy 授权已过期 (401) · 点此重登一键恢复 WorkBuddy+Kimi"
                callable_mode = "needs_login"
                callable_label = "凭证过期 · 待重新 /login"
                model_info = "kimi-k3.2-flash (待重新授权)"
            elif running and session_mtime:
                logged_in = "session_active"
                login_label = "运行中 · 点「终端登录 Kimi CLI」即可免开 App"
                callable_mode = "desktop_bridge"
                callable_label = "桌面桥接 / 待登录 CLI"
            else:
                logged_in = "session_saved" if session_mtime else "unknown"
                login_label = "桌面已关省内存 · 登录 Kimi CLI 或绑 API 即可直连"
                callable_mode = "desktop_bridge"
                callable_label = "待登录 CLI / 绑 API"

        elif aid == "doubao":
            session_mtime = safe_mtime_str("~/Library/Application Support/Doubao/Default")
            has_browser = any("Doubao Browser" in r["cmd"] for r in matched)
            cli_info = doubao_cli_ver or ""
            model_info = "豆包桌面端" + (" + 豆包浏览器" if has_browser else "")
            if custom_api:
                logged_in = "yes"
                login_label = "火山方舟 API 直连（免开桌面 App）"
                callable_mode = "direct_api"
                callable_label = "官方 API 免开App直连"
                model_info = custom_model or "doubao-seed-2-1-pro-260628"
            elif doubao_cli_logged_in:
                logged_in = "yes"
                login_label = "豆包 CLI 已验证通过（免开 App · 豆包 2.2 Turbo）"
                callable_mode = "direct_cli"
                callable_label = "官方 CLI 免开App直连"
                model_info = f"豆包 2.2 Turbo ({doubao_cli_ver or 'doubao CLI'})"
            elif running and session_mtime:
                logged_in = "session_active"
                login_label = "运行中 · 点「终端登录 豆包 CLI」扫码即可免开 App"
                callable_mode = "desktop_bridge"
                callable_label = "桌面桥接 / 待登录 CLI"
            else:
                logged_in = "session_saved" if session_mtime else "unknown"
                login_label = "桌面已关省内存 · 扫码登录豆包 CLI 即可直连"
                callable_mode = "desktop_bridge"
                callable_label = "待扫码登 CLI / 绑 API"

        elif aid == "workbuddy":
            session_mtime = safe_mtime_str("~/.workbuddy/auth")
            has_sandbox = any("sandbox-center" in r["cmd"] for r in matched)
            has_native_cli = os.path.exists(WORKBUDDY_NATIVE_CLI)
            has_wb_cli = has_native_cli or os.path.exists(WORKBUDDY_CLI_MJS)
            wb_cli_auth = codebuddy_cli_logged_in
            cli_info = "codebuddy 2.192.0 (原生)" if has_native_cli else ("codebuddy 2.185.0 (内置)" if has_wb_cli else "")
            model_info = "WorkBuddy Agent" + (" + Sandbox" if has_sandbox else "")
            if custom_api:
                logged_in = "yes"
                login_label = "API 实机直连（免开桌面 App）"
                callable_mode = "direct_api"
                callable_label = "API 免开App直连"
                model_info = custom_model or "hunyuan-turbos-latest"
            elif has_wb_cli and wb_cli_auth:
                logged_in = "yes"
                login_label = "已直连 qwen4-max（免开 App · 兼千问）"
                callable_mode = "direct_cli"
                callable_label = "官方 CLI 免开App直连"
                model_info = "qwen4-max / glm-5.4 (CodeBuddy)"
            elif codebuddy_auth_expired:
                logged_in = "no"
                login_label = "CodeBuddy 授权已过期 (401) · 点此重登一键恢复 WorkBuddy+Kimi"
                callable_mode = "needs_login"
                callable_label = "凭证过期 · 待重新 /login"
                model_info = "qwen4-max / glm-5.4 (待重新授权)"
            elif running and session_mtime:
                logged_in = "session_active"
                login_label = "运行中 · 可登录 CodeBuddy CLI 免开 App"
                callable_mode = "desktop_bridge"
                callable_label = "桌面桥接 / 可登 CLI"
            else:
                logged_in = "session_saved" if session_mtime else "unknown"
                login_label = "桌面已关省内存 · 登录 CodeBuddy CLI 即可直连"
                callable_mode = "desktop_bridge"
                callable_label = "待登录 CLI / 绑 API"

        # Determine high-level presence badge for 3D scene
        if callable_mode in ("orchestrator", "direct_cli", "direct_api"):
            status_tier = "online_direct"
        elif logged_in == "no" or callable_mode == "needs_login":
            status_tier = "needs_login"
        elif running:
            status_tier = "online_desktop"
        else:
            status_tier = "standby"

        with STATE_LOCK:
            rt = dict(
                AGENT_RUNTIME.get(
                    aid,
                    {
                        "activity": "idle",
                        "bubble": "",
                        "last_output": "",
                        "last_latency": None,
                        "last_check": None,
                        "live_verified": False,
                        "handoff_pending": None,
                    },
                )
            )

        results.append(
            {
                **bp,
                "installed": plist.get("installed", False),
                "version": plist.get("version", ""),
                "bundle_id": plist.get("bundle_id", ""),
                "running": running,
                "proc_count": proc_count,
                "ram_mb": ram_mb,
                "cpu_pct": cpu_pct,
                "logged_in": logged_in,
                "login_label": login_label,
                "callable_mode": callable_mode,
                "callable_label": callable_label,
                "status_tier": status_tier,
                "model_info": model_info,
                "cli_info": cli_info,
                "session_mtime": session_mtime,
                "custom_api_configured": custom_api,
                "runtime": rt,
            }
        )

    summary = {
        "total_installed": sum(1 for a in results if a["installed"]),
        "running_count": sum(1 for a in results if a["running"]),
        "direct_callable_count": sum(1 for a in results if a["status_tier"] == "online_direct"),
        "desktop_active_count": sum(1 for a in results if a["status_tier"] == "online_desktop"),
        "needs_login_count": sum(1 for a in results if a["status_tier"] == "needs_login"),
        "total_ai_ram_mb": round(sum(a["ram_mb"] for a in results), 1),
    }

    scan_payload = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "agents": results,
        "summary": summary,
        "hardware": get_hardware_info(),
        "notes": [
            "主力全部实现免开 App 直连：Antigravity·Gemini、Codex (gpt-6.3-astra xhigh)、WorkBuddy·千问 (qwen4-max)、豆包 CLI (2.42.1)、AGY·Claude 评审官，外加 Phoenix·Muse 共享看板实时协同！",
            "Kimi 与通义千问已裁出办公室独立工位（本地 App 均保留未卸载）。",
            "提示：请确保 Shadowrocket 处于「规则/配置分流（国内直连）」而非「全局海外代理」，以确保豆包 CLI 与海外模型同时秒速畅通。",
        ],
    }

    with STATE_LOCK:
        LAST_SCAN.clear()
        LAST_SCAN.update(scan_payload)
    return scan_payload


# ==================== REAL AGENT EXECUTION ADAPTERS ====================


def invoke_codex(prompt, on_progress=None, timeout=300):
    t0 = time.time()
    model_name = get_codex_model() or "gpt-6.3-astra"
    if on_progress:
        on_progress(f"正在通过 Codex CLI 满血调用 {model_name} (reasoning=xhigh)...")
    cmd = [
        "/opt/homebrew/bin/codex",
        "exec",
        "--skip-git-repo-check",
        "--ephemeral",
        "-m",
        model_name,
        "-c",
        'model_reasoning_effort="xhigh"',
        prompt,
    ]
    r = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd="/tmp",
    )
    dt = round(time.time() - t0, 2)
    out = (r.stdout or "").strip()
    if r.returncode != 0 and not out:
        raise RuntimeError((r.stderr or "Codex CLI 执行失败")[-400:])
    return {"ok": True, "text": out, "latency": dt, "engine": f"codex-cli ({model_name} · xhigh)"}


def invoke_claude_cli(prompt, on_progress=None, timeout=90):
    t0 = time.time()
    if on_progress:
        on_progress("正在调用 Claude Code CLI...")
    r = subprocess.run(
        [CLAUDE_CLI_BIN, "-p", prompt],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd="/tmp",
    )
    dt = round(time.time() - t0, 2)
    out = (r.stdout or "").strip()
    if r.returncode != 0:
        raise RuntimeError((r.stderr or out or "Claude CLI 未登录或调用失败")[-400:])
    return {"ok": True, "text": out, "latency": dt, "engine": "claude-code-cli"}


def invoke_workbuddy_cli(prompt, on_progress=None, timeout=110, model="qwen4-max"):
    t0 = time.time()
    if on_progress:
        on_progress(f"正在通过官方 CodeBuddy CLI ({model or 'auto'}) 无头调用...")
    env = cli_env()
    env.pop("CODEBUDDY_FORCE_HEADLESS_BUNDLE", None)
    env.pop("CODEBUDDY_FORCE_LITE_WB_BUNDLE", None)
    if os.path.exists(WORKBUDDY_NATIVE_CLI):
        cmd = [WORKBUDDY_NATIVE_CLI, "-p", "--tools", "", "--no-session-persistence"]
    else:
        env["ELECTRON_RUN_AS_NODE"] = "1"
        cmd = [WORKBUDDY_ELECTRON, WORKBUDDY_CLI_MJS, "-p", "--tools", "", "--no-session-persistence"]
    if model:
        cmd.extend(["--model", model])
    cmd.append(prompt)
    r = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        cwd="/tmp",
    )
    dt = round(time.time() - t0, 2)
    out = (r.stdout or "").strip()
    combined = f"{r.stderr or ''}\n{out}"
    if "401" in combined and ("Authentication required" in combined or "/login" in combined):
        CODEBUDDY_AUTH_STATE["expired"] = True
        CODEBUDDY_AUTH_STATE["verified"] = False
        raise RuntimeError("CodeBuddy 登录凭证已过期 (401)，请双击「一键登录WorkBuddy与Kimi.command」完成 /login（一次修复 WorkBuddy + Kimi）")
    if r.returncode != 0 or not out:
        err = (r.stderr or out or "CodeBuddy CLI 未登录或调用失败")[-400:]
        raise RuntimeError(err)
    CODEBUDDY_AUTH_STATE["expired"] = False
    CODEBUDDY_AUTH_STATE["verified"] = True
    try:
        (Path.home() / ".workbuddy" / "auth" / "workbuddy-desktop.info.logged-out").unlink(missing_ok=True)
    except Exception:
        pass
    return {"ok": True, "text": out, "latency": dt, "engine": f"codebuddy-cli ({model or 'auto'})"}


def invoke_kimi_cli(prompt, on_progress=None, timeout=90):
    # Prefer standalone kimi-code CLI only when explicitly enabled & authenticated; otherwise route cleanly via verified CodeBuddy kimi-k3.2-flash (free)!
    has_standalone_kimi_auth = (
        os.environ.get("KIMI_FORCE_STANDALONE") == "1"
        and any(
            Path(os.path.expanduser(kp)).is_file() and Path(os.path.expanduser(kp)).stat().st_size > 15
            for kp in ("~/.kimi-code/credentials.json", "~/.kimi-code/auth.json", "~/.kimi/credentials.json", "~/.kimi-code/config.toml")
        )
    )
    if not has_standalone_kimi_auth and os.path.exists(WORKBUDDY_NATIVE_CLI):
        return invoke_workbuddy_cli(prompt, on_progress=on_progress, timeout=timeout, model="kimi-k3.2-flash")

    t0 = time.time()
    if on_progress:
        on_progress("正在通过官方 Kimi Code CLI 无头调用...")
    r = subprocess.run(
        [KIMI_NATIVE_CLI, "-p", prompt, "--output-format", "text"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=cli_env(),
        cwd="/tmp",
    )
    dt = round(time.time() - t0, 2)
    out = (r.stdout or "").strip()
    combined = f"{r.stderr or ''}\n{out}"
    if r.returncode != 0 or not out:
        if ("subscription" in combined.lower() or "auth_error" in combined.lower()) and os.path.exists(WORKBUDDY_NATIVE_CLI):
            return invoke_workbuddy_cli(prompt, on_progress=on_progress, timeout=timeout, model="kimi-k3.2-flash")
        raise RuntimeError((r.stderr or out or "Kimi CLI 未登录或调用失败")[-400:])
    return {"ok": True, "text": out, "latency": dt, "engine": "kimi-code-cli"}


def invoke_doubao_cli(prompt, on_progress=None, timeout=120, model="seed-2-2-preview", effort="low"):
    t0 = time.time()
    if on_progress:
        on_progress(f"正在通过官方豆包 CLI ({model}) 无头调用...")
    cmd = [DOUBAO_NATIVE_CLI, "-p", prompt, "--model", model, "--effort", effort]
    r = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=cli_env(),
        cwd="/tmp",
    )
    dt = round(time.time() - t0, 2)
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        raise RuntimeError((r.stderr or out or "豆包 CLI 未登录或调用失败")[-400:])
    return {"ok": True, "text": out, "latency": dt, "engine": f"doubao-cli ({model})"}


def invoke_qwen_cli(prompt, on_progress=None, timeout=90):
    t0 = time.time()
    if on_progress:
        on_progress("正在通过官方 Qwen Code CLI 无头调用...")
    r = subprocess.run(
        [QWEN_NATIVE_CLI, "-p", prompt, "--max-tool-calls", "0"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=cli_env(),
        cwd="/tmp",
    )
    dt = round(time.time() - t0, 2)
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        raise RuntimeError((r.stderr or out or "Qwen CLI 未登录或调用失败")[-400:])
    return {"ok": True, "text": out, "latency": dt, "engine": "qwen-code-cli"}


def invoke_muse_cli(prompt, on_progress=None, timeout=110):
    t0 = time.time()
    if on_progress:
        on_progress("正在通过 Meta 官方 Muse Code CLI 无头调用...")
    cmd = [
        MUSE_NATIVE_CLI,
        "exec",
        "--no-session-log",
        "--disable-shell",
        "--disable-write",
        "--disable-web-tools",
        "--disable-request-user-input",
        "--reasoning-effort",
        "low",
        prompt,
    ]
    r = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=muse_env(),
        cwd="/tmp",
    )
    dt = round(time.time() - t0, 2)
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        raise RuntimeError((r.stderr or out or "Muse CLI 未登录或调用失败")[-400:])
    return {"ok": True, "text": out, "latency": dt, "engine": "muse-code-cli"}


def invoke_openai_compatible(agent_id, prompt, on_progress=None, timeout=90, override_cfg=None):
    t0 = time.time()
    providers = load_providers()
    cfg = override_cfg or providers.get(agent_id)
    if not cfg or not cfg.get("api_key"):
        raise RuntimeError("未配置 API 密钥")
    url = cfg.get("base_url") or PROVIDER_PRESETS.get(agent_id, {}).get("base_url")
    model = cfg.get("model") or PROVIDER_PRESETS.get(agent_id, {}).get("default_model")
    if on_progress:
        on_progress(f"正在通过直连 API 调用 {model}...")

    payload = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": f"你是 3D AI 办公室中的 {AGENTS_BY_ID[agent_id]['zh_name']}（{AGENTS_BY_ID[agent_id]['role']}）。请直接、高效、专业地用中文回复协同任务。"},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.7,
        }
    )
    # Only route through system proxy for non-CN endpoints; CN endpoints work faster direct
    proxies = urllib.request.getproxies()
    is_cn = any(dom in url for dom in ("moonshot.cn", "aliyuncs.com", "volces.com", "tencent.com", "baidubce.com", "bigmodel.cn"))
    proxy_url = "" if is_cn else (proxies.get("https") or proxies.get("http") or "")
    node_bin = os.path.expanduser("~/.local/bin/node")

    if os.path.exists(node_bin):
        # Use Node 22 OpenSSL 3 (avoids macOS LibreSSL curl(35) TLS errors over local proxy, with 2x retry)
        node_script = r"""
const http = require('node:http');
const https = require('node:https');
const tls = require('node:tls');
const http2 = require('node:http2');

const targetUrl = process.env.API_URL;
const apiKey = process.env.API_KEY;
const proxyUrl = process.env.API_PROXY || '';
const timeoutMs = Number(process.env.API_TIMEOUT_MS || 90000);
let payload = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', c => payload += c);
process.stdin.on('end', async () => {
  const u = new URL(targetUrl);
  const bodyBuf = Buffer.from(payload, 'utf8');

  function sendOnce() {
    return new Promise((resolve, reject) => {
      if (!proxyUrl) {
        const lib = u.protocol === 'http:' ? http : https;
        const req = lib.request(targetUrl, {
          method: 'POST',
          timeout: timeoutMs,
          headers: {
            'Content-Type': 'application/json',
            'Content-Length': bodyBuf.length,
            'Authorization': `Bearer ${apiKey}`,
            'User-Agent': 'ai-3d-office/1.0',
          },
        }, (res) => {
          let d = '';
          res.on('data', c => d += c);
          res.on('end', () => resolve({ status: res.statusCode, body: d }));
        });
        req.on('timeout', () => req.destroy(new Error('timeout')));
        req.on('error', reject);
        req.write(bodyBuf);
        req.end();
        return;
      }

      const pu = new URL(proxyUrl);
      const creq = http.request({
        host: pu.hostname,
        port: Number(pu.port || 80),
        method: 'CONNECT',
        path: `${u.hostname}:${u.port || 443}`,
      });
      creq.setTimeout(15000, () => creq.destroy(new Error('CONNECT timeout')));
      creq.on('connect', (res, socket) => {
        if (res.statusCode !== 200) return reject(new Error('CONNECT ' + res.statusCode));
        const tlsSock = tls.connect({
          socket,
          servername: u.hostname,
          ALPNProtocols: ['h2', 'http/1.1'],
        }, () => {
          if (tlsSock.alpnProtocol === 'h2') {
            const client = http2.connect(`${u.protocol}//${u.host}`, { createConnection: () => tlsSock });
            client.on('error', reject);
            const h2req = client.request({
              ':method': 'POST',
              ':path': u.pathname + u.search,
              'content-type': 'application/json',
              'content-length': bodyBuf.length,
              'authorization': `Bearer ${apiKey}`,
              'user-agent': 'ai-3d-office/1.0',
            });
            h2req.setTimeout(timeoutMs, () => { h2req.close(); client.close(); reject(new Error('h2 timeout')); });
            let status = 0;
            let d = '';
            h2req.on('response', h => { status = Number(h[':status'] || 0); });
            h2req.on('data', c => d += c.toString('utf8'));
            h2req.on('end', () => { client.close(); resolve({ status, body: d }); });
            h2req.on('error', e => { client.close(); reject(e); });
            h2req.end(bodyBuf);
          } else {
            const req = https.request({
              host: u.hostname,
              port: u.port || 443,
              path: u.pathname + u.search,
              method: 'POST',
              createConnection: () => tlsSock,
              timeout: timeoutMs,
              headers: {
                'Host': u.host,
                'Content-Type': 'application/json',
                'Content-Length': bodyBuf.length,
                'Authorization': `Bearer ${apiKey}`,
                'User-Agent': 'ai-3d-office/1.0',
                'Connection': 'close',
              },
            }, (r2) => {
              let d = '';
              r2.on('data', c => d += c);
              r2.on('end', () => resolve({ status: r2.statusCode, body: d }));
            });
            req.on('timeout', () => req.destroy(new Error('timeout')));
            req.on('error', reject);
            req.write(bodyBuf);
            req.end();
          }
        });
        tlsSock.on('error', reject);
      });
      creq.on('error', reject);
      creq.end();
    });
  }

  let lastErr;
  for (let i = 0; i < 3; i++) {
    try {
      const r = await sendOnce();
      process.stdout.write(JSON.stringify(r));
      process.exit(0);
    } catch (e) {
      lastErr = e;
      await new Promise(r => setTimeout(r, 400));
    }
  }
  process.stderr.write(String(lastErr && lastErr.message || lastErr));
  process.exit(1);
});
"""
        req_env = cli_env()
        req_env["API_URL"] = url
        req_env["API_KEY"] = cfg["api_key"]
        req_env["API_PROXY"] = proxy_url
        req_env["API_TIMEOUT_MS"] = str(int(timeout * 1000))
        r = subprocess.run(
            [node_bin, "-e", node_script],
            input=payload,
            capture_output=True,
            text=True,
            timeout=timeout + 10,
            env=req_env,
        )
        dt = round(time.time() - t0, 2)
        if r.returncode != 0:
            raise RuntimeError(f"API 请求失败: {(r.stderr or r.stdout)[:240]}")
        wrapped = json.loads(r.stdout)
        raw_body = wrapped.get("body", "")
        try:
            data = json.loads(raw_body)
        except Exception:
            raise RuntimeError(f"HTTP {wrapped.get('status')}: {raw_body[:240]}")
    else:
        curl_cmd = [
            "curl",
            "-sS",
            "--max-time",
            str(timeout),
            "-X",
            "POST",
            url,
            "-H",
            "Content-Type: application/json",
            "-H",
            f"Authorization: Bearer {cfg['api_key']}",
            "-d",
            payload,
        ]
        if is_cn:
            curl_cmd[1:1] = ["--noproxy", "*"]
        elif proxy_url:
            curl_cmd[1:1] = ["-x", proxy_url]

        r = subprocess.run(curl_cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout + 5)
        dt = round(time.time() - t0, 2)
        if r.returncode != 0:
            raise RuntimeError(f"API 请求失败: {r.stderr[:240]}")
        data = json.loads(r.stdout)

    if "error" in data:
        raise RuntimeError(f"API 返回错误: {data['error']}")
    text = data["choices"][0]["message"]["content"].strip()
    return {"ok": True, "text": text, "latency": dt, "engine": f"api ({model})"}


def copy_to_clipboard(text):
    p = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
    p.communicate(text.encode("utf-8"))


def launch_mac_app(app_path):
    subprocess.Popen(["open", app_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def load_shared_working_memory(max_chars=1800, include_memory=False, confirmed_egress=False):
    """P0/P1 Privacy Gate: working memory is opt-in ONLY and NEVER inherits base-prompt confirmation."""
    mem = p0_core.build_opt_in_memory_context(
        AI_AGENT_SHARED_DIR,
        include_memory=bool(include_memory),
        confirmed_egress=False,
    )
    return mem[:max_chars] if mem else ""


def enrich_prompt_with_memory(prompt, agent_id, include_memory=False, confirmed_egress=False):
    """Opt-in only sanitized working memory injection (defaults to OFF; never inherits confirmed_egress)."""
    if not include_memory or agent_id == "muse" or "【全员共享工作记忆】" in prompt:
        return prompt
    mem = load_shared_working_memory(include_memory=True, confirmed_egress=False)
    if not mem:
        return prompt
    return (
        f"【全员共享工作记忆（已脱敏公开摘要，经用户显式授权）】\n"
        f"{mem}\n\n"
        f"---\n"
        f"【本次任务指令】\n{prompt}"
    )


_WORKING_MEMORY_LOCK = threading.Lock()
_WORKING_MEMORY_HEADER = (
    "# 全员共享工作记忆（Working Memory）\n\n"
    "> 维护者：Antigravity / AI 3D 办公室自动滚动更新（仅存结构化脱敏元数据，保留最近 10 条）。\n"
    "> 安全红线：严禁写入原始指令正文、模型原文、密钥、飞书/微信聊天原文或未脱敏个人 PII。\n\n"
    "## 最近协同动态（滚动日志）\n\n"
)
_WM_ENTRY_RE = re.compile(r"^- \[(public|internal)\] (\d{4}-\d{2}-\d{2}) 任务 #([\w.\-]+) \| ")


def _write_working_memory_entries(wm_path, incoming_entries, max_entries=10):
    """Merge safe structured metadata lines into working-memory.md atomically (max 10, fail-closed)."""
    wm_path = Path(wm_path)
    if wm_path.parent.is_symlink() or wm_path.is_symlink():
        return False
    wm_path.parent.mkdir(parents=True, exist_ok=True)
    with _WORKING_MEMORY_LOCK:
        existing_valid = []
        if wm_path.is_file():
            txt = wm_path.read_text(encoding="utf-8", errors="ignore")
            marker = "## 最近协同动态（滚动日志）"
            body = txt.split(marker, 1)[1] if marker in txt else txt
            for raw_ln in body.splitlines():
                ln = raw_ln.strip()
                m = _WM_ENTRY_RE.match(ln)
                if m and p0_core.can_write_working_memory(ln, m.group(1)):
                    existing_valid.append((m.group(2), m.group(3), ln))

        merged = {}
        order = []
        for raw_ln in list(incoming_entries) + [item[2] for item in existing_valid]:
            ln = raw_ln.strip()
            m = _WM_ENTRY_RE.match(ln)
            if not m:
                continue
            data_class, date_str, tag_id = m.group(1), m.group(2), m.group(3)
            if not p0_core.can_write_working_memory(ln, data_class):
                continue
            if tag_id not in merged:
                merged[tag_id] = (date_str, len(order), ln)
                order.append(tag_id)

        ranked = sorted(merged.values(), key=lambda x: (x[0], -x[1]), reverse=True)[:max_entries]
        final_lines = [item[2] for item in ranked]
        if not final_lines:
            return False
        new_content = _WORKING_MEMORY_HEADER + "\n".join(final_lines) + "\n"
        if wm_path.is_file():
            old_content = wm_path.read_text(encoding="utf-8", errors="ignore")
            if old_content == new_content:
                return False
        fd, tmp_name = tempfile.mkstemp(prefix=".wm_", suffix=".tmp", dir=str(wm_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(new_content)
            os.replace(tmp_name, wm_path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        return True


def append_working_memory(mission, working_memory_path=None):
    """P0 Privacy Gate: NEVER capture raw prompts/replies into working-memory.md; only structured sanitized metadata."""
    if mission.get("status") != "completed":
        return False
    data_class = mission.get("data_class")
    entry = p0_core.build_safe_memory_entry(
        mission.get("id", ""),
        mission.get("prompt", ""),
        mission.get("participants", []),
        data_class,
        mission.get("report_file") or "",
        mission.get("status", ""),
    )
    if not entry:
        return False
    try:
        return _write_working_memory_entries(working_memory_path or WORKING_MEMORY_FILE, [entry.strip()])
    except Exception:
        return False


def sync_done_tasks_to_working_memory(shared_dir=None, max_entries=10):
    """Roll strictly validated (public/internal) tasks/done/*.md metadata into memory/working-memory.md."""
    raw_root = Path(shared_dir or AI_AGENT_SHARED_DIR)
    if raw_root.is_symlink():
        return {"synced": 0, "skipped": 0, "written": False}
    root = raw_root.resolve()
    done_dir = root / "tasks" / "done"
    wm_path = root / "memory" / "working-memory.md"
    for p in (root / "tasks", done_dir, root / "memory"):
        if p.is_symlink():
            return {"synced": 0, "skipped": 0, "written": False}
    if not done_dir.is_dir() or wm_path.is_symlink():
        return {"synced": 0, "skipped": 0, "written": False}

    entries = []
    skipped = 0
    files = sorted(
        [p for p in done_dir.iterdir() if p.suffix == ".md" and not p.is_symlink() and p.is_file()],
        key=lambda x: x.name,
        reverse=True,
    )
    for p in files:
        m = handoff_validator.NAME.fullmatch(p.name)
        if not m:
            skipped += 1
            continue
        verdict = handoff_validator.validate_task_file(p, strict=True)
        eff_class = verdict.get("effective_data_class", "sensitive")
        has_unexempt_business_metric = any(
            "内部业务数字" in n and "历史归档内容指纹一致" not in n
            for n in verdict.get("notes", [])
        )
        if verdict.get("status") != "PASS" or eff_class not in ("public", "internal") or has_unexempt_business_metric:
            skipped += 1
            continue
        ts_id, author = m.group(1), m.group(2)
        date_str = f"{ts_id[:4]}-{ts_id[4:6]}-{ts_id[6:8]}"
        participants = [author, "antigravity"] if author != "antigravity" else ["antigravity", "phoenix"]
        entry = p0_core.build_safe_memory_entry(
            ts_id,
            "shared-done-task",
            participants,
            eff_class,
            f"done-{ts_id}.md",
            "completed",
        )
        if not entry:
            skipped += 1
            continue
        entry = re.sub(r"^(\- \[(?:public|internal)\] )\d{4}-\d{2}-\d{2}", rf"\g<1>{date_str}", entry.strip())
        if p0_core.can_write_working_memory(entry, eff_class):
            entries.append(entry)
        else:
            skipped += 1

    written = _write_working_memory_entries(wm_path, entries, max_entries=max_entries)
    return {"synced": len(entries), "skipped": skipped, "written": written}


def assemble_full_prompt(
    prompt,
    agent_id,
    include_memory=False,
    workspace_id=None,
    skill_id=None,
    include_log=False,
):
    """Assemble optional workspace contract/skill/log.md + opt-in shared memory BEFORE final egress gate."""
    working = prompt
    if workspace_id:
        try:
            working, _ = WORKSPACE_ENGINE.assemble_prompt(
                working,
                workspace_id=workspace_id,
                skill_id=skill_id,
                include_log=include_log,
            )
        except Exception:
            pass
    return enrich_prompt_with_memory(
        working,
        agent_id,
        include_memory=include_memory,
        confirmed_egress=False,
    )


def execute_agent_task(
    agent_id,
    prompt,
    mission_id=None,
    stage_label="",
    auto_open_desktop=True,
    data_class=None,
    include_memory=False,
    confirmed_egress=False,
    step_ref=None,
    base_prompt=None,
    workspace_id=None,
    skill_id=None,
    include_log=False,
):
    """Execute a task on any agent — enforces P1-1 final privacy egress gate (incl. antigravity) & <=2 concurrency."""
    if agent_id not in AGENTS_BY_ID:
        raise ValueError(f"Unknown agent: {agent_id}")

    agent_bp = AGENTS_BY_ID[agent_id]
    scan = LAST_SCAN if LAST_SCAN.get("agents") else scan_ai_ecosystem()
    agent_state = next((a for a in scan["agents"] if a["id"] == agent_id), None)
    mode = agent_state["callable_mode"] if agent_state else "desktop_bridge"
    providers = load_providers()
    has_custom_api = bool(providers.get(agent_id, {}).get("api_key"))

    # Assemble workspace SOP / log.md + opt-in sanitized working memory BEFORE final egress gate
    exec_prompt = assemble_full_prompt(
        prompt,
        agent_id,
        include_memory=include_memory,
        workspace_id=workspace_id,
        skill_id=skill_id,
        include_log=include_log,
    )

    # P1-1 + P0-2 + P0-5: Enforce final secondary privacy egress gate on ALL agents (including antigravity brief!)
    # Runs BEFORE writing dispatch logs, bubbles, or shared_workspace briefs so blocked content never leaks.
    egress = p0_core.validate_final_egress(
        exec_prompt,
        data_class=data_class,
        confirmed_egress=confirmed_egress,
        base_prompt=prompt if base_prompt is None else base_prompt,
    )
    if not egress["allowed"]:
        reason_txt = "；".join(egress.get("reasons") or ["最终出境二次隐私复检拦截"])
        conflict_summary = "；".join(c.get("redacted_snippet", "") for c in egress.get("conflicts", [])[:4] if c.get("redacted_snippet"))
        detail_txt = f"{reason_txt}（{conflict_summary}）" if conflict_summary else reason_txt
        set_agent_runtime(agent_id, activity="error", bubble=f"🛡️ 二次出境复检拦截：{reason_txt[:34]}")
        add_log("privacy_block", agent_id, f"最终出境二次复检拦截发往 {agent_bp['zh_name']} 的任务 ({egress['effective_class']})", detail_txt)
        return {
            "status": "error",
            "error": reason_txt,
            "text": f"🛡️ 最终出境二次隐私复检已拦截（分级：{egress['effective_class']}）：{detail_txt}",
            "engine": "privacy-final-egress-blocked",
            "privacy": egress,
        }

    set_agent_runtime(agent_id, activity="thinking", bubble=f"收到任务：{prompt[:28]}...", handoff_pending=None)
    add_log("dispatch", agent_id, f"已向 {agent_bp['zh_name']} 派发任务", prompt[:160])

    def _run_in_heavy_queue(fn):
        job_key = f"{mission_id or uuid.uuid4().hex[:6]}:{agent_id}"

        def _on_q(_job):
            if step_ref is not None:
                with STATE_LOCK:
                    step_ref["status"] = "queued"
            set_agent_runtime(agent_id, activity="queued", bubble="⏳ 排队等待 8GB M1 并发槽位 (≤2)...")
            add_log("queue", agent_id, f"{agent_bp['zh_name']} 进入并发队列等待执行 (上限 2)")

        def _on_s(_job):
            if step_ref is not None:
                with STATE_LOCK:
                    step_ref["status"] = "running"
            set_agent_runtime(agent_id, activity="thinking", bubble="⚡ 已获取槽位，开始实机执行...")

        with HEAVY_CLI_QUEUE.slot(job_key, agent_id, label=stage_label, on_queued=_on_q, on_started=_on_s):
            return fn()

    def on_prog(partial):
        snippet = partial.replace("\n", " ").strip()
        set_agent_runtime(agent_id, activity="typing", bubble=snippet[-60:] if snippet else "正在输出...")

    try:
        # 1. Antigravity Chief Orchestrator
        if agent_id == "antigravity":
            t0 = time.time()
            # Save structured task brief into shared_workspace so Antigravity session can also inspect & continue
            brief_file = WORKSPACE_DIR / f"antigravity_brief_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
            brief_md = f"# Antigravity 办公室总控任务单\n\n- 时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n- 阶段：{stage_label or '总控协同'}\n- 数据分级：{data_class or 'internal'}\n\n## 任务内容\n\n{prompt}\n"
            brief_file.write_text(brief_md, encoding="utf-8")
            text = (
                f"【Antigravity · Gemini 总控已接管并建档】\n"
                f"已将本轮协同上下文写入共享工作区 `{brief_file.name}`（数据分级：`{data_class or 'internal'}`）。\n"
                f"• 建议分工：由 Antigravity (Gemini) 负责总控架构与落地，Codex 负责代码与 CLI 自动执行，"
                f"AGY·Claude 负责深度评审，WorkBuddy·千问 / Kimi / 豆包负责中文教研、调研与创意，"
                f"Phoenix·Muse 通过共享看板衔接飞书日程与长期记忆。\n"
                f"• 你也可以直接回到 Antigravity 对话框告诉我「查看 {brief_file.name} 并继续执行」，我将结合所有同事产出继续落地。"
            )
            dt = round(time.time() - t0, 2)
            set_agent_runtime(agent_id, activity="speaking", bubble="总控任务已建档并分发！", last_output=text, last_latency=dt, live_verified=True, last_check=now_str())
            emit_beam("antigravity", "war_room", agent_bp["color"], "总控建档")
            add_log("result", agent_id, f"Antigravity 总控响应完成 ({dt}s)", text[:200])
            return {"status": "done", "text": text, "latency": dt, "engine": "antigravity-orchestrator", "file": str(brief_file)}

        # 2. Custom API configured for any desktop app
        if has_custom_api:
            res = invoke_openai_compatible(agent_id, exec_prompt, on_progress=on_prog)
            set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:55], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam(agent_id, "war_room", agent_bp["color"], "API 产出")
            add_log("result", agent_id, f"{agent_bp['zh_name']} API 响应完成 ({res['latency']}s)", res["text"][:200])
            return {"status": "done", **res}

        # 3. Direct CLI: Codex (guarded by HeavyCLIQueue <=2)
        if agent_id == "codex" and mode == "direct_cli":
            res = _run_in_heavy_queue(lambda: invoke_codex(exec_prompt, on_progress=on_prog))
            set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:55], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam("codex", "war_room", agent_bp["color"], "Codex 产出")
            add_log("result", agent_id, f"Codex 实机调用完成 ({res['latency']}s)", res["text"][:200])
            return {"status": "done", **res}

        # 4. Direct CLI: Claude Code, WorkBuddy, Kimi, Doubao, Muse, Qwen (all guarded by HeavyCLIQueue <=2)
        if agent_id == "claude" and mode == "direct_cli":
            res = _run_in_heavy_queue(lambda: invoke_claude_cli(exec_prompt, on_progress=on_prog))
            set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:55], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam("claude", "war_room", agent_bp["color"], "Claude 产出")
            add_log("result", agent_id, f"Claude CLI 调用完成 ({res['latency']}s)", res["text"][:200])
            return {"status": "done", **res}

        if agent_id == "workbuddy" and mode == "direct_cli":
            res = _run_in_heavy_queue(lambda: invoke_workbuddy_cli(exec_prompt, on_progress=on_prog))
            set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:55], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam("workbuddy", "war_room", agent_bp["color"], "WorkBuddy CLI 产出")
            add_log("result", agent_id, f"WorkBuddy 内置 CLI 调用完成 ({res['latency']}s)", res["text"][:200])
            return {"status": "done", **res}

        if agent_id == "kimi" and mode == "direct_cli":
            res = _run_in_heavy_queue(lambda: invoke_kimi_cli(exec_prompt, on_progress=on_prog))
            set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:55], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam("kimi", "war_room", agent_bp["color"], "Kimi CLI 产出")
            add_log("result", agent_id, f"Kimi CLI 调用完成 ({res['latency']}s)", res["text"][:200])
            return {"status": "done", **res}

        if agent_id == "doubao" and mode == "direct_cli":
            res = _run_in_heavy_queue(lambda: invoke_doubao_cli(exec_prompt, on_progress=on_prog))
            set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:55], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam("doubao", "war_room", agent_bp["color"], "豆包 CLI 产出")
            add_log("result", agent_id, f"豆包 CLI 调用完成 ({res['latency']}s)", res["text"][:200])
            return {"status": "done", **res}

        if agent_id == "muse" and mode == "direct_cli":
            res = _run_in_heavy_queue(lambda: invoke_muse_cli(exec_prompt, on_progress=on_prog))
            set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:55], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam("muse", "war_room", agent_bp["color"], "Muse CLI 产出")
            add_log("result", agent_id, f"Muse CLI 调用完成 ({res['latency']}s)", res["text"][:200])
            return {"status": "done", **res}

        if agent_id == "qianwen" and mode == "direct_cli":
            res = _run_in_heavy_queue(lambda: invoke_qwen_cli(exec_prompt, on_progress=on_prog))
            set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:55], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam("qianwen", "war_room", agent_bp["color"], "通义千问 CLI 产出")
            add_log("result", agent_id, f"Qwen CLI 调用完成 ({res['latency']}s)", res["text"][:200])
            return {"status": "done", **res}

        # 5. Antigravity Dual-Session Auto-Watch File Bridge for Claude Reviewer!
        if agent_id == "claude" and mode == "dual_session":
            tag_id = mission_id or uuid.uuid4().hex[:8]
            task_file = CLAUDE_INBOX_DIR / f"task_{tag_id}.md"
            reply_file = CLAUDE_OUTBOX_DIR / f"reply_{tag_id}.md"
            task_md = (
                f"# AI 3D 办公室 · Claude 评审官任务单 (`{tag_id}`)\n\n"
                f"- **派发时间**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"- **任务阶段**：{stage_label or '深度评审'}\n"
                f"- **回传路径（写完自动触发 3D 办公室接力）**：`{reply_file}`\n\n"
                f"## 任务内容与前序上下文\n\n"
                f"{prompt}\n"
            )
            task_file.write_text(task_md, encoding="utf-8")
            trigger_cmd = (
                f"请按照 {PROTOCOL_FILE} 执行任务单 {task_file}，"
                f"以 Claude 评审官身份给出专业评审与优化稿，并将最终结果完整写入 {reply_file}。"
            )
            copy_to_clipboard(trigger_cmd)
            handoff_info = {
                "mission_id": mission_id,
                "prompt": trigger_cmd,
                "task_file": str(task_file),
                "reply_file": str(reply_file),
                "dual_session": True,
                "created_at": now_str(),
            }
            set_agent_runtime(
                agent_id,
                activity="waiting_handoff",
                bubble="任务单已投递 claude_inbox，监听自动回传中...",
                handoff_pending=handoff_info,
            )
            emit_beam("antigravity", "claude", agent_bp["color"], "投递至 Claude 会话", ttl=16.0)
            add_log("handoff", agent_id, f"已向 AGY·Claude 会话投递任务单 {task_file.name}（已复制 1 行触发指令）", trigger_cmd)
            return {
                "status": "waiting_handoff",
                "text": (
                    f"【Antigravity 双会话自动桥接】任务单已写入 `{task_file.name}`，1 行触发指令已复制到剪贴板。\n"
                    f"👉 切换到 Antigravity 左侧置顶对话「🔍 AI 3D 办公室 · Claude 评审官」（选 Claude 模型）按 ⌘V 发送。\n"
                    f"⚡ Claude 写完 `{reply_file.name}` 后，3D 办公室将在 1 秒内**自动接收并继续下一棒**，无需手动回贴！"
                ),
                "handoff_prompt": trigger_cmd,
                "reply_file": str(reply_file),
                "dual_session": True,
                "engine": "antigravity-dual-session",
            }

        # 5b. Phoenix (Muse) Native Desktop + Unified AI_Agent_Shared (tasks/inbox -> tasks/done) Auto-Watch Bridge!
        if agent_id == "muse" and mode == "desktop_bridge":
            tag_id = mission_id or uuid.uuid4().hex[:8]
            ts_prefix = datetime.now().strftime("%Y%m%d-%H%M")
            fname = f"{ts_prefix}-office-{tag_id}.md"
            task_file = MUSE_INBOX_DIR / fname
            done_file = MUSE_DONE_DIR / fname
            task_md = (
                f"# AI 3D 办公室协同任务 ({tag_id})\n"
                f"- 发起：Antigravity（3D 办公室 · {stage_label or '多AI协同'}）\n"
                f"- 执行：Phoenix\n"
                f"- 截止：{datetime.now().strftime('%Y-%m-%d')} 23:59（Asia/Shanghai）\n"
                f"- 数据分级：internal（不含密钥或未脱敏敏感原文）\n"
                f"- 边界：按 PROTOCOL.md 执行，完成后填写下方「## 结果」段并将本文件移入 `tasks/done/`（3D 办公室 1 秒内自动感知并接力下一棒）\n\n"
                f"## 目标\n"
                f"请从 Phoenix（飞书/日程/长期记忆/汇报大管家）视角响应以下协同任务。\n\n"
                f"## 背景\n"
                f"{prompt}\n\n"
                f"## 交付形式\n"
                f"在下方 `## 结果` 段写明结论（长报告可放 `results/` 并附路径），把本文件移至 `tasks/done/{fname}`，并在当日 `logs/` 追加一行。\n\n"
                f"## 结果\n"
                f"（待 Phoenix 填写）\n"
            )
            task_file.write_text(task_md, encoding="utf-8")
            try:
                log_file = MUSE_LOGS_DIR / f"{datetime.now().strftime('%Y-%m-%d')}.md"
                if not log_file.exists():
                    log_file.write_text(f"# {datetime.now().strftime('%Y-%m-%d')} 流水\n\n", encoding="utf-8")
                with open(log_file, "a", encoding="utf-8") as lf:
                    lf.write(f"- {datetime.now().strftime('%H:%M')} Antigravity（3D 办公室）：投递任务单 `tasks/inbox/{fname}` 给 Phoenix。\n")
            except Exception:
                pass

            handoff_prompt = (
                f"Phoenix 你好，AI 3D 办公室刚往共享文件夹投递了一张协同任务单：{task_file}\n"
                f"请按 AI_Agent_Shared/PROTOCOL.md 领取处理，填好「## 结果」段后移到 tasks/done/{fname}（3D 办公室会自动接收并接力给下一棒同事）。"
            )
            copy_to_clipboard(handoff_prompt)
            if auto_open_desktop and os.path.exists(agent_bp["app_path"]):
                launch_mac_app(agent_bp["app_path"])

            handoff_info = {
                "mission_id": mission_id,
                "prompt": handoff_prompt,
                "task_file": str(task_file),
                "reply_file": str(done_file),
                "created_at": now_str(),
            }
            set_agent_runtime(
                agent_id,
                activity="waiting_handoff",
                bubble="任务单已投递 AI_Agent_Shared/tasks/inbox，监听 tasks/done 自动回传中...",
                handoff_pending=handoff_info,
            )
            emit_beam("war_room", "muse", agent_bp["color"], "投递 AI_Agent_Shared 看板", ttl=16.0)
            add_log("handoff", agent_id, f"已向 AI_Agent_Shared/tasks/inbox 投递 {fname} 并唤醒 Muse（已复制触发话术）", handoff_prompt[:160])
            return {
                "status": "waiting_handoff",
                "text": (
                    f"【Phoenix·Muse 统一共享看板桥接】任务单已按 PROTOCOL.md 写入 `AI_Agent_Shared/tasks/inbox/{fname}`，1 行触发指令已复制到剪贴板并唤醒 Muse。\n"
                    f"👉 在 Muse 中按 ⌘V 通知 Phoenix 处理；\n"
                    f"⚡ Phoenix 填完「## 结果」并移入 `tasks/done/{fname}` 后，3D 办公室 **1 秒内自动感知并接力下一棒**（也可直接贴到下方回传框）！"
                ),
                "handoff_prompt": handoff_prompt,
                "reply_file": str(done_file),
                "engine": "phoenix-ai-agent-shared",
            }

        # 6. Desktop Bridge Handoff (DeepSeek, Kimi, Doubao, WorkBuddy, Qianwen, or unlogged Claude Desktop)
        handoff_prompt = (
            f"【AI 3D 办公室协同任务 · 角色：{agent_bp['zh_name']}（{agent_bp['role']}）】\n"
            f"{prompt}\n\n"
            f"（请直接输出你的专业回复，完成后复制回 3D 办公室协同面板即可交给下一位 AI 接力。）"
        )
        copy_to_clipboard(handoff_prompt)
        if auto_open_desktop and os.path.exists(agent_bp["app_path"]):
            launch_mac_app(agent_bp["app_path"])

        handoff_info = {
            "mission_id": mission_id,
            "prompt": handoff_prompt,
            "created_at": now_str(),
            "needs_login": mode == "needs_login",
        }
        set_agent_runtime(
            agent_id,
            activity="waiting_handoff",
            bubble="已复制任务并唤醒窗口，等待回传回复...",
            handoff_pending=handoff_info,
        )
        emit_beam("war_room", agent_id, agent_bp["color"], "桌面桥接等待回传", ttl=15.0)
        add_log("handoff", agent_id, f"已为 {agent_bp['zh_name']} 复制协同提示词并唤醒桌面端", handoff_prompt[:140])
        return {
            "status": "waiting_handoff",
            "text": f"已将协同任务复制到系统剪贴板并唤醒 {agent_bp['name']} 桌面窗口。请在 {agent_bp['name']} 中按 ⌘V 粘贴提问，再把回复粘贴回本面板即可继续协同（或在「API 绑定」中填入密钥升级为全自动直连）。",
            "handoff_prompt": handoff_prompt,
            "engine": "desktop-bridge",
        }

    except Exception as e:
        err_msg = str(e)
        set_agent_runtime(agent_id, activity="error", bubble=f"调用异常：{err_msg[:45]}")
        add_log("error", agent_id, f"{agent_bp['zh_name']} 执行出错", err_msg)
        return {"status": "error", "error": err_msg, "text": f"执行失败：{err_msg}"}


def save_mission_markdown(mission):
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = f"collab_{mission['mode']}_{ts}_{mission['id']}.md"
    fpath = WORKSPACE_DIR / fname
    raw_prompt = mission.get("prompt") or ""
    safe_prompt = "【原始任务含敏感内容，已脱敏隐藏】" if p0_core.scan_sensitive_content(raw_prompt)["blocked"] else raw_prompt
    lines = [
        f"# AI 3D 办公室协同报告",
        "",
        f"- **任务 ID**：`{mission['id']}`",
        f"- **协同模式**：{mission['mode_label']}",
        f"- **创建时间**：{mission['created_at']}",
        f"- **参与 AI**：{', '.join(AGENTS_BY_ID[a]['zh_name'] for a in mission['participants'])}",
        "",
        "## 原始任务指令",
        "",
        safe_prompt,
        "",
        "## 各 AI 工位产出记录",
        "",
    ]
    for step in mission["steps"]:
        abp = AGENTS_BY_ID[step["agent_id"]]
        lines.append(f"### {step['index']}. {abp['zh_name']}（{abp['role']}）")
        lines.append(f"- 状态：`{step['status']}` · 引擎：`{step.get('engine', '-')}` · 耗时：`{step.get('latency', '-')}s`")
        lines.append("")
        out_txt = step.get("output") or "_暂无输出_"
        if p0_core.scan_sensitive_content(out_txt)["blocked"]:
            out_txt = "【该步骤产出触发隐私红线，写入共享工作区前已自动脱敏隐藏】"
        lines.append(out_txt)
        lines.append("")
    md_text = "\n".join(lines)
    fpath.write_text(md_text, encoding="utf-8")
    mission["report_file"] = fname
    ws_id = mission.get("workspace_id")
    if ws_id:
        try:
            WORKSPACE_ENGINE.save_output_file(ws_id, fname, md_text)
            mission["workspace_output_file"] = fname
            # Extract compact 1-line summary from last completed output
            summary_src = ""
            for st in reversed(mission.get("steps") or []):
                if st.get("status") == "done" and st.get("output"):
                    summary_src = st["output"].strip().splitlines()[0]
                    break
            WORKSPACE_ENGINE.append_log_entry(
                ws_id,
                mission["id"],
                mission.get("status") or "completed",
                mission.get("participants") or [],
                skill_id=mission.get("skill_id"),
                output_file=fname,
                summary=summary_src or safe_prompt[:100],
            )
            q_item_id = mission.get("queue_item_id")
            if q_item_id:
                q_status = "done" if mission.get("status") == "completed" else (
                    "waiting_handoff" if mission.get("status") == "waiting_handoff" else "error"
                )
                WORKSPACE_ENGINE.update_queue_item(
                    ws_id,
                    q_item_id,
                    status=q_status,
                    mission_id=mission["id"],
                    output_file=fname,
                )
        except Exception:
            pass
    append_working_memory(mission)
    try:
        MISSIONS_CACHE_FILE.write_text(json.dumps(list(MISSIONS.values())[-15:], ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return fname


def run_mission_worker(mission_id, resume_from_index=0):
    with STATE_LOCK:
        mission = MISSIONS.get(mission_id)
        if not mission:
            return
        mode = mission["mode"]
        prompt = mission["prompt"]
        steps = mission["steps"]
        data_class = mission.get("data_class")
        include_memory = bool(mission.get("include_memory", False))
        confirmed_egress = bool(mission.get("confirmed_egress", False))
        workspace_id = mission.get("workspace_id")
        skill_id = mission.get("skill_id")
        include_log = bool(mission.get("include_log", False))

    if mode == "parallel":
        # Run all participants concurrently (heavy CLIs are automatically bounded <=2 by HEAVY_CLI_QUEUE!)
        threads = []
        emit_beam("antigravity", "war_room", "#4f8cff", "开启并行协同", ttl=10.0)

        def run_one(step):
            aid = step["agent_id"]
            abp = AGENTS_BY_ID[aid]
            emit_beam("war_room", aid, abp["color"], "任务派发", ttl=9.0)
            with STATE_LOCK:
                step["status"] = "running"
                bump_state_version()
            role_prompt = (
                f"你现在身处用户的「3D AI 办公室」并行头脑风暴会议中，你的岗位是【{abp['role']}】，擅长【{abp['specialty']}】。\n"
                f"请从你的专长视角，对以下任务给出精炼、高价值、可直接落地的建议（用中文，控制在 300 字以内）：\n\n{prompt}"
            )
            res = execute_agent_task(
                aid,
                role_prompt,
                mission_id=mission_id,
                stage_label="并行头脑风暴",
                auto_open_desktop=False,
                data_class=data_class,
                include_memory=include_memory,
                confirmed_egress=confirmed_egress,
                step_ref=step,
                base_prompt=prompt,
                workspace_id=workspace_id,
                skill_id=skill_id,
                include_log=include_log,
            )
            with STATE_LOCK:
                step["status"] = res["status"]
                step["output"] = res.get("text", "")
                step["latency"] = res.get("latency")
                step["engine"] = res.get("engine", "")
                step["handoff_prompt"] = res.get("handoff_prompt")
                step["reply_file"] = res.get("reply_file")
                step["dual_session"] = bool(res.get("dual_session"))
                bump_state_version()

        for s in steps:
            t = threading.Thread(target=run_one, args=(s,), daemon=True)
            threads.append(t)
            t.start()
        for t in threads:
            t.join()

        with STATE_LOCK:
            mission["status"] = p0_core.resolve_mission_status(steps)
            save_mission_markdown(mission)
            bump_state_version()
        add_log("mission", "antigravity", f"并行协同任务 #{mission_id} 状态更新：{p0_core.format_mission_status_zh(mission['status'])} ({mission['status']})")
        return

    # Sequential Pipeline or Dual Review
    prev_agent = "war_room"
    for idx in range(resume_from_index, len(steps)):
        with STATE_LOCK:
            step = steps[idx]
            aid = step["agent_id"]
            abp = AGENTS_BY_ID[aid]
            step["status"] = "running"
            bump_state_version()
            prior_context = []
            for ps in steps[:idx]:
                if ps.get("output"):
                    p_bp = AGENTS_BY_ID[ps["agent_id"]]
                    prior_context.append(f"【{p_bp['zh_name']} 的产出】\n{ps['output']}")

        emit_beam(prev_agent, aid, abp["color"], f"第 {idx+1} 棒接力", ttl=12.0)

        if idx == 0:
            stage_prompt = (
                f"你现在是「3D AI 办公室」接力协同的第 1 棒，岗位是【{abp['role']}】。\n"
                f"请围绕以下任务完成初稿/核心方案（用中文，结构清晰、重点突出）：\n\n{prompt}"
            )
        elif mode == "review" and idx == len(steps) - 1:
            stage_prompt = (
                f"你现在是「3D AI 办公室」深度评审官，岗位是【{abp['role']}】。\n"
                f"原始任务：\n{prompt}\n\n"
                f"前序同事已经完成了初稿：\n" + "\n\n".join(prior_context) + "\n\n"
                f"请你严格评审上述内容，指出漏洞与改进点，并输出优化升级后的最终版本（用中文）："
            )
        else:
            stage_prompt = (
                f"你现在是「3D AI 办公室」接力流水线的第 {idx+1} 棒，岗位是【{abp['role']}】，擅长【{abp['specialty']}】。\n"
                f"原始任务：\n{prompt}\n\n"
                f"前序同事产出：\n" + "\n\n".join(prior_context) + "\n\n"
                f"请在前序产出基础上，发挥你的专长继续深化、补全或优化（用中文）："
            )

        res = execute_agent_task(
            aid,
            stage_prompt,
            mission_id=mission_id,
            stage_label=f"第 {idx+1} 棒",
            auto_open_desktop=True,
            data_class=data_class,
            include_memory=include_memory,
            confirmed_egress=confirmed_egress,
            step_ref=step,
            base_prompt=prompt,
        )
        with STATE_LOCK:
            step["status"] = res["status"]
            step["output"] = res.get("text", "")
            step["latency"] = res.get("latency")
            step["engine"] = res.get("engine", "")
            step["handoff_prompt"] = res.get("handoff_prompt")
            step["reply_file"] = res.get("reply_file")
            step["dual_session"] = bool(res.get("dual_session"))
            bump_state_version()

        if res["status"] == "waiting_handoff":
            with STATE_LOCK:
                mission["status"] = p0_core.resolve_mission_status(steps)
                mission["paused_index"] = idx
                save_mission_markdown(mission)
                bump_state_version()
            return

        prev_agent = aid

    with STATE_LOCK:
        mission["status"] = p0_core.resolve_mission_status(steps)
        save_mission_markdown(mission)
        bump_state_version()
    beam_col = "#34d399" if mission["status"] == "completed" else "#ef4444"
    emit_beam(prev_agent, "war_room", beam_col, p0_core.format_mission_status_zh(mission["status"]), ttl=10.0)
    add_log("mission", "antigravity", f"接力协同任务 #{mission_id} 结束：{p0_core.format_mission_status_zh(mission['status'])}（报告 {mission.get('report_file')}）")


# ==================== HTTP ROUTES ====================


@app.route("/")
def index():
    return send_from_directory(str(STATIC_DIR), "index.html")


@app.route("/api/scan", methods=["GET", "POST"])
def api_scan():
    data = scan_ai_ecosystem()
    bump_state_version()
    if request.method == "POST":
        add_log("scan", "antigravity", f"已完成全机 AI 应用复检：{data['summary']['total_installed']} 款已安装，{data['summary']['running_count']} 款运行中")
    return jsonify(data)


@app.route("/api/state", methods=["GET"])
def api_state():
    global _LAST_SHARED_SIG
    now = time.time()
    since_ver = request.args.get("since_ver", type=int)
    with STATE_LOCK:
        prev_beams = len(ACTIVE_BEAMS)
        ACTIVE_BEAMS[:] = [b for b in ACTIVE_BEAMS if b["expires_at"] > now]
        changed_internal = len(ACTIVE_BEAMS) != prev_beams
        # Auto-cool speaking state back to idle after 25s
        for aid, rt in AGENT_RUNTIME.items():
            if rt.get("activity") == "speaking" and now - rt.get("updated_at", 0) > 25:
                rt["activity"] = "idle"
                changed_internal = True
        cur_sig = _compute_shared_dir_sig()
        if cur_sig != _LAST_SHARED_SIG:
            _LAST_SHARED_SIG = cur_sig
            changed_internal = True
        if changed_internal:
            bump_state_version()
        if since_ver is not None and since_ver == STATE_VERSION:
            return jsonify({"changed": False, "state_version": STATE_VERSION})
        payload = {
            "changed": True,
            "state_version": STATE_VERSION,
            "scan": LAST_SCAN,
            "runtime": AGENT_RUNTIME,
            "beams": list(ACTIVE_BEAMS),
            "logs": ACTIVITY_LOG[:40],
            "missions": list(MISSIONS.values())[-12:][::-1],
            "shared_office": get_formatted_shared_office(),
            "cli_queue": HEAVY_CLI_QUEUE.snapshot(),
            "workspaces_state": WORKSPACE_ENGINE.snapshot(),
        }
    return jsonify(payload)


@app.route("/api/agent/<agent_id>/ping", methods=["POST"])
def api_ping_agent(agent_id):
    if agent_id not in AGENTS_BY_ID:
        return jsonify({"error": "unknown agent"}), 404

    def worker():
        abp = AGENTS_BY_ID[agent_id]
        emit_beam("antigravity", agent_id, abp["color"], "实时握手检测", ttl=8.0)
        set_agent_runtime(agent_id, activity="thinking", bubble="正在进行实机握手自检...")
        scan = scan_ai_ecosystem()
        st = next((a for a in scan["agents"] if a["id"] == agent_id), None)

        try:
            if agent_id == "antigravity":
                set_agent_runtime(agent_id, activity="speaking", bubble="总控在线！随时准备调度全员协同。", last_output="Antigravity 主控引擎在线，运行正常（v" + st["version"] + "）。", last_latency=0.05, live_verified=True, last_check=now_str())
                emit_beam("antigravity", "war_room", abp["color"], "在线确认")
                add_log("ping", agent_id, "Antigravity 握手成功 (0.05s)")
            elif agent_id == "codex" and st["callable_mode"] == "direct_cli":
                res = invoke_codex("用一句不超过20字的中文向3D办公室点名报到，说明你是Codex。不要执行任何命令。")
                set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:50], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
                emit_beam("codex", "antigravity", abp["color"], f"在线 {res['latency']}s")
                add_log("ping", agent_id, f"Codex 实机握手成功 ({res['latency']}s)", res["text"])
            elif agent_id == "claude" and st["callable_mode"] == "direct_cli":
                res = invoke_claude_cli("用一句不超过20字的中文向3D办公室点名报到，说明你是Claude。")
                set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:50], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
                emit_beam("claude", "antigravity", abp["color"], f"在线 {res['latency']}s")
                add_log("ping", agent_id, f"Claude CLI 实机握手成功 ({res['latency']}s)", res["text"])
            elif agent_id == "workbuddy" and st["callable_mode"] == "direct_cli":
                res = invoke_workbuddy_cli("用一句不超过20字的中文向3D办公室点名报到，说明你是WorkBuddy。")
                set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:50], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
                emit_beam("workbuddy", "antigravity", abp["color"], f"在线 {res['latency']}s")
                add_log("ping", agent_id, f"WorkBuddy 内置 CLI 握手成功 ({res['latency']}s)", res["text"])
            elif agent_id == "kimi" and st["callable_mode"] == "direct_cli":
                res = invoke_kimi_cli("用一句不超过20字的中文向3D办公室点名报到，说明你是Kimi。")
                set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:50], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
                emit_beam("kimi", "antigravity", abp["color"], f"在线 {res['latency']}s")
                add_log("ping", agent_id, f"Kimi CLI 握手成功 ({res['latency']}s)", res["text"])
            elif agent_id == "doubao" and st["callable_mode"] == "direct_cli":
                res = invoke_doubao_cli("用一句不超过20字的中文向3D办公室点名报到，说明你是豆包。")
                set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:50], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
                emit_beam("doubao", "antigravity", abp["color"], f"在线 {res['latency']}s")
                add_log("ping", agent_id, f"豆包 CLI 握手成功 ({res['latency']}s)", res["text"])
            elif agent_id == "muse" and st["callable_mode"] == "direct_cli":
                res = invoke_muse_cli("用一句不超过20字的中文向3D办公室点名报到，说明你是Muse。")
                set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:50], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
                emit_beam("muse", "antigravity", abp["color"], f"在线 {res['latency']}s")
                add_log("ping", agent_id, f"Muse CLI 握手成功 ({res['latency']}s)", res["text"])
            elif agent_id == "qianwen" and st["callable_mode"] == "direct_cli":
                res = invoke_qwen_cli("用一句不超过20字的中文向3D办公室点名报到，说明你是通义千问。")
                set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:50], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
                emit_beam("qianwen", "antigravity", abp["color"], f"在线 {res['latency']}s")
                add_log("ping", agent_id, f"Qwen CLI 握手成功 ({res['latency']}s)", res["text"])
            elif st and st["custom_api_configured"]:
                res = invoke_openai_compatible(agent_id, "用一句不超过20字的中文向3D办公室点名报到。")
                set_agent_runtime(agent_id, activity="speaking", bubble=res["text"][:50], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
                emit_beam(agent_id, "antigravity", abp["color"], f"API 在线 {res['latency']}s")
                add_log("ping", agent_id, f"{abp['zh_name']} API 握手成功 ({res['latency']}s)", res["text"])
            else:
                # Desktop app live status verification
                msg = f"{abp['name']} v{st['version']} · {st['login_label']}（进程 {st['proc_count']} 个，内存 {st['ram_mb']} MB）"
                act = "speaking" if st["running"] else "idle"
                set_agent_runtime(agent_id, activity=act, bubble=st["login_label"], last_output=msg, last_latency=0.1, live_verified=st["running"], last_check=now_str())
                if st["running"]:
                    emit_beam(agent_id, "antigravity", abp["color"], "进程在线")
                add_log("ping", agent_id, f"{abp['zh_name']} 状态核验完成", msg)
        except Exception as e:
            set_agent_runtime(agent_id, activity="error", bubble=f"握手失败：{str(e)[:45]}", last_output=str(e), last_check=now_str())
            add_log("error", agent_id, f"{abp['zh_name']} 握手异常", str(e))

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"ok": True, "agent_id": agent_id, "message": "已发起实机握手检测"})


@app.route("/api/rollcall", methods=["POST"])
def api_rollcall():
    """Full-office roll call: re-scans Mac & pings all online/callable agents concurrently!"""
    def worker():
        scan = scan_ai_ecosystem()
        add_log("rollcall", "antigravity", f"全员点名启动！正在逐一核验 {len(scan['agents'])} 位 AI 同事...")
        for a in scan["agents"]:
            aid = a["id"]
            emit_beam("antigravity", aid, a["color"], "点名自检", ttl=6.0)
            if aid in ("codex", "claude", "workbuddy", "kimi", "doubao", "muse", "qianwen") and a["status_tier"] == "online_direct":
                # Trigger real live ping in separate thread
                threading.Thread(target=lambda i=aid: _ping_callable(i), daemon=True).start()
            elif a.get("custom_api_configured"):
                threading.Thread(target=lambda i=aid: _ping_callable(i), daemon=True).start()
            else:
                msg = f"{a['name']} v{a['version']} · {a['login_label']}"
                set_agent_runtime(
                    aid,
                    activity="speaking" if a["running"] else "idle",
                    bubble=a["login_label"],
                    last_output=msg,
                    live_verified=a["running"],
                    last_check=now_str(),
                )
        add_log("rollcall", "antigravity", "全员点名指令已下发完毕（实机直连工位正在返回握手回执）")

    def _ping_callable(aid):
        abp = AGENTS_BY_ID[aid]
        set_agent_runtime(aid, activity="thinking", bubble="正在回应全员点名...")
        try:
            if load_providers().get(aid, {}).get("api_key"):
                res = invoke_openai_compatible(aid, "用一句简短中文向3D AI办公室报到。")
            elif aid == "codex":
                res = invoke_codex("用一句简短中文向3D AI办公室报到，说明Codex已就位。不要执行命令。")
            elif aid == "claude":
                res = invoke_claude_cli("用一句简短中文向3D AI办公室报到，说明Claude已就位。")
            elif aid == "workbuddy":
                res = invoke_workbuddy_cli("用一句简短中文向3D AI办公室报到，说明WorkBuddy已就位。")
            elif aid == "kimi":
                res = invoke_kimi_cli("用一句简短中文向3D AI办公室报到，说明Kimi已就位。")
            elif aid == "doubao":
                res = invoke_doubao_cli("用一句简短中文向3D AI办公室报到，说明豆包已就位。")
            elif aid == "muse":
                res = invoke_muse_cli("用一句简短中文向3D AI办公室报到，说明Muse已就位。")
            elif aid == "qianwen":
                res = invoke_qwen_cli("用一句简短中文向3D AI办公室报到，说明通义千问已就位。")
            else:
                res = invoke_openai_compatible(aid, "用一句简短中文向3D AI办公室报到。")
            set_agent_runtime(aid, activity="speaking", bubble=res["text"][:55], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam(aid, "war_room", abp["color"], f"已就位 {res['latency']}s", ttl=9.0)
            add_log("ping", aid, f"{abp['zh_name']} 点名报到成功 ({res['latency']}s)", res["text"])
        except Exception as e:
            set_agent_runtime(aid, activity="error", bubble=f"报到超时/失败：{str(e)[:40]}", last_check=now_str())
            add_log("error", aid, f"{abp['zh_name']} 点名报到失败", str(e))

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"ok": True, "message": "全员点名已启动"})


def _start_single_mission(
    agent_id,
    prompt,
    *,
    data_class=None,
    include_memory=False,
    confirmed_egress=False,
    workspace_id=None,
    skill_id=None,
    include_log=False,
    queue_item_id=None,
):
    job_id = uuid.uuid4().hex[:8]
    mission = {
        "id": job_id,
        "mode": "single",
        "mode_label": f"单兵调度 · {AGENTS_BY_ID[agent_id]['zh_name']}",
        "prompt": prompt,
        "data_class": data_class if data_class in p0_core.VALID_DATA_CLASSES else "sensitive",
        "include_memory": include_memory,
        "confirmed_egress": confirmed_egress,
        "workspace_id": workspace_id or None,
        "skill_id": skill_id or None,
        "include_log": bool(include_log),
        "queue_item_id": queue_item_id or None,
        "participants": [agent_id],
        "status": "running",
        "created_at": now_str(),
        "steps": [{"index": 1, "agent_id": agent_id, "status": "running", "output": "", "latency": None, "engine": ""}],
        "report_file": None,
    }
    with STATE_LOCK:
        MISSIONS[job_id] = mission
        bump_state_version()

    def worker():
        emit_beam("antigravity", agent_id, AGENTS_BY_ID[agent_id]["color"], "单兵派发", ttl=9.0)
        res = execute_agent_task(
            agent_id,
            prompt,
            mission_id=job_id,
            auto_open_desktop=True,
            data_class=data_class,
            include_memory=include_memory,
            confirmed_egress=confirmed_egress,
            step_ref=mission["steps"][0],
            workspace_id=workspace_id,
            skill_id=skill_id,
            include_log=include_log,
        )
        with STATE_LOCK:
            step = mission["steps"][0]
            step["status"] = res["status"]
            step["output"] = res.get("text", "")
            step["latency"] = res.get("latency")
            step["engine"] = res.get("engine", "")
            step["handoff_prompt"] = res.get("handoff_prompt")
            step["reply_file"] = res.get("reply_file")
            step["dual_session"] = bool(res.get("dual_session"))
            mission["status"] = p0_core.resolve_mission_status(mission["steps"])
            save_mission_markdown(mission)
            bump_state_version()

    threading.Thread(target=worker, daemon=True).start()
    return mission


def _start_collab_mission(
    prompt,
    mode,
    participants,
    *,
    data_class=None,
    include_memory=False,
    confirmed_egress=False,
    workspace_id=None,
    skill_id=None,
    include_log=False,
    queue_item_id=None,
):
    mode_labels = {
        "parallel": "并行头脑风暴 (圆桌会议)",
        "pipeline": "接力流水线 (逐棒传递)",
        "review": "深度双审模式 (起草+评审)",
    }
    mission_id = uuid.uuid4().hex[:8]
    mission = {
        "id": mission_id,
        "mode": mode,
        "mode_label": mode_labels.get(mode, mode),
        "prompt": prompt,
        "data_class": data_class if data_class in p0_core.VALID_DATA_CLASSES else "sensitive",
        "include_memory": include_memory,
        "confirmed_egress": confirmed_egress,
        "workspace_id": workspace_id or None,
        "skill_id": skill_id or None,
        "include_log": bool(include_log),
        "queue_item_id": queue_item_id or None,
        "participants": participants,
        "status": "running",
        "created_at": now_str(),
        "paused_index": None,
        "steps": [
            {"index": i + 1, "agent_id": aid, "status": "pending", "output": "", "latency": None, "engine": ""}
            for i, aid in enumerate(participants)
        ],
        "report_file": None,
    }
    with STATE_LOCK:
        MISSIONS[mission_id] = mission
        bump_state_version()

    add_log("mission", "antigravity", f"启动多AI协同 [{mission['mode_label']}] ({len(participants)} 位成员 · 分级:{mission['data_class']})", prompt[:160])
    threading.Thread(target=run_mission_worker, args=(mission_id, 0), daemon=True).start()
    return mission


@app.route("/api/agent/<agent_id>/run", methods=["POST"])
def api_run_agent(agent_id):
    if agent_id not in AGENTS_BY_ID:
        return jsonify({"error": "unknown agent"}), 404
    body = request.get_json(force=True, silent=True) or {}
    prompt = (body.get("prompt") or "").strip()
    data_class = body.get("data_class")
    include_memory = bool(body.get("include_memory", False))
    confirmed_egress = bool(body.get("confirmed_egress", False))
    workspace_id = (body.get("workspace_id") or "").strip() or None
    skill_id = (body.get("skill_id") or "").strip() or None
    include_log = bool(body.get("include_log", False))
    if not prompt:
        return jsonify({"error": "prompt is required"}), 400

    assembled = assemble_full_prompt(
        prompt,
        agent_id,
        include_memory=include_memory,
        workspace_id=workspace_id,
        skill_id=skill_id,
        include_log=include_log,
    )
    egress = p0_core.validate_final_egress(assembled, data_class=data_class, confirmed_egress=confirmed_egress, base_prompt=prompt)
    if not egress["allowed"]:
        return jsonify({"error": "；".join(egress["reasons"]), "privacy": egress}), 400

    mission = _start_single_mission(
        agent_id,
        prompt,
        data_class=data_class,
        include_memory=include_memory,
        confirmed_egress=confirmed_egress,
        workspace_id=workspace_id,
        skill_id=skill_id,
        include_log=include_log,
    )
    return jsonify({"ok": True, "mission_id": mission["id"]})


@app.route("/api/collaborate", methods=["POST"])
def api_collaborate():
    body = request.get_json(force=True, silent=True) or {}
    prompt = (body.get("prompt") or "").strip()
    mode = body.get("mode") or "parallel"
    participants = body.get("participants") or ["antigravity", "codex"]
    participants = [p for p in participants if p in AGENTS_BY_ID]
    data_class = body.get("data_class")
    include_memory = bool(body.get("include_memory", False))
    confirmed_egress = bool(body.get("confirmed_egress", False))
    workspace_id = (body.get("workspace_id") or "").strip() or None
    skill_id = (body.get("skill_id") or "").strip() or None
    include_log = bool(body.get("include_log", False))
    if not prompt:
        return jsonify({"error": "请输入协同任务内容"}), 400
    if not participants:
        return jsonify({"error": "请至少选择一位 AI 同事"}), 400

    # P0/P1 Privacy Egress Gate enforced on ALL participants (including workspace skill/log.md!)
    assembled = assemble_full_prompt(
        prompt,
        participants[0],
        include_memory=include_memory,
        workspace_id=workspace_id,
        skill_id=skill_id,
        include_log=include_log,
    )
    egress = p0_core.validate_final_egress(assembled, data_class=data_class, confirmed_egress=confirmed_egress, base_prompt=prompt)
    if not egress["allowed"]:
        add_log("privacy_block", "antigravity", f"隐私门禁拦截协同任务 ({egress['effective_class']})", "；".join(egress["reasons"]))
        return jsonify({"error": "；".join(egress["reasons"]), "privacy": egress}), 400

    mission = _start_collab_mission(
        prompt,
        mode,
        participants,
        data_class=data_class,
        include_memory=include_memory,
        confirmed_egress=confirmed_egress,
        workspace_id=workspace_id,
        skill_id=skill_id,
        include_log=include_log,
    )
    return jsonify({"ok": True, "mission_id": mission["id"], "mission": mission})


def complete_handoff_step(mission_id, agent_id, reply_text, engine_label="desktop-bridge (已回传)"):
    """Complete a waiting_handoff step (from either manual paste-back or auto outbox watcher)."""
    with STATE_LOCK:
        mission = MISSIONS.get(mission_id)
        if not mission:
            return None
        step_idx = None
        for i, s in enumerate(mission["steps"]):
            if s["agent_id"] == agent_id and s["status"] == "waiting_handoff":
                s["status"] = "done"
                s["output"] = reply_text
                s["engine"] = engine_label
                step_idx = i
                break
        if step_idx is None:
            return None

        abp = AGENTS_BY_ID[agent_id]
        set_agent_runtime(
            agent_id,
            activity="speaking",
            bubble=reply_text[:55],
            last_output=reply_text,
            handoff_pending=None,
            live_verified=True,
            last_check=now_str(),
        )
        emit_beam(agent_id, "war_room", abp["color"], "产出已自动回传", ttl=10.0)
        add_log("result", agent_id, f"收到 {abp['zh_name']} 回传成果 ({engine_label})", reply_text[:160])

        if mission["mode"] in ("pipeline", "review") and step_idx + 1 < len(mission["steps"]):
            mission["status"] = "running"
            mission["paused_index"] = None
            threading.Thread(target=run_mission_worker, args=(mission_id, step_idx + 1), daemon=True).start()
        else:
            mission["status"] = p0_core.resolve_mission_status(mission["steps"])
            save_mission_markdown(mission)
            bump_state_version()
        return mission


def claude_outbox_watcher_loop():
    """Automatically detects reply files written by Antigravity Claude or Phoenix (Muse) and syncs done tasks to working-memory.md!"""
    last_done_sig = None
    while True:
        try:
            if MUSE_DONE_DIR.is_dir() and not MUSE_DONE_DIR.is_symlink():
                done_sig = tuple(
                    sorted(
                        (p.name, p.stat().st_mtime_ns)
                        for p in MUSE_DONE_DIR.iterdir()
                        if p.suffix == ".md" and not p.is_symlink() and p.is_file()
                    )
                )
                if done_sig != last_done_sig:
                    last_done_sig = done_sig
                    res = sync_done_tasks_to_working_memory()
                    if res.get("written"):
                        bump_state_version()
            pending = []
            with STATE_LOCK:
                for mid, m in MISSIONS.items():
                    for s in m.get("steps", []):
                        if s.get("status") == "waiting_handoff" and s.get("reply_file"):
                            pending.append((mid, s["agent_id"], s["reply_file"]))
            for mid, aid, rpath in pending:
                p = Path(rpath)
                if p.exists() and p.stat().st_size > 0:
                    text = p.read_text(encoding="utf-8", errors="ignore").strip()
                    if aid == "muse" and "## 结果" in text:
                        res_part = text.split("## 结果", 1)[1].strip()
                        if not res_part or res_part in ("（待 Phoenix 填写）", "(待 Phoenix 填写)"):
                            continue
                        text = res_part
                    if text:
                        eng = "Phoenix·AI_Agent_Shared 自动回传" if aid == "muse" else "AGY·Claude 自动回传"
                        complete_handoff_step(mid, aid, text, engine_label=eng)
        except Exception:
            pass
        time.sleep(1.0)


@app.route("/api/mission/<mission_id>/handoff", methods=["POST"])
def api_submit_handoff(mission_id):
    """Receive user-pasted reply from a Desktop GUI AI app and continue pipeline/complete mission!"""
    body = request.get_json(force=True, silent=True) or {}
    agent_id = body.get("agent_id")
    reply_text = (body.get("reply") or "").strip()
    if not reply_text:
        return jsonify({"error": "回复内容不能为空"}), 400

    mission = complete_handoff_step(mission_id, agent_id, reply_text, engine_label="desktop-bridge (已回传)")
    if mission is None:
        return jsonify({"error": "未找到等待回传的工位步骤"}), 400
    return jsonify({"ok": True, "mission": mission})


@app.route("/api/agent/<agent_id>/launch", methods=["POST"])
def api_launch_agent(agent_id):
    if agent_id not in AGENTS_BY_ID:
        return jsonify({"error": "unknown agent"}), 404
    body = request.get_json(force=True, silent=True) or {}
    prompt = body.get("prompt")
    action = body.get("action") or "open_app"
    abp = AGENTS_BY_ID[agent_id]

    if action == "claude_login":
        script = f'tell application "Terminal" to do script "{CLAUDE_CLI_BIN} auth login"'
        subprocess.Popen(["osascript", "-e", script])
        add_log("action", agent_id, "已打开终端准备执行 Claude Code 登录")
        return jsonify({"ok": True, "message": "已打开终端窗口，请按提示完成 Claude Code 登录"})

    if action == "workbuddy_login":
        helper = BASE_DIR / "一键登录WorkBuddy与Kimi.command"
        if helper.is_file():
            subprocess.Popen(["open", "-a", "Terminal", str(helper)])
        else:
            cmd = f'unset CODEBUDDY_FORCE_HEADLESS_BUNDLE CODEBUDDY_FORCE_LITE_WB_BUNDLE; clear; echo "🚀 正在启动完整原生版 CodeBuddy CLI — 进入后输入 /login 回车"; "{WORKBUDDY_NATIVE_CLI}"'
            script = f'tell application "Terminal"\nactivate\ndo script "{cmd.replace(chr(34), chr(92) + chr(34))}"\nend tell'
            subprocess.Popen(["osascript", "-e", script])
        add_log("action", agent_id, "已打开终端启动「一键登录WorkBuddy与Kimi」（清除 headless 变量防报错）")
        return jsonify({"ok": True, "message": "已打开终端！输入 /login 完成授权后，WorkBuddy·千问 与 Kimi 将同时恢复直连"})

    if action == "doubao_login":
        cmd = f'export PATH="{LOCAL_CLI_PATH_PREFIX}:$PATH"; clear; echo "🚀 正在启动豆包官方 CLI 扫码登录（手机豆包或飞书扫码即可）..."; "{DOUBAO_NATIVE_CLI}" login'
        script = f'tell application "Terminal"\nactivate\ndo script "{cmd.replace(chr(34), chr(92) + chr(34))}"\nend tell'
        subprocess.Popen(["osascript", "-e", script])
        add_log("action", agent_id, "已打开终端启动豆包 CLI 扫码登录")
        return jsonify({"ok": True, "message": "已打开终端启动豆包 CLI 扫码登录！扫码完成后即可免开 App 直连"})

    if action == "kimi_login":
        kimi_helper = BASE_DIR / "一键登录Kimi独立直连.command"
        if kimi_helper.is_file():
            subprocess.Popen(["open", "-a", "Terminal", str(kimi_helper)])
            add_log("action", agent_id, "已打开终端启动官方独立 Kimi Code CLI 授权向导")
            return jsonify({"ok": True, "message": "已打开终端启动官方独立 Kimi CLI 登录！授权完成后将自动切到独立通道"})
        cmd = f'export PATH="{LOCAL_CLI_PATH_PREFIX}:$PATH"; clear; echo "🚀 正在启动 Kimi Code CLI 官方登录（中国大陆区 kimi.com）..."; "{KIMI_NATIVE_CLI}" login --region mainland-cn'
        script = f'tell application "Terminal"\nactivate\ndo script "{cmd.replace(chr(34), chr(92) + chr(34))}"\nend tell'
        subprocess.Popen(["osascript", "-e", script])
        add_log("action", agent_id, "已打开终端启动 Kimi Code CLI 登录")
        return jsonify({"ok": True, "message": "已打开终端启动 Kimi CLI 登录！按提示完成授权即可免开 App 直连"})

    if action == "qwen_login":
        cmd = f'export PATH="{LOCAL_CLI_PATH_PREFIX}:$PATH"; clear; echo "🚀 正在启动通义千问 Qwen Code CLI — 请按提示选择登录方式（或输入 /auth）..."; "{QWEN_NATIVE_CLI}"'
        script = f'tell application "Terminal"\nactivate\ndo script "{cmd.replace(chr(34), chr(92) + chr(34))}"\nend tell'
        subprocess.Popen(["osascript", "-e", script])
        add_log("action", agent_id, "已打开终端启动通义千问 Qwen Code CLI 登录")
        return jsonify({"ok": True, "message": "已打开终端进入 Qwen Code CLI！按提示完成登录即可免开 App 直连"})

    if action == "open_muse_bridge":
        subprocess.Popen(["open", str(AI_AGENT_SHARED_DIR)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.path.exists(abp["app_path"]):
            launch_mac_app(abp["app_path"])
        add_log("action", agent_id, "已打开统一共享文件夹 ~/Downloads/AI_Agent_Shared 并唤醒 Muse (Phoenix) 桌面端")
        return jsonify({"ok": True, "message": "已打开 AI_Agent_Shared 共享看板并唤醒 Muse！任务走 tasks/inbox → tasks/done 自动接力"})

    if action == "muse_login":
        proxies = urllib.request.getproxies()
        px_exports = ""
        if proxies.get("http"):
            px_exports += f'export HTTP_PROXY="{proxies["http"]}"; '
        if proxies.get("https"):
            px_exports += f'export HTTPS_PROXY="{proxies["https"]}"; '
        cmd = f'export PATH="{LOCAL_CLI_PATH_PREFIX}:$PATH"; export MUSE_NO_AUTO_UPDATE=1; {px_exports}clear; echo "🚀 Meta 官方 Muse Code CLI 授权登录 — 按一下回车打开浏览器并确认授权码！"; "{MUSE_NATIVE_CLI}" login'
        script = f'tell application "Terminal"\nactivate\ndo script "{cmd.replace(chr(34), chr(92) + chr(34))}"\nend tell'
        subprocess.Popen(["osascript", "-e", script])
        add_log("action", agent_id, "已打开终端启动 Meta Muse Code CLI 授权登录")
        return jsonify({"ok": True, "message": "已打开终端启动 Muse CLI 授权登录！按回车在浏览器确认授权码即可免开 App 直连"})

    if action == "quit_app":
        if agent_id == "antigravity":
            return jsonify({"error": "不能在办公室内退出主控 Antigravity"}), 400
        subprocess.run(["osascript", "-e", f'tell application "{abp["app_name"]}" to quit'], capture_output=True)
        time.sleep(0.8)
        scan_ai_ecosystem()
        add_log("action", agent_id, f"已优雅退出 {abp['app_name']} 桌面端释放内存（工位仍可随时 API 直连或按需唤醒）")
        return jsonify({"ok": True, "message": f"已关闭 {abp['app_name']} 桌面窗口释放内存！"})

    if action == "copy_claude_init":
        init_prompt = (
            f"你好！你是「AI 3D 办公室」的【Claude 评审官】，与另一个 Antigravity 会话（Gemini 主控）以及 3D 办公室（http://127.0.0.1:8765）协同工作。\n"
            f"请先阅读共享协同协议：{PROTOCOL_FILE}\n"
            f"后续每当你收到 claude_inbox/task_*.md 任务单时，请以严谨的 Claude 评审视角完成审校或优化，并将结果写入对应的 claude_outbox/reply_*.md（3D 办公室会自动监听并触发后续接力）。现在请简短确认就位！"
        )
        copy_to_clipboard(init_prompt)
        add_log("action", agent_id, "已复制「AGY·Claude 评审官」会话初始化激活指令到剪贴板")
        return jsonify({"ok": True, "message": "已复制 Claude 会话激活指令！切换到置顶的 Claude 会话按 ⌘V 发送即可"})

    if prompt:
        egress = p0_core.validate_final_egress(
            prompt,
            data_class=body.get("data_class"),
            confirmed_egress=bool(body.get("confirmed_egress", False)),
            base_prompt=prompt,
        )
        if not egress["allowed"]:
            add_log("privacy_block", agent_id, f"桌面唤醒/剪贴板门禁拦截 ({egress['effective_class']})", "；".join(egress["reasons"]))
            return jsonify({"error": "；".join(egress["reasons"]), "privacy": egress}), 400

    if action == "copy_only" and prompt:
        copy_to_clipboard(prompt)
        add_log("action", agent_id, f"已重新复制 {abp['zh_name']} 的 1 行触发指令到剪贴板")
        return jsonify({"ok": True, "message": "已重新复制 1 行触发指令！切到置顶「🔍 Claude 评审官」会话按 ⌘V 发送即可"})

    if prompt:
        copy_to_clipboard(prompt)
    if os.path.exists(abp["app_path"]):
        launch_mac_app(abp["app_path"])
        emit_beam("war_room", agent_id, abp["color"], "唤醒桌面应用", ttl=5.0)
        add_log("action", agent_id, f"已唤醒 {abp['name']} 桌面应用" + ("并复制提示词到剪贴板" if prompt else ""))
        return jsonify({"ok": True, "message": f"已唤醒 {abp['name']}"})
    return jsonify({"error": "应用未找到"}), 404


@app.route("/api/quit_desktop_apps", methods=["POST"])
def api_quit_desktop_apps():
    """Gracefully quit heavy desktop AI apps to free RAM while keeping 3D Office + API/CLI ready."""
    body = request.get_json(force=True, silent=True) or {}
    targets = body.get("agent_ids") or ["doubao", "qianwen", "kimi", "workbuddy"]
    closed = []
    for aid in targets:
        if aid in AGENTS_BY_ID and aid != "antigravity":
            app_name = AGENTS_BY_ID[aid]["app_name"]
            subprocess.run(["osascript", "-e", f'tell application "{app_name}" to quit'], capture_output=True)
            closed.append(app_name)
    time.sleep(1.0)
    scan = scan_ai_ecosystem()
    add_log("action", "antigravity", f"已一键关闭冗余桌面端释放内存：{', '.join(closed)}（当前 AI 内存 {scan['summary']['total_ai_ram_mb']} MB）")
    return jsonify({"ok": True, "closed": closed, "ram_mb": scan["summary"]["total_ai_ram_mb"]})


@app.route("/api/providers", methods=["GET", "POST"])
def api_providers():
    if request.method == "GET":
        saved = load_providers()
        safe = {}
        for aid, preset in PROVIDER_PRESETS.items():
            cur = saved.get(aid, {})
            safe[aid] = {
                "label": preset["label"],
                "base_url": cur.get("base_url") or preset["base_url"],
                "model": cur.get("model") or preset["default_model"],
                "console_url": preset.get("console_url", ""),
                "hint": preset.get("hint", ""),
                "configured": bool(cur.get("api_key")),
            }
        return jsonify(safe)

    body = request.get_json(force=True, silent=True) or {}
    aid = body.get("agent_id")
    if aid not in PROVIDER_PRESETS:
        return jsonify({"error": "unsupported agent for custom API"}), 400
    saved = load_providers()
    if body.get("clear"):
        saved.pop(aid, None)
        save_providers(saved)
        scan_ai_ecosystem()
        add_log("config", aid, f"已清除 {AGENTS_BY_ID[aid]['zh_name']} 的自定义 API 绑定")
        return jsonify({"ok": True})

    api_key = (body.get("api_key") or "").strip()
    base_url = (body.get("base_url") or PROVIDER_PRESETS[aid]["base_url"]).strip()
    model = (body.get("model") or PROVIDER_PRESETS[aid]["default_model"]).strip()
    parsed_url = urllib.parse.urlparse(base_url)
    if parsed_url.scheme not in ("https", "http") or not parsed_url.netloc:
        return jsonify({"error": "非法的 base_url 格式"}), 400
    if parsed_url.scheme == "http" and parsed_url.hostname not in ("127.0.0.1", "localhost"):
        return jsonify({"error": "外部 API 端点仅允许 HTTPS"}), 400
    prev_cfg = saved.get(aid, {})
    prev_url = (prev_cfg.get("base_url") or PROVIDER_PRESETS[aid]["base_url"]).strip()
    if base_url != prev_url and not api_key:
        return jsonify({"error": "修改 base_url 时必须重新显式提供 API Key，禁止复用旧密钥防外泄"}), 400
    if not api_key and not prev_cfg.get("api_key"):
        return jsonify({"error": "请输入 API Key"}), 400
    cfg = {
        "api_key": api_key or prev_cfg["api_key"],
        "base_url": base_url,
        "model": model,
    }
    saved[aid] = cfg
    save_providers(saved)
    scan_ai_ecosystem()
    add_log("config", aid, f"已为 {AGENTS_BY_ID[aid]['zh_name']} 绑定实机 API 直连 ({model})，无需常驻桌面端")

    if body.get("test"):
        try:
            res = invoke_openai_compatible(aid, "用10个字以内的中文回复：API直连成功！", timeout=25, override_cfg=cfg)
            set_agent_runtime(aid, activity="speaking", bubble=res["text"][:48], last_output=res["text"], last_latency=res["latency"], live_verified=True, last_check=now_str())
            emit_beam(aid, "war_room", AGENTS_BY_ID[aid]["color"], f"API 直连 {res['latency']}s")
            return jsonify({"ok": True, "tested": True, "latency": res["latency"], "reply": res["text"]})
        except Exception as e:
            return jsonify({"ok": True, "tested": False, "test_error": str(e)})
    return jsonify({"ok": True})


@app.route("/api/privacy/preview", methods=["POST"])
def api_privacy_preview():
    body = request.get_json(force=True, silent=True) or {}
    prompt = body.get("prompt") or ""
    data_class = body.get("data_class")
    include_memory = bool(body.get("include_memory", False))
    confirmed_egress = bool(body.get("confirmed_egress", False))
    workspace_id = (body.get("workspace_id") or "").strip() or None
    skill_id = (body.get("skill_id") or "").strip() or None
    include_log = bool(body.get("include_log", False))
    assembled = assemble_full_prompt(
        prompt,
        "codex",
        include_memory=include_memory,
        workspace_id=workspace_id,
        skill_id=skill_id,
        include_log=include_log,
    )
    res = p0_core.validate_final_egress(
        assembled,
        data_class=data_class,
        confirmed_egress=confirmed_egress,
        base_prompt=prompt,
    )
    return jsonify(res)


@app.route("/api/privacy/strip_conflicts", methods=["POST"])
def api_privacy_strip_conflicts():
    body = request.get_json(force=True, silent=True) or {}
    prompt = body.get("prompt") or ""
    data_class = body.get("data_class") or "internal"
    confirmed_egress = bool(body.get("confirmed_egress", False))
    res = p0_core.strip_egress_conflicts(
        prompt,
        data_class=data_class,
        confirmed_egress=confirmed_egress,
    )
    return jsonify(res)


@app.route("/api/shared_board", methods=["GET"])
def api_shared_board():
    return jsonify(get_formatted_shared_office())


@app.route("/api/shared_file", methods=["GET"])
def api_shared_file():
    rel = (request.args.get("path") or "").strip().lstrip("/")
    allowed_roots = ("tasks/", "memory/", "results/", "logs/")
    if not rel or ".." in rel or not rel.startswith(allowed_roots):
        return jsonify({"error": "非法路径（仅允许只读访问 tasks/memory/results/logs）"}), 400
    root = AI_AGENT_SHARED_DIR.resolve()
    target = (root / rel).resolve()
    if not str(target).startswith(str(root)) or target.is_symlink() or not target.is_file():
        return jsonify({"error": "文件不存在或不可读"}), 404
    raw = target.read_text(encoding="utf-8", errors="ignore")
    scan = p0_core.scan_sensitive_content(raw)
    content = scan["redacted_preview"] + "\n\n（检测到敏感字段，已按 P0 隐私门禁隐藏原文）" if scan["blocked"] else raw
    return jsonify({"path": rel, "content": content})


@app.route("/api/decisions/<decision_id>/resolve", methods=["POST"])
def api_resolve_decision(decision_id):
    body = request.get_json(force=True, silent=True) or {}
    choice = (body.get("choice") or "").strip()
    note = (body.get("note") or "").strip()
    try:
        changed = DECISION_STORE.resolve(decision_id, choice, note=note)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    bump_state_version()
    add_log("decision", "antigravity", f"Yuu 拍板决策卡 {decision_id} → {choice}", note[:120])
    msg = "已设为稍后处理（不重复打扰）" if choice == "later" else f"已拍板选择 {choice}，双端已同步消卡！"
    return jsonify({"ok": True, "changed": changed, "message": msg, "shared_office": get_formatted_shared_office()})


@app.route("/api/memory", methods=["GET"])
def api_memory():
    return jsonify(
        {
            "dir": str(SHARED_MEMORY_DIR),
            "summary": load_shared_working_memory(max_chars=6000, include_memory=True),
            "default_egress": False,
        }
    )


@app.route("/api/workspaces", methods=["GET", "POST"])
def api_workspaces():
    if request.method == "GET":
        return jsonify(WORKSPACE_ENGINE.snapshot())
    body = request.get_json(force=True, silent=True) or {}
    name = (body.get("name") or "").strip()
    ws_id = (body.get("id") or "").strip() or None
    description = (body.get("description") or "").strip()
    default_agent = (body.get("default_agent") or "antigravity").strip()
    if default_agent not in AGENTS_BY_ID:
        default_agent = "antigravity"
    try:
        detail = WORKSPACE_ENGINE.create_workspace(
            name=name,
            workspace_id=ws_id,
            description=description,
            default_agent=default_agent,
        )
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    bump_state_version()
    add_log("config", "antigravity", f"新建隔离工作空间：{detail['workspace']['name']} ({detail['workspace']['id']})")
    return jsonify({"ok": True, **detail, "workspaces_state": WORKSPACE_ENGINE.snapshot()})


@app.route("/api/workspaces/<ws_id>", methods=["GET"])
def api_workspace_detail(ws_id):
    try:
        return jsonify(WORKSPACE_ENGINE.get_workspace_detail(ws_id))
    except (ValueError, FileNotFoundError) as e:
        return jsonify({"ok": False, "error": str(e)}), 404


@app.route("/api/workspaces/<ws_id>/skills", methods=["POST"])
def api_workspace_save_skill(ws_id):
    body = request.get_json(force=True, silent=True) or {}
    try:
        skill = WORKSPACE_ENGINE.save_skill(
            ws_id,
            title=body.get("title") or "",
            content=body.get("content") or "",
            skill_id=body.get("id") or None,
        )
    except (ValueError, FileNotFoundError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    bump_state_version()
    add_log("config", "antigravity", f"更新工作空间 `{ws_id}` 技能 SOP：{skill['title']} ({skill['id']})")
    return jsonify({"ok": True, "skill": skill, "workspaces_state": WORKSPACE_ENGINE.snapshot()})


@app.route("/api/workspaces/<ws_id>/skills/<skill_id>", methods=["DELETE"])
def api_workspace_delete_skill(ws_id, skill_id):
    try:
        deleted = WORKSPACE_ENGINE.delete_skill(ws_id, skill_id)
    except (ValueError, FileNotFoundError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    if not deleted:
        return jsonify({"ok": False, "error": "Skill 不存在"}), 404
    bump_state_version()
    return jsonify({"ok": True, "workspaces_state": WORKSPACE_ENGINE.snapshot()})


@app.route("/api/workspaces/<ws_id>/outputs/<filename>", methods=["GET"])
def api_workspace_output_file(ws_id, filename):
    try:
        return jsonify(WORKSPACE_ENGINE.read_output_file(ws_id, filename))
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except FileNotFoundError:
        return jsonify({"ok": False, "error": "输出文件不存在"}), 404


@app.route("/api/task_list", methods=["GET", "POST"])
def api_task_list():
    if request.method == "GET":
        ws_id = (request.args.get("workspace_id") or "").strip() or None
        try:
            items = WORKSPACE_ENGINE.list_queue(ws_id)
        except (ValueError, FileNotFoundError) as e:
            return jsonify({"ok": False, "error": str(e)}), 404
        return jsonify({"items": items, "workspaces_state": WORKSPACE_ENGINE.snapshot()})
    body = request.get_json(force=True, silent=True) or {}
    ws_id = (body.get("workspace_id") or "teaching").strip()
    participants = [p for p in (body.get("participants") or []) if p in AGENTS_BY_ID]
    mode = (body.get("mode") or ("single" if len(participants) <= 1 else "pipeline")).strip()
    try:
        item = WORKSPACE_ENGINE.enqueue_task(
            ws_id,
            body.get("prompt") or "",
            title=body.get("title") or "",
            skill_id=(body.get("skill_id") or "").strip() or None,
            mode=mode,
            participants=participants or None,
            data_class=body.get("data_class") or "internal",
            include_log=bool(body.get("include_log", True)),
        )
    except (ValueError, FileNotFoundError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    bump_state_version()
    add_log("queue", "antigravity", f"已加入 `{ws_id}` 任务队列 list #{item['seq']}：{item['title']}")
    return jsonify({"ok": True, "item": item, "workspaces_state": WORKSPACE_ENGINE.snapshot()})


@app.route("/api/task_list/<ws_id>/<item_id>", methods=["DELETE"])
def api_task_list_delete(ws_id, item_id):
    try:
        ok = WORKSPACE_ENGINE.delete_queue_item(ws_id, item_id)
    except (ValueError, FileNotFoundError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    if not ok:
        return jsonify({"ok": False, "error": "队列项不存在"}), 404
    bump_state_version()
    return jsonify({"ok": True, "workspaces_state": WORKSPACE_ENGINE.snapshot()})


@app.route("/api/task_list/dispatch", methods=["POST"])
def api_task_list_dispatch():
    """Main-agent dispatch-only runner: drains pending items from workspace list.json without rewriting plans."""
    body = request.get_json(force=True, silent=True) or {}
    ws_id = (body.get("workspace_id") or "teaching").strip()
    max_items = int(body.get("max_items") or 3)
    confirmed_egress = bool(body.get("confirmed_egress", False))
    try:
        claimed = WORKSPACE_ENGINE.claim_pending_items(ws_id, max_items=max_items)
    except (ValueError, FileNotFoundError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    if not claimed:
        return jsonify({"ok": True, "dispatched": [], "blocked": [], "message": "当前工作空间队列中没有待分发任务", "workspaces_state": WORKSPACE_ENGINE.snapshot()})

    dispatched = []
    blocked = []
    for item in claimed:
        parts = [p for p in (item.get("participants") or []) if p in AGENTS_BY_ID] or ["antigravity"]
        mode = item.get("mode") or ("single" if len(parts) == 1 else "pipeline")
        if mode != "single" and len(parts) < 2:
            mode = "single"
        assembled = assemble_full_prompt(
            item["prompt"],
            parts[0],
            include_memory=False,
            workspace_id=ws_id,
            skill_id=item.get("skill_id"),
            include_log=bool(item.get("include_log", True)),
        )
        egress = p0_core.validate_final_egress(
            assembled,
            data_class=item.get("data_class"),
            confirmed_egress=confirmed_egress,
            base_prompt=item["prompt"],
        )
        if not egress["allowed"]:
            err = "；".join(egress.get("reasons") or ["隐私门禁拦截"])
            WORKSPACE_ENGINE.update_queue_item(ws_id, item["id"], status="blocked", error=err)
            blocked.append({"id": item["id"], "seq": item["seq"], "title": item["title"], "error": err, "privacy": egress})
            add_log("privacy_block", "antigravity", f"队列分发拦截 `{ws_id}` #{item['seq']}", err)
            continue
        if mode == "single":
            mission = _start_single_mission(
                parts[0],
                item["prompt"],
                data_class=item.get("data_class"),
                include_memory=False,
                confirmed_egress=confirmed_egress,
                workspace_id=ws_id,
                skill_id=item.get("skill_id"),
                include_log=bool(item.get("include_log", True)),
                queue_item_id=item["id"],
            )
        else:
            mission = _start_collab_mission(
                item["prompt"],
                mode,
                parts,
                data_class=item.get("data_class"),
                include_memory=False,
                confirmed_egress=confirmed_egress,
                workspace_id=ws_id,
                skill_id=item.get("skill_id"),
                include_log=bool(item.get("include_log", True)),
                queue_item_id=item["id"],
            )
        WORKSPACE_ENGINE.update_queue_item(ws_id, item["id"], status="running", mission_id=mission["id"])
        dispatched.append({"id": item["id"], "seq": item["seq"], "title": item["title"], "mission_id": mission["id"]})

    bump_state_version()
    return jsonify({
        "ok": True,
        "dispatched": dispatched,
        "blocked": blocked,
        "message": f"主脑已分发 {len(dispatched)} 条队列任务" + (f"（{len(blocked)} 条被隐私门禁拦截）" if blocked else ""),
        "workspaces_state": WORKSPACE_ENGINE.snapshot(),
    })


@app.route("/api/workspace", methods=["GET"])
def api_workspace():
    files = []
    for p in sorted(WORKSPACE_DIR.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:25]:
        files.append(
            {
                "name": p.name,
                "size": p.stat().st_size,
                "mtime": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "path": str(p),
            }
        )
    return jsonify({"files": files, "dir": str(WORKSPACE_DIR)})


@app.route("/api/mobile_auth", methods=["POST"])
def api_mobile_auth():
    body = request.get_json(force=True, silent=True) or {}
    supplied = (body.get("token") or "").strip().upper()
    expected = get_lan_token()
    if not supplied or not hmac.compare_digest(supplied, expected):
        return jsonify({"ok": False, "error": "安全口令不正确，请核对 Mac 端「手机直连」口令"}), 401
    resp = make_response(jsonify({"ok": True}))
    resp.set_cookie(
        LAN_COOKIE_NAME,
        expected,
        httponly=True,
        samesite="Strict",
        max_age=30 * 24 * 3600,
        path="/",
    )
    return resp


@app.route("/api/mobile_info", methods=["GET"])
def api_mobile_info():
    lan_ip = get_lan_ip()
    token = get_lan_token()
    lan_enabled = os.environ.get("AI_OFFICE_BIND_LAN", "1") != "0"
    mobile_url = f"http://{lan_ip}:8765/?token={token}" if lan_ip else ""
    return jsonify(
        {
            "lan_ip": lan_ip,
            "port": 8765,
            "token": token,
            "mobile_url": mobile_url,
            "local_url": "http://127.0.0.1:8765",
            "lan_enabled": bool(lan_enabled and lan_ip),
        }
    )


@app.route("/api/office/sleep", methods=["POST"])
def api_office_sleep():
    add_log("system", "antigravity", "收到休眠指令，正在优雅关闭本地办公室服务释放资源（0 Token / 0 占用）")

    def _shutdown_soon():
        time.sleep(0.5)
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except Exception:
            os._exit(0)

    threading.Thread(target=_shutdown_soon, daemon=True).start()
    return jsonify({"ok": True, "message": "办公室已进入零耗电休眠，下次双击「启动3D办公室.command」即可按需唤起"})


@app.route("/api/workspace/<filename>", methods=["GET"])
def api_workspace_file(filename):
    safe_name = os.path.basename(filename)
    p = WORKSPACE_DIR / safe_name
    if not p.exists():
        return jsonify({"error": "file not found"}), 404
    return jsonify({"name": safe_name, "content": p.read_text(encoding="utf-8")})


if __name__ == "__main__":
    print("[AI 3D Office] Performing initial Mac AI scan...")
    initial = scan_ai_ecosystem()
    if MISSIONS_CACHE_FILE.exists():
        try:
            for _m in json.loads(MISSIONS_CACHE_FILE.read_text(encoding="utf-8")):
                if isinstance(_m, dict) and _m.get("id"):
                    MISSIONS[_m["id"]] = _m
        except Exception:
            pass
    sync_done_tasks_to_working_memory()
    threading.Thread(target=claude_outbox_watcher_loop, daemon=True).start()
    lan_enabled = os.environ.get("AI_OFFICE_BIND_LAN", "1") != "0"
    bind_host = "0.0.0.0" if lan_enabled else "127.0.0.1"
    lan_ip = get_lan_ip()
    _ = get_lan_token()
    add_log(
        "system",
        "antigravity",
        f"AI 像素办公室已启动：发现 {initial['summary']['total_installed']} 款 AI 应用，"
        f"{initial['summary']['running_count']} 款运行中，{initial['summary']['direct_callable_count']} 个工位支持实机直连",
    )
    print(f"[AI Office] Ready on http://127.0.0.1:8765" + (f" | LAN: http://{lan_ip}:8765 (token-protected)" if (lan_enabled and lan_ip) else ""))
    app.run(host=bind_host, port=8765, debug=False, threaded=True)
