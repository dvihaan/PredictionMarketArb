# Researcher Guide (Stage 3.L) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `docs/RESEARCH_GUIDE.md`, a walkthrough that takes a researcher from why the project exists, through a route
along the chain of evidence on the research page, to reading results honestly — plus links to it from the README and
the page's header.

**Architecture:** The controller (who alone has AWS and live-site access) runs every example on the laptop over the
published results and hands the writer the numbers as files. One writer drafts the whole guide in one voice from the
design and those files. A small test guards the guide's facts that can be checked mechanically (page words, query
ids, links, no secrets). The controller then checks every number and walks every step on the live page; Binoy
reviews; the page link is published after the merge to `main`.

**Tech Stack:** Markdown; Python `unittest` for the guide test; plain ES modules and `node --test` for the page link.

**Spec:** `docs/RESEARCH_PAGE_DESIGN.md` §7 (approved by Binoy 2026-12-04), with §7.11 the narrative.

**Progress:** done 2026-12-05 (approved 2026-12-04; merged to `main`, header link live). Done: Task 1 (example data), Task 2 (the guide, 693 lines, and its test; reviewed, one fix round; 0aab8fe, fcddd30), Task 3 (links, 9c1170a), Task 4 (every number rerun and every step walked on the live page: no mismatch); Task 5 Step 1 (Binoy's first read 2026-12-05: step 10's Tests column and the narrative's numbers from the docs stay; four polish fixes, 59656b2), Step 2 (final review, Opus: 4 Important and 8 Minor, fixed in 8cf7ed7, re-reviewed clean), Step 3 (design §7.12 results, §7.13 rulings; TASKS 3.L done). Step 4 (merged to `main` 2026-12-05, 6b61a4e, pushed by Binoy; page published; header link checked live). **Done.**

## Global Constraints

- The repository is public: the guide holds no address, password, bucket, account ID, workgroup or database name, or
  email. Getting in: "the address and password come from whoever runs the system".
- Writers run no AWS commands and make no requests to the live site; the controller runs the examples and the live walk.
- The hypothesis is the page's two claims, worded as the page words them: "claim 1: gaps exist", "claim 2: they can be
  traded" (`infra/site/js/details.js` `CLAIMS`); taker and maker are two routes to claim 2; staleness and rule
  differences are explanations tested along the route.
- Conclusions: the guide shows what would support or weaken a claim and gives dated numbers; it never declares either
  claim proven or not (Binoy, option A). "What we know so far" covers **2026-11-21 to 2026-12-03** (the current fee
  rates); earlier days are mentioned but kept apart.
- Every "try it" uses the fixed week **2026-11-24 to 2026-11-30** (all days complete on both venues, Q9) and says
  "your numbers will differ for other dates".
- Findings are shared privately with the team: the page link, the date range, the filters and notes; no channel named
  (Binoy, option A).
- Page words are quoted exactly as the page shows them ("SQL that will run", "Open in SQL mode", "Ask in plain
  English", "Put in the editor", "✓ Checked: it compiles", "⚠ Did not compile", "All questions", "Pin details",
  "Guided", "SQL", and any other the guide quotes).
- The guide teaches how to read the page's own help (each question's asks / why / caveats / one row is; the tables
  panel) and does not copy it. Second person, plain short sentences, every term defined at first use; roughly 400–700
  lines; no screenshots.
