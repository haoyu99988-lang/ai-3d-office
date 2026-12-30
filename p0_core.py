"""Local P0 services. Share one HeavyCLIQueue and DecisionStore per server."""
import hashlib
import inspect
import json
import os
import re
import tempfile
import threading
import unicodedata
import uuid
from bisect import bisect_left, bisect_right
from collections import Counter, deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

VALID_DATA_CLASSES = ("public", "internal", "sensitive")
MAX_BYTES = 1024 * 1024
_TZ = timezone(timedelta(hours=8))


def _now():
    return datetime.now(_TZ)


def _class(value):
    return value if value in VALID_DATA_CLASSES else "sensitive"


CREDENTIAL_ASSIGNMENT = re.compile(
    r"(?:密钥|私钥|授权码|令牌|凭据|密文|口令|密码|secret|token|password|passwd|pwd|"
    r"api[ _-]?key|(?:access|refresh|auth)[ _-]?token)"
    r"""(?:["']?\s*[:=]\s*\S|[^\n:=：]{0,12}?(?:[:=]|为|是)\s*[A-Za-z0-9_-]{8,})""", re.I)
_RULES = {
    "密钥或凭据": CREDENTIAL_ASSIGNMENT.pattern +
               r"|sk-\S+|bearer\s+\S+|api[ _-]?key|(?:access|refresh|auth)[ _-]?token|"
               r"(?:password|passwd|pwd|token|secret|密码|口令)['\"]?\s*[:=]|验证码|动态码|\botp\b|"
               r"-----begin [^-]*private key(?:-----[\s\S]*?(?:-----end [^-]*private key-----|\Z))?|"
               r"gh[pousr]_\w+|AKIA[A-Z0-9]{16}",
    "个人联系方式或证件": r"1[3-9](?:[ -]?\d){9}|\d{17}[\dx]|[\w.+-]@[\w.-]+\.\w+",
    "人员明细": r"工号|学号|员工编号|学生编号|姓名.{0,24}(?:电话|邮箱|手机)|"
             r"(?:员工|学生|教职工)(?:名单|明细|信息表)",
    "聊天原文": r"[\[【]\s*(?:飞书|微信)\s*[\]】]|转发自\s*(?:飞书|微信)|(?:飞书|微信)\s*(?:聊天记录|原文|消息原文)",
    "公司原文或主数据": r"人资主数据明细|原始名单|(?:公司|机密|内部)(?:文件|文档|资料)原文|公司原文",
}
_RULES = {key: re.compile(value, re.I) for key, value in _RULES.items()}
_CHAT = re.compile(r"(?m)^.{0,45}?\d{1,2}:\d{2}(?::\d{2})?\]?[ \t]*[^\s:]{1,24}(?:[ \t]*:|[ \t]+|$)"
                   r"|^\s*[^\s:]{1,24}\s+\[?(?:\d{4}[-/]\d\d?[-/]\d\d? )?\d{1,2}:\d{2}")
_DEFAULT_ORG_KEYWORDS = ("试点校", "精准作业", "人资", "内部指标", "核心业务")
_DLP_KEYWORDS_FILE = Path.home() / ".ai_3d_office_dlp_keywords.txt"


def _load_business_regex():
    kws = list(_DEFAULT_ORG_KEYWORDS)
    env_kws = (os.environ.get("AI_OFFICE_DLP_KEYWORDS") or "").strip()
    if env_kws:
        kws.extend(k.strip() for k in re.split(r"[,|\n]+", env_kws) if k.strip())
    if _DLP_KEYWORDS_FILE.is_file():
        try:
            for line in _DLP_KEYWORDS_FILE.read_text(encoding="utf-8").splitlines():
                k = line.strip()
                if k and not k.startswith("#"):
                    kws.append(k)
        except OSError:
            pass
    dedup = list(dict.fromkeys(kws))
    return re.compile("|".join(re.escape(k) for k in dedup))


_BUSINESS = _load_business_regex()
_NUMBER = re.compile(r"\d+(?:\.\d+)?|百分之|[零〇一二三四五六七八九十百千万两]+\s*"
                     r"(?:[所人名个项校条份家]|学生|员工|教师)")
