import tempfile
import unittest
from pathlib import Path

import p0_core
import server


def _make_done_task(title, data_class=None, extra_body=""):
    dc_line = f"- 数据分级：{data_class}\n" if data_class is not None else ""
    return (
        f"# {title}\n"
        f"- 发起：Phoenix\n"
        f"- 执行：Antigravity\n"
        f"- 截止：2026-12-30 23:59\n"
        f"{dc_line}"
        f"- 边界：只读，禁止写入公司文件原文。\n\n"
        f"## 目标\n完成自动化校验工具研发与全量回归测试验证。\n\n"
        f"## 背景\n协同流程需要统一离线校验。\n\n"
        f"## 交付形式\n归档代码与测试报告。\n\n"
        f"## 结果\n已完成实现与全量单测，验证输出 PASS，路径为 tests/test_demo.py。{extra_body}\n"
    )


class WorkingMemorySyncTests(unittest.TestCase):
    def test_sync_rolls_valid_done_tasks_and_blocks_sensitive_or_unclassified(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "memory").mkdir()
            done = root / "tasks" / "done"
            done.mkdir(parents=True)

            # Valid internal + public tasks
            (done / "20261229-2144-phoenix-validator.md").write_text(
                _make_done_task("校验器落地", "internal"), encoding="utf-8"
            )
            (done / "20261230-0915-antigravity-public-note.md").write_text(
                _make_done_task("公开工具更新", "public"), encoding="utf-8"
            )
            # Missing data_class -> WARN -> strict FAIL -> MUST be skipped
            (done / "20261229-2018-phoenix-onboarding.md").write_text(
                _make_done_task("首次入驻", None), encoding="utf-8"
            )
            # Explicitly sensitive -> MUST be skipped
            (done / "20261230-1000-phoenix-secret.md").write_text(
                _make_done_task("敏感任务", "sensitive"), encoding="utf-8"
            )
            # Contains leaked phone number in filename or body -> MUST be skipped
            (done / "20261230-1005-phoenix-13800138000.md").write_text(
                _make_done_task("联系清单", "internal"), encoding="utf-8"
            )
            # Contains org business number -> MUST be skipped
            (done / "20261230-1010-phoenix-orgmetric.md").write_text(
                _make_done_task("试点校调研", "internal", " 核心业务 4 所试点校覆盖率 85%"), encoding="utf-8"
            )

            res = server.sync_done_tasks_to_working_memory(shared_dir=root)
            self.assertTrue(res["written"])
            self.assertEqual(res["synced"], 2)
            self.assertEqual(res["skipped"], 4)

            wm_text = (root / "memory" / "working-memory.md").read_text(encoding="utf-8")
            self.assertIn("#20261230-0915", wm_text)
            self.assertIn("#20261229-2144", wm_text)
            self.assertNotIn("2018", wm_text)
            self.assertNotIn("1000", wm_text)
            self.assertNotIn("13800138000", wm_text)
            self.assertNotIn("试点校", wm_text)

            # Second sync with no changes must be idempotent (written=False)
            res2 = server.sync_done_tasks_to_working_memory(shared_dir=root)
            self.assertFalse(res2["written"])

            # Compatible with opt-in memory context builder
            ctx = p0_core.build_opt_in_memory_context(root, include_memory=True, confirmed_egress=False)
            self.assertIn("#20261230-0915", ctx)
            self.assertIn("#20261229-2144", ctx)

    def test_rolling_cap_10_and_ui_mission_merge(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "memory").mkdir()
            done = root / "tasks" / "done"
            done.mkdir(parents=True)
            for i in range(12):
                hhmm = f"{10 + i // 6:02d}{(i % 6) * 10:02d}"
                (done / f"20261230-{hhmm}-phoenix-task{i}.md").write_text(
                    _make_done_task(f"任务{i}", "internal"), encoding="utf-8"
                )
            server.sync_done_tasks_to_working_memory(shared_dir=root, max_entries=10)
            wm_path = root / "memory" / "working-memory.md"
            lines = [ln for ln in wm_path.read_text(encoding="utf-8").splitlines() if ln.startswith("- [")]
            self.assertEqual(len(lines), 10)
            self.assertIn("#20261230-1150", lines[0])
            self.assertNotIn("#20261230-1000", "\n".join(lines))

            # UI mission append merges cleanly without duplicating or corrupting
            ok = server.append_working_memory(
                {
                    "id": "ui99",
                    "prompt": "公开工具整理",
                    "participants": ["codex"],
                    "data_class": "public",
                    "report_file": "mission_ui99.md",
                    "status": "completed",
                },
                working_memory_path=wm_path,
            )
            self.assertTrue(ok)
            lines2 = [ln for ln in wm_path.read_text(encoding="utf-8").splitlines() if ln.startswith("- [")]
            self.assertEqual(len(lines2), 10)
            self.assertIn("#ui99", lines2[0])
            self.assertNotIn("公开工具整理", "\n".join(lines2))


if __name__ == "__main__":
    unittest.main()
