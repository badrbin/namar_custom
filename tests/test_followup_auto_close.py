from __future__ import annotations

from datetime import datetime
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "namar_custom" / "followups" / "auto_close.py"
HOOKS_PATH = ROOT / "namar_custom" / "hooks.py"
PATCHES_PATH = ROOT / "namar_custom" / "patches.txt"
PATCH_ROOT = ROOT / "namar_custom" / "patches" / "v0_0_10"
FINISHED = ("مكتمل", "Cancelled", "مكتمل مع التقييم")


class Row(dict):
    __getattr__ = dict.get


class Document(Row):
    def __init__(self, values, before=None):
        super().__init__(values)
        self.__dict__["_before"] = before
        self.__dict__["comments"] = []

    def get_doc_before_save(self):
        return self.__dict__["_before"]

    def add_comment(self, comment_type, text):
        self.__dict__["comments"].append((comment_type, text))


class Site:
    """Enough of a site to finish documents and close their follow-ups."""

    def __init__(self):
        self.frappe = frappe = ModuleType("frappe")
        self.todos: list[Row] = []
        self.documents: dict[tuple[str, str], Row] = {}
        self.history: dict[tuple[str, str], list[Row]] = {}
        self.state_rows = [
            Row(name=f"STATE-{index}", parent="طلب مواد", parenttype="Workflow", state=state,
                custom_followups_hide_from_approvals=1, custom_followups_close_on_entry=1)
            for index, state in enumerate(FINISHED)
        ] + [Row(name="STATE-OPEN", parent="طلب مواد", parenttype="Workflow", state="جاري التصنيع")]
        self.closed: list[tuple] = []
        self.closed_quietly: list[tuple] = []
        self.logged: list[str] = []
        self.loaded_comments: list[tuple] = []
        self.defaults: dict[str, str] = {}
        self.savepoints: list[tuple[str, str]] = []
        self.fail_on: str | None = None
        self.set_values: list[tuple] = []
        self.cleared: list[tuple] = []

        frappe.conf = {}
        self.languages = ["ar", "en"]
        frappe._ = lambda text, lang=None: {("Cancelled", "ar"): "ملغي"}.get((text, lang), text)
        frappe.generate_hash = lambda length=10: "hash"
        frappe.log_error = lambda title=None, **kwargs: self.logged.append(title)
        frappe.only_for = lambda role: None
        frappe.parse_json = lambda value: {"stored": value}
        frappe.as_json = lambda value: f"json:{value['closed']}"
        frappe.clear_document_cache = lambda doctype, name: self.cleared.append((doctype, name))
        frappe.utils = SimpleNamespace(
            get_datetime=lambda value: value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        )
        frappe.db = SimpleNamespace(
            savepoint=lambda name: self.savepoints.append(("savepoint", name)),
            rollback=lambda save_point=None: self.savepoints.append(("rollback", save_point)),
            release_savepoint=lambda name: self.savepoints.append(("release", name)),
            set_value=lambda *args, **kwargs: self.set_values.append(args),
            get_default=lambda key: "en" if key == "lang" else self.defaults.get(key),
            set_default=lambda key, value: self.defaults.__setitem__(key, value),
        )
        frappe.get_meta = lambda doctype: SimpleNamespace(
            issingle=0, istable=0, is_virtual=0,
            has_field=lambda field: doctype == "Material Request" and field in (
                "workflow_state", "custom_workflow_state_entered_at"
            ),
            get_field=lambda field: field if (doctype, field) == ("Expense Claim", "assigned_to") else None,
        )
        frappe.get_cached_doc = lambda doctype, name: Row(
            workflow_state_field="workflow_state", states=self.state_rows
        )
        frappe.get_doc = lambda doctype, name: (
            self.todo_document(name) if doctype == "ToDo" else self.document(doctype, name)
        )
        frappe.get_all = self.get_all

        self.workflow = ModuleType("frappe.model.workflow")
        self.workflow.get_workflow_name = lambda doctype: "طلب مواد" if doctype == "Material Request" else None
        self.assign_to = SimpleNamespace(set_status=self.set_status)
        self.desk_form = ModuleType("frappe.desk.form")
        self.desk_form.assign_to = self.assign_to
        self.settings = ModuleType("namar_custom.followups.approval_routing_settings")
        self.settings.HIDE_FIELD = "custom_followups_hide_from_approvals"
        self.settings.STATE_DOCTYPE = "Workflow Document State"
        self.created_fields: list = []
        self.settings._create_missing_custom_fields = self.created_fields.append

    def modules(self):
        return {
            "frappe": self.frappe,
            "frappe.model": ModuleType("frappe.model"),
            "frappe.model.workflow": self.workflow,
            "frappe.desk": ModuleType("frappe.desk"),
            "frappe.desk.form": self.desk_form,
            "namar_custom.followups.approval_routing_settings": self.settings,
        }

    def document(self, doctype, name, **values):
        key = (doctype, name)
        if key not in self.documents:
            self.documents[key] = Document({"doctype": doctype, "name": name, "docstatus": 0, **values})
        return self.documents[key]

    def todo(self, name, reference_name, created, user="employee@example.com", status="Open",
             reference_type="Material Request"):
        self.todos.append(Row(name=name, allocated_to=user, creation=datetime.fromisoformat(created),
                              status=status, reference_type=reference_type, reference_name=reference_name))

    def todo_document(self, name):
        """A ToDo as the quiet closure saves it: no assignment function, no notification."""

        row = next(todo for todo in self.todos if todo.name == name)
        site = self

        class Todo(SimpleNamespace):
            def save(self, ignore_permissions=False):
                if site.fail_on == name:
                    raise RuntimeError("cannot save")
                row["status"] = self.status
                site.closed_quietly.append((name, self.status, ignore_permissions))

        return Todo(name=name, status=row.status)

    def set_status(self, doctype, name, **kwargs):
        if self.fail_on == kwargs["todo"]:
            raise RuntimeError("cannot save")
        self.closed.append((doctype, name, kwargs))
        next(todo for todo in self.todos if todo.name == kwargs["todo"])["status"] = kwargs["status"]

    def get_all(self, doctype, filters=None, fields=None, **kwargs):
        filters = filters or {}
        if doctype == "ToDo":
            return [
                Row(todo) for todo in self.todos
                if todo.status == "Open"
                and filters.get("reference_type") in (None, ["is", "set"], todo.reference_type)
                and filters.get("reference_name") in (None, ["is", "set"], todo.reference_name)
            ]
        if doctype == "User":
            return [Row(language=language) for language in self.languages]
        if doctype == "Comment":
            key = (filters["reference_doctype"], filters["reference_name"])
            self.loaded_comments.append(key)
            return sorted(self.history.get(key, []), key=lambda row: row.creation, reverse=True)
        if doctype == "Workflow Document State":
            return [
                Row(row) for row in self.state_rows
                if all(row.get(key, 0) == value for key, value in filters.items())
            ]
        wanted = set(filters["name"][1])
        return [Row(row) for (kind, name), row in self.documents.items() if kind == doctype and name in wanted]


