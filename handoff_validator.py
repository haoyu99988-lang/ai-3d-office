"""Read-only protocol and charter checks. Reports never include body excerpts.

Charter YAML subset: indented mappings/sequences, inline maps/lists, plain
and quoted strings and simple |/> blocks. No tags, aliases or merge keys.
"""
import argparse
import hashlib
import json
import os
import re
import stat
import unicodedata
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from p0_core import (
    CREDENTIAL_ASSIGNMENT, MAX_BYTES, VALID_DATA_CLASSES, _BUSINESS_REASON, parse_task_data_class, scan_sensitive_content,
)

STAGES = ("inbox", "doing", "done")
NAME = re.compile(r"([0-9]{8}-[0-9]{4})-(phoenix|antigravity|yuu|office|codex|claude)-([^/\\\x00-\x1f]+)\.md")
LEVEL = re.compile(r"^(?:[-*] *)?(?:数据分级|分级|data_class|data_level)\s*[:：=]\s*(.*)$")
CLAIM = re.compile(r"^(?:[-*] *)?领取(者|人|时间)?\s*[:：]\s*(.*)$")


def _report(path):
    return dict(path=str(path), errors=[], warnings=[], notes=[], effective_data_class="sensitive")


def _finish(report, strict):
    if strict:
        report["errors"].extend("严格模式：" + w for w in report["warnings"])
        report["warnings"].clear()
    report["status"] = "FAIL" if report["errors"] else "WARN" if report["warnings"] else "PASS"
    return report


@contextmanager
def _open_path(path, directory=False):
    """Anchor every lookup to an open directory, including the last component."""
    if ".." in path.parts:
        raise ValueError("拒绝目录遍历")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path.anchor or ".", flags | os.O_DIRECTORY)
    try:
        parts = path.parts[bool(path.anchor):]
        for i, part in enumerate(parts):
            folder = directory or i < len(parts) - 1
            child = os.open(part, flags | (os.O_DIRECTORY if folder else 0), dir_fd=fd)
            os.close(fd)
            fd = child
        if not directory and not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("非普通文件")
        yield fd
    finally:
        os.close(fd)


POLICY = re.compile(
    r"密钥与飞书/微信原文不进共享文件夹|不含任何密钥、飞书原文或个人(?:隐私|敏感信息)|"
    r"飞书/微信与公司文件原文、(?:学生与员工)?个人数据、密钥绝不进共享文件夹或云端上下文|"
    r"禁(?:止)?(?:写入?|放入|上传)(?:公司(?:文件)?原文|飞书原文|微信原文)(?=\s*(?:[。；;，,、）)]|$))")
ADMIN_TIME = re.compile(
    r"^((?:[-*] *)?(?:(?:领取(?:者|人|时间)?|截止|批准|数据分级|分级|data_class|data_level)"
    r" *: *[^:\n]{0,48}?|Yuu 已于 (?=\d{4}-\d\d-\d\d \d\d:\d\d 批准)))\d{4}-\d\d-\d\d \d\d:\d\d")
APPROVAL_CHAT = re.compile(
    r"(?m)^[ \t]*(?:[-*>] *)?[^\s:]{1,24}[ \t]+\d{4}-\d\d-\d\d \d\d:\d\d[ \t]+批准[ \t]*:")
# Reviewed false positives in immutable December archives (schedules, policy
# quotations, filter examples). Never exempt a changed body or a new finding.
ARCHIVE_FINDINGS = {
    "669721228aac5a97231603167f93987fb4e505a9dd6fbdc9424b5cf0aa100a20": {"聊天原文", "多行聊天记录"},
    "d0abbc79234736994d27fc19e7d4be4710fba1589426e0d1618f596f383bf468": {"公司原文或主数据"},
    "36f72e2210277411fd39d0c6d10bf5c51f9b3edfd660d61f0e7d042f6b877e67": {"聊天原文", "多行聊天记录"},
}


def _normalize(text):
    return re.sub(r"[\u200b-\u200f\ufeff]", "", unicodedata.normalize("NFKC", text))


