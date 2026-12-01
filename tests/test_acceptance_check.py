"""The TEST-only acceptance aid of My Followups: guarded, and limited to the page's own API."""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


CHECK_PATH = Path(__file__).resolve().parents[1] / "namar_test" / "followups" / "acceptance_check.py"
ADMIN = "admin@example.com"
EMPLOYEE = "employee@example.com"
DISABLED = "left@example.com"


class Row(dict):
    def __getattr__(self, key):
        return self.get(key)


class Site:
    """A small fake site with two API modules, two employees and a few inbox documents."""

    def __init__(self, *, enabled=True, system_manager=True):
        fake = ModuleType("frappe")
        fake.PermissionError = type("PermissionError", (Exception,), {})
        fake.ValidationError = type("ValidationError", (Exception,), {})
        fake.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
        fake.conf = {"followup_acceptance_check_enabled": 1} if enabled else {}
        fake.session = SimpleNamespace(user=ADMIN)
        fake.flags = Row()
        fake.message_log = []
        fake.whitelisted = []
        self.user_switches = []

        def whitelist(*args, **kwargs):
            def decorate(function):
                fake.whitelisted.append(function)
                return function

            return decorate

        def throw(message, exception=Exception):
            raise exception(message)

        def only_for(role):
            if not system_manager:
                raise fake.PermissionError(role)

        def set_user(user):
            self.user_switches.append(user)
            fake.session.user = user

        fake.whitelist = whitelist
        fake.throw = throw
        fake.only_for = only_for
        fake.set_user = set_user
        fake.parse_json = lambda value: __import__("json").loads(value) if isinstance(value, str) else value

        self.users = {EMPLOYEE: 1, DISABLED: 0, ADMIN: 1, "Administrator": 1}
        self.threads = [
            Row(reference_doctype="Sales Order", reference_name="SO-1"),
            Row(reference_doctype="Sales Order", reference_name="SO-2"),
            Row(reference_doctype="Sales Order", reference_name="SO-1"),
            Row(reference_doctype="ToDo", reference_name="TODO-1"),
            Row(reference_doctype="Sales Order", reference_name="SO-GONE"),
        ]
        self.documents = {
            "Sales Order": {
                "SO-1": Row(name="SO-1", owner="x", customer_name="مؤسسة الباب"),
                "SO-2": Row(name="SO-2", owner="x", customer_name="شركة النور"),
            },
            "ToDo": {"TODO-1": Row(name="TODO-1", owner="x")},
        }
        self.denied_by_document: set[str] = set()
        self.denied_by_stub: set[str] = set()

        def meta(doctype):
            return SimpleNamespace(
                issingle=False, is_virtual=False, istable=False,
                get_title_field=lambda: "customer_name" if doctype == "Sales Order" else "name",
                get_link_fields=lambda: [], get_table_fields=lambda: [],
            )

        def get_all(doctype, filters=None, fields=None, **kwargs):
            if doctype == "Namar Mention Thread":
                assert filters == {"for_user": EMPLOYEE}
                return list(self.threads)
            if filters is None:
                # A sample: names only, in the requested order of change.
                rows = list(self.documents[doctype].values())
                if kwargs["order_by"] == "modified asc":
                    rows.reverse()
                return [Row(name=row.name) for row in rows[: kwargs["limit_page_length"]]]
            wanted = set(filters["name"][1])
            return [Row({key: row.get(key) for key in fields}) for name, row in self.documents[doctype].items() if name in wanted]

        def has_permission(doctype, permission_type, *, doc, user):
            assert (permission_type, user) == ("read", EMPLOYEE)
            if isinstance(doc, str):
                return doc not in self.denied_by_document
            return doc.name not in self.denied_by_stub

        def get_doc(doctype, name):
            document = self.documents[doctype][name]
            return SimpleNamespace(meta=meta(doctype), get=document.get)

        fake.get_meta = meta
        fake.get_all = get_all
        fake.has_permission = has_permission
        fake.get_doc = get_doc
        fake.get_hooks = lambda name: {"ToDo": ["hook"]}
        fake.log_error = lambda **kwargs: None
        fake.db = SimpleNamespace(
            get_value=lambda doctype, filters, field, **kwargs: self._get_value(doctype, filters),
            exists=lambda doctype, name: doctype == "DocType" and name in self.documents,
        )
        self.frappe = fake

        # The page's API modules, and one module that is not part of it.
        self.api_calls = []
        followups_api = ModuleType("namar_test.followups.api")
        mentions_api = ModuleType("namar_test.mentions.api")
        other = ModuleType("namar_test.other")

        @whitelist()
        def get_followups(bucket="all"):
            self.api_calls.append(("get_followups", fake.session.user, bucket))
            return {"bucket": bucket, "as": fake.session.user}

        @whitelist()
        def complete_followup(todo_name, result=""):
            self.api_calls.append(("complete_followup", fake.session.user, todo_name))
            raise fake.PermissionError("ليست متابعتك")

        @whitelist()
        def get_mentions():
            return {"as": fake.session.user}

        @whitelist()
        def delete_everything():
            raise AssertionError("never reachable")

        def internal_helper():
            raise AssertionError("never reachable")

        followups_api.get_followups = get_followups
        followups_api.complete_followup = complete_followup
        followups_api.internal_helper = internal_helper
        followups_api._private = get_followups
        mentions_api.get_mentions = get_mentions
        other.delete_everything = delete_everything
        self.api = {
            "namar_test.followups.api": followups_api,
            "namar_test.mentions.api": mentions_api,
            "namar_test.other": other,
        }

        self.patches_run = []

        def get_attr(path):
            module_name, _, function_name = path.rpartition(".")
            if module_name.startswith("namar_test.patches.v0_0_10."):
                return lambda: self.patches_run.append(module_name.rsplit(".", 1)[1])
            return getattr(self.api[module_name], function_name)

        fake.get_attr = get_attr

        name = f"_namar_acceptance_check_test_{id(self)}"
        spec = importlib.util.spec_from_file_location(name, CHECK_PATH)
        self.check = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"frappe": fake, name: self.check}):
            spec.loader.exec_module(self.check)

    def _get_value(self, doctype, filters):
        if doctype == "User":
            name = filters["name"]
            return name if self.users.get(name) == filters.get("enabled", self.users.get(name)) else None
        return filters["name"] if filters["name"] in self.documents.get(doctype, {}) else None


