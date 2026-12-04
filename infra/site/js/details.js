// What the page says about a question, on demand, all built from the query file's own header (so it always matches the query):
//   - a hover card (after 300 ms on the pointer or on keyboard focus): asks, why, the claim it tests, what one row is, the
//     filters, the first caveat, "Open Qn" and "Pin details";
//   - a pinned panel (#panel) with everything, which follows the hovered or the open question; ✕ closes it; the ⓘ next to each
//     question opens it too (the way to it on a touch screen);
//   - the "All questions" page: every question's card in one page, with a search over title, asks and why.
//
// Everything before "the screens" is pure (no DOM), so Node tests it. Text only: every word on a card goes in as text, never
// as HTML (a header is a file in the repository, but nothing here relies on that).
//
//     const details = mountDetails(root, ctx);       // after guided mode has built the list in #rail; details.pin(id)
//     renderAllQuestions(container, ctx, details);

export const CARD_DELAY_MS = 300;                           // the pointer or focus rests on a question this long, then the card
export const CARD_GRACE_MS = 150;                           // the card stays this long after the pointer leaves, to be reached

// ---- sentences -----------------------------------------------------------------------------------------------------------

// A sentence ends at . ! or ? (and any closing bracket or quote after it) and a space, when a capital letter, a digit, a quote
// or a bracket comes next: "0.5¢" has no space after its point, "e.g. 50 ms" is spelled out below, and a lower-case word after
// a full stop does not begin a sentence.
const BOUNDARY = /[.!?]["')\]]*\s+(?=[A-Z0-9"'([])/g;
const ABBREVIATION = /(?:^|[^A-Za-z])(?:e\.g|i\.e|vs|cf|approx)$/i;

/** The sentences of `text` (a header's caveats are a paragraph), each trimmed, white space made single. */
export function splitSentences(text) {
  const s = String(text ?? "").replace(/\s+/g, " ").trim();
  const out = [];
  let start = 0;
  for (const m of s.matchAll(BOUNDARY)) {
    if (s[m.index] === "." && ABBREVIATION.test(s.slice(start, m.index))) continue;
    out.push(s.slice(start, m.index + m[0].length).trim());
    start = m.index + m[0].length;
  }
  out.push(s.slice(start).trim());
  return out.filter((sentence) => sentence !== "");
}

// ---- what a card says ----------------------------------------------------------------------------------------------------

const TITLE = /^(Q[0-9A-Za-z]+)\. (.+)$/s;

/** "Q4" of the title "Q4. Survival by reaction time". */
export function questionNumber(title) {
  return TITLE.exec(title)?.[1] ?? title;
}

/** "Survival by reaction time" of the title "Q4. Survival by reaction time". */
export function questionName(title) {
  return TITLE.exec(title)?.[2] ?? title;
}

const CLAIMS = { "claim 1": "gaps exist", "claim 2": "they can be traded" };   // docs/RESEARCH_QUESTIONS.md §2

/** The line about the claim a question tests ("Tests claim 2: they can be traded"); "" for a question that tests none. */
export function claimText(tests) {
  const t = String(tests ?? "").trim();
  if (t === "" || t === "none") return "";
  if (t === "both") return "Tests both claims: gaps exist, and they can be traded";
  return t in CLAIMS ? `Tests ${t}: ${CLAIMS[t]}` : `Tests ${t}`;
}

/** Where a question can run, from its header's `engines:` ("both") and the index's engine note ("athena"). */
export function enginesText(engines, note) {
  const e = String(engines ?? "").trim();
  const text = e === "both" ? "browser and Athena" : e === "browser" ? "browser only" : e === "athena" ? "Athena only" : e;
  return note === "athena" && e === "both" ? `${text} (Athena unless you choose the browser)` : text;
}

/** What the card and the panel show of a question: `query` is the parsed file (js/library.js), `entry` its line of the index. */
export function cardModel(query, entry) {
  const meta = query.meta;
  return {
    number: questionNumber(query.title),
    title: questionName(query.title),
    asks: meta.asks ?? "",
    why: meta.why ?? "",
    tests: meta.tests ?? "",
    row: meta.row ?? "",
    filters: query.params.map((p) => p.label),
    caveats: splitSentences(meta.caveats),
    data: meta.data ?? "",
    engines: enginesText(meta.engines, entry?.engine_note),
  };
}

/** The words of a search: letters and digits, lower case ("fill rates?" is "fill", "rates"). */
const wordsOf = (text) => String(text ?? "").toLowerCase().split(/[^\p{L}\p{N}]+/u).filter((w) => w !== "");

/** Whether a card matches a search: every word of it is in the question's number, title, asks or why (case does not matter). */
export function matchesSearch(model, text) {
  const haystack = `${model.number} ${model.title} ${model.asks} ${model.why}`.toLowerCase();
  return wordsOf(text).every((word) => haystack.includes(word));
}

// ---- where the card goes and when -----------------------------------------------------------------------------------------

/** {left, top} (window coordinates) for a card of `size` shown for the list row `row` (a client rect): beside the row, or under
 *  it when there is no room beside it, and always inside the `viewport` ({width, height}). */
export function cardPosition(row, size, viewport, gap = 8) {
  let left = row.right + gap;
  let top = row.top - gap;
  if (left + size.width + gap > viewport.width) {
    left = row.left;
    top = row.bottom + gap;
  }
  return {
    left: Math.max(gap, Math.min(left, viewport.width - size.width - gap)),
    top: Math.max(gap, Math.min(top, viewport.height - size.height - gap)),
  };
}

/** Whether the pinned panel (a client rect) has to be scrolled to: its top is not on the screen (at phone width it is a block of the
 *  page, which may be under the results or above the card that was pressed). Beside the page it is already in view. */
export function panelOffScreen(rect, viewportHeight) {
  return rect.top < 0 || rect.top >= viewportHeight;
}

/** When the hover card is shown (`show(id)`) and taken away (`hide()`): `enter(id)` when the pointer or focus reaches a question,
 *  `leave()` when it goes; `cardEnter()` and `cardLeave()` for the card itself (the pointer may move onto it to press a button);
 *  `dismiss()` closes it now, `dispose()` ends it for good (the list it belonged to is gone: timers cancelled, nothing is shown or
 *  hidden any more). The card appears `delay` ms after arriving, goes `grace` ms after leaving, and moves at once from
 *  one question to the next while one is open. `setTimer` and `clearTimer` are setTimeout and clearTimeout (a test passes its own). */
export function createHoverCard({ show, hide, delay = CARD_DELAY_MS, grace = CARD_GRACE_MS, setTimer = setTimeout, clearTimer = clearTimeout }) {
  let shown = null;                                   // the id of the card that is open
  let waiting = null;                                 // the timer before a card appears
  let leaving = null;                                 // the timer before the card goes
  let disposed = false;
  const stopWaiting = () => { if (waiting !== null) clearTimer(waiting); waiting = null; };
  const stopLeaving = () => { if (leaving !== null) clearTimer(leaving); leaving = null; };
  return {
    enter(id) {
      if (disposed) return;
      stopLeaving();
      stopWaiting();
      if (shown === id) return;
      const open = () => { waiting = null; shown = id; show(id); };
      if (shown !== null) open();
      else waiting = setTimer(open, delay);
    },
    leave() {
      stopWaiting();
      if (shown === null || disposed) return;
      stopLeaving();
      leaving = setTimer(() => { leaving = null; shown = null; hide(); }, grace);
    },
    cardEnter() { stopLeaving(); },
    cardLeave() { this.leave(); },
    dismiss() {
      stopWaiting();
      stopLeaving();
      if (shown !== null) { shown = null; if (!disposed) hide(); }
    },
    dispose() {
      disposed = true;
      stopWaiting();
      stopLeaving();
    },
  };
}

// ---- the screens ---------------------------------------------------------------------------------------------------------

/** An element of `doc` with these properties and children (text or elements); text goes in as text. `role` and `aria-*` are
 *  attributes, the rest are properties (className, textContent, hidden, ...). */
export function el(doc, tag, props = {}, ...children) {
  const e = doc.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name === "role" || name.startsWith("aria-")) e.setAttribute(name, value);
    else e[name] = value;
  }
  e.append(...children);
  return e;
}

