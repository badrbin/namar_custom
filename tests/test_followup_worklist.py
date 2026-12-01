from __future__ import annotations

from contextlib import contextmanager
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

from namar_custom.followups import logic
from test_followup_approval_counts import FakeFrappeDict, load_service


USER = "employee@example.com"
TODAY = "2026-08-19"  # the harness clock


def todo(name, due, modified="2026-08-01 10:00:00", **extra):
    values = dict(
        name=name, date=due, modified=modified, status="Open", description=f"متابعة {name}",
        allocated_to=USER, assigned_by=USER, assigned_by_full_name="الموظف",
        reference_type="Material Request", reference_name=f"MREQ-{name}",
    )
    values.update(extra)
    return FakeFrappeDict(values)


ROWS = [
    todo("OLD", "2026-06-01"),
    todo("EDGE-STALE", "2026-07-19"),
    todo("EDGE-CURRENT", "2026-07-20"),
    todo("YESTERDAY", "2026-08-18"),
    todo("TODAY-EARLIER", "2026-08-19", "2026-08-19 08:00:00"),
    todo("TODAY-LATER", "2026-08-19", "2026-08-19 09:00:00"),
    todo("TOMORROW", "2026-08-20"),
    todo("NEXT-WEEK", "2026-08-26"),
    todo("UNDATED", None),
]


def worklist_service(rows=ROWS):
    module, fake_frappe = load_service()
    calls = []

    def get_list(doctype, **kwargs):
        calls.append((doctype, kwargs))
        if kwargs.get("fields") == ["count(name) as count"]:
            return [FakeFrappeDict(count=len([row for row in rows if logic.followup_group(row.date, TODAY) == "stale"]))]
        if kwargs.get("filters", {}).get("status") == "Closed":
            return [todo("DONE", "2026-08-10", status="Closed")]
        found = list(rows)
        if kwargs.get("or_filters"):
            needle = kwargs["or_filters"][0][3].strip("%")
            found = [row for row in found if needle in row.reference_name]
        return found

    fake_frappe.get_list = get_list
    fake_frappe.db.count = lambda doctype, filters=None: 4
    fake_frappe.calls = calls
    module._readable_reference_title = lambda doctype, name, cache=None: f"عنوان {name}"
    return module, fake_frappe


