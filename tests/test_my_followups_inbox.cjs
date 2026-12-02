// The inbox of My Followups: what a card shows, the order of a conversation's
// detail with the document's comments, and a conversation that waits for a decision
// while its follow-up is open.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const assetPath = path.join(__dirname, "..", "namar_custom", "namar_custom", "page", "my_followups", "my_followups.js");
const source = fs.readFileSync(assetPath, "utf8");
const css = fs.readFileSync(path.join(path.dirname(assetPath), "my_followups.css"), "utf8");
const alerts = [];
const context = {
  console, Date, Promise, URL, URLSearchParams, Intl,
  __: (text, args) => args ? text.replace(/\{(\d+)\}/g, (_, index) => args[index]) : text,
  $: () => ({ trigger: () => {}, on: () => {} }),
  frappe: {
    pages: { "my-followups": {} },
    show_alert: (options) => alerts.push(options),
    utils: {
      escape_html: (value) => String(value).replace(/[&<>"]/g, (character) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;",
      })[character]),
      unescape_html: (value) => String(value),
    },
  },
  window: { location: { href: "https://test.example.com/app/my-followups", search: "" } },
};
vm.runInNewContext(`${source}\nglobalThis.Page = NamarMyFollowups;`, context, { filename: assetPath });

function makePage() {
  const page = Object.create(context.Page.prototype);
  page.state = { source: "mentions", bucket: "open", selected_name: "THREAD-1", detail: null, items: [], counts: {} };
  page.html = "";
  page.$detail = { html: (value) => { page.html = value; } };
  page.icon = (name) => `<i data-icon="${name}"></i>`;
  page.mention_avatar = () => "";
  page.user_display = (user) => user || "";
  page.init_mention_reply_editor = () => { page.editor_started = true; };
  return page;
}

const message = (comment, at, text, extra = {}) => ({
  event_key: `event-${comment}-${at}`, event_type: "Mention", comment, mentioned_at: `2026-11-30 ${at}:00`,
  from_user: "khaled@example.com", from_user_name: "خالد", content_plain: text, ...extra,
});

const comment = (name, at, content, author_name, extra = {}) => ({
  name, author: `${name}@example.com`, author_name, creation: `2026-11-30 ${at}:00`, content, ...extra,
});

function detail(extra = {}) {
  return {
    name: "THREAD-1", status: "Open", reference_doctype: "Material Request", reference_name: "MREQ-13345",
    reference_title: "مؤسسة مفتاح الباب", latest_comment: "C-2", last_event_key: "event-C-2-14:41",
    messages: [
      message("C-1", "10:00", "رسالة قديمة"),
      message("C-2", "14:19", "السؤال، النسخة الأولى"),
      message("R-1", "14:25", "ردّي على السؤال", { event_type: "Reply", from_user_name: "أنا" }),
      message("C-2", "14:41", "السؤال، النسخة الأخيرة"),
    ],
    // Everything written on the document, newest first; each comment once, as it reads now.
    comments: [
      comment("C-3", "15:10", "رد من زميلة بعد السؤال", "سارة"),
      comment("R-1", "14:25", "ردّي على السؤال", "أنا"),
      comment("C-2", "14:19", "السؤال، النسخة الأخيرة", "خالد", { mentioned: true }),
      comment("C-1", "10:00", "رسالة قديمة", "خالد", { mentioned: true }),
      comment("C-0", "09:00", "تعليق لم يُذكر فيه الموظف", "عمر"),
    ],
    permissions: { can_reply: true, can_close: true, can_reopen: false, can_convert: true },
    ...extra,
  };
}

function render(extra) {
  const page = makePage();
  page.state.detail = detail(extra);
  page.render_mention_detail();
  return page;
}

const position = (html, text) => {
  const index = html.indexOf(text);
  assert.notEqual(index, -1, `missing: ${text}`);
  return index;
};