const GUIDED = "#guided/";

/** Label and text of one part of a card. */
const part = (doc, label, ...content) => [el(doc, "div", { className: "lab" }, label), el(doc, "div", { className: "val" }, ...content)];

/** The card of a question (the hover card's content, and a card on the All questions page): `onOpen(id)`, `onPin(id)`. */
function buildCard(doc, id, model, { onOpen, onPin }) {
  const claim = claimText(model.tests);
  const rest = model.caveats.length - 1;
  const open = el(doc, "button", { type: "button", className: "primary" }, `Open ${model.number}`);
  open.addEventListener("click", () => onOpen(id));
  const pin = el(doc, "button", { type: "button" }, "Pin details");
  pin.addEventListener("click", () => onPin(id));
  return el(doc, "div", { className: "qcard" },
    el(doc, "h4", {}, `${model.number} · ${model.title}`),
    ...part(doc, "What it asks", model.asks),
    ...part(doc, "Why it matters", model.why),
    ...(claim ? [el(doc, "div", {}, el(doc, "span", { className: "claim" }, claim))] : []),
    ...part(doc, "One row is", model.row),
    ...part(doc, "Filters", model.filters.join(", ")),
    ...part(doc, `Caveats (${model.caveats.length})`, model.caveats[0] ?? "",
            ...(rest > 0 ? [" ", el(doc, "span", { className: "muted" }, `${rest} more in the details`)] : [])),
    el(doc, "div", { className: "acts" }, open, pin));
}

