// Navbar badge when the server reads the approval worklist directly ("direct" mode).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const assetPath = path.join(__dirname, "..", "namar_custom", "public", "js", "namar_custom_my_followups_navbar.bundle.js");
const source = fs.readFileSync(assetPath, "utf8");
const testHooks = { skip_auto_start: true };
const calls = [];
const resolvers = [];
const timers = new Map();
const realtime = new Map();
let timerSerial = 0;
let now = 1_000_000;
const stub = { length: 0 };
for (const method of ["off", "on", "remove", "toggleClass", "attr", "removeAttr", "find", "first", "slice", "after", "prop", "text"]) {
  stub[method] = () => stub;
}
const context = {
  console, Promise,
  Date: { now: () => now },
  Math: Object.assign(Object.create(Math), { random: () => 0 }),
  setTimeout: (callback, delay) => { const id = ++timerSerial; timers.set(id, { callback, delay }); return id; },
  clearTimeout: (id) => timers.delete(id),
  setInterval: () => ++timerSerial,
  clearInterval: () => {},
  document: { hidden: false },
  location: { assign: () => {} },
  frappe: {
    realtime: { on: (event, handler) => realtime.set(event, handler), off: () => {} },
    call: (options) => { calls.push(options); return new Promise((resolve) => resolvers.push(resolve)); },
  },
  $: () => stub,
  __namar_my_followups_navbar_test__: testHooks,
};
context.window = context;
vm.runInNewContext(source, context, { filename: assetPath });
const { NamarMyFollowupsNavbar, normalize_counts, badge_view } = testHooks;

const response = (approvals, extra = {}) => ({ message: {
  counts: { mentions: 2, followups: 9, approvals, total: 11 + approvals },
  attention_counts: { mentions: 2, followups: 4, approvals, total: 6 + approvals },
  approval_status: "ready", ...extra,
} });
const flush = () => new Promise((resolve) => setImmediate(resolve));

async function loaded(extra) {
  timers.clear();
  calls.length = 0;
  resolvers.length = 0;
  const navbar = new NamarMyFollowupsNavbar();
  navbar.start();
  const pending = navbar.refresh(true);
  await flush();   // the request is issued from a microtask
  resolvers.shift()(response(41, extra));
  await pending;
  return navbar;
}

async function main() {
  // The mode is carried only when the server says so; the old contract is unchanged.
  assert.equal(normalize_counts(response(41, { approval_mode: "direct" })).approval_mode, "direct");
  assert.equal("approval_mode" in normalize_counts(response(41)), false);
  assert.equal("approval_mode" in normalize_counts(response(41, { approval_mode: "other" })), false);

  // The projection's broadcast does not blank a direct counter...
  {
    const navbar = await loaded({ approval_mode: "direct" });
    realtime.get("namar_approvals_changed")();
    assert.equal(navbar.counts.approvals, 41);
    assert.equal(navbar.counts.approval_status, "ready");
    assert.equal(badge_view(navbar.counts).sources[2].text, "41");
    assert.equal(timers.size, 0);
    navbar.destroy();
  }
  // ...and still does when the projection is what serves the counter.
  {
    const navbar = await loaded();
    realtime.get("namar_approvals_changed")();
    assert.equal(navbar.counts.approvals, null);
    assert.equal(navbar.counts.approval_status, "updating");
    assert.equal(badge_view(navbar.counts).sources[2].text, "…");
    navbar.destroy();
  }

  // The page's direct total is merged as is; a projection total still forces a re-read.
  {
    const navbar = await loaded({ approval_mode: "direct" });
    navbar.merge_source_count({ source: "approvals", count: 39, approval_status: "ready", approval_mode: "direct" });
    assert.equal(navbar.counts.approvals, 39);
    assert.equal(navbar.counts.total, 2 + 4 + 39);
    assert.equal(navbar.counts.approval_status, "ready");
    assert.equal(calls.length, 1, "no extra request for a number the page already has");
    navbar.destroy();
  }
  {
    const navbar = await loaded();
    navbar.merge_source_count({ source: "approvals", count: 39, approval_status: "ready" });
    assert.equal(navbar.counts.approvals, null);
    assert.equal(navbar.counts.approval_status, "updating");
    navbar.destroy();
  }

  // After an unavailable counter, a direct page total makes the badge whole again.
  {
    const navbar = await loaded({ approval_mode: "direct" });
    navbar.merge_source_count({ source: "approvals", count: null, approval_status: "error" });
    assert.equal(badge_view(navbar.counts).sources[2].text, "—");
    navbar.merge_source_count({ source: "approvals", count: 7, approval_status: "ready", approval_mode: "direct" });
    assert.equal(navbar.counts.approvals, 7);
    assert.equal(navbar.counts.approval_status, "ready");
    assert.equal(navbar.counts.total, 13);
    assert.equal(timers.size, 0);
    navbar.destroy();
  }

  await flush();
  console.log("direct navbar tests passed");
}

main().catch((error) => { console.error(error); process.exit(1); });
