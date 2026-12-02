"""HTTP-service contracts when the approval worklist is read directly.

The worklist engine is replaced at its read boundary; these tests run the real
service functions and assert the payload the page and the navbar consume.
"""
from __future__ import annotations

from contextlib import contextmanager
import importlib
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_followup_approval_counts import FakeFrappeDict, load_service


USER = "employee@example.com"


def worklist_item(name: str) -> dict:
    return {
        "name": f"Material Request::{name}", "status": "Open", "reference_doctype": "Material Request",
        "reference_name": name, "workflow_state": "اعتماد التصنيع", "user": None, "creation": None,
        "modified": "2026-11-30 10:00:00", "last_activity": "2026-11-30 10:00:00",
        "routing": {"mode": "Role", "targets": [], "responsible_users": [], "fallback": False, "note": ""},
        "reference_route": f"/app/Material Request/{name}", "reference_title": "عميل",
    }


class Document(FakeFrappeDict):
    def __init__(self, **values):
        super().__init__(values)
        self.meta = SimpleNamespace(get_title_field=lambda: "customer_name", has_field=lambda name: name in self)
        self.permission_checks = []

    def check_permission(self, permission):
        self.permission_checks.append(permission)


class DirectServiceRuntime:
    def __init__(self):
        self.service, self.frappe = load_service()
        self.frappe.conf.followup_approval_direct_enabled = True
        # The projection flag stays on to prove that direct mode takes precedence.
        self.frappe.conf.followup_approval_index_enabled = True
        self.frappe.log_error = Mock()
        self.frappe.get_all = Mock(return_value=[])
        self.items = [worklist_item(f"MREQ-{index}") for index in range(3)]
        self.direct = ModuleType("namar_custom.followups.approval_direct")
        self.direct.MODE = "direct"
        self.direct.read_counts = Mock(return_value={"open": 41, "state": "ready", "mode": "direct", "message": ""})
        self.direct.read_page = Mock(return_value={
            "items": self.items, "has_more": True, "next_start": 25, "open": 41, "state": "ready", "mode": "direct",
        })
        self.document = Document(doctype="Material Request", name="MREQ-0", customer_name="عميل", owner="x@x.sa",
                                 modified="2026-11-30 10:00:00", docstatus=1)
        self.direct.read_detail = Mock(return_value={
            "item": self.items[0], "document": self.document,
            "available_actions": [{"action": "اعتماد", "next_state": "جاري التصنيع", "allowed": "قسم الإنتاج"}],
            "permitted_roles": ["قسم الإنتاج"],
        })
        forbidden = Mock(side_effect=AssertionError("The projection must not be consulted in direct mode"))
        self.index = ModuleType("namar_custom.followups.approval_index")
        for name in ("read_counts", "read_page", "assert_visible", "verify_snapshot"):
            setattr(self.index, name, forbidden)

    @contextmanager
    def installed(self):
        package = importlib.import_module("namar_custom.followups")
        with (
            patch.dict(sys.modules, {
                "namar_custom.followups.approval_direct": self.direct,
                "namar_custom.followups.approval_index": self.index,
            }),
            patch.object(package, "approval_direct", self.direct, create=True),
            patch.object(package, "approval_index", self.index, create=True),
        ):
            yield self

    @contextmanager
    def counters_installed(self):
        mentions = ModuleType("namar_custom.mentions.service")
        mentions.get_open_mention_count = Mock(return_value=7)
        package = ModuleType("namar_custom.mentions")
        package.service = mentions
        with (
            self.installed(),
            patch.dict(sys.modules, {"namar_custom.mentions": package, "namar_custom.mentions.service": mentions}),
            patch.object(self.service, "_followup_open_count", return_value=4),
            patch.object(self.service, "_followup_overdue_count", return_value=2),
        ):
            yield self


class DirectListTests(unittest.TestCase):
    def test_list_is_ready_with_the_total_from_the_same_plan(self):
        runtime = DirectServiceRuntime()
        with runtime.installed():
            result = runtime.service.get_approvals(page_length=25)
        self.assertEqual((result["status"], result["mode"]), ("ready", "direct"))
        self.assertEqual(result["items"], runtime.items)
        self.assertEqual((result["has_more"], result["next_start"], result["limit_start"], result["page_length"]), (True, 25, 0, 25))
        self.assertEqual((result["counts"], result["total"]), ({"open": 41}, 41))
        runtime.direct.read_page.assert_called_once_with(USER, search="", search_field="all", start=0, page_length=25)

    def test_search_passes_scope_and_reports_no_invented_total(self):
        runtime = DirectServiceRuntime()
        with runtime.installed():
            result = runtime.service.get_approvals(search="  اعتماد ", search_scope="state", limit_start=25, page_length=10)
        runtime.direct.read_page.assert_called_once_with(USER, search="اعتماد", search_field="state", start=25, page_length=10)
        self.assertNotIn("total", result)
        self.assertEqual((result["search"], result["search_scope"], result["counts"]), ("اعتماد", "state", {"open": 41}))

    def test_failure_is_unknown_not_zero_and_is_logged(self):
        runtime = DirectServiceRuntime()
        runtime.direct.read_page.side_effect = RuntimeError("database")
        with runtime.installed():
            result = runtime.service.get_approvals()
        self.assertEqual((result["status"], result["items"], result["counts"]), ("error", [], {"open": None}))
        self.assertTrue(result["message"])
        runtime.frappe.log_error.assert_called_once()

    def test_failure_is_handled_even_when_logging_itself_fails(self):
        runtime = DirectServiceRuntime()
        runtime.direct.read_page.side_effect = RuntimeError("database")
        runtime.frappe.log_error.side_effect = RuntimeError("log storage")
        with runtime.installed():
            self.assertEqual(runtime.service.get_approvals()["status"], "error")