class FollowupWorklistTestCase(unittest.TestCase):
    def names(self, result):
        return [item["name"] for item in result["items"]]

    def test_working_list_starts_with_today_then_recent_overdue_then_upcoming(self):
        module, _ = worklist_service()

        result = module.get_followups(bucket="all")

        self.assertEqual(
            self.names(result),
            ["TODAY-LATER", "TODAY-EARLIER", "YESTERDAY", "EDGE-CURRENT", "TOMORROW", "NEXT-WEEK", "UNDATED"],
        )
        self.assertEqual(
            result["counts"],
            {"all": 7, "overdue": 2, "today": 2, "upcoming": 2, "stale": 2, "open": 9, "recent": 4},
        )
        self.assertFalse(result["has_more"])
        # The page words "stale" with the number of days the server applies.
        self.assertEqual(result["stale_after_days"], 30)

    def test_stale_followups_have_their_own_bucket(self):
        module, _ = worklist_service()

        self.assertEqual(self.names(module.get_followups(bucket="stale")), ["EDGE-STALE", "OLD"])
        self.assertEqual(self.names(module.get_followups(bucket="overdue")), ["YESTERDAY", "EDGE-CURRENT"])
        self.assertEqual(self.names(module.get_followups(bucket="today")), ["TODAY-LATER", "TODAY-EARLIER"])
        self.assertEqual(self.names(module.get_followups(bucket="upcoming")), ["TOMORROW", "NEXT-WEEK"])

    def test_pages_follow_the_working_order_and_only_the_page_is_serialized(self):
        module, _ = worklist_service()
        loaded = []
        module._readable_reference_title = lambda doctype, name, cache=None: loaded.append(name) or name

        first = module.get_followups(bucket="all", page_length=3)
        second = module.get_followups(bucket="all", page_length=3, limit_start=first["next_start"])

        self.assertEqual(self.names(first), ["TODAY-LATER", "TODAY-EARLIER", "YESTERDAY"])
        self.assertTrue(first["has_more"])
        self.assertEqual(first["next_start"], 3)
        self.assertEqual(self.names(second), ["EDGE-CURRENT", "TOMORROW", "NEXT-WEEK"])
        self.assertEqual(len(loaded), 6, "titles are resolved for the visible rows only")

    def test_open_followups_are_read_once_with_the_permission_aware_list(self):
        module, fake_frappe = worklist_service()

        module.get_followups(bucket="all")

        self.assertEqual(len(fake_frappe.calls), 1)
        doctype, options = fake_frappe.calls[0]
        self.assertEqual(doctype, "ToDo")
        self.assertEqual(options["filters"], {"allocated_to": USER, "status": "Open"})
        self.assertEqual(options["limit_page_length"], module.OPEN_FOLLOWUP_LIMIT)

    def test_search_narrows_the_list_but_not_the_bucket_counts(self):
        module, fake_frappe = worklist_service()

        result = module.get_followups(bucket="all", search="TOMORROW", search_scope="document")

        self.assertEqual(self.names(result), ["TOMORROW"])
        self.assertEqual(result["counts"]["all"], 7)
        self.assertEqual(result["counts"]["stale"], 2)
        self.assertEqual(len(fake_frappe.calls), 2)

    def test_recent_bucket_keeps_database_paging(self):
        module, fake_frappe = worklist_service()

        result = module.get_followups(bucket="recent", page_length=10, limit_start=20)

        self.assertEqual(self.names(result), ["DONE"])
        doctype, options = fake_frappe.calls[0]
        self.assertEqual(options["filters"], {"allocated_to": USER, "status": "Closed"})
        self.assertEqual((options["limit_start"], options["limit_page_length"]), (20, 11))
        self.assertEqual(options["order_by"], "modified desc")

    def test_item_names_the_employee_who_asked(self):
        module, fake_frappe = worklist_service(
            [todo("FROM-MESSAGE", TODAY, sender="sender@example.com"), todo("OWN", TODAY, sender=None),
             todo("SELF", TODAY, sender=USER), todo("GONE", TODAY, sender="left@example.com")]
        )
        fake_frappe.db.get_value = lambda doctype, name, field=None, **kw: (
            "خالد عبدالجابر" if (doctype, name) == ("User", "sender@example.com") else None
        )

        items = {item["name"]: item for item in module.get_followups(bucket="all")["items"]}

        self.assertEqual(items["FROM-MESSAGE"]["requested_by"], "sender@example.com")
        self.assertEqual(items["FROM-MESSAGE"]["requested_by_full_name"], "خالد عبدالجابر")
        for name in ("OWN", "SELF", "GONE"):
            self.assertEqual(items[name]["requested_by"], USER)
            self.assertEqual(items[name]["requested_by_full_name"], "الموظف")
        self.assertNotIn("sender", items["FROM-MESSAGE"])


class FollowupRequesterTestCase(unittest.TestCase):
    def service(self, users=("sender@example.com",)):
        module, fake_frappe = load_service()
        written = []
        fake_frappe.db.get_value = lambda doctype, name, field=None, **kw: name if name in users else None
        fake_frappe.db.set_value = lambda *args, **kwargs: written.append((args, kwargs))
        fake_frappe.utils.validate_email_address = lambda value: value if "@" in value else ""
        return module, written

    def test_requester_is_stored_in_the_standard_sender_field(self):
        module, written = self.service()
        module._remember_requester("TODO-1", "sender@example.com", USER)
        self.assertEqual(
            written, [(("ToDo", "TODO-1", "sender", "sender@example.com"), {"update_modified": False})]
        )

    def test_requester_is_skipped_when_it_cannot_be_a_valid_sender(self):
        module, written = self.service(users=("sender@example.com", "Administrator"))
        for requester in (None, "", USER, "Administrator", "unknown@example.com"):
            module._remember_requester("TODO-1", requester, USER)
        self.assertEqual(written, [], "a non-email name would make every later save of the ToDo fail")


