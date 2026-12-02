from __future__ import annotations

from typing import Any, Callable, TypeVar
from uuid import uuid4

import frappe
from frappe.desk.form import assign_to
from frappe.model.workflow import get_transitions, get_workflow_name, get_workflow_safe_globals, get_workflow_state_field
from frappe.utils import get_absolute_url, nowdate

from namar_custom.followups.approval_routing import role_routing
from namar_custom.followups.reference_access import quiet_reference_errors, reference_exists
from namar_custom.followups.logic import (
    APPROVAL_SEARCH_SCOPES,
    FOLLOWUP_SEARCH_SCOPES,
    MAX_DESCRIPTION_LENGTH,
    MAX_NOTE_LENGTH,
    MAX_REFERENCE_LENGTH,
    MAX_RESULT_LENGTH,
    STALE_AFTER_DAYS,
    assignment_args,
    classify_followup,
    clean_text,
    exact_close_args,
    image_count,
    normalize_bucket,
    normalize_date,
    normalize_priority,
    normalize_priority_filter,
    normalize_search,
    normalize_search_scope,
    open_followup_counts,
    order_open_followups,
    page_window,
    pagination,
    plain_multiline,
    plain_text,
    require_text,
    timeline_comment,
    timeline_target,
    todo_filters,
    validate_owned_todo,
)


TODO_FIELDS = (
    "name",
    "description",
    "status",
    "priority",
    "date",
    "allocated_to",
    "assigned_by",
    "assigned_by_full_name",
    "sender",
    "role",
    "reference_type",
    "reference_name",
    "creation",
    "modified",
)

# One employee's open follow-ups are read together so that they can be grouped
# and ordered; real lists are a few hundred at most.
OPEN_FOLLOWUP_LIMIT = 2000
STALE_CLOSE_BATCH = 50

WORKFLOW_ACTION_FIELDS = (
    "name",
    "status",
    "reference_doctype",
    "reference_name",
    "workflow_state",
    "user",
    "creation",
    "modified",
)

COMMENT_FIELDS = (
    "name",
    "comment_type",
    "content",
    "owner",
    "comment_email",
    "comment_by",
    "creation",
    "modified",
)

# The written comments of a document shown beside a message, a follow-up or an
# approval. Requests carry a handful; the limit only bounds an unusual one.
REFERENCE_COMMENT_FIELDS = ("name", "content", "owner", "comment_email", "comment_by", "creation")
REFERENCE_COMMENT_LIMIT = 200

T = TypeVar("T")


def _assert_authenticated() -> str:
    user = clean_text(frappe.session.user, MAX_REFERENCE_LENGTH)
    if not user or user == "Guest":
        frappe.throw(
            "يلزم تسجيل الدخول لاستخدام صفحة متابعاتي",
            frappe.PermissionError,
        )
    return user


def _logic(call: Callable[..., T], *args, **kwargs) -> T:
    try:
        return call(*args, **kwargs)
    except PermissionError as exc:
        frappe.throw(str(exc), frappe.PermissionError)
    except ValueError as exc:
        frappe.throw(str(exc), frappe.ValidationError)
    raise AssertionError("frappe.throw should have raised")


def _required(value: Any, label: str, max_length: int) -> str:
    return _logic(require_text, value, label, max_length)


def _todo_values(todo) -> dict[str, Any]:
    return {fieldname: todo.get(fieldname) for fieldname in TODO_FIELDS}


def _readable_reference_title(
    reference_type: Any,
    reference_name: Any,
    cache: dict[tuple[str, str], str] | None = None,
) -> str | None:
    doctype = clean_text(reference_type, MAX_REFERENCE_LENGTH)
    name = clean_text(reference_name, MAX_REFERENCE_LENGTH)
    if not doctype or not name:
        return None

    key = (doctype, name)
    if cache is not None and key in cache:
        return cache[key]

    title = name
    try:
        with quiet_reference_errors(frappe):
            if not reference_exists(frappe, doctype, name):
                if cache is not None:
                    cache[key] = title
                return title
            doc = frappe.get_doc(doctype, name)
            doc.check_permission("read")
    except (frappe.DoesNotExistError, frappe.PermissionError):
        pass
    else:
        title_field = doc.meta.get_title_field()
        if title_field and title_field != "name":
            title = plain_text(doc.get(title_field), 500) or name

    if cache is not None:
        cache[key] = title
    return title


def _requester(values: dict[str, Any]) -> tuple[Any, Any]:
    """Who asked for the follow-up.

    A follow-up made from a message is assigned by the employee to themself, so
    "assigned by" would only repeat their own name. ToDo's standard ``sender``
    carries the employee who sent the message.
    """

    sender = clean_text(values.get("sender"), MAX_REFERENCE_LENGTH)
    if sender and sender != values.get("allocated_to"):
        full_name = frappe.db.get_value("User", sender, "full_name")
        if full_name is not None:
            return sender, full_name or sender
    return values.get("assigned_by"), values.get("assigned_by_full_name")


