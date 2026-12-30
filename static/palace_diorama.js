/* Six interactive seats on the original, uncropped 864 × 1152 stage. */
(function () {
  "use strict";

  const seats = {
    antigravity: {
      name: "Antigravity·Gemini", short: "Gemini", role: "建档统筹", engine: "Antigravity 主脑",
      intro: "坐镇王座，建立任务档案，统筹分工与交接。", color: "#78d9ff", rect: [34.5, 28.5, 31, 19.5],
      lines: ["至冬的雪，不催人。", "准。去办，回来复命。", "已归档。下一件。"],
    },
    codex: {
      name: "Codex", short: "Codex", role: "核心工程", engine: "Codex CLI",
      intro: "发条工坊工程师，擅长代码修复、教案精校与微测。", color: "#fcd34d", rect: [6, 58, 35.5, 23.5],
      lines: ["别碰我的齿轮。", "哼，图纸拿来。", "机关已校准。别乱改参数。"],
    },
    muse: {
      name: "Phoenix·Muse", short: "Muse", role: "飞书与向导", engine: "Meta Muse",
      intro: "旅途向导，负责飞书只读巡检、日程提醒与工作记忆。", color: "#ffd992", rect: [35.5, 48.5, 29, 20.5],
      lines: ["Muse 在！先捞哪件事？", "收到！这就去飞书探路啦！", "Yuu，快来看看新动态！"],
    },
    workbuddy: {
      name: "WorkBuddy·千问", short: "WorkBuddy", role: "教研与导学案", engine: "CodeBuddy · qwen4-max",
      intro: "中文教研指挥官，擅长起草教案、导学案与试题。", color: "#6ee7b7", rect: [11.5, 39.5, 27.5, 19.5],
      lines: ["柠檬备好了，谁先酸？", "军令收到，马上排兵。", "收工！来片柠檬吗？"],
    },
    doubao: {
      name: "豆包", short: "豆包", role: "创意与情报", engine: "豆包 2.2 Turbo",
      intro: "采集实时情报，构思课堂活动、海报与创意文案。", color: "#c4b5fd", rect: [61, 39.5, 27.5, 19.5],
      lines: ["茶已温好，桌面无尘。", "遵命，这就去准备。", "已办妥。回执与茶点都在这里。"],
    },
    claude: {
      name: "AGY·Claude", short: "Claude", role: "红蓝终审", engine: "Antigravity 双会话",
      intro: "独立审校官，从红蓝双方复核漏洞、隐私与交付质量。", color: "#d9bb78", rect: [57, 58.5, 35, 23.5],
      lines: ["棋局未定，落子须慎。", "且让我再推演一局。", "棋局已明，呈上审议。"],
    },
  };

  const active = new Set(["thinking", "typing", "active", "working", "calling", "running"]);
  function statusFor(agent, steps) {
    const activity = agent?.runtime?.activity;
    if (active.has(activity) || steps.includes("running")) return ["busy", "工作中"];
    if (activity === "queued" || steps.includes("queued")) return ["wait", "排队中"];
    if (steps.includes("waiting_handoff") || activity === "waiting_handoff") return ["wait", "待回传"];
    if (activity === "error") return ["wait", "异常"];
    if (agent?.status_tier === "needs_login") return ["wait", "待登录"];
    if (["online_direct", "online_desktop"].includes(agent?.status_tier)) return ["ready", "待命"];
    return ["idle", "待机"];
  }

  class PalaceDiorama {
    constructor(root, onPick) {
      this.root = root;
      this.photo = root.querySelector("img");
      this.canvas = root.querySelector("canvas");
      this.bubble = root.querySelector("output");
      this.reduced = matchMedia("(prefers-reduced-motion: reduce)");
      this.buttons = {};
      this.visible = true;
      for (const [id, seat] of Object.entries(seats)) {
        const [left, top, width, height] = seat.rect;
        const el = document.createElement("button");
        el.className = "seat";
        el.dataset.agent = id;
        el.style.cssText = `left:${left}%;top:${top}%;width:${width}%;height:${height}%;--seat:${seat.color}`;
        el.innerHTML = `<span class="nameplate"><i></i>${seat.short}<span class="seat-state"></span></span>`;
        el.onclick = () => { onPick(id); this.say(id, 0); };
        this.buttons[id] = el;
        root.append(el);
      }
      root.addEventListener("click", e => {
        if (!e.target.closest(".seat")) { this.dismiss(); onPick("auto"); }
      });
      this.photo.onerror = () => root.classList.add("text-stage");
      this.photo.onload = () => root.classList.remove("text-stage");
      document.addEventListener("visibilitychange", () => this.updateMotion());
      this.reduced.addEventListener("change", () => this.updateMotion());
      new IntersectionObserver(([entry]) => {
        this.visible = entry.isIntersecting;
        this.updateMotion();
      }).observe(root);
      this.offline();
    }

    setOptions(powerSave, quiet) {
      this.powerSave = powerSave;
      this.quiet = quiet;
      if (powerSave) this.photo.removeAttribute("src");
      else if (!this.photo.hasAttribute("src")) this.photo.src = "/static/snezhnaya_diorama_opt.jpg";
      if (quiet) this.dismiss();
      this.updateMotion();
    }

    updateMotion() {
      this.paused = document.hidden || this.root.inert || !this.visible || this.powerSave || this.reduced.matches || !this.online;
      this.root.classList.toggle("paused", this.paused);
      if (this.paused) { this.stopSnow(); this.dismiss(); }
    }

    select(id) {
      for (const [key, button] of Object.entries(this.buttons)) {
        button.setAttribute("aria-pressed", String(key === id));
      }
    }

    label(id, status, text) {
      const el = this.buttons[id];
      if (el.dataset.label === text) return;
      el.dataset.state = status;
      el.dataset.label = text;
      el.querySelector(".seat-state").textContent = ` · ${text}`;
      el.setAttribute("aria-label", `${seats[id].name} · ${text}，${seats[id].role}`);
    }

    offline() {
      this.online = false;
      for (const id of Object.keys(seats)) this.label(id, "idle", "待连接");
      this.updateMotion();
    }

    sync(agents, missions) {
      const previous = this.online ? this.history : null;
      this.online = true;
      this.updateMotion();
      const steps = missions.flatMap(m => m.steps || []);
      const summary = {};
      let started;
      for (const id of Object.keys(seats)) {
        const agent = agents.find(a => a.id === id);
        const [status, text] = statusFor(agent, steps.filter(s => s.agent_id === id).map(s => s.status));
        if (previous && status === "busy" && this.buttons[id].dataset.state !== status) started = id;
        this.label(id, status, text);
        summary[text] = (summary[text] || 0) + 1;
      }
      // The first snapshot (including after reconnect) is history, never a celebration.
      this.history = new Map(missions.map(m => [m.id, m.status]));
      const finished = previous && missions.find(m =>
        m.status === "completed" && previous.get(m.id) !== "completed" &&
        m.steps?.some(s => s.status === "done" && s.agent_id !== "antigravity")
      );
      if (finished) {
        const author = [...finished.steps].reverse().find(s => s.status === "done" && s.agent_id !== "antigravity");
        this.say(author.agent_id, 2);
        this.snow();
      } else if (started) this.say(started, 1);
      return summary;
    }

    dismiss() {
      clearTimeout(this.speechTimer);
      this.bubble.hidden = true;
    }

    say(id, line) {
      if (!seats[id] || this.quiet || this.powerSave || !this.visible || document.hidden || this.root.inert || this.root.classList.contains("text-stage")) return;
      this.dismiss();
      this.bubble.style.setProperty("--seat", seats[id].color);
      this.bubble.textContent = `${seats[id].short}  ·  ${seats[id].lines[line]}`;
      this.bubble.hidden = false;
      this.speechTimer = setTimeout(() => this.dismiss(), 2300);
    }

    stopSnow() {
      clearTimeout(this.snowTimer);
      if (!this.canvas.hidden) {
        this.canvas.hidden = true;
        this.canvas.width = this.canvas.height = 0;
      }
    }

    snow() {
      if (this.paused || this.root.classList.contains("text-stage")) return;
      this.stopSnow();
      const canvas = this.canvas;
      const w = canvas.width = this.root.clientWidth, h = canvas.height = this.root.clientHeight;
      const g = canvas.getContext("2d");
      if (!g || !w || !h) return;
      canvas.hidden = false;
      const flakes = Array.from({length: w < 400 ? 10 : 24}, () => ({
        x: Math.random() * w, y: Math.random() * h, r: 0.7 + Math.random() * 1.6,
      }));
      const start = performance.now();
      const paint = () => {
        const t = (performance.now() - start) / 3000;
        if (t >= 1 || this.paused) return this.stopSnow();
        g.clearRect(0, 0, w, h);
        g.fillStyle = `rgba(229,249,255,${Math.sin(t * Math.PI)})`;
        for (const p of flakes) {
          g.beginPath();
          g.arc(p.x + 12 * Math.sin(p.y + 6 * t), (p.y + t * h * p.r * 0.27) % h, p.r, 0, Math.PI * 2);
          g.fill();
        }
        this.snowTimer = setTimeout(paint, Math.min(84, (1 - t) * 3000));
      };
      paint();
    }
  }

  PalaceDiorama.seats = seats;
  window.PalaceDiorama = PalaceDiorama;
})();
