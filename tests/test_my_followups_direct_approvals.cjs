// Page behaviour when the server reads the approval worklist directly ("direct" mode):
// refreshes happen in place, and the projection's broadcast no longer empties the list.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const assetPath = path.join(__dirname, "..", "namar_custom", "namar_custom", "page", "my_followups", "my_followups.js");
const source = fs.readFileSync(assetPath, "utf8");
const timers = new Map();
const events = new Map();
let nextTimer = 1;
let currentRoute = ["my-followups"];
const document = { hidden: false };
const context = {
  console, Date, Promise, URL, URLSearchParams, document,
  __: (text, args) => args ? text.replace(/\{(\d+)\}/g, (_, index) => args[index]) : text,
  $: () => ({ trigger: () => {}, on: (name, handler) => events.set(name, handler) }),
  frappe: {
    pages: { "my-followups": {} },
    get_route: () => currentRoute,
    realtime: { on: (name, handler) => events.set(name, handler) },
    utils: {
      escape_html: (value) => String(value).replace(/</g, "&lt;").replace(/>/g, "&gt;"),
      unescape_html: (value) => String(value),
    },
  },
  window: {
    setTimeout: (callback, delay) => { const id = nextTimer++; timers.set(id, { callback, delay }); return id; },
    clearTimeout: (id) => timers.delete(id),
    location: { href: "https://test.example.com/app/my-followups?source=approvals", search: "?source=approvals" },
  },
};
vm.runInNewContext(`${source}\nglobalThis.Page = NamarMyFollowups;`, context, { filename: assetPath });

function node() {
  const result = { value: "", attributes: {}, classes: {} };
  result.html = result.text = (value) => { result.value = value; return result; };
  result.attr = (key, value) => { result.attributes[key] = value; return result; };
  result.empty = () => { result.value = ""; return result; };
  result.addClass = result.removeClass = () => result;
  result.toggleClass = (key, value) => { result.classes[key] = value; return result; };
  return result;
}

const key = (name) => `Material Request::${name}`;
const item = (name, extra = {}) => ({
  name: key(name), reference_doctype: "Material Request", reference_name: name, reference_title: "عميل",
  workflow_state: "اعتماد التصنيع", last_activity: "2026-11-30 10:00:00", routing: { mode: "Role" }, ...extra,
});
const ready = (names, extra = {}) => ({
  status: "ready", mode: "direct", items: names.map((name) => item(name)), counts: { open: names.length },
  total: names.length, has_more: false, next_start: null, ...extra,
});

function makePage({ direct = true, names = ["A", "B"], selected = "A" } = {}) {
  timers.clear();
  events.clear();
  document.hidden = false;
  currentRoute = ["my-followups"];
  const page = Object.create(context.Page.prototype);
  page.api = "namar_custom.followups.api";
  page.approval_direct = direct;
  page.state = {
    source: "approvals", bucket: "all", search: "", search_scope: "all",
    items: names.map((name) => item(name)), counts: { open: names.length }, total: names.length,
    selected_name: selected ? key(selected) : null, detail: selected ? { ...item(selected), marker: "open detail" } : null,
    has_more: false, next_start: null, page_length: 25, list_status: "ready", detail_status: "ready",
    loading_more: false, action_busy: false, mobile_detail: false,
  };
  page.source_counts = { mentions: 9, followups: 3, approvals: names.length };
  page.source_count_status = { mentions: "ready", followups: "ready", approvals: "ready" };
  page.source_count_sequence = { mentions: 0, followups: 0, approvals: 0 };
  page.source_count_loaded_at = { mentions: 0, followups: 0, approvals: 0 };
  page.source_count_requests = {};
  page.selected_by_source = { mentions: null, followups: null, approvals: selected ? key(selected) : null };
  page.list_sequence = 0;
  page.detail_sequence = 0;
  page.approval_retry_attempt = 0;
  page.approval_refresh_timer = null;
  page.last_loaded_at = 0;
  page.pending_thread = "";
  page.$list = node();
  page.$detail = node();
  page.$filters = node();
  page.$pagination = node();
  page.badges = { mentions: node(), followups: node(), approvals: node() };
  page.$root = { find: (selector) => page.badges[/data-source-count="(\w+)"/.exec(selector)?.[1]] || node() };
  page.icon = () => "";
  page.logs = [];
  page.log_error = (scope, error) => page.logs.push({ scope, error });
  page.selected = [];
  page.select_item = async (name, mobile, options) => { page.selected.push({ name, options }); };
  return page;
}

const names = (page) => Array.from(page.state.items, (entry) => entry.reference_name);
const relative = (amount, unit) => new Intl.RelativeTimeFormat("ar-u-nu-latn", { numeric: "always" }).format(-amount, unit);
const ago = (seconds) => {
  const date = new Date(Date.now() - seconds * 1000);
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
};

