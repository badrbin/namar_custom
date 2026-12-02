// Taking a workflow action on a waiting document from inside My Followups.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const assetPath = path.join(__dirname, "..", "namar_custom", "namar_custom", "page", "my_followups", "my_followups.js");
const source = fs.readFileSync(assetPath, "utf8");
const css = fs.readFileSync(path.join(path.dirname(assetPath), "my_followups.css"), "utf8");
const alerts = [];
const translations = { Cancel: "إلغاء", Cancelled: "ملغي" };
const context = {
  console, Date, Promise, URL, URLSearchParams, Intl,
  __: (text, args) => {
    const translated = translations[text] || text;
    return args ? translated.replace(/\{(\d+)\}/g, (_, index) => args[index]) : translated;
  },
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
  window: { location: { href: "https://test.example.com/app/my-followups?source=approvals", search: "?source=approvals" } },
};
vm.runInNewContext(`${source}\nglobalThis.Page = NamarMyFollowups;`, context, { filename: assetPath });

const key = (name) => `Material Request::${name}`;
const item = (name, extra = {}) => ({
  name: key(name), reference_doctype: "Material Request", reference_name: name, reference_title: "مؤسسة الباب",
  workflow_state: "اعتماد التوريد", waiting_since: "2026-11-28 09:00:00", last_activity: "2026-11-30 10:00:00",
  routing: { mode: "Role" }, ...extra,
});
const ACTIONS = [
  { action: "تم التوريد", next_state: "تركيبات معلقة", allowed: "قسم الإنتاج", cancels: false },
  { action: "Cancel", next_state: "Cancelled", allowed: "قسم الإنتاج", cancels: true },
  { action: "جاري التصنيع", next_state: "جاري التصنيع", allowed: "قسم الإنتاج", cancels: false },
  { action: "تم التوريد", next_state: "تركيبات معلقة", allowed: "Accounts User", cancels: false },
  { next_state: "بلا إجراء" },
];

function makePage({ direct = true, names = ["A", "B", "C"], selected = "B", actions = ACTIONS } = {}) {
  alerts.length = 0;
  const page = Object.create(context.Page.prototype);
  page.api = "namar_custom.followups.api";
  page.approval_direct = direct;
  page.state = {
    source: "approvals", bucket: "all", search: "", search_scope: "all",
    items: names.map((name) => item(name)), counts: { open: names.length }, total: names.length,
    selected_name: selected ? key(selected) : null,
    detail: selected ? {
      ...item(selected), reference_type: "Material Request", available_actions: actions,
      comments: [{ name: "C-1", author: "khaled@example.com", author_name: "خالد", creation: "2026-11-30 12:00:00", content: "المقاسات مرفوعة" }],
    } : null,
    has_more: false, next_start: null, page_length: 25, list_status: "ready", detail_status: "ready",
    loading_more: false, action_busy: false, mobile_detail: true,
  };
  page.selected_by_source = { mentions: null, followups: null, approvals: page.state.selected_name };
  page.html = "";
  page.$detail = { html: (value) => { page.html = value; }, attr: () => page.$detail };
  page.icon = (name) => `<i data-icon="${name}"></i>`;
  page.user_display = (user) => user || "";
  page.mention_avatar = () => "";
  page.events = [];
  page.confirm = true;
  page.confirm_dialog = async (options) => {
    page.confirmation = options;
    page.events.push(["confirm"]);
    return typeof page.confirm === "function" ? page.confirm() : page.confirm;
  };
  page.set_action_busy = (busy) => { page.state.action_busy = busy; page.events.push(["busy", busy]); };
  page.show_mobile_queue = () => { page.state.mobile_detail = false; page.events.push(["queue"]); };
  page.render_detail_loading = () => page.events.push(["detail-loading"]);
  page.load_list = async (options) => page.events.push(["list", { ...options }, page.state.selected_name, page.state.detail]);
  page.show_action_error = () => page.events.push(["generic-error"]);
  page.log_error = () => {};
  page.calls = [];
  page.respond = async () => ({ workflow_state: "تركيبات معلقة" });
  page.call = async (method, args) => { page.calls.push({ method, args: { ...args } }); return page.respond(); };
  return page;
}

