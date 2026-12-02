// The reply box of the inbox: which way it reads, where the list of names opens in
// right-to-left text, and a lone "@" typed first in an empty box.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const assetPath = path.join(__dirname, "..", "namar_custom", "namar_custom", "page", "my_followups", "my_followups.js");
const source = fs.readFileSync(assetPath, "utf8");
const css = fs.readFileSync(path.join(path.dirname(assetPath), "my_followups.css"), "utf8");

const timers = [];
let editor = null;
const context = {
  console, Date, Promise, URL, URLSearchParams, Intl,
  __: (text) => text,
  $: () => ({ trigger: () => {}, on: () => {} }),
  frappe: {
    pages: { "my-followups": {} },
    utils: { debounce: (callback) => callback },
    ui: { form: { make_control: (options) => { editor.options = options; return editor.control; } } },
  },
  window: {
    location: { href: "https://test.example.com/app/my-followups", search: "" },
    setTimeout: (callback) => { timers.push(callback); return timers.length; },
    getComputedStyle: (element) => ({ direction: element.getAttribute("dir") || "ltr" }),
  },
};
vm.runInNewContext(`${source}\nglobalThis.Page = NamarMyFollowups;`, context, { filename: assetPath });

// The editor as the framework hands it over: its list of names opens at the "@" and runs
// to the right, whatever the direction of the text.
function makeEditor({ box = 720, list = 270, module = {} } = {}) {
  const attributes = {};
  const handlers = { "text-change": [] };
  const container = { clientWidth: box };
  const mention = module === null ? null : {
    options: { source: "the framework's own search" },
    mentionContainer: { offsetWidth: list, style: {}, parentNode: container },
    mentionCharPos: 0,
    isOpen: false,
    placed: 0,
    looked: 0,
    setMentionContainerPosition() {
      this.placed += 1;
      this.mentionContainer.style.left = `${quill.at.left}px`;
    },
    onSomethingChange() { this.looked += 1; },
    ...module,
  };
  const quill = {
    at: { left: 690, right: 704 },
    asked: [],
    root: {
      dataset: {},
      textContent: "",
      getAttribute: (name) => attributes[name] ?? null,
      setAttribute: (name, value) => { attributes[name] = value; },
    },
    container,
    on: (name, handler) => { (handlers[name] = handlers[name] || []).push(handler); },
    getModule: (name) => (name === "mention" ? mention : null),
    getBounds: (index, length) => { quill.asked.push([index, length]); return quill.at; },
  };
  return {
    quill, mention, attributes, control: { quill },
    type(text, sourceName = "user") {
      quill.root.textContent = text;
      for (const handler of handlers["text-change"]) handler({}, {}, sourceName);
    },
  };
}

function start(options) {
  editor = makeEditor(options);
  timers.length = 0;
  const page = Object.create(context.Page.prototype);
  page.state = { selected_name: "THREAD-1", reply_request_id: "sent-before" };
  page.$detail = { find: () => ({ length: 1 }) };
  page.mentions_api = "namar_custom.mentions.api";
  page.init_mention_reply_editor();
  return page;
}

const left = () => editor.mention.mentionContainer.style.left;

// An empty box follows the Arabic page: the caret and a lone "@" stand at the right,
// where the first Arabic letter keeps them.
let page = start();
assert.equal(editor.attributes.dir, "rtl");
editor.type("@");
assert.equal(editor.attributes.dir, "rtl");
editor.type("@ما");
assert.equal(editor.attributes.dir, "rtl");
// Latin letters alone read from the left; an Arabic word anywhere brings the box back.
editor.type("@ma");
assert.equal(editor.attributes.dir, "ltr");
editor.type("@ma ثم");
assert.equal(editor.attributes.dir, "rtl");
// A mentioned name is text of the reply although the editor keeps it as an object:
// the page reads what is shown, so "ok" after an Arabic name stays right-to-left.
editor.type("@محمود الجمال ok");
assert.equal(editor.attributes.dir, "rtl");
editor.type("");
assert.equal(editor.attributes.dir, "rtl");
assert.equal(editor.quill.root.id, "mf-mention-reply-input");
// Typing makes the reply a new one: the number of the last sending is dropped.
assert.equal(page.state.reply_request_id, null);

// Right-to-left: the "@" stands at the right edge of the box. The framework would open
// the 270px list at 690px and let it run to 960px, out of a box 720px wide; here the
// list ends at the "@" and opens towards the left, the way the text runs.
page = start();
editor.mention.mentionCharPos = 5;
editor.mention.setMentionContainerPosition();
assert.equal(left(), "434px");
assert.deepEqual(editor.quill.asked.at(-1), [5, 1], "measures the '@' itself, not only where it starts");
// A long line: the "@" has moved far to the left, and the list stays inside the box.
editor.quill.at = { left: 86, right: 100 };
editor.mention.setMentionContainerPosition();
assert.equal(left(), "0px");

