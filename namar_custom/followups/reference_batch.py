"""Read access and titles for many referenced documents with a bounded number of queries.

Every inbox conversation points at a business document. Whether the employee may still read
that document, and its title, used to cost two full document loads per conversation on every
list, search and counter request.

Here the framework's own document-level permission check runs against a light stand-in that
carries exactly what that check reads for "read": the owner, and the link values that the
employee's User Permissions can restrict, in the document and in its child rows. Those values
come from one query per table. Shares are still resolved by the framework for each document the
roles do not allow.

The per-document path stays wherever a controller hook can decide per document, for single,
virtual and child DocTypes, when the shortcut is switched off, and whenever it cannot complete.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from namar_custom.followups.logic import MAX_REFERENCE_LENGTH, clean_text, plain_text
from namar_custom.followups.reference_access import can_read_reference, quiet_reference_errors


CHUNK_SIZE = 500
DISABLE_CONFIG_KEY = "followup_reference_batch_disabled"


class _Stub:
    """What ``frappe.permissions`` reads from a document while it checks "read"."""

    __slots__ = ("_children", "_values", "doctype", "idx", "meta", "name")

    def __init__(self, doctype: str, name: Any, meta: Any, values: Any, children: Iterable = ()):
        self.doctype = doctype
        self.name = name
        self.meta = meta
        self.idx = values.get("idx")
        self._values = values
        self._children = tuple(children)

    def get(self, fieldname: str, default: Any = None) -> Any:
        if fieldname == "doctype":
            return self.doctype
        if fieldname == "name":
            return self.name
        value = self._values.get(fieldname)
        return default if value is None else value

    def get_all_children(self, parenttype: str | None = None) -> list:
        return list(self._children)


def _chunks(values: list[str]) -> Iterable[list[str]]:
    for start in range(0, len(values), CHUNK_SIZE):
        yield values[start : start + CHUNK_SIZE]


def _restricted_links(meta, restricted: frozenset[str]) -> list[str]:
    if not restricted:
        return []
    return [
        field.fieldname
        for field in meta.get_link_fields()
        if field.fieldname and not field.ignore_user_permissions and field.options in restricted
    ]


def _log_fallback(frappe, doctype: str) -> None:
    # Diagnostic only; the per-document path answers the request.
    try:
        frappe.log_error(title=f"Reference batch fell back for {doctype}", defer_insert=True)
    except Exception:
        pass


def _user_permission_doctypes(frappe, user: str) -> frozenset[str]:
    from frappe.core.doctype.user_permission.user_permission import get_user_permissions

    return frozenset(get_user_permissions(user) or ())


class ReferenceBatch:
    """Answers for one employee, loaded once per request.

    The framework module is passed in, as in ``reference_access``, so the logic
    can be exercised without a site.
    """

    def __init__(self, frappe, user: str, *, with_titles: bool = True):
        self.frappe = frappe
        self.user = user
        self.with_titles = with_titles
        self._readable: dict[tuple[str, str], bool] = {}
        self._titles: dict[tuple[str, str], str] = {}
        self._restricted: frozenset[str] | None = None
        # DocTypes that were answered document by document; for diagnostics.
        self.per_document: set[str] = set()
        conf = getattr(frappe, "conf", None) or {}
        self._enabled = conf.get(DISABLE_CONFIG_KEY) not in (True, 1, "1")

    def load(self, references: Iterable[tuple[Any, Any]]) -> None:
        pending: dict[str, dict[str, None]] = {}
        for reference_doctype, reference_name in references:
            doctype = clean_text(reference_doctype, MAX_REFERENCE_LENGTH)
            name = clean_text(reference_name, MAX_REFERENCE_LENGTH)
            if doctype and name and (doctype, name) not in self._readable:
                pending.setdefault(doctype, {})[name] = None

        for doctype, names in pending.items():
            if self._enabled and self._load_batched(doctype, list(names)):
                continue
            self.per_document.add(doctype)
            for name in names:
                self._readable[(doctype, name)] = can_read_reference(self.frappe, self.user, doctype, name)

    def can_read(self, reference_doctype: Any, reference_name: Any) -> bool:
        key = (
            clean_text(reference_doctype, MAX_REFERENCE_LENGTH),
            clean_text(reference_name, MAX_REFERENCE_LENGTH),
        )
        if not all(key):
            return False
        if key not in self._readable:
            self.load([key])
        return self._readable.get(key, False)

    def title(self, reference_doctype: Any, reference_name: Any) -> str | None:
        """The title of a readable document, or None when this batch did not load one."""

        return self._titles.get(
            (
                clean_text(reference_doctype, MAX_REFERENCE_LENGTH),
                clean_text(reference_name, MAX_REFERENCE_LENGTH),
            )
        )

    def restricted_doctypes(self) -> frozenset[str]:
        """The DocTypes on which this employee has User Permissions."""

        if self._restricted is None:
            self._restricted = _user_permission_doctypes(self.frappe, self.user)
        return self._restricted

    def _load_batched(self, doctype: str, names: list[str]) -> bool:
        frappe = self.frappe
        try:
            with quiet_reference_errors(frappe):
                meta = frappe.get_meta(doctype)
        except (frappe.DoesNotExistError, frappe.PermissionError):
            return False
        if meta.issingle or meta.is_virtual or meta.istable:
            return False
        hooks = frappe.get_hooks("has_permission") or {}
        if hooks.get(doctype) or hooks.get("*"):
            # A controller receives the document itself and may deny any single one.
            return False

        try:
            readable, titles = self._evaluate(doctype, meta, names)
        except Exception:
            _log_fallback(frappe, doctype)
            return False
        for name, allowed in readable.items():
            self._readable[(doctype, name)] = allowed
        for name, title in titles.items():
            self._titles[(doctype, name)] = title
        return True

    def _evaluate(self, doctype: str, meta, names: list[str]) -> tuple[dict[str, bool], dict[str, str]]:
        frappe = self.frappe
        restricted = self.restricted_doctypes()
        title_field = meta.get_title_field() if self.with_titles else None
        if title_field == "name":
            title_field = None
        fields = list(
            dict.fromkeys(
                ["name", "owner", *([title_field] if title_field else []), *_restricted_links(meta, restricted)]
            )
        )

        rows: dict[str, Any] = {}
        for chunk in _chunks(names):
            for row in frappe.get_all(
                doctype,
                filters={"name": ["in", chunk]},
                fields=fields,
                limit_page_length=0,
            ):
                rows[str(row.get("name"))] = row

        children: dict[str, list[_Stub]] = {}
        if restricted and rows:
            for table in meta.get_table_fields():
                child_meta = frappe.get_meta(table.options)
                child_links = _restricted_links(child_meta, restricted)
                if not child_links:
                    continue
                for chunk in _chunks(list(rows)):
                    for child in frappe.get_all(
                        table.options,
                        filters={
                            "parent": ["in", chunk],
                            "parenttype": doctype,
                            "parentfield": table.fieldname,
                        },
                        fields=["parent", "parentfield", "idx", *child_links],
                        limit_page_length=0,
                    ):
                        children.setdefault(str(child.get("parent")), []).append(
                            _Stub(table.options, None, child_meta, child)
                        )

        readable: dict[str, bool] = {}
        titles: dict[str, str] = {}
        for name in names:
            row = rows.get(name)
            if row is None:
                readable[name] = False
                continue
            stub = _Stub(doctype, name, meta, row, children.get(name, ()))
            allowed = bool(frappe.has_permission(doctype, "read", doc=stub, user=self.user))
            readable[name] = allowed
            if allowed and self.with_titles:
                titles[name] = (plain_text(row.get(title_field), 500) if title_field else "") or name
        return readable, titles