_BUSINESS_REASON = "内部业务数字需人工逐次确认"
_ADDED_BUSINESS_REASON = "二次拼接新增内部业务数字，需重新确认"
_CHAT_REASON = "多行聊天记录"


def _normalize_newlines(text):
    return re.sub(r"\r\n|[\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]", "\n", text)


def _normalize_prompt(text):
    text = unicodedata.normalize("NFKC", _normalize_newlines(text))
    return re.sub(r"[\u200b-\u200f\ufeff]", "", text)


def scan_sensitive_content(text):
    if not isinstance(text, str):
        return dict(blocked=True, reasons=["非文本输入"], detected_class="sensitive",
                    requires_yuu_confirm=False, redacted_preview="")
    normalized = _normalize_prompt(text)
    reasons = [key for key, pattern in _RULES.items() if pattern.search(normalized)]
    if len(_CHAT.findall(normalized)) >= 2:
        reasons.append(_CHAT_REASON)
    blocked = bool(reasons)
    confirm = bool(_BUSINESS.search(normalized) and _NUMBER.search(normalized))
    if confirm:
        reasons.append(_BUSINESS_REASON)
    return dict(blocked=blocked, reasons=reasons, requires_yuu_confirm=confirm,
                detected_class="sensitive" if blocked else "internal" if confirm else "public",
                redacted_preview="【内容已隐藏】" if reasons else text[:240])


def validate_cloud_egress(prompt, data_class=None, confirmed_egress=False):
    scan = scan_sensitive_content(prompt)
    level = "sensitive" if scan["blocked"] else _class(data_class)
    reasons = scan["reasons"][:]
    if level == "sensitive":
        reasons.append("敏感或分级缺失、无效，禁止出境")
    pending = level != "sensitive" and scan["requires_yuu_confirm"] and confirmed_egress is not True
    return dict(allowed=level != "sensitive" and not pending, effective_class=level,
                reasons=reasons, requires_confirm=pending,
                preview="【内容已隐藏】" if level == "sensitive" else scan["redacted_preview"])


def _egress_parts(text):
    text = _normalize_newlines(text).strip("\n")
    parts = re.split(r"\n(?:[ \t]*\n)+", text)
    return (parts, "\n\n") if len(parts) > 1 else (text.split("\n"), "\n")


def _egress_layout(text):
    """Keep normalized match offsets aligned with the original removable parts."""
    parts, separator = _egress_parts(text)
    parts = [_normalize_prompt(part) for part in parts]
    starts, offset = [], 0
    for part in parts:
        starts.append(offset)
        offset += len(part) + len(separator)
    normalized = separator.join(parts)

    def segment_range(start, end):
        return range(bisect_right(starts, start) - 1, bisect_left(starts, end))

    return parts, separator, normalized, segment_range


def _business_facts(layout):
    parts, _, text, segment_range = layout
    topics, numbers = set(_BUSINESS.findall(text)), set(_NUMBER.findall(text))
    fragments = [(line.strip(), (i,)) for i, part in enumerate(parts) for line in part.split("\n")
                 if _BUSINESS.search(line) or _NUMBER.search(line)]
    # A numeral and its measure word can straddle lines or even paragraphs.
    if any("\n" in number for number in numbers):
        for match in _NUMBER.finditer(text):
            if "\n" in match[0]:
                start = text.rfind("\n", 0, match.start()) + 1
                end = text.find("\n", match.end())
                fragment = text[start:end if end >= 0 else None].strip()
                fragments.append((fragment, segment_range(*match.span())))
    return topics, numbers, fragments


def _new_business_parts(base_prompt, final_layout):
    """A repeated figure can still be a new claim. Compare lines and multiplicity."""
    base_layout = _egress_layout(base_prompt if isinstance(base_prompt, str) else "")
    base_topics, base_numbers, approved = _business_facts(base_layout)
    topics, numbers, fragments = _business_facts(final_layout)
    original = [line for line, _ in approved]
    if topics == base_topics and numbers == base_numbers and len(fragments) == len(original):
        # Reordering separate headings and figures can change their association.
        return {i for (line, indices), before in zip(fragments, original) if line != before for i in indices}

    remaining = Counter(original)
    added = set()
    for line, indices in fragments:
        if remaining[line]:
            remaining[line] -= 1
        else:
            added.update(indices)
    return added