class AcceptanceGuardTestCase(unittest.TestCase):
    def test_everything_is_inert_without_the_site_setting(self):
        site = Site(enabled=False)
        with self.assertRaises(site.frappe.PermissionError):
            site.check.run_as(EMPLOYEE, "namar_test.followups.api.get_followups")
        with self.assertRaises(site.frappe.PermissionError):
            site.check.compare_reference_checks(EMPLOYEE)
        self.assertEqual(site.api_calls, [])
        self.assertEqual(site.user_switches, [])

    def test_only_a_system_manager_may_use_it(self):
        site = Site(system_manager=False)
        with self.assertRaises(site.frappe.PermissionError):
            site.check.run_as(EMPLOYEE, "namar_test.followups.api.get_followups")
        with self.assertRaises(site.frappe.PermissionError):
            site.check.compare_reference_checks(EMPLOYEE)
        self.assertEqual(site.user_switches, [])


class RunAsTestCase(unittest.TestCase):
    def test_runs_a_page_method_as_the_employee_and_returns_to_the_caller(self):
        site = Site()

        result = site.check.run_as(EMPLOYEE, "namar_test.followups.api.get_followups", '{"bucket": "stale"}')

        self.assertEqual(
            result,
            {
                "user": EMPLOYEE,
                "method": "namar_test.followups.api.get_followups",
                "result": {"bucket": "stale", "as": EMPLOYEE},
            },
        )
        self.assertEqual(site.user_switches, [EMPLOYEE, ADMIN])
        self.assertEqual(site.frappe.session.user, ADMIN)
        self.assertEqual(site.check.run_as(EMPLOYEE, "namar_test.mentions.api.get_mentions")["result"], {"as": EMPLOYEE})

    def test_the_caller_is_restored_when_the_method_refuses(self):
        site = Site()

        with self.assertRaises(site.frappe.PermissionError):
            site.check.run_as(EMPLOYEE, "namar_test.followups.api.complete_followup", {"todo_name": "TODO-9"})

        self.assertEqual(site.api_calls, [("complete_followup", EMPLOYEE, "TODO-9")])
        self.assertEqual(site.frappe.session.user, ADMIN)

    def test_only_whitelisted_methods_of_the_page_api_are_reachable(self):
        site = Site()
        for method in (
            "namar_test.other.delete_everything",
            "namar_test.followups.api.internal_helper",
            "namar_test.followups.api._private",
            "frappe.client.delete",
            "get_followups",
            "",
        ):
            with self.subTest(method=method), self.assertRaises(site.frappe.ValidationError):
                site.check.run_as(EMPLOYEE, method)
        self.assertEqual(site.user_switches, [])

    def test_the_target_is_an_enabled_employee_and_the_arguments_an_object(self):
        site = Site()
        for user in ("Administrator", "Guest", DISABLED, "nobody@example.com", ""):
            with self.subTest(user=user), self.assertRaises(site.frappe.ValidationError):
                site.check.run_as(user, "namar_test.followups.api.get_followups")
        with self.assertRaises(site.frappe.ValidationError):
            site.check.run_as(EMPLOYEE, "namar_test.followups.api.get_followups", '["stale"]')
        self.assertEqual(site.user_switches, [])


