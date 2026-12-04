// The plain-English assistant: the box above the editor in SQL mode where the user asks a question in words, and the answer card with
// the SQL Claude (on Bedrock, behind the page's /api/ask and /api/answer) wrote for it. Nothing here runs SQL or touches the editor on
// its own: the answer is shown on a card, and goes into the editor only when the user presses "Put in the editor" (one undoable change);
// running it is the user's Run, as for any SQL.
//
//     askFlow({question, engine, editorSql, api, explain, onState, now, sleep, signal, pollMs, timeoutMs})
//                                  ask, wait for the answer, check that it compiles and, if it does not, ask once more with the error:
//                                  {answer: {sql, explanation, engine}, check: {ok, error}, ids, meta, retryError?, unchecked?}
//                                  A failure (the cap, the rate limit, the 5.5 minutes, the assistant's own error) is an AssistantError
//                                  whose message is fit to show; a Cancel (`signal` aborting) is the abort error.
//     makeApi(fetch)               the real `api` of askFlow: {ask(payload, {signal}), answer(id, {signal})}, on the page's fetch
//     makeExplain(ctx, getRange)   the real `explain`: the browser plans a "duckdb" or "both" answer, Athena an "athena" one
//     createAssistant({ctx})       the state of the box (kept in `ctx.assistant`, so an ask in flight survives a tab switch: SQL mode is
//                                  mounted again each time) and what its buttons do; no DOM, so Node tests it
//     mountAssistant(sqlMode, ctx) js/app.js mounts it into SQL mode's "above" slot
//     askInPlainEnglish(ctx, sql, label)   guided mode's link: SQL mode opens with the box focused and `sql` (the open question's filled
//                                  SQL) as the context of the next ask; the editor's text stays as it is
//
// The answer's engine is "both", "duckdb" or "athena". The ask's engine follows the engine control (Auto asks for "both").
//
// Everything before "the screen" is pure (no DOM), so Node tests it (infra/site/test/assistant.test.mjs). The screen builds its elements
// from text nodes only (js/dom.js `el`): the explanation is model-written text and is never HTML.

import { conditionDays, extraStatement } from "./checks.js";
import { LARGE_TABLES, SMALL_TABLES, namedTables } from "./data.js";
import { el } from "./dom.js";
import { api as call, explainAthena, postInit, sleep as pause } from "./engines.js";
import { rangeCovering } from "./guide.js";

// ---- the words and the limits ---------------------------------------------------------------------------------------------

export const TIMEOUT_TEXT = "The assistant did not answer in time";
export const RATE_TEXT = "Too many questions just now; try again in a minute";
export const NO_SQL_TEXT = "The assistant gave no SQL";
export const EXPLAIN_MORE = "Explain this SQL in more detail: what each part does and what the columns mean.";
const CANCEL_TITLE = "Stops waiting here. The question still finishes on the server and counts toward this month's limit.";

/** The page stops waiting for an answer after this long: 5.5 minutes, longer than the worker function can run (its Timeout is 300 s, and
 *  the worker finishes within 290 s), and less than the API waits (it gives up on a pending answer after 6 minutes). */
export const ANSWER_TIMEOUT_MS = 330_000;
export const POLL_MS = 1500;
/** Polls that may fail one after another (a network blip) before the wait is given up. */
export const MAX_POLL_FAILURES = 3;
/** What the API accepts of the editor's SQL and of an error text (more is a 400). */
export const MAX_EDITOR_SQL = 20000;
export const MAX_ERROR = 2000;
export const MAX_QUESTION = 2000;

/** A failure whose message is fit to show the user as it is. */
export class AssistantError extends Error {}

const dollars = (n) => `$${n.toFixed(2)}`;
const capDollars = (n) => (Number.isInteger(n) ? `$${n}` : dollars(n));

/** The message for a 402 (the monthly cap): names the cap and what has been spent, both from the API (never a fixed amount); the API's
 *  own text when it sent neither. */
