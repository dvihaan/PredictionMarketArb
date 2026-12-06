// One library question, filled and run the way Guided runs it, for the views that run questions of their own (the explorer's
// layers, the daily report). No DOM.
//
//     const { sql, choice } = questionRun(ctx, "q03_opportunities", { from, to, pair }, { engine: "browser" });
//     const result = await runQuestion(ctx, "q03_opportunities", { from, to, pair }, { engine: "browser", stale, signal, status });
//
// `values` are the filters to set; every other filter has its default (js/library.js `resolveDefaults`). The SQL is js/library.js
// `fill`'s, so each value is checked and quoted as the library checks it (a value that cannot be used is a FillError), and the
// engine is Guided's `engineChoice`, so a question's engine note (Q6 and Q8: Athena) counts too. `ctx` is the page's (js/app.js).

import { engineChoice, runOn } from "./guided.js";
import { fill, resolveDefaults } from "./library.js";

/** {sql, choice} for question `qid` with `values` over its defaults: the SQL that runs and `engineChoice`'s answer for it (its
 *  tables, days, bytes and the engine). `engine` is "auto" (default: what Guided's Auto picks) or "browser", which keeps the run in
 *  the browser even where Auto would pick Athena (the explorer reads in the browser only). */
export function questionRun(ctx, qid, values = {}, { engine = "auto" } = {}) {
  const query = ctx.library.queries.get(qid);
  if (!query) throw new Error(`question "${qid}" is not in the library`);
  const entry = ctx.library.index.queries.find((e) => e.id === qid);
  const all = { ...resolveDefaults(query, ctx.dates[1], ctx.dates[0]), ...values };
  const sql = fill(query, all, ctx.dates, ctx.pairs, ctx.families);
  return { sql, choice: engineChoice({ manifest: ctx.manifest, query, entry, sql, values: all, forced: engine === "browser" ? "browser" : null }) };
}

/** The Result (js/engines.js) of question `qid` with `values`: `questionRun`, then `runOn` (js/guided.js), with the same handles a
 *  run session gives its work. `stale()` says the user has moved on (default: never): the browser makes no more views and runs
 *  no query then, and Athena's next poll aborts the query. `signal` aborts the run from outside; `status(text)` hears where it is. */
export async function runQuestion(ctx, qid, values, { engine = "auto", stale = () => false, signal, status = () => {} } = {}) {
  const { sql, choice } = questionRun(ctx, qid, values, { engine });
  const controller = new AbortController();                            // the guard aborts this one; the caller's signal aborts it too
  const abort = () => controller.abort(signal.reason);
  if (signal?.aborted) abort();
  else signal?.addEventListener("abort", abort, { once: true });
  const guard = () => { if (stale()) controller.abort(); };
  try {
    return await runOn(ctx, { engine: choice.engine, sql, tables: choice.tables, from: choice.from, to: choice.to },
                       { signal: controller.signal, stale, guard, status });
  } finally {
    signal?.removeEventListener("abort", abort);
  }
}
