// The follow-ups tab of My Followups: the working list and its old group, who asked
// for a follow-up, the optional result with ready replies, and one-tap dates.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const assetPath = path.join(__dirname, "..", "namar_custom", "namar_custom", "page", "my_followups", "my_followups.js");
const source = fs.readFileSync(assetPath, "utf8");
const css = fs.readFileSync(path.join(path.dirname(assetPath), "my_followups.css"), "utf8");

const TODAY = "2026-12-01";
const ME = "me@example.com";
const alerts = [];
const messages = [];
const dialogs = [];

// A stand-in for the few jQuery calls the page makes on elements it is handed.
function wrap(elements) {
  const list = Array.isArray(elements) ? elements : [elements];
  const api = {
    length: list.length,
    each: (callback) => { list.forEach((element, index) => callback(index, element)); return api; },
    toggleClass: (name, on) => { list.forEach((element) => { element.classes[name] = Boolean(on); }); return api; },
    addClass: (name) => { list.forEach((element) => { element.classes[name] = true; }); return api; },
    removeClass: (name) => { list.forEach((element) => { element.classes[name] = false; }); return api; },
    attr: (name, value) => { list.forEach((element) => { element.attributes[name] = value; }); return api; },
    on: (name, handler) => { list.forEach((element) => { element.handlers[name] = handler; }); return api; },
    remove: () => { list.forEach((element) => { element.removed = true; }); return api; },
    text: (value) => { list.forEach((element) => { element.text = value; }); return api; },
    trigger: () => api,
  };
  return api;
}
const element = (attributes = {}) => ({
  attributes: { ...attributes }, classes: {}, handlers: {}, text: "",
  getAttribute(name) { return this.attributes[name] ?? null; },
});

class FakeDialog {
  constructor(options) {
    Object.assign(this, options);
    this.values = {};
    this.hidden = false;
    this.primary_enabled = true;
    this.fields_dict = Object.fromEntries(options.fields.map((field) => [field.fieldname, { df: field }]));
    // The quick-date buttons are found in the dialog by their class.
    const shortcuts = options.fields.find((field) => /_shortcuts$/.test(field.fieldname));
    this.chips = shortcuts
      ? [...shortcuts.options.matchAll(/data-date="([^"]+)"[^>]*>([^<]+)</g)].map((match) => (
        { ...element({ "data-date": match[1] }), label: match[2] }
      ))
      : [];
    this.wrapper = element();
    this.primary = element();
    this.$wrapper = { ...wrap(this.wrapper), find: () => wrap(this.chips) };
    dialogs.push(this);
  }
  show() { this.shown = true; }
  hide() { this.hidden = true; this.onhide?.(); }
  get_value(fieldname) { return this.values[fieldname]; }
  set_value(fieldname, value) {
    this.values[fieldname] = value;
    this.fields_dict[fieldname].df.onchange?.();
    return Promise.resolve();
  }
  get_primary_btn() { return wrap(this.primary); }
  disable_primary_action() { this.primary_enabled = false; }
  enable_primary_action() { this.primary_enabled = true; }
}

const addDays = (date, days) => {
  const next = new Date(`${date}T00:00:00Z`);
  next.setUTCDate(next.getUTCDate() + days);
  return next.toISOString().slice(0, 10);
};
const context = {
  console, Date, Promise, URL, URLSearchParams, Intl,
  __: (text, args) => args ? text.replace(/\{(\d+)\}/g, (_, index) => args[index]) : text,
  $: (target) => wrap(target),
  frappe: {
    pages: { "my-followups": {} },
    session: { user: ME },
    show_alert: (options) => alerts.push(options),
    msgprint: (options) => messages.push(options),
    ui: { Dialog: FakeDialog },
    datetime: {
      now_date: () => TODAY,
      add_days: addDays,
      get_diff: (first, second) => Math.round((new Date(`${first}T00:00:00Z`) - new Date(`${second}T00:00:00Z`)) / 86400000),
    },
    utils: {
      escape_html: (value) => String(value).replace(/[&<>"]/g, (character) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;",
      })[character]),
      unescape_html: (value) => String(value),
    },
  },
  window: {
    location: { href: "https://test.example.com/app/my-followups?source=followups", search: "?source=followups" },
    history: { state: null, replaceState: (state, title, url) => { context.window.location.href = url; } },
    clearTimeout: () => {},
    matchMedia: () => ({ matches: false }),
  },
};
vm.runInNewContext(`${source}\nglobalThis.Page = NamarMyFollowups;`, context, { filename: assetPath });

