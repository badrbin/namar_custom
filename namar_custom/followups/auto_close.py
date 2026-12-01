"""Close a document's open follow-ups when the document itself is finished.

A follow-up on a request that has since been completed or cancelled describes work
that no longer exists, and it stays "overdue" forever. The stages that count as
finished are chosen per workflow stage, in the Workflow form.

Only follow-ups that existed when the document was finished are closed. A follow-up
created on an already finished document (a complaint, a maintenance visit) is
deliberate and stays.

Closing uses the framework's own assignment function, so the document timeline, the
``_assign`` field and the linked inbox conversations follow as for a manual closure.
The one-time closure of the backlog does the same without the "assignment removed"
notification: nobody removed anything on the day it runs.
"""

from __future__ import annotations

from typing import Any

import frappe

from namar_custom.followups.approval_routing_settings import (
    HIDE_FIELD,
    STATE_DOCTYPE,
    _create_missing_custom_fields,
)
from namar_custom.followups.logic import clean_text, plain_text


CLOSE_FIELD = "custom_followups_close_on_entry"
DISABLE_CONFIG_KEY = "followup_auto_close_disabled"
REPORT_KEY = "namar_followup_auto_close_backlog_report"
STAGE_ENTRY_FIELD = "custom_workflow_state_entered_at"
BACKLOG_LIMIT = 5000
CHUNK_SIZE = 200
COMPLETED_NOTE = "أُقفلت متابعات هذا المستند المفتوحة تلقائيًا لاكتماله."
CANCELLED_NOTE = "أُقفلت متابعات هذا المستند المفتوحة تلقائيًا لإلغائه."


def get_auto_close_field_definitions() -> list[dict]:
    return [{
        "fieldname": CLOSE_FIELD,
        "label": "إقفال المتابعات عند دخول هذه المرحلة",
        "fieldtype": "Check",
        "default": "0",
        "insert_after": HIDE_FIELD,
        "description": (
            '<div dir="rtl" style="text-align:right">'
            "عند انتقال المستند إلى هذه المرحلة تُقفل متابعاته المفتوحة في متابعاتي تلقائيًا. "
            "المتابعات التي تُنشأ بعد وصوله إليها تبقى مفتوحة. فعّله للمراحل المكتملة أو الملغاة فقط."
            "</div>"
        ),
    }]


def configure_auto_close_fields() -> None:
    _create_missing_custom_fields(get_auto_close_field_definitions())


def initialize_finished_stages() -> int:
    """Stages already hidden from approvals as finished start with the setting on."""

    rows = frappe.get_all(
        STATE_DOCTYPE,
        filters={HIDE_FIELD: 1, CLOSE_FIELD: 0, "parenttype": "Workflow"},
        fields=["name", "parent"],
    )
    for row in rows:
        frappe.db.set_value(STATE_DOCTYPE, row.name, CLOSE_FIELD, 1, update_modified=False)
    for workflow in {row.parent for row in rows}:
        frappe.clear_document_cache("Workflow", workflow)
    return len(rows)


def _disabled() -> bool:
    return frappe.conf.get(DISABLE_CONFIG_KEY) in (True, 1, "1")


def finished_states(doctype: str) -> tuple[str | None, frozenset[str]]:
    """The workflow state field of a DocType and its stages that finish a document."""

    from frappe.model.workflow import get_workflow_name

    workflow_name = get_workflow_name(doctype)
    if not workflow_name:
        return None, frozenset()
    workflow = frappe.get_cached_doc("Workflow", workflow_name)
    states = frozenset(
        row.state
        for row in workflow.get("states") or ()
        if row.state and str(row.get(CLOSE_FIELD) or "0").strip() in ("1", "True", "true")
    )
    return workflow.workflow_state_field, states


def _log(context: str, doctype: Any, name: Any) -> None:
    # Housekeeping must never fail the business document it follows.
    try:
        frappe.log_error(title=f"Follow-up auto close failed ({context}): {doctype} {name}")
    except Exception:
        pass