def _egress_conflicts(layout, reasons, confirmed, new_business=()):
    """Map whole-prompt matches to one-based paragraph (or line) numbers."""
    parts, separator, normalized, segment_range = layout
    hits = [[] for _ in parts]
    for reason, pattern in (*_RULES.items(), (_CHAT_REASON, _CHAT)):
        if reason not in reasons:
            continue
        # A credential can span a separator. A chat may only match as a whole.
        for match in pattern.finditer(normalized):
            start, end = match.span()
            if reason == _CHAT_REASON:
                # The sender/time rule permits a newline. Prefer the timestamp
                # line alone when it already includes a complete chat header.
                start = end - len(match[0].lstrip())
                stamp = normalized.rfind("\n", match.start(), end) + 1
                if stamp > start and (header := _CHAT.match(normalized, stamp)):
                    start, end = header.span()
            # Paragraph mode already removes the entire message up to the
            # blank line. In line mode every remaining line is chat content.
            chat_tail = separator == "\n" and reason in (_CHAT_REASON, "聊天原文")
            if chat_tail:
                end = len(normalized)
            for i in segment_range(start, end):
                if reason not in hits[i]:
                    hits[i].append(reason)
            if chat_tail:
                break

    if _BUSINESS_REASON in reasons and confirmed is not True:
        topics = {i for i, part in enumerate(parts) if _BUSINESS.search(part)}
        numbers = {i for m in _NUMBER.finditer(normalized) for i in segment_range(*m.span())}
        affected = topics & numbers
        # A heading and its figures can be in separate segments.
        if not affected or (topics - affected and numbers - affected):
            affected = topics | numbers
        for i in affected:
            hits[i].append(_BUSINESS_REASON)
    for i in new_business:
        hits[i].append(_ADDED_BUSINESS_REASON)

    conflicts = []
    for index, causes in enumerate(hits, 1):
        if causes:
            reason = "、".join(causes)
            confirm_only = all(cause in (_BUSINESS_REASON, _ADDED_BUSINESS_REASON) for cause in causes)
            conflicts.append(dict(index=index, reason=reason,
                                  redacted_snippet=f"第 {index} 段（触发：{reason}）",
                                  kind="requires_confirm" if confirm_only else "sensitive"))
    return conflicts


def validate_final_egress(final_prompt, data_class=None, confirmed_egress=False, base_prompt=None):
    """Check the exact outgoing text. A supplied base limits the scope of confirmation."""
    verdict = validate_cloud_egress(final_prompt, data_class=data_class, confirmed_egress=confirmed_egress)
    conflicts = []
    if isinstance(final_prompt, str):
        compare_base = (confirmed_egress is True and base_prompt is not None
                        and _BUSINESS_REASON in verdict["reasons"])
        if not _normalize_prompt(final_prompt).strip():
            verdict.update(allowed=False, preview="")
            verdict["reasons"].append("最终提示词为空，禁止出境")
        elif not verdict["allowed"] or compare_base:
            layout = _egress_layout(final_prompt)
            added = _new_business_parts(base_prompt, layout) if compare_base else set()
            if added:
                verdict.update(allowed=False, requires_confirm=True)
                verdict["reasons"].append(_ADDED_BUSINESS_REASON)
            if not verdict["allowed"]:
                conflicts = _egress_conflicts(layout, verdict["reasons"], confirmed_egress, added)
    return dict(verdict, stage="final_egress", conflicts=conflicts, conflict_count=len(conflicts))


