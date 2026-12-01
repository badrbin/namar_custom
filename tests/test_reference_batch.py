from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from namar_custom.followups import reference_batch
from namar_custom.followups.reference_batch import ReferenceBatch


class Row(dict):
    __getattr__ = dict.get


def field(fieldname, options, *, ignore_user_permissions=0):
    return SimpleNamespace(
        fieldname=fieldname, options=options, ignore_user_permissions=ignore_user_permissions
    )


class Meta:
    def __init__(self, name, *, title_field=None, links=(), tables=(), **flags):
        self.name = name
        self.title_field = title_field
        self.links = list(links)
        self.tables = list(tables)
        self.issingle = flags.get("issingle", 0)
        self.is_virtual = flags.get("is_virtual", 0)
        self.istable = flags.get("istable", 0)

    def get_title_field(self):
        return self.title_field or "name"

    def get_link_fields(self):
        return self.links

    def get_table_fields(self):
        return self.tables


class FakeSite:
    """A site whose permission check reads a document the way the framework does."""

    PermissionError = type("PermissionError", (Exception,), {})
    DoesNotExistError = type("DoesNotExistError", (Exception,), {})

    def __init__(self):
        self.conf = {}
        self.flags = SimpleNamespace(get=lambda *args: None, pop=lambda *args: None)
        self.message_log = []
        self.metas = {
            "Material Request": Meta(
                "Material Request",
                title_field="customer_name",
                links=[field("company", "Company"), field("set_warehouse", "Warehouse")],
                tables=[SimpleNamespace(fieldname="items", options="Material Request Item")],
            ),
            "Material Request Item": Meta(
                "Material Request Item",
                links=[
                    field("expense_account", "Account"),
                    field("cost_center", "Cost Center", ignore_user_permissions=1),
                    field("item_code", "Item"),
                ],
                istable=1,
            ),
            "Quotation": Meta("Quotation"),
            "Settings": Meta("Settings", issingle=1),
            "ToDo": Meta("ToDo"),
        }
        self.tables = {
            "Material Request": [
                Row(name="MR-1", owner="maker@example.com", customer_name="<b>عميل أول</b>", company="Namar"),
                Row(name="MR-2", owner="employee@example.com", customer_name="عميل ثانٍ", company="Other"),
                Row(name="MR-3", owner="maker@example.com", customer_name="", company="Namar"),
            ],
            "Material Request Item": [
                Row(parent="MR-1", parenttype="Material Request", parentfield="items", idx=1,
                    expense_account="ACC-1", cost_center="CC-X", item_code="ITEM"),
                Row(parent="MR-3", parenttype="Material Request", parentfield="items", idx=1,
                    expense_account="ACC-9", cost_center="CC-1", item_code="ITEM"),
            ],
            "Quotation": [Row(name="QTN-1", owner="maker@example.com")],
            "ToDo": [Row(name="TODO-1", owner="maker@example.com")],
        }
        self.hooks = {}
        self.user_permissions = {}
        self.role_read = {"Material Request", "Quotation", "ToDo"}
        self.shared = set()
        self.queries = []
        self.permission_calls = []
        self.logged = []
        self.db = SimpleNamespace(get_value=self._db_get_value)

    def get_meta(self, doctype):
        if doctype not in self.metas:
            raise self.DoesNotExistError(doctype)
        return self.metas[doctype]

    def get_hooks(self, name):
        return self.hooks if name == "has_permission" else {}

    def log_error(self, **kwargs):
        self.logged.append(kwargs)

    def get_all(self, doctype, filters=None, fields=None, limit_page_length=None):
        self.queries.append((doctype, dict(filters or {}), list(fields or [])))
        rows = []
        for row in self.tables.get(doctype, []):
            if all(self._matches(row.get(key), value) for key, value in (filters or {}).items()):
                rows.append(Row({key: row.get(key) for key in fields}))
        return rows

    @staticmethod
    def _matches(actual, expected):
        if isinstance(expected, list) and expected[0] == "in":
            return actual in expected[1]
        return actual == expected

    def _db_get_value(self, doctype, filters, fieldname="name", **kwargs):
        name = filters.get("name") if isinstance(filters, dict) else filters
        return name if any(row.get("name") == name for row in self.tables.get(doctype, [])) else None

    def has_permission(self, doctype, ptype, *, doc, user):
        self.permission_calls.append((doctype, doc if isinstance(doc, str) else doc.name, user))
        if isinstance(doc, str):
            # The per-document path hands over a name; the framework then loads everything.
            parent = next(row for row in self.tables[doctype] if row.get("name") == doc)
            children = [
                Row(row, doctype=table.options)
                for table in self.metas[doctype].get_table_fields()
                for row in self.tables.get(table.options, [])
                if row.get("parent") == doc
            ]
            doc = SimpleNamespace(
                name=doc, meta=self.metas[doctype], get=Row(parent, doctype=doctype).get,
                get_all_children=lambda: children,
            )
        allowed = doctype in self.role_read
        if allowed and self.user_permissions:
            for record in (doc, *doc.get_all_children()):
                for link in self.metas[record.get("doctype")].get_link_fields():
                    value = record.get(link.fieldname)
                    limits = self.user_permissions.get(link.options)
                    if link.ignore_user_permissions or not value or limits is None:
                        continue
                    if value not in limits:
                        allowed = (doc.get("owner") or "") == user and False
        return allowed or (doctype, doc.name) in self.shared


