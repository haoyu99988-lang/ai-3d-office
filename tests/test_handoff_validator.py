"""All synthetic fixtures live in temporary directories. Archives are read only."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import handoff_validator as hv

SHARED = Path.home() / "Downloads" / "AI_Agent_Shared"
NAME = "20261229-2144-phoenix-交接.md"
BODY = """# 验收
- 数据分级：internal
- 边界：禁写密钥
## 目标
核对计数
## 背景（必要上下文）
历史记录不一致
## 交付形式
测试摘要
## 结果（执行方完成后填写）
"""
RESULT = "复测通过，重复记录从两条降至零。"
YAML = """---
task_id: abc123
hop: 2
route: { from: Codex, to: Claude }
goal: "验证归档 #1"
done_when:
  - 计数为零
inputs: [a.md, b.md]
deliverables:
  - path: report.md
    key_conclusion: 重复记录已清零
    evidence: '12 tests passed'
status: DONE # 已验证
open_items: []
next_action: 复核
data_level: internal
---
# 正文
"""


class ArchiveTests(unittest.TestCase):
    @unittest.skipUnless(SHARED.is_dir(), "本机没有共享目录")
    def test_history(self):
        reports = hv.validate_shared_dir(SHARED)
        history = {Path(r["path"]).name[:13]: r for r in reports
                   if Path(r["path"]).parent.name == "done"}
        for time in ("2018", "2052", "2114", "2124"):
            with self.subTest(time=time):
                r = history["20261229-" + time]
                print("\n历史回归", Path(r["path"]).name, r["status"], r["effective_data_class"],
                      *r["errors"], *r["warnings"], flush=True)
                self.assertEqual(r["errors"], [])
                if time == "2018":
                    self.assertEqual(r["status"], "WARN")
                    self.assertIn("缺少数据分级", str(r["warnings"]))
                    self.assertEqual(r["effective_data_class"], "sensitive")
                else:
                    self.assertEqual((r["status"], r["effective_data_class"]), ("PASS", "internal"))


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for stage in hv.STAGES:
            (self.root / "tasks" / stage).mkdir(parents=True)
        self.file = self.root / "tasks" / "done" / NAME
        self.contract = self.root / "contract.md"

    def check(self, text, status="FAIL", path=None, **kwargs):
        path = path or self.file
        path.write_text(text, encoding="utf-8")
        report = hv.validate_task_file(path, **kwargs)
        self.assertEqual(report["status"], status, report)
        return report

    def test_empty_and_placeholders(self):
        for result in ("", "（待填写）", "（待 Phoenix 填写）", "（待 Antigravity 填写）",
                       "- TODO", "TBD", "<!-- 已验证三次 -->", "（待填写）\n- 领取：Codex（2026-12-29 21:47）",
                       "## 附录\n" + RESULT):
            with self.subTest(result=result):
                self.assertIn("实质结论", str(self.check(BODY + result)["errors"]))

    def test_pointers(self):
        for result in ("详见 results/xxx.md", "已完成", "见某文件", "已完成，详见附件",
                       "[报告](results/x.md)", "结果：已完成。\n- 详见 x.md", "results/x.md",
                       "文件路径：results/x.md", "已完成 详见结果文件", "已完成，结果见 results/x.md"):
            with self.subTest(result=result):
                self.check(BODY + result)
        self.check(BODY + RESULT + " 详见 results/x.md", "PASS")

    def test_done_rejects_every_nonzero_or_unqualified_failure(self):
        message = "结果/证据包含失败或报错，禁止判为已完成"
        for proof in ("0 passed, 3 failed", "24/24 FAIL", "10 failed", "0 failed, 1 error",
                      "0 failures / 2 errors", "3 failed 0 errors", "3项失败", "失败 01",
                      "未通过 2 项", "无失败，仍有报错", "24/24 PASS\n~~~\n1 error\n~~~"):
            with self.subTest(proof=proof):
                self.assertIn(message, self.check(BODY + proof)["errors"])
                if "\n" not in proof:
                    report = self.charter(YAML.replace("12 tests passed", proof))
                    self.assertIn(message, report["errors"])
        self.assertIn(message, self.charter(YAML.replace("hop: 2", "hop: 2\nevidence: 1 error"))["errors"])
        block = YAML.replace("'12 tests passed'", "|\n      24 tests passed\n      1 failure")
        self.assertIn(message, self.charter(block)["errors"])
        self.check(BODY + "3 failed", "PASS", self.root / "tasks/inbox" / NAME)
        self.charter(YAML.replace("DONE", "PARTIAL").replace("12 tests passed", "3 failed"), "PASS")

    def test_done_accepts_explicit_zero_counts_only(self):
        for proof in ("49/49 PASS, 0 failed", "0 failure / 0 error", "0 failures, 0 errors",
                      "失败 0", "0 项失败", "0个失败", "无失败", "零失败", "0报错", "无报错",
                      "0 项未通过，失败：0，报错 0"):
            with self.subTest(proof=proof):
                self.check(BODY + proof, "PASS")
                self.charter(YAML.replace("12 tests passed", proof), "PASS")

    def test_mission_state_names_do_not_mask_actual_failures(self):
        from unittest.mock import patch
        import hashlib

        summary = BODY + "区分 `running / error / completed`，检测到 `0` 失败请求"
        self.check(summary)
        digest = hashlib.sha256(summary.encode()).hexdigest()
        with patch.dict(hv.ARCHIVE_FINDINGS, {digest: set()}):
            self.assertTrue(self.check(summary, "PASS")["notes"])
            self.check(summary + "，3 failed")
        for actual in ("`error`", "`3` failed", "24/24 `FAIL`", "1 个失败"):
            with self.subTest(actual=actual):
                failed = summary + "，" + actual
                digest = hashlib.sha256(failed.encode()).hexdigest()
                with patch.dict(hv.ARCHIVE_FINDINGS, {digest: set()}):
                    report = self.check(failed)
                    self.assertIn("结果/证据包含失败或报错，禁止判为已完成", report["errors"])

    def test_required_sections(self):
        for field in ("- 边界：禁写密钥", "## 交付形式", "## 目标", "## 背景（必要上下文）", "## 结果（执行方完成后填写）"):
            with self.subTest(field=field):
                self.check(BODY.replace(field, "") + RESULT)
        self.check(BODY.replace("- 边界：", "## 边界\n") + RESULT, "PASS")
        self.check(BODY.replace("## 目标", "```\n## 目标\n```") + RESULT)

    def test_filename(self):
        for name in ("bad_name.md", "20261399-9999-phoenix-x.md", "20260229-1300-yuu-x.md",
                     "20261229-2460-codex-x.md", "20261229-1100-unknown-x.md"):
            self.assertIn("命名", str(self.check(BODY + RESULT, path=self.file.with_name(name))["errors"]))

    def test_duplicate(self):
        self.check(BODY + RESULT, "PASS")
        self.check(BODY, "PASS", self.root / "tasks/inbox" / NAME)
        reports = hv.validate_shared_dir(self.root)
        self.assertEqual(len(reports), 2)
        for r in reports:
            self.assertEqual(r["status"], "FAIL")
            self.assertIn("重复流转", str(r["errors"]))

    def test_duplicate_after_renaming_across_stages_only(self):
        self.check(BODY + RESULT, "PASS")
        inbox = self.root / "tasks/inbox"
        doing = self.root / "tasks/doing"
        self.check(BODY, "PASS", inbox / NAME.replace("交接", "新标题"))
        self.check(BODY, "WARN", doing / NAME.replace("交接", "再次改名"))
        self.check(BODY, "PASS", inbox / NAME.replace("phoenix", "codex"))
        self.check(BODY, "PASS", inbox / NAME.replace("2144", "2145"))
        self.check(BODY, "PASS", inbox / NAME.replace("2144", "2145").replace("交接", "同阶段"))
        reports = hv.validate_shared_dir(self.root)
        self.assertEqual(len(reports), 6)
        for report in reports:
            if Path(report["path"]).name.startswith("20261229-2144-phoenix-"):
                self.assertEqual(report["status"], "FAIL")
                self.assertEqual(sum("重复流转" in e for e in report["errors"]), 1)
            else:
                self.assertEqual(report["status"], "PASS")

    def test_doing(self):
        path = self.root / "tasks/doing" / NAME
        self.assertEqual(len(self.check(BODY, "WARN", path)["warnings"]), 2)
        self.check(BODY + "- 领取：Codex（2026-12-29 21:47 Asia/Shanghai）", "PASS", path)
        self.check(BODY + "- 领取者：Codex\n- 领取时间：2026-13-30 21:47", "WARN", path)

    def test_privacy_and_redaction(self):
        policy = BODY.replace("禁写密钥", "密钥与飞书/微信原文不进共享文件夹。") + RESULT
        self.check(policy, "PASS")
        for sample in ("13800138000", "sk-live1234567890", "[飞书] 张三 09:00:", "【微信】甲 10:00: 文本",
                       "110101199001011234", "公司文件原文：内容", "token=abc", "甲 09:00: 文本\n乙 09:03: 回复"):
            with self.subTest(category=sample[:2]):
                report = self.check(policy + sample)
                self.assertIn("隐私红线", str(report["errors"]))
                self.assertNotIn(sample, str(report))
                self.assertEqual(report["effective_data_class"], "sensitive")
        self.check(policy + "密钥：abcde12345")

    def test_privacy_redaction_cannot_hide_chat(self):
        for sample in ("把预算砍到五十万（张三 2026-12-29 09:00）\n同意，下午发（李四 2026-12-29 09:03）",
                       "张三 2026-12-29 09:00 批准：调整预算",
                       "张三 2026-12-29 09:00 批准：调整预算\n李四 2026-12-29 09:03 批准：同意",
                       "禁止上传飞书原文 张三说预算砍半", "密钥与飞书/微信原文不进共享文件夹。"):
            for section in ("目标", "背景", "结果"):
                with self.subTest(section=section):
                    lines = BODY.splitlines()
                    index = next(i for i, line in enumerate(lines) if line.startswith("## " + section))
                    lines.insert(index + 1, sample)
                    body = "\n".join(lines) + "\n"
                    report = self.check(body + RESULT)
                    self.assertIn("隐私红线", str(report["errors"]))
                    for line in sample.splitlines():
                        self.assertNotIn(line, str(report))
        self.check(BODY.replace("禁写密钥", "禁止上传飞书原文。") + RESULT, "PASS")
        # B2: boundary disguise after policy phrase with space + body MUST fail in both header and ## 边界 section
        self.check(BODY.replace("禁写密钥", "禁止上传飞书原文 张三说预算砍半，李四说下午发") + RESULT)
        self.check(BODY.replace("- 边界：禁写密钥", "## 边界\n禁止上传飞书原文 张三说预算砍半，李四说下午发") + RESULT)

        for prefix in ("<!--\n## 边界\n-->\n", "```\n## 边界\n```\n"):
            self.check(BODY + RESULT + "\n" + prefix + "禁止上传飞书原文 张三说预算砍半")

    def test_credential_variants(self):
        for sample in ("飞书机器人密钥（生产）：a1B2c3D4e5F6", "密\u200b钥：a1B2c3D4e5F6",
                       "App 密钥为 a1B2c3D4e5F6", "凭据：a1B2c3D4e5F6",
                       "令牌是 a1B2c3D4e5F6", "ＳＥＣＲＥＴ（prod）＝a1B2c3D4e5F6",
                       "私钥：AbCdEf123456", "授权码：AbCdEf123456"):
            report = self.check(BODY + RESULT + sample)
            self.assertIn("隐私红线", str(report["errors"]))
            self.assertNotIn("a1B2c3D4e5F6", str(report))
            self.assertNotIn("AbCdEf123456", str(report))
        self.check(BODY + RESULT + "不写入密钥与原始对话全文", "PASS")

    def test_filename_privacy(self):
        for number in ("13800138000", "110101199001011234", "密\u200b钥为a1B2c3D4e5F6"):
            path = self.file.with_name(NAME.replace("交接", "张三" + number))
            report = self.check(BODY + RESULT, path=path)
            self.assertEqual(report["path"], str(path.parent / "〈已隐藏〉"))
            self.assertNotIn(number, str(report))
            for flags in ([], ["--json"]):
                run = subprocess.run([sys.executable, hv.__file__, "--file", str(path), *flags],
                                     capture_output=True, text=True, timeout=10)
                self.assertEqual(run.returncode, 1)
                self.assertIn("〈已隐藏〉", run.stdout)
                self.assertNotIn(number, run.stdout + run.stderr)
            self.assertNotIn(number, str(hv.validate_shared_dir(self.root)))

    def test_contract_fake_done(self):
        # B1: Standard short actor names & short action MUST pass
        self.charter(YAML, "PASS")
        self.charter(YAML.replace("{ from: Codex, to: Claude }", "{ from: Kimi, to: 豆包 }"), "PASS")
        self.charter(YAML.replace("{ from: Codex, to: Claude }", "{ from: Gemini, to: Codex }"), "PASS")
        for old, new in (("{ from: Codex, to: Claude }", "Gemini -> Codex"),
                         ("Codex", "TODO"), ("Claude", "TBD"),
                         ("\n  - 计数为零", " [TBD]"), ("\n  - 计数为零", " [计数为零, TODO]"),
                         ('"验证归档 #1"', "TBD"), ("next_action: 复核", "next_action: TODO"),
                         ("hop: 2", "hop: 0"), ("hop: 2", "hop: '2'"),
                         ("12 tests passed", "通过"), ("12 tests passed", "PASS"),
                         ("12 tests passed", "所有记录均已归档"), ("12 tests passed", "results/run24.log")):
            with self.subTest(new=new):
                self.charter(YAML.replace(old, new))
        for result in ("| 项目 | 结果 |\n|---|---|", "### 结论", "###### 复核了全部归档条目",
                       "详细检查项目 | 验证结果\n:---|---:", "pass passed success ok了",
                       "已修复，已验证，符合预期", "已处理", "正常", "略", "检查了归档"):
            self.check(BODY + result)
        for proof in ("24/24 PASS", "0.106s", "3 项", "pytest", "exit=0", "PASS test_archive",
                      "report.md 重复记录已清零"):
            self.charter(YAML.replace("12 tests passed", proof), "PASS")
        for status in ("BLOCKED", "NEEDS_DECISION"):
            data = YAML.replace("DONE", status)
            self.charter(data)
            self.charter(data.replace("open_items: []", "open_items: [TODO]"))
            self.charter(data.replace("open_items: []", "open_items: [需要确认归档权限]"), "PASS")

    def test_bare_numbers_dates_and_symbols_are_not_proof(self):
        for proof in ("123", "0", "2026", "100%", "12/12", "24/24", "2026-12-30",
                      "2026年", "2026年12月", "12月30日", "2026年12月30日 12时54分",
                      "2026年12月30日", "2026-12-30T12:54:00Z", "12:54", "１２３％",
                      "---", "✅", "-1.25", "结果：123", "已完成 100%", "report.md 12/12"):
            with self.subTest(proof=proof):
                self.assertIn("实质结论", str(self.check(BODY + proof)["errors"]))
                report = self.charter(YAML.replace("12 tests passed", proof))
                self.assertIn("evidence", str(report["errors"]))
        self.check(BODY + "123\n100%\n---")
        self.charter(YAML.replace("hop: 2", "hop: 2\nevidence: '100%'"))
        for proof in ("12 tests passed", "24/24 PASS", "pytest 0.1s", "exit=0",
                      "report.md 重复记录已清零", "2026-12-30 12 tests passed"):
            with self.subTest(proof=proof):
                self.check(BODY + proof, "PASS")
                self.charter(YAML.replace("12 tests passed", proof), "PASS")

    def test_yaml_block_scalars_preserve_hashes_and_fold_only_when_requested(self):
        for style, separator in (("|", "\n"), (">", " "), ("|-", "\n"), (">-", " ")):
            with self.subTest(style=style):
                block = (f"evidence: {style} # 此处是注释\n"
                         "      pytest #1\n      # 完整行\n      - 12 tests passed #2")
                data = YAML.replace("evidence: '12 tests passed'", block)
                parsed = hv._yaml(data)
                expected = separator.join(("pytest #1", "# 完整行", "- 12 tests passed #2"))
                self.assertEqual(parsed["deliverables"][0]["evidence"],
                                 expected + ("" if style.endswith("-") else "\n"))
                self.assertEqual(parsed["status"], "DONE")
                self.charter(data, "PASS")
        data = YAML.replace('"验证归档 #1"', ">-\n  验证归档 #1\n  复核结果\n\n  保留分段")
        self.assertEqual(hv._yaml(data)["goal"], "验证归档 #1 复核结果\n保留分段")
        self.charter(data, "PASS")
        self.charter(YAML.replace("'12 tests passed'", "|\n      123\n      100%"))

    def test_yaml_numeric_identifiers_preserve_original_spelling(self):
        for raw in ("12345678", "1e123456", "00001234", "0", "123456"):
            with self.subTest(raw=raw):
                data = YAML.replace("abc123", raw).replace("hop: 2", f"id: {raw}\nhop: 2")
                data = data.replace("  - path: report.md", f"  - id: {raw}\n    path: report.md")
                fields = hv._yaml(data)
                self.assertEqual(fields["task_id"], raw)
                self.assertEqual(fields["id"], raw)
                self.assertEqual(fields["deliverables"][0]["id"], raw)
                self.assertEqual(hv._yaml(data.replace("from: Codex", f"id: {raw}"))["route"]["id"], raw)
                self.assertIs(type(fields["hop"]), int)
                self.charter(data, "PASS")

    def test_yaml_rejects_wrong_field_types(self):
        for key, original in (("task_id", "abc123"), ("goal", '"验证归档 #1"'), ("status", "DONE"),
                              ("next_action", "复核"), ("evidence", "'12 tests passed'")):
            invalid = ("{value: text}", "[12 tests passed]", "true", "False", "null")
            for raw in invalid if key == "task_id" else invalid + ("123456", "0", "1e123456"):
                with self.subTest(key=key, raw=raw):
                    report = self.charter(YAML.replace(original, raw))
                    self.assertIn(key, str(report["errors"]))
        for raw in ("{text: abc}", "[abc]", "false", "null"):
            report = self.charter(YAML.replace("hop: 2", f"id: {raw}\nhop: 2"))
            self.assertIn("id 必须", str(report["errors"]))
        for key, original in (("done_when", "done_when:\n  - 计数为零"), ("open_items", "open_items: []"),
                              ("artifacts", "inputs: [a.md, b.md]")):
            for raw in ("report.md", "{path: report.md}", "[[计数为零]]", "[计数为零, {path: report.md}]",
                        "\n  - path: report.md"):
                with self.subTest(key=key, raw=raw):
                    value = f"{key}: {raw}"
                    if key == "artifacts":
                        value += "\n" + original
                    report = self.charter(YAML.replace(original, value))
                    self.assertIn(key, str(report["errors"]))
        self.charter(YAML.replace("    key_conclusion:", "    artifacts: [[report.md]]\n    key_conclusion:"))
        self.charter(YAML.replace("open_items: []", "open_items:\n  - - 需要确认归档权限"))
        self.charter(YAML.replace("abc123", "'123'").replace("hop: 2", "artifacts: [report.md]\nhop: 2"), "PASS")
        self.charter(YAML.replace("DONE", "PARTIAL").replace("'12 tests passed'", "[pytest]"))

    def test_archive_findings_require_exact_content(self):
        from unittest.mock import patch
        import hashlib

        body = BODY + RESULT + "禁止上传飞书原文。"
        digest = hashlib.sha256(body.encode()).hexdigest()
        with patch.dict(hv.ARCHIVE_FINDINGS, {digest: {"聊天原文"}}):
            self.check(body, "PASS")
            self.check(body + "追加文字")
            self.check(body, path=self.root / "tasks/inbox" / NAME)

    def test_file_size_limit(self):
        content = BODY + RESULT + "\n"
        content += " " * (1024 * 1024 - len(content.encode()))
        self.check(content, "PASS")
        self.assertIn("上限", str(self.check(content + " ")["errors"]))

    def test_level(self):
        body = BODY.replace("- 数据分级：internal", "") + RESULT
        self.assertEqual(self.check(body, "WARN")["effective_data_class"], "sensitive")
        self.check(body, strict=True)
        self.check(BODY.replace("internal", "private") + RESULT)
        self.check(BODY + RESULT + "\ndata_class: public")

    def test_paths(self):
        target = self.root / "outside.md"
        target.write_text(BODY + RESULT)
        self.file.symlink_to(target)
        self.assertEqual(hv.validate_shared_dir(self.root)[0]["status"], "FAIL")
        alias = self.root / "link"
        alias.symlink_to(self.root, target_is_directory=True)
        for path in (alias / "outside.md", self.root / "tasks/../outside.md"):
            self.assertIn("遍历", str(hv.validate_charter_handoff(path)["errors"]))
        self.assertTrue(all(r["errors"] for r in hv.validate_shared_dir(alias)))

    def charter(self, data, expected="FAIL"):
        self.contract.write_text(data, encoding="utf-8")
        r = hv.validate_charter_handoff(self.contract)
        self.assertEqual(r["status"], expected, r)
        return r

    def test_contract(self):
        self.charter(YAML, "PASS")
        self.charter(YAML.replace("abc123", "task-001"), "PASS")
        self.charter(YAML.replace("abc123", "task-001") + "\nsk-live1234567890")
        self.charter(YAML.replace("    evidence: '12 tests passed'", "    evidence:\n      - 12 tests passed"))
        self.charter(YAML.replace("    evidence: '12 tests passed'", "    evidence: |\n      12 tests passed"), "PASS")
        for old, new in (("    evidence: '12 tests passed'", ""), ("12 tests passed", "TBD"),
                         ("重复记录已清零", "详见 report.md"), ("DONE", "OK"), ("internal", "secret"),
                         ("hop: 2", ""), ("open_items: []", ""), ("hop: 2", "hop: 1\nhop: 2"),
                         ("# 正文", "13800138000"), ("---\n#", "#"), ("status:", "  - path: missing.md\nstatus:")):
            with self.subTest(old=old, new=new):
                self.charter(YAML.replace(old, new))

    def cli(self, path, code, *args):
        run = subprocess.run([sys.executable, hv.__file__, "--file", str(path), "--json", *args],
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, code, run.stderr)
        return json.loads(run.stdout)["files"][0]["status"]

    def test_cli(self):
        self.check(BODY + RESULT, "PASS")
        self.assertEqual(self.cli(self.file, 0), "PASS")
        self.check(BODY)
        self.assertEqual(self.cli(self.file, 1, "--mode", "protocol"), "FAIL")
        self.check(BODY.replace("- 数据分级：internal", "") + RESULT, "WARN")
        self.assertEqual(self.cli(self.file, 0), "WARN")
        self.assertEqual(self.cli(self.file, 1, "--strict"), "FAIL")
        self.charter(YAML, "PASS")
        self.assertEqual(self.cli(self.contract, 0), "PASS")


if __name__ == "__main__":
    unittest.main()