export function capText({ cap_usd: cap, month_spent_usd: spent, error } = {}) {
  if (typeof cap !== "number") return error ?? "The assistant's monthly budget is used up. It starts again next month.";
  const head = `The assistant's monthly budget (${capDollars(cap)}) is used up`;
  return typeof spent === "number" ? `${head}: ${dollars(spent)} spent this month. It starts again next month.` : `${head}. It starts again next month.`;
}

/** The line under an answer: "Claude on Bedrock · 11 s · this month $3.10 of $50". `ms` is the time Claude took; the month's spend and
 *  the cap are the API's; a part the API did not send is left out. */
export function spendText({ ms, month_spent_usd: spent, cap_usd: cap }) {
  const parts = ["Claude on Bedrock"];
  if (typeof ms === "number") parts.push(`${Math.max(1, Math.round(ms / 1000))} s`);
  if (typeof spent === "number" && typeof cap === "number") parts.push(`this month ${dollars(spent)} of ${capDollars(cap)}`);
  return parts.join(" · ");
}

/** What the progress line says for the state `askFlow` last reported (null before it reports any). */
export function phaseText(step) {
  const retry = step?.attempt === 2;
  const where = step?.engine === "athena" ? "on Athena" : "in your browser";
  switch (step?.phase) {
    case "waiting": return retry ? "It did not compile; Claude is fixing it…" : "Claude is writing the SQL…";
    case "checking": return retry ? `Checking the fix compiles ${where}…` : `Checking that it compiles ${where}…`;
    default: return retry ? "It did not compile; asking Claude to fix it…" : "Asking Claude…";
  }
}

// ---- the flow ---------------------------------------------------------------------------------------------------------------

/** What a failed POST of the question is, in words for the user (an abort stays the abort). */
function askFailure(e, signal) {
  if (signal?.aborted) return signal.reason;
  if (e?.status === 429) return new AssistantError(RATE_TEXT);
  if (e?.status === 402) return new AssistantError(capText(e.body ?? {}));
  if (typeof e?.status === "number") return new AssistantError(e.message);        // 400 and the rest: the API's own words
  return new AssistantError(`The question could not be sent (${e?.message ?? e})`);
}

/** One question to the assistant and its answer, checked: {id, answer, meta, problem, unchecked}. `retry` is {id, error} of the try
 *  before, or null. `problem` is null when the SQL compiles, else why not. */
async function askOnce(o, attempt, retry) {
  const { api, explain, signal, onState, now, sleep, pollMs, timeoutMs } = o;
  signal?.throwIfAborted();
  onState({ phase: "asking", attempt, error: retry?.error ?? null });
  const payload = { question: o.question, engine: o.engine, editor_sql: o.editorSql ?? null,
                    retry_of: retry?.id ?? null, error: retry ? retry.error.slice(0, MAX_ERROR) : null };
  let id;
  try {
    ({ id } = await api.ask(payload, { signal }));
  } catch (e) {
    throw askFailure(e, signal);
  }

  onState({ phase: "waiting", attempt, id });
  const started = now();
  let reply = null;
  for (let failures = 0; reply === null;) {
    if (now() - started >= timeoutMs) throw new AssistantError(TIMEOUT_TEXT);
    await sleep(pollMs, signal);
    signal?.throwIfAborted();
    let polled;
    try {
      polled = await api.answer(id, { signal });
      failures = 0;
    } catch (e) {
      if (signal?.aborted) throw signal.reason;
      if (e?.status === 400 || e?.status === 404 || ++failures >= MAX_POLL_FAILURES) {
        throw new AssistantError(typeof e?.status === "number" ? e.message : `The answer could not be read (${e?.message ?? e})`);
      }
      continue;
    }
    if (polled?.state === "error") throw new AssistantError(polled.error || "The assistant could not answer");
    if (polled?.state === "done") reply = polled;
  }
  const answer = reply.answer;
  if (typeof answer?.sql !== "string" || answer.sql.trim() === "") throw new AssistantError(NO_SQL_TEXT);

  onState({ phase: "checking", attempt, engine: answer.engine });
  let problem = null;
  let unchecked = false;
  try {
    problem = await explain(answer.sql, answer.engine, { signal });
  } catch (e) {
    if (signal?.aborted) throw signal.reason;
    problem = String(e?.message ?? e);                    // the check itself could not run: not the SQL's fault, so no retry
    unchecked = true;
  }
  signal?.throwIfAborted();                               // a check that returns after Cancel is not an answer
  const { model = null, ms = null, cost_usd: cost = null, month_spent_usd: spent = null, cap_usd: cap = null } = reply;
  return { id, answer: { sql: answer.sql, explanation: answer.explanation ?? "", engine: answer.engine },
           meta: { model, ms, cost_usd: cost, month_spent_usd: spent, cap_usd: cap }, problem: problem ?? null, unchecked };
}