def _close_quietly(doctype: str, name: str, todo_name: str) -> None:
    """What ``assign_to.set_status`` does, without notifying the assignee."""

    todo = frappe.get_doc("ToDo", todo_name)
    todo.status = "Closed"
    todo.save(ignore_permissions=True)
    if frappe.get_meta(doctype).get_field("assigned_to"):
        frappe.db.set_value(doctype, name, "assigned_to", None)


def close_document_followups(
    doctype: str, name: str, note: str, *, document=None, only=None, notify: bool = True
) -> int:
    """Close the open follow-ups of one document; ``only`` limits them to given ToDo names."""

    from frappe.desk.form import assign_to

    rows = frappe.get_all(
        "ToDo",
        filters={"reference_type": doctype, "reference_name": name, "status": "Open"},
        fields=["name", "allocated_to"],
        order_by="creation asc",
    )
    if only is not None:
        rows = [row for row in rows if row.name in only]
    if not rows:
        return 0

    savepoint = f"followup_auto_close_{frappe.generate_hash(length=10)}"
    frappe.db.savepoint(savepoint)
    try:
        for row in rows:
            if not notify:
                _close_quietly(doctype, name, row.name)
                continue
            assign_to.set_status(
                doctype,
                name,
                todo=row.name,
                assign_to=row.allocated_to,
                status="Closed",
                ignore_permissions=True,
            )
        (document or frappe.get_doc(doctype, name)).add_comment("Info", note)
    except Exception:
        frappe.db.rollback(save_point=savepoint)
        raise
    frappe.db.release_savepoint(savepoint)
    return len(rows)


def close_on_completion(doc, method: str | None = None) -> None:
    """``doc_events["*"].on_change``: the document has just entered a finished stage."""

    try:
        if _disabled():
            return
        state_field, states = finished_states(doc.doctype)
        if not states or not state_field or doc.get(state_field) not in states:
            return
        previous = doc.get_doc_before_save()
        # Without the state before this change there is no telling that the document
        # has only now been finished; a follow-up made afterwards must stay.
        if previous is None or previous.get(state_field) in states:
            return
        # A controller may write a field while it cancels (ERPNext sets the status
        # in before_cancel), which reaches this handler before ``on_cancel``.
        cancelling = int(doc.get("docstatus") or 0) == 2
        close_document_followups(
            doc.doctype, doc.name, CANCELLED_NOTE if cancelling else COMPLETED_NOTE, document=doc
        )
    except Exception:
        _log("completion", doc.doctype, doc.name)


def close_on_cancel(doc, method: str | None = None) -> None:
    """``doc_events["*"].on_cancel``."""

    try:
        if _disabled():
            return
        close_document_followups(doc.doctype, doc.name, CANCELLED_NOTE, document=doc)
    except Exception:
        _log("cancel", doc.doctype, doc.name)


def _stage_labels(states: frozenset[str]) -> frozenset[str]:
    """Finished stages as the workflow history records them.

    The framework writes the stage into the history in the language of the employee
    who took the action, so "Cancelled" also appears under its translations.
    """

    labels = set(states)
    try:
        languages = {
            row.get("language")
            for row in frappe.get_all("User", filters={"enabled": 1}, fields=["language"], distinct=True)
        }
        languages.add(frappe.db.get_default("lang"))
        for language in languages - {None, ""}:
            labels.update(frappe._(state, lang=language) for state in states)
    except Exception:
        # The untranslated names still match; an unmatched entry only keeps a follow-up open.
        pass
    return frozenset(labels)


