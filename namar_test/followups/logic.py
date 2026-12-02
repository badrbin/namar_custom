from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import date, datetime, timedelta
from typing import Any, Mapping


DEFAULT_PAGE_LENGTH = 50
MAX_PAGE_LENGTH = 100
MAX_LIMIT_START = 1_000_000

FOLLOWUP_BUCKETS = ("all", "open", "overdue", "today", "upcoming", "recent", "stale")
# A follow-up whose date passed this long ago no longer describes current work. It
# leaves the working list and the "overdue" attention count for a group of its own.
STALE_AFTER_DAYS = 30
PRIORITIES = ("High", "Medium", "Low")
MENTION_BUCKETS = ("open", "unread", "converted", "closed")
FOLLOWUP_SEARCH_SCOPES = ("all", "document", "doctype", "employee", "content")
APPROVAL_SEARCH_SCOPES = ("all", "document", "doctype", "state")
MENTION_SEARCH_SCOPES = ("all", "document", "title", "employee", "content")

MAX_SEARCH_LENGTH = 140
MAX_DESCRIPTION_LENGTH = 4_000
MAX_RESULT_LENGTH = 4_000
MAX_NOTE_LENGTH = 4_000
MAX_REFERENCE_LENGTH = 140

# A tag ends at the first ">" outside a quoted attribute value: saved mention
# spans can hold an unescaped ">" inside data-value, and ending the tag there
# left the rest of its attributes in the text. A tag whose quotes do not pair
# up still ends at its first ">". No tag holds a bare "<": a stray one in
# ordinary text keeps the text after it, and a long run of them is scanned
# once instead of once per "<".
HTML_TAG_PATTERN = re.compile(r"""<(?:[^<>"']|"[^"]*"|'[^']*')*>|<[^<>]*>""")
HTML_LINE_BREAK_PATTERN = re.compile(
    r"<br\s*/?>|</(?:p|div|li|h[1-6]|blockquote|pre|tr)\s*>", re.IGNORECASE
)
HTML_CELL_PATTERN = re.compile(r"</(?:td|th)\s*>", re.IGNORECASE)
# A block with nothing in it: no line on screen, so none in the text either. A reply
# sent from the page is stored with such blocks around its text.
HTML_EMPTY_BLOCK_PATTERN = re.compile(
    r"<(p|div|li|h[1-6]|blockquote|pre|tr)(?:\s[^<>]*)?>\s*</\1\s*>", re.IGNORECASE
)
EMPTY_BLOCK_PASSES = 8
INVISIBLE_PATTERN = re.compile("[\ufeff\u200b\u200e\u200f]")
HTML_IMAGE_PATTERN = re.compile(r"<img\b", re.IGNORECASE)
SAFE_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]+$")
MENTION_EVENT_KEY_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MENTION_STALE_MESSAGE = (
    "تم تحديث هذه الإشارة منذ عرضها. حمّل أحدث التفاصيل ثم أعد المحاولة."
)


def clean_text(value: Any, max_length: int | None = None) -> str:
    text = "" if value is None else str(value).strip()
    if max_length is not None:
        text = text[:max_length]
    return text


def require_text(value: Any, label: str, max_length: int) -> str:
    text = clean_text(value)
    if not text:
        raise ValueError(f"{label} مطلوب")
    if len(text) > max_length:
        raise ValueError(f"{label} يتجاوز الحد الأعلى وهو {max_length} حرفًا")
    return text


def parse_non_negative_int(value: Any, default: int = 0, maximum: int | None = None) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    if number < 0:
        number = default
    if maximum is not None:
        number = min(number, maximum)
    return number


def parse_positive_int(value: Any, default: int, maximum: int | None = None) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    if number < 1:
        number = default
    if maximum is not None:
        number = min(number, maximum)
    return number


def page_window(limit_start: Any, page_length: Any) -> tuple[int, int, int]:
    start = parse_non_negative_int(limit_start, 0, MAX_LIMIT_START)
    length = parse_positive_int(page_length, DEFAULT_PAGE_LENGTH, MAX_PAGE_LENGTH)
    return start, length, length + 1


def normalize_bucket(value: Any) -> str:
    bucket = clean_text(value, 20).lower() or "all"
    if bucket not in FOLLOWUP_BUCKETS:
        raise ValueError("تبويب المتابعات غير صحيح")
    return bucket


def normalize_priority(value: Any, default: str = "Medium") -> str:
    priority = clean_text(value, 20) or default
    if priority not in PRIORITIES:
        raise ValueError("الأولوية يجب أن تكون High أو Medium أو Low")
    return priority


def normalize_priority_filter(value: Any) -> str:
    priority = clean_text(value, 20)
    if not priority:
        return ""
    return normalize_priority(priority)


