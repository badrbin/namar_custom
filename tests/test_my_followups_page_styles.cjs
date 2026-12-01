const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const css = fs.readFileSync(
  path.join(__dirname, "..", "namar_custom", "namar_custom", "page", "my_followups", "my_followups.css"),
  "utf8"
);

function declarations(selector) {
  const blocks = [];
  const pattern = /(^|\n)([^\n{}]+) \{\n([^}]*)\}/g;
  for (const match of css.matchAll(pattern)) {
    if (match[2].trim() === selector) blocks.push(match[3]);
  }
  assert.equal(blocks.length, 1, `expected one top-level rule for ${selector}`);
  return blocks[0];
}

// The Arabic page keeps its text on the right when Desk itself is left-to-right
// (interface language English), exactly as it looks under the Arabic interface.
assert.match(declarations(".mf-page"), /\n\ttext-align: right;\n/);

// Frappe's own `.icon { margin: 0 auto }` would otherwise take the free space of
// the button and push the label away from the centre.
assert.match(declarations(".mf-action-btn .icon"), /^\tmargin: 0;\n$/);

// Frappe icons are drawn with var(--icon-stroke), not with the inherited stroke,
// so a dark button has to hand its text colour to that variable.
const primaryIcon = declarations(".mf-action-btn.is-primary .icon");
assert.match(primaryIcon, /\t--icon-stroke: currentColor;\n/);
assert.match(primaryIcon, /\tcolor: var\(--mf-on-dark\);\n/);

// The main button follows the theme: dark with white text on a light Desk, and the
// reverse on a dark one, where a dark button would disappear into the panel.
const page = declarations(".mf-page");
assert.match(page, /\t--mf-dark: #20262c;\n/);
assert.match(page, /\t--mf-on-dark: #ffffff;\n/);
const darkTheme = declarations('[data-theme="dark"] .mf-page');
assert.match(darkTheme, /\t--mf-dark: var\(--text-color, #f3f3f3\);\n/);
assert.match(darkTheme, /\t--mf-on-dark: var\(--bg-color, #171717\);\n/);
const primary = declarations(".mf-action-btn.is-primary");
assert.match(primary, /\tbackground: var\(--mf-dark\);\n/);
assert.match(primary, /\tcolor: var\(--mf-on-dark\);\n/);

// What is written on the light green follow-up card is dark in both themes.
assert.match(css, /\n\.mf-converted-followup-card \{\n[^}]*\tcolor: #1f272e;\n/);

console.log("my_followups page style tests passed");
