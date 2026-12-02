"""The written comments of a document, as My Followups shows them beside a message, a follow-up or an approval."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from test_followup_approval_counts import FakeFrappeDict, load_service
from test_mention_inbox_permissions import load_mention_service, mention_thread


MENTION = (
    '<span class="mention" data-id="khaled@example.com" data-value="&lt;a href=&quot;https://erp.example.com/app/'
    'user-profile/khaled@example.com&quot; target=&quot;_blank&quot;>خالد" data-denotation-char="@" '
    'data-link="https://erp.example.com/app/user-profile/khaled@example.com">﻿<span contenteditable="false">'
    '<span class="ql-mention-denotation-char">@</span>خالد</span>﻿</span>'
)


def comment(name, creation, content, *, email="khaled@example.com", owner=None, by="خالد (وقت التعليق)"):
    return FakeFrappeDict(
        name=name, creation=creation, content=content, comment_email=email, owner=owner or email, comment_by=by
    )


class Document(SimpleNamespace):
    def check_permission(self, permission):
        self.checks.append(permission)
        if self.denied:
            raise PermissionError("no read access")


def document(denied=False):
    return Document(doctype="Material Request", name="MREQ-1", checks=[], denied=denied)


def comment_service(rows, users=None):
    module, fake_frappe = load_service()
    fake_frappe.queries = []
    users = {"khaled@example.com": "خالد عبدالجابر", "sara@example.com": "سارة"} if users is None else users

    def get_all(doctype, **kwargs):
        fake_frappe.queries.append((doctype, kwargs))
        if doctype == "User":
            return [FakeFrappeDict(name=name, full_name=users[name]) for name in kwargs["filters"]["name"][1] if name in users]
        return list(rows)[: kwargs["limit_page_length"]]

    fake_frappe.get_all = get_all
    return module, fake_frappe


class ReferenceCommentsTestCase(unittest.TestCase):
    def test_lists_what_people_wrote_newest_first_with_who_wrote_it(self):
        module, fake_frappe = comment_service([
            comment("C-3", "2026-11-30 14:41:00", f"<div class=\"ql-editor read-mode\"><p>{MENTION} للاعتماد</p><p>شكرًا</p></div>",
                    email="sara@example.com"),
            comment("C-2", "2026-11-30 12:00:00", "<p>تم التواصل مع العميل</p>"),
            comment("C-1", "2026-11-29 09:00:00", "<p>نتيجة المتابعة:</p><p>تم</p>", email=None, owner="left@example.com", by="موظف سابق"),
            # Written before the account's address was changed: the owner followed the change.
            comment("C-0", "2026-11-28 09:00:00", "<p>قديم</p>", email="khaled.old@example.com", owner="khaled@example.com", by="خالد"),
        ])
        reference = document()

        result = module.reference_comments(reference)

        self.assertEqual(reference.checks, ["read"])
        doctype, query = fake_frappe.queries[0]
        self.assertEqual(doctype, "Comment")
        # Only written comments: stage changes, assignments and attachments stay in the document.
        self.assertEqual(query["filters"], {
            "reference_doctype": "Material Request", "reference_name": "MREQ-1", "comment_type": "Comment",
        })
        self.assertEqual(query["order_by"], "creation desc, name desc")
        self.assertEqual(result["comments_has_more"], False)
        self.assertEqual(
            [(c["name"], c["author"], c["author_name"], c["content"]) for c in result["comments"]],
            [
                ("C-3", "sara@example.com", "سارة", "@خالد للاعتماد\nشكرًا"),
                ("C-2", "khaled@example.com", "خالد عبدالجابر", "تم التواصل مع العميل"),
                # No such user any more: the name written with the comment stands.
                ("C-1", "left@example.com", "موظف سابق", "نتيجة المتابعة:\nتم"),
                # The account that wrote it, under the name it carries now, as the document's form shows it.
                ("C-0", "khaled@example.com", "خالد عبدالجابر", "قديم"),
            ],
        )
        self.assertEqual(result["comments"][0]["creation"], "2026-11-30 14:41:00")
        self.assertEqual({c["content_format"] for c in result["comments"]}, {"plain_text"})
        self.assertEqual({c["images"] for c in result["comments"]}, {0})
        # Names are read once for all the authors.
        users = [query for doctype, query in fake_frappe.queries if doctype == "User"]
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0]["filters"], {"name": ["in", ["khaled@example.com", "left@example.com", "sara@example.com"]]})

    def test_an_author_with_no_name_anywhere_is_shown_by_account(self):
        module, _ = comment_service([comment("C-1", "2026-11-29 09:00:00", "<p>نص</p>", email="x@example.com", by="")])

        self.assertEqual(module.reference_comments(document())["comments"][0]["author_name"], "x@example.com")

    def test_a_comment_without_an_owner_falls_back_to_the_address_stored_with_it(self):
        row = comment("C-1", "2026-11-29 09:00:00", "<p>نص</p>", email="sara@example.com")
        row["owner"] = None
        module, _ = comment_service([row])

        self.assertEqual(
            [(c["author"], c["author_name"]) for c in module.reference_comments(document())["comments"]],
            [("sara@example.com", "سارة")],
        )

    def test_a_picture_in_a_comment_is_counted_since_it_leaves_no_text(self):
        picture = '<img src="/private/files/photo.jpg">'
        module, _ = comment_service([
            comment("C-2", "2026-11-30 12:00:00", f"<p>المقاس كما في الصورة</p><p>{picture}{picture}</p>"),
            comment("C-1", "2026-11-29 09:00:00", f'<div class="ql-editor read-mode"><p>{picture}</p></div>'),
        ])

        self.assertEqual(
            [(c["content"], c["images"]) for c in module.reference_comments(document())["comments"]],
            [("المقاس كما في الصورة", 2), ("", 1)],
        )

    def test_reading_the_document_is_required_before_anything_is_queried(self):
        module, fake_frappe = comment_service([comment("C-1", "2026-11-29 09:00:00", "<p>سري</p>")])

        with self.assertRaises(PermissionError):
            module.reference_comments(document(denied=True))

        self.assertEqual(fake_frappe.queries, [])

    def test_a_document_without_comments_asks_for_no_names(self):
        module, fake_frappe = comment_service([])

        self.assertEqual(module.reference_comments(document()), {"comments": [], "comments_has_more": False})
        self.assertEqual([doctype for doctype, _ in fake_frappe.queries], ["Comment"])

    def test_an_unusually_long_history_is_bounded_and_says_so(self):
        rows = [comment(f"C-{index}", f"2026-11-{30 - index % 28:02d} 10:00:00", "<p>نص</p>") for index in range(8)]
        module, fake_frappe = comment_service(rows)

        result = module.reference_comments(document(), limit=5)

        self.assertEqual(len(result["comments"]), 5)
        self.assertTrue(result["comments_has_more"])
        self.assertEqual(fake_frappe.queries[0][1]["limit_page_length"], 6)
        self.assertEqual(module.REFERENCE_COMMENT_LIMIT, 200)


class DetailCarriesCommentsTestCase(unittest.TestCase):
    def test_followup_detail_carries_the_comments_of_its_document(self):
        module, fake_frappe = comment_service([comment("C-1", "2026-11-29 09:00:00", "<p>نص</p>")])
        reference = document()
        todo = FakeFrappeDict(name="TODO-1", status="Open", reference_type="Material Request", reference_name="MREQ-1",
                              allocated_to="employee@example.com", date="2026-12-01")
        todo.has_permission = lambda permission: True
        reference.has_permission = lambda permission: True
        module._get_owned_todo = lambda name, **kwargs: todo
        module._get_reference_doc = lambda row, permission_type="read": reference
        module._serialize_todo = lambda row: {"name": row.name}
        module._reference_summary = lambda doc: {"name": doc.name}
        module._get_timeline = lambda doc: []

        detail = module.get_followup_detail("TODO-1")

        self.assertEqual([c["name"] for c in detail["comments"]], ["C-1"])
        self.assertEqual(detail["comments_has_more"], False)
        # The mixed history is still sent for a page that was open before the update.
        self.assertEqual(detail["timeline"], [])

    def test_message_detail_marks_the_comments_that_mentioned_the_employee(self):
        module, fake_frappe = load_mention_service([mention_thread("THREAD-1", reference_name="SO-1")])
        thread = FakeFrappeDict(mention_thread("THREAD-1", reference_name="SO-1"))
        reference = SimpleNamespace(doctype="Sales Order", name="SO-1", check_permission=lambda permission: None)
        module._get_owned_thread = lambda name, **kwargs: thread
        fake_frappe.get_doc = lambda doctype, name: reference
        events = [
            FakeFrappeDict(event_key="k1", event_type="Mention", comment="C-1", mentioned_at="2026-11-29 09:00:00"),
            FakeFrappeDict(event_key="k2", event_type="Reply", comment="C-2", mentioned_at="2026-11-29 10:00:00"),
            # The same comment, edited: one more event, still one comment.
            FakeFrappeDict(event_key="k3", event_type="Mention", comment="C-3", mentioned_at="2026-11-30 14:19:00"),
            FakeFrappeDict(event_key="k4", event_type="Mention", comment="C-3", mentioned_at="2026-11-30 14:41:00"),
            FakeFrappeDict(event_key="k5", event_type="Converted", comment=None, mentioned_at="2026-11-30 15:00:00"),
        ]
        fake_frappe.get_all = lambda doctype, **kwargs: events if doctype == module.EVENT_DOCTYPE else []
        module._followup_summary = lambda row: None
        module.followup_service.reference_comments = lambda doc: {
            "comments": [{"name": name} for name in ("C-4", "C-3", "C-2", "C-1", "C-0")],
            "comments_has_more": False,
        }

        detail = module.get_mention_detail("THREAD-1")

        self.assertEqual(
            [(c["name"], c["mentioned"]) for c in detail["comments"]],
            [("C-4", False), ("C-3", True), ("C-2", False), ("C-1", True), ("C-0", False)],
        )
        self.assertEqual(detail["comments_has_more"], False)
        self.assertEqual(len(detail["messages"]), 4, "the conversation's own events are still sent")


if __name__ == "__main__":
    unittest.main()
