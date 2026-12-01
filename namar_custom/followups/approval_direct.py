"""Direct, permission-aware approval worklist for My Followups.

The list and the counter are ordinary native list queries on the business DocType
itself, filtered by the workflow stages in which the employee holds a transition
role. Frappe applies role permissions, user permissions, sharing and permission
query scripts to those queries, so there is no projection to rebuild and nothing
to invalidate when a setting changes. The counter and an ordinary page of the
list never load a business document.

Stage settings keep their meaning: a stage hidden from approvals is skipped, and
stage recipients (creator, employee, field, role) narrow the audience. As
everywhere in this feature the result is routing only; the document form and the
native Workflow remain the authority to approve.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe.utils import get_absolute_url

from namar_custom.followups.approval_routing_settings import (
    FIELD_TARGET,
    HIDE_FIELD,
    OWNER_TARGET,
    ROLE_TARGET,
    ROUTING_FIELD,
    USER_TARGET,
    parse_routing_targets,
)
from namar_custom.followups.logic import plain_text
from namar_custom.followups.reference_access import quiet_reference_errors


CONFIG_KEY = "followup_approval_direct_enabled"
MODE = "direct"
KEY_SEPARATOR = "::"
MAX_PAGE_LENGTH = 100
MAX_START = 5000
# "waiting" is the worklist order: the document that entered its stage first comes
# first. The two others order by the last change of the document.
ORDERS = ("waiting", "recent", "oldest")
DEFAULT_ORDER = "waiting"
# Set by the site whenever a document enters a workflow stage; where a DocType
# does not have it, the last change stands in.
STAGE_ENTRY_FIELD = "custom_workflow_state_entered_at"
SEARCH_FIELDS = ("all", "document", "doctype", "state")


def enabled() -> bool:
    return frappe.conf.get(CONFIG_KEY) in (True, 1, "1")


def make_key(doctype: Any, name: Any) -> str:
    """Stable list key for one pending document; never a bare number for the UI."""
    return f"{doctype}{KEY_SEPARATOR}{name}"


def split_key(key: Any) -> tuple[str, str] | None:
    doctype, separator, name = str(key or "").partition(KEY_SEPARATOR)
    return (doctype, name) if separator and doctype and name else None


def _user_link_fields(meta) -> set[str]:
    return {
        field.fieldname
        for field in meta.fields
        if field.fieldtype == "Link" and field.options == "User" and field.fieldname
    }


def _audience(user: str, roles: set[str], targets: tuple[dict, ...], meta) -> tuple[str, ...] | None:
    """Translate stage recipients into a row restriction for one employee.

    ``()`` means every readable document of the stage, a tuple of fieldnames means
    only documents where one of those fields is the employee, and ``None`` means
    the stage is not addressed to this employee at all.
    """
    if not targets:
        return ()
    field_targets = [target["field"] for target in targets if target["type"] == FIELD_TARGET]
    if field_targets and not set(field_targets) <= _user_link_fields(meta):
        # An invalid recipient field hides the stage for everyone; it never widens
        # the audience back to the workflow roles.
        return None
    fields: list[str] = []
    for target in targets:
        kind = target["type"]
        if kind == USER_TARGET and target["user"] == user:
            return ()
        # Administrator holds every role natively but is not a member of a
        # specifically selected department role.
        if kind == ROLE_TARGET and user != "Administrator" and target["role"] in roles:
            return ()
        if kind == OWNER_TARGET:
            fields.append("owner")
        elif kind == FIELD_TARGET:
            fields.append(target["field"])
    return tuple(dict.fromkeys(fields)) or None


def _can_list(doctype: str, user: str) -> bool:
    return bool(
        frappe.has_permission(doctype, "read", user=user)
        or frappe.has_permission(doctype, "select", user=user)
    )


def _plan(user: str) -> dict[str, Any]:
    """Group the stages this employee can act on by the row restriction they need."""
    roles = set(frappe.get_roles(user))
    by_doctype: dict[str, list[str]] = {}
    for row in frappe.get_all(
        "Workflow",
        filters={"is_active": 1},
        fields=["name", "document_type"],
        order_by="name asc",
    ):
        by_doctype.setdefault(row.get("document_type"), []).append(row.get("name"))

    groups: list[dict[str, Any]] = []
    for doctype, workflow_names in by_doctype.items():
        # Native Frappe keeps one active workflow per DocType; anything else is
        # ambiguous and is left out instead of guessing.
        if not doctype or len(workflow_names) != 1 or not _can_list(doctype, user):
            continue
        workflow = frappe.get_cached_doc("Workflow", workflow_names[0])
        state_field = workflow.get("workflow_state_field")
        if not state_field:
            continue
        meta = frappe.get_meta(doctype)
        title_field = meta.get_title_field()
        if title_field in (None, "", "name") or not meta.has_field(title_field):
            title_field = ""

        rows_by_state: dict[str, list[Any]] = {}
        for state_row in workflow.get("states") or ():
            rows_by_state.setdefault(state_row.get("state"), []).append(state_row)
        usable: dict[str, list[Any]] = {}
        for transition in workflow.get("transitions") or ():
            if transition.get("allowed") in roles:
                usable.setdefault(transition.get("state"), []).append(transition)

        buckets: dict[tuple, list[str]] = {}
        for state, transitions in usable.items():
            state_rows = rows_by_state.get(state) or ()
            if len(state_rows) != 1 or int(state_rows[0].get(HIDE_FIELD) or 0):
                continue
            try:
                targets = parse_routing_targets(state_rows[0].get(ROUTING_FIELD))
            except ValueError:
                continue
            fields = _audience(user, roles, targets, meta)
            if fields is None:
                continue
            block_self = user != "Administrator" and not any(
                int(transition.get("allow_self_approval") or 0) for transition in transitions
            )
            if block_self and "owner" in fields:
                fields = tuple(field for field in fields if field != "owner")
                if not fields:
                    continue
            conditional = all(
                str(transition.get("condition") or "").strip() for transition in transitions
            )
            buckets.setdefault((fields, block_self, conditional, bool(targets)), []).append(state)

        for (fields, block_self, conditional, targeted), states in buckets.items():
            groups.append({
                "doctype": doctype,
                "workflow": workflow,
                "state_field": state_field,
                "title_field": title_field,
                "entry_field": STAGE_ENTRY_FIELD if meta.has_field(STAGE_ENTRY_FIELD) else "",
                "states": tuple(sorted(states)),
                "fields": fields,
                "block_self": block_self,
                "conditional": conditional,
                "targeted": targeted,
            })
    return {"roles": roles, "groups": groups}


def _filters(group: dict[str, Any], user: str, extra: list[list[Any]]) -> tuple[list, list]:
    doctype = group["doctype"]
    filters = [
        [doctype, group["state_field"], "in", list(group["states"])],
        [doctype, "docstatus", "!=", 2],
    ]
    if group["block_self"]:
        filters.append([doctype, "owner", "!=", user])
    filters.extend(extra)
    return filters, [[doctype, field, "=", user] for field in group["fields"]]


def _search_variants(group: dict[str, Any], search: str, search_field: str) -> list[list[list[Any]]]:
    """Extra AND filters per query; several variants are a union, none means no match."""
    if not search:
        return [[]]
    doctype = group["doctype"]
    needle = search.casefold()
    pattern = f"%{search}%"
    by_name = [[doctype, "name", "like", pattern]]
    matching_states = [state for state in group["states"] if needle in str(state).casefold()]
    by_state = [[doctype, group["state_field"], "in", matching_states]] if matching_states else None
    doctype_matches = needle in doctype.casefold()
    if search_field == "document":
        return [by_name]
    if search_field == "state":
        return [by_state] if by_state else []
    if search_field == "doctype":
        return [[]] if doctype_matches else []
    if doctype_matches:
        return [[]]
    variants = [by_name]
    if by_state:
        variants.append(by_state)
    if group["title_field"]:
        variants.append([[doctype, group["title_field"], "like", pattern]])
    return variants


def _count(group: dict[str, Any], user: str) -> int:
    filters, or_filters = _filters(group, user, [])
    try:
        with quiet_reference_errors(frappe):
            rows = frappe.get_list(
                group["doctype"],
                fields=["count(name) as count"],
                filters=filters,
                or_filters=or_filters,
                limit_page_length=1,
                user=user,
            )
    except frappe.PermissionError:
        return 0
    return int((rows[0].get("count") if rows else 0) or 0)


def _order_by(group: dict[str, Any], order: str) -> str:
    if order == "recent":
        return "modified desc"
    if order == "waiting" and group["entry_field"]:
        return f"ifnull({group['entry_field']}, modified) asc"
    return "modified asc"


def _order_key(group: dict[str, Any], row, order: str) -> tuple[str, str]:
    """The value each query was ordered by, to merge the queries into one list."""
    moment = row.get("modified")
    if order == "waiting" and group["entry_field"]:
        moment = row.get(group["entry_field"]) or moment
    return (str(moment or ""), str(row.get("name") or ""))


def _rows(group: dict[str, Any], user: str, extra: list[list[Any]], order: str, limit: int) -> list[Any]:
    filters, or_filters = _filters(group, user, extra)
    fields = ["name", group["state_field"], "owner", "modified"]
    if group["title_field"]:
        fields.append(group["title_field"])
    if group["entry_field"]:
        fields.append(group["entry_field"])
    order_by = _order_by(group, order)
    try:
        with quiet_reference_errors(frappe):
            return list(frappe.get_list(
                group["doctype"],
                fields=fields,
                filters=filters,
                or_filters=or_filters,
                order_by=order_by,
                limit_start=0,
                limit_page_length=limit,
                user=user,
            ))
    except frappe.PermissionError:
        return []


def _condition_satisfied(transition, document) -> bool:
    condition = str(transition.get("condition") or "").strip()
    if not condition:
        return True
    from frappe.model.workflow import get_workflow_safe_globals

    try:
        return bool(frappe.safe_eval(condition, get_workflow_safe_globals(), {"doc": document.as_dict()}))
    except Exception:
        # A condition that cannot be evaluated never shows the document.
        return False


def _open_transitions(workflow, document, user: str, roles: set[str]) -> list[Any]:
    """Native rules for one loaded document: role, self-approval and condition."""
    state = document.get(workflow.get("workflow_state_field"))
    return [
        transition
        for transition in workflow.get("transitions") or ()
        if transition.get("state") == state
        and transition.get("allowed") in roles
        and (
            user == "Administrator"
            or int(transition.get("allow_self_approval") or 0)
            or user != document.get("owner")
        )
        and _condition_satisfied(transition, document)
    ]


def _serialize(group: dict[str, Any], row) -> dict[str, Any]:
    doctype = group["doctype"]
    name = row.get("name")
    title = plain_text(row.get(group["title_field"]), 500) if group["title_field"] else ""
    return {
        "name": make_key(doctype, name),
        "status": "Open",
        "reference_doctype": doctype,
        "reference_name": name,
        "workflow_state": row.get(group["state_field"]),
        "user": None,
        "creation": None,
        "modified": row.get("modified"),
        "last_activity": row.get("modified"),
        # Since when the document has been in this stage, where the site records it.
        "waiting_since": row.get(group["entry_field"]) if group["entry_field"] else None,
        "routing": {
            "mode": "Targets" if group["targeted"] else "Role",
            "targets": [],
            "responsible_users": [],
            "fallback": False,
            "note": "",
        },
        "reference_route": get_absolute_url(doctype, name),
        "reference_title": title or name,
    }


def read_counts(user: str) -> dict[str, Any]:
    """Number of documents waiting for one of this employee's workflow actions."""
    plan = _plan(user)
    return {
        "open": sum(_count(group, user) for group in plan["groups"]),
        "state": "ready",
        "mode": MODE,
        "message": "",
    }