// --- the card -----------------------------------------------------------
{
  const page = makePage();
  const html = page.render_mention_queue_item({
    name: "THREAD-1", status: "Open", unread: 1, mention_count: 4,
    reference_doctype: "Material Request", reference_name: "MREQ-13345", reference_title: "مؤسسة مفتاح الباب",
    latest_from_user_name: "خالد", latest_preview_plain: "ما سبب إدخال المقاسات بصورة خاطئة؟",
    latest_mentioned_at: "2026-11-30 14:41:00",
  });
  assert.match(html, /<strong>MREQ-13345<\/strong>/, "the document number is on the card");
  assert.match(html, /class="mf-mention-reference-title">مؤسسة مفتاح الباب</);
  assert.match(html, /class="mf-mention-preview">ما سبب إدخال المقاسات بصورة خاطئة؟</);
  assert.doesNotMatch(html, /mf-mention-subject|ذكرك في تعليق/, "the constant subject line is gone");
  assert.doesNotMatch(html, /Material Request/, "the DocType label gave way to the number");
  assert.match(html, /class="mf-mention-count">4 رسائل</);
  assert.match(html, /aria-label="[^"]*MREQ-13345 · مؤسسة مفتاح الباب"/);
  assert.match(html, /is-unread/);

  // A document whose title is its own name shows the number once.
  const plain = page.render_mention_queue_item({
    name: "THREAD-2", status: "Converted", reference_name: "SO-1", reference_title: "SO-1", mention_count: 1,
  });
  assert.equal(plain.match(/SO-1/g).length, 2, "once on the card and once for screen readers");
  assert.doesNotMatch(plain, /mf-mention-reference-title|mf-mention-count/);
  assert.match(plain, /mf-mention-status is-converted/);
}

