// The daily report: the picture of one day from the library's questions, and the 14 days before it. #rail lists the parts of the
// report (a click scrolls to one). #main holds, top to bottom: the day (◂ date ▸) and the line naming its fee rates; the
// questions' "Include incomplete days" switch; a banner for an incomplete day; the 14-day strip (four small ECharts bar charts);
// four headline tiles; six sections (Q9, Q3, Q4, Q1, Q7b, Q7c, each its question run for the day in the results table); and a
// note on the questions left out. Design: docs/RESEARCH_PAGE_DESIGN.md §8.4 ("Daily report") and §8.5 ("The 14-day strip").
//
// Every number is a question's. A section is its question run with From = To = the day and every other filter at its default,
// but Include incomplete days, which follows the switch (js/report-data.js `sectionValues`), on Guided's engine choice
// (js/questions.js). The tiles are taken from the sections' results (`headlines`). Each strip bar is that day's headline,
// made as that day's report makes it (`stripValues`): from Q9 over the days the report needs (`statusRun`: run first, it is
// also how the report finds the latest complete day and the incomplete days), Q3 once over the strip's days and split by its
// `date` (Q3 applies its dates to the day an opportunity started, so its rows of a day are that day's run), and Q7b run for each
// day (it sums over its dates). A run already made (the day's own Q7b, its section's) is not made again.
//
// Everything runs one after another under one ctx.runner token: Q9 over those days, the fee rates, the sections (each filling in
// as it arrives), then the strip. A day or a switch changed on the page is a new address ("#report/<day>?include_incomplete=yes",
// js/report-data.js `reportHash`), which js/app.js shows from scratch with a new token, so nothing of the older day is drawn.
// A failed ECharts load is said in the strip at once (the sections need no ECharts), and the next showing loads it again.

import { chartColors, hatch, loadECharts } from "./charts.js";
import { namedTables } from "./data.js";
import { questionNumber } from "./details.js";
import { el } from "./dom.js";
import { engineText, exploreRowLink, hashFor, queryFailedText } from "./guided.js";
import { fill, resolveDefaults } from "./library.js";
import { questionRun, runQuestion } from "./questions.js";
import {
  FEES_READ, LEFT_OUT, SECTIONS, STRIP_DAYS, dayStatus, defaultDay, feeBasisText, feeChangeDays, headlines, leftOut, lowerHours,
  parseReportHash, reportHash, sectionValues, shiftDay, stripDays, stripValues,
} from "./report-data.js";
import { renderResults } from "./results.js";

const Q9 = "q09_data_quality";
const Q3 = "q03_opportunities";
const Q7B = "q07b_maker_summary";

/** A run the user has left (another day or mode took the runner): nothing more is run or drawn. */
class Stale extends Error {}

