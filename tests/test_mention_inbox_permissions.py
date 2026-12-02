from __future__ import annotations

from contextlib import nullcontext
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
DOCTYPE_ROOT = ROOT / "namar_custom" / "namar_custom" / "doctype"
THREAD_CONTROLLER = (
    DOCTYPE_ROOT / "namar_mention_thread" / "namar_mention_thread.py"
)
EVENT_CONTROLLER = DOCTYPE_ROOT / "namar_mention_event" / "namar_mention_event.py"
THREAD_SCHEMA = THREAD_CONTROLLER.with_suffix(".json")
EVENT_SCHEMA = EVENT_CONTROLLER.with_suffix(".json")
SERVICE_PATH = ROOT / "namar_custom" / "mentions" / "service.py"


class FakeDatabase:
    def __init__(self, tables: set[str] | None = None):
        self.tables = tables or set()
        self.delete_calls: list[tuple[str, dict[str, str]]] = []

    @staticmethod
    def escape(value):
        return "'" + str(value).replace("'", "''") + "'"

    def table_exists(self, doctype: str) -> bool:
        return doctype in self.tables

    def delete(self, doctype: str, filters: dict[str, str]) -> None:
        self.delete_calls.append((doctype, filters))


class FakeFrappeDict(dict):
    def __getattr__(self, key):
        return self.get(key)


class MutableMentionThread(FakeFrappeDict):
    def __setattr__(self, key, value):
        self[key] = value

    def save(self, **kwargs):
        self["save_count"] = int(self.get("save_count") or 0) + 1
        return self


class FakeMentionDatabase:
    def __init__(self, thread_rows: list[dict]):
        self.thread_rows = thread_rows
        self.get_values_calls: list[tuple[str, object, object, dict]] = []
        self.set_value_calls: list[tuple] = []
        self.references = {
            (row.get("reference_doctype"), row.get("reference_name"))
            for row in thread_rows
        }

    def get_value(self, doctype, name, fieldname="name", **kwargs):
        name = name.get("name") if isinstance(name, dict) else name
        return name if (doctype, name) in self.references else None

    def set_value(self, doctype, name, fieldname, value=None, **kwargs):
        self.set_value_calls.append((doctype, name, fieldname, value, kwargs))

    def get_values(self, doctype, filters=None, fieldname="name", **kwargs):
        self.get_values_calls.append((doctype, filters, fieldname, kwargs))
        normalized_filters = filters if isinstance(filters, dict) else {}
        rows = [
            row
            for row in self.thread_rows
            if all(row.get(key) == value for key, value in normalized_filters.items())
        ]
        if fieldname == "*":
            return [FakeFrappeDict(row) for row in rows]
        if isinstance(fieldname, (list, tuple)):
            return [
                FakeFrappeDict({key: row.get(key) for key in fieldname})
                for row in rows
            ]
        return [row.get(fieldname) for row in rows]


def load_controller(
    path: Path,
    *,
    user: str,
    roles: list[str],
    database: FakeDatabase | None = None,
):
    fake_frappe = ModuleType("frappe")
    fake_frappe.db = database or FakeDatabase()
    fake_frappe.session = SimpleNamespace(user=user)
    fake_frappe.get_roles = lambda requested_user: roles if requested_user == user else []

    fake_model = ModuleType("frappe.model")
    fake_document = ModuleType("frappe.model.document")

    class Document:
        pass

    fake_document.Document = Document
    fake_frappe.model = fake_model
    fake_model.document = fake_document

    module_name = f"_namar_permission_test_{path.stem}_{id(fake_frappe)}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"تعذر تحميل {path}")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {
            "frappe": fake_frappe,
            "frappe.model": fake_model,
            "frappe.model.document": fake_document,
            module_name: module,
        },
    ):
        spec.loader.exec_module(module)
    return module


