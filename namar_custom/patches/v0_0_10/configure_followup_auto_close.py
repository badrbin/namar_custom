from __future__ import annotations

import frappe

from namar_custom.followups.auto_close import configure_auto_close_fields, initialize_finished_stages


def execute() -> None:
    """Add the per-stage setting; stages already hidden as finished start with it on.

    Housekeeping only: a failure is logged and never stops a site update. Without
    the setting no follow-up is closed automatically.
    """

    try:
        configure_auto_close_fields()
        initialize_finished_stages()
    except Exception:
        frappe.log_error(title="My Followups: configuring the automatic closure of follow-ups failed")
