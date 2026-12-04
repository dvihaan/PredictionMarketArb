// Tests for js/dom.js (the element helper and the Copy button shared by the modes):
//     node --test infra/site/test/
import assert from "node:assert/strict";
import test from "node:test";

import { copyOnClick, el } from "../js/dom.js";

/** The little of a document `el` needs: elements are plain data. */
function fakeDoc() {
  return {
    createElement: (tag) => ({
      tag, attrs: {}, children: [],
      setAttribute(name, value) { this.attrs[name] = value; },
      append(...nodes) { this.children.push(...nodes); },
    }),
  };
}

test("el: properties are properties, role, aria-* and data-* are attributes, children go in as given (text stays text)", () => {
  const doc = fakeDoc();
  const child = el(doc, "b", {}, "bold");
  const e = el(doc, "div", { className: "x", hidden: true, role: "status", "aria-label": "Box", "data-check": "run" }, "a <b>not html</b>", child);
  assert.equal(e.tag, "div");
  assert.deepEqual([e.className, e.hidden], ["x", true]);
  assert.deepEqual(e.attrs, { role: "status", "aria-label": "Box", "data-check": "run" });
  assert.deepEqual(e.children, ["a <b>not html</b>", child]);
  assert.deepEqual(child.children, ["bold"]);
});

/** A button that records its label and its click handler, with `navigator.clipboard` faked (and the timers, once per test). */
function copyFixture(t, write) {
  const written = [];
  const button = { textContent: "Copy", click: null, addEventListener(type, fn) { if (type === "click") this.click = fn; } };
  const had = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { clipboard: { writeText: async (text) => { written.push(text); return write?.(text); } } } });
  t.after(() => { if (had) Object.defineProperty(globalThis, "navigator", had); else delete globalThis.navigator; });
  return { button, written };
}

test("copyOnClick: copies the text it is asked for at the click, says Copied, and goes back to Copy", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { button, written } = copyFixture(t);
  let text = "SELECT 1";
  copyOnClick(button, () => text);
  text = "SELECT 2";                                              // changed after the button was set up: the click reads it then
  await button.click();
  assert.deepEqual(written, ["SELECT 2"]);
  assert.equal(button.textContent, "Copied");
  t.mock.timers.tick(1500);
  assert.equal(button.textContent, "Copy");
});

test("copyOnClick: says Not copied when the browser refuses, and does nothing when there is no text", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const refuse = copyFixture(t, () => { throw new Error("denied"); });
  copyOnClick(refuse.button, () => "SELECT 1");
  await refuse.button.click();
  assert.equal(refuse.button.textContent, "Not copied");
  t.mock.timers.tick(1500);
  assert.equal(refuse.button.textContent, "Copy");

  const none = copyFixture(t);
  copyOnClick(none.button, () => null);
  await none.button.click();
  assert.deepEqual(none.written, []);
  assert.equal(none.button.textContent, "Copy");
});