async function main() {
  // The mode comes from the server with the counter and with every page of the list.
  {
    const page = makePage({ direct: false });
    page.call = async () => ({ approval_status: "ready", approval_mode: "direct", counts: { approvals: 5 } });
    const summary = await page.fetch_source_summary("approvals");
    assert.equal(page.approval_direct, true);
    assert.equal(summary.counts.open, 5);
    page.call = async () => ({ approval_status: "ready", counts: { approvals: 5 } });
    await page.fetch_source_summary("approvals");
    assert.equal(page.approval_direct, false);
  }

  // A refresh in direct mode keeps the list and the open detail while it loads...
  {
    const page = makePage();
    const detail = page.state.detail;
    const during = {};
    page.call = async (method, args) => {
      Object.assign(during, { method, args, items: page.state.items.length, status: page.state.list_status, list: page.$list.value, detail: page.state.detail });
      return ready(["A", "B", "C"]);
    };
    await page.load_list({ preserve_selection: true });
    assert.equal(during.method, "get_approvals");
    assert.equal(during.items, 2, "the visible list is not emptied before the new page arrives");
    assert.equal(during.status, "ready");
    assert.equal(during.detail, detail);
    assert.doesNotMatch(during.list, /جار تحميل الموافقات/);
    assert.equal(during.args.page_length, 25);
    // ...then shows the new page and leaves the document being read untouched.
    assert.deepEqual(names(page), ["A", "B", "C"]);
    assert.equal(page.state.detail, detail);
    assert.equal(page.state.selected_name, key("A"));
    assert.equal(page.selected.length, 0, "the open detail is not reloaded");
    assert.equal(page.source_counts.approvals, 3);
    assert.match(page.$list.value, /is-active/);
  }

  // Everything already loaded with "load more" is refreshed, up to the server limit.
  {
    const loaded = Array.from({ length: 60 }, (_, index) => `M${index}`);
    const page = makePage({ names: loaded, selected: "M0" });
    let requested = 0;
    page.call = async (method, args) => { requested = args.page_length; return ready(loaded); };
    await page.load_list({ preserve_selection: true });
    assert.equal(requested, 60);
    const many = Array.from({ length: 180 }, (_, index) => `N${index}`);
    const big = makePage({ names: many, selected: "N0" });
    big.call = async (method, args) => { requested = args.page_length; return ready(many.slice(0, 100), { has_more: true, next_start: 100 }); };
    await big.load_list({ preserve_selection: true });
    assert.equal(requested, 100);
  }

  // When the open document left the worklist, the next one is selected as usual.
  {
    const page = makePage();
    page.call = async () => ready(["B", "C"]);
    await page.load_list({ preserve_selection: true });
    assert.deepEqual(names(page), ["B", "C"]);
    assert.equal(page.selected.length, 1);
    assert.equal(page.selected[0].name, key("B"));
  }

  // A first load, or a load that drops the selection, still shows the loading state.
  {
    const page = makePage();
    page.state.list_status = "idle";
    let during = null;
    page.call = async () => { during = { items: page.state.items.length, list: page.$list.value }; return ready(["A"]); };
    await page.load_list({ preserve_selection: true });
    assert.equal(during.items, 0);
    assert.match(during.list, /جار تحميل الموافقات/);
    const other = makePage();
    other.call = async () => { during = { items: other.state.items.length }; return ready(["A"]); };
    await other.load_list();
    assert.equal(during.items, 0);
  }

  // A server failure is still an explicit unavailable state, never an old or empty list.
  {
    const page = makePage();
    page.call = async () => ({ status: "error", counts: { open: null }, items: [], message: "تعذر" });
    await page.load_list({ preserve_selection: true });
    assert.equal(page.approval_direct, false);
    assert.equal(page.state.items.length, 0);
    assert.equal(page.state.detail, null);
    assert.equal(page.source_count_status.approvals, "error");
    assert.match(page.$list.value, /تعذر تحديث الموافقات/);
  }

  // The projection's broadcast empties the list only when the projection serves it.
  {
    const page = makePage();
    page.bind_approval_updates();
    events.get("namar_approvals_changed")();
    assert.deepEqual(names(page), ["A", "B"]);
    assert.ok(page.state.detail);
    assert.equal(page.source_counts.approvals, 2);
    assert.equal(timers.size, 0);
    const indexed = makePage({ direct: false });
    indexed.bind_approval_updates();
    events.get("namar_approvals_changed")();
    assert.equal(indexed.state.items.length, 0);
    assert.equal(indexed.source_count_status.approvals, "updating");
    assert.equal(timers.size, 1);
  }

  // Coming back to the tab refreshes a direct worklist in place, and only then.
  {
    const page = makePage();
    const loads = [];
    page.load_list = (options) => loads.push(options);
    page.last_loaded_at = Date.now() - 60000;
    page.refresh_direct_approvals_on_return();
    assert.deepEqual(loads.map((options) => options.preserve_selection), [true]);
    for (const change of [
      (p) => { p.approval_direct = false; },
      (p) => { p.state.source = "mentions"; },
      (p) => { p.state.list_status = "loading"; },
      (p) => { p.state.action_busy = true; },
      (p) => { p.state.loading_more = true; },
      (p) => { p.last_loaded_at = Date.now(); },
      () => { document.hidden = true; },
      () => { currentRoute = ["Form", "Material Request", "MREQ-1"]; },
    ]) {
      const other = makePage();
      const skipped = [];
      other.load_list = (options) => skipped.push(options);
      other.last_loaded_at = Date.now() - 60000;
      change(other);
      other.refresh_direct_approvals_on_return();
      assert.equal(skipped.length, 0);
    }
    const bound = makePage();
    const viaEvent = [];
    bound.load_list = (options) => viaEvent.push(options);
    bound.last_loaded_at = Date.now() - 60000;
    bound.bind_approval_updates();
    events.get("visibilitychange.namarMyFollowupsPage")();
    assert.equal(viaEvent.length, 1);
  }

  // Age is relative and readable at every scale; a missing date shows nothing.
  {
    const page = makePage();
    assert.equal(page.format_age(ago(30)), relative(1, "minute"));
    assert.equal(page.format_age(ago(25 * 60)), relative(25, "minute"));
    assert.equal(page.format_age(ago(5 * 3600)), relative(5, "hour"));
    assert.equal(page.format_age(ago(3 * 86400)), relative(3, "day"));
    assert.equal(page.format_age(ago(45 * 86400)), relative(45, "day"));
    assert.equal(page.format_age(ago(120 * 86400)), relative(4, "month"));
    assert.equal(page.format_age(ago(800 * 86400)), relative(2, "year"));
    assert.equal(page.format_age(""), "");
    assert.equal(page.format_age(null), "");
    assert.equal(page.format_age("not a date"), "");
  }

  // The card says since when the document has been in its stage; where the site
  // does not record that, the last change stands in.
  {
    const page = makePage();
    const waiting = page.render_queue_item(item("A", { waiting_since: ago(3 * 86400), last_activity: ago(3600) }));
    assert.match(waiting, new RegExp(`دخل المرحلة ${relative(3, "day")}`));
    assert.doesNotMatch(waiting, /آخر تحديث/);
    const card = page.render_queue_item(item("A", { last_activity: ago(3 * 86400) }));
    assert.match(card, new RegExp(`آخر تحديث ${relative(3, "day")}`));
    assert.match(card, /Material Request::A/);
    assert.doesNotMatch(page.render_queue_item(item("A", { last_activity: null })), /آخر تحديث|دخل المرحلة/);

    // A worklist that is not direct only names the actions; the document is opened to take one.
    const listed = makePage({ direct: false });
    listed.state.detail = {
      ...item("A", { last_activity: ago(2 * 3600) }), reference_type: "Material Request",
      available_actions: [{ action: "اعتماد" }, { action: "رفض" }, { action: "اعتماد" }, { next_state: "x" }], timeline: [],
    };
    listed.render_approval_detail();
    assert.match(listed.$detail.value, new RegExp(`آخر تحديث ${relative(2, "hour")}`));
    assert.match(listed.$detail.value, /الإجراءات المتاحة لك: اعتماد، رفض</);
    assert.match(listed.$detail.value, /mf-action-btn is-primary mf-open-approval/);
    assert.doesNotMatch(listed.$detail.value, /mf-approval-action/);
    listed.state.detail = { ...item("A"), available_actions: [], creation: "2026-11-30 10:00:00", last_activity: null, timeline: [] };
    listed.render_approval_detail();
    assert.doesNotMatch(listed.$detail.value, /الإجراءات المتاحة لك|آخر تحديث/);

    // Direct, but the server offers no action: the document is still one button away.
    page.state.detail = { ...item("A", { waiting_since: ago(2 * 3600) }), available_actions: [], timeline: [] };
    page.render_approval_detail();
    assert.match(page.$detail.value, new RegExp(`دخل المرحلة ${relative(2, "hour")}`));
    assert.match(page.$detail.value, /mf-action-btn is-primary mf-open-approval/);
    assert.doesNotMatch(page.$detail.value, /mf-approval-action/);
  }

  console.log("direct approvals page tests passed");
}

main().catch((error) => { console.error(error); process.exit(1); });