function holder() {
  const node = { value: "", classes: {}, attributes: {} };
  node.html = (value) => { node.value = value; return node; };
  node.attr = (key, value) => { node.attributes[key] = value; return node; };
  node.empty = () => { node.value = ""; return node; };
  node.addClass = (name) => { name.split(" ").forEach((entry) => { node.classes[entry] = true; }); return node; };
  node.removeClass = (name) => { name.split(" ").forEach((entry) => { node.classes[entry] = false; }); return node; };
  node.toggleClass = (name, on) => { node.classes[name] = Boolean(on); return node; };
  node.find = () => wrap([]);
  return node;
}

function makePage(state = {}) {
  alerts.length = 0;
  messages.length = 0;
  dialogs.length = 0;
  const page = Object.create(context.Page.prototype);
  page.api = "namar_custom.followups.api";
  page.mentions_api = "namar_custom.mentions.api";
  page.stale_after_days = 30;
  page.state = {
    source: "followups", bucket: "all", search: "", search_scope: "all", items: [], counts: {},
    total: null, has_more: false, next_start: null, limit_start: 0, page_length: 25, selected_name: null,
    detail: null, list_status: "ready", detail_status: "ready", loading_more: false, mobile_detail: false,
    action_busy: false, ...state,
  };
  page.selected_by_source = { mentions: null, followups: null, approvals: null };
  page.source_counts = { mentions: 1, followups: 1, approvals: 1 };
  page.source_count_status = { mentions: "ready", followups: "ready", approvals: "ready" };
  page.source_count_loaded_at = { mentions: 0, followups: 0, approvals: 0 };
  page.source_count_sequence = { mentions: 0, followups: 0, approvals: 0 };
  page.source_count_requests = {};
  page.list_sequence = 0;
  page.detail_sequence = 0;
  page.$filters = holder();
  page.$list = holder();
  page.$detail = holder();
  page.$pagination = holder();
  page.$workspace = holder();
  page.$root = { find: () => wrap([]) };
  page.icon = (name) => `<i data-icon="${name}"></i>`;
  page.avatars = [];
  page.mention_avatar = (user, name) => { page.avatars.push([user, name]); return `<img data-user="${user}">`; };
  page.user_display = (user) => user || "";
  page.render_source_counts = () => {};
  page.log_error = () => {};
  return page;
}

const followup = (name, extra = {}) => ({
  name, description: `متابعة ${name}`, status: "Open", priority: "Medium", date: TODAY, allocated_to: ME,
  assigned_by: ME, assigned_by_full_name: "أنا", requested_by: ME, requested_by_full_name: "أنا",
  allocated_to_full_name: "أنا", reference_type: "Material Request", reference_name: `MREQ-${name}`,
  reference_title: "مؤسسة الباب", bucket: "today", ...extra,
});

// --- the filter row: the working list, and "old" only while there is any -------
{
  const page = makePage({ counts: { all: 3, overdue: 1, today: 1, upcoming: 1, stale: 0, open: 3 } });
  page.render_filters();
  assert.deepEqual(
    [...page.$filters.value.matchAll(/data-bucket="(\w+)"[^>]*>\s*<span>([^<]+)<\/span>\s*<strong>(\d+)/g)].map((m) => m.slice(1)),
    [["all", "الحالية", "3"], ["overdue", "متأخرة", "1"], ["today", "اليوم", "1"], ["upcoming", "قادمة", "1"]]
  );
  assert.equal(page.$filters.classes["has-stale"], false);

  page.state.counts.stale = 116;
  page.render_filters();
  assert.match(page.$filters.value, /mf-filter-stale[^>]*data-bucket="stale"[^>]*>\s*<span>قديمة<\/span>\s*<strong>116</);
  assert.equal(page.$filters.classes["has-stale"], true);

  // The last old follow-up was just closed while its list is open.
  page.state.counts.stale = 0;
  page.state.bucket = "stale";
  page.render_filters();
  assert.match(page.$filters.value, /mf-filter-stale is-active/);
}