const total = (tries, key) => (tries.some((t) => typeof t.meta[key] === "number") ? tries.reduce((sum, t) => sum + (t.meta[key] ?? 0), 0) : null);

/** Asks `question` (and the editor's SQL, `editorSql`, as its context) for `engine` ("both", "browser" or "athena"), waits for the
 *  answer, and checks that its SQL compiles where it will run (`explain(sql, answerEngine, {signal})` gives null, or the error text).
 *  SQL that does not compile is asked for once more, the retry carrying `retry_of` and the error; if that fails too, the check is not ok
 *  (with the second error) and there is no third ask. The answer shown is the last one.
 *
 *  `api` is {ask(payload, {signal}) -> {id}, answer(id, {signal}) -> {state, answer, error, ms, ...}} (`makeApi`); a failure has the HTTP
 *  `status` and `body`. `onState({phase: "asking" | "waiting" | "checking", attempt, ...})` hears the steps; attempt 2 is the retry.
 *  `now` and `sleep(ms, signal)` are the clock (a test's fakes). The wait ends after `timeoutMs`, and the polling stops with it.
 *  `meta` is {model, ms, cost_usd, month_spent_usd, cap_usd}: the time and cost of both tries added, the rest as of the last. */
export async function askFlow({ question, engine, editorSql = null, api, explain, onState = () => {}, now = Date.now, sleep = pause,
                                signal, pollMs = POLL_MS, timeoutMs = ANSWER_TIMEOUT_MS }) {
  const o = { question, engine, editorSql, api, explain, onState, now, sleep, signal, pollMs, timeoutMs };
  const first = await askOnce(o, 1, null);
  let tries = [first];
  let retryError;
  if (first.problem !== null && !first.unchecked) {
    try {
      tries = [first, await askOnce(o, 2, { id: first.id, error: first.problem })];
    } catch (e) {
      if (signal?.aborted || !(e instanceof AssistantError)) throw e;
      retryError = e.message;                             // the first answer is still worth showing, with why there was no second
    }
  }
  const last = tries.at(-1);
  const meta = { ...last.meta, ms: total(tries, "ms"), cost_usd: total(tries, "cost_usd") };
  const out = { answer: last.answer, check: { ok: last.problem === null, error: last.problem }, ids: tries.map((t) => t.id), meta };
  if (retryError !== undefined) out.retryError = retryError;
  if (last.unchecked) out.unchecked = true;
  return out;
}

// ---- the real API and the real check ----------------------------------------------------------------------------------------

/** The `api` of `askFlow` on the page's `fetch` (it sends the sign-in cookie and handles a 401). The POST carries the SHA-256 of its
 *  body, as every POST to the API must (`postInit`). */
export function makeApi(fetch) {
  return {
    ask: async (payload, { signal } = {}) => call(fetch, "/api/ask", await postInit(payload, signal)),
    answer: (id, { signal } = {}) => call(fetch, `/api/answer?id=${encodeURIComponent(id)}`, { signal }),
  };
}

