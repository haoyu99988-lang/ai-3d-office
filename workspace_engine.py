"""Xiaozhou-style file-backed Multi-Agent Workspace Engine.

Provides isolated business workspaces (`workspaces/<id>/`), reusable SOP skills
(`skills/*.md`), a structured task queue (`list.json`), persistent cross-run
memory (`log.md`), per-workspace collision locks, and mandatory P0 privacy checks.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import p0_core

_TZ = timezone(timedelta(hours=8))
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
MAX_SKILL_BYTES = 16 * 1024
MAX_LOG_READ_BYTES = 256 * 1024
MAX_QUEUE_ITEMS = 50


def _now_str() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M")


def _now_ts() -> str:
    return datetime.now(_TZ).strftime("%Y%m%d_%H%M%S")


def slugify(raw: str, fallback_prefix: str = "ws") -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower()).strip("-_")
    if cleaned and _SLUG_RE.fullmatch(cleaned):
        return cleaned
    return f"{fallback_prefix}-{uuid.uuid4().hex[:6]}"


DEFAULT_WORKSPACES: tuple[dict[str, Any], ...] = (
    {
        "id": "teaching",
        "name": "教学与教研空间",
        "description": "服务每日教案精制、导学案、错题梯度微测与课后三分钟教学反思。",
        "default_agent": "workbuddy",
        "skills": {
            "lesson-plan-4page": {
                "title": "4 页精品教案与教学反思",
                "content": (
                    "# 4 页精品教案与教学反思 SOP（Muse 精修版）\n\n"
                    "- **目标**：把一节课压缩成可直接上台的 ≤4 页精品教案。\n"
                    "- **输入**：课题、学段、课时、教材页码、学情与上一课遗留问题；缺项先标注待确认，严禁臆造。\n"
                    "- **必含结构**：\n"
                    "  1. 教学目标与重难点各 ≤3 条；\n"
                    "  2. 导入—探究—练习—小结的时间轴与教师话术要点；\n"
                    "  3. 分层任务与板书/课件页码对应；\n"
                    "  4. 当堂检测 3 题及答案（单独成段）；\n"
                    "  5. 作业设计与下节衔接。\n"
                    "- **禁区与验收**：不写个人隐私与未脱敏成绩，不堆理论套话，不超页；核对目标可测、活动可执行、时间合计等于课时、检测覆盖重难点，过隐私门禁后存 `outputs/`。\n"
                ),
            },
            "mistake-micro-quiz": {
                "title": "错题梯度微测与讲评",
                "content": (
                    "# 错题梯度微测与讲评 SOP（Muse 精修版）\n\n"
                    "- **目标**：把错题变成 10 分钟可完成的梯度微测并讲透错因。\n"
                    "- **输入**：脱敏错题原题、正确解法、错误类型与涉及知识点；禁止带真实姓名或班级排名。\n"
                    "- **必含结构**：\n"
                    "  1. 先归类错因（概念、审题、计算、表达）；\n"
                    "  2. 按「同型巩固—变式迁移—综合挑战」各 1–2 题递进，附答案与评分点（单独成段）；\n"
                    "  3. 给 3 分钟讲评脚本：暴露误区、示范正解、学生复述。\n"
                    "- **禁区与验收**：不直接公布答案代替思考，不超纲加码，不以错题羞辱学生；核对梯度可辨、每题对应一个错因、总时长可控、答案无误。\n"
                ),
            },
            "after-class-reflection": {
                "title": "课后三分钟教学反思",
                "content": (
                    "# 课后三分钟教学反思 SOP（Muse 精修版）\n\n"
                    "- **目标**：课后 3 分钟沉淀可复用的教学改进，不写流水账。\n"
                    "- **输入**：本课目标达成证据、当堂检测结果的脱敏汇总、一个最意外瞬间。\n"
                    "- **必含三行展开**：\n"
                    "  1. **达成**：哪项目标达成/未达成，证据是什么；\n"
                    "  2. **归因**：只选一个主因，区分教法、学情与时间因素；\n"
                    "  3. **改法**：下节课一个可验证动作，写明何时做、做到什么算成功。\n"
                    "- **禁区与验收**：不记个人隐私，不空泛自责，不一次列五项改进；3 分钟内可读完、改法能回填下一份教案，过门禁后写入 `log.md`。\n"
                ),
            },
        },
    },
    {
        "id": "engineering",
        "name": "开发与排障空间",
        "description": "面向代码修复、功能演进、自动化单元测试与红蓝安全审计。",
        "default_agent": "codex",
        "skills": {
            "bugfix-and-tests": {
                "title": "代码排障与单元测试验收",
                "content": (
                    "# 代码排障与单元测试验收 SOP\n\n"
                    "- **目标**：先定位根因，再给出最小侵入修复方案与可验证的回归测试。\n"
                    "- **必含步骤**：\n"
                    "  1. 复现路径与根因定位（指出精确文件与函数）；\n"
                    "  2. 最小化修改方案（说明边界条件与兼容性影响）；\n"
                    "  3. 明确验证命令与断言用例，确保无回归。\n"
                    "- **硬性边界**：禁止硬编码真实密钥、本机绝对用户名路径或绕过安全校验。\n"
                ),
            },
            "red-blue-audit": {
                "title": "红蓝漏洞与隐私审计",
                "content": (
                    "# 红蓝漏洞与隐私审计 SOP\n\n"
                    "- **目标**：以独立审校视角审视方案、代码或文档中的安全漏洞、隐私泄露与逻辑盲区。\n"
                    "- **必含输出**：\n"
                    "  1. **红方攻防发现**：按高/中/低危列出具体风险与证据；\n"
                    "  2. **隐私出境核查**：检查是否混入凭据、联系方式、聊天记录或未脱敏内部数字；\n"
                    "  3. **蓝方收敛建议**：给出可直接落地的修复清单。\n"
                ),
            },
        },
    },
    {
        "id": "creative",
        "name": "文案与情报空间",
        "description": "面向教学随笔/经验帖润色、活动脑暴、标题打磨与公开资料整理。",
        "default_agent": "doubao",
        "skills": {
            "shiquaner-polish": {
                "title": "师圈儿经验帖去套话润色",
                "content": (
                    "# 师圈儿经验帖去套话润色 SOP（Muse 精修版）\n\n"
                    "- **目标**：把经验帖改成有现场感、可借鉴的手机短文。\n"
                    "- **输入**：原稿、目标读者、想保留的一个真实细节；先脱敏人名、校名与内部数字。\n"
                    "- **必含结构**：开头一句具体场景或冲突，中段按「做法—证据—踩坑」推进，结尾给一句可复制建议；删口号、排比套话与空泛形容词，保留作者口吻与脱敏量级。\n"
                    "- **禁区与验收**：不虚构案例与成效，不夸大，不泄露内部信息；朗读无套话、每段有具体信息、标题不标题党，过隐私门禁后交付并标注改动要点。\n"
                ),
            },
            "activity-copywriting": {
                "title": "课堂活动创意与文案",
                "content": (
                    "# 课堂活动创意与文案 SOP（Muse 精修版）\n\n"
                    "- **目标**：产出能直接落地的课堂活动创意与配套文案。\n"
                    "- **输入**：课题、学段、时长、人数区间、可用材料与安全限制。\n"
                    "- **必含结构**：给 2 个方案，每案含一句话玩法、3 步流程、分组与计时、教师开场白和收束语、所需材料与备选降级玩法；文案分标题、规则卡、表扬语三件套，短句优先。\n"
                    "- **禁区与验收**：不设计高风险或高成本活动，不点名羞辱，不用与学段不符的梗；时长可控、规则一分钟讲清、全员可参与、材料易得，过门禁后存 `outputs/`。\n"
                ),
            },
        },
    },
)


def _render_agents_md(meta: dict[str, Any], skills: list[dict[str, Any]] | None = None) -> str:
    skill_rows = []
    for sk in skills or []:
        sid = sk.get("id") or ""
        title = (sk.get("title") or sid).replace("|", "/")
        skill_rows.append(f"| `{sid}` | {title} | `skills/{sid}.md` | 派单栏挂载或队列指定 `skill_id: \"{sid}\"` |")
    if not skill_rows:
        skill_rows.append("| _（暂无）_ | 请先跑通真实任务样本，再固化为 Skill | `skills/*.md` | 界面「空间 / SOP」一键新增 |")
    table = "\n".join(
        [
            "| Skill ID（kebab-case） | 用途与标题 | 文件路径 | 调用约定 |",
            "| --- | --- | --- | --- |",
            *skill_rows,
        ]
    )
    return (
        f"# AGENTS.md · {meta['name']} (`{meta['id']}`)\n\n"
        "本工作空间遵循文件驱动的多智能体协同契约（隔离目录 + Skill 六步 SOP + 任务队列 `list` + 跨轮 `log.md`）：\n\n"
        f"1. **空间职责**：{meta.get('description') or '独立业务工作空间'}\n"
        f"2. **默认优先席位**：`{meta.get('default_agent') or 'antigravity'}`（主中枢只负责按队列分发，执行与审查分离，不自审自批）。\n"
        "3. **Skill 六步约定**：先跑通具体任务 → 再打包固化成 `skills/*.md` → 小写短横线（`kebab-case`）语义命名 → 使用反馈迭代 → 纳入 Git 版本控制 → 本文件自动同步入口清单。\n"
        "4. **任务队列 (`list.json`)**：按序存入多条原子任务，由主中枢统一分发，干完即释放会话上下文。\n"
        "5. **独立产出 (`outputs/`)**：所有任务报告落盘到本空间 `outputs/`，跨空间隔离防撞车。\n"
        "6. **持久记忆 (`log.md`)**：每次完成后自动追加 3 行脱敏摘要（完成/结论/风险，单行 ≤60 字）；下一棒仅按需读取最近 4 条。\n"
        "7. **隐私红线**：所有 Skill 注入、队列任务与 `log.md` 读写均须通过 `p0_core` 二次出境隐私门禁，严禁泄露凭据、个人信息或未脱敏敏感数据。\n\n"
        "## 本空间 Skill 清单（自动同步）\n\n"
        f"{table}\n"
    )


def _extract_skill_title(content: str, fallback: str) -> str:
    for line in (content or "").splitlines():
        s = line.strip()
        if s.startswith("#"):
            title = s.lstrip("#").strip()
            if title:
                return title[:80]
    return fallback


class WorkspaceEngine:
    """Thread-safe file-backed manager for workspaces, skills, task queues, and log.md."""

    def __init__(self, root_dir: Path | str):
        self.root = Path(root_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks_guard = threading.Lock()
        self._ws_locks: dict[str, threading.RLock] = {}
        self.ensure_defaults()

    def _lock_for(self, workspace_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._ws_locks.get(workspace_id)
            if lock is None:
                lock = threading.RLock()
                self._ws_locks[workspace_id] = lock
            return lock

    def _ws_dir(self, workspace_id: str, must_exist: bool = True) -> Path:
        if not workspace_id or not _SLUG_RE.fullmatch(workspace_id):
            raise ValueError("非法工作空间 ID（仅允许小写字母、数字、短横线、下划线）")
        ws_dir = (self.root / workspace_id).resolve()
        if ws_dir.parent != self.root or ws_dir.is_symlink():
            raise ValueError("非法工作空间路径")
        if must_exist and not ws_dir.is_dir():
            raise FileNotFoundError(f"工作空间不存在: {workspace_id}")
        return ws_dir

    def _atomic_write_text(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def _read_meta(self, ws_dir: Path) -> dict[str, Any]:
        meta_file = ws_dir / "workspace.json"
        if meta_file.is_file() and not meta_file.is_symlink():
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("id", ws_dir.name)
                    data.setdefault("name", ws_dir.name)
                    data.setdefault("description", "")
                    data.setdefault("default_agent", "antigravity")
                    return data
            except Exception:
                pass
        return {
            "id": ws_dir.name,
            "name": ws_dir.name,
            "description": "",
            "default_agent": "antigravity",
            "created_at": _now_str(),
        }

    def ensure_defaults(self) -> None:
        for spec in DEFAULT_WORKSPACES:
            ws_id = spec["id"]
            with self._lock_for(ws_id):
                ws_dir = self._ws_dir(ws_id, must_exist=False)
                ws_dir.mkdir(parents=True, exist_ok=True)
                (ws_dir / "skills").mkdir(exist_ok=True)
                (ws_dir / "outputs").mkdir(exist_ok=True)
                meta_file = ws_dir / "workspace.json"
                if not meta_file.exists():
                    meta = {
                        "id": ws_id,
                        "name": spec["name"],
                        "description": spec["description"],
                        "default_agent": spec["default_agent"],
                        "created_at": _now_str(),
                    }
                    self._atomic_write_text(meta_file, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
                else:
                    meta = self._read_meta(ws_dir)
                for sid, sdata in spec["skills"].items():
                    sfile = ws_dir / "skills" / f"{sid}.md"
                    if not sfile.exists():
                        self._atomic_write_text(sfile, sdata["content"])
                agents_file = ws_dir / "AGENTS.md"
                current_skills = self._list_skills_unlocked(ws_dir, include_content=False)
                if not agents_file.exists() or "## 本空间 Skill 清单" not in agents_file.read_text(encoding="utf-8", errors="ignore"):
                    self._atomic_write_text(agents_file, _render_agents_md(meta, current_skills))
                list_file = ws_dir / "list.json"
                if not list_file.exists():
                    self._atomic_write_text(list_file, json.dumps({"next_seq": 1, "items": []}, ensure_ascii=False, indent=2) + "\n")
                log_file = ws_dir / "log.md"
                if not log_file.exists():
                    self._atomic_write_text(
                        log_file,
                        f"# {meta['name']} · 跨轮执行日志 (log.md)\n\n"
                        "> 每次任务完成后自动追加 3 行已脱敏摘要；下一棒仅按需读取最近条目，防失忆且省 Token。\n",
                    )

    def create_workspace(self, name: str, workspace_id: str | None = None, description: str = "", default_agent: str = "antigravity") -> dict[str, Any]:
        clean_name = (name or "").strip()[:48]
        if not clean_name:
            raise ValueError("请填写工作空间名称")
        ws_id = (workspace_id or "").strip().lower() or slugify(clean_name, "ws")
        if not _SLUG_RE.fullmatch(ws_id):
            raise ValueError("工作空间 ID 仅支持小写字母、数字、短横线和下划线")
        with self._lock_for(ws_id):
            ws_dir = self._ws_dir(ws_id, must_exist=False)
            if ws_dir.exists():
                raise ValueError(f"工作空间 `{ws_id}` 已存在")
            ws_dir.mkdir(parents=True, exist_ok=False)
            (ws_dir / "skills").mkdir()
            (ws_dir / "outputs").mkdir()
            meta = {
                "id": ws_id,
                "name": clean_name,
                "description": (description or "").strip()[:200],
                "default_agent": default_agent or "antigravity",
                "created_at": _now_str(),
            }
            self._atomic_write_text(ws_dir / "workspace.json", json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
            self._atomic_write_text(ws_dir / "AGENTS.md", _render_agents_md(meta, []))
            self._atomic_write_text(ws_dir / "list.json", json.dumps({"next_seq": 1, "items": []}, ensure_ascii=False, indent=2) + "\n")
            self._atomic_write_text(
                ws_dir / "log.md",
                f"# {meta['name']} · 跨轮执行日志 (log.md)\n\n"
                "> 每次任务完成后自动追加 3 行已脱敏摘要；下一棒仅按需读取最近条目，防失忆且省 Token。\n",
            )
            return self.get_workspace_detail(ws_id)

    def _list_skills_unlocked(self, ws_dir: Path, include_content: bool = False) -> list[dict[str, Any]]:
        skills_dir = ws_dir / "skills"
        if not skills_dir.is_dir():
            return []
        result = []
        for p in sorted(skills_dir.glob("*.md")):
            if p.is_symlink() or not p.is_file():
                continue
            sid = p.stem
            if not _SLUG_RE.fullmatch(sid):
                continue
            raw = p.read_text(encoding="utf-8", errors="ignore")[:MAX_SKILL_BYTES]
            item: dict[str, Any] = {
                "id": sid,
                "title": _extract_skill_title(raw, sid),
                "chars": len(raw),
            }
            if include_content:
                item["content"] = raw
            result.append(item)
        return result

    def save_skill(self, workspace_id: str, title: str, content: str, skill_id: str | None = None) -> dict[str, Any]:
        ws_dir = self._ws_dir(workspace_id)
        body = (content or "").strip()
        if not body:
            raise ValueError("Skill SOP 正文不能为空")
        if len(body.encode("utf-8")) > MAX_SKILL_BYTES:
            raise ValueError("单个 Skill 文件不得超过 16KB")
        # Privacy check: never save raw credentials or personal info into reusable SOP skills
        scan = p0_core.scan_sensitive_content(body)
        if scan["blocked"]:
            raise ValueError("Skill 内容触发隐私红线，禁止保存：" + "；".join(scan["reasons"]))
        clean_title = (title or "").strip()[:80]
        if clean_title and not body.startswith("#"):
            body = f"# {clean_title}\n\n{body}\n"
        elif not body.endswith("\n"):
            body += "\n"
        sid = (skill_id or "").strip().lower() or slugify(clean_title, "skill")
        if not _SLUG_RE.fullmatch(sid):
            raise ValueError("Skill ID 仅支持小写字母、数字、短横线和下划线")
        with self._lock_for(workspace_id):
            sfile = (ws_dir / "skills" / f"{sid}.md").resolve()
            if sfile.parent != (ws_dir / "skills").resolve() or sfile.is_symlink():
                raise ValueError("非法 Skill 路径")
            self._atomic_write_text(sfile, body)
            self._sync_agents_md_unlocked(ws_dir)
            return {"id": sid, "title": _extract_skill_title(body, clean_title or sid), "content": body, "chars": len(body)}

    def _sync_agents_md_unlocked(self, ws_dir: Path) -> None:
        meta = self._read_meta(ws_dir)
        skills = self._list_skills_unlocked(ws_dir, include_content=False)
        self._atomic_write_text(ws_dir / "AGENTS.md", _render_agents_md(meta, skills))

    def delete_skill(self, workspace_id: str, skill_id: str) -> bool:
        ws_dir = self._ws_dir(workspace_id)
        if not _SLUG_RE.fullmatch(skill_id or ""):
            raise ValueError("非法 Skill ID")
        with self._lock_for(workspace_id):
            sfile = (ws_dir / "skills" / f"{skill_id}.md").resolve()
            if sfile.parent != (ws_dir / "skills").resolve() or sfile.is_symlink() or not sfile.is_file():
                return False
            sfile.unlink()
            self._sync_agents_md_unlocked(ws_dir)
            return True

    def read_skill(self, workspace_id: str, skill_id: str) -> dict[str, Any] | None:
        ws_dir = self._ws_dir(workspace_id)
        if not skill_id or not _SLUG_RE.fullmatch(skill_id):
            return None
        with self._lock_for(workspace_id):
            sfile = (ws_dir / "skills" / f"{skill_id}.md").resolve()
            if sfile.parent != (ws_dir / "skills").resolve() or sfile.is_symlink() or not sfile.is_file():
                return None
            raw = sfile.read_text(encoding="utf-8", errors="ignore")[:MAX_SKILL_BYTES]
            return {"id": skill_id, "title": _extract_skill_title(raw, skill_id), "content": raw}

    def _read_log_entries_unlocked(self, ws_dir: Path, limit: int = 8) -> list[str]:
        log_file = ws_dir / "log.md"
        if not log_file.is_file() or log_file.is_symlink():
            return []
        raw = log_file.read_text(encoding="utf-8", errors="ignore")
        if len(raw.encode("utf-8")) > MAX_LOG_READ_BYTES:
            raw = raw[-MAX_LOG_READ_BYTES:]
        chunks = re.split(r"(?m)^(?=### \[)", raw)
        entries = [c.strip() for c in chunks if c.strip().startswith("### [")]
        return entries[-limit:] if limit > 0 else entries

    def read_safe_log_entries(self, workspace_id: str, limit: int = 4) -> list[str]:
        """Return only the most recent privacy-safe log.md entries (never leaks secrets or unconfirmed metrics)."""
        ws_dir = self._ws_dir(workspace_id)
        with self._lock_for(workspace_id):
            raw_entries = self._read_log_entries_unlocked(ws_dir, limit=max(limit * 3, 12))
        safe = []
        for entry in raw_entries:
            scan = p0_core.scan_sensitive_content(entry)
            if scan["blocked"] or scan["requires_yuu_confirm"]:
                continue
            safe.append(entry)
        return safe[-limit:] if limit > 0 else safe

    def append_log_entry(
        self,
        workspace_id: str,
        mission_id: str,
        status: str,
        participants: list[str],
        skill_id: str | None = None,
        output_file: str | None = None,
        summary: str = "",
        risk: str = "",
    ) -> bool:
        """Append a compact 3-line sanitized summary (<=60 chars/line, Phoenix template) to log.md under lock."""
        ws_dir = self._ws_dir(workspace_id)
        clean_summary = re.sub(r"\s+", " ", (summary or "").strip())[:60]
        if not clean_summary:
            clean_summary = "任务已归档，详见对应产出文件。"
        # Scrub sensitive summary before persisting
        sum_scan = p0_core.scan_sensitive_content(clean_summary)
        if sum_scan["blocked"] or sum_scan["requires_yuu_confirm"]:
            clean_summary = "本次产出含敏感或内部数字，摘要已自动脱敏。"
        clean_risk = re.sub(r"\s+", " ", (risk or "").strip())[:60]
        if clean_risk:
            r_scan = p0_core.scan_sensitive_content(clean_risk)
            if r_scan["blocked"] or r_scan["requires_yuu_confirm"]:
                clean_risk = "存在待人工核对事项"
        if not clean_risk:
            clean_risk = "无" if status == "completed" else f"状态异常（{status}），待核对"
        parts_txt = " → ".join(participants) if participants else "antigravity"
        out_rel = f"outputs/{output_file}" if output_file else "-"
        task_tag = f"{skill_id or '常规任务'} ({parts_txt})"[:42]
        entry = (
            f"\n### [{_now_str()}] #{mission_id} · {status}\n"
            f"- 完成：{task_tag}｜产出：`{out_rel}`\n"
            f"- 结论：{clean_summary}\n"
            f"- 风险：{clean_risk}\n"
        )
        # Double-check whole entry before appending
        whole_scan = p0_core.scan_sensitive_content(entry)
        if whole_scan["blocked"] or whole_scan["requires_yuu_confirm"]:
            return False
        with self._lock_for(workspace_id):
            log_file = ws_dir / "log.md"
            existing = log_file.read_text(encoding="utf-8", errors="ignore") if log_file.is_file() else ""
            if existing and not existing.endswith("\n"):
                existing += "\n"
            self._atomic_write_text(log_file, existing + entry)
            return True

    def save_output_file(self, workspace_id: str, filename: str, markdown_content: str) -> str:
        ws_dir = self._ws_dir(workspace_id)
        if not _SAFE_FILENAME_RE.fullmatch(filename or "") or ".." in filename:
            raise ValueError("非法输出文件名")
        with self._lock_for(workspace_id):
            out_dir = (ws_dir / "outputs").resolve()
            out_dir.mkdir(exist_ok=True)
            target = (out_dir / filename).resolve()
            if target.parent != out_dir or target.is_symlink():
                raise ValueError("非法输出路径")
            self._atomic_write_text(target, markdown_content)
            return f"workspaces/{workspace_id}/outputs/{filename}"

    def read_output_file(self, workspace_id: str, filename: str) -> dict[str, Any]:
        ws_dir = self._ws_dir(workspace_id)
        if not _SAFE_FILENAME_RE.fullmatch(filename or "") or ".." in filename:
            raise ValueError("非法输出文件名")
        with self._lock_for(workspace_id):
            out_dir = (ws_dir / "outputs").resolve()
            target = (out_dir / filename).resolve()
            if target.parent != out_dir or target.is_symlink() or not target.is_file():
                raise FileNotFoundError("输出文件不存在")
            raw = target.read_text(encoding="utf-8", errors="ignore")
            scan = p0_core.scan_sensitive_content(raw)
            content = (
                scan["redacted_preview"] + "\n\n（检测到敏感字段，已按 P0 隐私门禁隐藏原文）"
                if scan["blocked"]
                else raw
            )
            return {"name": filename, "workspace_id": workspace_id, "content": content}

    def assemble_prompt(
        self,
        prompt: str,
        workspace_id: str | None = None,
        skill_id: str | None = None,
        include_log: bool = False,
        log_limit: int = 4,
    ) -> tuple[str, dict[str, Any]]:
        """Assemble workspace contract + optional Skill SOP + optional safe log.md before final egress gate."""
        meta_info: dict[str, Any] = {"workspace_id": None, "skill_id": None, "log_entries_used": 0}
        if not workspace_id:
            return prompt, meta_info
        ws_dir = self._ws_dir(workspace_id)
        with self._lock_for(workspace_id):
            ws_meta = self._read_meta(ws_dir)
        meta_info["workspace_id"] = workspace_id
        blocks = [f"【隔离工作空间】{ws_meta['name']} (`{workspace_id}`) — 严格按本空间规范交付，不跨空间改写文件。"]

        if skill_id:
            skill = self.read_skill(workspace_id, skill_id)
            if skill:
                s_scan = p0_core.scan_sensitive_content(skill["content"])
                if not s_scan["blocked"]:
                    blocks.append(f"【挂载技能 SOP · {skill['title']}】\n{skill['content'].strip()}")
                    meta_info["skill_id"] = skill_id

        if include_log:
            safe_logs = self.read_safe_log_entries(workspace_id, limit=log_limit)
            if safe_logs:
                blocks.append(
                    f"【空间近期 log.md 记忆（最近 {len(safe_logs)} 条已脱敏摘要，仅供参考）】\n"
                    + "\n\n".join(safe_logs)
                )
                meta_info["log_entries_used"] = len(safe_logs)

        blocks.append(f"【本次任务指令】\n{prompt}")
        return "\n\n".join(blocks), meta_info

    # ==================== Structured Task Queue (`list.json`) ====================

    def _read_queue_unlocked(self, ws_dir: Path) -> dict[str, Any]:
        qfile = ws_dir / "list.json"
        if qfile.is_file() and not qfile.is_symlink():
            try:
                data = json.loads(qfile.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("items"), list):
                    data.setdefault("next_seq", len(data["items"]) + 1)
                    return data
            except Exception:
                pass
        return {"next_seq": 1, "items": []}

    def _write_queue_unlocked(self, ws_dir: Path, data: dict[str, Any]) -> None:
        self._atomic_write_text(ws_dir / "list.json", json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    def enqueue_task(
        self,
        workspace_id: str,
        prompt: str,
        *,
        title: str = "",
        skill_id: str | None = None,
        mode: str = "single",
        participants: list[str] | None = None,
        data_class: str = "internal",
        include_log: bool = True,
    ) -> dict[str, Any]:
        ws_dir = self._ws_dir(workspace_id)
        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            raise ValueError("队列任务内容不能为空")
        # Hard privacy gate on enqueue (block hard secrets/PII before writing to disk)
        scan = p0_core.scan_sensitive_content(clean_prompt)
        if scan["blocked"]:
            raise ValueError("任务触发隐私红线，禁止写入队列：" + "；".join(scan["reasons"]))
        if skill_id and not self.read_skill(workspace_id, skill_id):
            raise ValueError(f"技能不存在: {skill_id}")
        valid_modes = ("single", "parallel", "pipeline", "review")
        clean_mode = mode if mode in valid_modes else "single"
        clean_level = data_class if data_class in p0_core.VALID_DATA_CLASSES else "sensitive"

        with self._lock_for(workspace_id):
            ws_meta = self._read_meta(ws_dir)
            q = self._read_queue_unlocked(ws_dir)
            active_items = [it for it in q["items"] if it.get("status") in ("pending", "running")]
            if len(active_items) >= MAX_QUEUE_ITEMS:
                raise ValueError(f"单个工作空间队列上限为 {MAX_QUEUE_ITEMS} 条")
            seq = int(q.get("next_seq") or (len(q["items"]) + 1))
            q["next_seq"] = seq + 1
            parts = list(participants) if participants else [ws_meta.get("default_agent") or "antigravity"]
            item = {
                "id": uuid.uuid4().hex[:8],
                "seq": seq,
                "workspace_id": workspace_id,
                "title": (title or clean_prompt.splitlines()[0]).strip()[:60],
                "prompt": clean_prompt,
                "skill_id": skill_id or None,
                "mode": clean_mode,
                "participants": parts,
                "data_class": clean_level,
                "include_log": bool(include_log),
                "status": "pending",
                "mission_id": None,
                "output_file": None,
                "error": None,
                "created_at": _now_str(),
                "updated_at": _now_str(),
            }
            q["items"].append(item)
            q["items"] = q["items"][-MAX_QUEUE_ITEMS:]
            self._write_queue_unlocked(ws_dir, q)
            return item

    def list_queue(self, workspace_id: str | None = None) -> list[dict[str, Any]]:
        if workspace_id:
            ws_dir = self._ws_dir(workspace_id)
            with self._lock_for(workspace_id):
                return list(self._read_queue_unlocked(ws_dir)["items"])
        all_items: list[dict[str, Any]] = []
        for ws in self.list_workspaces():
            ws_id = ws["id"]
            ws_dir = self._ws_dir(ws_id)
            with self._lock_for(ws_id):
                all_items.extend(self._read_queue_unlocked(ws_dir)["items"])
        return all_items

    def delete_queue_item(self, workspace_id: str, item_id: str) -> bool:
        ws_dir = self._ws_dir(workspace_id)
        with self._lock_for(workspace_id):
            q = self._read_queue_unlocked(ws_dir)
            before = len(q["items"])
            q["items"] = [it for it in q["items"] if it.get("id") != item_id]
            if len(q["items"]) == before:
                return False
            self._write_queue_unlocked(ws_dir, q)
            return True

    def update_queue_item(self, workspace_id: str, item_id: str, **updates: Any) -> dict[str, Any] | None:
        ws_dir = self._ws_dir(workspace_id)
        with self._lock_for(workspace_id):
            q = self._read_queue_unlocked(ws_dir)
            target = None
            for it in q["items"]:
                if it.get("id") == item_id:
                    for k, v in updates.items():
                        it[k] = v
                    it["updated_at"] = _now_str()
                    target = dict(it)
                    break
            if target is not None:
                self._write_queue_unlocked(ws_dir, q)
            return target

    def claim_pending_items(self, workspace_id: str, max_items: int = 3) -> list[dict[str, Any]]:
        """Atomically claim up to max_items pending queue items for main-agent dispatch-only execution."""
        ws_dir = self._ws_dir(workspace_id)
        limit = max(1, min(int(max_items or 3), 10))
        claimed: list[dict[str, Any]] = []
        with self._lock_for(workspace_id):
            q = self._read_queue_unlocked(ws_dir)
            for it in q["items"]:
                if it.get("status") == "pending" and len(claimed) < limit:
                    it["status"] = "running"
                    it["error"] = None
                    it["updated_at"] = _now_str()
                    claimed.append(dict(it))
            if claimed:
                self._write_queue_unlocked(ws_dir, q)
        return claimed

    # ==================== Read & Snapshot Views ====================

    def list_workspaces(self) -> list[dict[str, Any]]:
        order = {spec["id"]: idx for idx, spec in enumerate(DEFAULT_WORKSPACES)}
        items = []
        for entry in sorted(self.root.iterdir(), key=lambda p: (order.get(p.name, 99), p.name)):
            if entry.is_symlink() or not entry.is_dir() or not _SLUG_RE.fullmatch(entry.name):
                continue
            ws_id = entry.name
            with self._lock_for(ws_id):
                meta = self._read_meta(entry)
                skills = self._list_skills_unlocked(entry, include_content=False)
                q = self._read_queue_unlocked(entry)["items"]
                logs = self._read_log_entries_unlocked(entry, limit=5)
                outs = sorted(
                    (f for f in (entry / "outputs").glob("*.md") if f.is_file() and not f.is_symlink()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                ) if (entry / "outputs").is_dir() else []
                items.append({
                    **meta,
                    "skills": skills,
                    "pending_count": sum(1 for it in q if it.get("status") == "pending"),
                    "running_count": sum(1 for it in q if it.get("status") == "running"),
                    "queue_count": len(q),
                    "log_count": len(self._read_log_entries_unlocked(entry, limit=0)),
                    "recent_logs": logs[-3:],
                    "output_count": len(outs),
                })
        return items

    def get_workspace_detail(self, workspace_id: str) -> dict[str, Any]:
        ws_dir = self._ws_dir(workspace_id)
        with self._lock_for(workspace_id):
            meta = self._read_meta(ws_dir)
            agents_md = (ws_dir / "AGENTS.md").read_text(encoding="utf-8", errors="ignore") if (ws_dir / "AGENTS.md").is_file() else ""
            log_md = (ws_dir / "log.md").read_text(encoding="utf-8", errors="ignore") if (ws_dir / "log.md").is_file() else ""
            skills = self._list_skills_unlocked(ws_dir, include_content=True)
            queue = list(self._read_queue_unlocked(ws_dir)["items"])
            outs = []
            if (ws_dir / "outputs").is_dir():
                for f in sorted((ws_dir / "outputs").glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:30]:
                    if f.is_file() and not f.is_symlink():
                        st = f.stat()
                        outs.append({
                            "name": f.name,
                            "size": st.st_size,
                            "mtime": datetime.fromtimestamp(st.st_mtime, _TZ).strftime("%Y-%m-%d %H:%M"),
                        })
            return {
                "workspace": meta,
                "agents_md": agents_md,
                "skills": skills,
                "queue": queue,
                "log_md": log_md,
                "recent_logs": self._read_log_entries_unlocked(ws_dir, limit=6),
                "outputs": outs,
            }

    def snapshot(self) -> dict[str, Any]:
        """Compact state payload embedded inside /api/state."""
        wss = self.list_workspaces()
        queues = {ws["id"]: self.list_queue(ws["id"])[-20:] for ws in wss}
        return {
            "workspaces": wss,
            "queues": queues,
            "total_pending": sum(ws["pending_count"] for ws in wss),
        }