def read_page(
    user: str,
    *,
    search: str = "",
    search_field: str = "all",
    start: int = 0,
    page_length: int = 25,
    order: str = DEFAULT_ORDER,
) -> dict[str, Any]:
    """One page of the worklist plus the employee's total, from a single stage plan."""
    start = max(0, min(int(start or 0), MAX_START))
    length = max(1, min(int(page_length or 25), MAX_PAGE_LENGTH))
    if search_field not in SEARCH_FIELDS:
        search_field = "all"
    order = order if order in ORDERS else DEFAULT_ORDER
    plan = _plan(user)
    # Every query returns its own first rows in the requested order, so merging
    # them yields the global first rows without reading the rest.
    needed = start + length + 1
    found: dict[tuple[str, str], tuple[dict[str, Any], Any]] = {}
    for group in plan["groups"]:
        for extra in _search_variants(group, search, search_field):
            for row in _rows(group, user, extra, order, needed):
                found.setdefault((group["doctype"], row.get("name")), (group, row))
    ordered = sorted(
        found.values(),
        key=lambda entry: _order_key(entry[0], entry[1], order),
        reverse=order == "recent",
    )
    window = ordered[start : start + length + 1]
    has_more = len(window) > length
    items = []
    for group, row in window[:length]:
        if group["conditional"]:
            # Only stages whose every transition is conditional need the document.
            try:
                with quiet_reference_errors(frappe):
                    document = frappe.get_doc(group["doctype"], row.get("name"))
            except (frappe.DoesNotExistError, frappe.PermissionError):
                continue
            if not _open_transitions(group["workflow"], document, user, plan["roles"]):
                continue
        items.append(_serialize(group, row))
    return {
        "items": items,
        "has_more": has_more,
        "next_start": start + length if has_more else None,
        "open": sum(_count(group, user) for group in plan["groups"]),
        "state": "ready",
        "mode": MODE,
    }


