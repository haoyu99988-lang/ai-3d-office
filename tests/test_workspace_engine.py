"""Unit and integration tests for Xiaozhou-style workspace_engine + server APIs."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import p0_core
import server
import workspace_engine


class WorkspaceEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = workspace_engine.WorkspaceEngine(Path(self.tmp.name) / "workspaces")

    def test_default_bootstrap_creates_three_isolated_workspaces_and_skills(self):
        wss = self.engine.list_workspaces()
        ids = [w["id"] for w in wss]
        self.assertEqual(ids[:3], ["teaching", "engineering", "creative"])
        teaching = self.engine.get_workspace_detail("teaching")
        self.assertIn("AGENTS.md", teaching["agents_md"])
        skill_ids = {s["id"] for s in teaching["skills"]}
        self.assertEqual(skill_ids, {"lesson-plan-4page", "mistake-micro-quiz", "after-class-reflection"})
        self.assertIn("跨轮执行日志", teaching["log_md"])
        # All 7 built-in skills (incl. Phoenix-refined SOPs) MUST pass p0_core privacy gate cleanly
        for ws in wss:
            detail = self.engine.get_workspace_detail(ws["id"])
            for sk in detail["skills"]:
                scan = p0_core.scan_sensitive_content(sk["content"])
                self.assertFalse(scan["blocked"], f"Skill {ws['id']}/{sk['id']} tripped privacy: {scan['reasons']}")
                self.assertFalse(scan["requires_yuu_confirm"], f"Skill {ws['id']}/{sk['id']} requires confirm: {scan['reasons']}")

    def test_create_workspace_and_reject_traversal(self):
        created = self.engine.create_workspace("科研论文空间", workspace_id="research-lab", description="论文精读与笔记", default_agent="claude")
        self.assertEqual(created["workspace"]["id"], "research-lab")
        self.assertIn("research-lab", created["agents_md"])
        auto = self.engine.create_workspace("自动命名空间", workspace_id="")
        self.assertTrue(auto["workspace"]["id"].startswith("ws-"))
        for bad in ("../escape", "Bad Space", "..", "a/b"):
            with self.assertRaises(ValueError):
                self.engine.create_workspace("测试", workspace_id=bad)

    def test_skill_crud_enforces_privacy_redline(self):
        saved = self.engine.save_skill("teaching", "语法精讲", "按导入→例句→练习三步设计课堂讲义。", skill_id="grammar-sop")
        self.assertEqual(saved["id"], "grammar-sop")
        loaded = self.engine.read_skill("teaching", "grammar-sop")
        self.assertIsNotNone(loaded)
        self.assertIn("语法精讲", loaded["title"])
        # AGENTS.md index MUST auto-sync on save_skill and delete_skill
        detail_after_save = self.engine.get_workspace_detail("teaching")
        self.assertIn("`grammar-sop`", detail_after_save["agents_md"])
        self.assertIn("语法精讲", detail_after_save["agents_md"])
        # Credentials / PII MUST be rejected
        with self.assertRaises(ValueError):
            self.engine.save_skill("teaching", "坏技能", "api_key=sk-secret1234567890", skill_id="bad-skill")
        self.assertTrue(self.engine.delete_skill("teaching", "grammar-sop"))
        self.assertIsNone(self.engine.read_skill("teaching", "grammar-sop"))
        detail_after_del = self.engine.get_workspace_detail("teaching")
        self.assertNotIn("`grammar-sop`", detail_after_del["agents_md"])

    def test_log_md_sanitization_and_concurrent_write_lock(self):
        # Sensitive summary must be redacted before persisting
        ok = self.engine.append_log_entry(
            "teaching", "m101", "completed", ["workbuddy", "codex"],
            skill_id="lesson-plan-4page", output_file="out1.md",
            summary="联系方式 13800138000 已整理完成",
        )
        self.assertTrue(ok)
        detail = self.engine.get_workspace_detail("teaching")
        self.assertNotIn("13800138000", detail["log_md"])
        self.assertIn("已自动脱敏", detail["log_md"])

        # Concurrent writes must never corrupt log.md
        errors = []
        def writer(i):
            try:
                self.engine.append_log_entry(
                    "engineering", f"m{i:03d}", "completed", ["codex"],
                    output_file=f"out_{i}.md", summary=f"第 {i} 轮回归测试全部通过",
                )
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=writer, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        safe = self.engine.read_safe_log_entries("engineering", limit=20)
        self.assertEqual(len(safe), 12)

    def test_assemble_prompt_injects_skill_and_only_safe_logs(self):
        self.engine.append_log_entry("teaching", "m01", "completed", ["workbuddy"], skill_id="lesson-plan-4page", output_file="a.md", summary="完成 Unit 2 教案框架")
        # Manually inject an unsafe line into log.md to verify read_safe_log_entries filters it out
        log_file = Path(self.tmp.name) / "workspaces" / "teaching" / "log.md"
        log_file.write_text(
            log_file.read_text(encoding="utf-8") + "\n### [2026-12-30 22:00] #m99 · completed · codex\n- 技能/产出：无\n- 核心结论：核心业务 12 所覆盖率 85%\n",
            encoding="utf-8",
        )
        assembled, info = self.engine.assemble_prompt(
            "准备 Unit 3 导学案",
            workspace_id="teaching",
            skill_id="lesson-plan-4page",
            include_log=True,
        )
        self.assertEqual(info["workspace_id"], "teaching")
        self.assertEqual(info["skill_id"], "lesson-plan-4page")
        self.assertEqual(info["log_entries_used"], 1)
        self.assertIn("4 页精品教案与教学反思 SOP", assembled)
        self.assertIn("完成 Unit 2 教案框架", assembled)
        self.assertNotIn("覆盖率 85%", assembled)

    def test_queue_enqueue_claim_and_privacy_gate(self):
        it1 = self.engine.enqueue_task("teaching", "整理 Unit 2 阅读词汇表", skill_id="lesson-plan-4page", participants=["workbuddy"])
        it2 = self.engine.enqueue_task("teaching", "设计 3 道非谓语动词微测", skill_id="mistake-micro-quiz", participants=["codex"])
        self.assertEqual((it1["seq"], it2["seq"]), (1, 2))
        with self.assertRaises(ValueError):
            self.engine.enqueue_task("teaching", "password=secret123456 整理名单")
        claimed = self.engine.claim_pending_items("teaching", max_items=1)
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["id"], it1["id"])
        # Claiming again gets item 2, never double-claims item 1
        claimed2 = self.engine.claim_pending_items("teaching", max_items=5)
        self.assertEqual([c["id"] for c in claimed2], [it2["id"]])


class WorkspaceServerApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = workspace_engine.WorkspaceEngine(Path(self.tmp.name) / "workspaces")
        self.client = server.app.test_client()

    def test_workspaces_and_task_list_dispatch_api(self):
        with (
            patch.object(server, "WORKSPACE_ENGINE", self.engine),
            patch.object(server, "execute_agent_task", return_value={"status": "done", "text": "已完成词汇梳理与分层练习设计。", "latency": 0.2, "engine": "mock"}),
        ):
            r = self.client.get("/api/workspaces")
            self.assertEqual(r.status_code, 200)
            self.assertGreaterEqual(len(r.get_json()["workspaces"]), 3)

            # Enqueue 1 safe item + 1 internal business metric item (blocked without confirm)
            r_add1 = self.client.post("/api/task_list", json={
                "workspace_id": "teaching",
                "title": "Unit 2 词汇分层",
                "prompt": "按基础与进阶两层整理 Unit 2 核心词汇。",
                "skill_id": "lesson-plan-4page",
                "mode": "single",
                "participants": ["workbuddy"],
                "data_class": "public",
                "include_log": True,
            })
            self.assertEqual(r_add1.status_code, 200)

            r_add2 = self.client.post("/api/task_list", json={
                "workspace_id": "teaching",
                "title": "未确认内部指标",
                "prompt": "请汇总核心业务 12 所试点校覆盖率 88%",
                "mode": "single",
                "participants": ["workbuddy"],
                "data_class": "internal",
            })
            self.assertEqual(r_add2.status_code, 200)

            # Dispatch-only runner must launch item 1 and privacy-block item 2
            r_disp = self.client.post("/api/task_list/dispatch", json={
                "workspace_id": "teaching",
                "max_items": 5,
                "confirmed_egress": False,
            })
            self.assertEqual(r_disp.status_code, 200)
            data = r_disp.get_json()
            self.assertEqual(len(data["dispatched"]), 1)
            self.assertEqual(len(data["blocked"]), 1)

            # Wait briefly for worker thread to write isolated output + log.md
            import time
            for _ in range(30):
                q = self.engine.list_queue("teaching")
                if q[0]["status"] == "done":
                    break
                time.sleep(0.05)
            q = self.engine.list_queue("teaching")
            self.assertEqual(q[0]["status"], "done")
            self.assertEqual(q[1]["status"], "blocked")
            self.assertTrue(q[0]["output_file"])
            detail = self.engine.get_workspace_detail("teaching")
            self.assertTrue(any(o["name"] == q[0]["output_file"] for o in detail["outputs"]))
            self.assertIn("已完成词汇梳理与分层练习设计", detail["log_md"])

            # Output read endpoint works cleanly
            r_out = self.client.get(f"/api/workspaces/teaching/outputs/{q[0]['output_file']}")
            self.assertEqual(r_out.status_code, 200)
            self.assertIn("已完成词汇梳理与分层练习设计", r_out.get_json()["content"])


if __name__ == "__main__":
    unittest.main()