// --- the detail offers the actions themselves -----------------------------------
{
  const page = makePage();
  page.render_approval_detail();
  const html = page.html;
  const buttons = [...html.matchAll(/class="mf-action-btn (is-\w+) mf-approval-action"\s+data-action="([^"]+)"\s+title="([^"]+)">\s*<span>([^<]+)</g)]
    .map((match) => match.slice(1));
  assert.deepEqual(buttons, [
    ["is-secondary", "تم التوريد", "تم التوريد: ينقل المستند إلى «تركيبات معلقة»", "تم التوريد"],
    ["is-secondary", "جاري التصنيع", "جاري التصنيع", "جاري التصنيع"],
    // What cancels the document comes last, marked, under the interface's own word for it.
    ["is-danger", "Cancel", "إلغاء: ينقل المستند إلى «ملغي»", "إلغاء"],
  ]);
  assert.match(html, /mf-detail-actions is-approval has-actions/);
  assert.match(html, /class="mf-link-button mf-open-approval">[\s\S]*فتح المستند/, "the document stays one tap away");
  assert.doesNotMatch(html, /فتح للمراجعة|الإجراءات المتاحة لك/);
  assert.match(html, /دخل المرحلة/);
  // The stage is the title; a box that would only repeat it is left out.
  assert.match(html, /<h2>اعتماد التوريد<\/h2>/);
  assert.doesNotMatch(html, /المطلوب للمراجعة|mf-required-box/);
  assert.match(html, /mf-reference-summary is-split[\s\S]*<strong>B<\/strong>[\s\S]*class="mf-reference-title">مؤسسة الباب</);
  // What people wrote on the document is there to read before acting; its activity is not.
  assert.match(html, /تعليقات المستند[\s\S]*class="mf-thread-count">تعليق واحد<[\s\S]*<strong>خالد<\/strong>[\s\S]*المقاسات مرفوعة/);
  assert.doesNotMatch(html, /سجل المستند|mf-timeline/);
  assert.ok(html.indexOf("mf-comments-section") < html.indexOf("mf-detail-actions is-approval has-actions"));
  const described = makePage();
  described.state.detail.summary = "راجع المقاسات قبل الاعتماد";
  described.render_approval_detail();
  assert.match(described.html, /المطلوب للمراجعة[\s\S]*class="mf-required-box">راجع المقاسات قبل الاعتماد</);

  // A single way forward is the primary button.
  const single = makePage({ actions: [ACTIONS[0], ACTIONS[1]] });
  single.render_approval_detail();
  assert.match(single.html, /class="mf-action-btn is-primary mf-approval-action"\s+data-action="تم التوريد"/);
  assert.match(single.html, /class="mf-action-btn is-danger mf-approval-action"\s+data-action="Cancel"/);

  assert.deepEqual(
    Array.from(page.approval_actions({ available_actions: ACTIONS }), (entry) => [entry.action, entry.cancels]),
    [["تم التوريد", false], ["جاري التصنيع", false], ["Cancel", true]]
  );
  assert.equal(page.approval_actions({}).length, 0);
}