def load(site: Site, path: Path = MODULE_PATH, extra=None):
    name = f"_namar_auto_close_test_{path.stem}_{id(site)}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**site.modules(), **(extra or {}), name: module}):
        spec.loader.exec_module(module)
    return module


class AutoCloseTestCase(unittest.TestCase):
    def setUp(self):
        self.site = Site()
        self.module = load(self.site)
        patcher = patch.dict(sys.modules, self.site.modules())
        patcher.start()
        self.addCleanup(patcher.stop)

    def finished_request(self, name="MREQ-1", state="مكتمل", before_state="جاري التصنيع", **values):
        before = Row(workflow_state=before_state) if before_state is not ... else None
        document = Document({"doctype": "Material Request", "name": name, "workflow_state": state, **values}, before)
        self.site.documents[("Material Request", name)] = document
        return document

    def test_entering_a_finished_stage_closes_every_open_followup_of_the_document(self):
        self.site.todo("TODO-1", "MREQ-1", "2026-11-01 10:00:00")
        self.site.todo("TODO-2", "MREQ-1", "2026-11-02 10:00:00", user="other@example.com")
        self.site.todo("TODO-CLOSED", "MREQ-1", "2026-11-02 10:00:00", status="Closed")
        self.site.todo("TODO-ELSEWHERE", "MREQ-2", "2026-11-02 10:00:00")
        document = self.finished_request()

        self.module.close_on_completion(document)

        self.assertEqual(
            self.site.closed,
            [
                ("Material Request", "MREQ-1", {"todo": "TODO-1", "assign_to": "employee@example.com",
                                                "status": "Closed", "ignore_permissions": True}),
                ("Material Request", "MREQ-1", {"todo": "TODO-2", "assign_to": "other@example.com",
                                                "status": "Closed", "ignore_permissions": True}),
            ],
        )
        self.assertEqual(document.comments, [("Info", self.module.COMPLETED_NOTE)])
        self.assertEqual([step[0] for step in self.site.savepoints], ["savepoint", "release"])

    def test_followups_stay_when_the_document_was_not_just_finished(self):
        cases = {
            "still in progress": self.finished_request(state="جاري التصنيع"),
            "already finished before": self.finished_request(before_state="مكتمل"),
            "moved between finished stages": self.finished_request(state="مكتمل مع التقييم", before_state="مكتمل"),
            "no state before the change": self.finished_request(before_state=...),
        }
        self.site.todo("TODO-1", "MREQ-1", "2026-11-01 10:00:00")
        for label, document in cases.items():
            self.module.close_on_completion(document)
            with self.subTest(label=label):
                self.assertEqual(self.site.closed, [])
                self.assertEqual(document.comments, [])

    def test_doctype_without_workflow_and_switch_do_nothing(self):
        self.site.todo("TODO-1", "SO-1", "2026-11-01 10:00:00", reference_type="Sales Order")
        self.module.close_on_completion(
            Document({"doctype": "Sales Order", "name": "SO-1", "workflow_state": "مكتمل"}, Row())
        )
        self.site.frappe.conf[self.module.DISABLE_CONFIG_KEY] = 1
        self.site.todo("TODO-2", "MREQ-1", "2026-11-01 10:00:00")
        self.module.close_on_completion(self.finished_request())
        self.module.close_on_cancel(self.finished_request())
        self.assertEqual(self.site.closed, [])

    def test_stage_without_the_setting_keeps_followups(self):
        self.site.state_rows[0]["custom_followups_close_on_entry"] = 0
        self.site.todo("TODO-1", "MREQ-1", "2026-11-01 10:00:00")
        self.module.close_on_completion(self.finished_request(state="مكتمل"))
        self.assertEqual(self.site.closed, [])

    def test_document_without_followups_gets_no_note(self):
        document = self.finished_request()
        self.module.close_on_completion(document)
        self.assertEqual((self.site.closed, document.comments, self.site.savepoints), ([], [], []))

    def test_failure_is_rolled_back_logged_and_never_reaches_the_business_save(self):
        self.site.todo("TODO-1", "MREQ-1", "2026-11-01 10:00:00")
        self.site.todo("TODO-2", "MREQ-1", "2026-11-02 10:00:00")
        self.site.fail_on = "TODO-2"
        document = self.finished_request()

        self.module.close_on_completion(document)

        self.assertEqual([step[0] for step in self.site.savepoints], ["savepoint", "rollback"])
        self.assertEqual(document.comments, [])
        self.assertEqual(len(self.site.logged), 1)
        self.assertIn("MREQ-1", self.site.logged[0])

    def test_cancelling_any_document_closes_its_followups(self):
        self.site.todo("TODO-1", "EXP-1", "2026-11-01 10:00:00", reference_type="Expense Claim")
        document = Document({"doctype": "Expense Claim", "name": "EXP-1", "docstatus": 2})

        self.module.close_on_cancel(document)

        self.assertEqual(self.site.closed[0][:2], ("Expense Claim", "EXP-1"))
        self.assertEqual(document.comments, [("Info", self.module.CANCELLED_NOTE)])

    def test_a_cancellation_that_reaches_the_change_handler_first_is_still_called_one(self):
        # ERPNext writes the status in before_cancel, which fires on_change before on_cancel.
        self.site.todo("TODO-1", "MREQ-1", "2026-11-01 10:00:00")
        document = self.finished_request(state="Cancelled", before_state="المصنع", docstatus=2)

        self.module.close_on_completion(document)
        self.module.close_on_cancel(document)

        self.assertEqual(len(self.site.closed), 1)
        self.assertEqual(document.comments, [("Info", self.module.CANCELLED_NOTE)])

    def backlog_site(self):
        site = self.site
        # MREQ-1: finished on 20 Nov, re-rated on 25 Nov. One follow-up before, one after.
        site.document("Material Request", "MREQ-1", workflow_state="مكتمل مع التقييم",
                      custom_workflow_state_entered_at=datetime(2026, 11, 25, 9, 0))
        site.history[("Material Request", "MREQ-1")] = [
            Row(content="جاري التصنيع", creation=datetime(2026, 11, 10, 9, 0)),
            Row(content="مكتمل", creation=datetime(2026, 11, 20, 9, 0)),
            Row(content="<p>مكتمل مع التقييم</p>", creation=datetime(2026, 11, 25, 9, 0)),
        ]
        site.todo("BEFORE", "MREQ-1", "2026-11-15 10:00:00", user="emad@example.com")
        site.todo("BETWEEN", "MREQ-1", "2026-11-22 10:00:00")
        site.todo("AFTER", "MREQ-1", "2026-11-28 10:00:00")
        # MREQ-2: still in progress.
        site.document("Material Request", "MREQ-2", workflow_state="جاري التصنيع")
        site.todo("WORKING", "MREQ-2", "2026-11-15 10:00:00")
        # MREQ-3: finished, no workflow history: the stage entry time decides.
        site.document("Material Request", "MREQ-3", workflow_state="مكتمل",
                      custom_workflow_state_entered_at=datetime(2026, 11, 18, 9, 0))
        site.todo("BEFORE-ENTRY", "MREQ-3", "2026-11-17 10:00:00", user="emad@example.com")
        # MREQ-4: finished, nothing says when.
        site.document("Material Request", "MREQ-4", workflow_state="مكتمل")
        site.todo("UNKNOWN", "MREQ-4", "2026-11-17 10:00:00")
        # A cancelled expense claim: its last change is the cancellation.
        site.document("Expense Claim", "EXP-1", docstatus=2, modified=datetime(2026, 11, 21, 9, 0))
        site.todo("CANCELLED", "EXP-1", "2026-11-19 10:00:00", reference_type="Expense Claim")
        site.document("Expense Claim", "EXP-2", docstatus=1, modified=datetime(2026, 11, 21, 9, 0))
        site.todo("SUBMITTED", "EXP-2", "2026-11-19 10:00:00", reference_type="Expense Claim")

    def test_backlog_counts_only_followups_made_before_the_document_was_finished(self):
        self.backlog_site()

        report = self.module.close_backlog(dry_run=True)

        self.assertEqual(report["open_followups"], 8)
        self.assertEqual(report["on_finished_documents"], 6)
        self.assertEqual(report["closed"], 3)
        self.assertEqual(report["kept_created_after"], 2)
        self.assertEqual(report["kept_unknown_time"], 1)
        self.assertEqual(report["by_user"], {"emad@example.com": 2, "employee@example.com": 1})
        self.assertEqual(report["errors"], 0)
        self.assertEqual(self.site.closed, [], "a preview closes nothing")
        self.assertNotIn(("Material Request", "MREQ-2"), self.site.loaded_comments)

    def test_backlog_run_closes_exactly_what_the_preview_counted(self):
        self.backlog_site()

        report = self.module.close_backlog(dry_run=False)

        # Closed without the assignment function: nobody is told that an assignment
        # was "removed" on the day the backlog is cleared.
        self.assertEqual(self.site.closed, [])
        self.assertEqual(
            sorted(self.site.closed_quietly),
            [("BEFORE", "Closed", True), ("BEFORE-ENTRY", "Closed", True), ("CANCELLED", "Closed", True)],
        )
        # The document's own "assigned to" field is cleared as the framework does.
        self.assertIn(("Expense Claim", "EXP-1", "assigned_to", None), self.site.set_values)
        self.assertNotIn(("Material Request", "MREQ-1", "assigned_to", None), self.site.set_values)
        self.assertEqual(report["closed"], 3)
        self.assertEqual(
            self.site.documents[("Expense Claim", "EXP-1")].comments, [("Info", self.module.CANCELLED_NOTE)]
        )
        self.assertEqual(
            self.site.documents[("Material Request", "MREQ-1")].comments, [("Info", self.module.COMPLETED_NOTE)]
        )
        again = self.module.close_backlog(dry_run=False)
        self.assertEqual(again["closed"], 0, "a second run finds nothing left")

    def test_backlog_reads_the_history_in_the_language_it_was_written_in(self):
        site = self.site
        # Cancelled by an employee whose interface is Arabic: the history says «ملغي».
        site.document("Material Request", "MREQ-9", workflow_state="Cancelled", docstatus=2,
                      custom_workflow_state_entered_at=datetime(2026, 10, 1, 9, 0))
        site.history[("Material Request", "MREQ-9")] = [
            Row(content="المصنع", creation=datetime(2026, 10, 1, 9, 0)),
            Row(content="ملغي", creation=datetime(2026, 11, 20, 9, 0)),
        ]
        site.todo("WHILE-IN-FACTORY", "MREQ-9", "2026-11-10 10:00:00")
        site.todo("AFTER-CANCEL", "MREQ-9", "2026-11-25 10:00:00")

        report = self.module.close_backlog(dry_run=False)

        self.assertEqual([entry[0] for entry in site.closed_quietly], ["WHILE-IN-FACTORY"])
        self.assertEqual(report["kept_created_after"], 1)
        # Its stage is a finished one, yet the note says what happened: it was cancelled.
        self.assertEqual(
            site.documents[("Material Request", "MREQ-9")].comments, [("Info", self.module.CANCELLED_NOTE)]
        )

        # Without the translation the entry is not recognised and the stage entry
        # time stands in: nothing is closed that should stay.
        site.languages = []
        site.frappe._ = lambda text, lang=None: text
        site.todo("LATER-CASE", "MREQ-9", "2026-11-12 10:00:00", user="other@example.com")
        again = self.module.close_backlog(dry_run=False)
        self.assertEqual(again["closed"], 0)

    def test_backlog_continues_past_a_document_that_fails(self):
        self.backlog_site()
        self.site.fail_on = "BEFORE"

        report = self.module.close_backlog(dry_run=False)

        self.assertEqual(report["errors"], 1)
        self.assertEqual(sorted(entry[0] for entry in self.site.closed_quietly), ["BEFORE-ENTRY", "CANCELLED"])

    def test_preview_returns_the_current_count_and_the_stored_run(self):
        self.backlog_site()
        self.site.defaults[self.module.REPORT_KEY] = "stored"

        result = self.module.preview_backlog()

        self.assertEqual(result["now"]["closed"], 3)
        self.assertTrue(result["now"]["dry_run"])
        self.assertEqual(result["last_run"], {"stored": "stored"})

    def test_setting_is_added_after_the_hide_setting_and_starts_on_for_hidden_stages(self):
        for row in self.site.state_rows[:3]:
            row["custom_followups_close_on_entry"] = 0

        self.module.configure_auto_close_fields()
        changed = self.module.initialize_finished_stages()

        definition = self.site.created_fields[0][0]
        self.assertEqual(definition["fieldname"], "custom_followups_close_on_entry")
        self.assertEqual(definition["fieldtype"], "Check")
        self.assertEqual(definition["insert_after"], "custom_followups_hide_from_approvals")
        self.assertIn('dir="rtl"', definition["description"])
        self.assertEqual(changed, 3)
        self.assertEqual(
            self.site.set_values,
            [("Workflow Document State", f"STATE-{index}", "custom_followups_close_on_entry", 1) for index in range(3)],
        )
        self.assertEqual(self.site.cleared, [("Workflow", "طلب مواد")])

    def test_patches_run_in_order_and_keep_the_outcome(self):
        lines = PATCHES_PATH.read_text(encoding="utf-8").splitlines()
        configure = "namar_custom.patches.v0_0_10.configure_followup_auto_close"
        backlog = "namar_custom.patches.v0_0_10.close_followups_of_finished_documents"
        self.assertLess(lines.index(configure), lines.index(backlog))
        self.assertGreater(lines.index(configure), lines.index("[post_model_sync]"))

        self.backlog_site()
        package = {"namar_custom.followups.auto_close": self.module}
        load(self.site, PATCH_ROOT / "close_followups_of_finished_documents.py", package).execute()
        self.assertEqual(self.site.defaults[self.module.REPORT_KEY], "json:3")

        self.site.frappe.get_all = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("database"))
        load(self.site, PATCH_ROOT / "close_followups_of_finished_documents.py", package).execute()
        self.assertEqual(len(self.site.logged), 1)

    def test_configuration_patch_adds_the_setting_and_never_stops_a_site_update(self):
        for row in self.site.state_rows[:3]:
            row["custom_followups_close_on_entry"] = 0
        package = {"namar_custom.followups.auto_close": self.module}

        load(self.site, PATCH_ROOT / "configure_followup_auto_close.py", package).execute()

        self.assertEqual(self.site.created_fields[0][0]["fieldname"], "custom_followups_close_on_entry")
        self.assertEqual(len(self.site.set_values), 3)
        self.assertEqual(self.site.logged, [])

        def refuse(definitions):
            raise RuntimeError("a field of that name already exists")

        self.site.settings._create_missing_custom_fields = refuse
        failing = load(self.site)
        load(
            self.site, PATCH_ROOT / "configure_followup_auto_close.py", {"namar_custom.followups.auto_close": failing}
        ).execute()
        self.assertEqual(len(self.site.logged), 1)

    def test_hooks_register_both_handlers_for_every_doctype(self):
        source = HOOKS_PATH.read_text(encoding="utf-8")
        self.assertIn('"namar_custom.followups.auto_close.close_on_completion"', source)
        self.assertIn('"namar_custom.followups.auto_close.close_on_cancel"', source)


if __name__ == "__main__":
    unittest.main()