def strip_egress_conflicts(prompt_text, data_class="internal", confirmed_egress=False):
    """Produce a local edit only. Always gate the exact reconstructed text again."""
    original = validate_final_egress(prompt_text, data_class, confirmed_egress)
    removed = {item["index"]: item["reason"] for item in original["conflicts"]}
    cleaned = prompt_text if isinstance(prompt_text, str) else ""
    if removed:
        parts, separator = _egress_parts(cleaned)
        cleaned = separator.join(part for i, part in enumerate(parts, 1) if i not in removed)
    if not _normalize_prompt(cleaned).strip():
        cleaned = ""
    verdict = validate_final_egress(cleaned, data_class, confirmed_egress)
    return dict(cleaned_prompt=cleaned, removed_count=len(removed),
                removed_reasons=list(removed.values()), verdict=verdict)


def can_write_working_memory(text, data_class):
    scan = scan_sensitive_content(text)
    return _class(data_class) != "sensitive" and not scan["blocked"] and not scan["requires_yuu_confirm"]


def build_safe_memory_entry(mission_id, title, participants, data_class, report_file, status):
    """Use a generated title because mission titles may themselves be prompt excerpts."""
    if isinstance(participants, str):
        participants = [participants]
    fields = [mission_id, *(participants or []), status, Path(report_file or "").name]
    if any(not re.fullmatch(r"[\w.\-]{0,100}", str(v), re.ASCII) for v in fields):
        return ""
    if not can_write_working_memory(str(title), data_class):
        return ""
    line = (f"- [{data_class}] {_now():%Y-%m-%d} 任务 #{mission_id} | "
            f"参与：{','.join(map(str, fields[1:-2]))} | 状态：{status} | 报告：{fields[-1]}")
    return line + "\n" if can_write_working_memory(line, data_class) else ""


def _read(path):
    try:
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_BYTES:
            with path.open("rb") as stream:
                body = stream.read(MAX_BYTES + 1)
            if len(body) <= MAX_BYTES:
                return body.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, UnicodeError):
        pass
    return ""


def build_opt_in_memory_context(shared_dir, include_memory=False, confirmed_egress=False):
    """Confirmation applies only to the user's prompt, never to shared memory."""
    if include_memory is not True:
        return ""
    root = Path(shared_dir) / "memory"
    if root.is_symlink():
        return ""
    lines = []
    for name in ("shared-facts.md", "working-memory.md"):
        content = _read(root / name)
        # A chat can span several individually innocent-looking lines.
        if "多行聊天记录" in scan_sensitive_content(content)["reasons"]:
            continue
        for line in content.splitlines():
            label = re.match(r"^\s*(?:[-*]\s*)?(?:\[(public|internal|公开|已脱敏)\]|"
                             r"(?:data_class|分级)\s*[:：=]\s*(public|internal)\b)", line)
            if label and not re.search(r"sensitive|敏感|原文", line, re.I):
                if validate_cloud_egress(line, "internal", confirmed_egress=False)["allowed"]:
                    lines.append(line)
    context = "\n".join(lines)
    return context if validate_cloud_egress(context, "internal", confirmed_egress=False)["allowed"] else ""


class PrivacyGuard:
    VALID_DATA_CLASSES = VALID_DATA_CLASSES
    scan_sensitive_content = staticmethod(scan_sensitive_content)
    validate_cloud_egress = staticmethod(validate_cloud_egress)
    validate_final_egress = staticmethod(validate_final_egress)
    strip_egress_conflicts = staticmethod(strip_egress_conflicts)
    can_write_working_memory = staticmethod(can_write_working_memory)
    build_safe_memory_entry = staticmethod(build_safe_memory_entry)
    build_opt_in_memory_context = staticmethod(build_opt_in_memory_context)


def resolve_mission_status(steps):
    states = {step.get("status") for step in steps}
    if states & {"running", "queued"}:
        return "running"
    if "waiting_handoff" in states:
        return "waiting_handoff"
    if not states or states == {"pending"}:
        return "pending"
    if "pending" in states:
        return "running"
    if states == {"done"}:
        return "completed"
    return "partial_failed" if "done" in states else "error"


def format_mission_status_zh(status):
    return {"pending": "待执行", "running": "运行中", "queued": "排队中",
            "waiting_handoff": "等待交接", "completed": "已完成", "done": "已完成",
            "partial_failed": "部分失败", "error": "失败"}.get(status, "未知")


