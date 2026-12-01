"""The TEST-only acceptance aid: guarded, read-only, and able to spot a divergence."""
from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from test_approval_direct import ACC, DOCTYPE, PROD, SUP, SUP2, Row, Runtime


CHECK_PATH = Path(__file__).resolve().parents[1] / "namar_test" / "followups" / "approval_direct_check.py"


class CheckRuntime(Runtime):
    def __init__(self):
        super().__init__()
        self.frappe.ValidationError = type("ValidationError", (Exception,), {})
        self.frappe.only_for = Mock()
        self.frappe.whitelist = lambda *args, **kwargs: (lambda function: function)
        self.frappe.db = Mock()
        self.frappe.db.get_value = lambda doctype, filters, field: filters["name"] if filters["name"] in self.roles else None

        def throw(message, exception=Exception):
            raise exception(message)

        self.frappe.throw = throw
        # One open native action per document, as Frappe creates them.
        self.actions = [
            Row(name=f"WA-{row['name']}", reference_doctype=DOCTYPE, reference_name=row["name"], workflow_state=row["workflow_state"])
            for row in self.docs
        ]
        self.recipients = {}
        policy = ModuleType("namar_test.followups.approval_index_policy")
        policy.ApprovalIndexPolicyEvaluator = type("ApprovalIndexPolicyEvaluator", (), {"__init__": lambda self, frappe: None})
        name = f"_namar_approval_direct_check_test_{id(self)}"
        spec = importlib.util.spec_from_file_location(name, CHECK_PATH)
        self.check = importlib.util.module_from_spec(spec)
        package = importlib.import_module("namar_test.followups")
        self._check_modules = {
            **self._modules,
            "namar_test.followups.approval_direct": self.module,
            "namar_test.followups.approval_index_policy": policy,
            name: self.check,
        }
        with patch.dict(sys.modules, self._check_modules), patch.object(package, "approval_direct", self.module, create=True):
            spec.loader.exec_module(self.check)

    def get_all(self, doctype, **options):
        if doctype == "Workflow":
            return list(self.workflows)
        assert doctype == "Workflow Action"
        filters = options["filters"]
        rows = [
            row for row in self.actions
            if row.reference_doctype == filters["reference_doctype"] and row.workflow_state == filters["workflow_state"]
        ]
        return rows[: options["limit_page_length"]]

    def evaluator(self):
        def evaluate_action(name):
            document = name.removeprefix("WA-")
            if document in self.recipients:
                return {"state": "ready", "recipients": tuple(self.recipients[document])}
            return {"state": "excluded", "reason": "no_eligible_recipients", "recipients": ()}

        return Mock(evaluate_action=Mock(side_effect=evaluate_action))

    def run(self, function, *args, **kwargs):
        with patch.dict(sys.modules, self._check_modules):
            return getattr(self.check, function)(*args, **kwargs)


class AcceptanceAidTests(unittest.TestCase):
    def setUp(self):
        self.site = CheckRuntime()
        # What the direct worklist gives each employee in the fake site.
        self.site.recipients = {
            "MR-01": [SUP], "MR-02": [SUP2], "MR-03": [SUP, SUP2], "MR-04": [SUP, SUP2], "MR-05": [PROD],
            "MR-06": [ACC], "MR-08": [SUP2], "MR-09": [SUP], "MR-10": [SUP2], "MR-11": [SUP2],
            "MR-12": [SUP2], "MR-13": [SUP, SUP2], "MR-14": [SUP, SUP2],
        }

    def user(self, report, name):
        return next(row for row in report["users"] if row["user"] == name)

    def test_agreement_reports_no_difference_for_any_employee(self):
        report = self.site.run("compare", [SUP, SUP2, PROD, ACC], 5, self.site.evaluator())
        self.assertGreaterEqual(report["sampled_documents"], 12)
        for name in (SUP, SUP2, PROD, ACC):
            row = self.user(report, name)
            self.assertEqual((row["only_in_direct"], row["only_in_policy"]), ([], []), name)
            # The counter is an upper bound: MR-15 is counted but fails its stage condition.
            self.assertEqual(row["open"], row["worklist_documents"] + (1 if name in (SUP, SUP2) else 0))
            self.assertTrue(row["complete"])
        self.assertEqual(self.user(report, PROD)["open"], 1)

    def test_a_divergence_is_reported_in_both_directions(self):
        self.site.recipients["MR-05"] = [PROD, SUP]      # policy would also address the supervisor
        self.site.recipients.pop("MR-04")                # policy would address nobody
        row = self.user(self.site.run("compare", [SUP], 5, self.site.evaluator()), SUP)
        self.assertEqual(row["only_in_policy"], [{"doctype": DOCTYPE, "name": "MR-05"}])
        self.assertEqual(row["only_in_direct"], [{"doctype": DOCTYPE, "name": "MR-04", "policy": "no_eligible_recipients"}])

    def test_leftover_action_of_an_earlier_stage_is_not_a_difference(self):
        # MR-04 moved on to Review; an open action still names its old stage.
        self.site.actions.append(Row(name="WA-OLD-MR-04", reference_doctype=DOCTYPE, reference_name="MR-04", workflow_state="Draft"))
        self.site.actions = [row for row in self.site.actions if row.name != "WA-MR-04"]
        evaluator = self.site.evaluator()
        original = evaluator.evaluate_action.side_effect
        evaluator.evaluate_action.side_effect = lambda name: (
            {"state": "excluded", "reason": "stale_workflow_action", "recipients": ()} if name == "WA-OLD-MR-04" else original(name)
        )
        report = self.site.run("compare", [SUP], 5, evaluator)
        self.assertEqual(report["outdated_actions_skipped"], 1)
        self.assertEqual(self.user(report, SUP)["only_in_direct"], [])

    def test_hidden_stages_are_not_sampled_and_the_reference_runs_once_per_action(self):
        evaluator = self.site.evaluator()
        self.site.run("compare", [SUP, PROD], 5, evaluator)
        names = [call.args[0] for call in evaluator.evaluate_action.call_args_list]
        self.assertNotIn("WA-MR-07", names)
        self.assertEqual(len(names), len(set(names)))

    def test_endpoint_is_inert_without_the_site_setting_and_limited_to_system_managers(self):
        with self.assertRaises(self.site.frappe.PermissionError):
            self.site.run("compare_with_policy", SUP)
        self.site.frappe.only_for.assert_not_called()
        self.site.frappe.conf["followup_approval_direct_check_enabled"] = 1
        self.site.frappe.only_for.side_effect = self.site.frappe.PermissionError("role")
        with self.assertRaises(self.site.frappe.PermissionError):
            self.site.run("compare_with_policy", SUP)
        self.site.frappe.only_for.assert_called_once_with("System Manager")

    def test_endpoint_validates_the_named_employees(self):
        self.site.frappe.conf["followup_approval_direct_check_enabled"] = 1
        for users in ("", "ghost@x.sa", ",".join(f"u{index}@x.sa" for index in range(13))):
            with self.assertRaises(self.site.frappe.ValidationError):
                self.site.run("compare_with_policy", users)
        with patch.object(self.site.check, "compare", return_value={"ok": True}) as compare:
            self.site.run("compare_with_policy", f" {SUP} , {PROD}, {SUP}", "7")
            compare.assert_called_once_with([SUP, PROD], 7)
            self.site.run("compare_with_policy", f'["{ACC}"]', "x")
            compare.assert_called_with([ACC], 5)


if __name__ == "__main__":
    unittest.main()