def load_mention_service(
    thread_rows: list[dict],
    *,
    user: str = "employee@example.com",
    readable_references: set[tuple[str, str]] | None = None,
):
    fake_frappe = ModuleType("frappe")
    fake_frappe.session = SimpleNamespace(user=user)
    fake_frappe.db = FakeMentionDatabase(thread_rows)
    fake_frappe.get_meta = lambda doctype: SimpleNamespace(issingle=False, is_virtual=False)
    fake_frappe._dict = FakeFrappeDict
    fake_frappe.ValidationError = type("ValidationError", (Exception,), {})
    fake_frappe.PermissionError = type("PermissionError", (Exception,), {})
    fake_frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
    fake_frappe.permission_calls = []
    # These cases cover the per-document path; the batched one has its own tests.
    fake_frappe.conf = {"followup_reference_batch_disabled": 1}
    fake_frappe.flags = SimpleNamespace(read_only=False)

    def throw(message, exc_type=Exception):
        raise exc_type(message)

    def has_permission(doctype, permission_type, *, doc, user):
        fake_frappe.permission_calls.append((doctype, permission_type, doc, user))
        allowed = readable_references
        return allowed is None or (doctype, doc) in allowed

    fake_frappe.throw = throw
    fake_frappe.has_permission = has_permission
    fake_frappe.get_cached_value = lambda *args, **kwargs: None
    fake_frappe.get_all = lambda *args, **kwargs: []
    fake_frappe.get_doc = lambda *args, **kwargs: None

    fake_utils = ModuleType("frappe.utils")
    fake_utils.get_absolute_url = lambda doctype, name: f"/app/{doctype}/{name}"
    fake_utils.now_datetime = lambda: "2026-08-18 12:00:00"
    fake_frappe.utils = fake_utils

    fake_followup_service = ModuleType("namar_custom.followups.service")
    fake_followup_service._readable_reference_title = lambda *args: None
    fake_followup_service._reference_summary = lambda doc: {}
    fake_followup_service._serialize_comment = lambda doc: {}
    fake_followup_service.reference_comments = lambda doc: {"comments": [], "comments_has_more": False}
    fake_followup_service._serialize_todo = lambda doc: {}

    module_name = f"_namar_mention_service_permission_test_{id(fake_frappe)}"
    spec = importlib.util.spec_from_file_location(module_name, SERVICE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("تعذر تحميل خدمة وارد الإشارات")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {
            "frappe": fake_frappe,
            "frappe.utils": fake_utils,
            "namar_custom.followups.service": fake_followup_service,
            module_name: module,
        },
    ):
        spec.loader.exec_module(module)
    return module, fake_frappe


def mention_thread(
    name: str,
    *,
    for_user: str = "employee@example.com",
    reference_name: str = "TODO-1",
    last_event_key: str = "event-1",
    last_seen_event_key: str | None = None,
    **extra,
) -> dict:
    return {
        "name": name,
        "for_user": for_user,
        "status": "Open",
        "reference_doctype": "ToDo",
        "reference_name": reference_name,
        "latest_preview_plain": "راجع المستند",
        "latest_from_user": "sender@example.com",
        "latest_mentioned_at": "2026-08-18 10:00:00",
        "last_event_key": last_event_key,
        "last_seen_event_key": last_seen_event_key,
        "modified": "2026-08-18 10:00:00",
        **extra,
    }