// ---- words ---------------------------------------------------------------------------------------------------------------

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const shortDay = (day) => `${MONTHS[Number(day.slice(5, 7)) - 1]} ${Number(day.slice(8))}`;
const countText = (n) => n.toLocaleString("en-US");
const money = (v) => `${v < 0 ? "−" : ""}$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const hoursText = (v) => `${v.toFixed(2)} h`;
const yesNo = (v) => (v === true ? "yes" : v === false ? "no" : "—");

/** A section's title: the question's short name and number, "Data quality · Q9". */
function sectionTitle(ctx, qid) {
  const query = ctx.library.queries.get(qid);
  const entry = ctx.library.index.queries.find((e) => e.id === qid);
  return `${entry?.short ?? query.meta.short} · ${questionNumber(query.title)}`;
}

// ---- the strip's charts --------------------------------------------------------------------------------------------------

/** The strip's four charts: each one headline per day (`value` of a day's headlines), in a colour of js/charts.js. */
const STRIP = [
  { title: "opportunities (Q3 rows)", color: "dir1", value: (h) => h.opportunities, text: countText },
  { title: "actionable (Q3)", color: "opp", value: (h) => h.actionable, text: countText },
  { title: "maker profit (Q7b, sum of profit)", color: "dir2", value: (h) => h.makerProfit, text: money },
  { title: "feed_up_hours, the lower venue (Q9)", color: "muted", value: (h) => lowerHours(h.hours), text: hoursText },
];

/** What a day of the strip is: "none" (before the data), "out" (left out as incomplete: a grey hatched placeholder with no
 *  number), "incomplete" (shown although incomplete: hatched) or "shown". */
function dayState(entry) {
  if (entry.day === null) return "none";
  if (entry.leftOut) return "out";
  return entry.complete === false ? "incomplete" : "shown";
}

/** The bars of one chart: each day's value; a placeholder as tall as the tallest bar; the chosen day (the last) outlined. */
function stripBars(spec, entries, colors) {
  const color = colors[spec.color];
  const values = entries.map((e) => (e.headlines && !e.leftOut ? spec.value(e.headlines) : null));
  const real = values.filter((v) => v !== null);
  const top = Math.max(0, ...real) || Math.max(1, ...real.map((v) => -v));
  return entries.map((e, i) => {
    const edge = i === entries.length - 1 ? { borderColor: colors.fg, borderWidth: 1.5 } : {};
    const state = dayState(e);
    if (state === "out") return { value: top, itemStyle: { color: "transparent", decal: hatch(colors.hole), borderColor: colors.hole, borderWidth: 1, ...edge } };
    if (state === "none" || values[i] === null) return { value: null };
    if (state === "incomplete") return { value: values[i], itemStyle: { color: "transparent", decal: hatch(color), borderColor: color, borderWidth: 1, ...edge } };
    return { value: values[i], itemStyle: { color, opacity: i === entries.length - 1 ? 1 : 0.5, ...edge } };
  });
}

/** The fee-change marks: a dashed line at the left edge of each day whose fee rates changed. */
function feeMarks(entries, colors) {
  return {
    type: "custom", silent: true, z: 3, encode: { x: 0 }, animation: false,
    data: entries.flatMap((e, i) => (e.feeChange ? [[i]] : [])),
    renderItem: (params, api) => {
      const x = api.coord([api.value(0), 0])[0] - api.size([1, 0])[0] / 2;
      const { y, height } = params.coordSys;
      return { type: "line", shape: { x1: x, y1: y, x2: x, y2: y + height }, style: { stroke: colors.suspect, lineWidth: 1, lineDash: [3, 2] } };
    },
  };
}

/** What the tooltip says of the day under the pointer. */
function stripTip(spec, entry) {
  const value = entry.headlines ? spec.value(entry.headlines) : null;
  const what = { out: `incomplete (Q9: ${entry.reason ?? "no reason given"}); left out, as Include incomplete days is off`,
                 incomplete: `${value === null ? "—" : spec.text(value)}, an incomplete day (Q9: ${entry.reason ?? "no reason given"}), shown`,
                 shown: value === null ? "—" : spec.text(value) }[dayState(entry)];
  return `${entry.day}: ${what}${entry.feeChange ? " · the fee rates changed this day" : ""}`;
}

/** The ECharts option of one strip chart over `entries` (14 days, the chosen one last). */
function stripOption(spec, entries, colors, doc) {
  const last = entries.length - 1;
  return {
    animation: false, backgroundColor: "transparent", textStyle: { fontFamily: "system-ui, -apple-system, sans-serif" },
    grid: { left: 2, right: 2, top: 6, bottom: 20 },
    xAxis: { type: "category", data: entries.map((e) => e.label), axisTick: { show: false }, axisLine: { lineStyle: { color: colors.line } },
             axisLabel: { interval: 0, color: colors.muted, fontSize: 10, alignMinLabel: "left", alignMaxLabel: "right",
                          formatter: (value, i) => (i === 0 || i === last ? shortDay(value) : "") } },
    yAxis: { type: "value", show: false, min: (v) => Math.min(0, v.min) },
    tooltip: { trigger: "item", confine: true, backgroundColor: colors.bg, borderColor: colors.line, textStyle: { color: colors.fg, fontSize: 12 },
               formatter: (params) => el(doc, "div", {}, entries[params.dataIndex] ? stripTip(spec, entries[params.dataIndex]) : "") },
    series: [{ type: "bar", barWidth: "70%", cursor: "pointer", data: stripBars(spec, entries, colors) }, feeMarks(entries, colors)],
  };
}

// ---- the screens ---------------------------------------------------------------------------------------------------------

/** The parts of the report in `rail`, each a button that scrolls to its part (`targets`: key to element, filled when drawn). */
function buildRail(doc, rail, ctx, targets) {
  const parts = [["strip", "Last 14 days"], ["headlines", "Headlines"], ...SECTIONS.map(({ qid }) => [qid, sectionTitle(ctx, qid)])];
  rail.replaceChildren(el(doc, "div", { className: "grp" }, "On this day"), ...parts.map(([key, text]) => {
    const button = el(doc, "button", { type: "button", className: "rpart" }, text);
    button.addEventListener("click", () => { targets.get(key)?.scrollIntoView?.({ block: "start", behavior: "smooth" }); });
    return button;
  }));
}

/** One section: its title, asks line, engine line and "Open in Guided", a status line and its table. */
function sectionView(doc, ctx, { qid, sort, explore }, day, include) {
  const query = ctx.library.queries.get(qid);
  const entry = ctx.library.index.queries.find((e) => e.id === qid);
  const values = sectionValues(query, day, include);
  const defaults = resolveDefaults(query, ctx.dates[1], ctx.dates[0]);
  const { choice } = questionRun(ctx, qid, values, { engine: "auto" });
  const status = el(doc, "p", { className: "muted gstatus", role: "status" }, "Waiting for the sections above…");
  const results = el(doc, "div", { className: "gresults" });
  const node = el(doc, "section", { className: "rsec", "data-check": `section-${qid}` },
    el(doc, "div", { className: "rsechead" }, el(doc, "h3", {}, sectionTitle(ctx, qid)),
       el(doc, "a", { href: hashFor(qid, values, defaults), "data-check": "open-guided" }, "Open in Guided")),
    el(doc, "p", { className: "rasks" }, query.meta.asks ?? ""),
    el(doc, "div", { className: "engine muted" }, el(doc, "span", { className: "dot" }), engineText(choice, entry).text),
    status, results);
  const setStatus = (text, bad = false) => {
    status.textContent = text;
    status.className = bad ? "bad gstatus" : "muted gstatus";
    status.hidden = text === "";
  };
  return {
    qid, values, node,
    setStatus,
    draw(result) {
      const col = sort ? result.columns.indexOf(sort.column) : -1;
      renderResults(results, result, { sort: col >= 0 ? { col, dir: sort.dir } : undefined,
                                       rowLink: explore ? exploreRowLink(qid, result, { ...defaults, ...values }, ctx.dates) : undefined });
      setStatus("");
    },
    fail(error) {
      setStatus(queryFailedText(error, choice.engine, "Open it in Guided and try Athena (use Athena, under the filters)."), true);
    },
  };
}

/** The four tiles, each a value and the words saying what it is (the settings in them are the questions' defaults, the ones the
 *  sections run with); `show(h, waiting)` fills them from `headlines`' `h`: "…" for a number whose section `waiting(qid)` has not
 *  arrived, "—" for one that cannot be given. */
function tilesView(doc, ctx) {
  const defaults = (qid) => resolveDefaults(ctx.library.queries.get(qid), ctx.dates[1], ctx.dates[0]);
  const { budget } = defaults(Q3);
  const { cancel_model: model, latency_ms: latency } = defaults(Q7B);
  const make = (name) => {
    const v = el(doc, "div", { className: "v" }, "…");
    const l = el(doc, "div", { className: "l" });
    return { node: el(doc, "div", { className: "rtile", "data-check": `tile-${name}` }, v, l), v, l };
  };
  const tiles = { opportunities: make("opportunities"), profit: make("profit"), maker: make("maker"), hours: make("hours") };
  const show = (h, waiting) => {
    const text = (value, qid, format) => (value !== null ? format(value) : waiting(qid) ? "…" : "—");
    const set = (tile, value, label) => { tile.v.textContent = value; tile.l.textContent = label; };
    set(tiles.opportunities, text(h.opportunities, Q3, countText), `opportunities (Q3 rows) · actionable: ${text(h.actionable, Q3, countText)}`);
    set(tiles.profit, text(h.largestProfit, Q3, money), `largest profit (Q3, ${budget} budget)`);
    set(tiles.maker, text(h.makerProfit, Q7B, money),
        `maker profit: the sum of Q7b's profit (${model}, ${latency} ms) · fills: ${text(h.makerFills, Q7B, countText)}`);
    const hours = h.hours.kalshi === null && h.hours.poly === null ? text(null, Q9, hoursText)
      : `${h.hours.kalshi === null ? "—" : h.hours.kalshi.toFixed(2)} · ${h.hours.poly === null ? "—" : h.hours.poly.toFixed(2)} h`;
    set(tiles.hours, hours, `feed_up_hours, Kalshi · Polymarket (Q9) · complete: ${yesNo(h.complete)}`);
  };
  return { node: el(doc, "div", { className: "rtiles" }, ...Object.values(tiles).map((t) => t.node)), show };
}