def normalize_mention_bucket(value: Any) -> str:
    bucket = clean_text(value, 20).lower() or "open"
    if bucket not in MENTION_BUCKETS:
        raise ValueError("تبويب وارد الإشارات غير صحيح")
    return bucket


def normalize_seen(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0

    normalized = clean_text(value, 10).lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError("قيمة المشاهدة يجب أن تكون صحيحة أو خاطئة")


def normalize_request_id(value: Any) -> str:
    request_id = require_text(value, "معرّف الطلب", MAX_REFERENCE_LENGTH)
    if not SAFE_REQUEST_ID_PATTERN.fullmatch(request_id):
        raise ValueError("معرّف الطلب يحتوي محارف غير مسموحة")
    return request_id


def normalize_expected_mention_event_key(value: Any) -> str:
    event_key = require_text(value, "نسخة الإشارة", MAX_REFERENCE_LENGTH)
    if not MENTION_EVENT_KEY_PATTERN.fullmatch(event_key):
        raise ValueError("رمز نسخة الإشارة غير صحيح")
    return event_key


def validate_expected_mention_event_key(expected: Any, current: Any) -> str:
    event_key = normalize_expected_mention_event_key(expected)
    if event_key != clean_text(current, MAX_REFERENCE_LENGTH):
        raise ValueError(MENTION_STALE_MESSAGE)
    return event_key


def _stable_digest(*parts: Any) -> str:
    payload = "\x1f".join("" if part is None else str(part) for part in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def mention_thread_key(for_user: Any, reference_doctype: Any, reference_name: Any) -> str:
    return _stable_digest(
        require_text(for_user, "المستخدم", MAX_REFERENCE_LENGTH),
        require_text(reference_doctype, "نوع المستند المرجعي", MAX_REFERENCE_LENGTH),
        require_text(reference_name, "المستند المرجعي", MAX_REFERENCE_LENGTH),
    )


def mention_event_key(
    for_user: Any,
    comment_name: Any,
    comment_modified: Any,
    content: Any,
) -> str:
    return _stable_digest(
        "Mention",
        require_text(for_user, "المستخدم", MAX_REFERENCE_LENGTH),
        require_text(comment_name, "التعليق", MAX_REFERENCE_LENGTH),
        require_text(comment_modified, "وقت تعديل التعليق", MAX_REFERENCE_LENGTH),
        "" if content is None else str(content),
    )


def mention_reply_event_key(thread_name: Any, user: Any, request_id: Any) -> str:
    return _stable_digest(
        "Reply",
        require_text(thread_name, "عنصر الوارد", MAX_REFERENCE_LENGTH),
        require_text(user, "المستخدم", MAX_REFERENCE_LENGTH),
        normalize_request_id(request_id),
    )


def mention_state_event_key(
    event_type: Any,
    thread_name: Any,
    user: Any,
    previous_modified: Any,
) -> str:
    normalized_type = require_text(event_type, "نوع الحدث", 40)
    if normalized_type not in {"Closed", "Reopened", "Converted"}:
        raise ValueError("نوع حدث الحالة غير صحيح")
    return _stable_digest(
        normalized_type,
        require_text(thread_name, "عنصر الوارد", MAX_REFERENCE_LENGTH),
        require_text(user, "المستخدم", MAX_REFERENCE_LENGTH),
        require_text(previous_modified, "وقت الحالة السابقة", MAX_REFERENCE_LENGTH),
    )


def normalize_date(value: Any, label: str = "التاريخ") -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()

    text = clean_text(value)
    try:
        return date.fromisoformat(text).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} يجب أن يكون بتاريخ صحيح بصيغة YYYY-MM-DD") from exc


def normalize_search(value: Any) -> str:
    return clean_text(value, MAX_SEARCH_LENGTH)


# Arabic letters that people type one for the other in a name: the hamza forms of alef, the
# final yehs, teh marbuta and heh, and the kaf and yeh of a Persian keyboard.
ARABIC_SEARCH_FOLD = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ئ": "ي",
        "ی": "ي",
        "ؤ": "و",
        "ة": "ه",
        "ک": "ك",
        "ـ": None,
    }
)
ARABIC_MARKS_PATTERN = re.compile("[\u064b-\u065f\u0670]")


def search_key(value: Any) -> str:
    """The form in which a typed word and a name are compared.

    Names are stored the way each employee typed his own, so «احمد» has to find «أحمد»
    and «اسامة» has to find «اسامه».
    """

    text = ARABIC_MARKS_PATTERN.sub("", clean_text(value))
    return text.translate(ARABIC_SEARCH_FOLD).casefold()