def read_detail(user: str, key: Any) -> dict[str, Any]:
    """Re-check one pending document for this employee right before showing it."""
    parts = split_key(key)
    if not parts:
        raise frappe.PermissionError
    doctype, name = parts
    plan = _plan(user)
    groups = [group for group in plan["groups"] if group["doctype"] == doctype]
    if not groups:
        raise frappe.PermissionError
    document = frappe.get_doc(doctype, name)
    if not frappe.has_permission(doctype, "read", doc=document, user=user):
        raise frappe.PermissionError
    if int(document.get("docstatus") or 0) == 2:
        raise frappe.PermissionError
    state = document.get(groups[0]["state_field"])
    group = next((candidate for candidate in groups if state in candidate["states"]), None)
    if group is None:
        raise frappe.PermissionError
    if group["block_self"] and document.get("owner") == user:
        raise frappe.PermissionError
    if group["fields"] and not any(document.get(field) == user for field in group["fields"]):
        raise frappe.PermissionError
    transitions = _open_transitions(group["workflow"], document, user, plan["roles"])
    if not transitions:
        raise frappe.PermissionError
    row = {
        "name": document.get("name"),
        group["state_field"]: state,
        "owner": document.get("owner"),
        "modified": document.get("modified"),
    }
    if group["title_field"]:
        row[group["title_field"]] = document.get(group["title_field"])
    if group["entry_field"]:
        row[group["entry_field"]] = document.get(group["entry_field"])
    # A stage that cancels the document; the page asks for it with more weight.
    cancelling = {
        state_row.get("state")
        for state_row in group["workflow"].get("states") or ()
        if str(state_row.get("doc_status") or "0").strip() == "2"
    }
    return {
        "item": _serialize(group, row),
        "document": document,
        "available_actions": [
            {
                "action": transition.get("action"),
                "next_state": transition.get("next_state"),
                "allowed": transition.get("allowed"),
                "cancels": transition.get("next_state") in cancelling,
            }
            for transition in transitions
            if transition.get("action")
        ],
        "permitted_roles": sorted({transition.get("allowed") for transition in transitions}),
    }
