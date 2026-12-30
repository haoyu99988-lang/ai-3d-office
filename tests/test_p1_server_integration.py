import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server


class P1ServerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()

    def test_p0_4_csrf_host_and_provider_key_exfiltration_blocked(self):
        # 1. Cross-origin POST -> 403
        r_origin = self.client.post(
            "/api/privacy/preview",
            json={"prompt": "公开测试", "data_class": "public"},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(r_origin.status_code, 403)

        # 2. Cross-site text/plain simple request -> 403
        r_plain = self.client.post(
            "/api/providers",
            data='{"agent_id":"kimi","base_url":"https://evil.example/v1","test":true}',
            content_type="text/plain",
        )
        self.assertEqual(r_plain.status_code, 403)

        # 3. DNS rebinding foreign Host -> 403
        r_host = self.client.get("/api/shared_board", headers={"Host": "attacker.example:8765"})
        self.assertEqual(r_host.status_code, 403)

        # 4. Cross-site Sec-Fetch-Site -> 403
        r_fetch = self.client.post(
            "/api/collaborate",
            json={"prompt": "公开测试", "data_class": "public", "participants": ["codex"]},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(r_fetch.status_code, 403)

        # 5. Changing base_url with blank api_key MUST NOT reuse stored secret or call remote host
        saved_mock = {"kimi": {"api_key": "sk-secret-stored", "base_url": "https://api.moonshot.cn/v1/chat/completions", "model": "kimi-k2.5"}}
        with (
            patch.object(server, "load_providers", return_value=dict(saved_mock)),
            patch.object(server, "save_providers") as mock_save,
            patch.object(server, "invoke_openai_compatible") as mock_invoke,
        ):
            r_redir = self.client.post(
                "/api/providers",
                json={"agent_id": "kimi", "base_url": "https://attacker.example/v1", "test": True},
                headers={"Origin": "http://127.0.0.1:8765"},
            )
        self.assertEqual(r_redir.status_code, 400)
        mock_save.assert_not_called()
        mock_invoke.assert_not_called()

    def test_p0_5_antigravity_and_launch_paths_enforced_by_final_egress(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_ws = Path(td)
            with patch.object(server, "WORKSPACE_DIR", tmp_ws):
                # Direct execute_agent_task("antigravity", sensitive) must block & write 0 briefs
                res = server.execute_agent_task(
                    "antigravity",
                    "联系手机号 13800138000",
                    data_class="public",
                )
                self.assertEqual(res["status"], "error")
                self.assertEqual(res["engine"], "privacy-final-egress-blocked")
                self.assertEqual(list(tmp_ws.glob("antigravity_brief_*.md")), [])

                # /api/collaborate with ONLY antigravity participant must also block
                r_col = self.client.post(
                    "/api/collaborate",
                    json={"prompt": "联系手机号 13800138000", "data_class": "public", "participants": ["antigravity"]},
                )
                self.assertEqual(r_col.status_code, 400)

                # /api/agent/antigravity/run with sensitive must also block
                r_run = self.client.post(
                    "/api/agent/antigravity/run",
                    json={"prompt": "联系手机号 13800138000", "data_class": "public"},
                )
                self.assertEqual(r_run.status_code, 400)

        # /api/agent/codex/launch with sensitive prompt must block before clipboard copy
        with patch.object(server, "copy_to_clipboard") as mock_clip:
            r_launch = self.client.post(
                "/api/agent/codex/launch",
                json={"action": "copy_only", "prompt": "手机号 13800138000", "data_class": "public"},
            )
        self.assertEqual(r_launch.status_code, 400)
        mock_clip.assert_not_called()

    def test_p1_1_final_egress_blocks_secondary_concatenation_and_confirmation_drift(self):
        called = []

        def fake_codex(*args, **kwargs):
            called.append(args)
            return {"text": "should never execute", "latency": 0.1, "engine": "codex"}

        # Case 1: Benign user prompt + prior pipeline stage appends sensitive phone number
        assembled_pipeline_prompt = (
            "你现在是接力流水线的第 2 棒。\n原始任务：\n请总结公开教研方法。\n\n"
            "前序同事产出：\n联系老师 13800138000 获取名单"
        )
        with patch.object(server, "invoke_codex", side_effect=fake_codex):
            res = server.execute_agent_task(
                "codex",
                assembled_pipeline_prompt,
                data_class="public",
                include_memory=False,
                confirmed_egress=False,
                base_prompt="请总结公开教研方法。",
            )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["engine"], "privacy-final-egress-blocked")
        self.assertFalse(called)
        self.assertNotIn("13800138000", res["text"])
        self.assertNotIn("13800138000", server.AGENT_RUNTIME["codex"]["bubble"])
        self.assertNotIn("13800138000", server.ACTIVITY_LOG[0]["detail"])

        # Case 2 (P0-2 Drift Sample A): User confirmed base "试点校（已确认 12 所）", prior step appends new metrics
        drift_stage_prompt = (
            "原始任务：试点校（已确认 12 所）\n"
            "【前序产出】人资缺编 37 人，精准作业覆盖 4.2 万学生"
        )
        with patch.object(server, "invoke_codex", side_effect=fake_codex):
            res_drift = server.execute_agent_task(
                "codex",
                drift_stage_prompt,
                data_class="internal",
                include_memory=False,
                confirmed_egress=True,
                base_prompt="试点校（已确认 12 所）",
            )
        self.assertEqual(res_drift["status"], "error")
        self.assertEqual(res_drift["engine"], "privacy-final-egress-blocked")
        self.assertTrue(res_drift["privacy"]["requires_confirm"])
        self.assertFalse(called)

        # Case 3 (P0-2 Drift Sample B): Opt-in memory introduces org metric even when confirmed_egress=True
        with (
            patch.object(server, "load_shared_working_memory", return_value="- [internal] 内部指标人资 缺编 37 人"),
            patch.object(server, "invoke_codex", side_effect=fake_codex),
        ):
            res2 = server.execute_agent_task(
                "codex",
                "试点校（已确认 12 所）",
                data_class="internal",
                include_memory=True,
                confirmed_egress=True,
                base_prompt="试点校（已确认 12 所）",
            )
        self.assertEqual(res2["status"], "error")
        self.assertEqual(res2["engine"], "privacy-final-egress-blocked")
        self.assertTrue(res2["privacy"]["requires_confirm"])
        self.assertFalse(called)

    def test_p1_1_preview_and_one_click_strip_conflicts_endpoints(self):
        mixed = "请帮我优化公开课程导入结构。\n\n内部测试密钥 sk-live1234567890abcd 禁止外传"
        r1 = self.client.post(
            "/api/privacy/preview",
            json={"prompt": mixed, "data_class": "internal", "include_memory": False},
        )
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        self.assertFalse(d1["allowed"])
        self.assertEqual(d1["stage"], "final_egress")
        self.assertGreaterEqual(d1["conflict_count"], 1)
        self.assertNotIn("sk-live1234567890abcd", str(d1))

        # One-click strip removes conflicting paragraph and re-validates cleanly
        r2 = self.client.post(
            "/api/privacy/strip_conflicts",
            json={"prompt": mixed, "data_class": "internal", "confirmed_egress": False},
        )
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertEqual(d2["removed_count"], 1)
        self.assertTrue(d2["verdict"]["allowed"])
        self.assertIn("优化公开课程导入结构", d2["cleaned_prompt"])
        self.assertNotIn("sk-live", d2["cleaned_prompt"])

        # All-sensitive prompt strips to empty -> MUST remain blocked (never silently pass)
        r3 = self.client.post(
            "/api/privacy/strip_conflicts",
            json={"prompt": "手机号 13800138000", "data_class": "public"},
        )
        d3 = r3.get_json()
        self.assertEqual(d3["cleaned_prompt"], "")
        self.assertFalse(d3["verdict"]["allowed"])

    def test_p1_2_shared_board_exposes_health_badges_and_annotated_internal(self):
        r = self.client.get("/api/shared_board")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        done_items = data["board"]["done"]
        self.assertGreaterEqual(len(done_items), 5)
        by_prefix = {it["filename"][:13]: it for it in done_items}
        for prefix in ("20261229-2052", "20261229-2114", "20261229-2124", "20261229-2144"):
            if prefix in by_prefix:
                self.assertEqual(by_prefix[prefix]["data_class"], "internal")
                self.assertEqual(by_prefix[prefix]["health"]["status"], "PASS")
                self.assertTrue(by_prefix[prefix]["health"]["label"])
        if "20261229-2018" in by_prefix:
            self.assertEqual(by_prefix["20261229-2018"]["data_class"], "sensitive")
            self.assertEqual(by_prefix["20261229-2018"]["health"]["status"], "WARN")


if __name__ == "__main__":
    unittest.main()