def _policy_scan_text(text):
    header, boundary = True, False
    fence = None
    lines = []
    prefix, marker, rest = text.partition("<!--")
    for line in prefix.splitlines():
        label = line.strip().replace("**", "")
        if fence:
            if re.fullmatch(fence[0] + "{%d,}" % len(fence), label):
                fence = None
            lines.append(line)
            continue
        if start := re.match(r"`{3,}|~{3,}", label):
            fence = start[0]
            lines.append(line)
            continue
        if re.match(r"^#{2,6}\s", label):
            header = False
            boundary = bool(re.fullmatch(r"##\s+边界\s*(?:\(.*\))?:?", label))
        elif label.startswith("# "):
            boundary = False
        if boundary or (header and (LEVEL.match(label) or re.match(r"^-\s*边界\s*:", label))):
            line = POLICY.sub("隐私规则", line)
        if header:
            line = ADMIN_TIME.sub(r"\1时间", line, count=1)
        lines.append(line)
    # Comments can split or hide headings. Scan the ambiguous suffix unchanged.
    if marker:
        lines.append(marker + rest)
    return "\n".join(lines)


def _privacy(text, report, *, filename=False, archive_digest=None, protocol=True):
    raw = scan_sensitive_content(text)
    normalized = _normalize(text)
    if CREDENTIAL_ASSIGNMENT.search(normalized):
        report["errors"].append("隐私红线，停止解析：凭据赋值")
        return False
    if APPROVAL_CHAT.search(normalized):
        report["errors"].append("隐私红线，停止解析：带时间的聊天原文")
        return False
    if not raw["blocked"]:
        return True
    if filename:
        report["errors"].append("隐私红线，文件名含敏感信息")
        return False
    if {"个人联系方式或证件", "人员明细"}.intersection(raw["reasons"]):
        report["errors"].append("隐私红线，停止解析：个人信息")
        return False
    # P0's unanchored sk- also matches the suffix of a numeric task ID.
    clean = re.sub(r"(?im)^(task_id:[ \t]*['\"]?ta)sk-(?=[0-9]{1,10}['\"]?[ \t]*$)",
                   r"\1sk_", normalized)
    if protocol:
        clean = _policy_scan_text(clean)
    checked = scan_sensitive_content(clean)
    if checked["blocked"]:
        findings = set(checked["reasons"]) - {_BUSINESS_REASON}
        if findings == ARCHIVE_FINDINGS.get(archive_digest):
            report["notes"].append("历史归档内容指纹一致，已核对误报：" + "、".join(checked["reasons"]))
            return True
        report["errors"].append("隐私红线，停止解析：" + "、".join(checked["reasons"]))
        return False
    report["notes"].append("元数据、边界规则或任务编号复扫通过：" + "、".join(raw["reasons"]))
    return True


def _valid_name(name):
    match = NAME.fullmatch(name)
    if not match or not re.search(r"[^\W_]", match[3]):
        return False
    try:
        datetime.strptime(match[1], "%Y%m%d-%H%M")
        return True
    except ValueError:
        return False


POINTER = re.compile(
    r"\[[^\]\n]*\]\([^)]*\)|(?:https?://|file:|results/|\./|(?<!\d)/)[^\s,。;、]+|"
    r"[\w.-]+\.(?:md|txt|pdf|log|json|py|csv|xlsx|html|zip)\b", re.I)
STOP = re.compile(
    r"待定|暂无|未填写|tbd|todo|done|completed?|ok了?|pending|none|null|"
    r"(?:任务|工作)?已?(?:全部)?完成|已提交|已交付|详见|报告|附件|文件|"
    r"pass(?:ed)?|success|成功|通过|完毕|已处理|已修复|已解决|已验证|正常|无异常|没问题|符合预期|同上|如题|略",
    re.I)