// --- buckets: "stale" is a list of its own; priority is no longer a filter -------
async function buckets() {
  const page = makePage();
  assert.deepEqual([...page.allowed_buckets("followups")], ["all", "overdue", "today", "upcoming", "stale"]);
  assert.deepEqual([...page.allowed_buckets("mentions")], ["open", "unread", "converted", "closed"]);
  assert.deepEqual([...page.allowed_buckets("approvals")], ["all"]);

  context.window.location.search = "?source=followups&bucket=stale";
  assert.equal(page.read_deep_link().bucket, "stale");
  context.window.location.search = "?source=followups&bucket=priority";
  assert.equal(page.read_deep_link().bucket, "all");
  context.window.location.search = "?source=followups";

  const calls = [];
  page.call = async (method, args) => {
    calls.push({ method, args: { ...args } });
    return {
      items: [followup("1")], counts: { all: 1, overdue: 0, today: 1, upcoming: 0, stale: 4, open: 5 },
      total: 1, has_more: false, next_start: null, stale_after_days: 45,
    };
  };
  page.select_item = async () => {};
  page.sync_url_state = () => {};
  page.render_list_loading = () => {};
  page.render_detail_empty = () => {};
  page.change_bucket("stale");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(page.state.bucket, "stale");
  assert.equal(calls[0].method, "get_followups");
  assert.equal(calls[0].args.bucket, "stale");
  assert.equal("priority" in calls[0].args, false);
  assert.equal(page.stale_after_days, 45, "the wording follows the server's threshold");
  assert.equal(page.source_counts.followups, 5, "the tab counts every open follow-up");
  assert.match(page.stale_age_text(), /بأكثر من 45 يومًا/);
  page.change_bucket("recent");
  assert.equal(page.state.bucket, "stale", "an unknown bucket is ignored");
}

// --- the list: old follow-ups stand apart -------------------------------------
{
  const counts = { all: 2, overdue: 1, today: 1, upcoming: 0, stale: 116, open: 118 };
  const page = makePage({ items: [followup("1"), followup("2")], counts });
  page.render_list();
  const working = page.$list.value;
  assert.match(working, /class="mf-stale-summary mf-open-stale"/);
  assert.match(working, /قديمة: 116 متابعة/);
  assert.match(working, /فات موعدها بأكثر من 30 يومًا/);
  assert.ok(working.lastIndexOf("mf-queue-item") < working.indexOf("mf-stale-summary"), "after the working list");
  assert.doesNotMatch(working, /mf-close-stale/);

  // Not before the end of the list, not in a search, and not when there is none.
  page.state.has_more = true;
  page.render_list();
  assert.doesNotMatch(page.$list.value, /mf-stale-summary/);
  page.state.has_more = false;
  page.state.search = "باب";
  page.render_list();
  assert.doesNotMatch(page.$list.value, /mf-stale-summary/);
  page.state.search = "";
  page.state.counts = { ...counts, stale: 0 };
  page.render_list();
  assert.doesNotMatch(page.$list.value, /mf-stale-summary/);

  // Nothing current: the empty list still leads to the old ones.
  page.state.items = [];
  page.state.counts = { ...counts, all: 0 };
  page.render_list();
  assert.match(page.$list.value, /قائمة العمل فارغة/);
  assert.match(page.$list.value, /mf-open-stale/);

  // Their own list starts with the way to close them all.
  const stale = makePage({ bucket: "stale", items: [followup("9", { date: "2026-09-01", bucket: "overdue" })], counts });
  stale.render_list();
  assert.match(stale.$list.value, /class="mf-stale-banner"/);
  assert.match(stale.$list.value, /<strong>116 متابعة<\/strong>/);
  assert.match(stale.$list.value, /mf-close-stale[\s\S]*أغلق الكل/);
  assert.ok(stale.$list.value.indexOf("mf-stale-banner") < stale.$list.value.indexOf("mf-queue-item"));
  assert.doesNotMatch(stale.$list.value, /mf-open-stale/);
  stale.state.search = "x";
  stale.render_list();
  assert.doesNotMatch(stale.$list.value, /mf-stale-banner/, "closing all is never offered on a search result");

  assert.equal(page.followups_count_label(1), "متابعة واحدة");
  assert.equal(page.followups_count_label(2), "متابعتان");
  assert.equal(page.followups_count_label(5), "5 متابعات");
  assert.equal(page.followups_count_label(11), "11 متابعة");
}