/** Why SQL with a second statement is not checked: EXPLAIN would plan the first and run the others. */
export function extraStatementText(line) {
  return `Line ${line}: a ; with more SQL after it. Only one statement can be checked (and run on Athena): remove the ; and what follows it.`;
}

/** The `explain` of `askFlow`: null when `sql` compiles where it will run, else the error. "duckdb" and "both" are planned by DuckDB in
 *  the browser (its views are made first, over the days `getRange()` gives: {from, to}, and the plan follows them with nothing else in
 *  between, `Browser.explainWith`); "athena" by Athena's `EXPLAIN`, which scans nothing. SQL with a ; and more SQL after it is not
 *  planned at all (in the browser, `EXPLAIN a; b` would run b): its error says so, so nothing the assistant writes runs before the user
 *  presses Run. A failure that says nothing about the SQL throws (`askFlow` then shows "could not check it" and does not ask again): the
 *  views or DuckDB cannot be made, or Athena is busy (429), failing (5xx) or unreachable (`explainAthena` throws those; it returns
 *  only its planning errors). `athena` is `explainAthena` (a test passes a fake). */
export function makeExplain(ctx, getRange, athena = explainAthena) {
  return async (sql, engine, { signal } = {}) => {
    const extra = extraStatement(sql);
    if (extra) return extraStatementText(extra.line);
    if (engine === "athena") return athena(sql, { fetch: ctx.fetch, signal });
    const { from, to } = getRange();
    return ctx.browser.explainWith(ctx.manifest, namedTables(sql), from, to, sql);
  };
}

// The tables as the views make them: a large one holds only the data range's days (js/data.js), for `conditionDays`.
const VIEW_TABLES = [...SMALL_TABLES.map((name) => ({ name, size: "small", columns: [] })),
                     ...LARGE_TABLES.map((name) => ({ name, size: "large", columns: [] }))];

/** The data range that covers the literal days of `sql`'s date conditions on the large tables, so the browser reads the days the SQL
 *  asks for; null when `current` ({from, to}) covers them already. Only days with data count (`dates`: [first, last]). */
export function rangeForSql(sql, current, dates) {
  const days = conditionDays(sql, { tables: VIEW_TABLES }).filter((day) => dates[0] <= day && day <= dates[1]);
  return days.length === 0 ? null : rangeCovering(current, { from: days[0], to: days.at(-1) });
}

// ---- what the box does ------------------------------------------------------------------------------------------------------

/** The engine of an ask for the engine control's state ({engine, auto, forced}, `SqlMode.engine()`): Auto is "both", a chosen engine
 *  is itself. */
export function askEngine({ engine, forced }) {
  return forced ? engine : "both";
}

// What an answer's engine means as the engine of a new ask: the dialect the SQL was written for.
const ASK_ENGINE_OF_ANSWER = { duckdb: "browser", both: "both", athena: "athena" };

/** `sql` as the editor's SQL of an ask: null when it is blank or longer than the API takes (the ask is then sent without it). */
function contextSql(sql) {
  return typeof sql === "string" && sql.trim() !== "" && sql.length <= MAX_EDITOR_SQL ? sql : null;
}

/** Guided mode's "Ask in plain English": keeps `sql` (the open question's filled SQL, named `label` on the screen) for the box, which
 *  takes it when SQL mode is mounted, and goes to #sql. The editor's text is not replaced. */
export function askInPlainEnglish(ctx, sql, label) {
  ctx.pendingAsk = { sql, label };
  ctx.navigate("#sql");
}

/** {sql, label} that guided mode left for the box (by `askInPlainEnglish`), once; null when nothing was. */
export function takePendingAsk(ctx) {
  const taken = ctx.pendingAsk ?? null;
  delete ctx.pendingAsk;
  return taken;
}

