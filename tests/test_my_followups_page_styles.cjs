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
assert.match(primaryIcon, /\tcolor: #ffffff;\n/);

console.log("my_followups page style tests passed");