// --- the card: who asked, never the employee's own name ---------------------------
{
  const page = makePage();
  const own = page.render_queue_item(followup("1"));
  assert.doesNotMatch(own, /طلب بواسطة|mf-requester|mf-role-line|أنا/);
  assert.match(own, /متابعة 1/);
  assert.match(own, /MREQ-1/);
  assert.match(own, /mf-due-line is-today/);

  // Made from a message: the sender of the message asked for it.
  const fromMessage = page.render_queue_item(followup("2", {
    requested_by: "khaled@example.com", requested_by_full_name: "خالد العتيبي",
  }));
  assert.match(fromMessage, /طلب بواسطة: خالد العتيبي/);
  assert.deepEqual(page.avatars.at(-1), ["khaled@example.com", "خالد العتيبي"]);

  // Assigned by a manager.
  const assigned = page.render_queue_item(followup("3", {
    assigned_by: "boss@example.com", assigned_by_full_name: "المدير", requested_by: "boss@example.com",
    requested_by_full_name: "المدير",
  }));
  assert.match(assigned, /طلب بواسطة: المدير/);

  assert.deepEqual({ ...page.followup_requester(followup("4")) }, { user: "", name: "" });
  assert.deepEqual(
    { ...page.followup_requester({ assigned_by: "boss@example.com", allocated_to: ME }) },
    { user: "boss@example.com", name: "boss@example.com" }
  );
}

