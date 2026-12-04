// The SQL editor: CodeMirror 6 (the bundle vendor/codemirror.js), or a plain textarea with the same methods when CodeMirror cannot
// be loaded, so the page still works.
//
//     const editor = await createEditor(host, { doc, onChange, placeholder });     // a promise: CodeMirror loads on demand
//     editor.getDoc()                  the text
//     editor.setDoc(text)              replaces all of it, as ONE undoable change, the cursor at its start (nothing happens when it is the
//                                      text already there)
//     editor.insert(text)              puts text at the cursor (replacing a selection), one undoable change
//     editor.undo()                    undoes the last change; false when there is none
//     editor.setCompletionSource(fn)   fn(context) -> CodeMirror's CompletionResult | null, offered beside the SQL keywords; null removes it
//     editor.focus()
//     editor.kind                      "codemirror" or "textarea"
//
// `onChange(text)` hears every change of the text, typed or made by one of the methods (not the starting text).

const HISTORY_LIMIT = 200;                               // steps the textarea remembers

// ---- the textarea ----------------------------------------------------------------------------------------------------------

/** The editor in `area` (a textarea): `area.value` is the text. A textarea forgets its own undo history whenever its value is set
 *  from a script, so this keeps one: the text before each change made by a method, and before each run of typing (a run ends when
 *  the box loses focus or a method changes the text). Ctrl+Z and Cmd+Z go through it, while it has something to undo. */
export function createTextareaEditor(area, { doc = "", onChange = () => {} } = {}) {
  area.value = doc;
  area.setSelectionRange(doc.length, doc.length);
  const past = [];                                       // the texts before each step, the newest last
  let last = doc;                                        // the text as the editor last knew it
  let typing = false;                                    // the latest change was typing, and the box has not lost focus since

  const remember = (text) => {
    past.push(text);
    if (past.length > HISTORY_LIMIT) past.shift();
  };
  const changed = () => {
    last = area.value;
    onChange(last);
  };
  const put = (text, caret) => {                         // a change by a method: its own step
    remember(area.value);
    typing = false;
    area.value = text;
    area.setSelectionRange(caret, caret);
    changed();
  };
  const undo = () => {
    if (past.length === 0) return false;
    typing = false;
    area.value = past.pop();
    area.setSelectionRange(area.value.length, area.value.length);
    changed();
    return true;
  };

  area.addEventListener("input", () => {
    if (!typing) {
      remember(last);                                    // the first key of a run: the text before it
      typing = true;
    }
    changed();
  });
  area.addEventListener("blur", () => { typing = false; });
  area.addEventListener("keydown", (e) => {
    const mod = e.ctrlKey || e.metaKey;
    if (mod && !e.shiftKey && !e.altKey && String(e.key).toLowerCase() === "z" && past.length > 0) {
      e.preventDefault();
      undo();
    }
  });

  return {
    kind: "textarea",
    getDoc: () => area.value,
    setDoc(text) {
      if (text === area.value) return;
      put(text, 0);                                      // the cursor and the view at the start: a new text is read from the top
      if ("scrollTop" in area) area.scrollTop = 0;
    },
    insert(text) {
      const { selectionStart: from, selectionEnd: to, value } = area;
      put(value.slice(0, from) + text + value.slice(to), from + text.length);
    },
    undo,
    setCompletionSource() {},                            // a textarea completes nothing
    focus: () => area.focus(),
  };
}

// ---- CodeMirror ------------------------------------------------------------------------------------------------------------

/** The CodeMirror bundle's exports (vendor/codemirror.js, see its header). */
const loadCodeMirror = () => import("../vendor/codemirror.js");

/** CSS custom properties of the page give the colours, so the editor follows the page's light and dark themes (index.html). */
function pageTheme(cm, dark) {
  const mono = "ui-monospace, Menlo, Consolas, monospace";
  return cm.EditorView.theme({
    "&": { color: "var(--fg)", backgroundColor: "var(--code)", borderRadius: "4px", fontSize: "13px" },
    "&.cm-focused": { outline: "2px solid var(--accent)", outlineOffset: "-1px" },
    ".cm-scroller": { fontFamily: mono, lineHeight: "1.45", minHeight: "220px", maxHeight: "60vh", overflow: "auto" },
    ".cm-content": { caretColor: "var(--fg)", padding: "8px 0" },
    "&.cm-focused .cm-cursor": { borderLeftColor: "var(--fg)" },
    ".cm-gutters": { backgroundColor: "var(--code)", color: "var(--muted)", border: "none" },
    ".cm-activeLine": { backgroundColor: "transparent" },
    ".cm-activeLineGutter": { backgroundColor: "transparent", color: "var(--fg)" },
    "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground": { backgroundColor: "var(--sel)" },
    ".cm-placeholder": { color: "var(--muted)" },
    ".cm-tooltip": { backgroundColor: "var(--card)", color: "var(--fg)", border: "1px solid var(--line)", borderRadius: "6px" },
    ".cm-tooltip.cm-tooltip-autocomplete > ul": { fontFamily: mono, fontSize: "12px" },
    ".cm-tooltip-autocomplete ul li[aria-selected]": { backgroundColor: "var(--sel)", color: "var(--fg)" },
    ".cm-completionDetail": { color: "var(--muted)", fontStyle: "normal" },
    ".cm-completionInfo": { backgroundColor: "var(--card)", color: "var(--fg)", border: "1px solid var(--line)" },
    ".cm-matchingBracket, &.cm-focused .cm-matchingBracket": { backgroundColor: "var(--sel)", outline: "1px solid var(--line)" },
    ".cm-searchMatch": { backgroundColor: "var(--mark)" },
    ".cm-panels": { backgroundColor: "var(--card)", color: "var(--fg)", borderColor: "var(--line)" },
  }, { dark });
}