class MentionInboxPermissionTestCase(unittest.TestCase):
    def test_unread_depends_only_on_event_keys_not_lifecycle_status(self):
        module, _ = load_mention_service([])
        for status in ("Open", "Converted", "Closed"):
            with self.subTest(status=status, unread=False):
                row = FakeFrappeDict(
                    status=status,
                    last_event_key="event-1",
                    last_seen_event_key="event-1",
                )
                self.assertFalse(module._is_unread(row))
            with self.subTest(status=status, unread=True):
                row = FakeFrappeDict(
                    status=status,
                    last_event_key="event-2",
                    last_seen_event_key="event-1",
                )
                self.assertTrue(module._is_unread(row))

    def test_converted_thread_cannot_be_closed_outside_its_followup(self):
        module, _ = load_mention_service([])
        thread = FakeFrappeDict(status="Converted")
        permissions = module._thread_permissions(thread)

        self.assertTrue(permissions["can_reply"])
        self.assertFalse(permissions["can_close"])
        self.assertFalse(permissions["can_convert"])
        with self.assertRaisesRegex(
            module.frappe.ValidationError,
            "أكمل المتابعة المرتبطة",
        ):
            module._close_in_memory(thread, "event-1")

    def test_waiting_message_with_open_followup_cannot_create_a_second_followup(self):
        module, _ = load_mention_service([])
        thread = FakeFrappeDict(status="Open")

        without = module._thread_permissions(thread, None)
        with_open = module._thread_permissions(thread, {"name": "TODO-1", "status": "Open"})
        with_closed = module._thread_permissions(thread, {"name": "TODO-1", "status": "Closed"})

        self.assertTrue(without["can_convert"])
        self.assertFalse(with_open["can_convert"])
        self.assertTrue(with_open["can_close"])
        self.assertTrue(with_open["can_reply"])
        self.assertTrue(with_closed["can_convert"])

    def test_followup_summary_prefers_the_linked_open_followup(self):
        module, fake_frappe = load_mention_service([])
        calls = []

        def get_values(doctype, filters=None, fieldname="name", **kwargs):
            calls.append((doctype, filters, fieldname, kwargs))
            return [
                FakeFrappeDict(name="TODO-NEWER", status="Open", date="2026-09-01"),
                FakeFrappeDict(name="TODO-LINKED", status="Open", date="2026-08-30"),
            ]

        fake_frappe.db.get_values = get_values
        thread = FakeFrappeDict(
            status="Open", for_user="employee@example.com",
            reference_doctype="Sales Order", reference_name="SO-1", converted_to_todo="TODO-LINKED",
        )

        self.assertEqual(
            module._followup_summary(thread),
            {"name": "TODO-LINKED", "status": "Open", "date": "2026-08-30"},
        )
        self.assertEqual(
            calls[0][1],
            {
                "reference_type": "Sales Order",
                "reference_name": "SO-1",
                "allocated_to": "employee@example.com",
                "status": "Open",
            },
        )
        self.assertNotIn("for_update", calls[0][3])
        self.assertIsNone(module._followup_summary(FakeFrappeDict(status="Closed")))
        self.assertIsNone(module._followup_summary(FakeFrappeDict(status="Converted", converted_to_todo=None)))

    def test_closing_a_waiting_message_returns_it_to_its_open_followup(self):
        module, _ = load_mention_service([])
        thread = MutableMentionThread(
            name="THREAD-1", status="Open", converted_to_todo="TODO-OLD",
            closed_at="x", closed_by="y", closed_via_followup=1, last_seen_event_key=None,
        )
        state_events = []

        with patch.object(
            module, "_append_state_event", side_effect=lambda *args: state_events.append(args[1:])
        ):
            changed = module._close_in_memory(thread, "event-9", FakeFrappeDict(name="TODO-OPEN"))

        self.assertTrue(changed)
        self.assertEqual(thread.status, "Converted")
        self.assertEqual(thread.converted_to_todo, "TODO-OPEN")
        self.assertEqual(thread.converted_by, "employee@example.com")
        self.assertIsNone(thread.closed_at)
        self.assertIsNone(thread.closed_by)
        self.assertEqual(thread.closed_via_followup, 0)
        self.assertEqual(thread.last_seen_event_key, "event-9")
        self.assertEqual(state_events[0][0], "Converted")
        self.assertIn("TODO-OPEN", state_events[0][1])

    def test_closing_a_message_without_followup_still_closes_it(self):
        module, _ = load_mention_service([])
        thread = MutableMentionThread(name="THREAD-1", status="Open", converted_to_todo="TODO-DONE")

        with patch.object(module, "_append_state_event"):
            changed = module._close_in_memory(thread, "event-9", None)

        self.assertTrue(changed)
        self.assertEqual(thread.status, "Closed")
        self.assertEqual(thread.closed_by, "employee@example.com")
        self.assertEqual(thread.converted_to_todo, "TODO-DONE")

    def test_close_locks_todos_before_the_thread_and_uses_only_a_matching_open_one(self):
        module, fake_frappe = load_mention_service([])
        order = []
        snapshot = MutableMentionThread(
            name="THREAD-1", status="Open", for_user="employee@example.com",
            reference_doctype="Sales Order", reference_name="SO-1",
            converted_to_todo="TODO-LINKED", last_event_key="event-1",
        )
        thread = MutableMentionThread(snapshot)
        linked = FakeFrappeDict(
            name="TODO-LINKED", status="Open", allocated_to="employee@example.com",
            reference_type="Sales Order", reference_name="SO-1",
        )
        foreign = FakeFrappeDict(linked, name="TODO-FOREIGN", allocated_to="other@example.com")

        def owned_thread(name, for_update=False):
            order.append("thread-lock" if for_update else "thread-read")
            return thread if for_update else snapshot

        for todos, expected_status in (([foreign, linked], "Converted"), ([foreign], "Closed")):
            order.clear()
            thread.update(status="Open", converted_to_todo="TODO-LINKED")
            with (
                patch.object(module, "_savepoint", side_effect=lambda *args: nullcontext()),
                patch.object(module, "_get_owned_thread", side_effect=owned_thread),
                patch.object(module, "_get_reference_doc", return_value=FakeFrappeDict()),
                patch.object(module, "_assert_expected_event", return_value="event-1"),
                patch.object(
                    module, "_lock_open_todos",
                    side_effect=lambda row: order.append("todo-lock") or list(todos),
                ),
                patch.object(module, "_append_state_event"),
                patch.object(module, "_serialize_thread", side_effect=lambda row: {"status": row.status}),
            ):
                result = module.close_mention("THREAD-1", "event-1")

            with self.subTest(expected_status=expected_status):
                self.assertEqual(order, ["thread-read", "todo-lock", "thread-lock"])
                self.assertEqual(result, {"mention": {"status": expected_status}})
                self.assertEqual(fake_frappe.db.set_value_calls[-1][0], "Notification Log")

    BELL_FILTERS = {
        "for_user": "employee@example.com",
        "type": "Mention",
        "document_type": "Sales Order",
        "document_name": "SO-1",
        "read": 0,
    }

    def _seen_thread(self):
        return MutableMentionThread(
            name="THREAD-1", status="Open", for_user="employee@example.com",
            reference_doctype="Sales Order", reference_name="SO-1",
            last_event_key="event-1", last_seen_event_key=None,
        )

    def test_reading_a_message_marks_its_bell_notifications_read(self):
        module, fake_frappe = load_mention_service([])
        thread = self._seen_thread()
        with (
            patch.object(module, "_savepoint", side_effect=lambda *args: nullcontext()),
            patch.object(module, "_get_owned_thread", return_value=thread),
            patch.object(module, "_get_reference_doc", return_value=FakeFrappeDict()),
            patch.object(module, "_assert_expected_event", return_value="event-1"),
            patch.object(module, "_serialize_thread", side_effect=lambda row: {}),
        ):
            module.mark_mention_seen("THREAD-1", 1, "event-1")
            module.mark_mention_seen("THREAD-1", 1, "event-1")

        self.assertEqual(thread.last_seen_event_key, "event-1")
        self.assertEqual(thread.save_count, 1)
        self.assertEqual(
            fake_frappe.db.set_value_calls,
            [("Notification Log", self.BELL_FILTERS, "read", 1, {"update_modified": False})] * 2,
            "also when the thread was already seen: a notification may have arrived since",
        )

    def test_marking_a_message_unread_leaves_the_bell_alone(self):
        module, fake_frappe = load_mention_service([])
        thread = self._seen_thread()
        thread.last_seen_event_key = "event-1"
        with (
            patch.object(module, "_savepoint", side_effect=lambda *args: nullcontext()),
            patch.object(module, "_get_owned_thread", return_value=thread),
            patch.object(module, "_get_reference_doc", return_value=FakeFrappeDict()),
            patch.object(module, "_assert_expected_event", return_value="event-1"),
            patch.object(module, "_serialize_thread", side_effect=lambda row: {}),
        ):
            module.mark_mention_seen("THREAD-1", 0, "event-1")

        self.assertIsNone(thread.last_seen_event_key)
        self.assertEqual(fake_frappe.db.set_value_calls, [])

    def test_bell_is_not_written_on_a_read_only_site(self):
        module, fake_frappe = load_mention_service([])
        fake_frappe.flags.read_only = True
        module._mark_bell_notifications_read(self._seen_thread())
        self.assertEqual(fake_frappe.db.set_value_calls, [])

    def test_conversion_locks_all_matching_open_todos_before_thread_selection(self):
        module, fake_frappe = load_mention_service([])
        calls = []

        def get_values(doctype, filters=None, fieldname="name", **kwargs):
            calls.append((doctype, filters, fieldname, kwargs))
            return [
                FakeFrappeDict(name="TODO-NEW"),
                FakeFrappeDict(name="TODO-LINKED"),
            ]

        fake_frappe.db.get_values = get_values
        thread = FakeFrappeDict(
            for_user="employee@example.com",
            reference_doctype="Sales Order",
            reference_name="SO-1",
            converted_to_todo="TODO-LINKED",
        )

        todos = module._lock_open_todos(thread)
        selected = module._select_locked_todo(thread, todos)

        self.assertEqual(selected.name, "TODO-LINKED")
        self.assertEqual(calls[0][0], "ToDo")
        self.assertEqual(
            calls[0][1],
            {
                "reference_type": "Sales Order",
                "reference_name": "SO-1",
                "allocated_to": "employee@example.com",
                "status": "Open",
            },
        )
        self.assertTrue(calls[0][3]["for_update"])
        self.assertTrue(calls[0][3]["as_dict"])

    def test_conversion_reuses_existing_locked_todo_and_links_open_thread(self):
        module, _ = load_mention_service([])
        snapshot = MutableMentionThread(
            name="THREAD-1",
            for_user="employee@example.com",
            status="Open",
            reference_doctype="Sales Order",
            reference_name="SO-1",
            latest_preview_plain="راجع الطلب",
            last_event_key="event-1",
            converted_to_todo=None,
        )
        thread = MutableMentionThread(snapshot)
        locked_todo = FakeFrappeDict(
            name="TODO-EXISTING",
            status="Open",
            allocated_to="employee@example.com",
            reference_type="Sales Order",
            reference_name="SO-1",
        )
        todo_doc = FakeFrappeDict(locked_todo)
        state_events = []

        with (
            patch.object(module, "_savepoint", side_effect=lambda *args: nullcontext()),
            patch.object(
                module,
                "_get_owned_thread",
                side_effect=[snapshot, thread],
            ),
            patch.object(module, "_get_reference_doc", return_value=FakeFrappeDict()),
            patch.object(module, "_assert_expected_event", return_value="event-1"),
            patch.object(module, "_lock_open_todos", return_value=[locked_todo]),
            patch.object(module, "_todo_document", return_value=todo_doc),
            patch.object(
                module,
                "_append_state_event",
                side_effect=lambda *args: state_events.append(args[1:]),
            ),
            patch.object(
                module,
                "_serialize_thread",
                side_effect=lambda row: {"status": row.status, "todo": row.converted_to_todo},
            ),
        ):
            result = module.convert_mention_to_followup(
                "THREAD-1",
                "2026-08-24",
                expected_last_event_key="event-1",
            )

        self.assertEqual(thread.status, "Converted")
        self.assertEqual(thread.converted_to_todo, "TODO-EXISTING")
        self.assertEqual(thread.last_seen_event_key, "event-1")
        self.assertEqual(thread.save_count, 1)
        self.assertEqual(state_events, [("Converted", "حُوّلت الإشارة إلى متابعة")])
        self.assertEqual(
            result["mention"],
            {"status": "Converted", "todo": "TODO-EXISTING"},
        )

    def test_conversion_is_idempotent_when_locked_todo_is_already_linked(self):
        module, _ = load_mention_service([])
        snapshot = MutableMentionThread(
            name="THREAD-1",
            for_user="employee@example.com",
            status="Converted",
            reference_doctype="Sales Order",
            reference_name="SO-1",
            latest_preview_plain="راجع الطلب",
            last_event_key="event-1",
            converted_to_todo="TODO-EXISTING",
        )
        thread = MutableMentionThread(snapshot)
        locked_todo = FakeFrappeDict(
            name="TODO-EXISTING",
            status="Open",
            allocated_to="employee@example.com",
            reference_type="Sales Order",
            reference_name="SO-1",
        )

        with (
            patch.object(module, "_savepoint", side_effect=lambda *args: nullcontext()),
            patch.object(module, "_get_owned_thread", side_effect=[snapshot, thread]),
            patch.object(module, "_get_reference_doc", return_value=FakeFrappeDict()),
            patch.object(module, "_assert_expected_event", return_value="event-1"),
            patch.object(module, "_lock_open_todos", return_value=[locked_todo]),
            patch.object(module, "_todo_document", return_value=locked_todo),
            patch.object(module, "_append_state_event") as append_event,
            patch.object(
                module,
                "_serialize_thread",
                side_effect=lambda row: {"status": row.status, "todo": row.converted_to_todo},
            ),
        ):
            module.convert_mention_to_followup(
                "THREAD-1",
                "2026-08-24",
                expected_last_event_key="event-1",
            )

        append_event.assert_not_called()
        self.assertEqual(thread.get("save_count"), None)
        self.assertEqual(thread.status, "Converted")
        self.assertEqual(thread.converted_to_todo, "TODO-EXISTING")

    def test_doctypes_have_no_rest_read_permission(self):
        thread_schema = json.loads(THREAD_SCHEMA.read_text(encoding="utf-8"))
        event_schema = json.loads(EVENT_SCHEMA.read_text(encoding="utf-8"))

        self.assertFalse(any(row.get("read") for row in thread_schema["permissions"]))
        self.assertEqual(
            thread_schema["permissions"],
            [{"delete": 1, "role": "System Manager"}],
        )
        self.assertEqual(event_schema["permissions"], [])

    def test_event_is_independent_and_thread_has_no_child_event_field(self):
        thread_schema = json.loads(THREAD_SCHEMA.read_text(encoding="utf-8"))
        event_schema = json.loads(EVENT_SCHEMA.read_text(encoding="utf-8"))

        self.assertFalse(event_schema.get("istable"))
        self.assertNotIn("events", {field["fieldname"] for field in thread_schema["fields"]})
        event_fields = {field["fieldname"]: field for field in event_schema["fields"]}
        self.assertEqual(event_fields["for_user"]["fieldtype"], "Link")
        self.assertEqual(event_fields["thread"]["fieldtype"], "Data")

    def test_controller_hooks_deny_all_read_and_event_delete(self):
        event = load_controller(
            EVENT_CONTROLLER,
            user="employee@example.com",
            roles=["System Manager"],
        )
        thread = load_controller(
            THREAD_CONTROLLER,
            user="employee@example.com",
            roles=["System Manager"],
        )
        own = SimpleNamespace(for_user="employee@example.com")
        self.assertEqual(event.get_permission_query_conditions(), "1 = 0")
        self.assertEqual(thread.get_permission_query_conditions(), "1 = 0")
        self.assertFalse(event.has_permission(own, "read"))
        self.assertFalse(thread.has_permission(own, "read"))
        self.assertFalse(event.has_permission(own, "delete"))

    def test_only_owner_system_manager_can_delete_thread(self):
        thread = load_controller(
            THREAD_CONTROLLER,
            user="employee@example.com",
            roles=["System Manager"],
        )
        own = SimpleNamespace(for_user="employee@example.com")
        other = SimpleNamespace(for_user="other@example.com")
        self.assertTrue(thread.has_permission(own, "delete"))
        self.assertFalse(thread.has_permission(other, "delete"))

    def test_guest_queries_are_denied(self):
        event = load_controller(EVENT_CONTROLLER, user="Guest", roles=[])
        thread = load_controller(THREAD_CONTROLLER, user="Guest", roles=[])
        self.assertEqual(event.get_permission_query_conditions(), "1 = 0")
        self.assertEqual(thread.get_permission_query_conditions(), "1 = 0")

    def test_thread_delete_cascades_owned_events_when_table_exists(self):
        database = FakeDatabase({"Namar Mention Event"})
        thread = load_controller(
            THREAD_CONTROLLER,
            user="employee@example.com",
            roles=["System Manager"],
            database=database,
        )
        thread.NamarMentionThread.on_trash(
            SimpleNamespace(name="THREAD-1", for_user="employee@example.com")
        )
        self.assertEqual(
            database.delete_calls,
            [
                (
                    "Namar Mention Event",
                    {"thread": "THREAD-1", "for_user": "employee@example.com"},
                )
            ],
        )

    def test_thread_delete_skips_missing_event_table_during_uninstall(self):
        database = FakeDatabase()
        thread = load_controller(
            THREAD_CONTROLLER,
            user="Administrator",
            roles=["System Manager"],
            database=database,
        )
        thread.NamarMentionThread.on_trash(
            SimpleNamespace(name="THREAD-2", for_user="employee@example.com")
        )
        self.assertEqual(database.delete_calls, [])

    def test_internal_service_uses_owner_filtered_bulk_database_read(self):
        source = SERVICE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("frappe.get_list(", source)
        self.assertIn("frappe.db.get_values(", source)
        self.assertIn('filters={"for_user": thread.for_user, "thread": thread.name}', source)
        self.assertIn('{"for_user": user}', source)

    def test_safe_threads_bulk_reads_owner_rows_then_drops_unknown_fields(self):
        module, fake_frappe = load_mention_service(
            [
                mention_thread("THREAD-1", future_secret="must-not-leak"),
                mention_thread(
                    "THREAD-OTHER",
                    for_user="other@example.com",
                    future_secret="other-secret",
                ),
            ]
        )

        rows = module._safe_threads("employee@example.com")

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].name, "THREAD-1")
        self.assertIsInstance(rows[0], FakeFrappeDict)
        self.assertNotIn("future_secret", rows[0])
        self.assertEqual(
            fake_frappe.db.get_values_calls,
            [
                (
                    "Namar Mention Thread",
                    {"for_user": "employee@example.com"},
                    "*",
                    {
                        "as_dict": True,
                        "order_by": "latest_mentioned_at desc, modified desc",
                    },
                )
            ],
        )

    def test_seen_thread_is_absent_from_unread_and_count_is_zero(self):
        module, _ = load_mention_service(
            [
                mention_thread(
                    "THREAD-SEEN",
                    last_event_key="event-seen",
                    last_seen_event_key="event-seen",
                    future_secret="must-not-leak",
                )
            ]
        )

        result = module.get_mentions(bucket="unread")

        self.assertEqual(result["items"], [])
        self.assertEqual(result["total"], 0)
        self.assertEqual(result["counts"]["all"], 1)
        self.assertEqual(result["counts"]["unread"], 0)

    def test_unseen_thread_is_returned_without_unknown_fields(self):
        module, _ = load_mention_service(
            [mention_thread("THREAD-UNSEEN", future_secret="must-not-leak")]
        )

        result = module.get_mentions(bucket="unread")

        self.assertEqual(result["total"], 1)
        self.assertEqual(result["counts"]["unread"], 1)
        self.assertEqual(result["items"][0]["name"], "THREAD-UNSEEN")
        self.assertEqual(result["items"][0]["unread"], 1)
        self.assertNotIn("future_secret", result["items"][0])

    def test_reference_permission_is_cached_for_repeated_reference(self):
        module, fake_frappe = load_mention_service(
            [
                mention_thread("THREAD-1", reference_name="TODO-SHARED"),
                mention_thread("THREAD-2", reference_name="TODO-SHARED"),
            ],
            readable_references={("ToDo", "TODO-SHARED")},
        )

        rows = module._safe_threads("employee@example.com")

        self.assertEqual({row.name for row in rows}, {"THREAD-1", "THREAD-2"})
        self.assertEqual(
            fake_frappe.permission_calls,
            [
                (
                    "ToDo",
                    "read",
                    "TODO-SHARED",
                    "employee@example.com",
                )
            ],
        )

    def test_open_count_reads_minimal_fields_and_never_counts_closed_threads(self):
        module, fake_frappe = load_mention_service(
            [
                mention_thread("THREAD-OPEN", reference_name="TODO-SHARED"),
                mention_thread("THREAD-OPEN-2", reference_name="TODO-SHARED"),
                mention_thread("THREAD-CLOSED", status="Closed", reference_name="TODO-CLOSED"),
                mention_thread("THREAD-HIDDEN", reference_name="TODO-HIDDEN"),
            ],
            readable_references={("ToDo", "TODO-SHARED")},
        )

        self.assertEqual(module.get_open_mention_count(), 2)
        self.assertEqual(
            fake_frappe.db.get_values_calls,
            [
                (
                    "Namar Mention Thread",
                    {"for_user": "employee@example.com", "status": "Open"},
                    ["reference_doctype", "reference_name"],
                    {"as_dict": True},
                )
            ],
        )
        self.assertEqual(
            fake_frappe.permission_calls,
            [
                ("ToDo", "read", "TODO-SHARED", "employee@example.com"),
                ("ToDo", "read", "TODO-HIDDEN", "employee@example.com"),
            ],
        )

    def test_mention_search_scopes_are_explicit(self):
        module, _ = load_mention_service([])
        row = FakeFrappeDict(
            reference_doctype="Purchase Invoice",
            reference_name="PINV260115",
            latest_preview_plain="تأكيد موعد الوصول",
            latest_from_user="buyer@example.com",
        )

        self.assertTrue(module._matches_search(row, "260115", "HANGZHOU OUFEI", "document"))
        self.assertFalse(module._matches_search(row, "HANGZHOU", "HANGZHOU OUFEI", "document"))
        self.assertTrue(module._matches_search(row, "HANGZHOU", "HANGZHOU OUFEI", "title"))
        self.assertTrue(module._matches_search(row, "موعد", "HANGZHOU OUFEI", "content"))
        self.assertTrue(module._matches_search(row, "buyer@", "HANGZHOU OUFEI", "employee"))


if __name__ == "__main__":
    unittest.main()
