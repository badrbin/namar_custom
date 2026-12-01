"""TEST-only acceptance aid for My Followups.

Two questions need another employee's identity. For a System Manager it answers:

* ``compare_reference_checks``: does the batched read check of the inbox keep exactly
  the conversations that the document-by-document check keeps, and the same titles?
  With ``doctypes`` it answers the same for a sample of documents of those DocTypes,
  whether or not anybody was mentioned on them.
* ``run_as``: what does one of the page's own API methods do for a named employee?

``run_patch`` runs one of this release's one-time patches again, on data prepared
for it; each of them is written to be repeated safely.

All are inert unless ``followup_acceptance_check_enabled`` is set in the site
configuration, and all are restricted to System Managers. ``run_as`` reaches only
the whitelisted methods of this page's two API modules. The module is not part of
the production transfer.
"""

from __future__ import annotations

import json
import time
from typing import Any

import frappe

from namar_test.followups.logic import MAX_REFERENCE_LENGTH, clean_text, plain_text
from namar_test.followups.reference_access import can_read_reference
from namar_test.followups.reference_batch import ReferenceBatch


CONFIG_KEY = "followup_acceptance_check_enabled"
THREAD_DOCTYPE = "Namar Mention Thread"
API_MODULES = ("namar_test.followups.api", "namar_test.mentions.api")
PATCH_PACKAGE = "namar_test.patches.v0_0_10"
PATCHES = (
    "mark_read_mention_notifications",
    "set_followup_requesters",
    "configure_followup_auto_close",
    "close_followups_of_finished_documents",
)
MAX_USERS = 12
MAX_REFERENCES = 5000
MAX_TITLE_SAMPLE = 500
MAX_REPORTED = 50
MAX_SAMPLE_DOCTYPES = 12
MAX_PER_DOCTYPE = 1000


def _guard() -> None:
    if frappe.conf.get(CONFIG_KEY) not in (True, 1, "1"):
        frappe.throw("فحص القبول غير مفعّل على هذا الموقع.", frappe.PermissionError)
    frappe.only_for("System Manager")


def _milliseconds(started: float) -> int:
    return int(round((time.monotonic() - started) * 1000))


def _employee(user: Any) -> str:
    name = clean_text(user, MAX_REFERENCE_LENGTH)
    if name in ("", "Administrator", "Guest") or not frappe.db.get_value(
        "User", {"name": name, "enabled": 1}, "name"
    ):
        frappe.throw(f"المستخدم {name} غير موجود أو غير مفعّل.", frappe.ValidationError)
    return name


def _employees(users: Any) -> list[str]:
    try:
        requested = (
            json.loads(users) if str(users or "").strip().startswith("[") else str(users or "").split(",")
        )
    except ValueError:
        requested = []
    targets = list(dict.fromkeys(str(user).strip() for user in requested if str(user).strip()))
    if not targets or len(targets) > MAX_USERS:
        frappe.throw(f"حدد من مستخدم واحد إلى {MAX_USERS} مستخدمًا.", frappe.ValidationError)
    return [_employee(user) for user in targets]


def _document_title(doctype: str, name: str) -> str:
    """The title as a full load of the document gives it."""

    document = frappe.get_doc(doctype, name)
    title_field = document.meta.get_title_field()
    if not title_field or title_field == "name":
        return name
    return plain_text(document.get(title_field), 500) or name