DATE_STAMP = re.compile(
    r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}日?|(?:\d{2,4}年)?\d{1,2}月(?:\d{1,2}[日号])?|\d{4}年)"
    r"(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"
    r"| *\d{1,2}[时点](?:\d{1,2}分)?(?:\d{1,2}秒)?)?")
_FAILURE_WORD = r"(?:\b(?:fail(?:ed|ure|ures)?|errors?)\b|失败|未通过|报错)"
_FAILURE_COUNT = re.compile(
    rf"(?<![\d.])(?P<before>\d+|无|零)[ \t]*(?:[项个条次][ \t]*)?{_FAILURE_WORD}"
    rf"|{_FAILURE_WORD}(?:[ \t]*(?:[:=为][ \t]*)?(?P<after>0|零)(?!\d|\.\d))?", re.I)
_FAILURE_ERROR = "结果/证据包含失败或报错，禁止判为已完成"
# Only a fingerprint-verified archive may refer to the literal `error` state
# in an inline enumeration. All other occurrences are checked independently.
_MISSION_STATE = r"(?:pending|running|waiting_handoff|completed|partial_failed|error)"
_STATE_ENUM = re.compile(rf"(?:区分|状态枚举)[ \t]*`{_MISSION_STATE}(?:[ \t]*/[ \t]*{_MISSION_STATE}){{2,}}`")


def _has_failure(value):
    # Consume each count with its own finding. A zero elsewhere in a test
    # summary cannot excuse a nonzero count or an unqualified FAIL.
    text = _normalize(value).replace("**", "").replace("`", " ")
    for match in _FAILURE_COUNT.finditer(text):
        if (match["before"] or match["after"]) not in ("0", "无", "零"):
            return True
    return False


def _assertions(value):
    lines = re.sub(r"<!--[\s\S]*?(?:-->|$)", "", _normalize(value)).splitlines()
    separator = re.compile(r"\|?[\s:-]+\|[\s|:-]*")
    for i, line in enumerate(lines):
        line = line.strip()
        if re.match(r"^#{1,6}\s", line) or separator.fullmatch(line):
            continue
        if "|" in line and i + 1 < len(lines) and separator.fullmatch(lines[i+1].strip()):
            continue
        line = re.sub(r"^(?:[-*+>]|\d+[.)、])\s+", "", line)
        line = re.sub(r"^(?:状态|结论|结果|产出物?|交付物|证据|报告|附件|详情|文件路径|文件|链接|路径|已完成项)\s*:", "", line).strip()
        if re.match(r"^(?:领取|完成时间|执行者|数据分级|data_level|data_class|分级)", line):
            continue
        if re.match(r"^(?:已完成\s*[(：:]?\s*)?(?:具体|详情|详细|结果|报告|文件|结论|证据)*"
                    r"(?:请?参?见|详见|请?查看|参考|参阅|see\b|refer to\b)", line, re.I):
            continue
        content = POINTER.sub("", line)
        content = DATE_STAMP.sub("", content)
        compact = re.sub(r"[\W_]+", "", content)
        if re.match(r"待.*(?:填|补充|完成|处理)", compact):
            continue
        yield line, content, STOP.sub("", compact)


def _substantive(value, *, evidence=False):
    if isinstance(value, list):
        return any(_substantive(v, evidence=evidence) for v in value)
    if not isinstance(value, str):
        return False
    for line, content, core in _assertions(value):
        # STOP removes PASS by itself, but a measured result like "24/24 PASS"
        # is meaningful. Bare numbers, ratios, dates and punctuation are not.
        if not any(c.isalpha() for c in core) and not re.search(r"\bpass(?:ed)?\b|通过", content, re.I):
            continue
        if re.search(r"\d|[零一二三四五六七八九十百千万两]+(?:项|次|条|个|份|秒)|为零|[无零](?:失败|未通过|报错)", core):
            return True
        if evidence and re.search(r"\b(?:unittest|pytest|test_\w+)\b|\bPASS\s+[\w.]*test\w+", content, re.I):
            return True
        if len(core) >= 6 and (not evidence or POINTER.search(line)):
            return True
    return False