// --- the detail: optional result, ready replies, "done" first ----------------------
function detailPage(extra = {}, permissions = {}) {
  const page = makePage({ selected_name: "TODO-1" });
  page.state.detail = {
    ...followup("TODO-1"), has_linked_reference: true,
    // What the server sends for the document: its written comments, newest first.
    comments: [
      { name: "C-2", author: "khaled@example.com", author_name: "خالد", creation: "2026-11-30 12:00:00", content: "تم الاتصال بالعميل" },
      { name: "C-1", author: "sara@example.com", author_name: "سارة", creation: "2026-11-29 09:00:00", content: "العميل طلب تأجيل" },
    ],
    permissions: { can_complete: true, can_reschedule: true, can_add_note: true, ...permissions }, ...extra,
  };
  page.render_followup_detail();
  return page;
}
{
  const html = detailPage().$detail.value;
  assert.match(html, /نتيجة الإجراء <small>اختيارية<\/small>/);
  assert.deepEqual(
    [...html.matchAll(/class="mf-result-chip" data-result="([^"]+)"/g)].map((match) => match[1]),
    ["تم التواصل", "تم التنفيذ", "لا يحتاج إجراء"]
  );
  assert.doesNotMatch(html, /mf-add-note|إضافة ملاحظة|mf-note-button/);
  assert.match(html, /class="mf-action-btn is-primary mf-complete" >/);
  assert.match(html, /class="mf-action-btn is-secondary mf-complete-next" /);
  assert.match(html, /class="mf-action-btn is-secondary mf-reschedule" >/);
  assert.equal(html.match(/is-primary/g).length, 1);
  const order = ["mf-reschedule", "mf-complete-next", "mf-complete\""].map((name) => html.indexOf(name));
  assert.deepEqual([...order].sort((a, b) => a - b), order, "the footer reads right to left: done, done and next, reschedule");
  assert.match(html, /mf-detail-actions is-followup/);
  assert.doesNotMatch(html, /طلب بواسطة|mf-detail-requester/, "an own follow-up names nobody");
  // The document's written comments follow, with who wrote each; no stage changes or other activity.
  assert.ok(html.indexOf("mf-result-section") < html.indexOf("mf-comments-section"), "ready replies come before the comments");
  assert.match(html, /تعليقات المستند[\s\S]*class="mf-thread-count">تعليقان</);
  assert.match(html, /<strong>خالد<\/strong>[\s\S]*تم الاتصال بالعميل[\s\S]*<strong>سارة<\/strong>[\s\S]*العميل طلب تأجيل/);
  assert.doesNotMatch(html, /سجل المتابعة|mf-timeline|بانتظار الإجراء|ذكرك هنا/);
  assert.doesNotMatch(detailPage({ comments: [] }).$detail.value, /تعليقات المستند|mf-comments-section/);
  // The header names the request by its number first, and its state in Arabic.
  assert.match(html, /mf-reference-summary is-split/);
  assert.match(html, /<strong>MREQ-TODO-1<\/strong>[\s\S]*class="mf-reference-title">مؤسسة الباب</);
  assert.match(html, /class="mf-status-pill is-today">اليوم</);
  assert.doesNotMatch(html, />Open</);
  const page = makePage();
  const state = (status, tone, is_overdue = false) => page.followup_state_label({ status }, { tone, is_overdue });
  assert.deepEqual(
    [state("Open", "overdue", true), state("Open", "today"), state("Open", "upcoming"), state("Open", "neutral"), state("Closed", "today"), state("Cancelled", "today"), state("", "today")],
    ["متأخرة", "اليوم", "قادمة", "مفتوحة", "مغلقة", "ملغاة", "اليوم"]
  );

  const asked = detailPage({ requested_by: "khaled@example.com", requested_by_full_name: "خالد" });
  assert.match(asked.$detail.value, /class="mf-detail-requester">.*طلب بواسطة خالد</);

  // A follow-up that can no longer be completed offers no result box.
  const closed = detailPage({ status: "Closed" }, { can_complete: false, can_reschedule: false }).$detail.value;
  assert.doesNotMatch(closed, /mf-result-section|mf-result-chip/);
  assert.match(closed, /mf-complete" disabled/);
}

// Ready replies fill the result; a second tap takes one back.
{
  const page = makePage();
  const input = { value: "", length: 1, val(next) { if (next === undefined) return this.value; this.value = next; return this; } };
  const chips = ["تم التواصل", "تم التنفيذ", "لا يحتاج إجراء"].map((text) => element({ "data-result": text }));
  page.$detail.find = (selector) => selector === ".mf-result-input" ? input : wrap(chips);
  const pressed = () => chips.filter((chip) => chip.classes["is-active"]).map((chip) => chip.attributes["data-result"]);

  page.use_result_shortcut("تم التواصل");
  assert.equal(input.value, "تم التواصل");
  assert.deepEqual(pressed(), ["تم التواصل"]);
  assert.equal(chips[0].attributes["aria-pressed"], "true");
  page.use_result_shortcut("تم التنفيذ");
  assert.equal(input.value, "تم التنفيذ", "one ready reply replaces another");
  page.use_result_shortcut("تم التنفيذ");
  assert.equal(input.value, "");
  assert.deepEqual(pressed(), []);

  input.value = "اتصلت بالعميل وأكد الموعد";
  page.use_result_shortcut("تم التواصل");
  assert.equal(input.value, "اتصلت بالعميل وأكد الموعد\nتم التواصل", "typed text is kept");
  page.use_result_shortcut("تم التواصل");
  assert.equal(input.value, "اتصلت بالعميل وأكد الموعد\nتم التواصل", "and never doubled");
  assert.equal(page.get_result(), "اتصلت بالعميل وأكد الموعد\nتم التواصل");

  page.state.action_busy = true;
  input.value = "";
  page.use_result_shortcut("تم التواصل");
  assert.equal(input.value, "");
}

// "Done" never waits for a result.
async function completing() {
  for (const [typed, sent] of [["", ""], ["  تم التواصل  ", "تم التواصل"]]) {
    const page = makePage({ selected_name: "TODO-1" });
    page.$detail.find = () => ({ val: () => typed, length: 1 });
    const calls = [];
    page.run_action = async (options) => { calls.push(options); return true; };
    await page.complete_followup();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].method, "complete_followup");
    assert.deepEqual({ ...calls[0].args }, { todo_name: "TODO-1", result: sent });
    assert.equal(alerts.length, 0, "no demand for a result");
  }
}