/** Everything about a question, for the pinned panel: `onOpen(id)`, `onClose()`. */
function buildPanel(doc, id, model, { onOpen, onClose }) {
  const claim = claimText(model.tests);
  const close = el(doc, "button", { type: "button", className: "close", title: "Close details" }, "✕");
  close.setAttribute("aria-label", "Close details");
  close.addEventListener("click", onClose);
  const open = el(doc, "button", { type: "button", className: "primary" }, `Open ${model.number}`);
  open.addEventListener("click", () => onOpen(id));
  return el(doc, "div", { className: "qpanel" },
    el(doc, "div", { className: "head" }, el(doc, "h4", {}, `${model.number} · ${model.title}`), close),
    ...(claim ? [el(doc, "div", {}, el(doc, "span", { className: "claim" }, claim))] : []),
    ...part(doc, "What it asks", model.asks),
    ...part(doc, "Why it matters", model.why),
    ...part(doc, "One row is", model.row),
    ...part(doc, "Filters", model.filters.join(", ")),
    el(doc, "div", { className: "lab" }, `Caveats (${model.caveats.length})`),
    el(doc, "ul", {}, ...model.caveats.map((c) => el(doc, "li", {}, c))),
    ...part(doc, "Data and engines", `${model.data} · ${model.engines}`),
    el(doc, "div", { className: "acts" }, open));
}

// Whether the panel is kept open, and the question it was last on. Both survive opening another question (guided mode shows its
// screens again for that), so the All questions page keeps the panel on the question that was being read.
let pinned = false;
let lastBase = null;
let endPrevious = null;                                           // ends the hover card of the list that is on screen

/** Makes the list's questions (the rows of #rail with a data-qid, the open one has a link marked aria-current) show the hover
 *  card and open the panel in #panel. Returns {pin(id)}, which opens the panel for a question (the All questions page uses it). */