/** The colours of the SQL (index.html defines --tok-*, one set for each theme). */
function pageHighlight(cm) {
  const t = cm.tags;
  return cm.HighlightStyle.define([
    { tag: t.keyword, color: "var(--tok-kw)", fontWeight: "600" },
    { tag: [t.string, t.special(t.string)], color: "var(--tok-str)" },
    { tag: [t.number, t.bool, t.null], color: "var(--tok-num)" },
    { tag: [t.typeName, t.standard(t.name)], color: "var(--tok-type)" },
    { tag: [t.lineComment, t.blockComment], color: "var(--muted)", fontStyle: "italic" },
  ]);
}

/** `source` (a CodeMirror completion source) made to offer nothing right after a `name.`: what follows a dot is a column, so the SQL
 *  keywords do not belong in that list (the guidance's own source offers the columns, js/guide.js). */
export const notAfterDot = (source) => (context) => (context.matchBefore(/\.\w*$/) ? null : source(context));

function createCodeMirrorEditor(cm, host, { doc, onChange, placeholder }) {
  let source = null;                                     // the guidance's completion source (Task 16), or none
  const dialect = cm.PostgreSQL;                          // DuckDB's SQL is closest to PostgreSQL's
  const dark = globalThis.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false;
  const view = new cm.EditorView({
    parent: host,
    doc,
    selection: { anchor: doc.length },
    extensions: [
      cm.basicSetup,
      cm.sql({ dialect, upperCaseKeywords: true }),
      cm.autocompletion({ override: [(context) => (source ? source(context) : null), notAfterDot(cm.keywordCompletionSource(dialect, true))] }),
      cm.keymap.of([{ key: "Tab", run: cm.acceptCompletion }]),   // Tab inserts the completion that is offered; with none, Tab moves on as usual
      cm.syntaxHighlighting(pageHighlight(cm)),
      pageTheme(cm, dark),
      cm.EditorView.contentAttributes.of({ "aria-label": "SQL", spellcheck: "false" }),
      ...(placeholder ? [cm.placeholder(placeholder)] : []),
      cm.EditorView.updateListener.of((update) => { if (update.docChanged) onChange(update.state.doc.toString()); }),
    ],
  });
  const step = cm.isolateHistory.of("full");              // a change by a method is never merged with the typing around it
  return {
    kind: "codemirror",
    getDoc: () => view.state.doc.toString(),
    setDoc(text) {
      if (text === view.state.doc.toString()) return;
      view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: text }, selection: { anchor: 0 }, annotations: step });
      view.scrollDOM.scrollTop = 0;                      // the cursor and the view at the start: a new text is read from the top
    },
    insert(text) {
      view.dispatch({ ...view.state.replaceSelection(text), annotations: step, scrollIntoView: true });
    },
    undo: () => cm.undo(view),
    setCompletionSource(fn) { source = fn ?? null; },
    focus: () => view.focus(),
  };
}

/** The editor in `host` (an element): CodeMirror, or a textarea when CodeMirror cannot be loaded or started (`onFallback(error)`
 *  hears why; `load` gives the CodeMirror bundle, a test passes its own). */
export async function createEditor(host, {
  doc = "", onChange = () => {}, placeholder = "", load = loadCodeMirror,
  onFallback = (error) => console.warn("The SQL editor is a plain text box: CodeMirror could not be started.", error),
} = {}) {
  try {
    return createCodeMirrorEditor(await load(), host, { doc, onChange, placeholder });
  } catch (error) {
    host.replaceChildren?.();                            // nothing half-built stays in the page
    onFallback(error);
  }
  const area = host.ownerDocument.createElement("textarea");
  area.className = "sqltext";
  area.spellcheck = false;
  area.placeholder = placeholder;
  area.setAttribute("aria-label", "SQL");
  host.append(area);
  return createTextareaEditor(area, { doc, onChange });
}
