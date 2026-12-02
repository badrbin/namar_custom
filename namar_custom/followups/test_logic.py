from __future__ import annotations

import time
import unittest
from datetime import date, datetime

from namar_custom.followups.logic import (
    MAX_PAGE_LENGTH,
    assignment_args,
    classify_followup,
    exact_close_args,
    followup_group,
    normalize_bucket,
    normalize_date,
    normalize_priority,
    normalize_priority_filter,
    open_followup_counts,
    order_open_followups,
    page_window,
    pagination,
    image_count,
    plain_multiline,
    plain_text,
    search_key,
    timeline_comment,
    timeline_target,
    todo_filters,
    validate_owned_todo,
)


class FollowupsLogicTestCase(unittest.TestCase):
    def test_page_window_is_bounded_and_fetches_sentinel_row(self):
        self.assertEqual(page_window("10", "500"), (10, MAX_PAGE_LENGTH, MAX_PAGE_LENGTH + 1))
        self.assertEqual(page_window("bad", "bad"), (0, 50, 51))
        self.assertEqual(page_window(-1, 20), (0, 20, 21))

    def test_buckets_are_normalized_and_rejected(self):
        self.assertEqual(normalize_bucket(" TODAY "), "today")
        self.assertEqual(normalize_bucket(""), "all")
        with self.assertRaises(ValueError):
            normalize_bucket("archived")

    def test_todo_filters_always_scope_allocated_to_current_user(self):
        expected_user = "employee@example.com"
        self.assertEqual(
            todo_filters("all", expected_user, "2026-08-16"),
            {"allocated_to": expected_user, "status": "Open"},
        )
        # Overdue means recently overdue; older than 30 days is the stale group.
        self.assertEqual(
            todo_filters("overdue", expected_user, "2026-08-16")["date"],
            ["between", ["2026-07-17", "2026-08-15"]],
        )
        self.assertEqual(
            todo_filters("stale", expected_user, "2026-08-16")["date"],
            ["<", "2026-07-17"],
        )
        self.assertEqual(
            todo_filters("today", expected_user, "2026-08-16")["date"],
            "2026-08-16",
        )
        self.assertEqual(
            todo_filters("upcoming", expected_user, "2026-08-16")["date"],
            [">", "2026-08-16"],
        )
        self.assertEqual(
            todo_filters("recent", expected_user, "2026-08-16"),
            {"allocated_to": expected_user, "status": "Closed"},
        )

    def test_followup_groups_split_overdue_at_thirty_days(self):
        today = "2026-12-01"
        self.assertEqual(followup_group("2026-12-01", today), "today")
        self.assertEqual(followup_group(date(2026, 12, 2), today), "upcoming")
        self.assertEqual(followup_group("2026-11-30", today), "overdue")
        self.assertEqual(followup_group("2026-11-01", today), "overdue")
        self.assertEqual(followup_group("2026-10-31", today), "stale")
        self.assertEqual(followup_group(None, today), "undated")
        self.assertEqual(followup_group("", today), "undated")

    def test_open_counts_keep_stale_out_of_the_working_list(self):
        rows = [{"date": value} for value in ("2026-12-01", "2026-11-30", "2026-10-01", "2026-12-05", None)]
        self.assertEqual(
            open_followup_counts(rows, "2026-12-01"),
            {"all": 4, "overdue": 1, "today": 1, "upcoming": 1, "stale": 1, "open": 5},
        )
        self.assertEqual(
            open_followup_counts([], "2026-12-01"),
            {"all": 0, "overdue": 0, "today": 0, "upcoming": 0, "stale": 0, "open": 0},
        )

    def test_working_order_is_today_then_latest_overdue_then_next(self):
        rows = [
            {"name": "old", "date": "2026-10-01", "modified": "1"},
            {"name": "later", "date": "2026-12-20", "modified": "2"},
            {"name": "week-ago", "date": "2026-11-24", "modified": "3"},
            {"name": "today-first-touched", "date": "2026-12-01", "modified": "4"},
            {"name": "yesterday", "date": "2026-11-30", "modified": "5"},
            {"name": "today-last-touched", "date": "2026-12-01", "modified": "6"},
            {"name": "tomorrow", "date": "2026-12-02", "modified": "7"},
            {"name": "undated", "date": None, "modified": "8"},
        ]

        def names(bucket):
            return [row["name"] for row in order_open_followups(rows, bucket, "2026-12-01")]

        self.assertEqual(
            names("all"),
            ["today-last-touched", "today-first-touched", "yesterday", "week-ago", "tomorrow", "later", "undated"],
        )
        self.assertEqual(names("overdue"), ["yesterday", "week-ago"])
        self.assertEqual(names("stale"), ["old"])
        self.assertEqual(names("open")[-1], "old")
        with self.assertRaises(ValueError):
            order_open_followups(rows, "recent", "2026-12-01")

    def test_followup_classification(self):
        today = "2026-08-16"
        self.assertEqual(classify_followup("Open", "2026-08-15", today), "overdue")
        self.assertEqual(classify_followup("Open", today, today), "today")
        self.assertEqual(classify_followup("Open", "2026-08-17", today), "upcoming")
        self.assertEqual(classify_followup("Open", None, today), "open")
        self.assertEqual(classify_followup("Closed", today, today), "recent")
        self.assertEqual(classify_followup("Cancelled", today, today), "other")

    def test_normalize_date_accepts_date_objects_and_rejects_invalid_values(self):
        self.assertEqual(normalize_date(date(2026, 8, 16)), "2026-08-16")
        self.assertEqual(normalize_date(datetime(2026, 8, 16, 10, 30)), "2026-08-16")
        with self.assertRaises(ValueError):
            normalize_date("16/08/2026")
        with self.assertRaises(ValueError):
            normalize_date("2026-08-16-extra")

    def test_priority_validation(self):
        self.assertEqual(normalize_priority(None), "Medium")
        self.assertEqual(normalize_priority("High"), "High")
        self.assertEqual(normalize_priority_filter(None), "")
        self.assertEqual(normalize_priority_filter(" Low "), "Low")
        with self.assertRaises(ValueError):
            normalize_priority("Urgent")
        with self.assertRaises(ValueError):
            normalize_priority_filter("Urgent")

    def test_todo_filters_apply_optional_priority_without_weakening_ownership(self):
        filters = todo_filters(
            "today",
            "employee@example.com",
            "2026-08-16",
            "High",
        )
        self.assertEqual(filters["allocated_to"], "employee@example.com")
        self.assertEqual(filters["priority"], "High")
        self.assertEqual(filters["date"], "2026-08-16")

    def test_owned_todo_requires_exact_assignee_and_open_status_for_mutations(self):
        todo = {"allocated_to": "employee@example.com", "status": "Open"}
        validate_owned_todo(todo, "employee@example.com", require_open=True)
        with self.assertRaises(PermissionError):
            validate_owned_todo(todo, "other@example.com", require_open=True)
        with self.assertRaises(ValueError):
            validate_owned_todo(
                {**todo, "status": "Closed"},
                "employee@example.com",
                require_open=True,
            )

    def test_exact_close_args_identify_todo_not_just_shared_reference(self):
        first = {
            "name": "TODO-1",
            "reference_type": "Material Request",
            "reference_name": "MREQ-1",
            "allocated_to": "employee@example.com",
        }
        second = {**first, "name": "TODO-2"}
        first_args = exact_close_args(first)
        second_args = exact_close_args(second)

        self.assertEqual(first_args["todo"], "TODO-1")
        self.assertEqual(second_args["todo"], "TODO-2")
        self.assertEqual(first_args["name"], second_args["name"])
        self.assertFalse(first_args["ignore_permissions"])

    def test_assignment_args_are_validated_and_use_one_explicit_assignee(self):
        args = assignment_args(
            reference_type="Material Request",
            reference_name="MREQ-1",
            description="اتصل بالعميل",
            due_date="2026-08-20",
            priority="High",
            allocated_to="employee@example.com",
            assigned_by="manager@example.com",
        )
        self.assertEqual(args["assign_to"], '["employee@example.com"]')
        self.assertEqual(args["date"], "2026-08-20")
        self.assertEqual(args["priority"], "High")

    def test_timeline_comment_escapes_html_and_preserves_line_breaks(self):
        comment = timeline_comment("نتيجة المتابعة", "تم <script>x</script>\nبنجاح", 4000)
        self.assertNotIn("<script>", comment)
        self.assertIn("&lt;script&gt;", comment)
        self.assertIn("<br>", comment)

    def test_plain_text_removes_markup_and_decodes_entities(self):
        self.assertEqual(
            plain_text("<p>اتصال &amp; متابعة</p><script>alert(1)</script>"),
            "اتصال & متابعة alert(1)",
        )

    def test_plain_text_strips_ordinary_markup(self):
        profile = "https://erp.example.com/app/user-profile/user@example.com"
        cases = {
            '<div class="ql-editor read-mode"><p>تم <strong>التركيب</strong><br>اليوم</p></div>': (
                "تم التركيب اليوم"
            ),
            "<p><strong>نتيجة المتابعة:</strong></p><p>تم &lt;الاتصال&gt;<br>بنجاح</p>": (
                "نتيجة المتابعة: تم <الاتصال> بنجاح"
            ),
            "Added <a href='/private/files/Ahmed%27s%20order.pdf' target='_blank'>Ahmed's order.pdf</a>": (
                "Added Ahmed's order.pdf"
            ),
            '<p style="color: red; font-family: \'Arial\'">سطر أول</p>\n<p>سطر ثانٍ</p>': (
                "سطر أول سطر ثانٍ"
            ),
            "<!-- ملاحظة داخلية -->نص ظاهر": "نص ظاهر",
            "المقاس أقل من 90 &amp; أكبر من 80": "المقاس أقل من 90 & أكبر من 80",
            # The mention as browsers save it now: ">" inside data-value is escaped.
            (
                '<p><span class="mention" data-id="user@example.com" '
                f'data-value="&lt;a href=&quot;{profile}&quot; target=&quot;_blank&quot;&gt;Full Name" '
                f'data-denotation-char="@" data-is-group="false" data-link="{profile}">'
                '<span contenteditable="false"><span class="ql-mention-denotation-char">@</span>'
                f'<a href="{profile}" target="_blank">Full Name</a></span></span> راجع الطلب</p>'
            ): "@ Full Name راجع الطلب",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(plain_text(value), expected)
        self.assertEqual(plain_text("<p>نص طويل للاختبار</p>", 7), "نص طويل")
        self.assertEqual(plain_text(None), "")

    def test_plain_text_removes_mention_whose_attribute_holds_unescaped_gt(self):
        # Copied from a saved comment, with the names replaced. The editor wraps the
        # mention in U+FEFF, which plain_text leaves as it is.
        profile = "https://erp.example.com/app/user-profile/user@example.com"
        data_value = f'data-value="&lt;a href=&quot;{profile}&quot; target=&quot;_blank&quot;>Full Name"'
        shown = (
            '\ufeff<span contenteditable="false"><span class="ql-mention-denotation-char">@</span>'
            f'<a href="{profile}" target="_blank">Full Name</a></span>\ufeff</span>'
        )
        opening_tags = {
            "data-value between the other attributes": (
                f'<span class="mention" data-id="user@example.com" {data_value} '
                f'data-denotation-char="@" data-is-group="false" data-link="{profile}">'
            ),
            "data-value last": (
                '<span class="mention" data-denotation-char="@" data-id="user@example.com" '
                f'data-is-group="false" data-link="{profile}" {data_value}>'
            ),
        }
        for label, opening_tag in opening_tags.items():
            with self.subTest(label):
                comment = f'<div class="ql-editor read-mode"><p>{opening_tag}{shown} راجع الطلب</p></div>'
                self.assertEqual(plain_text(comment), "\ufeff @ Full Name \ufeff راجع الطلب")

        first, second = opening_tags.values()
        two_mentions = f"<p>{first}{shown} و{second}{shown} للمتابعة</p>"
        self.assertEqual(
            plain_text(two_mentions),
            "\ufeff @ Full Name \ufeff و \ufeff @ Full Name \ufeff للمتابعة",
        )

    def test_plain_text_keeps_tag_whole_when_quoted_attribute_holds_gt(self):
        cases = {
            '<a title="x > y" href="#">رابط</a> بعده': "رابط بعده",
            "<a title='x > y' href='#'>رابط</a> بعده": "رابط بعده",
            """<a title='قال "x > y"'>رابط</a> بعده""": "رابط بعده",
            """<a title="it's > that">رابط</a> بعده""": "رابط بعده",
            '<a title="<b>x</b> > y">رابط</a> بعده': "رابط بعده",
            '<img alt="a > b\nc > d"> صورة': "صورة",
            '<a title="x > y">أول</a> ثم <a title="z > w">ثانٍ</a>': "أول ثم ثانٍ",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(plain_text(value), expected)

    def test_plain_text_leaves_text_after_unclosed_angle_bracket(self):
        cases = {
            "الكمية < 5 والباقي لاحقًا": "الكمية < 5 والباقي لاحقًا",
            'الكمية < 5 للباب 36" والباقي لاحقًا': 'الكمية < 5 للباب 36" والباقي لاحقًا',
            "الكمية < 5 للباب 36' والباقي لاحقًا": "الكمية < 5 للباب 36' والباقي لاحقًا",
            "الكمية < 5 والباقي <b>لاحقًا</b>": "الكمية < 5 والباقي لاحقًا",
            '<p>الكمية < 5 للباب 36" والباقي</p> ثم <b>تم</b>': 'الكمية < 5 للباب 36" والباقي ثم تم',
            '<p>نص</p> <a href="https://example.com': 'نص <a href="https://example.com',
            "نص ينتهي بـ <": "نص ينتهي بـ <",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(plain_text(value), expected)

    def test_plain_text_ends_tag_at_first_gt_when_its_quotes_do_not_pair(self):
        cases = {
            '<p title="بلا إغلاق>نص</p> بعده': "نص بعده",
            "<!-- don't -->نص ظاهر": "نص ظاهر",
            "<!-- don't --><p>it's here</p>": "it's here",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(plain_text(value), expected)

    def test_plain_text_scans_long_runs_of_angle_brackets_once(self):
        # A scan that starts again at every "<" and runs to the end of the text
        # needs many seconds at this size; one pass needs milliseconds.
        run = "<" * 200_000
        started = time.perf_counter()
        self.assertEqual(plain_text(run), run)
        self.assertEqual(plain_text(run + '">'), run[:-1])
        self.assertLess(time.perf_counter() - started, 5)

    def test_plain_multiline_keeps_the_lines_of_a_comment(self):
        comment = (
            '<div class="ql-editor read-mode"><p>السطر الأول</p><p>السطر&nbsp;الثاني<br>تابع له</p>'
            "<ul><li>بند 1</li><li>بند 2</li></ul><p><br></p><p><br></p><p>الأخير</p></div>"
        )

        self.assertEqual(
            plain_multiline(comment),
            "السطر الأول\nالسطر الثاني\nتابع له\nبند 1\nبند 2\n\nالأخير",
        )
        self.assertEqual(plain_multiline("<table><tr><td>أ</td><td>ب</td></tr></table>"), "أ ب")
        self.assertEqual(plain_multiline(None), "")
        self.assertEqual(plain_multiline("<p>" + "س" * 50 + "</p>", 10), "س" * 10)
        # What an employee typed as text stays text; the page escapes it when it shows it.
        self.assertEqual(plain_multiline("<p>نص &lt;b&gt; حرفي</p><script>x()</script>"), "نص <b> حرفي\nx()")

    def test_plain_multiline_gives_an_empty_block_no_line(self):
        # As a reply sent from the page is stored: the mention, then the text between empty blocks.
        reply = (
            '<p><span class="mention" data-id="a@example.com" data-value="أحمد" data-is-group="false" '
            'data-denotation-char="@">@أحمد</span></p><p></p><p>تم التأكيد مع العميل</p><p></p>'
        )

        self.assertEqual(plain_multiline(reply), "@أحمد\nتم التأكيد مع العميل")
        self.assertEqual(plain_multiline('<div class="ql-editor"><P> </P><div><p></p></div></div><p>نص</p>'), "نص")
        # A line the writer left empty is still an empty line.
        self.assertEqual(plain_multiline("<p>أول</p><p><br></p><p>ثانٍ</p>"), "أول\n\nثانٍ")
        self.assertEqual(plain_multiline("<p>أول</p><p>&nbsp;</p><p>ثانٍ</p>"), "أول\n\nثانٍ")
        self.assertEqual(plain_multiline("<p>أول</p><p></p><p></p><p>ثانٍ</p>"), "أول\nثانٍ")

    def test_plain_multiline_stays_fast_on_long_runs_of_empty_or_unclosed_blocks(self):
        import time

        hostile = [
            "<p>" * 60_000,
            "<p></p>" * 60_000,
            "<div>" * 30_000 + "</div>" * 30_000,
            "<p " + " " * 200_000,
            ("<p>" + " " * 50) * 5_000,
        ]
        started = time.perf_counter()
        for value in hostile:
            plain_multiline(value)
        self.assertLess(time.perf_counter() - started, 2.0)

    def test_image_count_counts_the_pictures_of_a_comment(self):
        picture = '<img src="/private/files/photo.jpg" width="320">'

        self.assertEqual(image_count(f'<div class="ql-editor read-mode"><p>{picture}</p></div>'), 1)
        self.assertEqual(image_count(f"<p>المقاس كما في الصورة</p><p>{picture}<IMG src='/files/b.png'></p>"), 2)
        self.assertEqual(image_count("<p>نص بلا صور، وكلمة imgur ليست صورة</p>"), 0)
        self.assertEqual(image_count(None), 0)
        # A picture leaves no text behind: the count is what tells the reader it is there.
        self.assertEqual(plain_multiline(f"<p>{picture}</p>"), "")

    def test_plain_multiline_reads_a_mention_as_it_was_written(self):
        # As the framework stores an older mention: a link inside data-value, with ">" unescaped.
        mention = (
            '<div class="ql-editor read-mode"><p>للاعتماد <span class="mention" data-id="m@example.com" '
            'data-value="&lt;a href=&quot;https://erp.example.com/app/user-profile/m@example.com&quot; '
            'target=&quot;_blank&quot;>Mohamed Abu El Magd" data-denotation-char="@" data-is-group="false" '
            'data-link="https://erp.example.com/app/user-profile/m@example.com">\ufeff<span contenteditable="false">'
            '<span class="ql-mention-denotation-char">@</span>Mohamed Abu El Magd</span>\ufeff</span> اليوم</p></div>'
        )

        self.assertEqual(plain_multiline(mention), "للاعتماد @Mohamed Abu El Magd اليوم")

    def test_search_key_reads_a_name_the_way_people_type_it(self):
        # Each employee typed his own name: with or without hamza, teh marbuta or heh.
        self.assertEqual(search_key("أحمد"), search_key("احمد"))
        self.assertEqual(search_key("إبراهيم"), search_key("ابراهيم"))
        self.assertEqual(search_key("آمنة"), search_key("امنه"))
        self.assertEqual(search_key("أسامة"), search_key("اسامه"))
        self.assertEqual(search_key("مصطفى"), search_key("مصطفي"))
        self.assertEqual(search_key("رائد"), search_key("رايد"))
        self.assertEqual(search_key("مؤمن"), search_key("مومن"))
        self.assertEqual(search_key("مُحَمَّد"), search_key("محمد"))
        self.assertEqual(search_key("محـــمد"), search_key("محمد"))
        # The kaf and yeh of a Persian keyboard look the same on screen.
        self.assertEqual(search_key("ترکی"), search_key("تركي"))
        self.assertIn(search_key("احمد"), search_key("أحمد الشربيني"))

    def test_search_key_keeps_other_names_apart_and_ignores_case(self):
        self.assertNotEqual(search_key("أحمد"), search_key("حمد"))
        self.assertNotEqual(search_key("سعد"), search_key("سعيد"))
        self.assertEqual(search_key("  BADR Arroug "), "badr arroug")
        self.assertEqual(search_key(None), "")
        self.assertEqual(search_key(15), "15")

    def test_unlinked_todo_uses_its_own_timeline(self):
        self.assertEqual(
            timeline_target({"name": "TODO-STANDALONE"}),
            ("ToDo", "TODO-STANDALONE"),
        )
        self.assertEqual(
            timeline_target(
                {
                    "name": "TODO-LINKED",
                    "reference_type": "Material Request",
                    "reference_name": "MREQ-1",
                }
            ),
            ("Material Request", "MREQ-1"),
        )

    def test_pagination_removes_sentinel_row(self):
        result = pagination([1, 2, 3], 0, 2)
        self.assertEqual(result["items"], [1, 2])
        self.assertTrue(result["has_more"])
        self.assertEqual(result["next_start"], 2)


if __name__ == "__main__":
    unittest.main()