class DirectCounterTests(unittest.TestCase):
    def test_navbar_counts_include_the_direct_total_and_its_mode(self):
        runtime = DirectServiceRuntime()
        with runtime.counters_installed():
            result = runtime.service.get_my_followups_counts()
        self.assertEqual(result["counts"], {"mentions": 7, "followups": 4, "approvals": 41, "total": 52})
        self.assertEqual(result["attention_counts"], {"mentions": 7, "followups": 2, "approvals": 41, "total": 50})
        self.assertEqual((result["approval_status"], result["approval_mode"]), ("ready", "direct"))
        runtime.direct.read_counts.assert_called_once_with(USER)

    def test_counter_failure_keeps_inbox_and_followups_and_marks_approvals_unknown(self):
        runtime = DirectServiceRuntime()
        runtime.direct.read_counts.side_effect = RuntimeError("database")
        with runtime.counters_installed():
            result = runtime.service.get_my_followups_counts()
        self.assertEqual(result["counts"], {"mentions": 7, "followups": 4, "approvals": None, "total": None})
        self.assertEqual(result["approval_status"], "error")
        self.assertNotIn("approval_mode", result)


class DirectDetailTests(unittest.TestCase):
    def test_detail_keeps_the_page_contract_and_rechecks_reading(self):
        runtime = DirectServiceRuntime()
        with runtime.installed():
            result = runtime.service.get_approval_detail("Material Request::MREQ-0")
        runtime.direct.read_detail.assert_called_once_with(USER, "Material Request::MREQ-0")
        self.assertEqual(result["approval"], runtime.items[0])
        self.assertEqual((result["reference"]["doctype"], result["reference"]["name"], result["reference"]["title"]),
                         ("Material Request", "MREQ-0", "عميل"))
        self.assertEqual(result["available_actions"][0]["action"], "اعتماد")
        self.assertEqual((result["permitted_roles"], result["timeline"], result["mode"]), (["قسم الإنتاج"], [], "direct"))
        self.assertEqual((result["comments"], result["comments_has_more"]), ([], False))
        self.assertIn("read", runtime.document.permission_checks)

    def test_unavailable_document_is_one_clear_refusal(self):
        for error in ("PermissionError", "DoesNotExistError"):
            runtime = DirectServiceRuntime()
            runtime.direct.read_detail.side_effect = getattr(runtime.frappe, error)
            with runtime.installed(), self.assertRaises(runtime.frappe.PermissionError) as raised:
                runtime.service.get_approval_detail("Material Request::MREQ-0")
            self.assertIn("غير متاحة", str(raised.exception))

    def test_long_document_key_is_accepted_and_empty_key_rejected(self):
        runtime = DirectServiceRuntime()
        key = "Material Transport Order::" + "م" * 140
        with runtime.installed():
            runtime.service.get_approval_detail(key)
            runtime.direct.read_detail.assert_called_once_with(USER, key)
            with self.assertRaises(runtime.frappe.ValidationError):
                runtime.service.get_approval_detail("  ")