class RunPatchTestCase(unittest.TestCase):
    def test_runs_only_the_one_time_patches_of_this_release(self):
        site = Site()

        self.assertEqual(
            site.check.run_patch("set_followup_requesters"), {"patch": "set_followup_requesters", "ran": True}
        )
        self.assertEqual(site.patches_run, ["set_followup_requesters"])
        for name in ("configure_approval_index", "../v0_0_9/configure_approval_index", "", "execute"):
            with self.subTest(name=name), self.assertRaises(site.frappe.ValidationError):
                site.check.run_patch(name)
        self.assertEqual(site.patches_run, ["set_followup_requesters"])

    def test_is_guarded_like_the_rest(self):
        for site in (Site(enabled=False), Site(system_manager=False)):
            with self.assertRaises(site.frappe.PermissionError):
                site.check.run_patch("set_followup_requesters")
            self.assertEqual(site.patches_run, [])


class CompareReferenceChecksTestCase(unittest.TestCase):
    def setUp(self):
        from namar_test.followups import reference_batch

        patcher = patch.object(reference_batch, "_user_permission_doctypes", return_value=frozenset({"Branch"}))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_agreement_is_reported_with_what_was_compared(self):
        site = Site()

        report = site.check.compare_reference_checks(EMPLOYEE)["users"][0]

        self.assertEqual(report["user"], EMPLOYEE)
        self.assertEqual((report["conversations"], report["documents"], report["readable"]), (5, 4, 3))
        self.assertEqual(report["difference_count"], 0)
        self.assertEqual(report["title_difference_count"], 0)
        self.assertEqual(report["titles_checked"], 2)
        self.assertEqual(report["user_permission_doctypes"], ["Branch"])
        self.assertEqual(
            report["by_doctype"],
            {
                "Sales Order": {"references": 3, "readable": 2, "batched": True},
                # A controller hook decides per document there.
                "ToDo": {"references": 1, "readable": 1, "batched": False},
            },
        )
        self.assertEqual(site.frappe.session.user, ADMIN)

    def test_a_divergence_between_the_two_checks_is_named(self):
        site = Site()
        site.denied_by_document.add("SO-2")     # the full check refuses it, the batched one does not

        report = site.check.compare_reference_checks(f'["{EMPLOYEE}"]')["users"][0]

        self.assertEqual(report["difference_count"], 1)
        self.assertEqual(
            report["differences"],
            [{"doctype": "Sales Order", "name": "SO-2", "batched": True, "one_by_one": False}],
        )

    def test_a_title_that_differs_from_the_document_is_named(self):
        site = Site()
        original = site.documents["Sales Order"]["SO-1"]
        site.frappe.get_doc = lambda doctype, name: SimpleNamespace(
            meta=site.frappe.get_meta(doctype),
            get=lambda field: "عنوان آخر" if name == "SO-1" else site.documents[doctype][name].get(field),
        )

        report = site.check.compare_reference_checks(EMPLOYEE, title_sample=10)["users"][0]

        self.assertEqual(original.customer_name, "مؤسسة الباب")
        self.assertEqual(
            report["title_differences"],
            [{"doctype": "Sales Order", "name": "SO-1", "batched": "مؤسسة الباب", "document": "عنوان آخر"}],
        )

    def test_a_sample_of_documents_can_stand_in_for_the_inbox(self):
        site = Site()
        site.documents["Sales Order"]["SO-3"] = Row(name="SO-3", owner="x", customer_name="مؤسسة ثالثة")
        site.denied_by_stub.add("SO-3")
        site.denied_by_document.add("SO-3")

        result = site.check.compare_reference_checks(EMPLOYEE, doctypes='["Sales Order", "ToDo"]', per_doctype=2)
        report = result["users"][0]

        self.assertEqual(result["source"], "sample")
        # One newest and one oldest of each DocType; nobody was mentioned on them.
        self.assertEqual((report["conversations"], report["documents"], report["readable"]), (0, 3, 2))
        self.assertEqual(report["difference_count"], 0)
        self.assertEqual(report["by_doctype"]["Sales Order"], {"references": 2, "readable": 1, "batched": True})
        self.assertEqual(site.check.compare_reference_checks(EMPLOYEE)["source"], "inbox")
        for doctypes in ("Unknown DocType", ",".join(f"D{i}" for i in range(13))):
            with self.subTest(doctypes=doctypes), self.assertRaises(site.frappe.ValidationError):
                site.check.compare_reference_checks(EMPLOYEE, doctypes=doctypes)

    def test_the_users_are_named_and_bounded(self):
        site = Site()
        for users in ("", "[]", ",".join(f"u{i}@example.com" for i in range(13)), "Administrator", DISABLED):
            with self.subTest(users=users), self.assertRaises(site.frappe.ValidationError):
                site.check.compare_reference_checks(users)


if __name__ == "__main__":
    unittest.main()
