from __future__ import annotations

from configparser import ConfigParser
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PATCH_ROOT = ROOT / "namar_custom" / "patches" / "v0_0_10"
PATCHES_PATH = ROOT / "namar_custom" / "patches.txt"


def load_patch(name: str, fake_frappe: ModuleType, extra_modules: dict | None = None):
    module_name = f"_namar_patch_v0_0_10_{name}_{id(fake_frappe)}"
    spec = importlib.util.spec_from_file_location(module_name, PATCH_ROOT / f"{name}.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"تعذر تحميل {name}")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"frappe": fake_frappe, module_name: module, **(extra_modules or {})}):
        spec.loader.exec_module(module)
    return module


def registered_patches() -> list[str]:
    parser = ConfigParser(allow_no_value=True, delimiters="\n")
    parser.optionxform = str
    with PATCHES_PATH.open(encoding="utf-8") as patches_file:
        parser.read_file(patches_file)
    return list(parser["post_model_sync"])


class MarkReadMentionNotificationsPatchTestCase(unittest.TestCase):
    def fake_site(self, *, table_exists=True, fail=False):
        fake_frappe = ModuleType("frappe")
        statements, logged = [], []

        def sql(statement, *args, **kwargs):
            if fail:
                raise RuntimeError("database")
            statements.append(" ".join(statement.split()))

        fake_frappe.db = SimpleNamespace(table_exists=lambda doctype: table_exists, sql=sql)
        fake_frappe.log_error = lambda **kwargs: logged.append(kwargs)
        return fake_frappe, statements, logged

    def test_only_notifications_of_fully_read_conversations_are_marked(self):
        fake_frappe, statements, logged = self.fake_site()
        load_patch("mark_read_mention_notifications", fake_frappe).execute()

        self.assertEqual(len(statements), 1)
        statement = statements[0]
        self.assertIn("set notification.`read` = 1", statement)
        self.assertIn("notification.`read` = 0", statement)
        self.assertIn("notification.type = 'Mention'", statement)
        self.assertIn("thread.for_user = notification.for_user", statement)
        self.assertIn("thread.reference_doctype = notification.document_type", statement)
        self.assertIn("thread.reference_name = notification.document_name", statement)
        self.assertIn("thread.last_seen_event_key = thread.last_event_key", statement)
        self.assertEqual(logged, [])

    def test_missing_table_and_failure_never_stop_the_update(self):
        fake_frappe, statements, logged = self.fake_site(table_exists=False)
        load_patch("mark_read_mention_notifications", fake_frappe).execute()
        self.assertEqual((statements, logged), ([], []))

        fake_frappe, statements, logged = self.fake_site(fail=True)
        load_patch("mark_read_mention_notifications", fake_frappe).execute()
        self.assertEqual(len(logged), 1)

    def test_patch_is_registered_after_model_sync(self):
        self.assertIn(
            "namar_custom.patches.v0_0_10.mark_read_mention_notifications", registered_patches()
        )


class Row(dict):
    __getattr__ = dict.get


class SetFollowupRequestersPatchTestCase(unittest.TestCase):
    def run_patch(self, threads, todos, senders, *, fail=False):
        fake_frappe = ModuleType("frappe")
        remembered, logged, event_filters = [], [], []

        def get_value(doctype, name, fieldname=None, **kwargs):
            if doctype == "ToDo":
                return todos.get(name)
            event_filters.append((name, kwargs))
            return senders.get(name["thread"])

        def get_all(doctype, **kwargs):
            if fail:
                raise RuntimeError("database")
            return threads

        fake_frappe.db = SimpleNamespace(table_exists=lambda doctype: True, get_value=get_value)
        fake_frappe.get_all = get_all
        fake_frappe.log_error = lambda **kwargs: logged.append(kwargs)
        service = ModuleType("namar_custom.followups.service")
        service._remember_requester = lambda *args: remembered.append(args)
        load_patch(
            "set_followup_requesters", fake_frappe, {"namar_custom.followups.service": service}
        ).execute()
        return remembered, logged, event_filters

    def test_sender_is_the_latest_message_before_the_conversion(self):
        threads = [
            Row(name="T-1", for_user="me@x.com", converted_to_todo="TODO-1",
                converted_at="2026-11-10 10:00:00", latest_from_user="later@x.com"),
            Row(name="T-2", for_user="me@x.com", converted_to_todo="TODO-2", converted_at=None,
                latest_from_user="fallback@x.com"),
            Row(name="T-3", for_user="me@x.com", converted_to_todo="TODO-HAS-SENDER", latest_from_user="a@x.com"),
            Row(name="T-4", for_user="me@x.com", converted_to_todo="TODO-OTHER-ASSIGNEE", latest_from_user="a@x.com"),
            Row(name="T-5", for_user="me@x.com", converted_to_todo="TODO-GONE", latest_from_user="a@x.com"),
        ]
        todos = {
            "TODO-1": Row(name="TODO-1", sender=None, allocated_to="me@x.com"),
            "TODO-2": Row(name="TODO-2", sender="", allocated_to="me@x.com"),
            "TODO-HAS-SENDER": Row(name="TODO-HAS-SENDER", sender="kept@x.com", allocated_to="me@x.com"),
            "TODO-OTHER-ASSIGNEE": Row(name="TODO-OTHER-ASSIGNEE", sender=None, allocated_to="them@x.com"),
        }

        remembered, logged, event_filters = self.run_patch(threads, todos, {"T-1": "asked@x.com"})

        self.assertEqual(
            remembered,
            [("TODO-1", "asked@x.com", "me@x.com"), ("TODO-2", "fallback@x.com", "me@x.com")],
        )
        self.assertEqual(
            event_filters[0][0],
            {"thread": "T-1", "for_user": "me@x.com", "event_type": "Mention",
             "mentioned_at": ["<=", "2026-11-10 10:00:00"]},
        )
        self.assertEqual(event_filters[0][1], {"order_by": "mentioned_at desc"})
        self.assertNotIn("mentioned_at", event_filters[1][0])
        self.assertEqual(logged, [])

    def test_failure_never_stops_the_update_and_patch_is_registered(self):
        remembered, logged, _ = self.run_patch([], {}, {}, fail=True)
        self.assertEqual((remembered, len(logged)), ([], 1))
        self.assertIn("namar_custom.patches.v0_0_10.set_followup_requesters", registered_patches())


if __name__ == "__main__":
    unittest.main()
