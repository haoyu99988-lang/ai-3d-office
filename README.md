# My Snezhnaya Palace · AI 3D 协同办公室

一个运行在 macOS 本机的**可视化多 AI 协同指挥中心**——用至冬宫 3D 盲盒微缩场景承载 6 席真实 AI 成员，支持免开桌面端 CLI/API 直连、单席/并行/接力/红蓝双审调度、本地出境隐私门禁、同 Wi-Fi 手机扫码直连与按需唤起/零耗电休眠。

<p align="center">
  <img src="static/snezhnaya_diorama_opt.jpg" alt="My Snezhnaya Palace 3D AI Office" width="420" />
</p>

## 核心特性

- **六席微缩 3D 互动工位**：点击大殿内任意成员即可直接派单、查看实机状态与台词气泡；支持「安静模式」与「极简省电模式」。
- **多 AI 协同引擎（保留原名与专长分工）**：
  | 席位 | 角色定位 | 连接方式 |
  | --- | --- | --- |
  | **Antigravity · Gemini** | 总控调度 & 自动分派中枢 | 主会话 / 本机建档 |
  | **Codex** | 核心工程、代码排障 & 深度精校 | OpenAI Codex CLI 无头直连 |
  | **Phoenix · Muse** | 共享看板、工作记忆 & 定时哨兵 | Meta Muse CLI / 共享目录桥接 |
  | **WorkBuddy · 千问** | 中文教研、导学案与办公流 | 腾讯 CodeBuddy CLI 直连 |
  | **豆包** | 创意策划、活动脑暴 & 实时情报 | 字节豆包 CLI 无头直连 |
  | **AGY · Claude** | 红蓝漏洞审计 & 质量终审 | 双会话 / Claude Code CLI |
- **一键派单与流转模式**：支持**自动分派**、**单席直派**、**五席并行头脑风暴**、**自定义接力流水线**及**红蓝双审**。
- **晓舟模式隔离工作空间（`workspaces/` + `skills/` + `list` + `log.md`）**：
  - 按业务线目录隔离（预置「教学与教研」「开发与排障」「文案与情报」3 个空间，支持界面一键新建），各自拥有独立 `AGENTS.md`、`skills/*.md`、`list.json`、`outputs/` 与 `log.md`；
  - 空间级写入锁防止并发任务改写同一文件撞车；
  - 结构化任务队列 `list` 支持连续攒入多条任务，由主中枢「只分发、不乱改规划」一键批跑，执行完毕即释放会话上下文并自动沉淀 3 行脱敏摘要到该空间 `log.md`（下一棒仅按需读取最近 3–5 条，既共脑又省 Token）。
- **本地隐私出境门禁（`p0_core.py` & `handoff_validator.py`）**：
  - 数据分级强制管控（`public` / `internal` / `sensitive`），阻断密钥、证件/手机号、聊天原文外泄；
  - 发送前支持「隐私预检」与「一键剔除冲突段落」；
  - 支持通过环境变量 `AI_OFFICE_DLP_KEYWORDS` 或本机 `~/.ai_3d_office_dlp_keywords.txt` 追加自定义内部业务敏感词。
- **同 Wi-Fi 手机扫码直连（免公网暴露）**：
  - 仅检测真实 RFC1918 局域网地址（自动过滤代理 TUN 假 IP 如 `198.18.0.0/15`）；
  - 本机自动生成 12 位高熵口令并写入 `~/.ai_3d_office_lan_token`（`0600`），扫码后换取 `HttpOnly; SameSite=Strict` 会话 Cookie。
- **按需唤起 & 零空闲消耗**：空闲时不触发任何 LLM 请求（0 Token 消耗），双击 `休眠关闭办公室.command` 一键释放本机端口与内存。

## 快速开始

### 环境要求
- macOS（支持 Apple Silicon / Intel）
- Python 3.10+
- 按需安装对应的本地 AI CLI（`codex`、`codebuddy`、`doubao`、`claude`、`muse`），或直接在网页「直连中心」绑定兼容 OpenAI 接口的 API。

### 安装与启动

```bash
git clone https://github.com/haoyu99988-lang/ai-3d-office.git
cd ai-3d-office
pip3 install -r requirements.txt
python3 server.py
```

启动后访问 `http://127.0.0.1:8765/`，或在 Finder 中直接双击：
- `启动3D办公室.command` — 按需唤起并打开浏览器
- `休眠关闭办公室.command` — 关闭本机服务进入休眠

点击右上角 **「手机直连」** 即可在同一 Wi-Fi 下用手机扫码打开完整移动端界面。

## 运行测试

项目内置 73 项单元测试，覆盖隐私出境门禁、二次拼接漂移拦截、跨端交接协议校验、工作空间/技能/队列/`log.md` 并发与安全机制、工作记忆脱敏同步与局域网安全鉴权：

```bash
python3 -m unittest discover -s tests -v
```

## 目录结构

```text
ai-3d-office/
├── server.py                  # Flask 本机协同服务端（发现、调用、安全鉴权、API）
├── workspace_engine.py        # 晓舟模式工作空间引擎（隔离目录、Skills、list 队列、log.md、并发锁）
├── p0_core.py                 # 隐私出境门禁、冲突剥离、并发队列与决策存储
├── handoff_validator.py       # 共享看板与跨 AI 交接单严格校验器
├── watch_shared_wakeup.py     # 零 Token 共享文件夹事件唤醒监听器
├── workspaces/                # 预置隔离工作空间（teaching / engineering / creative + skills/*.md）
├── static/
│   ├── index.html             # 桌面 + 移动端自适应单页应用
│   ├── style.css              # 至冬宫深邃极光主题样式
│   ├── palace_diorama.js      # 3D 盲盒微缩场景交互与雪花动效引擎
│   ├── app.js                 # 派单、隐私预检、离线二维码与看板前端逻辑
│   ├── snezhnaya_diorama_opt.jpg
│   └── avatars/               # 六席角色头像
├── tests/                     # 66 项自动化单元测试
└── *.command                  # macOS 一键启动 / 休眠 / CLI 登录辅助脚本
```

## 声明

- 本项目代码采用 [MIT License](LICENSE) 开源。
- 场景视觉与角色造型灵感致敬《原神》至冬宫风格，素材为 AI 生成的个人非商用同人展示，请勿用于任何商业用途。
- 所有本地凭证、API Key 与局域网访问口令均保存在用户主目录隐藏文件（`~/.ai_3d_office_*`），不会被提交至代码仓库。