/** The assistant's state and what its buttons do, without a DOM. `ctx` has `fetch`, `browser` and `manifest` (js/app.js); a test passes
 *  fakes for `api`, `explain` and the clock. The views (one per mounting of SQL mode) draw `state` and call the methods:
 *
 *    state.question   the text in the box: what was last asked, or what is being typed (so a tab switch keeps it)
 *    state.running    an ask is in flight (only one runs at a time); state.step is what `askFlow` last reported, state.startedAt when
 *    state.result     the latest answer {answer, check, ids, meta, ...}; it stays until a new answer replaces it
 *    state.put        the answer was put in the editor
 *    state.widened    {from, to}: the data range putting it in the editor set, to cover the SQL's dates; null when it was left as it was
 *    state.message    {text, bad}: why the latest ask gave no answer (an error, or "Cancelled"), null otherwise
 *    state.context    {sql, label} from guided mode, sent as the editor's SQL of the next ask only; an ask that ends before it has an
 *                     id (refused: 429, 402, 400, no network; or cancelled then) gives it back, so it is still there for the next
 *
 *    ask(question)  explainMore()  cancel()  putInEditor()  setContext(c)  clearContext()  attach(sqlMode)  onChange(fn) -> stop */
export function createAssistant({ ctx, api = null, explain = null, now = Date.now, sleep, pollMs, timeoutMs } = {}) {
  const state = { question: "", running: false, step: null, startedAt: null, result: null, put: false, widened: null, message: null,
                  context: null };
  const listeners = new Set();
  let sqlMode = null;
  let controller = null;
  const theApi = api ?? makeApi(ctx.fetch);
  const theCheck = explain ?? makeExplain(ctx, () => sqlMode?.dataRange() ?? { from: "", to: "" });
  const emit = () => {
    for (const fn of [...listeners]) {
      try { fn(); } catch (e) { console.error(e); }       // one view's mistake is not another's
    }
  };

  /** Runs one ask; true when the API gave it an id (the question went out), false when it ended before. */
  async function run(question, { editorSql, engine }) {
    const mine = (controller = new AbortController());
    let sent = false;
    Object.assign(state, { running: true, step: null, startedAt: now(), message: null });
    emit();
    try {
      state.result = await askFlow({ question, engine, editorSql, api: theApi, explain: theCheck, now, sleep, pollMs, timeoutMs, signal: mine.signal,
                                     onState: (step) => {
                                       if (step?.id) sent = true;
                                       if (!mine.signal.aborted) { state.step = step; emit(); }
                                     } });
      Object.assign(state, { put: false, widened: null });
    } catch (e) {
      state.message = mine.signal.aborted ? { text: "Cancelled", bad: false }
        : { text: e instanceof AssistantError ? e.message : `The assistant failed: ${e?.message ?? e}`, bad: true };
    } finally {
      Object.assign(state, { running: false, step: null });
      controller = null;
      emit();
    }
    return sent;
  }

  return {
    state,
    attach(mode) { sqlMode = mode; },
    onChange(fn) {
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    },
    setContext(context) {
      state.context = context;
      emit();
    },
    clearContext() {
      state.context = null;
      emit();
    },
    /** Asks `question`; with the editor's SQL as context, or guided mode's SQL when it left one (that is for this ask only). A promise
     *  that settles when the ask is over (it never rejects: the outcome is in `state`). Nothing happens while an ask is running. */
    async ask(question) {
      const text = String(question).trim();
      if (text === "" || state.running) return;
      const context = state.context;
      state.context = null;
      state.question = text;
      const sent = await run(text, { editorSql: contextSql(context ? context.sql : sqlMode.getSql()), engine: askEngine(sqlMode.engine()) });
      if (!sent && context !== null && state.context === null) {   // refused before it had an id: the context was not used
        state.context = context;
        emit();
      }
    },
    /** Asks for a longer explanation of the answer's SQL, through the same flow (so the same limit and cap); in the dialect the SQL was
     *  written for. The new answer replaces the card. */
    async explainMore() {
      const answer = state.result?.answer;
      if (!answer || state.running) return;
      await run(EXPLAIN_MORE, { editorSql: contextSql(answer.sql), engine: ASK_ENGINE_OF_ANSWER[answer.engine] ?? "both" });
    },
    /** Stops waiting (the question still finishes on the server). */
    cancel() {
      controller?.abort();
    },
    /** The only way the answer reaches the editor: one undoable change, through SQL mode's `setSql`. The data range is widened first,
     *  when it does not cover the days the SQL's date conditions name (the browser reads only the range's days of a large table). */
    putInEditor() {
      const answer = state.result?.answer;
      if (!answer || sqlMode === null) return;
      const widened = ctx?.dates ? rangeForSql(answer.sql, sqlMode.dataRange(), ctx.dates) : null;
      if (widened) sqlMode.setDataRange(widened);
      sqlMode.setSql(answer.sql);
      Object.assign(state, { put: true, widened });
      emit();
    },
  };
}