/** The strip's section: a key, a message line (reading, a failure) and the four charts' cells (a title, the day's value, a host). */
function stripView(doc) {
  const key = (cls, text) => el(doc, "span", {}, el(doc, "i", { className: `xsw ${cls}` }), text);
  const message = el(doc, "p", { className: "muted xmsg", "data-check": "strip-message" }, "The last 14 days are read after the sections.");
  const cells = STRIP.map((spec) => {
    const value = el(doc, "b", {}, "");
    const host = el(doc, "div", { className: "rhost" });
    return { value, host, node: el(doc, "div", { className: "rchart" }, el(doc, "div", { className: "rchead" }, el(doc, "span", {}, spec.title), value), host) };
  });
  const grid = el(doc, "div", { className: "rstrip", hidden: true }, ...cells.map((c) => c.node));
  const node = el(doc, "section", { className: "rsec", "data-check": "strip" },
    el(doc, "h3", {}, "Last 14 days ", el(doc, "span", { className: "muted" }, "· click a day to open it")),
    el(doc, "div", { className: "xlegend" }, key("hole", "an incomplete day, left out (no number)"), key("inc", "an incomplete day, shown"),
       key("fee", "the fee rates changed that day"), el(doc, "span", {}, "outlined: the day shown below")),
    message, grid);
  const say = (text, bad = false) => {
    message.textContent = text;
    message.className = bad ? "bad xmsg" : "muted xmsg";
    message.hidden = false;
  };
  return { node, grid, cells, message, say };
}

