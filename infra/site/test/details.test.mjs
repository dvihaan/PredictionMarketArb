// Tests for js/details.js (what the page says about a question: hover card, pinned panel, "All questions"):
//     node --test infra/site/test/
// The words of a card come from the query file's header, so these tests read the real files of research/queries/. Only the
// pure parts are tested here (the card's content, sentences, search, where the card goes, when it appears); the DOM is thin.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  cardModel, cardPosition, claimText, createHoverCard, enginesText, matchesSearch, panelOffScreen, questionName, questionNumber,
  splitSentences,
} from "../js/details.js";
import { parse } from "../js/library.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const QUERIES = path.join(ROOT, "research", "queries");

/** The parsed queries of research/queries/, by id; the index entries as infra/site_bundle.py writes them. */
function realLibrary() {
  const queries = new Map();
  const entries = new Map();
  for (const file of fs.readdirSync(QUERIES).filter((n) => n.endsWith(".sql")).sort()) {
    const q = parse(fs.readFileSync(path.join(QUERIES, file), "utf8"), file);
    queries.set(q.id, q);
    entries.set(q.id, { id: q.id, file, title: q.title, short: q.meta.short, group: q.meta.group, tests: q.meta.tests });
  }
  return { queries, entries };
}
const { queries, entries } = realLibrary();

// ---- splitSentences ------------------------------------------------------------------------------------------------------

test("splitSentences: one sentence each", () => {
  assert.deepEqual(splitSentences("One. Two! Three? Four."), ["One.", "Two!", "Three?", "Four."]);
  assert.deepEqual(splitSentences("Only one sentence"), ["Only one sentence"]);
  assert.deepEqual(splitSentences("  Spaces   and\n lines   are    tidied.  Yes. "), ["Spaces and lines are tidied.", "Yes."]);
  assert.deepEqual(splitSentences(""), []);
  assert.deepEqual(splitSentences(undefined), []);
});

test("splitSentences: not at decimals, e.g., i.e., or a full stop that a lower-case word follows", () => {
  assert.deepEqual(splitSentences("A move of at least 0.5¢ counts. It is rounded to 0.01 first."),
                   ["A move of at least 0.5¢ counts.", "It is rounded to 0.01 first."]);
  assert.deepEqual(splitSentences("Use a short delay, e.g. 50 ms, for speed. Then compare."),
                   ["Use a short delay, e.g. 50 ms, for speed.", "Then compare."]);
  assert.deepEqual(splitSentences("Two kinds, i.e. Kalshi and Polymarket. Done."), ["Two kinds, i.e. Kalshi and Polymarket.", "Done."]);
  assert.deepEqual(splitSentences("Kalshi vs. Polymarket differ. Yes."), ["Kalshi vs. Polymarket differ.", "Yes."]);
  assert.deepEqual(splitSentences("It ran for 3.5 s. Fine."), ["It ran for 3.5 s.", "Fine."]);
  assert.deepEqual(splitSentences("Ends here. and goes on in lower case."), ["Ends here. and goes on in lower case."]);
});

test("splitSentences: closing brackets and quotes belong to their sentence", () => {
  assert.deepEqual(splitSentences("Left out unless included (Q9 shows them). Names come from the latest row."),
                   ["Left out unless included (Q9 shows them).", "Names come from the latest row."]);
  assert.deepEqual(splitSentences('It is not counted as "no gap". Rows are left out.'), ['It is not counted as "no gap".', "Rows are left out."]);
  assert.deepEqual(splitSentences("Is it so? (Yes.) Then say so."), ["Is it so?", "(Yes.)", "Then say so."]);
  assert.deepEqual(splitSentences("The fee is 0. Names come next."), ["The fee is 0.", "Names come next."]);
});

