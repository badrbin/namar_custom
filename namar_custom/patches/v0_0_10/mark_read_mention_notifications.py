from __future__ import annotations

import frappe


THREAD_DOCTYPE = "Namar Mention Thread"


def execute() -> None:
    """Bell notifications of conversations already read in My Followups become read.

    Reading a message in the page now marks its bell notifications read. This
    brings the notifications that arrived before that change in line, once.
    Housekeeping only: a failure is logged and never stops a site update.
    """

    try:
        if not frappe.db.table_exists(THREAD_DOCTYPE):
            return
        frappe.db.sql(
            """
            update `tabNotification Log` notification
            inner join `tabNamar Mention Thread` thread
                on thread.reference_name = notification.document_name
                and thread.reference_doctype = notification.document_type
                and thread.for_user = notification.for_user
            set notification.`read` = 1
            where notification.`read` = 0
                and notification.type = 'Mention'
                and ifnull(thread.last_event_key, '') != ''
                and thread.last_seen_event_key = thread.last_event_key
            """
        )
    except Exception:
        frappe.log_error(title="My Followups: marking read mention notifications failed")