class OptionalResultTestCase(unittest.TestCase):
    def complete(self, result):
        module, fake_frappe = load_service()
        row = FakeFrappeDict(name="TODO-1", status="Open", reference_type="Sales Order", reference_name="SO-1")
        comments, closed = [], []
        fake_frappe.get_doc = lambda doctype, name: row

        def add_comment(reference_doc, label, value, max_length):
            comments.append((label, value))
            return FakeFrappeDict(name="COMMENT-1")

        with (
            patch.object(module, "_get_owned_todo", return_value=row),
            patch.object(module, "_get_reference_doc", return_value=FakeFrappeDict()),
            patch.object(module, "_add_timeline_comment", side_effect=add_comment),
            patch.object(module, "_close_exact_todo", side_effect=closed.append),
            patch.object(module, "_serialize_todo", side_effect=lambda todo_row: {"name": todo_row.name}),
            patch.object(module, "_serialize_comment", side_effect=lambda comment: {"name": comment.name}),
        ):
            return module, module.complete_followup("TODO-1", result), comments, closed

    def test_followup_closes_without_a_result(self):
        for blank in ("", "   ", None):
            _, result, comments, closed = self.complete(blank)
            with self.subTest(blank=blank):
                self.assertEqual(comments, [])
                self.assertEqual(len(closed), 1)
                self.assertIsNone(result["result_comment"])
                self.assertEqual(result["followup"], {"name": "TODO-1"})

    def test_a_given_result_is_still_written_to_the_document(self):
        _, result, comments, closed = self.complete("  تم التواصل  ")
        self.assertEqual(comments, [("نتيجة المتابعة", "تم التواصل")])
        self.assertEqual(result["result_comment"], {"name": "COMMENT-1"})
        self.assertEqual(len(closed), 1)

    def test_too_long_result_is_rejected_before_anything_is_closed(self):
        module, fake_frappe = load_service()
        with (
            patch.object(module, "_get_owned_todo") as get_todo,
            self.assertRaises(fake_frappe.ValidationError),
        ):
            module.complete_followup("TODO-1", "x" * (module.MAX_RESULT_LENGTH + 1))
        get_todo.assert_not_called()


class ScheduleNextWithoutResultTestCase(unittest.TestCase):
    def test_next_followup_is_scheduled_without_a_result_and_keeps_the_requester(self):
        module, fake_frappe = load_service()
        current = FakeFrappeDict(
            name="TODO-1", description="متابعة العميل", status="Open", priority="Medium",
            allocated_to=USER, assigned_by=USER, sender="sender@example.com",
            reference_type="Sales Order", reference_name="SO-1",
        )
        todos = {"TODO-1": current}
        written, comments = [], []

        def get_value(doctype, filters, fieldname="name", **kwargs):
            if doctype == "User":
                return filters
            if isinstance(filters, dict) and filters.get("name") == ["!=", "TODO-1"]:
                return "TODO-2" if "TODO-2" in todos else None
            return None

        fake_frappe.db.get_value = get_value
        fake_frappe.db.set_value = lambda *args, **kwargs: written.append(args)
        fake_frappe.db.savepoint = lambda name: None
        fake_frappe.db.release_savepoint = lambda name: None
        fake_frappe.db.rollback = lambda **kwargs: None
        fake_frappe.utils.validate_email_address = lambda value: value
        fake_frappe.get_doc = lambda doctype, name: todos[name]
        module.assign_to.add = lambda args: todos.setdefault("TODO-2", FakeFrappeDict(name="TODO-2", status="Open"))

        events = ModuleType("namar_custom.mentions.events")

        @contextmanager
        def suppress(name):
            yield

        events.suppress_todo_mention_sync = suppress
        events.transfer_linked_mentions_to_next_todo = lambda previous, next_todo: 0
        package = ModuleType("namar_custom.mentions")
        package.events = events
        with (
            patch.object(module, "_get_owned_todo", return_value=current),
            patch.object(module, "_get_reference_doc", return_value=FakeFrappeDict()),
            patch.object(module, "_add_timeline_comment", side_effect=lambda *args: comments.append(args)),
            patch.object(module, "_close_exact_todo"),
            patch.object(module, "_serialize_todo", side_effect=lambda row: {"name": row.name}),
            patch.dict(sys.modules, {"namar_custom.mentions": package, "namar_custom.mentions.events": events}),
        ):
            result = module.complete_and_schedule_next("TODO-1", "", "2026-08-25")

        self.assertEqual(comments, [])
        self.assertIsNone(result["result_comment"])
        self.assertEqual(result["next_followup"], {"name": "TODO-2"})
        self.assertEqual(written, [("ToDo", "TODO-2", "sender", "sender@example.com")])


