// A small fake DOM for the tests of the views that build their screens with js/dom.js `el` (the pair explorer, the daily
// report): elements with children, attributes, properties, classes, listeners and a querySelector for "#id", ".class" and a
// tag name. Text only, as the page builds it: nothing here parses HTML.
import assert from "node:assert/strict";

export class FakeText {
  constructor(text) { this.data = String(text); this.parent = null; }
  get textContent() { return this.data; }
}

export class FakeElement {
  constructor(tag, ownerDocument) {
    this.tagName = tag.toUpperCase();
    this.ownerDocument = ownerDocument;
    this.parent = null;
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.className = "";
    this.id = "";
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.title = "";
    this.style = {};
    this.dataset = {};
  }
  get classList() {
    const names = () => this.className.split(/\s+/).filter(Boolean);
    const set = (list) => { this.className = [...new Set(list)].join(" "); };
    return {
      contains: (name) => names().includes(name),
      add: (...more) => set([...names(), ...more]),
      remove: (...gone) => set(names().filter((n) => !gone.includes(n))),
      toggle: (name, on = !names().includes(name)) => { set(on ? [...names(), name] : names().filter((n) => n !== name)); return on; },
    };
  }
  append(...nodes) {
    for (const n of nodes) {
      const node = typeof n === "string" ? new FakeText(n) : n;
      node.parent?.children.splice(node.parent.children.indexOf(node), 1);
      node.parent = this;
      this.children.push(node);
    }
  }
  appendChild(node) { this.append(node); return node; }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parent = null;
    this.children = [];
    this.append(...nodes);
  }
  remove() { this.parent?.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  hasAttribute(name) { return name in this.attributes; }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] ?? []).filter((f) => f !== fn); }
  /** Calls the listeners of `type` with an event; its `defaultPrevented` says whether one called preventDefault(). */
  dispatch(type, init = {}) {
    const event = { type, target: this, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...init };
    for (const fn of [...(this.listeners[type] ?? [])]) fn(event);
    return event;
  }
  click() { return this.dispatch("click"); }
  focus() { this.ownerDocument.activeElement = this; }
  get textContent() { return this.children.map((c) => c.textContent).join(""); }
  set textContent(text) { this.replaceChildren(...(text === "" || text === null || text === undefined ? [] : [String(text)])); }
  querySelectorAll(selector) {
    const test = selector.startsWith("#") ? (n) => n.id === selector.slice(1)
      : selector.startsWith(".") ? (n) => n.classList.contains(selector.slice(1))
      : (n) => n.tagName === selector.toUpperCase();
    return all(this, test).filter((n) => n !== this);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
}

export function fakeDocument() {
  const doc = { activeElement: null };
  doc.createElement = (tag) => new FakeElement(tag, doc);
  doc.createTextNode = (text) => new FakeText(text);
  doc.body = doc.createElement("body");
  doc.documentElement = doc.createElement("html");
  return doc;
}

/** The frame of the page (#frame with #rail, #main and #panel, the panel hidden), in a new fake document. */
export function fakeFrame() {
  const doc = fakeDocument();
  const frame = doc.createElement("div");
  frame.id = "frame";
  for (const id of ["rail", "main", "panel"]) {
    const area = doc.createElement(id === "main" ? "main" : "aside");
    area.id = id;
    frame.append(area);
  }
  frame.querySelector("#panel").hidden = true;
  doc.body.append(frame);
  return { doc, frame, rail: frame.querySelector("#rail"), main: frame.querySelector("#main"), panel: frame.querySelector("#panel") };
}

/** Every element under `node` (itself included) for which `test` is true, in document order. */
export function all(node, test) {
  const found = [];
  const walk = (n) => {
    if (n instanceof FakeText) return;
    if (test(n)) found.push(n);
    for (const c of n.children) walk(c);
  };
  walk(node);
  return found;
}

/** The one element under `node` for which `test` is true (fails the test when there are none or several). */
export function one(node, test) {
  const found = all(node, test);
  assert.equal(found.length, 1, `expected one element, found ${found.length}`);
  return found[0];
}

/** The element with the headless page check's hook `data-check="<name>"` (js/dom.js sets it as an attribute). */
export const byCheck = (node, name) => one(node, (n) => n.attributes["data-check"] === name);

/** The elements of tag `tag` whose text is `text`. */
export const withText = (node, tag, text) => all(node, (n) => n.tagName === tag.toUpperCase() && n.textContent === text);

/** Lets every promise that is ready run (several turns of the event loop). */
export const flush = async (turns = 5) => { for (let i = 0; i < turns; i++) await new Promise((resolve) => setImmediate(resolve)); };