async function main() {
  // --- confirmed: the action is taken and the page moves on -------------------------
  {
    const page = makePage();
    const detail = page.state.detail;
    assert.equal(await page.apply_approval_action("تم التوريد"), true);
    assert.equal(page.confirmation.title, "تأكيد الإجراء");
    assert.match(page.confirmation.message, /الإجراء «تم التوريد» على المستند:/);
    assert.match(page.confirmation.message, /<strong>B<\/strong> <span>· مؤسسة الباب<\/span>/);
    assert.match(page.confirmation.message, /المرحلة الحالية: «اعتماد التوريد»/);
    assert.match(page.confirmation.message, /ينتقل إلى: «تركيبات معلقة»/);
    assert.doesNotMatch(page.confirmation.message, /يلغي المستند/);
    assert.equal(page.confirmation.confirm_label, "تم التوريد");
    assert.equal(page.confirmation.danger, false);
    assert.deepEqual(page.calls, [{
      method: "apply_approval_action",
      args: { action_name: key("B"), action: "تم التوريد", expected_state: "اعتماد التوريد" },
    }]);
    assert.equal(alerts[0].message, "B: صار في مرحلة «تركيبات معلقة»");
    assert.equal(alerts[0].indicator, "green");
    // The next waiting document is selected and the list refreshed in place.
    assert.deepEqual(page.events.map(([name]) => name), ["confirm", "busy", "queue", "detail-loading", "list", "busy"]);
    const [, options, selected, shown] = page.events.find(([name]) => name === "list");
    assert.deepEqual(options, { preserve_selection: true });
    assert.equal(selected, key("C"));
    assert.equal(shown, null, "the finished document's detail is not kept");
    assert.equal(page.selected_by_source.approvals, key("C"));
    assert.equal(page.state.action_busy, false);
    assert.notEqual(page.state.detail, detail);
  }

  // The last document of the list hands over to the one before it; a lone one to nothing.
  {
    const last = makePage({ selected: "C" });
    await last.apply_approval_action("جاري التصنيع");
    assert.equal(last.state.selected_name, key("B"));
    const lone = makePage({ names: ["A"], selected: "A" });
    await lone.apply_approval_action("جاري التصنيع");
    assert.equal(lone.state.selected_name, null);
    assert.equal(lone.next_item_key("missing"), null);
  }

  // Cancelling asks with more weight.
  {
    const page = makePage();
    page.respond = async () => ({ workflow_state: "Cancelled" });
    await page.apply_approval_action("Cancel");
    assert.equal(page.confirmation.danger, true);
    assert.equal(page.confirmation.confirm_label, "إلغاء");
    assert.match(page.confirmation.message, /class="mf-confirm-warning">تنبيه: هذا الإجراء يلغي المستند\./);
    assert.equal(page.calls[0].args.action, "Cancel", "the server gets the workflow's own action name");
    assert.equal(alerts[0].message, "B: صار في مرحلة «ملغي»");
  }

  // --- not confirmed, or the page moved while the question was open -------------------
  {
    const declined = makePage();
    declined.confirm = false;
    assert.equal(await declined.apply_approval_action("تم التوريد"), false);
    assert.deepEqual(declined.calls, []);
    assert.deepEqual(declined.events, [["confirm"]]);

    const moved = makePage();
    moved.confirm = () => { moved.state.selected_name = key("A"); return true; };
    assert.equal(await moved.apply_approval_action("تم التوريد"), false);
    assert.deepEqual(moved.calls, []);

    const refreshed = makePage();
    refreshed.confirm = () => { refreshed.state.detail = { ...refreshed.state.detail }; return true; };
    assert.equal(await refreshed.apply_approval_action("تم التوريد"), false);
    assert.deepEqual(refreshed.calls, [], "a detail that was read again is confirmed again");

    const left = makePage();
    left.confirm = () => { left.state.source = "followups"; return true; };
    assert.equal(await left.apply_approval_action("تم التوريد"), false);
    assert.deepEqual(left.calls, []);
  }

  // --- never without a direct worklist, a known action and the stage on screen ----------
  {
    for (const page of [
      makePage({ direct: false }),
      makePage({ selected: null }),
      Object.assign(makePage(), { busy: true }),
    ]) {
      if (page.busy) page.state.action_busy = true;
      assert.equal(await page.apply_approval_action("تم التوريد"), false);
      assert.deepEqual(page.calls, []);
      assert.deepEqual(page.events, []);
    }
    const unknown = makePage();
    assert.equal(await unknown.apply_approval_action("اعتماد غير معروض"), false);
    assert.deepEqual(unknown.events, []);
    const stageless = makePage();
    stageless.state.detail.workflow_state = "";
    assert.equal(await stageless.apply_approval_action("تم التوريد"), false);
    assert.deepEqual(stageless.events, []);
  }

  // --- refused by the server ---------------------------------------------------
  {
    // The framework has already shown the server's own words: no second dialog.
    const explained = makePage();
    explained.respond = async () => {
      throw { responseJSON: { exc_type: "ValidationError", _server_messages: "[\"تغيّرت مرحلة المستند منذ عرضه\"]" } };
    };
    assert.equal(await explained.apply_approval_action("تم التوريد"), false);
    assert.equal(explained.events.some(([name]) => name === "generic-error"), false);
    // The document is read again where it stands, and stays selected.
    const [, options, selected, shown] = explained.events.find(([name]) => name === "list");
    assert.deepEqual(options, { preserve_selection: true });
    assert.equal(selected, key("B"));
    assert.equal(shown, null);
    assert.equal(explained.state.action_busy, false);
    assert.equal(alerts.length, 0);
    assert.equal(explained.events.some(([name]) => name === "queue"), false, "the employee stays on the document");

    const silent = makePage();
    silent.respond = async () => { throw new Error("network"); };
    assert.equal(await silent.apply_approval_action("تم التوريد"), false);
    assert.equal(silent.events.filter(([name]) => name === "generic-error").length, 1);
    assert.equal(silent.state.action_busy, false);

    const page = makePage();
    assert.equal(page.server_explained({ responseJSON: { _server_messages: "[]" } }), true);
    assert.equal(page.server_explained({ responseJSON: { _error_message: "غير مسموح" } }), true);
    assert.equal(page.server_explained({ responseJSON: {} }), false);
    assert.equal(page.server_explained(new Error("x")), false);
    assert.equal(page.server_explained(null), false);
  }

  // --- styles ------------------------------------------------------------------
  {
    assert.match(css, /\.mf-detail-actions\.is-approval\.has-actions \{[^}]*direction: rtl;[^}]*flex-wrap: wrap;/);
    assert.match(css, /\.mf-action-btn\.is-danger \{[^}]*color: var\(--mf-red\);/);
    assert.match(css, /\.mf-rtl-dialog \.mf-confirm-warning \{/);
  }

  console.log("approval action tests passed");
}

main().catch((error) => { console.error(error); process.exit(1); });