def _finished_since(
    doctype: str,
    document,
    state_field: str | None,
    states: frozenset[str],
    labels: frozenset[str] | None = None,
) -> Any:
    """When the document was finished, or None while it is not finished or that is unknown."""

    state = document.get(state_field) if state_field else None
    labels = labels if labels is not None else states
    if states and state in states:
        history = frappe.get_all(
            "Comment",
            filters={
                "reference_doctype": doctype,
                "reference_name": document.name,
                "comment_type": "Workflow",
            },
            fields=["content", "creation"],
            order_by="creation desc",
            limit_page_length=200,
        )
        since = None
        # Walk back through the stages while they are finished ones: the document
        # was finished when it entered the first of them.
        for row in history:
            if plain_text(row.content) not in labels:
                break
            since = row.creation
        return since or document.get(STAGE_ENTRY_FIELD)
    if int(document.get("docstatus") or 0) == 2:
        return document.get("modified")
    return None


def close_backlog(dry_run: bool = True) -> dict[str, Any]:
    """Follow-ups that were open before their document was finished, closed or only counted."""

    report: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "open_followups": 0,
        "on_finished_documents": 0,
        "closed": 0,
        "kept_created_after": 0,
        "kept_unknown_time": 0,
        "errors": 0,
        "by_user": {},
    }
    todos = frappe.get_all(
        "ToDo",
        filters={"status": "Open", "reference_type": ["is", "set"], "reference_name": ["is", "set"]},
        fields=["name", "allocated_to", "creation", "reference_type", "reference_name"],
        order_by="creation asc",
        limit_page_length=BACKLOG_LIMIT,
    )
    report["open_followups"] = len(todos)
    by_doctype: dict[str, dict[str, list[Any]]] = {}
    for todo in todos:
        by_doctype.setdefault(todo.reference_type, {}).setdefault(todo.reference_name, []).append(todo)

    for doctype, documents in by_doctype.items():
        try:
            meta = frappe.get_meta(doctype)
            if meta.issingle or meta.istable or meta.is_virtual:
                continue
            state_field, states = finished_states(doctype)
            fields = ["name", "docstatus", "modified"]
            if state_field and meta.has_field(state_field):
                fields.append(state_field)
            else:
                state_field, states = None, frozenset()
            if meta.has_field(STAGE_ENTRY_FIELD):
                fields.append(STAGE_ENTRY_FIELD)
            labels = _stage_labels(states)
        except Exception:
            report["errors"] += 1
            _log("backlog", doctype, "")
            continue

        names = list(documents)
        for start in range(0, len(names), CHUNK_SIZE):
            for document in frappe.get_all(
                doctype,
                filters={"name": ["in", names[start : start + CHUNK_SIZE]]},
                fields=fields,
                limit_page_length=0,
            ):
                try:
                    since = _finished_since(doctype, document, state_field, states, labels)
                    is_finished = bool(
                        (states and document.get(state_field) in states)
                        or int(document.get("docstatus") or 0) == 2
                    )
                    if not is_finished:
                        continue
                    waiting = documents[document.name]
                    report["on_finished_documents"] += len(waiting)
                    if not since:
                        report["kept_unknown_time"] += len(waiting)
                        continue
                    finished_at = frappe.utils.get_datetime(since)
                    before = [
                        todo for todo in waiting
                        if frappe.utils.get_datetime(todo.creation) < finished_at
                    ]
                    report["kept_created_after"] += len(waiting) - len(before)
                    if not before:
                        continue
                    if not dry_run:
                        # A cancelled document says so, whatever its stage is called.
                        note = CANCELLED_NOTE if int(document.get("docstatus") or 0) == 2 else COMPLETED_NOTE
                        close_document_followups(
                            doctype,
                            document.name,
                            note,
                            only={todo.name for todo in before},
                            notify=False,
                        )
                    report["closed"] += len(before)
                    for todo in before:
                        user = clean_text(todo.allocated_to)
                        report["by_user"][user] = report["by_user"].get(user, 0) + 1
                except Exception:
                    report["errors"] += 1
                    _log("backlog", doctype, document.get("name"))
    return report


def preview_backlog() -> dict[str, Any]:
    """What ``close_backlog`` would close now, and what the one-time run did."""

    frappe.only_for("System Manager")
    stored = frappe.db.get_default(REPORT_KEY)
    return {"now": close_backlog(dry_run=True), "last_run": frappe.parse_json(stored) if stored else None}