// --- one-tap dates in every dialog that asks for one ------------------------------
async function dates() {
  const page = makePage({ selected_name: "TODO-1" });
  assert.deepEqual(
    Array.from(page.date_shortcuts(), (entry) => [entry.label, entry.date]),
    [["اليوم", "2026-12-01"], ["بكرة", "2026-12-02"], ["بعد 3 أيام", "2026-12-04"], ["الأسبوع الجاي", "2026-12-08"]]
  );

  page.state.detail = { ...followup("TODO-1"), priority: "High" };
  page.$detail.find = () => ({ val: () => "تم التواصل", length: 1 });
  const ran = [];
  page.run_action = async (options) => { ran.push(options); return true; };

  const opened = [
    ["new_date", () => page.reschedule_followup()],
    ["next_date", () => page.complete_and_schedule_next()],
  ];
  for (const [fieldname, open] of opened) {
    dialogs.length = 0;
    open();
    const dialog = dialogs[0];
    assert.equal(dialog.fields[0].fieldname, `${fieldname}_shortcuts`, "the quick dates come first");
    const date = dialog.fields[1];
    assert.equal(date.fieldname, fieldname);
    assert.equal(date.reqd, 1);
    assert.equal("default" in date, false, "no date is assumed");
    assert.deepEqual(dialog.chips.map((chip) => chip.label), ["اليوم", "بكرة", "بعد 3 أيام", "الأسبوع الجاي"]);
    assert.equal(dialog.wrapper.classes["mf-rtl-dialog"], true);
    assert.equal(dialog.wrapper.attributes.dir, "rtl");

    // One tap fills the date and marks the button; a date picked by hand un-marks it.
    dialog.chips[2].handlers.click({ currentTarget: dialog.chips[2] });
    await Promise.resolve();
    assert.equal(dialog.values[fieldname], "2026-12-04");
    assert.deepEqual(dialog.chips.map((chip) => Boolean(chip.classes["is-active"])), [false, false, true, false]);
    assert.equal(dialog.chips[2].attributes["aria-pressed"], "true");
    dialog.set_value(fieldname, "2026-12-20");
    assert.deepEqual(dialog.chips.map((chip) => Boolean(chip.classes["is-active"])), [false, false, false, false]);

    await dialog.primary_action({ [fieldname]: "2026-12-20", description: "اتصال ثانٍ", priority: "High" });
    assert.equal(dialog.hidden, true);
  }
  assert.deepEqual({ ...ran[0].args }, { todo_name: "TODO-1", new_date: "2026-12-20" });
  assert.equal(ran[0].preserve_selection, true);
  assert.equal(ran[1].method, "complete_and_schedule_next");
  assert.deepEqual({ ...ran[1].args }, {
    todo_name: "TODO-1", result: "تم التواصل", next_date: "2026-12-20", description: "اتصال ثانٍ", priority: "High",
  });
  // Scheduling the next one does not demand a result either.
  page.$detail.find = () => ({ val: () => "", length: 1 });
  dialogs.length = 0;
  page.complete_and_schedule_next();
  assert.equal(dialogs.length, 1);
  await dialogs[0].primary_action({ next_date: "2026-12-02" });
  assert.equal(ran[2].args.result, "");
  assert.deepEqual(
    Array.from(dialogs[0].fields.find((field) => field.fieldname === "priority").options, (option) => option.value),
    ["High", "Medium", "Low"]
  );

  // Converting a message into a follow-up.
  const inbox = makePage({ source: "mentions", bucket: "open", selected_name: "THREAD-1" });
  inbox.state.detail = { last_event_key: "k", latest_preview_plain: "نص الرسالة", messages: [] };
  const calls = [];
  inbox.call = async (method, args) => { calls.push({ method, args }); return {}; };
  inbox.sync_url_state = () => {};
  inbox.show_mobile_queue = () => {};
  inbox.load_list = async () => {};
  inbox.load_source_count = async () => {};
  inbox.convert_mention();
  const convert = dialogs[0];
  assert.equal(convert.fields[0].fieldname, "due_date_shortcuts");
  assert.equal(convert.fields[1].fieldname, "due_date");
  assert.equal("default" in convert.fields[1], false);
  convert.chips[1].handlers.click({ currentTarget: convert.chips[1] });
  await Promise.resolve();
  assert.equal(convert.values.due_date, "2026-12-02");
  await convert.primary_action({ due_date: convert.values.due_date, priority: "Medium", description: "نص الرسالة" });
  assert.equal(calls[0].method, "convert_mention_to_followup");
  assert.equal(calls[0].args.due_date, "2026-12-02");
  assert.equal(calls[0].args.expected_last_event_key, "k");
}

