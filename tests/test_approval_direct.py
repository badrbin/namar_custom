"""Contracts of the direct, permission-aware approval worklist.

The fake framework below really applies the filters it is given, per user, so the
tests assert which documents an employee gets rather than which calls were made.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "namar_custom" / "followups" / "approval_direct.py"
DOCTYPE = "Material Request"
SUP, SUP2, PROD, ACC, NOBODY, ADMIN = "sup@x.sa", "sup2@x.sa", "prod@x.sa", "acc@x.sa", "nobody@x.sa", "Administrator"


class Row(dict):
    def __getattr__(self, key):
        return self.get(key)

    def as_dict(self):
        return dict(self)


def targets(*items):
    return json.dumps({"version": 1, "targets": list(items)})


def state(name, *, hide=0, routing="", doc_status="0"):
    return Row(state=name, custom_followups_hide_from_approvals=hide, custom_followups_routing_targets=routing,
               doc_status=doc_status)


def transition(source, role, *, self_approval=1, condition="", action="اعتماد", target="Done"):
    return Row(state=source, allowed=role, allow_self_approval=self_approval, condition=condition, action=action, next_state=target)


def doc(name, stage, owner, modified, **extra):
    values = dict(name=name, workflow_state=stage, owner=owner, modified=modified, docstatus=0,
                  customer_name=f"عميل {name}", custom_supervisor=None, grand_total=0)
    values.update(extra)
    return Row(values)


class Runtime:
    """A tiny in-memory site: one workflow, a few employees, real filter semantics."""

    def __init__(self):
        self.roles = {
            SUP: ["Supervisors"], SUP2: ["Supervisors", "Sales"], PROD: ["Production"],
            ACC: ["Accounts"], NOBODY: [],
        }
        self.all_roles = ["Supervisors", "Sales", "Production", "Accounts", "All", "Guest", "Desk User"]
        self.workflows = [Row(name="WF", document_type=DOCTYPE)]
        self.workflow = Row(
            name="WF", workflow_state_field="workflow_state",
            states=[
                state("Draft", routing=targets({"type": "owner"})),
                state("Review"), state("Factory"), state("Accounts"),
                state("Done", hide=1),
                state("Maint", routing=targets({"type": "user", "user": SUP2})),
                state("FieldStage", routing=targets({"type": "field", "field": "custom_supervisor"})),
                state("RoleStage", routing=targets({"type": "role", "role": "Sales"})),
                state("SelfBlocked"), state("Conditional"),
            ],
            transitions=[
                transition("Draft", "Supervisors"), transition("Review", "Supervisors"),
                transition("Factory", "Production"), transition("Accounts", "Accounts"),
                transition("Done", "Supervisors"), transition("Maint", "Supervisors"),
                transition("FieldStage", "Supervisors"), transition("RoleStage", "Supervisors"),
                transition("SelfBlocked", "Supervisors", self_approval=0),
                transition("Conditional", "Supervisors", condition="doc['grand_total'] > 100"),
            ],
        )
        self.user_fields = ["custom_supervisor"]
        self.title_field = "customer_name"
        self.has_stage_entry_field = True
        self.docs = [
            doc("MR-01", "Draft", SUP, "2026-11-01 10:00:00"),
            doc("MR-02", "Draft", SUP2, "2026-11-02 10:00:00"),
            doc("MR-03", "Review", PROD, "2026-11-03 10:00:00"),
            doc("MR-04", "Review", SUP, "2026-11-04 10:00:00", customer_name="مؤسسة النور"),
            doc("MR-05", "Factory", SUP, "2026-11-05 10:00:00"),
            doc("MR-06", "Accounts", SUP, "2026-11-06 10:00:00"),
            doc("MR-07", "Done", SUP, "2026-11-07 10:00:00"),
            doc("MR-08", "Maint", PROD, "2026-11-08 10:00:00"),
            doc("MR-09", "FieldStage", PROD, "2026-11-09 10:00:00", custom_supervisor=SUP),
            doc("MR-10", "FieldStage", PROD, "2026-11-10 10:00:00", custom_supervisor=SUP2),
            doc("MR-11", "RoleStage", PROD, "2026-11-11 10:00:00"),
            doc("MR-12", "SelfBlocked", SUP, "2026-11-12 10:00:00"),
            doc("MR-13", "SelfBlocked", PROD, "2026-11-13 10:00:00"),
            doc("MR-14", "Conditional", PROD, "2026-11-14 10:00:00", grand_total=500),
            doc("MR-15", "Conditional", PROD, "2026-11-15 10:00:00", grand_total=5),
            doc("MR-16", "Review", PROD, "2026-11-16 10:00:00", docstatus=2),
        ]
        self.unreadable: set[tuple[str, str]] = set()   # (user, docname)
        self.no_doctype_access: set[str] = set()
        self.list_calls: list[dict] = []
        self.doc_reads: list[str] = []
        self.frappe = self._frappe()
        self.module = self._load()

    # --- fake framework -------------------------------------------------
    def _frappe(self):
        fake = ModuleType("frappe")
        fake.conf = Row()
        fake.session = SimpleNamespace(user=SUP)
        fake.PermissionError = type("PermissionError", (Exception,), {})
        fake.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
        fake.message_log = []
        fake.flags = Row()
        fake.get_roles = self.get_roles
        fake.get_all = self.get_all
        fake.get_cached_doc = lambda doctype, name: self.workflow
        fake.get_meta = lambda doctype: SimpleNamespace(
            fields=[SimpleNamespace(fieldname=name, fieldtype="Link", options="User") for name in self.user_fields],
            get_title_field=lambda: self.title_field,
            has_field=lambda name: name in ("customer_name", "custom_supervisor", "grand_total") or (
                name == "custom_workflow_state_entered_at" and self.has_stage_entry_field
            ),
        )
        fake.has_permission = self.has_permission
        fake.get_list = self.get_list
        fake.get_doc = self.get_doc
        fake.safe_eval = lambda code, eval_globals=None, eval_locals=None: eval(code, {"__builtins__": {}}, eval_locals)  # noqa: S307
        return fake

    def _load(self):
        utils = ModuleType("frappe.utils")
        utils.get_absolute_url = lambda doctype, name: f"/app/{doctype}/{name}"
        model = ModuleType("frappe.model")
        workflow = ModuleType("frappe.model.workflow")
        workflow.get_workflow_safe_globals = lambda: {}
        model.workflow = workflow
        self.frappe.utils, self.frappe.model = utils, model
        self._modules = {"frappe": self.frappe, "frappe.utils": utils, "frappe.model": model, "frappe.model.workflow": workflow}
        name = f"_namar_approval_direct_test_{id(self)}"
        spec = importlib.util.spec_from_file_location(name, MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {**self._modules, name: module}):
            spec.loader.exec_module(module)
        return module

    def call(self, function, *args, **kwargs):
        with patch.dict(sys.modules, self._modules):
            return getattr(self.module, function)(*args, **kwargs)

    def get_roles(self, user):
        if user == ADMIN:
            return list(self.all_roles)
        return list(self.roles.get(user, [])) + ["All", "Guest", "Desk User"]

    def get_all(self, doctype, **options):
        assert doctype == "Workflow" and options["filters"] == {"is_active": 1}
        return list(self.workflows)

    def has_permission(self, doctype, ptype="read", doc=None, user=None, **kwargs):
        if user in self.no_doctype_access:
            return False
        return doc is None or (user, doc.get("name")) not in self.unreadable

    @staticmethod
    def _matches(row, condition):
        _, field, operator, value = condition
        actual = row.get(field)
        if operator == "in":
            return actual in value
        if operator == "=":
            return actual == value
        if operator == "!=":
            return actual != value
        if operator == "like":
            return value.strip("%").casefold() in str(actual or "").casefold()
        raise AssertionError(f"Unsupported operator {operator}")

    def get_list(self, doctype, *, fields, filters, or_filters=None, order_by=None, limit_start=0, limit_page_length=None, user=None):
        assert doctype == DOCTYPE
        self.list_calls.append(dict(fields=fields, filters=filters, or_filters=or_filters, user=user,
                                    limit=limit_page_length, order_by=order_by))
        if user in self.no_doctype_access:
            raise self.frappe.PermissionError(doctype)
        rows = [
            row for row in self.docs
            if (user, row["name"]) not in self.unreadable
            and all(self._matches(row, condition) for condition in filters)
            and (not or_filters or any(self._matches(row, condition) for condition in or_filters))
        ]
        if fields == ["count(name) as count"]:
            return [Row(count=len(rows))]
        by_stage_entry = "custom_workflow_state_entered_at" in (order_by or "")
        rows.sort(
            key=lambda row: (by_stage_entry and row.get("custom_workflow_state_entered_at")) or row["modified"],
            reverse=(order_by or "").endswith("desc"),
        )
        return [Row({field: row.get(field) for field in fields}) for row in rows[limit_start : limit_start + (limit_page_length or 20)]]

    def get_doc(self, doctype, name):
        self.doc_reads.append(name)
        found = next((row for row in self.docs if row["name"] == name), None)
        if found is None:
            raise self.frappe.DoesNotExistError(name)
        return found

    # --- helpers --------------------------------------------------------
    def names(self, user, **options):
        page = self.call("read_page", user, **options)
        return [item["reference_name"] for item in page["items"]]

    def count(self, user):
        return self.call("read_counts", user)["open"]


class StageAudienceTests(unittest.TestCase):
    def setUp(self):
        self.site = Runtime()

    def test_role_stage_reaches_every_holder_of_a_transition_role(self):
        self.assertEqual(self.site.names(PROD), ["MR-05"])
        self.assertEqual(self.site.names(ACC), ["MR-06"])
        self.assertEqual(self.site.count(PROD), 1)

    def test_hidden_stage_is_absent_from_list_and_counter(self):
        self.assertNotIn("MR-07", self.site.names(SUP))
        self.assertNotIn("MR-07", self.site.names(ADMIN))

    def test_creator_recipient_shows_a_draft_only_to_its_owner(self):
        self.assertIn("MR-01", self.site.names(SUP))
        self.assertNotIn("MR-02", self.site.names(SUP))
        self.assertIn("MR-02", self.site.names(SUP2))

    def test_named_employee_recipient_excludes_other_role_holders(self):
        self.assertIn("MR-08", self.site.names(SUP2))
        self.assertNotIn("MR-08", self.site.names(SUP))

    def test_field_recipient_follows_the_document_field(self):
        self.assertIn("MR-09", self.site.names(SUP))
        self.assertNotIn("MR-10", self.site.names(SUP))
        self.assertIn("MR-10", self.site.names(SUP2))

    def test_role_recipient_needs_membership_and_administrator_is_not_implicit(self):
        self.assertIn("MR-11", self.site.names(SUP2))
        self.assertNotIn("MR-11", self.site.names(SUP))
        self.assertNotIn("MR-11", self.site.names(ADMIN))

    def test_invalid_recipient_field_hides_the_stage_for_everyone(self):
        self.site.user_fields = []
        for user in (SUP, SUP2, ADMIN):
            names = self.site.names(user)
            self.assertNotIn("MR-09", names)
            self.assertNotIn("MR-10", names)

    def test_unreadable_recipient_setting_never_widens_to_the_roles(self):
        self.site.workflow.states[5]["custom_followups_routing_targets"] = "{broken"
        self.assertNotIn("MR-08", self.site.names(SUP))
        self.assertNotIn("MR-08", self.site.names(SUP2))

    def test_self_approval_rule_removes_own_documents_except_for_administrator(self):
        names = self.site.names(SUP)
        self.assertNotIn("MR-12", names)
        self.assertIn("MR-13", names)
        self.assertIn("MR-12", self.site.names(ADMIN))

    def test_conditional_stage_checks_the_condition_on_the_visible_page_only(self):
        names = self.site.names(SUP)
        self.assertIn("MR-14", names)
        self.assertNotIn("MR-15", names)
        self.assertEqual(sorted(self.site.doc_reads), ["MR-14", "MR-15"])

    def test_cancelled_documents_are_never_pending(self):
        self.assertNotIn("MR-16", self.site.names(SUP))
        self.assertNotIn("MR-16", self.site.names(ADMIN))

    def test_stage_listed_twice_or_two_active_workflows_are_left_out(self):
        self.site.workflow.states.append(state("Review"))
        self.assertNotIn("MR-04", self.site.names(SUP))
        self.site.workflows.append(Row(name="WF-2", document_type=DOCTYPE))
        self.assertEqual(self.site.names(SUP), [])
        self.assertEqual(self.site.count(SUP), 0)

    def test_employee_without_a_transition_role_gets_a_real_zero(self):
        self.assertEqual(self.site.names(NOBODY), [])
        result = self.site.call("read_counts", NOBODY)
        self.assertEqual((result["open"], result["state"], result["mode"]), (0, "ready", "direct"))
        self.assertEqual(self.site.list_calls, [])


class PermissionTests(unittest.TestCase):
    def setUp(self):
        self.site = Runtime()

    def test_every_query_is_issued_for_the_employee_so_native_permissions_apply(self):
        self.site.names(SUP)
        self.site.count(SUP)
        self.assertTrue(self.site.list_calls)
        self.assertEqual({call["user"] for call in self.site.list_calls}, {SUP})

    def test_documents_the_employee_cannot_read_are_absent_and_not_counted(self):
        before = self.site.count(SUP)
        self.site.unreadable.add((SUP, "MR-04"))
        self.assertNotIn("MR-04", self.site.names(SUP))
        self.assertEqual(self.site.count(SUP), before - 1)
        self.assertIn("MR-04", self.site.names(SUP2))

    def test_no_access_to_the_doctype_is_zero_without_a_query_or_an_error(self):
        self.site.no_doctype_access.add(SUP)
        self.assertEqual(self.site.names(SUP), [])
        self.assertEqual(self.site.count(SUP), 0)
        self.assertEqual(self.site.list_calls, [])

    def test_ordinary_stages_never_load_a_business_document(self):
        self.site.names(PROD)
        self.site.count(PROD)
        self.assertEqual(self.site.doc_reads, [])


class PagingAndSearchTests(unittest.TestCase):
    def setUp(self):
        self.site = Runtime()

    def test_recent_first_pages_are_stable_and_do_not_overlap(self):
        pages, start = [], 0
        while start is not None:
            page = self.site.call("read_page", SUP, page_length=3, start=start, order="recent")
            pages.append(page)
            start = page["next_start"]
        names = [[item["reference_name"] for item in page["items"]] for page in pages]
        # MR-15 sits in the first window but fails its stage condition, so that
        # page is one row short; the next page still starts after the window.
        self.assertEqual(names, [["MR-14", "MR-13"], ["MR-09", "MR-04", "MR-03"], ["MR-01"]])
        self.assertEqual([page["has_more"] for page in pages], [True, True, False])
        self.assertEqual([page["next_start"] for page in pages], [3, 6, None])
        self.assertEqual(sum(names, []), self.site.names(SUP, page_length=50, order="recent"))

    def test_oldest_first_is_available_for_the_same_worklist(self):
        self.assertEqual(self.site.names(SUP, order="oldest")[:3], ["MR-01", "MR-03", "MR-04"])

    def test_worklist_starts_with_the_document_longest_in_its_stage(self):
        # MR-13 was changed last but entered its stage first; MR-04 never recorded
        # an entry time, so its last change stands in.
        entered = {"MR-13": "2026-10-01 08:00:00", "MR-09": "2026-10-20 08:00:00",
                   "MR-01": "2026-11-20 08:00:00", "MR-03": "2026-11-02 08:00:00"}
        for row in self.site.docs:
            row["custom_workflow_state_entered_at"] = entered.get(row["name"])

        self.assertEqual(self.site.names(SUP), ["MR-13", "MR-09", "MR-03", "MR-04", "MR-14", "MR-01"])
        self.assertEqual(self.site.names(SUP, order="unknown"), self.site.names(SUP))
        orders = {call["order_by"] for call in self.site.list_calls if call["fields"] != ["count(name) as count"]}
        self.assertEqual(orders, {"ifnull(custom_workflow_state_entered_at, modified) asc"})

    def test_waiting_pages_do_not_overlap(self):
        for index, row in enumerate(reversed(self.site.docs)):
            row["custom_workflow_state_entered_at"] = f"2026-10-{index + 1:02d} 08:00:00"
        first = self.site.call("read_page", SUP, page_length=2)
        second = self.site.call("read_page", SUP, page_length=2, start=first["next_start"])
        names = [item["reference_name"] for page in (first, second) for item in page["items"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(names, self.site.names(SUP, page_length=50)[: len(names)])

    def test_item_says_since_when_the_document_waits(self):
        self.site.docs[4]["custom_workflow_state_entered_at"] = "2026-10-30 09:00:00"
        item = self.site.call("read_page", PROD)["items"][0]
        self.assertEqual(item["waiting_since"], "2026-10-30 09:00:00")
        self.assertEqual(item["last_activity"], "2026-11-05 10:00:00")
        detail = self.site.call("read_detail", PROD, f"{DOCTYPE}::MR-05")
        self.assertEqual(detail["item"]["waiting_since"], "2026-10-30 09:00:00")

    def test_doctype_without_a_stage_entry_time_orders_by_last_change(self):
        self.site.has_stage_entry_field = False
        self.assertEqual(self.site.names(SUP)[:3], ["MR-01", "MR-03", "MR-04"])
        calls = [call for call in self.site.list_calls if call["fields"] != ["count(name) as count"]]
        self.assertEqual({call["order_by"] for call in calls}, {"modified asc"})
        self.assertTrue(all("custom_workflow_state_entered_at" not in call["fields"] for call in calls))
        self.assertIsNone(self.site.call("read_page", PROD)["items"][0]["waiting_since"])

    def test_page_carries_the_total_from_the_same_stage_plan(self):
        page = self.site.call("read_page", SUP, page_length=2)
        self.assertEqual(page["open"], self.site.count(SUP))
        self.assertEqual((page["state"], page["mode"]), ("ready", "direct"))

    def test_search_by_document_state_and_customer(self):
        self.assertEqual(self.site.names(SUP, search="MR-04", search_field="document"), ["MR-04"])
        self.assertEqual(self.site.names(SUP, search="review", search_field="state"), ["MR-03", "MR-04"])
        self.assertEqual(self.site.names(SUP, search="النور"), ["MR-04"])
        self.assertEqual(self.site.names(SUP, search="النور", search_field="document"), [])

    def test_search_in_all_fields_unions_matches_without_duplicates(self):
        self.site.docs[3]["customer_name"] = "Review trading"
        names = self.site.names(SUP, search="review")
        self.assertEqual(names, ["MR-03", "MR-04"])

    def test_search_by_doctype_keeps_or_drops_the_whole_worklist(self):
        everything = self.site.names(SUP)
        self.assertEqual(self.site.names(SUP, search="material", search_field="doctype"), everything)
        self.assertEqual(self.site.names(SUP, search="invoice", search_field="doctype"), [])

    def test_item_shape_matches_the_page_contract(self):
        item = self.site.call("read_page", PROD)["items"][0]
        self.assertEqual(item["name"], "Material Request::MR-05")
        self.assertEqual((item["reference_doctype"], item["reference_name"]), (DOCTYPE, "MR-05"))
        self.assertEqual((item["workflow_state"], item["status"]), ("Factory", "Open"))
        self.assertEqual(item["reference_title"], "عميل MR-05")
        self.assertEqual(item["last_activity"], "2026-11-05 10:00:00")
        self.assertEqual(item["routing"]["mode"], "Role")
        draft = next(i for i in self.site.call("read_page", SUP)["items"] if i["reference_name"] == "MR-01")
        self.assertEqual(draft["routing"]["mode"], "Targets")


class DetailTests(unittest.TestCase):
    def setUp(self):
        self.site = Runtime()

    def detail(self, user, name):
        return self.site.call("read_detail", user, f"{DOCTYPE}::{name}")

    def refused(self, user, name):
        with self.assertRaises((self.site.frappe.PermissionError, self.site.frappe.DoesNotExistError)):
            self.detail(user, name)

    def test_detail_lists_the_actions_open_to_the_employee(self):
        detail = self.detail(SUP, "MR-04")
        self.assertEqual(detail["item"]["name"], "Material Request::MR-04")
        self.assertEqual(detail["available_actions"], [
            {"action": "اعتماد", "next_state": "Done", "allowed": "Supervisors", "cancels": False},
        ])
        self.assertEqual(detail["permitted_roles"], ["Supervisors"])
        self.assertEqual(detail["document"]["name"], "MR-04")

    def test_an_action_that_cancels_the_document_is_marked(self):
        self.site.workflow["states"].append(state("Cancelled", hide=1, doc_status="2"))
        self.site.workflow["transitions"].append(
            transition("Review", "Supervisors", action="Cancel", target="Cancelled")
        )
        actions = self.detail(SUP, "MR-04")["available_actions"]
        self.assertEqual(
            [(entry["action"], entry["next_state"], entry["cancels"]) for entry in actions],
            [("اعتماد", "Done", False), ("Cancel", "Cancelled", True)],
        )

    def test_detail_is_refused_when_the_document_is_no_longer_the_employees(self):
        self.refused(SUP, "MR-07")      # hidden stage
        self.refused(SUP, "MR-02")      # another employee's draft
        self.refused(SUP, "MR-12")      # own document without self approval
        self.refused(SUP, "MR-15")      # condition not met
        self.refused(SUP, "MR-16")      # cancelled
        self.refused(PROD, "MR-04")     # no transition role in that stage
        self.refused(SUP, "MR-99")      # missing
        self.site.unreadable.add((SUP, "MR-04"))
        self.refused(SUP, "MR-04")      # read permission withdrawn

    def test_only_a_document_key_is_accepted(self):
        for key in ("", "MR-04", "::MR-04", "Material Request::", "Sales Order::SO-1"):
            with self.assertRaises(self.site.frappe.PermissionError):
                self.site.call("read_detail", SUP, key)


if __name__ == "__main__":
    unittest.main()
