from __future__ import annotations

import frappe

from namar_custom.followups.auto_close import REPORT_KEY, close_backlog


def execute() -> None:
    """Close, once, the follow-ups that were open before their document was finished.

    From now on the document hook does this as documents are finished. The outcome
    is kept for review. Housekeeping only: a failure is logged and never stops a
    site update.
    """

    try:
        report = close_backlog(dry_run=False)
        frappe.db.set_default(REPORT_KEY, frappe.as_json(report))
    except Exception:
        frappe.log_error(title="My Followups: closing follow-ups of finished documents failed")