def _notify(callback, job):
    if callback is not None:
        try:
            inspect.signature(callback).bind()
        except (ValueError, TypeError):
            callback(job.copy())
        else:
            callback()


class HeavyCLIQueue:
    def __init__(self, max_concurrent=2):
        if type(max_concurrent) is not int or max_concurrent < 1:
            raise ValueError("max_concurrent must be a positive integer")
        self.max_concurrent = max_concurrent
        self._cv = threading.Condition()
        self._running = {}
        self._queued = deque()

    @contextmanager
    def slot(self, job_id, agent_id, label="", on_queued=None, on_started=None):
        job = dict(job_id=job_id, agent_id=agent_id, label=label)
        ticket = (object(), job)
        with self._cv:
            wait = bool(self._queued) or len(self._running) >= self.max_concurrent
            self._queued.append(ticket)
        try:
            if wait:
                _notify(on_queued, job)
            with self._cv:
                self._cv.wait_for(lambda: self._queued[0] is ticket and
                                  len(self._running) < self.max_concurrent)
                self._queued.popleft()
                self._running[ticket[0]] = job
                self._cv.notify_all()
            _notify(on_started, job)
            yield job.copy()
        finally:
            with self._cv:
                if self._running.pop(ticket[0], None) is None:
                    self._queued.remove(ticket)
                self._cv.notify_all()

    def snapshot(self):
        with self._cv:
            return dict(max_concurrent=self.max_concurrent,
                        running=[j.copy() for j in self._running.values()],
                        queued=[j.copy() for _, j in self._queued],
                        running_count=len(self._running), queued_count=len(self._queued))


def _field(body, *names):
    keys = "|".join(map(re.escape, names))
    match = re.search(rf"^[ \t#>*-]*(?:{keys})[ \t]*[:：=][ \t]*(.+)$",
                      body.replace("**", ""), re.M | re.I)
    return match[1].strip() if match else ""


def _preview(value):
    return scan_sensitive_content(value)["redacted_preview"]


def parse_task_data_class(value):
    """Return the declared label, or None for a malformed declaration."""
    match = re.fullmatch(r"""([`'"]?)([a-z]+)\1(?:\s*(?:（.*）|\(.*\)))?""", value.strip())
    return match[2] if match and match[2] in VALID_DATA_CLASSES else None


def _task_data_class(body):
    declarations = re.findall(r"^[ \t#>*-]*(?:分级|数据分级|data_class|data_level)[ \t]*[:：=](.*)$",
                              body.replace("**", ""), re.M | re.I)
    return _class(parse_task_data_class(declarations[0])) if len(declarations) == 1 else "sensitive"


@lru_cache(maxsize=256)
def _cached_task_health(path, mtime_ns, size):
    # handoff_validator imports the privacy scanner from this module.
    from handoff_validator import validate_task_file

    report = validate_task_file(Path(path), strict=False)
    status = report["status"]
    label = {"PASS": "通过", "WARN": "警告", "FAIL": "未通过"}[status]
    level = _class(report["effective_data_class"])
    errors, warnings = len(report["errors"]), len(report["warnings"])
    privacy_failure = status == "FAIL" and any("隐私红线" in e for e in report["errors"])
    return dict(status=status, effective_data_class=level, error_count=errors,
                warning_count=warnings, label=label, privacy_failure=privacy_failure,
                tooltip=f"校验{label} · 有效分级 {level} · {errors} 个错误，{warnings} 个警告")


def _task_health(path, stat):
    try:
        # Snapshots are mutable. Do not expose the cache entry to callers.
        return _cached_task_health(str(path), stat.st_mtime_ns, stat.st_size).copy()
    except Exception:
        # Never cache transient exceptions or include their potentially private text.
        return dict(status="WARN", effective_data_class="sensitive", error_count=0,
                    warning_count=1, label="校验不可用", tooltip="暂时无法校验，按 sensitive 处理")


def _title(body, fallback=""):
    heading = re.search(r"^#\s+(.+)$", body, re.M)
    return _field(body, "标题", "title") or (heading[1].strip() if heading else fallback)