let leave = null;                                          // tears down the report on screen: its charts and listeners

/** The daily report, mounted by js/app.js into the frame (#rail, #main) for the address `location.hash`. `echarts` is the ECharts
 *  module, or a promise of it (a test's fake); without it js/charts.js `loadECharts` loads it (with `load` as its import, a test's
 *  fake). Its promise ends when everything is read (or the user has left); it never rejects: a failure is said on the page. */
export function mountReport(root, ctx, { echarts, load } = {}) {
  leave?.();
  const doc = root.ownerDocument;
  const rail = root.querySelector("#rail");
  const main = root.querySelector("#main");
  const world = { dates: ctx.dates, pairs: ctx.pairs, families: ctx.families };
  const { dropped, ...parsed } = parseReportHash(globalThis.location?.hash ?? "", world);
  const include = parsed.include_incomplete;
  const token = ctx.runner.next();
  const stale = () => !ctx.runner.isCurrent(token);
  const charts = [];
  let observer = null;
  const onLeave = () => { if (ctx.mode !== "report") leave?.(); };
  globalThis.addEventListener?.("hashchange", onLeave);
  leave = () => {
    observer?.disconnect();
    for (const chart of charts.splice(0)) chart.dispose();
    globalThis.removeEventListener?.("hashchange", onLeave);
    leave = null;
  };

  let strip = null;                                        // the strip's view, once the page is drawn
  let chartsFailed = null;                                 // why ECharts did not load
  const library = Promise.resolve(echarts ?? loadECharts({ load }));   // each showing's own: a failed load is tried again by the next
  library.catch((e) => {                                   // said at once, not when the strip's numbers are in
    chartsFailed = e;
    if (strip && !stale()) strip.say(chartsText(e), true);
  });
  const chartsText = (e) => `${e?.message ?? e}. The strip cannot be drawn without it; the sections below and Guided and SQL modes still work.`;

  const targets = new Map();
  buildRail(doc, rail, ctx, targets);
  const notice = dropped.length === 0 ? [] : [el(doc, "p", { className: "notice", role: "status", "data-check": "notice" },
    `Some of what this address asked for could not be used, so the defaults are shown: ${dropped.join("; ")}.`)];
  main.replaceChildren(...notice, el(doc, "p", { className: "muted xmsg" }, "Reading Q9 (data quality), to find the incomplete days…"));

  /** The Result of question `qid` with `values` (each SQL run once per showing of the report); Stale once the user has left. */
  const asked = new Map();
  const ask = async (qid, values, status = () => {}) => {
    if (stale()) throw new Stale();
    const { sql } = questionRun(ctx, qid, values, { engine: "auto" });
    if (!asked.has(sql)) asked.set(sql, runQuestion(ctx, qid, values, { engine: "auto", stale, status }));
    const out = await asked.get(sql);
    if (out === undefined || stale()) throw new Stale();
    return out;
  };
  const go = (day, includeIncomplete = include) => ctx.navigate(reportHash({ day, include_incomplete: includeIncomplete }));

  /** Q9 over the days the report needs, from the first day of `day`'s strip (STRIP_DAYS days ending on it, never before the first
   *  day with results) to the last day (the line naming a newer incomplete day needs the days after it). Without a day in the
   *  address: the last STRIP_DAYS days find the latest complete day (every day when none of them is complete), then its strip's
   *  days are added. Each range is one run (`ask` makes none twice). */
  async function statusRun() {
    const [first, last] = ctx.dates;
    const stripStart = (day) => {
      const start = shiftDay(day, -(STRIP_DAYS - 1));
      return start < first ? first : start;
    };
    const over = (from) => ask(Q9, { from, to: last });
    if (parsed.day) return over(stripStart(parsed.day));
    let from = stripStart(last);
    let q9 = await over(from);
    if (from > first && ![...dayStatus(q9).values()].some((s) => s.complete)) {
      from = first;
      q9 = await over(from);
    }
    const needed = stripStart(defaultDay(dayStatus(q9), ctx.dates).day);
    return needed < from ? over(needed) : q9;
  }

  async function run() {
    let q9All = null;
    let statusError = null;
    try {
      q9All = await statusRun();
    } catch (e) {
      if (e instanceof Stale || stale()) return;
      statusError = e;
    }
    const status = q9All ? dayStatus(q9All) : new Map();
    const fallback = defaultDay(status, ctx.dates);
    const day = parsed.day ?? fallback.day;
    const includeOn = include === "yes";
    const complete = status.get(day)?.complete ?? null;
    const dayLeftOut = leftOut(complete, includeOn);
    ctx.navigate(reportHash({ day, include_incomplete: include }), { replace: true });

    // The page
    const prev = el(doc, "button", { type: "button", title: "The day before", "data-check": "prev-day", disabled: day <= ctx.dates[0] }, "◂");
    const next = el(doc, "button", { type: "button", title: "The day after", "data-check": "next-day", disabled: day >= ctx.dates[1] }, "▸");
    prev.setAttribute("aria-label", "The day before");
    next.setAttribute("aria-label", "The day after");
    prev.addEventListener("click", () => go(shiftDay(day, -1)));
    next.addEventListener("click", () => go(shiftDay(day, 1)));
    const input = el(doc, "input", { type: "date", id: "r-day", min: ctx.dates[0], max: ctx.dates[1], value: day, "data-check": "day" });
    input.addEventListener("change", () => {
      if (/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(input.value) && ctx.dates[0] <= input.value && input.value <= ctx.dates[1]) go(input.value);
    });
    const feeLine = el(doc, "span", { className: "muted", "data-check": "fee-basis" }, "· reading the fee rates…");
    const box = el(doc, "input", { type: "checkbox", checked: includeOn, "data-check": "include_incomplete" });
    box.addEventListener("change", () => go(day, box.checked ? "yes" : "no"));
    const turnOn = el(doc, "button", { type: "button", className: "linkbtn", "data-check": "turn-on" }, "Turn Include incomplete days on");
    turnOn.addEventListener("click", () => go(day, "yes"));
    const reason = status.get(day)?.reason ?? "no reason given";
    const banner = complete !== false ? [] : [el(doc, "p", { className: "notice rbanner", role: "status", "data-check": "banner" }, ...(dayLeftOut
      ? [`${day} is incomplete (Q9: ${reason}). The questions leave incomplete days out unless Include incomplete days is on, so the ` +
         "sections other than Q9 (which lists every day), the tiles and this day's bars show nothing for it. ", turnOn]
      : [`${day} is incomplete (Q9: ${reason}): its numbers are shown, as Include incomplete days is on, and its bars are hatched.`]))];
    const newer = day === fallback.day ? fallback.newerIncomplete : null;            // the latest complete day, and a newer one
    const newerLine = newer ? [el(doc, "p", { className: "muted", "data-check": "newer-incomplete" },
      `A newer day, ${newer}, is incomplete (Q9: ${status.get(newer)?.reason ?? "no reason given"}). `,
      el(doc, "a", { href: reportHash({ day: newer, include_incomplete: include }) }, `Open ${newer}`))] : [];
    const statusLine = statusError ? [el(doc, "p", { className: "bad" }, "Q9 (data quality) could not be read, so the report " +
      `cannot tell which days are incomplete: ${statusError?.message ?? statusError}`)] : [];
    strip = stripView(doc);
    if (chartsFailed) strip.say(chartsText(chartsFailed), true);
    const tiles = tilesView(doc, ctx);
    const headSection = el(doc, "section", { className: "rsec", "data-check": "headlines" }, el(doc, "h3", {}, `Headlines · ${day}`), tiles.node);
    const views = SECTIONS.map((s) => sectionView(doc, ctx, s, day, include));
    targets.set("strip", strip.node);
    targets.set("headlines", headSection);
    for (const v of views) targets.set(v.qid, v.node);
    main.replaceChildren(...notice, ...statusLine,
      el(doc, "div", { className: "row rday" }, el(doc, "label", { htmlFor: input.id }, "Day"), prev, input, next, feeLine),
      el(doc, "div", { className: "row rday" }, el(doc, "label", { className: "xchk" }, box, "Include incomplete days")),
      ...newerLine, ...banner, strip.node, headSection, ...views.map((v) => v.node),
      el(doc, "p", { className: "notice rleft", "data-check": "left-out" }, LEFT_OUT));

    // The tiles, from the sections as they arrive
    const got = {};
    const failed = new Set();
    const showTiles = () => tiles.show(headlines({ q3: got[Q3], q7b: got[Q7B], q9: got[Q9] }, { complete, includeIncomplete: includeOn }),
                                       (qid) => !dayLeftOut && !(qid in got) && !failed.has(qid));
    showTiles();

    // The fee rates
    let feeDays = new Set();
    try {
      if (stale()) throw new Stale();
      const sql = fill(FEES_READ, {}, ctx.dates);
      const fees = await ctx.browser.runWith(ctx.manifest, namedTables(sql), ctx.dates[0], ctx.dates[1], sql, { stale });
      if (fees === undefined || stale()) throw new Stale();
      feeDays = feeChangeDays(fees);
      feeLine.textContent = `· ${feeBasisText(day, feeDays)}`;
    } catch (e) {
      if (e instanceof Stale || stale()) return;
      feeLine.textContent = `· the fee rates could not be read: ${e?.message ?? e}`;
      feeLine.className = "bad";
    }

    // The sections, one after another
    for (const v of views) {
      v.setStatus("Running…");
      try {
        got[v.qid] = await ask(v.qid, v.values, (text) => v.setStatus(text));
        v.draw(got[v.qid]);
      } catch (e) {
        if (e instanceof Stale || stale()) return;
        failed.add(v.qid);
        v.fail(e);
      }
      showTiles();
    }

    // The strip
    const days = stripDays(day, ctx.dates);
    const known = days.filter((d) => d !== null);
    const shown = (d) => !leftOut(status.get(d)?.complete ?? null, includeOn);
    if (!chartsFailed) strip.say("Reading the last 14 days…");
    let q3Days;
    const q7bDays = new Map();
    try {
      q3Days = await ask(Q3, { from: known[0], to: day, include_incomplete: include });
      for (const d of [...known].reverse()) {
        if (shown(d)) q7bDays.set(d, await ask(Q7B, sectionValues(ctx.library.queries.get(Q7B), d, include)));
      }
    } catch (e) {
      if (e instanceof Stale || stale()) return;
      if (!chartsFailed) strip.say(`The last 14 days could not be read: ${e?.message ?? e}`, true);
      return;
    }
    const values = stripValues(days, { q3: q3Days, q7b: q7bDays, q9: q9All ?? undefined }, status, includeOn);
    const entries = days.map((d, i) => ({ day: d, label: shiftDay(day, i - (days.length - 1)), headlines: values[i],
                                          complete: d === null ? null : status.get(d)?.complete ?? null, reason: status.get(d)?.reason ?? null,
                                          leftOut: d !== null && !shown(d), feeChange: d !== null && feeDays.has(d) }));
    let echartsModule;
    try {
      echartsModule = await library;
    } catch {
      return;                                              // said already
    }
    if (stale()) return;
    try {
      drawStrip(echartsModule, entries);
    } catch (e) {
      strip.say(`The strip could not be drawn: ${e?.message ?? e}`, true);
    }
  }

  /** The four charts of the strip for `entries` (one a day, the chosen day last); a click on a bar opens its day. */
  function drawStrip(echartsModule, entries) {
    const colors = chartColors(doc);
    strip.grid.hidden = false;
    strip.cells.forEach((cell, k) => {
      const spec = STRIP[k];
      const today = entries.at(-1);
      const value = today.headlines && !today.leftOut ? spec.value(today.headlines) : null;
      cell.value.textContent = value === null ? "—" : spec.text(value);
      const chart = echartsModule.init(cell.host, null, { renderer: "canvas" });
      charts.push(chart);
      chart.on("click", (params) => {
        const picked = params?.componentType === "series" ? entries[params.dataIndex]?.day : null;
        if (picked) go(picked);
      });
      chart.setOption(stripOption(spec, entries, colors, doc), { notMerge: true });
    });
    strip.message.hidden = true;
    if (globalThis.ResizeObserver) {
      observer = new ResizeObserver(() => { for (const chart of charts) chart.resize(); });
      observer.observe(strip.grid);
    }
  }

  return run().catch((e) => {
    if (!stale()) main.append(el(doc, "p", { className: "bad" }, `The report could not be drawn: ${e?.message ?? e}`));
  });
}