def sample_references(doctypes: list[str], per_doctype: int) -> list[tuple[str, str]]:
    """The most recently and the least recently changed documents of each DocType."""

    half = max(1, per_doctype // 2)
    references: list[tuple[str, str]] = []
    for doctype in doctypes:
        names: dict[str, None] = {}
        for order in ("modified desc", "modified asc"):
            for row in frappe.get_all(doctype, fields=["name"], order_by=order, limit_page_length=half):
                names[str(row.get("name"))] = None
        references.extend((doctype, name) for name in names)
    return references


def compare_user(
    user: str, title_sample: int = 100, references: list[tuple[str, str]] | None = None
) -> dict[str, Any]:
    """Both read checks on every document of one employee's inbox, or on a given sample."""

    rows = []
    if references is None:
        rows = frappe.get_all(
            THREAD_DOCTYPE,
            filters={"for_user": user},
            fields=["reference_doctype", "reference_name"],
            limit_page_length=MAX_REFERENCES,
        )
        references = list(
            dict.fromkeys(
                (clean_text(row.get("reference_doctype")), clean_text(row.get("reference_name")))
                for row in rows
            )
        )

    started = time.monotonic()
    batch = ReferenceBatch(frappe, user)
    batch.load(references)
    batched = {reference: batch.can_read(*reference) for reference in references}
    batched_ms = _milliseconds(started)

    started = time.monotonic()
    one_by_one = {reference: can_read_reference(frappe, user, *reference) for reference in references}
    one_by_one_ms = _milliseconds(started)

    by_doctype: dict[str, dict[str, Any]] = {}
    for doctype, name in references:
        entry = by_doctype.setdefault(
            doctype, {"references": 0, "readable": 0, "batched": doctype not in batch.per_document}
        )
        entry["references"] += 1
        entry["readable"] += int(one_by_one[(doctype, name)])

    title_differences = []
    titles_checked = 0
    for reference in references:
        if titles_checked >= title_sample:
            break
        title = batch.title(*reference)
        if title is None or not one_by_one[reference]:
            continue
        titles_checked += 1
        expected = _document_title(*reference)
        if expected != title:
            title_differences.append(
                {"doctype": reference[0], "name": reference[1], "batched": title, "document": expected}
            )

    differences = [
        {
            "doctype": reference[0],
            "name": reference[1],
            "batched": batched[reference],
            "one_by_one": one_by_one[reference],
        }
        for reference in references
        if batched[reference] != one_by_one[reference]
    ]
    return {
        "user": user,
        "conversations": len(rows),
        "documents": len(references),
        "readable": sum(1 for allowed in one_by_one.values() if allowed),
        "milliseconds": {"batched": batched_ms, "one_by_one": one_by_one_ms},
        "user_permission_doctypes": sorted(batch.restricted_doctypes()),
        "by_doctype": by_doctype,
        "difference_count": len(differences),
        "differences": differences[:MAX_REPORTED],
        "titles_checked": titles_checked,
        "title_difference_count": len(title_differences),
        "title_differences": title_differences[:MAX_REPORTED],
    }


def _sample_doctypes(doctypes: Any) -> list[str]:
    try:
        requested = (
            json.loads(doctypes) if str(doctypes or "").strip().startswith("[") else str(doctypes or "").split(",")
        )
    except ValueError:
        requested = []
    names = list(dict.fromkeys(clean_text(name, MAX_REFERENCE_LENGTH) for name in requested if clean_text(name)))
    if len(names) > MAX_SAMPLE_DOCTYPES or any(not frappe.db.exists("DocType", name) for name in names):
        frappe.throw(f"حدد حتى {MAX_SAMPLE_DOCTYPES} نوع مستند موجود.", frappe.ValidationError)
    return names


@frappe.whitelist()
def compare_reference_checks(
    users: str,
    title_sample: int | str = 100,
    doctypes: str | None = None,
    per_doctype: int | str = 200,
):
    _guard()
    targets = _employees(users)
    try:
        sample = max(0, min(int(title_sample), MAX_TITLE_SAMPLE))
    except (TypeError, ValueError):
        sample = 100
    names = _sample_doctypes(doctypes)
    references = None
    if names:
        try:
            size = max(2, min(int(per_doctype), MAX_PER_DOCTYPE))
        except (TypeError, ValueError):
            size = 200
        references = sample_references(names, size)
    return {
        "source": "sample" if names else "inbox",
        "users": [compare_user(user, sample, references) for user in targets],
    }


def _api_function(method: Any):
    module_name, _, function_name = clean_text(method).rpartition(".")
    if module_name not in API_MODULES or not function_name or function_name.startswith("_"):
        frappe.throw("هذه الدالة ليست من واجهة متابعاتي.", frappe.ValidationError)
    function = frappe.get_attr(f"{module_name}.{function_name}")
    if function not in frappe.whitelisted:
        frappe.throw("هذه الدالة ليست من واجهة متابعاتي.", frappe.ValidationError)
    return function


@frappe.whitelist(methods=["POST"])
def run_as(user: str, method: str, args: str | dict | None = None):
    """Call one method of the page's API as a named employee, then return to the caller."""

    _guard()
    employee = _employee(user)
    function = _api_function(method)
    arguments = frappe.parse_json(args) if args else {}
    if not isinstance(arguments, dict):
        frappe.throw("المعطيات يجب أن تكون كائن JSON.", frappe.ValidationError)

    caller = frappe.session.user
    frappe.set_user(employee)
    try:
        return {"user": employee, "method": clean_text(method), "result": function(**arguments)}
    finally:
        frappe.set_user(caller)


@frappe.whitelist(methods=["POST"])
def run_patch(name: str):
    """Run one of this release's one-time patches again."""

    _guard()
    patch = clean_text(name)
    if patch not in PATCHES:
        frappe.throw("هذا ليس من patches هذا الإصدار.", frappe.ValidationError)
    frappe.get_attr(f"{PATCH_PACKAGE}.{patch}.execute")()
    return {"patch": patch, "ran": True}