test("splitSentences on every caveat of the library: nothing lost, nothing cut in the middle", () => {
  assert.equal(queries.size, 13);
  for (const q of queries.values()) {
    const caveats = splitSentences(q.meta.caveats);
    assert.ok(caveats.length >= 1, q.id);
    assert.equal(caveats.join(" "), q.meta.caveats.replace(/\s+/g, " ").trim(), q.id);
    for (const sentence of caveats) {
      assert.match(sentence, /^[A-Z0-9"'(]/, `${q.id}: starts oddly: ${sentence}`);
      assert.match(sentence, /[.!?)"']$/, `${q.id}: ends oddly: ${sentence}`);
    }
  }
});

// ---- cardModel -----------------------------------------------------------------------------------------------------------

test("questionNumber and questionName come from the header's title", () => {
  assert.equal(questionNumber("Q4. Survival by reaction time"), "Q4");
  assert.equal(questionName("Q4. Survival by reaction time"), "Survival by reaction time");
  assert.equal(questionNumber("Q7a. Maker fills"), "Q7a");
  assert.equal(questionName("Q7a. Maker fills"), "Maker fills");
  assert.equal(questionNumber("Q10. Pairs reference"), "Q10");
});

test("cardModel of Q4", () => {
  const m = cardModel(queries.get("q04_survival"), entries.get("q04_survival"));
  assert.equal(m.number, "Q4");
  assert.equal(m.title, "Survival by reaction time");
  assert.equal(m.tests, "claim 2");
  assert.equal(m.row, "one pair");
  assert.equal(m.caveats.length, 10);
  assert.ok(m.caveats[0].startsWith("Delays are measured from when our recorder saw the change."));
  assert.ok(m.caveats[9].startsWith("Names and rule status come from the pair's latest row"));
  assert.deepEqual(m.filters, ["From", "To", "Pair", "Rule status", "Minimum profit at the start ($)", "Include incomplete days"]);
  assert.ok(m.asks.startsWith("For each pair, of the opportunities that appeared"));
  assert.ok(m.why.startsWith("Research says most gaps close within seconds to minutes."));
  assert.equal(m.data, "episodes, pairs, daily_quality");
  assert.equal(m.engines, "browser and Athena");
});

test("cardModel works without an index entry, and says when Athena is the usual engine", () => {
  const q = queries.get("q01_gap_overview");
  assert.equal(cardModel(q).engines, "browser and Athena");
  assert.equal(cardModel(q, { ...entries.get("q01_gap_overview"), engine_note: "athena" }).engines, "browser and Athena (Athena unless you choose the browser)");
});

test("cardModel of every question has every part", () => {
  for (const [id, q] of queries) {
    const m = cardModel(q, entries.get(id));
    assert.match(m.number, /^Q\d+[a-z]?$/, id);
    for (const key of ["title", "asks", "why", "row", "data", "engines"]) assert.ok(m[key].length > 0, `${id}: ${key}`);
    assert.ok(m.filters.length > 0 && m.caveats.length > 0, id);
    assert.equal(m.filters.length, q.params.length, id);
  }
});

test("enginesText", () => {
  assert.equal(enginesText("both"), "browser and Athena");
  assert.equal(enginesText("browser"), "browser only");
  assert.equal(enginesText("athena"), "Athena only");
  assert.equal(enginesText("something else"), "something else");
  assert.equal(enginesText("both", "athena"), "browser and Athena (Athena unless you choose the browser)");
});

test("claimText says what each claim is, and nothing for a question that tests none", () => {
  assert.equal(claimText("claim 1"), "Tests claim 1: gaps exist");
  assert.equal(claimText("claim 2"), "Tests claim 2: they can be traded");
  assert.equal(claimText("both"), "Tests both claims: gaps exist, and they can be traded");
  assert.equal(claimText("none"), "");
  assert.equal(claimText(""), "");
  assert.equal(claimText("claim 3"), "Tests claim 3");
});

// ---- search --------------------------------------------------------------------------------------------------------------

test("matchesSearch looks in the number, title, asks and why; every word must be there", () => {
  const q4 = cardModel(queries.get("q04_survival"));
  const q1 = cardModel(queries.get("q01_gap_overview"));
  assert.ok(matchesSearch(q4, ""));
  assert.ok(matchesSearch(q4, "   "));
  assert.ok(matchesSearch(q4, "survival"));
  assert.ok(matchesSearch(q4, "SURVIVAL"));
  assert.ok(matchesSearch(q4, "q4"));
  assert.ok(matchesSearch(q4, "reaction 250 ms"));                       // asks
  assert.ok(matchesSearch(q4, "how fast a trader"));                     // why
  assert.ok(!matchesSearch(q4, "survival zebra"));
  assert.ok(!matchesSearch(q1, "survival"));
  assert.ok(matchesSearch(q1, "a ranking of pairs?"));      // punctuation is not part of a word
  assert.ok(!matchesSearch(q4, "Names and rule status come from"));       // caveats are not searched
});

// ---- where the card goes -------------------------------------------------------------------------------------------------

test("cardPosition: beside the row, below it when there is no room, always inside the window", () => {
  const view = { width: 1200, height: 800 };
  const card = { width: 360, height: 300 };
  assert.deepEqual(cardPosition({ left: 0, right: 220, top: 100, bottom: 124 }, card, view), { left: 228, top: 92 });
  // not enough room on the right (a narrow window, the list above the page): under the row, from its left edge
  assert.deepEqual(cardPosition({ left: 12, right: 400, top: 100, bottom: 124 }, card, { width: 600, height: 800 }), { left: 12, top: 132 });
  // near the bottom of the window the card moves up
  assert.deepEqual(cardPosition({ left: 0, right: 220, top: 700, bottom: 724 }, card, view), { left: 228, top: 492 });
  // never above the top or left of the window
  assert.deepEqual(cardPosition({ left: 0, right: 220, top: 0, bottom: 24 }, card, view), { left: 228, top: 8 });
  assert.deepEqual(cardPosition({ left: 0, right: 100, top: 100, bottom: 124 }, { width: 500, height: 100 }, { width: 300, height: 800 }),
                   { left: 8, top: 132 });
});

// ---- when the card appears -----------------------------------------------------------------------------------------------

/** Timers that move only when the test says: setTimer / clearTimer as setTimeout / clearTimeout, and tick(ms). */
function fakeClock() {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  return {
    setTimer: (fn, ms) => { const id = nextId++; timers.set(id, { at: now + ms, fn }); return id; },
    clearTimer: (id) => { timers.delete(id); },
    tick(ms) {
      const end = now + ms;
      for (;;) {
        const due = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        timers.delete(due[0]);
        now = due[1].at;
        due[1].fn();
      }
      now = end;
    },
  };
}

function hoverCard(options = {}) {
  const clock = fakeClock();
  const log = [];
  const card = createHoverCard({ show: (id) => log.push(`show ${id}`), hide: () => log.push("hide"), ...clock, ...options });
  return { card, clock, log };
}

test("hover card: appears 300 ms after the pointer or focus arrives, not before", () => {
  const { card, clock, log } = hoverCard();
  card.enter("q04");
  clock.tick(299);
  assert.deepEqual(log, []);
  clock.tick(1);
  assert.deepEqual(log, ["show q04"]);
});

test("hover card: a pointer that leaves before 300 ms shows nothing", () => {
  const { card, clock, log } = hoverCard();
  card.enter("q04");
  clock.tick(200);
  card.leave();
  clock.tick(1000);
  assert.deepEqual(log, []);
});

test("hover card: goes away shortly after the pointer leaves, unless it moves onto the card", () => {
  const { card, clock, log } = hoverCard();
  card.enter("q04");
  clock.tick(300);
  card.leave();
  clock.tick(149);
  assert.deepEqual(log, ["show q04"]);
  clock.tick(1);
  assert.deepEqual(log, ["show q04", "hide"]);

  const second = hoverCard();
  second.card.enter("q04");
  second.clock.tick(300);
  second.card.leave();
  second.clock.tick(100);
  second.card.cardEnter();                      // the pointer reached the card in time: it stays
  second.clock.tick(1000);
  assert.deepEqual(second.log, ["show q04"]);
  second.card.cardLeave();
  second.clock.tick(150);
  assert.deepEqual(second.log, ["show q04", "hide"]);
});

test("hover card: moving to another question while a card is open moves the card at once", () => {
  const { card, clock, log } = hoverCard();
  card.enter("q04");
  clock.tick(300);
  card.leave();
  clock.tick(50);
  card.enter("q05");
  assert.deepEqual(log, ["show q04", "show q05"]);
  clock.tick(1000);
  assert.deepEqual(log, ["show q04", "show q05"]);        // the earlier leave no longer hides it
});

test("hover card: entering the question whose card is open does nothing; dismiss (Escape) closes it and cancels a wait", () => {
  const { card, clock, log } = hoverCard();
  card.enter("q04");
  clock.tick(300);
  card.enter("q04");
  assert.deepEqual(log, ["show q04"]);
  card.dismiss();
  assert.deepEqual(log, ["show q04", "hide"]);
  card.dismiss();
  assert.deepEqual(log, ["show q04", "hide"]);            // nothing open: nothing to hide
  card.enter("q06");
  clock.tick(100);
  card.dismiss();
  clock.tick(1000);
  assert.deepEqual(log, ["show q04", "hide"]);
});

test("hover card: the delays can be set", () => {
  const { card, clock, log } = hoverCard({ delay: 0, grace: 10 });
  card.enter("q01");
  clock.tick(0);
  assert.deepEqual(log, ["show q01"]);
  card.leave();
  clock.tick(10);
  assert.deepEqual(log, ["show q01", "hide"]);
});

test("hover card: dispose (the list was shown again) cancels what is waiting and what is leaving, and never shows or hides", () => {
  const waiting = hoverCard();
  waiting.card.enter("q04");
  waiting.clock.tick(100);
  waiting.card.dispose();
  waiting.clock.tick(1000);
  assert.deepEqual(waiting.log, []);

  const leaving = hoverCard();
  leaving.card.enter("q04");
  leaving.clock.tick(300);
  leaving.card.leave();                         // its hide timer is running when the page opens another question
  leaving.card.dispose();
  leaving.clock.tick(1000);
  assert.deepEqual(leaving.log, ["show q04"]);  // the old card does not repaint what the new screen has put there
  leaving.card.dismiss();
  leaving.card.enter("q05");
  leaving.clock.tick(1000);
  assert.deepEqual(leaving.log, ["show q04"]);  // and it stays dead
});

test("panelOffScreen: the panel must be brought up when its top is not on the screen", () => {
  assert.equal(panelOffScreen({ top: 54, bottom: 900 }, 800), false);       // beside the page, partly below the fold: its top shows
  assert.equal(panelOffScreen({ top: 0, bottom: 800 }, 800), false);        // pinned to the top of the window
  assert.equal(panelOffScreen({ top: 1400, bottom: 2000 }, 800), true);     // phone width: under the results
  assert.equal(panelOffScreen({ top: 800, bottom: 1400 }, 800), true);
  assert.equal(panelOffScreen({ top: -243, bottom: 800 }, 800), true);      // scrolled past it
});