// ---- the screen -------------------------------------------------------------------------------------------------------------

const PLACEHOLDER = "e.g. Which pairs had a tradable gap for more than an hour in total last week, and how big did it get?";

/** What the card says once the answer is in the editor; with the data range it set (`widened`, {from, to}) when it had to widen it. */
export function putNote(widened) {
  return "· In the editor now; Undo brings back what was there." +
    (widened ? ` The data range is now ${widened.from} to ${widened.to}, to cover the dates in the SQL.` : "");
}

/** The answer card for `result` (what `askFlow` gave): the explanation and whether the SQL compiles, the error if it does not, the
 *  buttons and the spend line. `put` says the SQL is in the editor already (`widened`: the data range that set); `running`, that a new
 *  ask is on its way. */
function answerCard(doc, assistant, result, { put, widened, running }) {
  const { answer, check, meta } = result;
  const verdict = check.ok ? el(doc, "span", { className: "aok", "data-check": "ask-check" }, "✓ Checked: it compiles")
    : el(doc, "span", { className: "awarn", "data-check": "ask-check" }, result.unchecked ? "⚠ Could not check it" : "⚠ Did not compile");
  const putInEditor = el(doc, "button", { type: "button", "data-check": "ask-put" }, "Put in the editor");
  putInEditor.addEventListener("click", () => assistant.putInEditor());
  const more = el(doc, "button", { type: "button", disabled: running, "data-check": "ask-more" }, "Explain more");
  more.addEventListener("click", () => { assistant.explainMore(); });
  const cost = typeof meta.cost_usd === "number" ? `This answer cost $${Number(meta.cost_usd.toFixed(3))}.` : "";
  return el(doc, "div", { className: "aans", "data-check": "ask-card" },
    el(doc, "div", { "data-check": "ask-explanation", className: "aexpl" }, answer.explanation, answer.explanation === "" ? "" : " ", verdict),
    ...(check.ok ? [] : [el(doc, "pre", { className: "sql aerr", "data-check": "ask-compile-error" }, check.error)]),
    ...(result.retryError === undefined ? [] : [el(doc, "p", { className: "muted" }, `It could not be asked again: ${result.retryError}`)]),
    el(doc, "div", { className: "row arow" }, putInEditor, more,
       el(doc, "span", { className: "muted", title: cost, "data-check": "ask-spend" }, `· ${spendText(meta)}`),
       put ? el(doc, "span", { className: "muted", "data-check": "ask-put-note" }, putNote(widened)) : ""));
}

/** The box: the question, the progress while an ask runs, a message when it gave no answer, and the answer card. It draws the
 *  assistant's state and is drawn again whenever that changes, until it is no longer on the page (SQL mode was mounted again). */
