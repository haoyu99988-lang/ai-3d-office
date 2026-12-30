import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import handoff_validator
from p0_core import (
    DecisionStore, HeavyCLIQueue, PrivacyGuard, SharedOfficeReader, VALID_DATA_CLASSES,
    build_opt_in_memory_context, build_safe_memory_entry, can_write_working_memory,
    format_mission_status_zh, read_snapshot, resolve_mission_status,
    scan_sensitive_content, strip_egress_conflicts, validate_cloud_egress, validate_final_egress,
)


class StatusTests(unittest.TestCase):
    def test_priority_and_terminal_states(self):
        for statuses, expected in {
            "": "pending", "pending pending": "pending", "done pending": "running",
            "error pending": "running", "queued waiting_handoff": "running",
            "running error": "running", "done waiting_handoff error": "waiting_handoff",
            "error error": "error", "done error": "partial_failed", "done done": "completed",
        }.items():
            with self.subTest(statuses=statuses):
                steps = [{"status": s} for s in statuses.split()]
                self.assertEqual(resolve_mission_status(steps), expected)
                self.assertNotEqual(format_mission_status_zh(expected), "未知")


class PrivacyTests(unittest.TestCase):
    def test_fail_closed(self):
        self.assertEqual(VALID_DATA_CLASSES, ("public", "internal", "sensitive"))
        for level in (None, "", "Public", "unknown", "sensitive"):
            result = PrivacyGuard.validate_cloud_egress("内容", level, True)
            self.assertFalse(result["allowed"])
            self.assertEqual(result["effective_class"], "sensitive")
            self.assertNotEqual(result["preview"], "内容")
            self.assertFalse(can_write_working_memory("摘要", level))
        self.assertTrue(validate_cloud_egress("公开方法", "public")["allowed"])

    def test_hard_blocks(self):
        for sample in (
            "sk-example", "Bearer dummy", "api_key=x", "access_token: x", "password=x",
            "验证码 000000", "13800000000", "１３０００００００００", "11000020000101000X",
            "姓名,员工工号", "学号明细表", "甲 a@example.invalid\n乙 b@example.invalid",
            "[飞书] 内容", "转发自飞书", "飞书原文", "微信聊天记录",
            "[09:10] 甲：测试\n[09:11] 乙：收到", "公司文件原文", "机密文件原文",
            "人资主数据明细", "原始名单", "核心业务 50% password=x",
        ):
            with self.subTest(sample=sample):
                scan = scan_sensitive_content(sample)
                self.assertTrue(scan["blocked"])
                self.assertNotIn(sample, scan["redacted_preview"])
                verdict = validate_cloud_egress(sample, "public", True)
                self.assertFalse(verdict["allowed"])
                self.assertEqual(verdict["effective_class"], "sensitive")
                self.assertFalse(can_write_working_memory(sample, "internal"))

    def test_unicode_chat_line_breaks_match_scan_and_segment_numbers(self):
        for newline in ("\u2028", "\x85", "\u2029", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\r\n"):
            with self.subTest(newline=repr(newline)):
                chat = "张三 09:00: 预算砍到五十万" + newline + "李四 09:03: 同意下午发"
                self.assertTrue(scan_sensitive_content(chat)["blocked"])
                self.assertFalse(validate_cloud_egress(chat, "public", True)["allowed"])
                prompt = "请总结要点" + newline + chat
                verdict = validate_final_egress(prompt, "internal", True)
                self.assertEqual([c["index"] for c in verdict["conflicts"]], [2, 3])
                self.assertEqual(strip_egress_conflicts(prompt)["cleaned_prompt"], "请总结要点")

    def test_confirm_each_time(self):
        for sample in ("核心业务覆盖 60%", "4 所试点校", "精准作业 12 份", "人资问题率 2.5％"):
            for confirmed in (False, "false", True, False):
                verdict = validate_cloud_egress(sample, "internal", confirmed)
                self.assertEqual(verdict["allowed"], confirmed is True)
                self.assertEqual(verdict["requires_confirm"], confirmed is not True)
            self.assertFalse(can_write_working_memory(sample, "public"))

    def test_final_egress_checks_all_appended_content_without_echoing_it(self):
        base = "总结公开方法"
        self.assertTrue(validate_final_egress(base, "public")["allowed"])
        samples = ["sk-synthetic-key", "13800000000", "11000020000101000X", "x@example.invalid",
                   "密\u200b钥：synthetic", "员工名单", "公司文件原文", "[微信] 模拟消息内容"]
        for text in samples:
            with self.subTest(text=text):
                final = base + "\n\n前序输出\n\n" + text
                verdict = PrivacyGuard.validate_final_egress(final, "public", True, base_prompt=base)
                self.assertFalse(verdict["allowed"])
                self.assertEqual(verdict["stage"], "final_egress")
                self.assertEqual(verdict["effective_class"], "sensitive")
                self.assertEqual(verdict["conflict_count"], 1)
                conflict, = verdict["conflicts"]
                self.assertEqual(set(conflict), {"index", "kind", "reason", "redacted_snippet"})
                self.assertEqual((conflict["index"], conflict["kind"]), (3, "sensitive"))
                self.assertIn("第 3 段", conflict["redacted_snippet"])
                self.assertNotIn(text, str(verdict))
                self.assertNotIn("synthetic", str(verdict))
        for level in (None, "unknown", "sensitive"):
            self.assertFalse(validate_final_egress(base, level, True, base_prompt=base)["allowed"])
        self.assertFalse(validate_final_egress(None, "public")["allowed"])

    def test_final_egress_requires_explicit_business_confirmation(self):
        base = "整理公开资料"
        text = base + "\n\n[internal] 核心业务覆盖率 67%"
        for confirmed in (False, "true", 1, True, False):
            with self.subTest(confirmed=confirmed):
                verdict = validate_final_egress(text, "public", confirmed)
                self.assertEqual(verdict["allowed"], confirmed is True)
                self.assertEqual(verdict["requires_confirm"], confirmed is not True)
                self.assertEqual(verdict["conflict_count"], 0 if confirmed is True else 1)
                self.assertNotIn("67%", str(verdict))
        self.assertFalse(validate_final_egress(text + "\n\n学号明细", "internal", True)["allowed"])
        self.assertFalse(validate_final_egress(text, "public", True, base_prompt=base)["allowed"])
        split = base + "\n\n核心业务调研\n\n覆盖率 67%"
        self.assertFalse(validate_final_egress(split, "public")["allowed"])
        self.assertEqual(strip_egress_conflicts(split)["cleaned_prompt"], base)

    def test_confirmation_only_covers_original_business_fragments(self):
        base = "试点校（已确认 12 所）"
        reason = "二次拼接新增内部业务数字，需重新确认"
        for extra in ("人资缺编 37 人，精准作业覆盖 4.2 万学生", "人资", "覆盖 21 所",
                      "新增十二所", "另有 12 所", "试点校暂停 12 所", base):
            with self.subTest(extra=extra):
                final = base + "\n\n" + extra
                verdict = validate_final_egress(final, "internal", True, base_prompt=base)
                self.assertFalse(verdict["allowed"])
                self.assertTrue(verdict["requires_confirm"])
                self.assertIn(reason, verdict["reasons"])
                conflict, = verdict["conflicts"]
                self.assertEqual((conflict["index"], conflict["kind"]), (2, "requires_confirm"))
                self.assertIn(reason, conflict["reason"])
                self.assertNotIn(extra, str(verdict))
        for final in (base, base + "\n\n请整理", "请整理\n" + base.replace("12", "１２")):
            self.assertTrue(validate_final_egress(final, "internal", True, base_prompt=base)["allowed"])
        for final in (base + "，新增 12 所", base.replace("已确认", "未确认")):
            self.assertFalse(validate_final_egress(final, "internal", True, base_prompt=base)["allowed"])
        final = "人资\n补充 37 人\n\n" + base + "\n\n覆盖率 12%"
        verdict = validate_final_egress(final, "internal", True, base_prompt=base)
        self.assertEqual([c["index"] for c in verdict["conflicts"]], [1, 3])

    def test_memory_never_inherits_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "memory").mkdir()
            memory = root / "memory/working-memory.md"
            memory.write_text("- [internal] 内部指标人资 缺编 37 人")
            self.assertEqual(build_opt_in_memory_context(root, True, confirmed_egress=True), "")
            memory.write_text("- [internal] 内部指标人资\n- [internal] 缺编 37 人")
            self.assertEqual(build_opt_in_memory_context(root, True, confirmed_egress=True), "")

    def test_business_conflicts_map_split_quantities_and_changed_associations(self):
        base = "核心业务 12 所"
        for original, final, indices in (
                (base, base + "\n五\n所\n人资", [2, 3, 4]),
                (base, base + "\n\n五\n\n所", [2, 3]),
                (base + "\n五\n所", base + "\n五\n所\n五\n所", [4, 5]),
                (base, base + "\n覆盖三十七万学生", [2]),
                ("核心业务\n12 所\n人资\n37 人", "核心业务\n37 人\n人资\n12 所", [2, 4])):
            with self.subTest(final=final):
                verdict = validate_final_egress(final, "internal", True, base_prompt=original)
                self.assertFalse(verdict["allowed"])
                self.assertTrue(verdict["requires_confirm"])
                self.assertEqual([c["index"] for c in verdict["conflicts"]], indices)

    def test_opt_in_memory_can_be_risky_only_after_assembly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "memory").mkdir()
            (root / "memory/working-memory.md").write_text("[internal] 示例计数 7")
            memory = build_opt_in_memory_context(root, include_memory=True)
        self.assertTrue(memory)
        base = "整理核心业务公开资料"
        for part in (base, memory):
            self.assertTrue(validate_cloud_egress(part, "public")["allowed"])
        final = base + "\n\n" + memory
        verdict = validate_final_egress(final, "public", base_prompt=base)
        self.assertFalse(verdict["allowed"])
        self.assertTrue(verdict["requires_confirm"])
        self.assertEqual(verdict["conflict_count"], 2)
        confirmed = validate_final_egress(final, "public", True, base_prompt=base)
        self.assertFalse(confirmed["allowed"])
        self.assertEqual([c["index"] for c in confirmed["conflicts"]], [2])
        self.assertFalse(strip_egress_conflicts(final)["verdict"]["allowed"])

    def test_strip_paragraphs_and_fallback_lines(self):
        text = "安全开头\n\n前序输出\npassword=dummy 13800000000\n\n核心业务覆盖率 67%\n\n安全结尾"
        result = PrivacyGuard.strip_egress_conflicts(text)
        self.assertEqual(result["cleaned_prompt"], "安全开头\n\n安全结尾")
        self.assertEqual(result["removed_count"], 2)
        self.assertIn("密钥或凭据", str(result["removed_reasons"]))
        self.assertIn("内部业务数字", str(result["removed_reasons"]))
        self.assertNotIn("dummy", str(result))
        self.assertTrue(result["verdict"]["allowed"])
        self.assertEqual(result["verdict"]["conflict_count"], 0)
        result = strip_egress_conflicts("安全开头\r\n学号明细\r\n安全结尾")
        self.assertEqual(result["cleaned_prompt"], "安全开头\n安全结尾")
        self.assertEqual(result["removed_count"], 1)
        self.assertTrue(result["verdict"]["allowed"])
        confirmed = strip_egress_conflicts(text, confirmed_egress=True)
        self.assertEqual(confirmed["removed_count"], 1)
        self.assertIn("67%", confirmed["cleaned_prompt"])

    def test_strip_cross_paragraph_chat_and_split_credentials(self):
        for separator in ("\n", "\n\n"):
            text = separator.join(("保留", "[09:10] 甲：模拟气泡一", "摘要", "[09:11] 乙：模拟气泡二"))
            verdict = validate_final_egress(text, "public", True, "保留")
            self.assertFalse(verdict["allowed"])
            expected = [2, 3, 4] if separator == "\n" else [2, 4]
            self.assertEqual([c["index"] for c in verdict["conflicts"]], expected)
            self.assertNotIn("模拟气泡", str(verdict))
            result = strip_egress_conflicts(text)
            self.assertEqual(result["cleaned_prompt"], "保留" if separator == "\n" else "保留\n\n摘要")
            self.assertTrue(result["verdict"]["allowed"])
            self.assertNotIn("模拟气泡", str(result))
        result = strip_egress_conflicts("摘要\n\nBearer\n\nsynthetic-value")
        self.assertEqual(result["cleaned_prompt"], "摘要")
        self.assertEqual(result["removed_count"], 2)

    def test_strip_all_chat_body_lines_until_blank_or_end(self):
        chat = "张三 09:00\n预算砍到五十万\n下周二前把名单发给学校\n李四 09:03\n同意\n另外抄送校长"
        result = strip_egress_conflicts("请总结要点\n" + chat)
        self.assertEqual(result["cleaned_prompt"], "请总结要点")
        self.assertEqual(result["removed_count"], 6)
        self.assertTrue(result["verdict"]["allowed"])
        self.assertNotIn("下周二", str(result))
        self.assertNotIn("抄送", str(result))
        for fragment in (chat, "[飞书]\n模拟消息\n继续正文"):
            result = strip_egress_conflicts("开头\n\n" + fragment + "\n\n结尾")
            self.assertEqual(result["cleaned_prompt"], "开头\n\n结尾")

    def test_strip_does_not_leave_detached_messages_or_credential_values(self):
        for fragment in ("api_key=\nsynthetic-value", "password:\nsynthetic-value",
                         "-----BEGIN PRIVATE KEY-----\nsynthetic-value\n-----END PRIVATE KEY-----",
                         "[飞书]\n模拟消息", "甲 09:10\n模拟一\n乙 09:11\n模拟二",
                         "[09:10] 甲：\n模拟一\n[09:11] 乙：\n模拟二", "核心业务\n三\n所"):
            with self.subTest(fragment=fragment):
                result = strip_egress_conflicts("安全开头\n" + fragment + "\n安全结尾")
                expected = "安全开头" if "飞书" in fragment or "09:10" in fragment else "安全开头\n安全结尾"
                self.assertEqual(result["cleaned_prompt"], expected)
                self.assertTrue(result["verdict"]["allowed"])
                self.assertNotIn("synthetic-value", str(result))
                self.assertNotIn("模拟", str(result))

    def test_strip_denies_empty_or_still_unsafe_text(self):
        for text in ("password=dummy\n\n核心业务 23%", "学号\n员工名单", "", "  \n\t", "\u200b", None):
            result = strip_egress_conflicts(text)
            self.assertEqual(result["cleaned_prompt"], "")
            self.assertFalse(result["verdict"]["allowed"])
            self.assertEqual(result["verdict"]["stage"], "final_egress")
        result = strip_egress_conflicts("摘要\n\n学号", "sensitive", True)
        self.assertEqual(result["cleaned_prompt"], "摘要")
        self.assertFalse(result["verdict"]["allowed"])
        # The removed line can bring a key and an assignment together.
        result = strip_egress_conflicts("password\n员工名单\n=dummy")
        self.assertEqual(result["removed_count"], 1)
        self.assertFalse(result["verdict"]["allowed"])
        self.assertIn("密钥或凭据", result["verdict"]["reasons"])

    def test_memory_allowlist(self):
        self.assertEqual(build_opt_in_memory_context(None), "")
        entry = build_safe_memory_entry("m01", "用户原始指令", ["codex"], "internal",
                                        "/private/location/report.md", "completed")
        self.assertIn("m01", entry)
        self.assertNotIn("用户原始指令", entry)
        self.assertNotIn("/private", entry)
        self.assertEqual(build_safe_memory_entry("m", "飞书原文", [], "public", "", "done"), "")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            memory = root / "memory"
            memory.mkdir()
            (memory / "phoenix.md").write_text("[public] 私有记忆")
            (memory / "shared-facts.md").write_text("[public] 公开方法\n未分级\n[internal] 核心业务 5 所")
            (memory / "working-memory.md").write_text(entry)
            self.assertEqual(build_opt_in_memory_context(root), "")
            context = build_opt_in_memory_context(root, True)
            self.assertEqual(context, "[public] 公开方法\n" + entry.strip())
            confirmed = build_opt_in_memory_context(root, True, True)
            self.assertEqual(confirmed, context)
            self.assertNotIn("私有记忆", confirmed)
            (memory / "working-memory.md").write_text("[public] password=dummy\n" + entry)
            mixed = build_opt_in_memory_context(root, True, True)
            self.assertNotIn("dummy", mixed)
            self.assertIn("m01", mixed)