export function mountDetails(root, ctx) {
  const doc = root.ownerDocument;
  const rail = root.querySelector("#rail");
  const panel = root.querySelector("#panel");
  const models = new Map(ctx.library.index.queries.map((e) => [e.id, cardModel(ctx.library.queries.get(e.id), e)]));
  const rows = new Map([...rail.querySelectorAll("[data-qid]")].map((row) => [row.dataset.qid, row]));
  // The question the pinned panel returns to when the pointer leaves the list: the open one, else the last one it was on.
  let base = rail.querySelector('a[aria-current="page"]')?.closest("[data-qid]")?.dataset.qid ?? lastBase;
  lastBase = base;

  const open = (id) => ctx.navigate(GUIDED + id);
  const hovering = el(doc, "div", { className: "qhover", hidden: true });
  hovering.setAttribute("role", "group");
  rail.append(hovering);

  const showPanel = (id) => {
    panel.replaceChildren(buildPanel(doc, id, models.get(id), { onOpen: open, onClose: closePanel }));
    panel.hidden = false;
  };
  const closeShown = () => {
    panel.hidden = true;
    panel.replaceChildren();
  };
  function closePanel() {
    pinned = false;
    panel.hidden = true;
    panel.replaceChildren();
  }
  const pin = (id) => {
    pinned = true;
    base = lastBase = id;
    hovering.hidden = true;
    dwell.dismiss();
    showPanel(id);
    if (panelOffScreen(panel.getBoundingClientRect(), globalThis.innerHeight)) panel.scrollIntoView({ block: "start" });   // phone width
  };

  const dwell = createHoverCard({
    show(id) {
      if (pinned) { showPanel(id); return; }                      // the panel follows the question the pointer is on
      const model = models.get(id);
      hovering.setAttribute("aria-label", `${model.number} details`);
      hovering.replaceChildren(buildCard(doc, id, model, { onOpen: open, onPin: pin }));
      rows.get(id)?.after(hovering);                              // next in the tab order after its row
      hovering.hidden = false;
      const view = { width: globalThis.innerWidth, height: globalThis.innerHeight };
      const size = hovering.getBoundingClientRect();
      const at = cardPosition(rows.get(id).getBoundingClientRect(), size, view);
      hovering.style.left = `${at.left}px`;
      hovering.style.top = `${at.top}px`;
    },
    hide() {
      if (!pinned) hovering.hidden = true;
      else if (base !== null) showPanel(base);                    // back to the open question
      else closeShown();                                          // pinned, nothing to go back to: nothing until one is hovered
    },
  });
  endPrevious?.();                                                // the old list is gone: its timers must not paint the new panel
  endPrevious = () => dwell.dispose();
  hovering.addEventListener("mouseenter", () => dwell.cardEnter());
  hovering.addEventListener("mouseleave", () => dwell.cardLeave());
  hovering.addEventListener("focusin", () => dwell.cardEnter());
  hovering.addEventListener("focusout", () => dwell.cardLeave());
  const escape = (e) => { if (e.key === "Escape") dwell.dismiss(); };         // on this mount's own elements: nothing is left behind
  hovering.addEventListener("keydown", escape);

  for (const [id, row] of rows) {
    // The pointer must really move on the row: opening a question shows the list again under a pointer that has not moved, and
    // the card for the question just opened would then cover the filters.
    let waitingForMove = false;
    row.addEventListener("mouseenter", () => { waitingForMove = true; });
    row.addEventListener("mousemove", () => {
      if (!waitingForMove) return;
      waitingForMove = false;
      dwell.enter(id);
    });
    row.addEventListener("mouseleave", () => {
      waitingForMove = false;
      dwell.leave();
    });
    row.addEventListener("focusin", () => dwell.enter(id));
    row.addEventListener("focusout", () => dwell.leave());
    row.addEventListener("keydown", escape);
    row.querySelector("button.i")?.addEventListener("click", () => pin(id));
  }
  if (pinned && models.has(base)) showPanel(base);
  return { pin };
}

/** Draws the All questions page in `container`: a card for every question, by group, and a search over title, asks and why.
 *  `details` is what `mountDetails` returned. */
export function renderAllQuestions(container, ctx, details) {
  const doc = container.ownerDocument;
  const entries = ctx.library.index.queries;
  const open = (id) => ctx.navigate(GUIDED + id);
  const search = el(doc, "input", { type: "search", id: "q-search", placeholder: "Search the questions…" });
  const count = el(doc, "span", { className: "muted" });
  const none = el(doc, "p", { className: "muted", hidden: true }, "No question matches.");
  const cards = [];                                                // {model, card, group}
  const sections = [];                                             // {heading, grid, members}
  const byGroup = new Map();
  for (const e of entries) byGroup.set(e.group, [...(byGroup.get(e.group) ?? []), e]);
  for (const [group, list] of byGroup) {
    const grid = el(doc, "div", { className: "cards" });
    const members = list.map((e) => {
      const model = cardModel(ctx.library.queries.get(e.id), e);
      const card = buildCard(doc, e.id, model, { onOpen: open, onPin: details.pin });
      grid.append(card);
      return { model, card };
    });
    sections.push({ heading: el(doc, "h3", {}, group), grid, members });
    cards.push(...members);
  }
  const filter = () => {
    let shown = 0;
    for (const s of sections) {
      let any = false;
      for (const m of s.members) {
        m.card.hidden = !matchesSearch(m.model, search.value);
        any ||= !m.card.hidden;
        if (!m.card.hidden) shown += 1;
      }
      s.heading.hidden = !any;
      s.grid.hidden = !any;
    }
    count.textContent = shown === cards.length ? `${cards.length} questions` : `${shown} of ${cards.length} questions`;
    none.hidden = shown > 0;
  };
  search.addEventListener("input", filter);
  const label = el(doc, "label", { htmlFor: "q-search" }, "Search");
  container.replaceChildren(
    el(doc, "h2", {}, "All questions"),
    el(doc, "div", { className: "row" }, label, search, count),
    none,
    ...sections.flatMap((s) => [s.heading, s.grid]));
  filter();
}