def _marked(body, path):
    markers = [path.stem, _title(body), _field(body, "状态", "status", "类型", "type", "标签")]
    return any(re.search(r"待\s*(?:Yuu\s*)?拍板|决策卡|decision", s, re.I) for s in markers) or bool(
        re.search(r"^[#* >-]*(?:待拍板|决策卡|decision)\s*(?:[:：]|$)", body, re.M | re.I))


def _date(value):
    matches = re.findall(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:[ T](\d\d?):(\d\d))?", value)
    if matches:
        y, m, d, h, minute = matches[-1]
        try:
            return datetime(int(y), int(m), int(d), int(h or 23), int(minute or 59), tzinfo=_TZ)
        except ValueError:
            pass
    return None


def _risk(body, due, now):
    if re.search(r"已阻塞|卡住|^[-* ]*(?:状态[:： ]*)?(?:阻塞|卡点|blocked)|紧急告警", body, re.M | re.I):
        return "阻塞"
    if due and due < now:
        return "已逾期"
    if due and due.date() == now.date():
        return "今日截止"
    return _preview(_field(body, "风险", "risk")) or "正常"


def _card(key, title, created, *, summary="", option_a="", option_b="", recommended="A",
          consequence="", deadline="", data_class=None, source_task="", urgent=False):
    return dict(id=key, title=_preview(title), summary=_preview("\n".join(summary.splitlines()[:3])),
                option_a=_preview(option_a), option_b=_preview(option_b),
                recommended="B" if recommended.upper().startswith("B") else "A",
                consequence=_preview(consequence), deadline=_preview(deadline),
                data_class=_class(data_class), source_task=source_task, created_at=created,
                waiting_minutes=0, urgent=bool(urgent), status="pending", reminded_once=False)