// Left-to-right text opens the list from the "@" to the right, as the framework does,
// and keeps it inside the box at its right edge.
editor.type("@ma");
editor.quill.at = { left: 16, right: 30 };
editor.mention.setMentionContainerPosition();
assert.equal(left(), "16px");
editor.quill.at = { left: 600, right: 614 };
editor.mention.setMentionContainerPosition();
assert.equal(left(), "450px");

// A box narrower than the list, as on a small phone: the list starts at the box's edge.
page = start({ box: 240 });
editor.mention.setMentionContainerPosition();
assert.equal(left(), "0px");

// A list that a later framework keeps elsewhere on the page is measured from there, not
// from the reply box: its place is left to the framework.
page = start();
editor.mention.mentionContainer.parentNode = { nodeName: "BODY" };
editor.mention.setMentionContainerPosition();
assert.equal(left(), "690px");
assert.equal(editor.quill.asked.length, 0);

// When the first Latin letter turns the box, an open list moves with its "@" at once
// and does not wait for the new names.
page = start();
editor.type("@");
assert.equal(editor.mention.placed, 0, "a closed list is left alone");
editor.mention.isOpen = true;
editor.quill.at = { left: 16, right: 30 };
editor.type("@m");
assert.equal(editor.attributes.dir, "ltr");
assert.equal(editor.mention.placed, 1);
assert.equal(left(), "16px");
editor.type("@ma");
assert.equal(editor.mention.placed, 1, "nothing moves while the direction stays");

// The first letter of an empty line reaches the framework's list before the editor has
// put the caret back, so the list looks once more when the caret has settled.
page = start();
editor.type("@");
assert.equal(editor.mention.looked, 0);
assert.equal(timers.length, 1);
timers.shift()();
assert.equal(editor.mention.looked, 1);
// What the page itself writes into the box asks for no second look.
editor.type("", "api");
editor.type("", "silent");
assert.equal(timers.length, 0);
// A look that was waiting when the employee opened another message is dropped.
editor.type("@");
page.mention_reply_control = { quill: {} };
timers.shift()();
assert.equal(editor.mention.looked, 1);

// The search is the page's own: the names an employee may mention on this document.
page = start();
assert.equal(typeof editor.mention.options.source, "function");
const asked = [];
page.call = async (method, args, api) => { asked.push([method, args, api]); return [{ id: "a@example.com", value: "أحمد" }]; };
let shown = null;
editor.mention.options.source("احمد", (rows, term) => { shown = [rows, term]; });

// A framework whose list keeps these parts under other names: the box still works with
// the framework's own placing, and nothing breaks.
page = start({ module: { setMentionContainerPosition: undefined, onSomethingChange: undefined } });
assert.equal(typeof editor.mention.options.source, "function");
editor.type("@ما");
assert.equal(editor.attributes.dir, "rtl");
assert.equal(timers.length, 0);
// An editor without mentions at all.
page = start({ module: null });
editor.type("@ma");
assert.equal(editor.attributes.dir, "ltr");

// The list never grows wider than the reply box, and it is the container that scrolls:
// the framework keeps the chosen name in view through it.
function declarations(selector) {
  const blocks = [...css.matchAll(/(^|\n)([^\n{}]+) \{\n([^}]*)\}/g)].filter((match) => match[2].trim() === selector);
  assert.equal(blocks.length, 1, `expected one top-level rule for ${selector}`);
  return blocks[0][3];
}
const container = declarations(".mf-mention-reply-editor .ql-mention-list-container");
assert.match(container, /\tmax-width: 100%;\n/);
assert.match(container, /\tmax-height: 240px;\n/);
assert.match(container, /\toverflow-y: auto;\n/);
const names = declarations(".mf-mention-reply-editor .ql-mention-list");
assert.match(names, /\tmax-height: none;\n/);
assert.match(names, /\toverflow: visible;\n/);

setImmediate(() => {
  // Copied through JSON: what the page builds belongs to its own script context.
  const plain = (value) => JSON.parse(JSON.stringify(value));
  assert.deepEqual(plain(asked), [["search_reply_mentions", { thread_name: "THREAD-1", search_term: "احمد" }, "namar_custom.mentions.api"]]);
  assert.deepEqual(plain(shown), [[{ id: "a@example.com", value: "أحمد" }], "احمد"]);
  console.log("my_followups reply mention tests passed");
});