class QueueTests(unittest.TestCase):
    def test_six_workers(self):
        queue = HeavyCLIQueue()
        release = threading.Event()
        full = threading.Event()
        lock = threading.Lock()
        active = peak = 0

        def queued():
            if queue.snapshot()["queued_count"] >= 4:
                full.set()

        def run(i):
            nonlocal active, peak
            with queue.slot(i, "codex", on_queued=queued):
                with lock:
                    active += 1
                    peak = max(peak, active)
                try:
                    self.assertTrue(release.wait(5))
                    if i == 3:
                        raise RuntimeError("simulated failure")
                finally:
                    with lock:
                        active -= 1

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(run, i) for i in range(6)]
            try:
                self.assertTrue(full.wait(4))
                snapshot = queue.snapshot()
                self.assertGreaterEqual(snapshot["queued_count"], 2)
                self.assertEqual(snapshot["running_count"], 2)
            finally:
                release.set()
            for i, future in enumerate(futures):
                if i == 3:
                    with self.assertRaisesRegex(RuntimeError, "simulated"):
                        future.result(timeout=5)
                else:
                    future.result(timeout=5)
        self.assertLessEqual(peak, 2)
        self.assertEqual(queue.snapshot()["running_count"], 0)
        self.assertEqual(queue.snapshot()["queued_count"], 0)

    def test_callbacks_release(self):
        queue = HeavyCLIQueue(1)

        def fail(job):
            raise ValueError(job["job_id"])

        with queue.slot("a", "agent"):
            with self.assertRaises(ValueError), queue.slot("a", "agent", on_queued=fail):
                self.fail()
        with self.assertRaises(ValueError), queue.slot("b", "agent", on_started=fail):
            self.fail()
        with queue.slot("c", "agent"):
            self.assertEqual(queue.snapshot()["running_count"], 1)


class BoardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "shared"
        self.state = base / "shared_workspace/.decisions_state.json"
        self.inbox = self.root / "tasks/inbox"
        self.inbox.mkdir(parents=True)
        self.store = DecisionStore(self.state, self.root)
        self.reader = SharedOfficeReader(self.root, self.store)

    def test_board_parses_only_exact_or_annotated_classes(self):
        path = self.inbox / "20261230-1020-codex-分级.md"
        for value, expected in (("internal（不含密钥）", "internal"), ("public（已脱敏）", "public"),
                                ("internal (说明)", "internal"), ("public-summary（摘要）", "sensitive"),
                                ("`internal`（已脱敏）", "internal"), ("public'", "sensitive"),
                                ("public\n- 分级：internal", "sensitive"),
                                ("unknown", "sensitive"), ("public123", "sensitive"), ("", "sensitive")):
            with self.subTest(value=value):
                path.write_text("# 待拍板\n" + ("- 数据分级：" + value if value else ""))
                snapshot = self.reader.read_snapshot()
                item, = snapshot["board"]["inbox"]
                self.assertEqual(item["data_class"], expected)
                self.assertEqual(item["health"]["effective_data_class"], expected)
                self.assertEqual(snapshot["decisions"][0]["data_class"], expected)

    def test_board_uses_stricter_class_and_redacts_private_sources(self):
        path = self.inbox / "20261230-1020-codex-分级.md"
        for declaration in ("> 数据分级：public", "## 数据分级：public",
                            "数据分级：internal\n> 数据分级：public"):
            with self.subTest(declaration=declaration):
                path.write_text("# 待拍板\n" + declaration)
                snapshot = self.reader.snapshot()
                self.assertEqual(snapshot["board"]["inbox"][0]["data_class"], "sensitive")
                self.assertEqual(snapshot["decisions"][0]["data_class"], "sensitive")
        path.write_text("状态：待拍板\n截止：2099-02-01\n数据分级：public\n密码=dummy")
        private = self.inbox / "20261230-1021-codex-13800138000.md"
        private.write_text("# 决策卡\n截止：2099-02-02\n数据分级：public")
        snapshot = self.reader.snapshot()
        for item in snapshot["board"]["inbox"]:
            self.assertEqual(item["health"]["status"], "FAIL")
            self.assertEqual(item["filename"], "〈已隐藏〉")
            self.assertEqual(item["data_class"], "sensitive")
        self.assertEqual([d["source"] for d in snapshot["deadlines"]], ["〈已隐藏〉"] * 2)
        self.assertEqual([d["source_task"] for d in snapshot["decisions"]], ["〈已隐藏〉"] * 2)
        self.assertNotIn(private.stem, str(snapshot))
        self.assertNotIn(path.stem, str(snapshot))
        self.assertNotIn("13800138000", str(snapshot))

    def test_reader_drops_oversized_files_without_using_partial_content(self):
        memory = self.root / "memory"
        memory.mkdir()
        entry = memory / "working-memory.md"
        prefix = "[public] 测试摘要\n".encode()
        limit = prefix.ljust(handoff_validator.MAX_BYTES, b" ")
        entry.write_bytes(limit)
        self.assertTrue(self.reader.snapshot()["memories"][entry.name]["preview"].startswith("[public] 测试摘要"))
        entry.write_bytes(limit + b"x")
        self.assertEqual(build_opt_in_memory_context(self.root, True), "")
        path = self.inbox / "20261230-1020-codex-分级.md"
        path.write_bytes(b"data_class: public\n" + limit)
        snap = self.reader.snapshot()
        item, = snap["board"]["inbox"]
        self.assertEqual(item["snippet"], "")
        self.assertEqual(item["data_class"], "sensitive")
        self.assertEqual(snap["memories"][entry.name]["preview"], "")

    def test_health_badges_are_read_only_and_cached_by_path_time_and_size(self):
        body = ("# 校验\n- 数据分级：internal（说明）\n- 边界：只读\n## 目标\n核对\n"
                "## 背景\n巡检\n## 交付形式\n摘要\n## 结果\n")
        paths = []
        for stage in ("inbox", "doing", "done"):
            folder = self.root / "tasks" / stage
            folder.mkdir(exist_ok=True)
            path = folder / "20261230-1020-codex-校验.md"
            path.write_text(body)
            paths.append(path)
        with patch.object(handoff_validator, "validate_task_file",
                          wraps=handoff_validator.validate_task_file) as validate:
            board = self.reader.read_snapshot()["board"]
            self.assertEqual(validate.call_count, 3)
            for path, status in zip(paths, ("PASS", "WARN", "FAIL")):
                validate.assert_any_call(path, strict=False)
                health = board[path.parent.name][0]["health"]
                self.assertEqual(health["status"], status)
                self.assertEqual(health["effective_data_class"], "internal")
                self.assertEqual(health["error_count"] > 0, status == "FAIL")
                self.assertEqual(health["warning_count"] > 0, status == "WARN")
                self.assertTrue(health["label"] and health["tooltip"])
                self.assertEqual(path.read_text(), body)
            board["inbox"][0]["health"]["status"] = "tampered"
            self.assertEqual(self.reader.snapshot()["board"]["inbox"][0]["health"]["status"], "PASS")
            self.assertEqual(validate.call_count, 3)
            stamp = paths[-1].stat().st_mtime_ns + 1_000_000_000
            os.utime(paths[-1], ns=(stamp, stamp))
            self.reader.read_snapshot()
            self.assertEqual(validate.call_count, 4)
            paths[-1].write_text(body + "12 tests passed")
            os.utime(paths[-1], ns=(stamp, stamp))
            self.assertEqual(self.reader.snapshot()["board"]["done"][0]["health"]["status"], "PASS")
            self.assertEqual(validate.call_count, 5)
        self.assertFalse(self.state.exists())

    def test_health_exception_does_not_interrupt_or_poison_snapshot(self):
        path = self.inbox / "20261230-1020-codex-异常.md"
        path.write_text("# 摘要\n数据分级：public")
        with patch.object(handoff_validator, "validate_task_file", side_effect=RuntimeError("private detail")):
            item, = self.reader.read_snapshot()["board"]["inbox"]
            self.assertEqual(item["health"]["status"], "WARN")
            self.assertEqual(item["health"]["effective_data_class"], "sensitive")
            self.assertEqual(item["data_class"], "sensitive")
            self.assertNotIn("private detail", str(item))
        self.assertEqual(self.reader.snapshot()["board"]["inbox"][0]["health"]["status"], "FAIL")

    def test_silence(self):
        snapshot = self.reader.snapshot()
        self.assertTrue(snapshot["silent_mode"])
        self.assertTrue(snapshot["patrol"]["silent_ok"])
        self.assertEqual(snapshot["decisions"], [])
        self.assertFalse(self.state.exists())
        (self.inbox / "implementation.md").write_text("# P0 实施\n验收含决策卡和待拍板演练")
        self.assertTrue(self.reader.snapshot()["silent_mode"])

    def test_shared_card(self):
        path = self.inbox / "question.md"
        path.write_text("# 待拍板 测试\n- 执行：Phoenix\n- 分级：internal\n- A：甲\n- B：乙\n"
                        "- 推荐：B\n- 背景：选择方向\n## 结果\n")
        snapshot = self.reader.snapshot()
        self.assertFalse(snapshot["silent_mode"])
        self.assertEqual(snapshot["pending_decision_count"], 1)
        card, = snapshot["decisions"]
        self.assertEqual(card["recommended"], "B")
        self.assertEqual(card["option_a"], "甲")
        key = card["id"]
        self.assertTrue(self.store.mark_reminded(key))
        reopened = DecisionStore(self.state, self.root)
        self.assertFalse(reopened.mark_reminded(key))
        self.assertTrue(self.reader.snapshot()["decisions"][0]["reminded_once"])
        self.store.resolve(key, "later")
        self.assertTrue(path.exists())
        self.assertEqual(self.reader.snapshot()["decisions"][0]["status"], "later")
        reopened.resolve(key, "A", "本地备注")
        self.assertFalse(path.exists())
        archived = (self.root / "tasks/done" / path.name).read_text()
        self.assertEqual(archived.count("## 结果"), 1)
        self.assertIn("选择 A", archived)
        self.assertNotIn("本地备注", archived)
        self.assertFalse(self.store.resolve(key, "B"))
        log, = (self.root / "logs").glob("*.md")
        self.assertEqual(log.read_text().count("选择 A"), 1)
        self.assertEqual(self.reader.snapshot()["decisions"], [])
        self.assertEqual(read_snapshot(self.root)["board"]["counts"]["done"], 1)

    def test_local_and_collision(self):
        path = self.inbox / "decision.md"
        path.write_text("# 决策卡")
        key = self.store.upsert_local_decision(title="本地", source_task="tasks/inbox/decision.md",
                                               summary="1\n2\n3\n4", data_class="public")
        self.assertEqual(len(self.reader.snapshot()["decisions"][-1]["summary"].splitlines()), 3)
        self.store.resolve(key, "B")
        self.assertTrue(path.exists())
        done = self.root / "tasks/done"
        done.mkdir()
        (done / path.name).write_text("保留")
        with self.assertRaises(FileExistsError):
            self.store.resolve(self.reader.snapshot()["decisions"][0]["id"], "A")
        self.assertEqual((done / path.name).read_text(), "保留")
        self.assertTrue(path.exists())

    def test_changed_card_and_symlink(self):
        path = self.inbox / "vote.md"
        path.write_text("# 决策卡\nA：原选项")
        key = self.reader.snapshot()["decisions"][0]["id"]
        path.write_text("# 决策卡\nA：新选项")
        with self.assertRaises(KeyError):
            self.store.resolve(key, "A")
        (self.root / "tasks/done").symlink_to(self.inbox)
        with self.assertRaises(ValueError):
            self.store.resolve(self.reader.snapshot()["decisions"][0]["id"], "B")
        self.assertEqual(path.read_text(), "# 决策卡\nA：新选项")

    def test_patrol_deadlines_and_redaction(self):
        (self.root / "logs").mkdir()
        (self.root / "logs/2026-12-29.md").write_text("- 09:05 Phoenix：早\n- 13:30 Phoenix：正常\n- 15:00 其他：晚")
        (self.root / "memory").mkdir()
        (self.root / "memory/phoenix.md").write_text("- 调研：2098-01-01 至 2098-01-04，4 所试点校")
        (self.inbox / "work.md").write_text("# 项目\n- 截止：2099-02-01\n- 状态：阻塞\npassword=dummy")
        snap = self.reader.snapshot()
        self.assertEqual(snap["patrol"]["last_time"], "2026-12-29 13:30")
        self.assertFalse(snap["silent_mode"])
        self.assertEqual([d["date"] for d in snap["deadlines"]], ["2098-01-04", "2099-02-01"])
        self.assertNotIn("dummy", str(snap))
        self.assertEqual(len(snap["memories"]), 4)