def _tasks(root):
    if (root / "tasks").is_symlink():
        return
    for phase in ("inbox", "doing", "done"):
        folder = root / "tasks" / phase
        if folder.is_symlink():
            continue
        for path in sorted(folder.glob("*.md")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            yield phase, path, _read(path), stat


def _task_key(path, body):
    # An old browser tab must not approve changed options or a reused filename.
    identity = path.name + "\0" + body
    return "task-" + hashlib.sha256(identity.encode()).hexdigest()[:24]


def _task_card(path, body, item, source):
    created = datetime.fromtimestamp(item["mtime"], _TZ)
    try:
        created = datetime.strptime(path.name[:13], "%Y%m%d-%H%M").replace(tzinfo=_TZ)
    except ValueError:
        pass
    created = _date(_field(body, "创建时间", "created_at")) or created
    return _card(_task_key(path, body), item["title"], created.isoformat(),
                 summary=_field(body, "背景", "摘要", "summary") or item["snippet"],
                 option_a=_field(body, "选项 A", "选项A", "A", "方案A", "option_a"),
                 option_b=_field(body, "选项 B", "选项B", "B", "方案B", "option_b"),
                 recommended=_field(body, "推荐", "推荐项", "recommended"),
                 consequence=_field(body, "后果", "不决定的后果", "consequence"),
                 deadline=item["deadline"], data_class=item["data_class"],
                 source_task=source, urgent="紧急" in item["title"])


def _patrol(root):
    result = dict(last_time="", last_summary="", schedule="09:05 / 13:30 / 18:00", silent_ok=True)
    folder = root / "logs"
    if not folder.is_symlink():
        for path in sorted(folder.glob("????-??-??.md"), reverse=True):
            for line in reversed(_read(path).splitlines()):
                match = re.match(r"^[-* \[\d/]*?(\d\d?:\d\d)\]?\s*Phoenix\b(.*)", line, re.I)
                if match:
                    result.update(last_time=path.stem + " " + match[1],
                                  last_summary=_preview(match[2].strip(" ：:")))
                    return result
    return result


def read_snapshot(shared_dir, decision_store=None):
    root = Path(shared_dir)
    now = _now()
    board = dict(inbox=[], doing=[], done=[])
    deadlines, cards, memories = [], [], {}
    alert = False
    for phase, path, body, stat in _tasks(root):
        health = _task_health(path, stat)
        level = max(_task_data_class(body), health["effective_data_class"], key=VALID_DATA_CLASSES.index)
        hidden = health.pop("privacy_failure", False) or scan_sensitive_content(path.name)["blocked"]
        filename = "〈已隐藏〉" if hidden else path.name
        source = filename if hidden else f"tasks/{phase}/{filename}"
        deadline = _field(body, "截止", "截止时间", "截止日期", "deadline")
        item = dict(filename=filename, title=_preview(_title(body, filename if hidden else path.stem)),
                    owner=_preview(_field(body, "执行", "负责人", "owner", "领取")),
                    deadline=_preview(deadline), mtime=stat.st_mtime,
                    data_class=level, health=health,
                    snippet=_preview(body))
        board[phase].append(item)
        if phase == "done":
            continue
        due = _date(deadline)
        risk = _risk(body, due, now)
        alert |= risk in ("阻塞", "已逾期", "紧急", "高风险")
        if due or risk != "正常":
            deadlines.append(dict(date=(due or now).date().isoformat(), title=item["title"],
                                  source=source, risk=risk))
        if _marked(body, path):
            card = _task_card(path, body, item, source)
            card["urgent"] |= bool(risk == "阻塞" and due and due <= now + timedelta(hours=1))
            cards.append(card)
    board["counts"] = {k: len(v) for k, v in board.items()}
    for name in ("phoenix.md", "antigravity.md", "shared-facts.md", "working-memory.md"):
        path = root / "memory" / name
        exists = not path.parent.is_symlink() and not path.is_symlink() and path.is_file()
        body = _read(path) if exists else ""
        memories[name] = dict(filename=name, exists=exists, mtime=path.stat().st_mtime if exists else 0,
                              preview=_preview(body))
        if name == "phoenix.md":
            for line in body.splitlines():
                due = _date(line)
                if not line.startswith(("-", "*")) or "~~" in line or "更新日期" in line:
                    continue
                risk = _risk(line, due, now)
                if due and due.date() < now.date() and not re.search("截止|逾期|风险|阻塞", line):
                    continue
                if due or re.search("风险|阻塞|逾期", line):
                    deadlines.append(dict(date=(due or now).date().isoformat(),
                                          title=_preview(re.split("[:：]", line.lstrip("-* "))[0]),
                                          source="memory/phoenix.md", risk=risk if due else "风险"))
                    alert |= risk == "阻塞"
    if decision_store is not None:
        cards = decision_store._merge(cards)
    for card in cards:
        created = datetime.fromisoformat(card["created_at"])
        card["waiting_minutes"] = max(0, int((now - created).total_seconds() // 60))
        due = _date(card["deadline"])
        card["urgent"] |= bool(due and due <= now)
    pending = [c for c in cards if c["status"] == "pending"]
    silent = not pending and not alert and not any(c["urgent"] for c in cards)
    patrol = _patrol(root)
    patrol["silent_ok"] = silent
    return dict(board=board, deadlines=sorted(deadlines, key=lambda d: d["date"]),
                patrol=patrol, memories=memories, decisions=cards,
                pending_decision_count=len(pending), silent_mode=silent,
                longest_wait_minutes=max((c["waiting_minutes"] for c in pending), default=0))


class SharedOfficeReader:
    def __init__(self, shared_dir, decision_store=None):
        self.shared_dir = shared_dir
        self.decision_store = decision_store

    def read_snapshot(self):
        return read_snapshot(self.shared_dir, self.decision_store)

    snapshot = read_snapshot


_STORE_LOCK = threading.RLock()


class DecisionStore:
    """Single-process state. Only an explicit A/B resolution can archive a shared card."""
    def __init__(self, state_file, shared_dir):
        self.state_file = Path(state_file)
        self.root = Path(shared_dir).resolve()
        if self.state_file.is_symlink() or self.state_file.resolve().is_relative_to(self.root / "memory"):
            raise ValueError("unsafe decision state path")
        if self.state_file.suffix != ".json":
            raise ValueError("expected a local JSON file")

    def _load(self):
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"local": {}, "flags": {}}

    def _save(self, state):
        folder = self.state_file.parent
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=folder, encoding="utf-8", delete=False) as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(f.name, self.state_file)

    def _merge(self, cards):
        with _STORE_LOCK:
            state = self._load()
            result = []
            for card in [*cards, *state["local"].values()]:
                flags = state["flags"].get(card["id"], {})
                if flags.get("status") != "resolved":
                    card["status"] = flags.get("status", "pending")
                    card["reminded_once"] = flags.get("reminded_once", False)
                    result.append(card)
            return result

    def upsert_local_decision(self, decision_id=None, title="", summary="", option_a="", option_b="",
                              recommended="A", consequence="", deadline="", data_class=None,
                              source_task="", urgent=False):
        key = decision_id or uuid.uuid4().hex
        if not re.fullmatch(r"[\w.-]{1,128}", key) or key.startswith("task-"):
            raise ValueError("invalid local decision id")
        with _STORE_LOCK:
            state = self._load()
            created = state["local"].get(key, {}).get("created_at", _now().isoformat())
            card = _card(key, title, created, summary=summary, option_a=option_a, option_b=option_b,
                         recommended=recommended, consequence=consequence, deadline=deadline,
                         data_class=data_class, source_task=_preview(source_task), urgent=urgent)
            state["local"][key] = card
            self._save(state)
            return key

    def _source(self, key, state):
        if key in state["local"]:
            return None
        for phase, path, body, stat in _tasks(self.root):
            if phase != "done" and key == _task_key(path, body) and _marked(body, path):
                return path, body, stat
        raise KeyError("unknown or inactive decision")

    def mark_reminded(self, decision_id):
        with _STORE_LOCK:
            state = self._load()
            flags = state["flags"].setdefault(decision_id, {})
            if flags.get("reminded_once") or flags.get("status") == "resolved":
                return False
            self._source(decision_id, state)
            flags["reminded_once"] = True
            self._save(state)
            return True

    def resolve(self, decision_id, choice, note=""):
        if choice not in ("A", "B", "later"):
            raise ValueError("choice must be A, B or later")
        with _STORE_LOCK:
            state = self._load()
            flags = state["flags"].setdefault(decision_id, {})
            if flags.get("status") == "resolved":
                return False
            source = self._source(decision_id, state)
            if source and choice != "later":
                self._archive(*source, choice)
            flags.update(status="later" if choice == "later" else "resolved",
                         choice=choice, note=_preview(note), updated_at=_now().isoformat())
            self._save(state)
            return True

    def _archive(self, path, body, stat, choice):
        if not body or scan_sensitive_content(body)["blocked"]:
            raise ValueError("无法安全归档，请本地检查原卡")
        now = _now()
        done = self.root / "tasks" / "done"
        logs = self.root / "logs"
        for folder in (done, logs):
            if folder.is_symlink():
                raise ValueError("unsafe shared directory")
            folder.mkdir(exist_ok=True)
        log = logs / f"{now:%Y-%m-%d}.md"
        if log.is_symlink() or (log.exists() and (not log.is_file() or log.stat().st_nlink != 1)):
            raise ValueError("unsafe log")
        target = done / path.name
        result = f"- {now:%Y-%m-%d %H:%M} Yuu 选择 {choice}\n"
        heading = re.search(r"(?m)^##[ \t]+结果.*$", body)
        if heading:
            updated = body[:heading.end()] + "\n" + result + body[heading.end():]
        else:
            updated = body.rstrip() + "\n\n## 结果\n" + result
        # Publish a complete file exclusively. Never overwrite a prior archive.
        with tempfile.NamedTemporaryFile("w", dir=done, encoding="utf-8") as tmp:
            tmp.write(updated)
            tmp.flush()
            if path.is_symlink() or not os.path.samestat(stat, path.stat()) or _read(path) != body:
                raise RuntimeError("任务已变化，请刷新")
            os.link(tmp.name, target)
            try:
                with log.open("a", encoding="utf-8") as f:
                    f.write(f"- {now:%H:%M} Codex：决策卡 {_task_key(path, body)} Yuu 选择 {choice}，已归档。\n")
                path.unlink()
            except Exception:
                target.unlink()
                raise