// --- the detail ---------------------------------------------------------
{
  const page = render();
  const html = page.html;
  // The message that brought the conversation here leads, in its latest version.
  const latest = position(html, "السؤال، النسخة الأخيرة");
  const reply = position(html, 'class="mf-section mf-mention-reply-section"');
  const heading = position(html, "تعليقات المستند");
  assert.ok(latest < reply && reply < heading, "message, then the reply box, then the document's comments");
  assert.match(html, /<div class="mf-mention-message is-current">/);
  assert.doesNotMatch(html, /الرسائل السابقة/);
  // Then everything written on the document, in its sequence, whoever wrote it.
  const section = html.slice(heading);
  const order = ["رد من زميلة بعد السؤال", "ردّي على السؤال", "السؤال، النسخة الأخيرة", "رسالة قديمة", "تعليق لم يُذكر فيه الموظف"]
    .map((text) => position(section, text));
  assert.deepEqual([...order].sort((a, b) => a - b), order, "newest first");
  assert.equal(section.match(/class="mf-mention-message /g).length, 5, "each comment once");
  assert.doesNotMatch(html, /النسخة الأولى/, "an edited comment is one comment, as it reads now");
  assert.match(html, /class="mf-thread-count">5 تعليقات</);
  assert.match(section, /<strong>عمر<\/strong>/, "a comment that did not mention the employee names its author too");
  assert.match(section, /<time datetime="2026-11-30 15:10:00">/);
  // The comments that mentioned the employee are marked, and only those.
  assert.equal(section.match(/class="mf-mention-message is-mention"/g).length, 2);
  assert.equal(html.match(/ذكرك هنا/g).length, 3, "the leading message and the two comments that mentioned the employee");
  assert.doesNotMatch(section, /is-current/);
  // Replying is the primary action; closing and converting are secondary.
  assert.match(html, /class="mf-action-btn is-primary mf-mention-reply">/);
  assert.match(html, /class="mf-action-btn is-secondary mf-mention-convert">/);
  assert.match(html, /class="mf-action-btn is-secondary mf-mention-close">/);
  assert.equal(html.match(/is-primary/g).length, 1);
  assert.match(html, /data-icon="reply"/, "an icon that exists in the framework's set");
  // The reference bar names the document by number first.
  assert.match(html, /mf-reference-summary is-split/);
  assert.ok(position(html, "<strong>MREQ-13345</strong>") < position(html, 'class="mf-reference-title">مؤسسة مفتاح الباب'));
  assert.doesNotMatch(html, /mf-read-pill|mf-mention-hero/);
  assert.equal(page.editor_started, true);
}

// Which message leads.
{
  const page = makePage();
  const entries = detail().messages;
  assert.equal(page.latest_mention_index(entries, { latest_comment: "C-2" }), 3, "the last version of the latest comment");
  assert.equal(page.latest_mention_index(entries.slice(0, 3), { latest_comment: "" }), 1, "never the employee's own reply");
  assert.equal(page.latest_mention_index([], {}), -1);
  assert.equal(page.messages_label(1), "رسالة واحدة");
  assert.equal(page.messages_label(2), "رسالتان");
  assert.equal(page.messages_label(11), "11 رسائل");
}

// The only comment is the message above: it is not repeated. No reply box when the conversation is closed.
{
  const lone = [comment("C-2", "14:41", "رسالة وحيدة", "خالد", { mentioned: true })];
  const single = render({ messages: [message("C-2", "14:41", "رسالة وحيدة")], comments: lone }).html;
  assert.doesNotMatch(single, /تعليقات المستند|mf-comments-section/);
  assert.equal(single.match(/رسالة وحيدة/g).length, 1);
  assert.doesNotMatch(render({ comments: [] }).html, /تعليقات المستند/);
  // A lone comment that is not the message above is still shown.
  const other = render({ messages: [message("C-2", "14:41", "رسالة وحيدة")], comments: [comment("C-9", "16:00", "تعليق آخر", "عمر")] }).html;
  assert.match(other, /class="mf-thread-count">تعليق واحد</);
  // An unusually long history says that it is the newest part.
  const long = render({ comments_has_more: true }).html;
  assert.match(long, /class="mf-thread-count">أحدث 5</);
  assert.match(long, /التعليقات الأقدم في المستند نفسه\./);
  // Text is shown as text.
  const hostile = render({ comments: [comment("C-9", "16:00", "<img src=x onerror=alert(1)>", "<b>عمر</b>")] }).html;
  assert.doesNotMatch(hostile, /<img|<b>عمر/);
  assert.match(hostile, /&lt;img src=x onerror=alert\(1\)&gt;/);
  const page = makePage();
  assert.deepEqual(
    [1, 2, 3, 10, 11, 200].map((count) => page.comments_label(count)),
    ["تعليق واحد", "تعليقان", "3 تعليقات", "10 تعليقات", "11 تعليقًا", "200 تعليقًا"]
  );
  // Arabic text reads from the right whatever it opens with; Latin text from the left; no letters: the page decides.
  assert.deepEqual(
    ["@Administrator\nتم التأكيد مع العميل", "MREQ-05600 جاهز للتسليم", "تم", "Customer confirmed. OK", "https://example.com/a", "12345 - 6", ""]
      .map((text) => page.text_direction_attr(text)),
    [' dir="rtl"', ' dir="rtl"', ' dir="rtl"', ' dir="ltr"', ' dir="ltr"', "", ""]
  );
  const directed = render({ comments: [
    comment("C-9", "16:00", "@Administrator\nتم التأكيد", "عمر"),
    comment("C-8", "15:00", "Customer confirmed", "عمر"),
    comment("C-7", "14:00", "", "عمر"),
  ] }).html;
  assert.match(directed, /<p dir="rtl">@Administrator\nتم التأكيد<\/p>/);
  assert.match(directed, /<p dir="ltr">Customer confirmed<\/p>/);
  assert.match(directed, /<p>تعليق بلا نص<\/p>/, "the placeholder is the page's own text and follows the page");
  assert.doesNotMatch(directed, /dir="auto"/);
  // A picture leaves no text: the comment says it is there, in the document.
  const pictured = render({ comments: [
    comment("C-9", "16:00", "", "عمر", { images: 1 }),
    comment("C-8", "15:00", "المقاس كما في الصورة", "عمر", { images: 3 }),
    comment("C-7", "14:00", "", "عمر"),
  ] }).html;
  assert.equal(pictured.match(/class="mf-comment-pictures"/g).length, 2);
  assert.match(pictured, /صورة مرفقة، تُعرض في المستند/);
  assert.match(pictured, /المقاس كما في الصورة<\/p>\s*<p class="mf-comment-pictures">[\s\S]*?3 صور مرفقة، تُعرض في المستند/);
  assert.equal(pictured.match(/تعليق بلا نص/g).length, 1, "only the comment with neither text nor picture");
  assert.deepEqual(
    [0, 1, 2, 3, 10, 11].map((count) => page.pictures_label(count)),
    ["", "صورة مرفقة، تُعرض في المستند", "صورتان مرفقتان، تُعرض في المستند", "3 صور مرفقة، تُعرض في المستند",
      "10 صور مرفقة، تُعرض في المستند", "11 صورة مرفقة، تُعرض في المستند"]
  );
  const closed = render({
    status: "Closed", permissions: { can_reply: false, can_close: false, can_reopen: true, can_convert: false },
  });
  assert.doesNotMatch(closed.html, /mf-mention-reply-section|is-primary/);
  assert.match(closed.html, /mf-mention-reopen/);
  assert.equal(closed.editor_started, undefined);
  assert.match(render({ messages: [] }).html, /لا توجد رسائل سياق متاحة/);
}

// --- a waiting message whose follow-up is still open -------------------------
{
  const html = render({
    converted_to_todo: "TODO-OLD",
    followup: { name: "TODO-7", status: "Open", date: "2026-12-05" },
    permissions: { can_reply: true, can_close: true, can_reopen: false, can_convert: false },
  }).html;
  assert.match(html, /لها متابعة مفتوحة/);
  assert.match(html, /الاستحقاق/);
  assert.match(html, /data-todo-name="TODO-7"/);
  assert.match(html, /إرجاع إلى المتابعة/);
  assert.match(html, /إرسال وإرجاع للمتابعة/);
  assert.doesNotMatch(html, /mf-mention-convert|إغلاق الرسالة|إرسال وإغلاق/);

  // A follow-up that is no longer open changes nothing: the message can be closed or converted.
  const done = render({ followup: { name: "TODO-7", status: "Closed", date: "2026-12-05" } }).html;
  assert.match(done, /إغلاق الرسالة/);
  assert.match(done, /mf-mention-convert/);
  assert.doesNotMatch(done, /لها متابعة مفتوحة/);

  // In follow-up: the card shows when it is due.
  const following = render({
    status: "Converted", converted_to_todo: "TODO-7", followup: { name: "TODO-7", status: "Open", date: "2026-12-05" },
    permissions: { can_reply: true, can_close: false, can_reopen: false, can_convert: false },
  }).html;
  assert.match(following, /<strong>قيد المتابعة<\/strong>/);
  assert.match(following, /الاستحقاق/);
}

// The confirmation tells the employee where the message went.
async function messages() {
  for (const [status, expected] of [["Converted", "أُعيدت الرسالة إلى المتابعة"], ["Closed", "تم إغلاق الرسالة"]]) {
    const page = makePage();
    alerts.length = 0;
    page.state.detail = detail();
    page.set_action_busy = () => {};
    page.sync_url_state = () => {};
    page.show_mobile_queue = () => {};
    page.render_filters = () => {};
    page.load_list = async () => {};
    page.selected_by_source = { mentions: "THREAD-1" };
    const calls = [];
    page.call = async (method, args) => { calls.push({ method, args }); return { mention: { status } }; };
    await page.close_mention();
    assert.equal(calls[0].method, "close_mention");
    assert.equal(calls[0].args.expected_last_event_key, "event-C-2-14:41");
    assert.equal(alerts[0].message, expected);
  }
  const page = makePage();
  assert.equal(page.returned_to_followup({ mention: { status: "Converted" } }), true);
  assert.equal(page.returned_to_followup({}), false);
}

// --- styles the layout relies on -------------------------------------------
{
  assert.doesNotMatch(css, /\.mf-mention-subject|\.mf-mention-hero/);
  assert.match(css, /\n\.mf-mention-item \{[^}]*min-height: 0;/, "a card is as tall as its content");
  assert.match(css, /\.mf-mention-reference strong \{[^}]*direction: ltr;/, "a document number reads left to right");
  assert.match(css, /\.mf-reference-summary\.is-split \{\s*display: contents;/);
}

messages().then(() => console.log("inbox tests passed")).catch((error) => { console.error(error); process.exit(1); });