- Maker vs taker: not compared directly; Q3 against the T-bill, Q7 (live) against Q7c (Vihaan's baseline); Q7's
  headline settings are the cautious cancel model and 1 s latency.
- Commits: `git add` by path, no `Co-Authored-By` or any Claude/AI attribution line, never push.

## Review Focus

- A reader follows a step and the page shows other words or buttons than the guide says → Task 2's page-words test and
  Task 4's live walk.
- A "try it" number differs from what a reader sees with the stated filters → every example states every filter; Task 4
  reruns every number.
- A reader on Q2 picks a closed market and gets 0 rows → step 3 tells them to pick a pair that Q1 shows active in the
  range (Task 2 content check).
- A reader in SQL mode asks about dates outside the data range and trusts an empty answer → "reading results honestly"
  names the data range and the warning the page shows (Task 2 content check).
- A reader treats dated numbers as a verdict on the claims → the conclusions rule above (Task 2 review, Task 5 Binoy).

---

### Task 1 (Controller): Example data

**Files:** the workspace only (`<workspace>/guide-data/`), not committed.

**Produces:** `guide-data/examples/<query id>.csv` (every row) and `guide-data/summary.json`
(`{"try_it_range": ["2026-11-24", "2026-11-30"], "so_far_range": ["2026-11-21", "2026-12-03"], "q2_pair": "<id>",
"queries": {"<id>": {"filters": {...}, "rows": N, "csv": "examples/<id>.csv"}}, "so_far": {...}}`).

- [x] **Step 1:** Run every library query on the laptop (`library.run` over `s3://<bucket>`, as `research.query` does)
  with `from`/`to` = the try-it range and every other filter at its default; Q2 on the pair with the most `pair_quotes`
  rows on 2026-11-28 (`check_engines.busiest_pair`). Write each result's every row to its CSV.
- [x] **Step 2:** "So far" numbers over 2026-11-21 to 2026-12-03, each with the query and filters that give it:
  opportunities and actionable opportunities (Q3); pairs and share of recorded time with a positive gap (Q1); the share
  of moves not followed within 60 s by leading venue (Q6); maker fills, profit and contracts with the cautious cancel
  model and 1 s latency (Q7b); and the same totals for 2026-11-16 to 2026-11-20 marked "before the fee change".
- [x] **Step 3:** Check the files hold no bucket name, address or account ID; record in the ledger where they are.

### Task 2: The guide and its test

**Files:**
- Create: `docs/RESEARCH_GUIDE.md`
- Create: `tests/test_research_guide.py`

**Interfaces:** Consumes Task 1's `guide-data/` files (path given in the dispatch). Produces the guide that Task 3
links to and Task 4 checks.

- [x] **Step 1: Write the failing test** `tests/test_research_guide.py`, class `ResearchGuideTest`:
  - `test_quoted_page_words_exist`: the guide writes every page word as bold double-quoted text, `**"Open in SQL
    mode"**`; every match of `\*\*"([^"]+)"\*\*` occurs verbatim in `infra/site/index.html` or `infra/site/js/*.js`,
    and there is at least one such match.
  - `test_query_ids_exist`: every `Q1`…`Q10`, `Q7a`/`Q7b`/`Q7c` and `qNN_…` id the guide names exists in
    `research/queries/`.
  - `test_relative_links_resolve`: every relative Markdown link (and `#anchor` within the guide) resolves.
  - `test_no_secrets`: no 12-digit number, no `cloudfront.net`, no `amazonaws.com` address, no `@` email address, no
    `prediction-market-arb-` bucket-style name.
  - `test_length`: 400–700 lines.
- [x] **Step 2:** Run `.venv/bin/python -m unittest tests.test_research_guide -v`; expect failures (no guide).
- [x] **Step 3:** Write `docs/RESEARCH_GUIDE.md` per §7.4–§7.11: (1) the research in one page (the §7.11 narrative with
  the chain diagram); (2) before you start; (3) the route, §7.5's ten steps, each with the research question, the claim
  it tests, what to open and with which filters, what to look at, how to read it (what supports or weakens the claim),
  a "try it" with numbers from `guide-data/` only, and where next; (4) reading results honestly; (5) what we know so
  far and sharing a finding; (6) the reference (glossary, the twelve questions on one table, the tables in one line
  each). Read each query's header in `research/queries/` and `research/site_data/tables.json` for what the page shows;
  read `infra/site/js/` for exact page words. Every number in the guide comes from `guide-data/`; name the file and
  row it came from in the report.
- [x] **Step 4:** Run the test; expect PASS. Run `.venv/bin/python -m unittest discover -s tests`; expect all OK.
- [x] **Step 5:** Commit: `docs/RESEARCH_GUIDE.md`, `tests/test_research_guide.py` — "Researcher guide (3.L)".

### Task 3: Links to the guide

**Files:**
- Modify: `README.md` (top), `infra/site/index.html` or the header code in `infra/site/js/app.js`
- Test: `infra/site/test/` (the existing app/header test file, or a new `header.test.mjs`)

- [x] **Step 1: Write the failing test:** the page header (both modes) has a link with text `Researcher guide`, `href`
  `https://github.com/dvihaan/PredictionMarketArb/blob/main/docs/RESEARCH_GUIDE.md`, `target="_blank"` and
  `rel="noopener"`.
- [x] **Step 2:** Run `node --test infra/site/test/`; expect the new test to fail.
- [x] **Step 3:** Add the link to the header, styled like the header's other quiet controls; and at the very top of
  `README.md`, one line: "**Doing research?** Start with the [researcher guide](docs/RESEARCH_GUIDE.md)."
- [x] **Step 4:** Run `node --test infra/site/test/` and `.venv/bin/python -m unittest discover -s tests`; expect all OK.
- [x] **Step 5:** Commit: "Links to the researcher guide: README and the page header". (Not published until Task 5.)

### Task 4 (Controller): Check the guide against the data and the live page

- [x] **Step 1:** Rerun every query of `guide-data/summary.json` with its filters; every number the guide states equals
  the fresh result (or is derived from it as the guide says).
- [x] **Step 2:** Walk every route step on the live page in a headless browser (as in design §6.10): open what the step
  says, set its filters, run, and check the guide's page words, the engine it names and its "try it" result.
- [x] **Step 3:** Any mismatch goes back to the writer as one fix round (resume Task 2's writer), then a scoped re-review.

### Task 5 (Controller with Binoy): Review, merge, publish

- [x] **Step 1:** Binoy reads the guide; his changes go back to the writer as one round.
- [x] **Step 2:** Final whole-branch review of the stage (opus) and its single fix wave, as in 3.I–3.K.
- [x] **Step 3:** Rulings into design §7 (a "Rulings made in execution" table, as §6.11); TASKS.md 3.L done; the plan's
  Progress line.
- [x] **Step 4:** On Binoy's go: merge `arch-redesign` into `main` locally (fast-forward), then `infra/update.sh site`
  so the header link goes live once `main` holds the guide; check the link opens the guide.