def normalize_search_scope(value: Any, allowed: tuple[str, ...]) -> str:
    scope = clean_text(value, 30).lower() or "all"
    if scope not in allowed:
        raise ValueError("نطاق البحث غير صحيح")
    return scope


def plain_text(value: Any, max_length: int | None = None) -> str:
    text = "" if value is None else str(value)
    text = HTML_TAG_PATTERN.sub(" ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_length] if max_length is not None else text


def image_count(value: Any) -> int:
    """How many pictures a comment carries; they are shown in the document, not as text."""

    return len(HTML_IMAGE_PATTERN.findall("" if value is None else str(value)))


def plain_multiline(value: Any, max_length: int | None = None) -> str:
    """A comment as plain text that keeps its lines, for reading in sequence."""

    text = "" if value is None else str(value)
    # Each pass also empties the block that held only empty blocks.
    for _ in range(EMPTY_BLOCK_PASSES):
        text, removed = HTML_EMPTY_BLOCK_PATTERN.subn("", text)
        if not removed:
            break
    text = HTML_LINE_BREAK_PATTERN.sub("\n", text)
    text = HTML_CELL_PATTERN.sub(" ", text)
    # Inline markup closes up, so a mention reads "@Name" as it was written.
    text = html.unescape(HTML_TAG_PATTERN.sub("", text))
    text = INVISIBLE_PATTERN.sub("", text).replace("\xa0", " ")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text[:max_length].rstrip() if max_length is not None else text


def todo_filters(
    bucket: Any,
    user: Any,
    today: Any,
    priority: Any = "",
) -> dict[str, Any]:
    normalized_bucket = normalize_bucket(bucket)
    allocated_to = require_text(user, "المستخدم", MAX_REFERENCE_LENGTH)
    current_date = normalize_date(today, "تاريخ اليوم")

    filters: dict[str, Any] = {"allocated_to": allocated_to}
    normalized_priority = normalize_priority_filter(priority)
    if normalized_priority:
        filters["priority"] = normalized_priority
    if normalized_bucket == "recent":
        filters["status"] = "Closed"
        return filters

    filters["status"] = "Open"
    if normalized_bucket == "overdue":
        filters["date"] = ["between", [oldest_current_date(current_date), day_before(current_date)]]
    elif normalized_bucket == "stale":
        filters["date"] = ["<", oldest_current_date(current_date)]
    elif normalized_bucket == "today":
        filters["date"] = current_date
    elif normalized_bucket == "upcoming":
        filters["date"] = [">", current_date]
    return filters


def day_before(today: Any) -> str:
    return (date.fromisoformat(normalize_date(today, "تاريخ اليوم")) - timedelta(days=1)).isoformat()


def oldest_current_date(today: Any) -> str:
    """The earliest due date that still belongs to the working list."""

    current = date.fromisoformat(normalize_date(today, "تاريخ اليوم"))
    return (current - timedelta(days=STALE_AFTER_DAYS)).isoformat()


def followup_group(due_date: Any, today: Any) -> str:
    """Where an open follow-up stands: today, overdue, upcoming, stale or undated."""

    if not clean_text(due_date):
        return "undated"
    due = normalize_date(due_date, "تاريخ الاستحقاق")
    current_date = normalize_date(today, "تاريخ اليوم")
    if due == current_date:
        return "today"
    if due > current_date:
        return "upcoming"
    return "stale" if due < oldest_current_date(current_date) else "overdue"


_WORKING_ORDER = {"today": 0, "overdue": 1, "upcoming": 2, "undated": 3}


def open_followup_counts(rows: list[Mapping[str, Any]], today: Any) -> dict[str, int]:
    counts = {"all": 0, "overdue": 0, "today": 0, "upcoming": 0, "stale": 0, "open": len(rows)}
    for row in rows:
        group = followup_group(row.get("date"), today)
        if group == "stale":
            counts["stale"] += 1
            continue
        counts["all"] += 1
        if group in counts:
            counts[group] += 1
    return counts


def order_open_followups(rows: list[Any], bucket: Any, today: Any) -> list[Any]:
    """The open follow-ups of one bucket, the most pressing first.

    The working list ("all") starts with what is due today, then what became
    overdue most recently, then what comes next. Stale follow-ups appear only in
    their own bucket.
    """

    normalized_bucket = normalize_bucket(bucket)
    if normalized_bucket == "recent":
        raise ValueError("تبويب المتابعات غير صحيح")

    def modified(row) -> str:
        return clean_text(row.get("modified"))

    grouped: dict[str, list[Any]] = {"today": [], "overdue": [], "upcoming": [], "stale": [], "undated": []}
    # Stable sorts: newest change first inside equal dates.
    for row in sorted(rows, key=modified, reverse=True):
        grouped[followup_group(row.get("date"), today)].append(row)
    grouped["overdue"].sort(key=lambda row: clean_text(row.get("date")), reverse=True)
    grouped["stale"].sort(key=lambda row: clean_text(row.get("date")), reverse=True)
    grouped["upcoming"].sort(key=lambda row: clean_text(row.get("date")))

    if normalized_bucket in ("overdue", "today", "upcoming", "stale"):
        return grouped[normalized_bucket]
    groups = [*_WORKING_ORDER, "stale"] if normalized_bucket == "open" else list(_WORKING_ORDER)
    return [row for group in groups for row in grouped[group]]


def classify_followup(status: Any, due_date: Any, today: Any) -> str:
    normalized_status = clean_text(status, 20)
    if normalized_status == "Closed":
        return "recent"
    if normalized_status != "Open":
        return "other"

    if not clean_text(due_date):
        return "open"
    due = normalize_date(due_date, "تاريخ الاستحقاق")
    current_date = normalize_date(today, "تاريخ اليوم")
    if due < current_date:
        return "overdue"
    if due == current_date:
        return "today"
    return "upcoming"


def validate_owned_todo(
    todo: Mapping[str, Any],
    current_user: Any,
    *,
    require_open: bool,
) -> None:
    user = require_text(current_user, "المستخدم", MAX_REFERENCE_LENGTH)
    if clean_text(todo.get("allocated_to"), MAX_REFERENCE_LENGTH) != user:
        raise PermissionError("لا يمكنك إدارة متابعة مخصصة لمستخدم آخر")
    if require_open and clean_text(todo.get("status"), 20) != "Open":
        raise ValueError("هذه المتابعة ليست مفتوحة")


def timeline_target(todo: Mapping[str, Any]) -> tuple[str, str]:
    reference_type = clean_text(todo.get("reference_type"), MAX_REFERENCE_LENGTH)
    reference_name = clean_text(todo.get("reference_name"), MAX_REFERENCE_LENGTH)
    if reference_type and reference_name:
        return reference_type, reference_name
    return "ToDo", require_text(todo.get("name"), "اسم المتابعة", MAX_REFERENCE_LENGTH)


def exact_close_args(todo: Mapping[str, Any]) -> dict[str, Any]:
    todo_name = require_text(todo.get("name"), "اسم المتابعة", MAX_REFERENCE_LENGTH)
    reference_type = require_text(
        todo.get("reference_type"),
        "نوع المستند المرجعي",
        MAX_REFERENCE_LENGTH,
    )
    reference_name = require_text(
        todo.get("reference_name"),
        "المستند المرجعي",
        MAX_REFERENCE_LENGTH,
    )
    allocated_to = require_text(
        todo.get("allocated_to"),
        "المستخدم المكلف",
        MAX_REFERENCE_LENGTH,
    )
    return {
        "doctype": reference_type,
        "name": reference_name,
        "todo": todo_name,
        "assign_to": allocated_to,
        "status": "Closed",
        "ignore_permissions": False,
    }


def assignment_args(
    *,
    reference_type: Any,
    reference_name: Any,
    description: Any,
    due_date: Any,
    priority: Any,
    allocated_to: Any,
    assigned_by: Any,
) -> dict[str, Any]:
    assignee = require_text(allocated_to, "المستخدم المكلف", MAX_REFERENCE_LENGTH)
    return {
        "doctype": require_text(
            reference_type,
            "نوع المستند المرجعي",
            MAX_REFERENCE_LENGTH,
        ),
        "name": require_text(reference_name, "المستند المرجعي", MAX_REFERENCE_LENGTH),
        "description": require_text(description, "وصف المتابعة", MAX_DESCRIPTION_LENGTH),
        "date": normalize_date(due_date, "تاريخ الاستحقاق"),
        "priority": normalize_priority(priority),
        "assign_to": json.dumps([assignee], ensure_ascii=False),
        "assigned_by": require_text(assigned_by, "منشئ المتابعة", MAX_REFERENCE_LENGTH),
    }


def timeline_comment(label: Any, value: Any, max_length: int) -> str:
    safe_label = html.escape(require_text(label, "عنوان التعليق", 140))
    safe_value = html.escape(require_text(value, safe_label, max_length)).replace("\n", "<br>")
    return f"<p><strong>{safe_label}:</strong></p><p>{safe_value}</p>"


def pagination(items: list[Any], limit_start: int, page_length: int) -> dict[str, Any]:
    has_more = len(items) > page_length
    visible_items = items[:page_length]
    return {
        "items": visible_items,
        "limit_start": limit_start,
        "page_length": page_length,
        "has_more": has_more,
        "next_start": limit_start + len(visible_items) if has_more else None,
    }
