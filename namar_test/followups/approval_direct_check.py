"""TEST-only acceptance aid for the direct approval worklist.

It answers one question for named employees: does the direct list query return
exactly the documents that the accepted, document-by-document recipient policy
would address to each of them? The policy evaluator of the indexed worklist is
the independent reference, with every recipient checked through explicit
document permissions. A few pending documents are sampled from every stage.

The endpoint is inert unless ``followup_approval_direct_check_enabled`` is set in
the site configuration, and it is restricted to System Managers. It only reads.
It is not part of the production transfer.
"""

from __future__ import annotations

import json
import time
from typing import Any

import frappe

from namar_test.followups import approval_direct
from namar_test.followups.approval_index_policy import ApprovalIndexPolicyEvaluator
from namar_test.followups.approval_routing_settings import HIDE_FIELD


CONFIG_KEY = "followup_approval_direct_check_enabled"
MAX_USERS = 12
MAX_PER_STAGE = 20
MAX_WORKLIST = 5000
OUTDATED_ACTION_REASONS = frozenset({"stale_workflow_action", "action_closed"})


class _ReferencePolicy(ApprovalIndexPolicyEvaluator):
    def _permission_dependencies_supported(self, doctype):
        # The reference checks each recipient with an explicit document read
        # permission, which a list-narrowing permission script cannot widen.
        return True


def _guard() -> None:
    if frappe.conf.get(CONFIG_KEY) not in (True, 1, "1"):
        frappe.throw("فحص القبول غير مفعّل على هذا الموقع.", frappe.PermissionError)
    frappe.only_for("System Manager")


def _milliseconds(started: float) -> int:
    return int(round((time.monotonic() - started) * 1000))


def _pending_stages() -> list[tuple[str, str]]:
    """Every (DocType, stage) that is not hidden and has an outgoing transition."""
    stages: list[tuple[str, str]] = []
    for row in frappe.get_all(
        "Workflow", filters={"is_active": 1}, fields=["name", "document_type"], order_by="name asc",
    ):
        workflow = frappe.get_cached_doc("Workflow", row.get("name"))
        hidden = {
            state.get("state") for state in workflow.get("states") or () if int(state.get(HIDE_FIELD) or 0)
        }
        for stage in sorted({t.get("state") for t in workflow.get("transitions") or ()} - hidden):
            stages.append((row.get("document_type"), stage))
    return stages


def _sample_actions(per_stage: int) -> dict[str, Any]:
    actions: dict[str, Any] = {}
    for doctype, stage in _pending_stages():
        for order in ("modified desc", "modified asc"):
            for row in frappe.get_all(
                "Workflow Action",
                filters={"status": "Open", "reference_doctype": doctype, "workflow_state": stage},
                fields=["name", "reference_doctype", "reference_name", "workflow_state"],
                order_by=order,
                limit_page_length=per_stage,
            ):
                actions.setdefault(row.get("name"), row)
    return actions


def _worklist(user: str) -> dict[str, Any]:
    started = time.monotonic()
    counts = approval_direct.read_counts(user)
    count_ms = _milliseconds(started)
    started = time.monotonic()
    first_page = approval_direct.read_page(user, page_length=25)
    page_ms = _milliseconds(started)
    names: set[tuple[str, str]] = {
        (item["reference_doctype"], item["reference_name"]) for item in first_page["items"]
    }
    start = first_page["next_start"]
    while start is not None and len(names) < MAX_WORKLIST:
        page = approval_direct.read_page(user, start=start, page_length=approval_direct.MAX_PAGE_LENGTH)
        names.update((item["reference_doctype"], item["reference_name"]) for item in page["items"])
        start = page["next_start"]
    plan = approval_direct._plan(user)  # noqa: SLF001 - acceptance aid for this module
    return {
        "open": counts["open"],
        "names": names,
        "complete": start is None,
        "milliseconds": {"count": count_ms, "first_page": page_ms},
        "stage_groups": [
            {
                "doctype": group["doctype"],
                "stages": len(group["states"]),
                "row_fields": list(group["fields"]),
                "block_self": group["block_self"],
                "conditional": group["conditional"],
                "targeted": group["targeted"],
            }
            for group in plan["groups"]
        ],
    }


def compare(users: list[str], per_stage: int = 5, evaluator=None) -> dict[str, Any]:
    """Compare each employee's direct worklist with the reference policy on a sample."""
    per_stage = max(1, min(int(per_stage or 5), MAX_PER_STAGE))
    evaluator = evaluator or _ReferencePolicy(frappe)

    # The reference is evaluated once per sampled action, for all recipients.
    recipients: dict[tuple[str, str], set[str]] = {}
    reasons: dict[tuple[str, str], str] = {}
    outdated = 0
    actions = _sample_actions(per_stage)
    for name, row in actions.items():
        key = (row.get("reference_doctype"), row.get("reference_name"))
        result = evaluator.evaluate_action(name)
        if result.get("reason") in OUTDATED_ACTION_REASONS:
            # A leftover action of an earlier stage says nothing about where the
            # document is waiting now.
            outdated += 1
            continue
        ready = result.get("state") == "ready"
        recipients.setdefault(key, set())
        if ready:
            recipients[key].update(result.get("recipients") or ())
        if ready or key not in reasons:
            reasons[key] = "ready" if ready else str(result.get("reason") or result.get("state") or "")

    report = []
    for user in users:
        worklist = _worklist(user)
        names = worklist.pop("names")
        only_direct = sorted(key for key in recipients if user not in recipients[key] and key in names)
        only_policy = sorted(key for key in recipients if user in recipients[key] and key not in names)
        report.append({
            "user": user,
            **worklist,
            "worklist_documents": len(names),
            "addressed_by_policy_in_sample": sum(1 for key in recipients if user in recipients[key]),
            "only_in_direct": [
                {"doctype": key[0], "name": key[1], "policy": reasons.get(key, "")} for key in only_direct
            ],
            "only_in_policy": [{"doctype": key[0], "name": key[1]} for key in only_policy],
        })
    return {
        "sampled_actions": len(actions),
        "outdated_actions_skipped": outdated,
        "sampled_documents": len(recipients),
        "users": report,
    }


@frappe.whitelist()
def compare_with_policy(users: str, per_stage: int | str = 5):
    _guard()
    try:
        requested = json.loads(users) if str(users or "").strip().startswith("[") else str(users or "").split(",")
    except ValueError:
        requested = []
    targets = list(dict.fromkeys(str(user).strip() for user in requested if str(user).strip()))
    if not targets or len(targets) > MAX_USERS:
        frappe.throw(f"حدد من مستخدم واحد إلى {MAX_USERS} مستخدمًا.", frappe.ValidationError)
    for user in targets:
        if not frappe.db.get_value("User", {"name": user, "enabled": 1}, "name"):
            frappe.throw(f"المستخدم {user} غير موجود أو غير مفعّل.", frappe.ValidationError)
    try:
        size = int(per_stage)
    except (TypeError, ValueError):
        size = 5
    return compare(targets, size)