def _protocol(path, text, stage, r, *, archive_digest=None):
    errors = r["errors"]
    if not _valid_name(path.name):
        errors.append("命名违规，需合法 YYYYMMDD-HHMM-发起方-标题.md")
    parent = path.parent.name
    if stage is None:
        stage = parent if parent in STAGES else "inbox"
    if stage not in STAGES or (parent in STAGES and parent != stage):
        errors.append("流转阶段非法或与目录不符")
    sections = defaultdict(list)
    result_lines = []
    levels, owners, times = [], [], []
    current = fence = None
    header = True
    for line in re.sub(r"<!--[\s\S]*?(?:-->|$)", "", text).splitlines():
        line = line.strip().replace("**", "")
        # Fenced logs cannot prove completion, but can contradict a PASS.
        if current == "结果" and (fence or not re.match(r"^#{1,2}\s", line)):
            result_lines.append(line)
        if fence:
            if re.fullmatch(fence[0] + "{%d,}" % len(fence), line):
                fence = None
            continue
        marker = re.match(r"`{3,}|~{3,}", line)
        if marker:
            fence = marker[0]
            continue
        if re.match(r"^#{1,2}\s", line):
            current = None
            if line.startswith("##"):
                header = False
                match = re.fullmatch(r"##\s+(目标|背景|边界|交付形式|结果)\s*(?:[（(].*[）)])?[:：]?", line)
                if match:
                    current = match[1]
                    sections.setdefault(current, [])
            continue
        if header and (match := re.match(r"^-\s*边界\s*[:：]\s*(.+)", line)):
            sections["边界"].append(match[1])
        elif match := LEVEL.match(line):
            levels.append(parse_task_data_class(match[1]))
        elif match := CLAIM.match(line):
            owner = re.split(r"[（(]|\d{4}-\d\d-\d\d", match[2])[0]
            if (match[1] != "时间" and re.search(r"[A-Za-z\u4e00-\u9fff]", owner)
                    and (_substantive(owner) or owner.strip().lower() in ("codex", "yuu"))):
                owners.append(owner)
            times.extend(re.findall(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d", match[2]))
        elif current and line:
            sections[current].append(line)
    for key in ("目标", "背景", "边界", "交付形式", "结果"):
        if key not in sections or (key != "结果" and not sections[key]):
            errors.append("缺少或空白段：" + key)
    if stage == "done":
        result = "\n".join(result_lines)
        if archive_digest in ARCHIVE_FINDINGS and _STATE_ENUM.search(result):
            result = _STATE_ENUM.sub(" ", result)
            r["notes"].append("历史归档内容指纹一致，行内任务状态枚举不计作失败证据")
        if _has_failure(result):
            errors.append(_FAILURE_ERROR)
        if not _substantive("\n".join(sections.get("结果", []))):
            errors.append("结果为空、占位或仅有指针，缺少实质结论")
    if stage == "doing":
        if not owners:
            r["warnings"].append("缺少领取者")
        if not any(_timestamp(t) for t in times):
            r["warnings"].append("缺少合法领取时间")
    if not levels:
        r["warnings"].append("缺少数据分级，按 sensitive 处理")
    elif len(levels) != 1 or levels[0] not in VALID_DATA_CLASSES:
        errors.append("数据分级非法或重复，按 sensitive 处理")
    else:
        r["effective_data_class"] = levels[0]


def _timestamp(value):
    try:
        datetime.fromisoformat(value)
        return True
    except ValueError:
        return False


def _split_flow(value):
    start = depth = 0
    quote = None
    escaped = False
    for i, char in enumerate(value):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        elif char == "," and depth == 0:
            yield value[start:i].strip()
            start = i + 1
    if quote or depth:
        raise ValueError
    if value[start:].strip():
        yield value[start:].strip()


def _pair(line, mapping):
    key, sep, value = line.partition(":")
    key = key.strip()
    if not sep or not re.fullmatch(r"[\w.-]+", key) or key in mapping:
        raise ValueError
    return key, value.strip()


def _scalar(value, key=None):
    if value.startswith("[") and value.endswith("]"):
        return [_scalar(v) for v in _split_flow(value[1:-1])]
    if value.startswith("{") and value.endswith("}"):
        result = {}
        for item in _split_flow(value[1:-1]):
            key, v = _pair(item, result)
            result[key] = _scalar(v, key)
        return result
    if value.startswith('"'):
        return json.loads(value)
    if re.fullmatch(r"'(?:[^']|'')*'", value):
        return value[1:-1].replace("''", "'")
    if not value or value[0] in "'[{]}!&*|>" or value.startswith("- ") or ": " in value:
        raise ValueError
    if value.lower() in ("null", "~"):
        return None
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    if key in ("task_id", "id"):
        return value
    if re.fullmatch(r"[+-]?[0-9](?:_?[0-9])*", value):
        return int(value)
    if re.fullmatch(r"[+-]?0(?:x[0-9a-f]+|o[0-7]+|b[01]+)", value, re.I):
        return int(value, 0)
    if re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
        return float(value)
    return value


def _block_scalar(lines, pos, parent, style):
    """Consume the raw indented body before YAML comment or sequence parsing."""
    values = []
    indent = None
    while pos < len(lines):
        line = lines[pos]
        if not line.strip():
            values.append("")
        else:
            width = len(line) - len(line.lstrip(" "))
            if width <= parent:
                break
            if indent is None:
                indent = width
            if width < indent or "\x00" in line:
                raise ValueError
            values.append(line[indent:])
        pos += 1

    if style.startswith(">"):
        # Fold adjacent ordinary lines. Preserve blank lines and indented code.
        folded = []
        previous = None
        blanks = 0
        for line in values:
            if not line:
                blanks += 1
                continue
            if previous is None:
                separator = "\n" * blanks
            elif previous.startswith(" ") or line.startswith(" "):
                separator = "\n" * (blanks + 1)
            else:
                separator = "\n" * blanks if blanks else " "
            folded.extend((separator, line))
            previous, blanks = line, 0
        text = "".join(folded)
    else:
        text = "\n".join(values)
    text = text.rstrip("\n")
    if text and not style.endswith("-"):
        text += "\n"
    return text, pos


def _yaml(text):
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != "---":
        raise ValueError
    rows = []
    cursor = 1
    while cursor < len(lines):
        line = lines[cursor]
        cursor += 1
        if line.rstrip() == "---":
            break
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if "\t" in line or "\x00" in line:
            raise ValueError
        indent = len(line) - len(line.lstrip(" "))
        line = re.sub(r"""(?:'[^']*'|"(?:\\.|[^"\\])*")|\s+#.*""",
                      lambda m: "" if m[0].startswith(" ") else m[0], line.strip())
        scalar = None
        if line in ("- |", "- >", "- |-", "- >-"):
            scalar, cursor = _block_scalar(lines, cursor, indent, line[2:])
            line = "-"
        elif line.startswith("- "):
            rows.append((indent, "-", None))
            indent += len(line) - len(line[1:].lstrip())
            line = line[1:].lstrip()
        style = line.partition(":")[2].strip()
        if style in ("|", ">", "|-", ">-"):
            scalar, cursor = _block_scalar(lines, cursor, indent, style)
        rows.append((indent, line, scalar))
    else:
        raise ValueError

    pos = 0

    def block(indent):
        nonlocal pos
        sequence = rows[pos][1] == "-"
        result = [] if sequence else {}
        while pos < len(rows) and rows[pos][0] == indent:
            _, line, scalar = rows[pos]
            pos += 1
            if sequence:
                if line != "-":
                    raise ValueError
                raw = ""
            else:
                key, raw = _pair(line, result)
            nested = pos < len(rows) and rows[pos][0] > indent
            if scalar is not None:
                value = scalar
            elif raw:
                value = _scalar(raw, key)
            elif nested:
                child, first, _ = rows[pos]
                if sequence and first != "-" and not re.match(r"[\w.-]+:(?: |$)", first):
                    value = _scalar(first)
                    pos += 1
                else:
                    value = block(child)
            else:
                value = None
            if sequence:
                result.append(value)
            else:
                result[key] = value
        return result

    if not rows or rows[0][0] != 0:
        raise ValueError
    data = block(0)
    if pos != len(rows) or not isinstance(data, dict):
        raise ValueError
    return data


def _valid_actor(value):
    if not isinstance(value, str):
        return False
    cleaned = re.sub(r"[\W_]+", "", _normalize(value)).strip()
    if len(cleaned) < 2:
        return False
    if re.fullmatch(r"tbd|todo|none|null|待定|暂无|未填写|待填|待补充|未知", cleaned, re.I):
        return False
    return True


def _valid_short_action(value):
    if not isinstance(value, str):
        return False
    if _substantive(value):
        return True
    for _, _, core in _assertions(value):
        if len(core) >= 2:
            return True
    return False


def _check_fields(fields, errors, prefix="", *, done=False):
    for name in ("id", "task_id", "goal", "status", "next_action", "evidence", "key_conclusion"):
        if name in fields and not isinstance(fields[name], str):
            errors.append(f"{prefix}{name} 必须为文本")
    evidence = fields.get("evidence")
    if isinstance(evidence, str):
        if done and _has_failure(evidence) and _FAILURE_ERROR not in errors:
            errors.append(_FAILURE_ERROR)
        if not _substantive(evidence, evidence=True):
            errors.append(f"{prefix}evidence 缺少实质证据")
    for name in ("done_when", "artifacts", "open_items"):
        if name not in fields:
            continue
        values = fields[name]
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            errors.append(f"{prefix}{name} 必须为文本列表，禁止嵌套结构")


def _charter(text, r):
    try:
        data = _yaml(text)
    except (ValueError, RecursionError):
        r["errors"].append("YAML 前置区缺失、重复键、缩进错误或使用了不支持的语法")
        return
    errors = r["errors"]
    required = "task_id hop route goal done_when inputs deliverables status open_items next_action data_level"
    for key in required.split():
        if key not in data or (key not in ("inputs", "open_items", "deliverables") and not data[key]):
            errors.append("缺少或为空：" + key)
    done = data.get("status") == "DONE"
    _check_fields(data, errors, done=done)
    items = data.get("deliverables")
    if not isinstance(items, list):
        items = [items]
    for i, item in enumerate(items):
        if isinstance(item, dict):
            _check_fields(item, errors, f"deliverables[{i}].", done=done)
    if type(data.get("hop")) is not int or data["hop"] < 1:
        errors.append("hop 应为正整数")
    if not isinstance(data.get("task_id"), str) or not data["task_id"].strip():
        errors.append("task_id 必须是非空文本")
    if not isinstance(data.get("goal"), str) or not _substantive(data["goal"]):
        errors.append("goal 缺少实质内容")
    if not _valid_short_action(data.get("next_action")):
        errors.append("next_action 缺少实质内容")
    route = data.get("route")
    if not isinstance(route, dict) or not all(_valid_actor(route.get(k)) for k in ("from", "to")):
        errors.append("route 必须包含有效的 from 和 to")
    criteria = data.get("done_when")
    if not isinstance(criteria, list) or not criteria or not all(
            isinstance(v, str) and _substantive(v) for v in criteria):
        errors.append("done_when 必须为非空列表且每项均有实质内容")
    if data.get("status") in ("BLOCKED", "NEEDS_DECISION") and not _substantive(data.get("open_items")):
        errors.append("open_items 缺少实质内容")
    if data.get("status") not in ("DONE", "PARTIAL", "BLOCKED", "NEEDS_DECISION"):
        errors.append("status 非法")
    if data.get("data_level") in VALID_DATA_CLASSES:
        r["effective_data_class"] = data["data_level"]
    else:
        errors.append("data_level 非法，按 sensitive 处理")
    if done:
        for i, item in enumerate(items or [None]):
            if not isinstance(item, dict) or not _substantive(item.get("key_conclusion")):
                errors.append(f"deliverables[{i}].key_conclusion 缺失、占位或仅有指针")
            if not isinstance(item, dict) or "evidence" not in item:
                errors.append(f"deliverables[{i}].evidence 缺失")


def _validate(path, mode, stage=None):
    path = Path(path)
    r = _report(path)
    if not _privacy(path.name, r, filename=True):
        r["path"] = str(path.parent / "〈已隐藏〉")
        return r
    try:
        with _open_path(path) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
            if os.fstat(fd).st_size > MAX_BYTES or len(body := stream.read(MAX_BYTES + 1)) > MAX_BYTES:
                r["errors"].append("文件超过 1 MiB 上限")
                return r
            text = body.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, ValueError):
        r["errors"].append("无法读取，拒绝符号链接、目录遍历、非普通文件或无效 UTF-8")
        return r
    if mode == "auto":
        mode = "charter" if re.match(r"^---[ \t]*(?:\n|$)", text) and path.parent.name not in STAGES else "protocol"
    digest = None
    if mode == "protocol" and path.parent.name == "done":
        digest = hashlib.sha256(body).hexdigest()
    if not _privacy(text, r, protocol=mode == "protocol", archive_digest=digest):
        return r
    if mode == "charter":
        _charter(text, r)
    else:
        _protocol(path, text, stage, r, archive_digest=digest)
    return r


def validate_task_file(path, stage=None, *, strict=False):
    return _finish(_validate(path, "protocol", stage), strict)


def validate_charter_handoff(path, *, strict=False):
    return _finish(_validate(path, "charter"), strict)


def validate_shared_dir(shared_dir, *, strict=False):
    """Return one report per entry or inaccessible stage directory."""
    reports = []
    groups = defaultdict(list)
    for stage in STAGES:
        folder = Path(shared_dir) / "tasks" / stage
        try:
            with _open_path(folder, directory=True) as fd:
                names = sorted(os.listdir(fd))
        except (OSError, ValueError):
            r = _report(folder)
            r["errors"].append("目录缺失、不可读、符号链接或目录遍历")
            reports.append(r)
            continue
        for name in names:
            if name == ".DS_Store":
                continue
            r = _validate(folder / name, "protocol", stage)
            normalized = unicodedata.normalize("NFC", name).casefold()
            anchor = re.match(r"([0-9]{8}-[0-9]{4})-([^-]+)-", normalized)
            identity = anchor.groups() if anchor else normalized
            groups[identity].append((stage, r))
            reports.append(r)
    for group in groups.values():
        stages = sorted({stage for stage, _ in group})
        if len(stages) > 1:
            for _, r in group:
                r["errors"].append("跨目录重复流转：" + " / ".join(stages))
    return [_finish(r, strict) for r in reports]


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读检查共享任务单与章程交接契约")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--shared-dir", type=Path)
    source.add_argument("--file", type=Path)
    parser.add_argument("--mode", choices=("auto", "protocol", "charter"), default="auto")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.shared_dir:
        reports = validate_shared_dir(args.shared_dir, strict=args.strict)
    else:
        reports = [_finish(_validate(args.file, args.mode), args.strict)]
    counts = {s: sum(r["status"] == s for r in reports) for s in ("PASS", "WARN", "FAIL")}
    if args.json:
        print(json.dumps(dict(summary=counts, files=reports), ensure_ascii=False))
    else:
        for r in reports:
            print(f'{r["status"]} {r["path"]}  有效分级={r["effective_data_class"]}')
            for field, label in (("errors", "ERROR"), ("warnings", "WARNING"), ("notes", "说明")):
                for message in r[field]:
                    print(f"  {label}  {message}")
        print("汇总", *[f"{key}={n}" for key, n in counts.items()])
    return int(bool(counts["FAIL"]))


if __name__ == "__main__":
    raise SystemExit(main())