function buildBox(doc, assistant) {
  const state = assistant.state;
  const input = el(doc, "input", { type: "text", className: "grow", maxLength: MAX_QUESTION, placeholder: PLACEHOLDER, autocomplete: "off",
                                   value: state.question, "data-check": "ask-input" });
  input.setAttribute("aria-label", "Your question, in plain English");
  const ask = el(doc, "button", { type: "submit", className: "primary", "data-check": "ask" }, "Ask");
  const form = el(doc, "form", { className: "row aask" }, el(doc, "b", {}, "Ask in plain English"), input, ask);
  const contextText = el(doc, "span");
  const clear = el(doc, "button", { type: "button", className: "linkbtn", "data-check": "ask-context-clear" }, "Clear");
  const context = el(doc, "p", { className: "muted acontext", "data-check": "ask-context" }, contextText, " ", clear);
  const phase = el(doc, "span", { "data-check": "ask-phase" });
  const seconds = el(doc, "span", { className: "muted" });
  seconds.setAttribute("aria-hidden", "true");                    // it counts every second: only the phase is read out
  const cancel = el(doc, "button", { type: "button", title: CANCEL_TITLE, "data-check": "ask-cancel" }, "Cancel");
  const progress = el(doc, "div", { className: "row aprogress", role: "status", "data-check": "ask-status" }, phase, seconds, cancel);
  const message = el(doc, "p", { className: "amessage", "data-check": "ask-message" });
  const card = el(doc, "div", { "data-check": "ask-answer" });
  const box = el(doc, "div", { className: "box assistant", "data-check": "assistant" }, form, context, progress, message, card);

  const tick = () => { seconds.textContent = state.running ? `${Math.floor((Date.now() - state.startedAt) / 1000)} s` : ""; };
  const syncAsk = () => { ask.disabled = state.running || input.value.trim() === ""; };
  let drawn = null;                                               // what the card shows now, so a step of the progress does not redraw it
  function render() {
    syncAsk();
    context.hidden = state.context === null;
    if (state.context !== null) contextText.textContent = `Using the SQL of ${state.context.label} as the context (not what is in the editor).`;
    progress.hidden = !state.running;
    phase.textContent = state.running ? phaseText(state.step) : "";
    tick();
    message.hidden = state.message === null;
    if (state.message !== null) {
      message.textContent = state.message.text;
      message.className = state.message.bad ? "bad amessage" : "muted amessage";
      message.setAttribute("role", state.message.bad ? "alert" : "status");
    }
    card.classList.toggle("stale", state.running);
    const key = [state.result, state.put, state.widened, state.running];
    if (drawn === null || key.some((value, i) => value !== drawn[i])) {
      drawn = key;
      card.replaceChildren(...(state.result === null ? [] : [answerCard(doc, assistant, state.result,
        { put: state.put, widened: state.widened, running: state.running })]));
    }
  }

  input.addEventListener("input", () => {
    state.question = input.value;
    syncAsk();
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    assistant.ask(input.value);
  });
  cancel.addEventListener("click", () => assistant.cancel());
  clear.addEventListener("click", () => assistant.clearContext());
  const stop = assistant.onChange(() => {
    if (box.isConnected) render();
    else stop();                                                  // SQL mode was mounted again: a new box draws the state now
  });
  const timer = setInterval(() => {
    if (box.isConnected) tick();
    else clearInterval(timer);
  }, 1000);
  render();
  return box;
}

/** Mounts the box into SQL mode's "above" slot, as js/app.js does after SQL mode is up. The assistant's state is `ctx.assistant`, made
 *  the first time: a question in flight when the user goes to Guided mode and back is still there (and its answer is on the card). When
 *  guided mode left a question's SQL (`askInPlainEnglish`) the box takes it and takes the focus. Returns the assistant. */
export function mountAssistant(sqlMode, ctx) {
  const assistant = (ctx.assistant ??= createAssistant({ ctx }));
  const handed = takePendingAsk(ctx);
  assistant.attach(sqlMode);
  if (handed !== null) assistant.setContext(handed);
  sqlMode.mountPanel("above", buildBox(globalThis.document, assistant));
  if (handed !== null) sqlMode.focusAsk();
  return assistant;
}