class CloseStaleFollowupsTestCase(unittest.TestCase):
    def service(self, stale_names, *, unreadable=()):
        module, fake_frappe = load_service()
        calls, closed, direct = [], [], []
        remaining = list(stale_names)

        def get_list(doctype, **kwargs):
            calls.append(kwargs)
            if kwargs.get("fields") == ["count(name) as count"]:
                return [FakeFrappeDict(count=len(remaining))]
            return [FakeFrappeDict(name=name) for name in remaining[: kwargs["limit_page_length"]]]

        class Todo(FakeFrappeDict):
            def reload(self):
                return self

            def save(self, **kwargs):
                direct.append(self.name)
                remaining.remove(self.name)

        def close_exact(row):
            if row.name in unreadable:
                raise fake_frappe.PermissionError("no access to the document")
            closed.append(row.name)
            remaining.remove(row.name)

        fake_frappe.get_list = get_list
        fake_frappe.db.savepoint = lambda name: None
        fake_frappe.db.release_savepoint = lambda name: None
        fake_frappe.db.rollback = lambda **kwargs: None
        fake_frappe.message_log = []
        fake_frappe.flags = FakeFrappeDict()
        owned = patch.object(module, "_get_owned_todo", side_effect=lambda name, **kw: Todo(name=name, status="Open"))
        exact = patch.object(module, "_close_exact_todo", side_effect=close_exact)
        owned.start(); exact.start()
        self.addCleanup(owned.stop); self.addCleanup(exact.stop)
        return module, calls, closed, direct

    def test_only_the_employees_own_stale_followups_are_closed_in_batches(self):
        names = [f"TODO-{index}" for index in range(120)]
        module, calls, closed, _ = self.service(names)

        first = module.close_stale_followups()

        self.assertEqual(first, {"closed": module.STALE_CLOSE_BATCH, "remaining": 120 - module.STALE_CLOSE_BATCH})
        self.assertEqual(closed, names[: module.STALE_CLOSE_BATCH])
        self.assertEqual(
            calls[0]["filters"],
            {"allocated_to": USER, "status": "Open", "date": ["<", "2026-07-20"]},
        )
        second = module.close_stale_followups()
        third = module.close_stale_followups()
        self.assertEqual((second["remaining"], third["remaining"], third["closed"]), (20, 0, 20))

    def test_followup_on_an_unreadable_document_is_still_closed(self):
        module, _, closed, direct = self.service(["TODO-OK", "TODO-LOST"], unreadable={"TODO-LOST"})

        result = module.close_stale_followups()

        self.assertEqual(result, {"closed": 2, "remaining": 0})
        self.assertEqual(closed, ["TODO-OK"])
        self.assertEqual(direct, ["TODO-LOST"])


if __name__ == "__main__":
    unittest.main()