// --- "close all" for the old follow-ups ---------------------------------------
async function closingStale() {
  const counts = { all: 2, overdue: 1, today: 1, upcoming: 0, stale: 116, open: 118 };
  const setup = (answers, { confirm = true } = {}) => {
    const page = makePage({ bucket: "stale", counts: { ...counts }, selected_name: "TODO-9" });
    page.events = [];
    page.confirm_dialog = async (options) => { page.confirmation = options; return confirm; };
    page.set_action_busy = (busy) => { page.state.action_busy = busy; page.events.push(["busy", busy]); };
    page.show_stale_progress = (closed, total) => page.events.push(["progress", closed, total]);
    page.sync_url_state = () => page.events.push(["url"]);
    page.show_mobile_queue = () => {};
    page.load_list = async () => page.events.push(["list", page.state.bucket]);
    page.call = async (method) => {
      page.events.push(["call", method]);
      const answer = answers.shift();
      if (answer instanceof Error) throw answer;
      return answer;
    };
    return page;
  };
  const calls = (page) => page.events.filter(([name]) => name === "call").length;

  // The server closes a batch per call: the page repeats until nothing is left.
  let page = setup([{ closed: 50, remaining: 66 }, { closed: 50, remaining: 16 }, { closed: 16, remaining: 0 }]);
  await page.close_stale_followups();
  assert.match(page.confirmation.message, /ستُقفل 116 متابعة فات موعدها بأكثر من 30 يومًا\./);
  assert.equal(page.confirmation.confirm_label, "أغلق الكل");
  assert.equal(calls(page), 3);
  assert.deepEqual(page.events.filter(([name]) => name === "progress"), [
    ["progress", 0, 116], ["progress", 50, 116], ["progress", 100, 116],
  ]);
  assert.equal(alerts[0].message, "أُقفلت 116 متابعة");
  assert.equal(messages.length, 0);
  assert.equal(page.state.bucket, "all", "nothing old is left to look at");
  assert.equal(page.state.selected_name, null);
  assert.deepEqual(page.events.at(-2), ["list", "all"]);
  assert.deepEqual(page.events.at(-1), ["busy", false]);
  assert.deepEqual(page.events[0], ["busy", true]);

  // Declined: nothing is sent.
  page = setup([], { confirm: false });
  await page.close_stale_followups();
  assert.deepEqual(page.events, []);

  // A call that closes nothing ends the loop; the employee is told what is left.
  page = setup([{ closed: 50, remaining: 66 }, { closed: 0, remaining: 66 }]);
  await page.close_stale_followups();
  assert.equal(calls(page), 2);
  assert.equal(alerts[0].message, "أُقفلت 50 متابعة");
  assert.equal(messages[0].title, "لم يكتمل الإقفال");
  assert.equal(page.state.bucket, "stale");
  assert.deepEqual(page.events.at(-1), ["busy", false]);

  // A failed call stops it too, and the list is read again.
  page = setup([{ closed: 50, remaining: 66 }, new Error("offline")]);
  await page.close_stale_followups();
  assert.equal(calls(page), 2);
  assert.equal(messages[0].title, "لم يكتمل الإقفال");
  assert.match(messages[0].message, /أُقفلت 50 متابعة/);
  assert.deepEqual(page.events.at(-2), ["list", "stale"]);

  // Nothing old, another tab, or an action in flight: nothing happens.
  page = setup([]);
  page.state.counts.stale = 0;
  await page.close_stale_followups();
  page = setup([]);
  page.state.source = "mentions";
  await page.close_stale_followups();
  page = setup([]);
  page.state.action_busy = true;
  await page.close_stale_followups();
  assert.equal(page.confirmation, undefined);
}