def _remember_requester(todo_name: str, requested_by: Any, assignee: str) -> None:
    requester = clean_text(requested_by, MAX_REFERENCE_LENGTH)
    if not requester or requester == assignee:
        return

    # ``sender`` is validated as an email address whenever the ToDo is saved.
    if not frappe.utils.validate_email_address(requester) or not frappe.db.get_value(
        "User", requester, "name"
    ):
        return
    frappe.db.set_value("ToDo", todo_name, "sender", requester, update_modified=False)


def _serialize_todo(
    todo,
    current_date: str | None = None,
    reference_title_cache: dict[tuple[str, str], str] | None = None,
) -> dict[str, Any]:
    values = _todo_values(todo)
    values["requested_by"], values["requested_by_full_name"] = _requester(values)
    values.pop("sender", None)
    values["description"] = plain_text(values.get("description"), MAX_DESCRIPTION_LENGTH)
    values["description_format"] = "plain_text"
    values["allocated_to_full_name"] = (
        frappe.get_cached_value("User", values.get("allocated_to"), "full_name")
        if values.get("allocated_to")
        else None
    )
    current_date = current_date or nowdate()
    values["bucket"] = _logic(
        classify_followup,
        values.get("status"),
        values.get("date"),
        current_date,
    )
    if values.get("reference_type") and values.get("reference_name"):
        values["reference_route"] = get_absolute_url(
            values["reference_type"],
            values["reference_name"],
        )
        values["reference_title"] = _readable_reference_title(
            values["reference_type"],
            values["reference_name"],
            reference_title_cache,
        )
    else:
        values["reference_route"] = None
        values["reference_title"] = None
    return values


