from __future__ import annotations

import frappe

from namar_custom.followups.service import _remember_requester


THREAD_DOCTYPE = "Namar Mention Thread"
EVENT_DOCTYPE = "Namar Mention Event"


def execute() -> None:
    """Follow-ups already made from a message learn who sent that message.

    New conversions store the sender as they are made. For the existing ones the
    sender is the employee whose message was the latest when the conversation
    was converted. Housekeeping only: a failure is logged and never stops a site
    update.
    """

    try:
        if not (frappe.db.table_exists(THREAD_DOCTYPE) and frappe.db.table_exists(EVENT_DOCTYPE)):
            return
        threads = frappe.get_all(
            THREAD_DOCTYPE,
            filters={"converted_to_todo": ["is", "set"]},
            fields=["name", "for_user", "converted_to_todo", "converted_at", "latest_from_user"],
            limit_page_length=0,
        )
        for thread in threads:
            todo = frappe.db.get_value(
                "ToDo", thread.converted_to_todo, ["name", "sender", "allocated_to"], as_dict=True
            )
            if not todo or todo.sender or todo.allocated_to != thread.for_user:
                continue
            filters = {"thread": thread.name, "for_user": thread.for_user, "event_type": "Mention"}
            if thread.converted_at:
                filters["mentioned_at"] = ["<=", thread.converted_at]
            sender = frappe.db.get_value(
                EVENT_DOCTYPE, filters, "from_user", order_by="mentioned_at desc"
            ) or thread.latest_from_user
            _remember_requester(todo.name, sender, todo.allocated_to)
    except Exception:
        frappe.log_error(title="My Followups: setting follow-up requesters failed")