// The question that guards a bulk or an in-page action.
async function confirming() {
  const page = makePage();
  let answer = page.confirm_dialog({ title: "عنوان", message: "<p>نص</p>", confirm_label: "نفّذ" });
  let dialog = dialogs.at(-1);
  assert.equal(dialog.title, "عنوان");
  assert.match(dialog.fields[0].options, /class="mf-confirm-message" dir="rtl"><p>نص<\/p>/);
  assert.equal(dialog.primary_action_label, "نفّذ");
  assert.equal(dialog.secondary_action_label, "تراجع");
  assert.equal(dialog.wrapper.classes["mf-rtl-dialog"], true);
  assert.equal(dialog.primary.classes["btn-danger"], undefined);
  dialog.primary_action();
  assert.equal(await answer, true);

  answer = page.confirm_dialog({ title: "عنوان", message: "", confirm_label: "إلغاء المستند", danger: true });
  dialog = dialogs.at(-1);
  assert.equal(dialog.primary.classes["btn-danger"], true);
  assert.equal(dialog.primary.classes["btn-primary"], false);
  dialog.secondary_action();
  assert.equal(await answer, false);

  // Closed with the X or Escape.
  answer = page.confirm_dialog({ title: "عنوان", message: "", confirm_label: "نفّذ" });
  dialogs.at(-1).hide();
  assert.equal(await answer, false);

  // A dialog is built for one use: once it has finished closing it is taken out of the page.
  const closed = dialogs.at(-1);
  assert.equal(closed.wrapper.removed, undefined);
  closed.wrapper.handlers["hidden.bs.modal"]();
  assert.equal(closed.wrapper.removed, true);
}

// --- styles the layout relies on ---------------------------------------------
{
  assert.doesNotMatch(css, /mf-icon-button|mf-filter-button|mf-note-button|mf-read-pill/);
  assert.match(css, /\.mf-filter-bar\.has-stale \{\s*grid-template-columns: repeat\(5,/);
  assert.match(css, /\n\.mf-queue-item \{[^}]*min-height: 0;/, "a card is as tall as its content");
  assert.match(css, /\.mf-detail-actions\.is-followup \.mf-complete \{\s*grid-column: 1 \/ -1;\s*grid-row: 1;/);
  // On a phone the footer is two columns; the three-column rule must not win there.
  const phone = css.slice(css.indexOf("@media (max-width: 620px)"));
  assert.match(phone, /\.mf-detail-actions\.is-followup \{\s*grid-template-columns: 1fr 1fr;/);
  assert.match(css, /\.mf-rtl-dialog \.mf-date-chip\.is-active \{/);
  assert.match(css, /\.mf-result-chip\.is-active \{/);
  // Dialogs are outside the page: they must not rely on the page's own variables.
  const dialogRules = css.match(/\.mf-rtl-dialog [^{]+\{[^}]*\}/g).join("\n");
  assert.doesNotMatch(dialogRules, /var\(--mf-/);
}

(async () => {
  await buckets();
  await completing();
  await dates();
  await closingStale();
  await confirming();
  console.log("follow-ups page tests passed");
})().catch((error) => { console.error(error); process.exit(1); });