class ReferenceBatchTestCase(unittest.TestCase):
    USER = "employee@example.com"

    def batch(self, site, **kwargs):
        patcher = patch.object(
            reference_batch,
            "_user_permission_doctypes",
            side_effect=lambda frappe, user: frozenset(site.user_permissions),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return ReferenceBatch(site, self.USER, **kwargs)

    def test_one_query_answers_every_document_of_a_doctype(self):
        site = FakeSite()
        batch = self.batch(site)
        batch.load([("Material Request", "MR-1"), ("Material Request", "MR-2"), ("Material Request", "MR-1")])

        self.assertEqual([query[0] for query in site.queries], ["Material Request"])
        self.assertEqual(site.queries[0][1], {"name": ["in", ["MR-1", "MR-2"]]})
        self.assertEqual(site.queries[0][2], ["name", "owner", "customer_name"])
        self.assertTrue(batch.can_read("Material Request", "MR-1"))
        self.assertTrue(batch.can_read("Material Request", "MR-2"))
        self.assertEqual(len(site.queries), 1, "answers are kept for the request")

    def test_titles_are_plain_text_and_fall_back_to_the_name(self):
        site = FakeSite()
        batch = self.batch(site)
        batch.load([("Material Request", "MR-1"), ("Material Request", "MR-3"), ("Quotation", "QTN-1")])

        self.assertEqual(batch.title("Material Request", "MR-1"), "عميل أول")
        self.assertEqual(batch.title("Material Request", "MR-3"), "MR-3")
        self.assertEqual(batch.title("Quotation", "QTN-1"), "QTN-1")
        self.assertIsNone(batch.title("Material Request", "MR-404"))

    def test_counter_does_not_fetch_titles(self):
        site = FakeSite()
        batch = self.batch(site, with_titles=False)
        batch.load([("Material Request", "MR-1")])

        self.assertEqual(site.queries[0][2], ["name", "owner"])
        self.assertIsNone(batch.title("Material Request", "MR-1"))

    def test_missing_document_is_not_readable_and_never_checked(self):
        site = FakeSite()
        batch = self.batch(site)
        batch.load([("Material Request", "MR-404"), ("Material Request", "MR-1")])

        self.assertFalse(batch.can_read("Material Request", "MR-404"))
        self.assertEqual([call[1] for call in site.permission_calls], ["MR-1"])

    def test_document_without_role_access_is_readable_only_when_shared(self):
        site = FakeSite()
        site.role_read.discard("Quotation")
        self.assertFalse(self.batch(site).can_read("Quotation", "QTN-1"))
        site.shared.add(("Quotation", "QTN-1"))
        self.assertTrue(self.batch(site).can_read("Quotation", "QTN-1"))

    def test_user_permissions_see_parent_and_child_link_values(self):
        site = FakeSite()
        site.user_permissions = {"Company": {"Namar"}, "Account": {"ACC-1"}}
        batch = self.batch(site)
        batch.load([("Material Request", name) for name in ("MR-1", "MR-2", "MR-3")])

        # MR-2 belongs to another company; MR-3 has a row on a restricted account.
        self.assertTrue(batch.can_read("Material Request", "MR-1"))
        self.assertFalse(batch.can_read("Material Request", "MR-2"))
        self.assertFalse(batch.can_read("Material Request", "MR-3"))
        self.assertEqual(
            site.queries[0][2], ["name", "owner", "customer_name", "company"],
            "only links the employee's permissions can restrict are fetched",
        )
        self.assertEqual(site.queries[1][0], "Material Request Item")
        self.assertEqual(
            site.queries[1][1],
            {"parent": ["in", ["MR-1", "MR-2", "MR-3"]], "parenttype": "Material Request", "parentfield": "items"},
        )
        self.assertEqual(site.queries[1][2], ["parent", "parentfield", "idx", "expense_account"])

    def test_batched_answer_equals_the_per_document_answer(self):
        references = [("Material Request", name) for name in ("MR-1", "MR-2", "MR-3", "MR-404")]
        for user_permissions in ({}, {"Company": {"Namar"}}, {"Account": {"ACC-1"}}, {"Warehouse": {"W"}}):
            site = FakeSite()
            site.user_permissions = user_permissions
            fast = self.batch(site)
            fast.load(references)
            site.conf[reference_batch.DISABLE_CONFIG_KEY] = 1
            slow = self.batch(site)
            slow.load(references)
            with self.subTest(user_permissions=user_permissions):
                self.assertEqual(
                    [fast.can_read(*reference) for reference in references],
                    [slow.can_read(*reference) for reference in references],
                )

    def test_child_tables_are_not_read_without_restricting_permissions(self):
        site = FakeSite()
        site.user_permissions = {"Warehouse": {"W"}}
        self.batch(site).load([("Material Request", "MR-1")])
        self.assertEqual([query[0] for query in site.queries], ["Material Request"])
        self.assertEqual(site.queries[0][2], ["name", "owner", "customer_name", "set_warehouse"])

    def test_controller_hook_keeps_the_per_document_path(self):
        for hooks in ({"ToDo": ["app.todo.has_permission"]}, {"*": ["app.everything"]}):
            site = FakeSite()
            site.hooks = hooks
            batch = self.batch(site)
            with self.subTest(hooks=hooks):
                self.assertTrue(batch.can_read("ToDo", "TODO-1"))
                self.assertEqual(site.queries, [])
                self.assertEqual(site.permission_calls, [("ToDo", "TODO-1", self.USER)])
                self.assertIsNone(batch.title("ToDo", "TODO-1"))

    def test_single_doctype_and_switch_keep_the_per_document_path(self):
        site = FakeSite()
        self.assertFalse(self.batch(site).can_read("Settings", "Other"))
        self.assertEqual(site.queries, [])

        site = FakeSite()
        site.conf[reference_batch.DISABLE_CONFIG_KEY] = "1"
        self.assertTrue(self.batch(site).can_read("Material Request", "MR-1"))
        self.assertEqual(site.queries, [])

    def test_unknown_doctype_is_not_readable(self):
        site = FakeSite()
        self.assertFalse(self.batch(site).can_read("Removed DocType", "X-1"))

    def test_failure_falls_back_to_the_per_document_path_and_is_logged(self):
        site = FakeSite()
        original = site.get_all
        site.get_all = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("database"))
        batch = self.batch(site)

        self.assertTrue(batch.can_read("Material Request", "MR-1"))
        self.assertEqual(site.permission_calls, [("Material Request", "MR-1", self.USER)])
        self.assertEqual(len(site.logged), 1)
        site.get_all = original

    def test_long_lists_are_read_in_chunks(self):
        site = FakeSite()
        site.tables["Quotation"] = [Row(name=f"QTN-{index}", owner="x") for index in range(1201)]
        batch = self.batch(site)
        batch.load([("Quotation", f"QTN-{index}") for index in range(1201)])

        self.assertEqual([len(query[1]["name"][1]) for query in site.queries], [500, 500, 201])
        self.assertTrue(batch.can_read("Quotation", "QTN-1200"))

    def test_blank_reference_is_ignored(self):
        site = FakeSite()
        batch = self.batch(site)
        batch.load([("", "MR-1"), ("Material Request", None)])
        self.assertFalse(batch.can_read("Material Request", ""))
        self.assertEqual(site.queries, [])


if __name__ == "__main__":
    unittest.main()