def _serialize_workflow_action(
    action,
    reference_title_cache: dict[tuple[str, str], str] | None = None,
    routing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    values = {fieldname: action.get(fieldname) for fieldname in WORKFLOW_ACTION_FIELDS}
    values["routing"] = routing if routing is not None else role_routing()
    if values.get("reference_doctype") and values.get("reference_name"):
        values["reference_route"] = get_absolute_url(
            values["reference_doctype"],
            values["reference_name"],
        )
        values["reference_title"] = _readable_reference_title(
            values["reference_doctype"],
            values["reference_name"],
            reference_title_cache,
        )
    else:
        values["reference_route"] = None
        values["reference_title"] = None
    return values


def _serialize_comment(comment) -> dict[str, Any]:
    values = {fieldname: comment.get(fieldname) for fieldname in COMMENT_FIELDS}
    values["content"] = plain_text(values.get("content"), MAX_NOTE_LENGTH)
    values["content_format"] = "plain_text"
    return values


def _reference_summary(doc) -> dict[str, Any]:
    title_field = doc.meta.get_title_field()
    title = doc.name if not title_field or title_field == "name" else doc.get(title_field) or doc.name
    workflow_name = get_workflow_name(doc.doctype)
    workflow_state_field = get_workflow_state_field(workflow_name) if workflow_name else None
    workflow_state = doc.get(workflow_state_field) if workflow_state_field else None
    return {
        "doctype": doc.doctype,
        "name": doc.name,
        "title": plain_text(title, 500),
        "route": get_absolute_url(doc.doctype, doc.name),
        "owner": doc.get("owner"),
        "modified": doc.get("modified"),
        "docstatus": doc.get("docstatus"),
        "status": doc.get("status") if doc.meta.has_field("status") else None,
        "workflow_state": workflow_state,
    }


def _get_owned_todo(
    todo_name: Any,
    *,
    require_open: bool,
    require_write: bool = False,
    for_update: bool = False,
):
    user = _assert_authenticated()
    name = _required(todo_name, "اسم المتابعة", MAX_REFERENCE_LENGTH)
    if for_update:
        frappe.db.get_value("ToDo", name, "name", for_update=True)

    todo = frappe.get_doc("ToDo", name)
    todo.check_permission("read")
    if require_write:
        todo.check_permission("write")
    _logic(validate_owned_todo, todo.as_dict(), user, require_open=require_open)
    return todo


def _get_reference_doc(todo, permission_type: str = "read"):
    target_doctype, target_name = _logic(timeline_target, todo.as_dict())
    doc = todo if target_doctype == "ToDo" and target_name == todo.name else frappe.get_doc(
        target_doctype,
        target_name,
    )
    doc.check_permission(permission_type)
    return doc


def _get_timeline(reference_doc, limit: int = 100) -> list[dict[str, Any]]:
    reference_doc.check_permission("read")
    comments = frappe.get_all(
        "Comment",
        fields=list(COMMENT_FIELDS),
        filters={
            "reference_doctype": reference_doc.doctype,
            "reference_name": reference_doc.name,
        },
        order_by="creation desc",
        limit_page_length=limit,
    )
    return [_serialize_comment(comment) for comment in comments]


def _comment_author(row) -> str:
    return clean_text(row.get("owner") or row.get("comment_email"), MAX_REFERENCE_LENGTH)


def reference_comments(reference_doc, limit: int = REFERENCE_COMMENT_LIMIT) -> dict[str, Any]:
    """What people wrote on a document, newest first, with who wrote it.

    Only written comments: stage changes, assignments, attachments and the rest of
    the activity stay in the document itself. Whoever may read the document may
    read them, as in its own form.

    The author is the account that wrote the comment (its owner), as the form
    shows it: it follows an account whose address was changed, while the address
    stored with the comment stays as it was typed in at the time.
    """

    reference_doc.check_permission("read")
    rows = frappe.get_all(
        "Comment",
        fields=list(REFERENCE_COMMENT_FIELDS),
        filters={
            "reference_doctype": reference_doc.doctype,
            "reference_name": reference_doc.name,
            "comment_type": "Comment",
        },
        order_by="creation desc, name desc",
        limit_page_length=limit + 1,
    )
    visible = rows[:limit]
    authors = {_comment_author(row) for row in visible} - {""}
    full_names = {
        user.get("name"): user.get("full_name")
        for user in (
            frappe.get_all("User", filters={"name": ["in", sorted(authors)]}, fields=["name", "full_name"])
            if authors
            else []
        )
    }
    items = []
    for row in visible:
        author = _comment_author(row)
        items.append(
            {
                "name": row.get("name"),
                "author": author,
                "author_name": full_names.get(author) or clean_text(row.get("comment_by"), 140) or author,
                "creation": row.get("creation"),
                "content": plain_multiline(row.get("content"), MAX_NOTE_LENGTH),
                "content_format": "plain_text",
                # Pictures stay in the document; the page only says that they are there.
                "images": image_count(row.get("content")),
            }
        )
    return {"comments": items, "comments_has_more": len(rows) > limit}


def _add_timeline_comment(reference_doc, label: str, value: Any, max_length: int):
    reference_doc.check_permission("read")
    content = _logic(timeline_comment, label, value, max_length)
    return reference_doc.add_comment("Comment", content)


def _close_exact_todo(todo) -> None:
    if todo.reference_type and todo.reference_name:
        args = _logic(exact_close_args, todo.as_dict())
        assign_to.set_status(**args)
        return

    # ToDo مستقل بلا مرجع؛ لا يستطيع assign_to.set_status التعامل معه.
    todo.status = "Closed"
    todo.save()


def _followup_search_filters(search: str, search_scope: str = "all") -> list[list[str]]:
    if not search:
        return []
    pattern = f"%{search}%"
    fields = {
        "document": ("reference_name",),
        "doctype": ("reference_type",),
        "employee": ("assigned_by", "assigned_by_full_name", "sender"),
        "content": ("description",),
        "all": (
            "description",
            "reference_type",
            "reference_name",
            "assigned_by",
            "assigned_by_full_name",
            "sender",
        ),
    }
    return [["ToDo", fieldname, "like", pattern] for fieldname in fields[search_scope]]


def _approval_search_filters(search: str, search_scope: str = "all") -> list[list[str]]:
    if not search:
        return []
    pattern = f"%{search}%"
    fields = {
        "document": ("reference_name",),
        "doctype": ("reference_doctype",),
        "state": ("workflow_state",),
        "all": ("reference_doctype", "reference_name", "workflow_state"),
    }
    return [
        ["Workflow Action", fieldname, "like", pattern]
        for fieldname in fields[search_scope]
    ]


def _approval_index_enabled() -> bool:
    return frappe.conf.get("followup_approval_index_enabled") in (True, 1, "1")


def _approval_direct_enabled() -> bool:
    # Takes precedence over the projection: the worklist is then read straight
    # from the business documents with native permission-aware list queries.
    return frappe.conf.get("followup_approval_direct_enabled") in (True, 1, "1")


def _log_direct_failure(context: str) -> None:
    # Diagnostic only; logging must never turn a handled failure into an HTTP error.
    try:
        frappe.log_error(title=f"Direct approval worklist failed: {context}", defer_insert=True)
    except Exception:
        pass


def _index_unavailable() -> dict[str, Any]:
    # A worklist failure must not break the inbox/followups or silently return
    # the old, expensive resolver. Unknown is not a successful zero count.
    return {"open": None, "state": "error", "message": "تعذر تحديث الموافقات. حاول مجددًا لاحقًا."}


def _approval_counts() -> dict[str, Any]:
    if _approval_direct_enabled():
        # An unexpected failure is unknown, never a successful zero, and never a
        # silent switch to the projection or to the retired synchronous resolver.
        try:
            from namar_custom.followups import approval_direct

            return approval_direct.read_counts(frappe.session.user)
        except Exception:
            _log_direct_failure("counts")
            return _index_unavailable()
    if _approval_index_enabled():
        try:
            from namar_custom.followups import approval_index

            return approval_index.read_counts(frappe.session.user)
        except Exception:
            return _index_unavailable()
    # Disabled means the native, permission-aware SQL path only. Removing the
    # emergency flag must NEVER reactivate synchronous all-document routing.
    # get_list تُبقي Permission Query القياسي لـ Workflow Action مطبقًا حتى
    # مع حقل تجميعي؛ لذلك يطابق العدد نفس نطاق العناصر المرئية للمستخدم.
    rows = frappe.get_list(
        "Workflow Action",
        fields=["count(name) as count"],
        filters={"status": "Open"},
        limit_page_length=1,
    )
    open_count = rows[0].get("count") if rows else 0
    return {"open": int(open_count or 0)}


def _followup_open_count(user: str) -> int:
    # get_list مقصودة حتى يبقى Permission Query مطبقًا، إضافة إلى قيد المكلّف.
    rows = frappe.get_list(
        "ToDo",
        fields=["count(name) as count"],
        filters={"allocated_to": user, "status": "Open"},
        limit_page_length=1,
    )
    open_count = rows[0].get("count") if rows else 0
    return int(open_count or 0)


def _followup_overdue_count(user: str, current_date: str) -> int:
    # الشارة العلوية تعرض المتأخر فقط، مع نفس Permission Query المستخدم
    # لعداد المفتوح، حتى لا يتسع نطاق العدد عن العناصر المرئية للمستخدم.
    rows = frappe.get_list(
        "ToDo",
        fields=["count(name) as count"],
        filters=_logic(todo_filters, "overdue", user, current_date),
        limit_page_length=1,
    )
    overdue_count = rows[0].get("count") if rows else 0
    return int(overdue_count or 0)


def get_my_followups_counts() -> dict[str, Any]:
    user = _assert_authenticated()

    # Import محلي لتجنب الدوران؛ mentions.service يعتمد أصلًا على هذه الخدمة.
    from namar_custom.mentions import service as mention_service

    approval_counts = _approval_counts()
    approval_status = approval_counts.get("state", "ready")
    approval_count = approval_counts.get("open") if approval_status == "ready" else None
    counts = {
        "mentions": int(mention_service.get_open_mention_count()),
        "followups": _followup_open_count(user),
        "approvals": int(approval_count) if approval_count is not None else None,
    }
    counts["total"] = sum(counts.values()) if counts["approvals"] is not None else None

    # نحافظ على counts بوصفها كل المفتوح حتى لا يتغير عقد عدادات الصفحة.
    # attention_counts هي العقد المخصص للشارات الملونة في الشريط العلوي.
    attention_counts = {
        "mentions": counts["mentions"],
        "followups": _followup_overdue_count(user, nowdate()),
        "approvals": counts["approvals"],
    }
    attention_counts["total"] = sum(attention_counts.values()) if counts["approvals"] is not None else None
    result = {
        "counts": counts,
        "attention_counts": attention_counts,
        "approval_status": approval_status,
        "approval_message": approval_counts.get("message", ""),
    }
    if approval_counts.get("mode"):
        result["approval_mode"] = approval_counts["mode"]
    return result


def _open_followup_rows(user: str, priority: str = "", search_filters: list | None = None) -> list[Any]:
    # get_list keeps the Permission Query applied in addition to the assignee.
    filters: dict[str, Any] = {"allocated_to": user, "status": "Open"}
    if priority:
        filters["priority"] = priority
    return frappe.get_list(
        "ToDo",
        fields=list(TODO_FIELDS),
        filters=filters,
        or_filters=search_filters or [],
        order_by="date asc, modified desc",
        limit_start=0,
        limit_page_length=OPEN_FOLLOWUP_LIMIT,
    )


def _followup_counts(user: str, current_date: str, priority: str = "", open_rows: list | None = None) -> dict[str, int]:
    rows = open_rows if open_rows is not None else _open_followup_rows(user, priority)
    counts = _logic(open_followup_counts, rows, current_date)
    counts["recent"] = frappe.db.count(
        "ToDo",
        filters=_logic(todo_filters, "recent", user, current_date, priority),
    )
    return counts


def get_followups(
    bucket: str = "all",
    search: str = "",
    limit_start: int | str = 0,
    page_length: int | str = 50,
    priority: str = "",
    search_scope: str = "all",
) -> dict[str, Any]:
    user = _assert_authenticated()
    normalized_bucket = _logic(normalize_bucket, bucket)
    normalized_search = normalize_search(search)
    normalized_search_scope = _logic(
        normalize_search_scope,
        search_scope,
        FOLLOWUP_SEARCH_SCOPES,
    )
    normalized_priority = _logic(normalize_priority_filter, priority)
    start, length, query_length = page_window(limit_start, page_length)
    current_date = nowdate()
    search_filters = _followup_search_filters(normalized_search, normalized_search_scope)

    if normalized_bucket == "recent":
        rows = frappe.get_list(
            "ToDo",
            fields=list(TODO_FIELDS),
            filters=_logic(todo_filters, normalized_bucket, user, current_date, normalized_priority),
            or_filters=search_filters,
            order_by="modified desc",
            limit_start=start,
            limit_page_length=query_length,
        )
        counts = _followup_counts(user, current_date, normalized_priority)
    else:
        # The working list is grouped and ordered here: due today, then what became
        # overdue most recently, then what comes next. Stale follow-ups stand apart.
        matching = _open_followup_rows(user, normalized_priority, search_filters)
        counts = _followup_counts(
            user,
            current_date,
            normalized_priority,
            open_rows=None if normalized_search else matching,
        )
        ordered = _logic(order_open_followups, matching, normalized_bucket, current_date)
        rows = ordered[start : start + query_length]

    reference_title_cache: dict[tuple[str, str], str] = {}
    serialized = [
        _serialize_todo(row, current_date, reference_title_cache)
        for row in rows[:length]
    ]
    result = pagination([*serialized, *rows[length:]], start, length)
    result.update(
        {
            "bucket": normalized_bucket,
            "search": normalized_search,
            "search_scope": normalized_search_scope,
            "priority": normalized_priority,
            "today": current_date,
            "stale_after_days": STALE_AFTER_DAYS,
            "counts": counts,
        }
    )
    return result


def get_followup_detail(todo_name: str) -> dict[str, Any]:
    todo = _get_owned_todo(todo_name, require_open=False)
    reference_doc = _get_reference_doc(todo)
    return {
        "followup": _serialize_todo(todo),
        "reference": _reference_summary(reference_doc),
        "timeline": _get_timeline(reference_doc),
        **reference_comments(reference_doc),
        "permissions": {
            "can_complete": todo.status == "Open" and todo.has_permission("write"),
            "can_reschedule": todo.status == "Open" and todo.has_permission("write"),
            "can_add_note": reference_doc.has_permission("read"),
        },
    }


def _optional_result(result: Any) -> str:
    """The result is the employee's to give; closing never waits for a filler word."""

    text = clean_text(result)
    if len(text) > MAX_RESULT_LENGTH:
        frappe.throw(
            f"نتيجة المتابعة تتجاوز الحد الأعلى وهو {MAX_RESULT_LENGTH} حرفًا",
            frappe.ValidationError,
        )
    return text


def complete_followup(todo_name: str, result: str = "") -> dict[str, Any]:
    result_text = _optional_result(result)
    todo = _get_owned_todo(
        todo_name,
        require_open=True,
        require_write=True,
        for_update=True,
    )
    reference_doc = _get_reference_doc(todo)
    comment = (
        _add_timeline_comment(reference_doc, "نتيجة المتابعة", result_text, MAX_RESULT_LENGTH)
        if result_text
        else None
    )
    _close_exact_todo(todo)
    completed = frappe.get_doc("ToDo", todo.name)
    return {
        "followup": _serialize_todo(completed),
        "result_comment": _serialize_comment(comment) if comment else None,
    }


def complete_and_schedule_next(
    todo_name: str,
    result: str,
    next_date: str,
    description: str | None = None,
    priority: str | None = None,
) -> dict[str, Any]:
    # Import محلي لتجنب دوران mentions.service -> followups.service.
    from namar_custom.mentions import events as mention_events

    result_text = _optional_result(result)
    normalized_next_date = _logic(normalize_date, next_date, "تاريخ المتابعة القادمة")
    todo = _get_owned_todo(
        todo_name,
        require_open=True,
        require_write=True,
        for_update=True,
    )
    if not todo.reference_type or not todo.reference_name:
        frappe.throw(
            "لا يمكن جدولة متابعة تالية لمتابعة بلا مستند مرجعي",
            frappe.ValidationError,
        )

    reference_doc = _get_reference_doc(todo)
    next_description = (
        _required(description, "وصف المتابعة القادمة", MAX_DESCRIPTION_LENGTH)
        if description is not None
        else _required(todo.description, "وصف المتابعة القادمة", MAX_DESCRIPTION_LENGTH)
    )
    next_priority = _logic(normalize_priority, priority, todo.priority or "Medium")

    duplicate_name = frappe.db.get_value(
        "ToDo",
        {
            "reference_type": todo.reference_type,
            "reference_name": todo.reference_name,
            "allocated_to": todo.allocated_to,
            "status": "Open",
            "name": ["!=", todo.name],
        },
        "name",
        for_update=True,
    )
    if duplicate_name:
        frappe.throw(
            f"توجد متابعة مفتوحة أخرى على المستند نفسه: {duplicate_name}",
            frappe.ValidationError,
        )

    savepoint = f"followups_next_{uuid4().hex[:12]}"
    frappe.db.savepoint(savepoint)
    try:
        result_comment = (
            _add_timeline_comment(reference_doc, "نتيجة المتابعة", result_text, MAX_RESULT_LENGTH)
            if result_text
            else None
        )
        with mention_events.suppress_todo_mention_sync(todo.name):
            _close_exact_todo(todo)

        args = _logic(
            assignment_args,
            reference_type=todo.reference_type,
            reference_name=todo.reference_name,
            description=next_description,
            due_date=normalized_next_date,
            priority=next_priority,
            allocated_to=todo.allocated_to,
            assigned_by=frappe.session.user,
        )
        assign_to.add(args)

        next_name = frappe.db.get_value(
            "ToDo",
            {
                "reference_type": todo.reference_type,
                "reference_name": todo.reference_name,
                "allocated_to": todo.allocated_to,
                "status": "Open",
                "name": ["!=", todo.name],
            },
            "name",
            order_by="creation desc",
            for_update=True,
        )
        if not next_name:
            frappe.throw(
                "لم يتم إنشاء المتابعة القادمة؛ لم تُغلق المتابعة الحالية",
                frappe.ValidationError,
            )
        # The next follow-up answers the same request.
        _remember_requester(next_name, todo.get("sender"), todo.allocated_to)
        next_todo = frappe.get_doc("ToDo", next_name)
        mention_events.transfer_linked_mentions_to_next_todo(todo, next_todo)
    except Exception:
        frappe.db.rollback(save_point=savepoint)
        raise
    else:
        frappe.db.release_savepoint(savepoint)

    completed = frappe.get_doc("ToDo", todo.name)
    return {
        "completed_followup": _serialize_todo(completed),
        "next_followup": _serialize_todo(next_todo),
        "result_comment": _serialize_comment(result_comment) if result_comment else None,
    }


def reschedule_followup(todo_name: str, new_date: str) -> dict[str, Any]:
    normalized_date = _logic(normalize_date, new_date, "تاريخ الاستحقاق الجديد")
    todo = _get_owned_todo(
        todo_name,
        require_open=True,
        require_write=True,
        for_update=True,
    )
    todo.date = normalized_date
    todo.save()
    return {"followup": _serialize_todo(todo)}


def add_followup_note(todo_name: str, note: str) -> dict[str, Any]:
    note_text = _required(note, "الملاحظة", MAX_NOTE_LENGTH)
    todo = _get_owned_todo(todo_name, require_open=False)
    reference_doc = _get_reference_doc(todo)
    comment = _add_timeline_comment(
        reference_doc,
        "ملاحظة متابعة",
        note_text,
        MAX_NOTE_LENGTH,
    )
    return {"comment": _serialize_comment(comment)}


def _assert_enabled_user(user: str) -> None:
    enabled = frappe.db.get_value("User", user, "enabled")
    if enabled is None:
        frappe.throw("المستخدم المكلف غير موجود", frappe.ValidationError)
    if not int(enabled):
        frappe.throw(
            "لا يمكن إسناد متابعة إلى مستخدم معطل",
            frappe.ValidationError,
        )


def create_followup(
    reference_type: str,
    reference_name: str,
    description: str,
    due_date: str,
    priority: str = "Medium",
    allocated_to: str | None = None,
    requested_by: str | None = None,
) -> dict[str, Any]:
    user = _assert_authenticated()
    args = _logic(
        assignment_args,
        reference_type=reference_type,
        reference_name=reference_name,
        description=description,
        due_date=due_date,
        priority=priority,
        allocated_to=allocated_to or user,
        assigned_by=user,
    )
    assignee = _required(allocated_to or user, "المستخدم المكلف", MAX_REFERENCE_LENGTH)
    _assert_enabled_user(assignee)

    reference_doc = frappe.get_doc(args["doctype"], args["name"])
    reference_doc.check_permission("read")
    existing_name = frappe.db.get_value(
        "ToDo",
        {
            "reference_type": args["doctype"],
            "reference_name": args["name"],
            "allocated_to": assignee,
            "status": "Open",
        },
        "name",
        for_update=True,
    )
    if existing_name:
        frappe.throw(
            "توجد متابعة مفتوحة لهذا المستخدم على المستند نفسه",
            frappe.ValidationError,
        )

    assign_to.add(args)
    todo_name = frappe.db.get_value(
        "ToDo",
        {
            "reference_type": args["doctype"],
            "reference_name": args["name"],
            "allocated_to": assignee,
            "status": "Open",
        },
        "name",
        order_by="creation desc",
    )
    if not todo_name:
        frappe.throw("لم يتم إنشاء المتابعة", frappe.ValidationError)
    _remember_requester(todo_name, requested_by, assignee)
    return {"followup": _serialize_todo(frappe.get_doc("ToDo", todo_name))}


def _close_stale_todo(todo) -> None:
    """Close an old follow-up even when its document can no longer be opened."""

    savepoint = f"followups_stale_{uuid4().hex[:12]}"
    frappe.db.savepoint(savepoint)
    try:
        with quiet_reference_errors(frappe):
            _close_exact_todo(todo)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        frappe.db.rollback(save_point=savepoint)
        todo.reload()
        todo.status = "Closed"
        todo.save()
    else:
        frappe.db.release_savepoint(savepoint)


def close_stale_followups() -> dict[str, Any]:
    """Close a batch of the employee's own stale follow-ups; the page repeats until none is left."""

    user = _assert_authenticated()
    filters = _logic(todo_filters, "stale", user, nowdate())
    rows = frappe.get_list(
        "ToDo",
        fields=["name"],
        filters=filters,
        order_by="date asc, modified asc",
        limit_start=0,
        limit_page_length=STALE_CLOSE_BATCH,
    )
    closed = 0
    for row in rows:
        todo = _get_owned_todo(row.get("name"), require_open=True, require_write=True, for_update=True)
        _close_stale_todo(todo)
        closed += 1
    remaining = frappe.get_list(
        "ToDo", fields=["count(name) as count"], filters=filters, limit_page_length=1
    )
    return {
        "closed": closed,
        "remaining": int((remaining[0].get("count") if remaining else 0) or 0),
    }


def get_approvals(
    search: str = "",
    limit_start: int | str = 0,
    page_length: int | str = 50,
    search_scope: str = "all",
) -> dict[str, Any]:
    user = _assert_authenticated()
    normalized_search = normalize_search(search)
    normalized_search_scope = _logic(
        normalize_search_scope,
        search_scope,
        APPROVAL_SEARCH_SCOPES,
    )
    start, length, query_length = page_window(limit_start, page_length)

    if _approval_direct_enabled():
        return _get_direct_approvals(user, normalized_search, normalized_search_scope, start, length)
    if _approval_index_enabled():
        return _get_indexed_approvals(
            user, normalized_search, normalized_search_scope, start, length, query_length
        )

    filters = {"status": "Open"}
    rows = frappe.get_list(
        "Workflow Action",
        fields=list(WORKFLOW_ACTION_FIELDS),
        filters=filters,
        or_filters=_approval_search_filters(normalized_search, normalized_search_scope),
        order_by="modified desc",
        limit_start=start,
        limit_page_length=query_length,
    )
    reference_title_cache: dict[tuple[str, str], str] = {}
    result = pagination(
        [
            _serialize_workflow_action(row, reference_title_cache)
            for row in rows
        ],
        start,
        length,
    )
    result["search"] = normalized_search
    result["search_scope"] = normalized_search_scope
    result["counts"] = _approval_counts()
    return result


def _pending_approval_page(search, scope, start, length, state="updating", message=""):
    result = pagination([], start, length)
    result.update({
        "search": search,
        "search_scope": scope,
        "status": state,
        "message": message or "جار تحديث الموافقات",
        "counts": {"open": None},
    })
    return result


def _get_direct_approvals(user, search, scope, start, length):
    try:
        from namar_custom.followups import approval_direct

        page = approval_direct.read_page(
            user, search=search, search_field=scope, start=start, page_length=length
        )
    except Exception:
        _log_direct_failure("list")
        return _pending_approval_page(
            search, scope, start, length, "error", _index_unavailable()["message"]
        )
    result = {
        "items": page["items"],
        "limit_start": start,
        "page_length": length,
        "has_more": page["has_more"],
        "next_start": page["next_start"],
        "search": search,
        "search_scope": scope,
        "status": "ready",
        "mode": page["mode"],
        "counts": {"open": page["open"]},
    }
    if not search:
        # The page and the counter come from one stage plan; a search result has
        # no cheap exact total, so the interface shows what it has loaded.
        result["total"] = page["open"]
    return result


def _get_direct_approval_detail(user, key):
    from namar_custom.followups import approval_direct

    try:
        with quiet_reference_errors(frappe):
            detail = approval_direct.read_detail(user, key)
    except (frappe.PermissionError, frappe.DoesNotExistError):
        frappe.throw(
            "الموافقة غير متاحة لك أو لم تعد مفتوحة",
            frappe.PermissionError,
        )
    reference_doc = detail["document"]
    return {
        "approval": detail["item"],
        "reference": _reference_summary(reference_doc),
        "available_actions": detail["available_actions"],
        "permitted_roles": detail["permitted_roles"],
        "timeline": _get_timeline(reference_doc),
        **reference_comments(reference_doc),
        "mode": approval_direct.MODE,
    }


def apply_approval_action(action_name: str, action: str, expected_state: str) -> dict[str, Any]:
    """Take one workflow action on a waiting document without opening its form.

    The action goes through the framework's own ``apply_workflow``: role,
    self-approval and condition rules, and every validation of the document, apply
    exactly as from the form. The stage the employee was looking at is required so
    that a document which has moved on is never advanced twice.
    """

    user = _assert_authenticated()
    if not _approval_direct_enabled():
        frappe.throw("تنفيذ الإجراء من متابعاتي غير متاح في هذا الوضع.", frappe.ValidationError)
    key = _required(action_name, "اسم الموافقة", MAX_REFERENCE_LENGTH * 2 + 2)
    workflow_action = _required(action, "الإجراء", MAX_REFERENCE_LENGTH)
    displayed_state = _required(expected_state, "مرحلة المستند", MAX_REFERENCE_LENGTH)

    from namar_custom.followups import approval_direct

    unavailable = "الموافقة غير متاحة لك أو لم تعد مفتوحة"
    parts = approval_direct.split_key(key)
    if not parts:
        frappe.throw(unavailable, frappe.PermissionError)
    doctype, name = parts
    try:
        with quiet_reference_errors(frappe):
            # One employee at a time per document: a second click waits here and
            # then sees the stage the first one left.
            if not reference_exists(frappe, doctype, name, for_update=True):
                raise frappe.DoesNotExistError
            detail = approval_direct.read_detail(user, key)
    except (frappe.PermissionError, frappe.DoesNotExistError):
        frappe.throw(unavailable, frappe.PermissionError)

    current_state = clean_text(detail["item"].get("workflow_state"), MAX_REFERENCE_LENGTH)
    if displayed_state != current_state:
        frappe.throw(
            "تغيّرت مرحلة المستند منذ عرضه. راجع مرحلته الحالية ثم أعد المحاولة.",
            frappe.ValidationError,
        )
    if workflow_action not in {row.get("action") for row in detail["available_actions"]}:
        frappe.throw("هذا الإجراء غير متاح لك في مرحلة المستند الحالية.", frappe.PermissionError)

    frappe.model.workflow.apply_workflow(detail["document"], workflow_action)
    state_field = get_workflow_state_field(get_workflow_name(doctype))
    return {
        "reference_doctype": doctype,
        "reference_name": name,
        "action": workflow_action,
        "previous_state": current_state,
        "workflow_state": frappe.db.get_value(doctype, name, state_field) if state_field else None,
    }


def _get_indexed_approvals(user, search, scope, start, length, query_length):
    try:
        from namar_custom.followups import approval_index

        page = approval_index.read_page(
            user, search=search, search_field=scope, start=start, page_length=query_length
        )
        state = page.get("state", "error")
        if state != "ready":
            return _pending_approval_page(search, scope, start, length, state, page.get("message", ""))
        rows = page.get("items", [])
        # Revalidate only this bounded page with the CURRENT native permission
        # query. Recipient projection is routing, never authorization.
        names = [row["name"] for row in rows]
        permitted = frappe.get_list(
            "Workflow Action",
            filters={"name": ["in", names], "status": "Open"},
            fields=list(WORKFLOW_ACTION_FIELDS),
            limit_page_length=query_length,
        ) if names else []
        permitted_by_name = {row["name"]: row for row in permitted}
        titles = {}
        serialized = []
        for row in rows:
            current = permitted_by_name.get(row["name"])
            if current is None or any(
                str(current.get(field) or "") != str(row.get(field) or "")
                for field in ("modified", "workflow_state", "reference_doctype", "reference_name")
            ):
                return _pending_approval_page(search, scope, start, length)
            key = (current.get("reference_doctype"), current.get("reference_name"))
            if key not in titles:
                with quiet_reference_errors(frappe):
                    document = frappe.get_doc(*key)
                    document.check_permission("read")
                title_field = document.meta.get_title_field()
                titles[key] = plain_text(document.get(title_field), 500) if title_field else document.name
                titles[key] = titles[key] or document.name
            serialized.append(_serialize_workflow_action(current, titles, row.get("routing")))
        # Prevent a policy/permission invalidation committed during page hydration
        # from being returned as a fresh count/list generation.
        final_counts = approval_index.read_counts(user)
        if final_counts.get("state") != "ready" or final_counts.get("generation") != page.get("generation"):
            return _pending_approval_page(search, scope, start, length)
        if not approval_index.verify_snapshot(
            page.get("generation"), {row["name"]: row.get("_index_revision") for row in rows}
        ):
            return _pending_approval_page(search, scope, start, length)
        result = pagination(serialized, start, length)
        result.update({
            "search": search, "search_scope": scope, "status": "ready",
            "counts": {"open": final_counts.get("open")},
        })
        return result
    except (frappe.PermissionError, frappe.DoesNotExistError):
        return _pending_approval_page(search, scope, start, length)
    except Exception:
        return _pending_approval_page(
            search, scope, start, length, "error", _index_unavailable()["message"]
        )


def get_approval_detail(action_name: str) -> dict[str, Any]:
    user = _assert_authenticated()

    if _approval_direct_enabled():
        # The key names a business document, which may be longer than a single name.
        key = _required(action_name, "اسم الموافقة", MAX_REFERENCE_LENGTH * 2 + 2)
        return _get_direct_approval_detail(user, key)

    name = _required(action_name, "اسم الموافقة", MAX_REFERENCE_LENGTH)

    # نتحقق بالقائمة ذات Permission Query بدل get_all أو قراءة DB مباشرة.
    permitted = frappe.get_list(
        "Workflow Action",
        fields=list(WORKFLOW_ACTION_FIELDS),
        filters={"name": name, "status": "Open"},
        limit_page_length=1,
    )
    if not permitted:
        frappe.throw(
            "الموافقة غير متاحة لك أو لم تعد مفتوحة",
            frappe.PermissionError,
        )

    if _approval_index_enabled():
        from namar_custom.followups import approval_index

        index_state = approval_index.read_counts(user, verify_current=False)
        if index_state.get("state") != "ready":
            return {"status": index_state.get("state", "error"), "message": index_state.get("message", "جار تحديث الموافقات")}
        action_snapshot = approval_index.assert_visible(user, name, with_snapshot=True)
        routing = action_snapshot["routing"]
    else:
        routing = role_routing()

    action = frappe.get_doc("Workflow Action", name)
    if not action.reference_doctype or not action.reference_name:
        frappe.throw("الموافقة لا تحتوي مستندًا مرجعيًا", frappe.ValidationError)

    reference_doc = frappe.get_doc(action.reference_doctype, action.reference_name)
    reference_doc.check_permission("read")
    transitions = get_transitions(reference_doc)
    available_actions = [
        {
            "action": row.get("action"),
            "next_state": row.get("next_state"),
            "allowed": row.get("allowed"),
        }
        for row in transitions
        if row.get("action")
    ]
    detail = {
        "approval": _serialize_workflow_action(action, routing=routing),
        "reference": _reference_summary(reference_doc),
        "available_actions": available_actions,
        "permitted_roles": [row.role for row in action.get("permitted_roles") or []],
        "timeline": _get_timeline(reference_doc),
        **reference_comments(reference_doc),
    }
    if _approval_index_enabled():
        approval_index.assert_visible(user, name)
        final_state = approval_index.read_counts(user)
        if final_state.get("state") != "ready" or final_state.get("generation") != index_state.get("generation"):
            return {"status": "updating", "message": "جار تحديث الموافقات"}
        if not approval_index.verify_snapshot(action_snapshot["generation"], {name: action_snapshot["revision"]}):
            return {"status": "updating", "message": "جار تحديث الموافقات"}
    return detail