class ApplyActionTests(unittest.TestCase):
    KEY = "Material Request::MREQ-0"
    STATE = "اعتماد التصنيع"

    def runtime(self):
        runtime = DirectServiceRuntime()
        runtime.direct.split_key = lambda key: tuple(str(key).split("::", 1)) if "::" in str(key) else None
        runtime.applied = []
        runtime.locks = []
        runtime.frappe.model.workflow.apply_workflow = lambda doc, action: runtime.applied.append((doc, action))
        runtime.frappe.db.get_value = lambda doctype, name, field=None, **kw: "جاري التصنيع"
        runtime.frappe.message_log = []
        runtime.frappe.flags = FakeFrappeDict()
        return runtime

    @contextmanager
    def ready(self, runtime, *, exists=True):
        def reference_exists(frappe, doctype, name, *, for_update=False):
            runtime.locks.append((doctype, name, for_update))
            return exists

        with (
            runtime.installed(),
            patch.object(runtime.service, "reference_exists", side_effect=reference_exists),
            patch.object(runtime.service, "get_workflow_name", return_value="طلب مواد"),
            patch.object(runtime.service, "get_workflow_state_field", return_value="workflow_state"),
        ):
            yield

    def test_action_goes_through_the_native_workflow_after_locking_the_document(self):
        runtime = self.runtime()
        with self.ready(runtime):
            result = runtime.service.apply_approval_action(self.KEY, "اعتماد", self.STATE)

        self.assertEqual(runtime.locks, [("Material Request", "MREQ-0", True)])
        runtime.direct.read_detail.assert_called_once_with(USER, self.KEY)
        self.assertEqual(runtime.applied, [(runtime.document, "اعتماد")])
        self.assertEqual(
            result,
            {
                "reference_doctype": "Material Request", "reference_name": "MREQ-0", "action": "اعتماد",
                "previous_state": self.STATE, "workflow_state": "جاري التصنيع",
            },
        )

    def test_document_that_moved_on_is_never_advanced_twice(self):
        runtime = self.runtime()
        with self.ready(runtime), self.assertRaises(runtime.frappe.ValidationError) as raised:
            runtime.service.apply_approval_action(self.KEY, "اعتماد", "مراجعة العقد")
        self.assertIn("تغيّرت مرحلة المستند", str(raised.exception))
        self.assertEqual(runtime.applied, [])

    def test_only_an_action_open_to_the_employee_is_applied(self):
        runtime = self.runtime()
        with self.ready(runtime), self.assertRaises(runtime.frappe.PermissionError):
            runtime.service.apply_approval_action(self.KEY, "إلغاء", self.STATE)
        self.assertEqual(runtime.applied, [])

    def test_document_not_waiting_for_the_employee_is_one_clear_refusal(self):
        for error in ("PermissionError", "DoesNotExistError"):
            runtime = self.runtime()
            runtime.direct.read_detail.side_effect = getattr(runtime.frappe, error)
            with self.ready(runtime), self.assertRaises(runtime.frappe.PermissionError) as raised:
                runtime.service.apply_approval_action(self.KEY, "اعتماد", self.STATE)
            self.assertIn("غير متاحة", str(raised.exception))
            self.assertEqual(runtime.applied, [])

        runtime = self.runtime()
        with self.ready(runtime, exists=False), self.assertRaises(runtime.frappe.PermissionError):
            runtime.service.apply_approval_action(self.KEY, "اعتماد", self.STATE)
        runtime.direct.read_detail.assert_not_called()

    def test_incomplete_request_and_bad_key_are_rejected_before_any_read(self):
        runtime = self.runtime()
        with self.ready(runtime):
            for arguments in ((self.KEY, " ", self.STATE), (self.KEY, "اعتماد", ""), ("", "اعتماد", self.STATE)):
                with self.assertRaises(runtime.frappe.ValidationError):
                    runtime.service.apply_approval_action(*arguments)
            with self.assertRaises(runtime.frappe.PermissionError):
                runtime.service.apply_approval_action("MREQ-0", "اعتماد", self.STATE)
        self.assertEqual((runtime.locks, runtime.applied), ([], []))

    def test_action_is_available_only_with_the_direct_worklist(self):
        runtime = self.runtime()
        runtime.frappe.conf.followup_approval_direct_enabled = 0
        with self.ready(runtime), self.assertRaises(runtime.frappe.ValidationError):
            runtime.service.apply_approval_action(self.KEY, "اعتماد", self.STATE)
        self.assertEqual(runtime.applied, [])

    def test_failure_of_the_native_workflow_reaches_the_employee(self):
        runtime = self.runtime()

        def refuse(doc, action):
            raise runtime.frappe.ValidationError("يوجد عجز في رصيد المفوتر")

        runtime.frappe.model.workflow.apply_workflow = refuse
        with self.ready(runtime), self.assertRaises(runtime.frappe.ValidationError) as raised:
            runtime.service.apply_approval_action(self.KEY, "اعتماد", self.STATE)
        self.assertIn("عجز", str(raised.exception))


class DirectModeIsOptInTests(unittest.TestCase):
    def test_without_the_setting_the_direct_engine_is_never_imported(self):
        runtime = DirectServiceRuntime()
        runtime.frappe.conf.followup_approval_direct_enabled = 0
        runtime.frappe.conf.followup_approval_index_enabled = 0
        for name in ("read_counts", "read_page", "read_detail"):
            setattr(runtime.direct, name, Mock(side_effect=AssertionError("Direct mode is off")))
        with runtime.installed():
            result = runtime.service.get_approvals()
        self.assertNotIn("mode", result)


if __name__ == "__main__":
    unittest.main()
