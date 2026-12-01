from __future__ import annotations

from namar_custom.followups.auto_close import configure_auto_close_fields, initialize_finished_stages


def execute() -> None:
    """Add the per-stage setting; stages already hidden as finished start with it on."""

    configure_auto_close_fields()
    initialize_finished_stages()
