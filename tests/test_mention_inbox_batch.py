from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from namar_custom.followups import reference_batch
from test_mention_inbox_permissions import (
    FakeFrappeDict,
    load_mention_service,
    mention_thread,
)


USER = "employee@example.com"


def sales_thread(name, reference_name, **extra):
    return mention_thread(name, reference_name=reference_name, reference_doctype="Sales Order", **extra)


def load_batched_service(thread_rows, *, documents, hooked=("ToDo",)):
    """The inbox service on a site where Sales Order takes the batched path."""

    module, fake_frappe = load_mention_service(thread_rows, user=USER)
    fake_frappe.conf = {}
    fake_frappe.queries = []
    fake_frappe.title_loads = []
    fake_frappe.get_hooks = lambda name: {doctype: ["hook"] for doctype in hooked}
    fake_frappe.get_meta = lambda doctype: SimpleNamespace(
        issingle=False,
        is_virtual=False,
        istable=False,
        get_title_field=lambda: "customer_name" if doctype == "Sales Order" else "name",
        get_link_fields=lambda: [],
        get_table_fields=lambda: [],
    )

    def get_all(doctype, filters=None, fields=None, **kwargs):
        fake_frappe.queries.append((doctype, filters, fields))
        wanted = set(filters["name"][1])
        return [
            FakeFrappeDict({key: row.get(key) for key in fields})
            for row in documents.get(doctype, [])
            if row["name"] in wanted
        ]

    def has_permission(doctype, permission_type, *, doc, user):
        name = doc if isinstance(doc, str) else doc.name
        fake_frappe.permission_calls.append((doctype, permission_type, name, user))
        return not str(name).endswith("-DENIED")

    fake_frappe.get_all = get_all
    fake_frappe.has_permission = has_permission
    fake_frappe.db.references.update(
        (doctype, row["name"]) for doctype, rows in documents.items() for row in rows
    )

    def per_document_title(doctype, name, cache=None):
        fake_frappe.title_loads.append((doctype, name))
        return f"عنوان {name}"

    module.followup_service._readable_reference_title = per_document_title
    return module, fake_frappe


class MentionInboxBatchTestCase(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(
            reference_batch, "_user_permission_doctypes", return_value=frozenset()
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    DOCUMENTS = {
        "Sales Order": [
            {"name": "SO-1", "owner": "x", "customer_name": "مؤسسة الباب"},
            {"name": "SO-2", "owner": "x", "customer_name": "شركة النور"},
            {"name": "SO-DENIED", "owner": "x", "customer_name": "سري"},
        ]
    }

    def test_list_reads_each_doctype_once_and_loads_no_document(self):
        module, fake_frappe = load_batched_service(
            [
                sales_thread("THREAD-1", "SO-1"),
                sales_thread("THREAD-2", "SO-2"),
                sales_thread("THREAD-3", "SO-DENIED"),
                sales_thread("THREAD-4", "SO-GONE"),
            ],
            documents=self.DOCUMENTS,
        )

        result = module.get_mentions(bucket="open")

        self.assertEqual({item["name"] for item in result["items"]}, {"THREAD-1", "THREAD-2"})
        self.assertEqual(result["counts"]["open"], 2)
        self.assertEqual(
            {item["name"]: item["reference_title"] for item in result["items"]},
            {"THREAD-1": "مؤسسة الباب", "THREAD-2": "شركة النور"},
        )
        self.assertEqual(len(fake_frappe.queries), 1)
        self.assertEqual(fake_frappe.queries[0][2], ["name", "owner", "customer_name"])
        self.assertEqual(fake_frappe.title_loads, [], "no document is loaded for a title")

    def test_search_uses_the_batched_title(self):
        module, _ = load_batched_service(
            [sales_thread("THREAD-1", "SO-1"), sales_thread("THREAD-2", "SO-2")],
            documents=self.DOCUMENTS,
        )

        result = module.get_mentions(bucket="open", search="النور", search_scope="title")

        self.assertEqual([item["name"] for item in result["items"]], ["THREAD-2"])
        self.assertEqual(result["total"], 1)

    def test_per_document_doctype_loads_titles_only_for_the_visible_page(self):
        threads = [
            mention_thread(f"THREAD-{index}", reference_name=f"TODO-{index}",
                           latest_mentioned_at=f"2026-08-18 10:{index:02d}:00")
            for index in range(6)
        ]
        module, fake_frappe = load_batched_service(
            threads, documents={"ToDo": [{"name": f"TODO-{index}"} for index in range(6)]}
        )

        result = module.get_mentions(bucket="open", page_length=2)

        self.assertEqual(result["total"], 6)
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(fake_frappe.queries, [], "a hooked DocType is never batched")
        self.assertEqual(len(fake_frappe.title_loads), 2)
        self.assertEqual(result["items"][0]["reference_title"], "عنوان TODO-5")

    def test_per_document_doctype_loads_all_titles_only_when_the_title_is_searched(self):
        threads = [mention_thread(f"THREAD-{index}", reference_name=f"TODO-{index}") for index in range(4)]
        documents = {"ToDo": [{"name": f"TODO-{index}"} for index in range(4)]}

        module, fake_frappe = load_batched_service(threads, documents=documents)
        module.get_mentions(bucket="open", search="TODO-3", search_scope="document", page_length=1)
        self.assertEqual(len(fake_frappe.title_loads), 1)

        module, fake_frappe = load_batched_service(threads, documents=documents)
        result = module.get_mentions(bucket="open", search="عنوان TODO-2", search_scope="title")
        self.assertEqual([item["name"] for item in result["items"]], ["THREAD-2"])
        self.assertGreaterEqual(len(fake_frappe.title_loads), 4)

    def test_open_counter_reads_only_names_and_owners(self):
        module, fake_frappe = load_batched_service(
            [
                sales_thread("THREAD-1", "SO-1"),
                sales_thread("THREAD-2", "SO-DENIED"),
                sales_thread("THREAD-3", "SO-2", status="Closed"),
            ],
            documents=self.DOCUMENTS,
        )

        self.assertEqual(module.get_open_mention_count(), 1)
        self.assertEqual(len(fake_frappe.queries), 1)
        self.assertEqual(fake_frappe.queries[0][1], {"name": ["in", ["SO-1", "SO-DENIED"]]})
        self.assertEqual(fake_frappe.queries[0][2], ["name", "owner"])


if __name__ == "__main__":
    unittest.main()
