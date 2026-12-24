# TASKS — Architecture redesign tracker

Branch: `arch-redesign` · Foundational plan: [docs/ARCHITECTURE_PLAN.md](docs/ARCHITECTURE_PLAN.md)

**Now (2026-12-21):** **Data collection paused 2026-12-21 05:53 UTC** (recorder machine stopped, job schedules disabled, four alarms muted; page, data and assistant stay up; data 2026-11-16 to 2026-12-20; [docs/PAUSE_AND_RESUME.md](docs/PAUSE_AND_RESUME.md)). Before that: Stages 0, 2 and 5 done; Stage 1 done except watching Polymarket's book-mismatch rate; Stage 6 done except 6.4's re-verify method; 3.A–3.K done (merged to `main` 2026-12-04, deployed and checked live); 3.L researcher guide done 2026-12-05 (merged and pushed; the page's header link is live). 3.N and 7.2 (handoff notes) done 2026-12-05 and merged to `main`. 3.M pair explorer and daily report done 2026-12-06 (live on the page; merged to `main` locally 2026-12-06, for Binoy to push). **Next:** Stage 4 (pair discovery). **Open follow-ups:** a Content-Security-Policy for the page; the final reviews' parked items (3.K, 3.L, 3.M); open questions below.

Status legend: `[ ]` not started · `[~]` in progress · `[x]` done · `[?]` blocked on a decision

**Working rules**
- Ask Binoy before any major design or implementation decision; record the answer in the Decisions log.
- Keep this file current as work happens; expand a stage's steps when we learn something new.
- Leave the contents of `analysis/edge.py` and `analysis/maker.py` unchanged. Their tests must stay green throughout.
- Don't push to `origin` until asked.
- Run all tests: `.venv/bin/python -m unittest discover -s tests`

**Repository layout** (since 2026-11-16)
| Folder | Contents |
|---|---|
| `recorder/` | Everything that runs on EC2: the live recorder (`python -m recorder.main`) and the nightly processing job (`python -m recorder.compact`), which share the book-rebuild code |
| `analysis/` | Vihaan's edge/maker math (`edge.py`, `maker.py`, unchanged), and the ported analysis that builds the episodes, maker models and research tables (`python -m analysis.run`); his original analyzers moved to `deprecated/` in 3.N |
| `research/` | The query library (`queries/`, `library.py`, `python -m research.query`), the engine checks, the page check and the assistant eval; `site_data/` holds the table descriptions and lint rules the page uses (Stages 3.H–3.K) |
| `tools/` | One-off utilities, not part of the running system (`probe_ws.py`, `migrate_sqlite.py`) |
| `tests/` | All tests, incl. Vihaan's `test_edge.py`/`test_maker.py`; captured messages in `tests/fixtures/` |
| `infra/` | CloudFormation, deploy/update/ops scripts (Stage 5), the job machines' scripts (`jobs/`), the API and assistant functions (`api/`) and the research page (`site/`) |
| `docs/` | Architecture plan, Kalshi key guide, Stage 3 and research page designs, research questions, plans (`superpowers/plans/`) |
| `deprecated/` | Original versions, reference only (incl. Vihaan's `analyze_stream.py` and `analyze_maker.py`, which two tests still run as the reference); see `deprecated/README.md` |
| `data/` | Local data (SQLite recording, CSV outputs) |
| root | `README.md`, `TASKS.md`, `requirements.txt`, `watchlist.json` (the pairs file) |

---

## Stage 0 — Setup
- [x] Create branch `arch-redesign` from `main`
- [x] Save the foundational plan as `docs/ARCHITECTURE_PLAN.md`
- [x] Create this tracker
- [x] Commit setup on the branch

## Stage 1 — Recorder rewrite (WebSocket)
- [x] 1.1 Confirm the WebSocket message formats against live endpoints and save sample messages as test fixtures (`tools/probe_ws.py`, run 2026-11-16 from Binoy's Mac)
  - [x] Kalshi auth: RSA-PSS signing works. A signed REST GET returned HTTP 200 and the WS handshake was accepted at `wss://external-api-ws.kalshi.com/trade-api/ws/v2`. The "verify location" notice does not block market data (from the Mac; re-checked from AWS in 6.3).
  - [x] Kalshi `orderbook_snapshot`/`orderbook_delta`: `*_dollars_fp` string pairs and signed `delta_fp`; `seq` contiguous per `sid`; `clock` and `ts_ms` present. WS snapshots matched REST top-3 levels on every book side but one (the book moved between the two calls).
  - [x] Kalshi clock: `sending_ts_ms` is about 20 ms ahead of the Mac's clock → store server timestamps next to `recv_ms`; on EC2, rely on Amazon Time Sync.
  - [x] Polymarket: the initial `book` dump arrives as a JSON **list** in one frame; later events are single objects. `book` carries `bids`/`asks` sorted worst-first, plus `hash`, `tick_size` and `last_trade_price`. Every `price_change` carries **two entries, YES and its mirrored NO**. Text `PING`/`PONG` heartbeat works. No sequence numbers, so gaps can't be detected from the feed.
  - [x] Polymarket NO book = exact mirror of YES (best YES ask = 1 − best NO bid on all 3 pairs).
  - [x] Kalshi `trade` message not observed yet (no trades in 60 s); capture one during the Stage 1 smoke tests (done: Kalshi trade messages are kept in the raw `kalshi_ws` stream and used by compaction; 3.A timed 655 of 686 Kalshi trades from them and 3.E.0 measured their arrival against book changes; no sample is saved as a fixture)
  - Fixtures: `tests/fixtures/kalshi_ws_sample.jsonl`, `tests/fixtures/poly_ws_sample.jsonl`
  - Neither venue's per-connection limit matters at 57 pairs (Kalshi documents 500,000 markets per subscription; Polymarket documents no limit).
- [x] 1.0 Kalshi API key from Binoy's account (done: 5.0, 5.1, 6.3)
  - [x] Read-only key created on kalshi.com with Binoy's own RSA public key (`dbinoy-api-key`, Key ID `b496ed3a-…21da`, 2026-11-15). Private key stays at `~/.kalshi/kalshi_private.pem`. The website offers a read-only option, so the scope-reduction script isn't needed.
  - [x] Check that a signed read request and the WebSocket handshake work despite the "Verify your location" notice: **works from the Mac** (1.1); re-checked from AWS in 6.3 (us-east-2, where the key now lives, 5.0): connected, 56/56 books
  - [x] Stored in SSM Parameter Store by Binoy (2026-11-15): `/prediction-market-arb/kalshi/key-id` and `/prediction-market-arb/kalshi/private-key`. Both are Standard tier SecureStrings in us-east-1, encrypted with `alias/aws/ssm`. Checked: the key ID is a UUID; the private key is a complete PKCS#8 PEM with a trailing newline, so the recorder must strip whitespace when loading it.
  - [x] Both parameters tagged `project`, `environment=dev`, `owner=binoy` (Binoy added the missing tags; verified 2026-11-16)
  - [x] Stage 5 IAM role: allow `ssm:GetParameter` on `/prediction-market-arb/kalshi/*` **in us-east-2** (decrypting with the AWS-managed key needs no extra KMS grant) (done: the `KalshiKey` statement in `infra/stack.yaml`, 5.1; the recorder reads the key on AWS, 6.3)
- [x] 1.2 `recorder/books.py`: `KalshiBook` (snapshot + signed deltas), `SeqTracker` (per-sid gap detection, reset on reconnect), `PolyBook` (book + absolute-size price changes, YES/NO view in record.py's format). Top 25 levels; same price/size rounding as `record.levels()`. `tests/test_books.py`: 11 tests, incl. fixture replays (the Polymarket YES/NO mirror holds after 91 changes).
  - Local dev env: `.venv` on Python 3.12.13; run tests with `.venv/bin/python -m unittest discover -s tests`
  - [x] Kalshi delta replay checked live (2026-11-16): after 90 s and ~130 deltas, **all 56 rebuilt books matched REST exactly**
- [x] 1.3 Feeds. `recorder/kalshi_ws.py`:
  - signed handshake; subscribes `orderbook_delta` (with `use_yes_price: false` pinned) and `trade`
  - add/delete markets on a live connection; seq-gap → `get_snapshot` resync
  - empty snapshot → checks REST market status before dropping a closed market
  - reconnects with backoff
  
  `recorder/poly_ws.py`:
  - YES tokens only; `PING` every 10 s; reconnects after 30 s of silence
  - subscribe/unsubscribe on a live connection
  - REST book check every `--poly-check` s (default 30, was 120): re-checks after 3 s, then re-subscribes tokens that still differ
  - REST books saved to the `poly_rest` stream as checkpoints
  - `recorder/auth.py`: key from SSM or a file; RSA-PSS/Ed25519 signing
- [x] 1.4 `recorder/sink.py`:
  - raw layout `raw/stream=<stream>/date=/hour=/<host>-<start_ms>.jsonl.gz`; streams `kalshi_ws`, `poly_ws`, `poly_rest`, `trades`, `coverage`
  - files written as `.part` with a gzip sync-flush every 5 s, so a crash loses at most ~5 s
  - leftover `.part` files are recovered on start; finished files upload to S3 and are then deleted locally
  - Deviation from the plan: partitioned by `stream=` instead of `venue=`, because each venue has several streams
- [x] 1.5 `recorder/pairs.py`: load from a file or `s3://`; reload every `--pairs-reload` s (default 300). Closed Kalshi markets are dropped automatically (live: `KXGOVAK-26-JKRE` found `finalized`).
- [x] 1.6 `recorder/trades.py`: REST trade backfill using `record.py`'s fetchers. Watermarks are kept in `state/trade_marks.json`, with a `--backfill-hours` fallback; marks don't advance on an interrupted fetch.
- [x] 1.7 Coverage events: started/stopped, connected/disconnected, resync, trade_seq_gap, market_closed, markets_changed, book_mismatch, rest_missing, check_failed, poll_errors
- [x] 1.8 `recorder/main.py` (all intervals configurable; `--no-kalshi`, `--duration`, S3 upload optional) and `requirements.txt` (pinned)
  - Live run (150 s, 57 pairs) wrote all 5 streams, backfilled 216 trades and stopped cleanly
  - Bug found and fixed: Kalshi `ok` replies carry seq numbers, and skipping them caused a false gap → regression test added
  - `tests/test_feeds.py` + `tests/test_sink.py`: 27 tests in total, all passing; Vihaan's 25 still pass
- [x] 1.9 Old files kept but flagged (Binoy's choice), each with a "DEPRECATED - do not use" header naming its replacement:
  - `deprecated/record.py`, `deprecated/analyze.py`, `deprecated/digest.py`, `deprecated/backup.py`
  - `deprecated/deploy/setup.sh`, `deprecated/deploy/recorder.service`
  - `deprecated/README.md` lists what replaced each one
  - Moved with `git mv`, so history follows. A first pass used a `_deprecated` filename suffix at the root; it was replaced the same day by the folder.
  - The trade fetchers were copied unchanged into `recorder/rest_trades.py`, so no new code imports a deprecated file
  - README has a banner pointing to the redesign and the moved files; its body is rewritten in Stage 7
  - ⚠ Vihaan's scheduled task `predictionmarketarb-daily-update` runs `python digest.py`; it will fail on this branch (the digest is replaced by CloudWatch alarms)
- [x] 1.11 Repository reorganized by role (Binoy, 2026-11-16):
  - `edge.py`, `maker.py`, `analyze_stream.py`, `analyze_maker.py` → `analysis/`, contents unchanged except the analyzers' default paths, which now point to the project root
  - `test_edge.py`, `test_maker.py` → `tests/`, with a two-line path setup added
  - Untracked Vihaan's committed `__pycache__/*.pyc` (already in `.gitignore`)
  - Verified: all 53 tests pass with one command; both analyzers give **byte-identical** CSV output before and after the move; the recorder still starts
- [x] 1.10 Polymarket closed-market handling, matching Kalshi. A subscribed token with no book is looked up each check: if REST has a book, it re-subscribes (`book_missing`); if Polymarket's market data says closed, it logs `market_closed` and unsubscribes.
  - Quirk: Polymarket's markets endpoint omits closed markets unless `closed=true` is passed, and then returns only closed ones
  - Live: the Alaska governor token was detected closed and unsubscribed; books 56/56
- **Finding: Polymarket's live feed can be wrong with no fault on our side.** In the first live run, 2 of 57 books diverged within about 2 minutes: one level off by exactly 60 or 20 contracts, from a `price_change` stamped 1 ms after Polymarket's own book timestamp. Both REST and a fresh WS snapshot omitted that change for 25+ s, and no reversing message ever arrived. The REST check caught and fixed both. Implication: between checks, a Polymarket book can be wrong for up to `--poly-check` seconds.
  - [x] Compaction (Stage 2) should flag the window between a detected mismatch and its correction as suspect (done: 2.1 suspect rows; per-level markers in 3.A)
  - [x] Check interval lowered to 30 s (Binoy, 2026-11-16)
  - [ ] Watch the mismatch rate over the first days on AWS. Early runs show roughly 1 mismatch per 30 s check across 56 books, each a single level. Investigate whether it's always the same pattern (a `price_change` that Polymarket's own book never includes).

## Stage 2 — Compaction & migration
- [x] 2.0 Measured data volume from the live run (57 pairs): about **29 msgs/s, ~350 MB/day of compressed raw files (~10 GB/month)**. The Polymarket feed is ~230 MB/day and the REST checks ~84 MB/day at 30 s. The plan estimated under 1 GB/month (made before the switch to WebSockets). S3 Standard ≈ $0.24/month per month of raw data kept. Re-measure on AWS: this sample is 150 s at one time of day.
- [x] 2.1 `recorder/compact.py` (nightly job: `python -m recorder.compact --store <dir|s3://bucket> [--date D] [--days N] [--pairs <file>]`)
  - Replays one UTC day's raw messages through `recorder/books.py`, the same code the recorder runs live
  - Outputs, each overwritten on re-run, so the job is idempotent:
    - `curated/books/venue=/date=/part-0.parquet`: one row per book change, top 25 levels. Columns: `ts_ms` (our receive time), `server_ms`, `market`, `yes_bids`, `no_bids` (list of {price, size}), `source` (snapshot/delta/rest_repair), `suspect`
    - `curated/trades/venue=/date=<trade date>/part-0.parquet`: merged into the trade's own date and de-duplicated on `trade_id`; REST rows win over WS rows
    - `curated/coverage/date=/part-0.parquet`: recorder events, with details as JSON
  - Book state carries across days via `curated/_state/books/date=D.json`. A missing previous day is processed first, up to 7 days back.
  - Suspect rows. Kalshi: from a `resync` until the market's fresh snapshot. Polymarket: from the last REST check that matched until the confirmed mismatch. At the mismatch, a `rest_repair` row applies Polymarket's REST book.
  - Verified on live data: both repairs exactly matched the fresh snapshot Polymarket sent ~110 ms later
  - Size: Polymarket's curated books are ~90–115 MB/day (top-25 levels repeated on every change). Sorting by market would only save 1.3×, so rows stay in time order for single-pass replay.
  - `recorder/store.py`: the same interface over a local directory or S3. `sink.read_lines` also accepts file bytes.
  - `tests/test_compact.py`: 8 tests (day carry-over, catch-up, Kalshi resync flags, Polymarket flag-and-repair, NO entries ignored, trade de-duplication across days, identical re-runs, coverage JSON)
- [x] 2.2 `tools/migrate_sqlite.py`: Vihaan's SQLite data → curated tables as `part-legacy.parquet`, so it can't collide with the nightly job's files. Book rows get `source = rest_poll`; polling cycles become `poll_cycle` coverage events.
  - Verified: books 28,660 + 84,839, trades 7,588 + 3,912 and 7,232 cycles all reconcile 1:1; a spot-checked row matches exactly; 86 MB SQLite → 5.5 MB Parquet
  - [x] Run it against S3 once the bucket exists (Stage 6) (done: 6.3, loaded and reconciled 1:1)
- [x] 2.3 Reference data (`recorder/refdata.py`, run by the nightly job with `--pairs`):
  - `ref/pairs/date=D/pairs.json`, plus each venue's full market record per watched market in `ref/markets/date=D/{kalshi,poly}.jsonl.gz` (title, rules text, status, settlement result)
  - D is the date fetched, since the venues only serve current metadata. Intraday pair changes are visible in `pairs_reloaded` coverage events.
  - Verified live: 57 + 57 records, 0 errors; Kalshi already shows `KXGOVAK-26-JKRE` finalized with result `yes`
  - `valid_from`/`valid_to` versioning of pairs is deferred to Stage 4, where the pair-discovery agent maintains the list
- [x] 2.4 Nightly schedule on EC2: a systemd timer, defined in Stage 5's instance setup (done: 5.1, 6.3; superseded by 3.G, where a scheduler launches a transient job machine and the recorder machine's timers were removed, `4b58bdb`, design §4.12)
- Total tests: 61 passing (36 new + Vihaan's 25)

## Stage 3 — Analysis (design: [docs/STAGE3_DESIGN.md](docs/STAGE3_DESIGN.md), decisions made with Binoy 2026-11-17 and built as 3.A–3.E; 3.F onward are designed in [docs/RESEARCH_PAGE_DESIGN.md](docs/RESEARCH_PAGE_DESIGN.md))
- [x] 3.0 Design rounds with Binoy (2026-11-17): all decisions are in the design doc and the decisions log
- [x] 3.A Upstream changes: code done and tested; deployed 2026-11-17 (server on `2ae4590`, below); the Glue columns came with the 3.G template deploy (`44fc2e7`)
  - Pre-checks on real data (2026-11-17):
    - Polymarket `last_trade_price` prints exist, arrive ~47 ms after the trade, YES tokens only
    - Treasury bill-rate CSV works: 13-week coupon equivalent 4.26% on 2026-11-16
  - [x] `suspect_levels list<struct<side, price>>` on books
    - Polymarket: at a repair, the levels where our book differed from REST, in yes_bids/no_bids terms. Suspect rows are held per token until the repair, so **files are no longer strictly time-ordered** (documented: sort by ts_ms).
    - Kalshi resync, or a Polymarket window without a REST book: NULL (whole book uncertain)
  - [x] Manifest entries carry `bytes` + `modified` (store `list_meta` for local/S3)
  - [x] Trades `recv_ms`
    - Kalshi WS trades keep it, including when the REST row wins the de-duplication
    - Polymarket REST trades get it from a matching print (same YES token and price, within 2 s, each print used once)
  - [x] `ref/pairs/date=D/pairs.jsonl`; `ref/rates/date=D/tbill.json` (falls back to last year's file in early January; logged if not fetched)
  - [x] Tests: 8 new (80 total)
  - [x] Validated on a local copy of Nov 16 raw data: row counts identical to production; 49 s; ~350 MB peak on the Mac
    - **Suspect markers:** all 5,626 suspect Polymarket rows have known levels (avg 1.4). Of ~8,000 marked levels: **33 at the best price**, 827 at 2–5, 3,556 at 6–25, 3,611 beyond the top 25 or removed.
    - **Trade timing:** Kalshi 655/686 (95%). Polymarket **31/175 (18%)**: prints are YES-token only and REST prices are averaged per taker order. → Polymarket maker timing mostly uses 1-second REST timestamps. Raise in 3.E: subscribe to NO tokens too, for their prints?
  - [x] Deployed before tonight's run (Binoy's choice, 2026-11-17 04:05 UTC): pushed (auto-synced) and `infra/update.sh` → server on `2ae4590`
    - Reprocessed Nov 16 on the server (85 s): same row counts, new columns
    - Refreshed Nov 17 (74 s; 10/43 Polymarket trades timed by a print)
    - Reference snapshot now has `pairs.jsonl` and `tbill.json` (4.26%, 2026-11-16); 0 OOM kills
    - One Kalshi metadata fetch hit **HTTP 429** (rate limit, shared with the recorder's trade polling) → `fetch_market` now retries 429/5xx with backoff (1, 2, 4 s); tests added. Shipped with the 6.8 deploy (server on `286be0e`, 2026-11-17).
  - Glue columns for `suspect_levels` and trades `recv_ms` came with the 3.G template deploy (`44fc2e7`)
- [x] 3.B `analysis/data.py`: `open_data(source, password, from_date, to_date)` → DuckDB views for every curated table in range, plus `.pairs(d)` and `.tbill(d)`
  - Sources: local dir (read in place), `https://` + password (Bearer), `s3://` (AWS credentials)
  - Remote files are cached under `~/.cache/prediction-market-arb/<host>/` and re-fetched only when the manifest's `bytes`/`modified` change
  - `pairs(d)`: that day's snapshot → latest before → earliest after → `watchlist.json` (needed for the legacy Nov 9–12 days, which predate the snapshots); returns which one was used
  - `tbill(d)`: same lookup; (None, None) if none stored yet
  - `analysis/__init__.py` appends the package folder to `sys.path`, so Vihaan's unchanged `maker.py` (`from edge import …`) can be imported
  - `tools/query.py` is now a thin wrapper (`--source`, `--cache`) and reports cache downloads
  - Tests: `tests/test_data.py`, 8 tests (local views and dates, pairs/T-bill fallbacks, a real HTTP server with password: first run downloads, second downloads nothing, a changed file is re-fetched alone, range limits downloads, wrong password fails)
  - Live: first run 32 files / 31 MB / 8.3 s; second run 0 downloads / 0.5 s. Live data shows `suspect_levels` (Nov 16: 5,626 rows; Nov 17: 6,143; 0 whole-book); legacy files without the column read fine (`union_by_name`).
- [x] 3.C `analysis/replay.py` + `analysis/episodes.py` + `analysis/run.py` (`python -m analysis.run episodes`)
  - Legacy days: one evaluation per polling cycle, exactly as the original. Live days: one evaluation per distinct receive time; rows sharing a ms are applied together, in file order.
  - New columns: `uncertain` (peak walk used a marked level) and `uncertain_any`, `tbill_pct`, `excess_annualized_pct`, and `profit/size_{50,250,1000,5000}ms` (books as they stood L ms after the start; unknown if data ended or coverage was lost first)
  - Live coverage: recorder stopped→started is a gap; started without a stop means a crash (gap from the last data); a venue disconnect ends episodes; market_closed ends that pair's episodes
  - **GATE PASSED: Vihaan's `episodes.csv` reproduced exactly.** 157/157 episodes identical in all 17 original columns, same order (times exact, not just within one cycle). It's a permanent test (`tests/test_episodes.py::LegacyReproductionTest`).
  - Live Nov 16–17 (8.5 h): 352 episodes; 21 beat the T-bill; 240 still profitable 1 s after start; 0 uncertain at the peak, 8 uncertain at some point (consistent with only 33 of ~8,000 marked levels being at the best price)
  - Bug found and fixed: gap accounting lost clean stop→start gaps (now 2 gaps / 1,180 s, as expected)
  - 9 tests: 8 live rules on synthetic data + the legacy reproduction
  - **Memory:** ~0.9–1.0 GB peak on the Mac for 8.5 h of live data
    - Tried and rejected: DuckDB memory caps (it can't sort nested books within 256 MB)
    - Replaced the full sort with a streaming reorder that holds only `max_lateness` ms of rows: identical results, kept, but **peak memory unchanged (~1 GB)** → the sort wasn't the cause
    - Binoy's call (2026-11-17): stop optimizing; move to **t4g.micro (1 GB)**; measure the real peak on the server in 3.G and revisit only if it doesn't fit
- [x] 3.C.1 Template ready (`InstanceType` default `t4g.micro` on `RecorderInstance`; launch template pinned to `t4g.nano` literally). **Change-set preview (2026-11-17):** LaunchTemplate *not* changed; `RecorderInstance` Modify (InstanceType; 'Conditional' = stop/start for EBS-backed); `InstanceRecoveryAlarm` dimensions refreshed. Preview deleted. Originally: put `InstanceType` on the instance resource (stop/start, disk kept) rather than in the launch template (replacement, ~18 min reinstall). Preview with a change set first. Deploy the raw-file overwrite fix (`408f712`) **before** the resize, since the resize restarts the recorder.
  - First `deploy.sh` (2026-11-17 ~15:58 UTC): stack UPDATE_COMPLETE, but **the instance stayed t4g.nano**. `cloudformation deploy` keeps the *stored* value of parameters not passed (InstanceType was stored as t4g.nano), and the new `InstanceType` property still caused a stop/start (~16 s recording gap, no benefit).
  - Fix: `deploy.sh` now passes `InstanceType` (env `INSTANCE_TYPE`, default t4g.micro) and documents the stored-parameter behaviour. Second change-set preview: RecorderInstance Modify (stop/start), launch template untouched.
  - [x] Binoy re-ran `deploy.sh` (2026-11-17 ~16:03 UTC). **Instance is t4g.micro** (confirmed from instance metadata), same instance and disk.
    - Memory 910 MB total, 642 MB available while recording; swap unused
    - Recorder stopped 16:03:48 and was active 16:04:15 → ~27 s gap
    - Code `286be0e`; timers intact (refresh 18:15, nightly 00:30)
    - Cost ≈ +$3/mo, total ≈ $13.50/mo
- [x] 3.D **Maker baseline** (`analysis/maker_baseline.py`, `python -m analysis.run maker-baseline`). Binoy's decision: run Vihaan's `QuoteSim` *unchanged* as a baseline next to the new model; don't carry the polling recorder's workarounds forward and don't chase an exact match.
  - Not carried over: trade-coverage marks (curated trades are complete)
  - Live days have no polling cycles, so "hedge at the next book recorded" = the first book update of any market after the fill. That's usually ms later, far faster than his ~5 s. This is a known baseline artifact; the new model uses an explicit hedge latency.
  - Kept unchanged: his 10 s minimum rest, back-of-queue joining, re-queue after any fill, queue/through fill models, annualized hurdle
  - **Polling days: matches his `maker_fills.csv` row for row (39/39)** even without the marks, which never affected a fill. Permanent test.
  - Live Nov 16–17 (19.6 h of books): 57 fills. Kalshi-side queue model: 39 fills, 915 contracts, quoted 2.97¢ / realized 2.87¢, $26.29. Polymarket side: 2 fills. Through model: 16 fills, $16.50.
  - Runtime: 345 s → 243 s for two live days after scoping the per-update loop to pairs that can change (byte-identical output). Not optimized further (Binoy: no more tuning). Measure the real nightly runtime in 3.G.
  - Review of his maker assumptions (all shown to Binoy):
    - coverage marks and the 10 s rest are polling workarounds
    - "next book" hedging timing
    - re-queue after partial fills
    - never improves the price
    - no caps or rebates
    - Kalshi hedge fee rounded up per fill
  - Fee check: Polymarket prints say `fee_rate_bps: 0` on every trade, but Polymarket's market records show `feesEnabled: true`, `feeSchedule.rate` 0.04 (politics) / 0.05 (culture), takerOnly, `rebateRate: 0.25`. **Vihaan's fee rates are right.** The 25% maker rebate share feeds 3.E. (Kalshi market records carry no fee fields; check the series endpoint later.)
- [x] 3.D.1 **Critical review of the taker analysis**: [docs/TAKER_REVIEW.md](docs/TAKER_REVIEW.md). Binoy adopted A1, A2 (amended), A3, B1, B2, B3, C1, D1, D2; B4 not adopted; C2 stays a documented limitation.
  - Checks behind the amendments:
    - all 57 Polymarket markets have `holdingRewardsEnabled: false` today
    - Kalshi APY 3.50% (help page, verified 2026-11-17; launched 4.05% in Oct 2025); no API
    - venue dates are unreliable as resolution dates (Kalshi expected expiration is a cautious backstop, e.g. Alaska 2027-11-03; Polymarket endDate is sometimes already past, e.g. Ljubljana 2026-11-16)
  - Polymarket market records also carry **liquidity rewards** (`clobRewards`, `rewardsMaxSpread`, `rewardsMinSize`), relevant to the maker model → raise in 3.E
- [x] 3.C.2 **Taker revisions** (from the review), all implemented and tested:
  - `analysis/economics.py`:
    - capital per venue
    - `budget_walk` (edge.walk's rules + a capital cap; with no cap it equals `edge.walk` on 500 random books)
    - carry (Kalshi APY on the Kalshi leg; Polymarket holding rewards where enabled)
    - worst-case end date
  - `analysis/carry_rates.json`: dated rates (Kalshi 4.05% from 2025-10, 3.50% verified 2026-11-17; Polymarket holding rewards 4.00%/3.25%, with sources and caveats)
  - `episodes.py` new columns: `rule_note`, `opportunity_id`, `start_*` (headline), `carry_pct`, `start_total_annualized_pct`, `start_excess_pct`, `worst_case_end` and its worst-case total, `est_resolution_passed`, `profit/size_{1k,10k,50k}`, `peak_capital_kalshi/poly`, `actionable`. Vihaan's original columns are unchanged (the legacy reproduction test still passes).
  - Summary leads with actionable opportunities and the rule-status breakdown, then the largest opportunities by at-start profit
  - D2 `analysis/feecheck.py` + `python -m analysis.run fee-check [--live]`
    - the daily snapshot now also stores Kalshi series fee settings (`kalshi_series.jsonl.gz`; shipped with the 3.E.1 deploy, `662afe2`)
    - **Live check (2026-11-17): all 114 taker-fee rates match** (57 Polymarket, 57 Kalshi with multiplier 1 → 0.07)
    - flagged: `poly_maker_rebate_share` missing from the pairs file (published 0.25) → 3.E
  - Tests: economics 9, episodes +4 (start/capital/carry/excess, budgets, opportunity joining, actionable), fee check 1; **115 total**
  - **First results with the revisions** (Nov 16–17, 19.6 h live):
    - 538 episodes → 379 opportunities → **13 actionable**
    - **Marine Le Pen P_YES+K_NO:** $172.86 at start, $28.36 per $1k, 2.76¢; total 5.7% incl. carry = **+1.4 pts over the T-bill** (arbitrage alone ~2.2%: carry flips the verdict, as the review suspected)
    - Glucksmann +0.5; Time POY Mamdani +10.3
    - **142 opportunities excluded only because their pairs are `template-read`** (e.g. Oscars, +3.2 pts) → reading those rules is high-value (Stage 4 / Vihaan)
  - [x] ~~Add `poly_maker_rebate_share`~~ **Dropped** (Binoy, 2026-11-17): rebates and liquidity rewards are out of the maker model (see 3.E)
- [x] 3.E.0 **Validations before 3.E** (Binoy: validate before deciding):
  - **Rebates are real.** Official Polymarket docs (market details): `feeSchedule.rebateRate` = "fraction of taker fees rebated back to the resting maker", paid daily from a per-market pool. Liquidity rewards are a separate daily per-market program (quadratic score, sampled per minute). Neither matters for the taker hypothesis.
  - **Polymarket fee change effective 2026-11-20 23:59 UTC** (official docs): Culture and non-election Politics 0.04/0.05 → 0.01; maker rebates become tiered 0–15%. Unclear whether this covers the international CLOB we record ("Polymarket DeFi on polymarket.com"). The daily snapshot's `feeSchedule.rate` will show it per market and the fee check will flag it → **pairs-file fee update will be needed (decision then)**.
  - **NO-token prints, validated:**
    - busy external market, 4 min: 226/226 YES-token trades printed on the YES-only connection
    - our markets, all of Nov 17: YES-token trades 1,005/1,019 (98.6%) printed (tx hash); NO-token trades **352/352 never** printed to the YES-only feed
    - our 57 pairs, 15 min with YES-only and NO-only connections: 14 YES trades printed only on YES; 1 NO trade printed only on NO
  - **Root cause of the "18% timed":** prints were matched by *price*, but REST prices are averaged per taker order. **Matching by transaction hash** times ~74% of all Polymarket trades (98.6% of YES-token trades).
  - Data API v1 has been retired (HTTP 410); v2 (used by the recorder) is fine
- [x] 3.E.1 Transaction-hash matching (code done, `dc6fb22`; tests 118 → pass; all sub-items below done):
  - [x] keep `tx_hash` with Polymarket REST trades (raw `trades` stream, curated `trades` column)
  - [x] match prints by tx hash, with the price match only as a fallback for rows without one
  - [x] fee check: drop the rebate item
  - [x] deployed by Binoy 2026-11-18 (server on `662afe2`, recorder restarted 16:36 UTC); new raw rows verified: Polymarket rows carry the hash, Kalshi rows have none
  - [x] re-fetch Nov 16 onward from the Data API (Binoy, 2026-11-18; done: `4b7579f` deployed and the re-fetch checked, below). Validating it first found:
    - **the live poll misses about two thirds of Polymarket trades.** Re-fetch since Nov 16 19:00 UTC (recording start): 3,545 trades, of which only 1,217 are in raw. Curated Nov 17: 601 of 1,678. Every curated trade id is in the re-fetch (no id mismatch, so no double counting)
    - cause: the Data API publishes trades late (recorded trades first seen p50 78 s, p90 130 s, p99 26 min after the trade); the poll re-reads only its last 60 s (`TRADE_LAG_MS`, unchanged from Vihaan's recorder), so later-published trades are never fetched. The loss is steady across every hour
    - Kalshi is complete: a re-fetch of Nov 16–18 matches curated exactly (788 / 2,891 / 1,192 trades)
    - compaction bug (mine, from 3.E.1): when one trade was stored without a hash and later with one, the old price-matched time could stick. Fixed: one row per trade id per day, the hashed row preferred; when only one of two rows has the hash, it decides time and hash (`merged_timing`). Tests 131 → 133
    - unbiased delay probe (25 min, 40 trades): published p50 177 s, p90 255 s, max 301 s after the trade; only 22% within 60 s. Looks like batches about every 5 min
    - fix (Binoy chose look-back + nightly re-fetch): the Polymarket poll re-reads the last 60 min (`POLY_LOOKBACK_MS`) and returns only trades it hasn't returned before (raw stays small); the nightly job runs `compact --refetch-poly`, which re-fetches the previous day first and, if that fails, still processes the day but withholds NightlyOK so the alarm emails
    - `recorder/refetch.py`: writes a day's re-fetched trades to that day's raw partition (`hour=23/refetch-…`), so compaction times them against that day's prints
    - tests 131 → 138 (compaction merge 2, re-fetch 3, poller 2)
    - [x] Binoy deployed `4b7579f` (2026-11-18 17:23 UTC). On the server, under the compaction lock (`pma-backfill`, ~10 min CPU): re-fetched Nov 16–18 (1,773 / 1,678 / 1,338 trades), rebuilt Nov 16–17 and today (today's Polymarket trades table started empty first)
    - [x] checked: every Polymarket trade from Nov 16 00:00 to the fetch (4,789) is stored, all with a hash, no duplicates. The live poll since the restart caught 43 of 43, none written twice
    - receive times since recording began, by token: YES-token trades 83% (Nov 16, first hours), 98.9% (Nov 17), 100% (Nov 18); NO-token trades 0% (not subscribed). NO-token trades are 25% of Nov 17's trades and 49% of Nov 18's, so overall 74% and 51% are timed
    - [x] re-run the live maker model on the complete trades (results under 3.E)
    - [x] nightly re-fetch verified (2026-11-28): every nightly run Nov 19–28 re-fetched the previous day (1,171–3,367 Polymarket trades) and finished in ~7 min (4–5.5 min CPU); recorder up since Nov 18 17:23 UTC; all alarms OK
- [x] 3.E `analysis/maker_live.py` (scope confirmed by Binoy, 2026-11-17; modelling decisions in the log; `python -m analysis.run maker-live`; done: results reviewed with Binoy and re-run on complete trades 2026-11-18, `8327ca2`; per-day nightly runs since 3.G, `d730c5e`):
  - joins the best bid only
  - queue tracking (`--cancel-model pessimistic|pro-rata`)
  - explicit hedge latency
  - markouts at 1/10/60 s
  - position caps per pair and in total
  - **no rebates and no liquidity rewards** (stated in the results)
  - results side by side with Vihaan's baseline
  - [x] trade/book arrival order measured (Kalshi ±1 ms; Polymarket book first, 95% within 184 ms) → 2 s reconcile window
  - [x] tests (13): queue arithmetic both orders, cancel models, latency, stale fills, untimed trades, caps, gaps
  - [x] first results, Nov 16–17 (28 h of live books; laptop run 10.5 min, 1.5 GB peak). Pessimistic, 1 s:
    - 126 fills, 2,891 contracts, all hedged; $64.07 (baseline queue model: 73 fills, $44.87)
    - realized edge 2.22 c per contract; 20.4%/yr on capital to resolution (T-bill ~4.3%)
    - latency: 250 ms → 5 s cuts realized edge 2.25 → 1.74 c and doubles stale fills (14 → 25)
    - pro-rata cancels: ~35% more fills, lower edge per contract, ~8% more profit
    - mid moves ~0.2 c against us within 1 s of a fill (adverse selection), so far smaller than the edge
    - Kalshi as maker earns nearly everything; Polymarket as maker gets 3–8 fills (smaller quoted edge; averaged and mostly untimed REST trades)
    - concentrated: KXTIME-26-ZOH (hit its $1,000 cap) + KXOSCARDOCU-27-YOU (template-read) = ~73% of profit
    - capital: ~$2.8k committed in 28 h and locked to resolution, so $55/day can't continue on a $10k cap: at ~20%/yr, $10k earns ~$5.50/day
  - [x] reviewed with Binoy (2026-11-18): headline now read-close pairs only (baseline and live), template-read pairs on their own lines, then all pairs; top pairs mark non-read-close with *. Test added (14)
  - [x] re-run on complete Polymarket trades (2026-11-18; same days, 9,083 trades applied, was 7,672). Pessimistic, 1 s:
    - **headline (read-close pairs): 99 fills, 2,244 contracts, 1.72 c per contract, $38.60, 23.3%/yr** (baseline queue model, same pairs: 61 fills, $33.33)
    - template-read pairs: 45 fills, $28.93, 15.7%/yr, of which KXOSCARDOCU-27-YOU $21.18
    - all pairs: 144 fills, $67.52, 19.3%/yr (was $64.07 before the re-fetch); baseline queue 79 fills, $47.04 (was $44.87)
    - Polymarket as maker: 3 → 21 fills, $0.49 → $3.95, 0.39 c per contract, 9.7%/yr. Still small: quotes resting on Polymarket have thin quoted edges (0.7 c). Kalshi as maker barely changes ($63.57)
    - the headline is concentrated: KXTIME-26-ZOH is $25.69 of the $38.60 (67%), and it hit its $1,000 cap
    - latency still matters most: read-close realized edge 1.75 c at 250 ms, 1.13 c at 5 s
**Research page and data, 3.F–3.N** (breakdown approved by Binoy, 2026-11-28). Goal: researchers (Vihaan and others, no AWS
access) answer the research questions in [docs/RESEARCH_QUESTIONS.md](docs/RESEARCH_QUESTIONS.md) from the password-protected
web page, in a **guided mode** (pick a question, set filters, see a table) and a **SQL mode**, which complement each other:
the guided mode shows the SQL it runs, so users can learn it; the SQL mode offers guidance and a plain-English assistant.
Each stage gets a short design for Binoy's approval and is checked before the next starts.
- [x] 3.F Research tables (`analysis/research.py`; laptop first). Design approved 2026-11-28: [docs/RESEARCH_PAGE_DESIGN.md](docs/RESEARCH_PAGE_DESIGN.md) §3; plan: [docs/superpowers/plans/2026-11-28-research-tables.md](docs/superpowers/plans/2026-11-28-research-tables.md). Replaces the planned separate `gaps`, `leadlag` and `stale` tables:
  - `pair_quotes`: one row per pair each time either venue's best price or its size changes: both venues' best bids and sizes (YES and NO), the gap after fees per contract for both directions, the size at those prices, ms since each venue's best price last changed, return per year (exact columns in the 3.F design)
  - `pairs` as a table (from `ref/pairs/date=D/pairs.jsonl`)
  - `daily_quality`: per day and venue, hours covered, coverage holes and restarts, suspect share, untimed trades (so Q9 doesn't read the books)
  - "which venue moves first" and "stale quotes" become library queries on `pair_quotes` (3.H), not tables
  - prototype on Nov 27 (no fees yet): 234,502 rows, 2.3 MB for 55 pairs; one row per second is only 16% smaller, so keep every change; ~70 MB a month
  - the gap **before** fees is positive in 40% of Nov 27 rows, mostly 0.1–3 c on long-dated pairs (e.g. French 2027 at ~1 c), which fees remove → the gap after fees and the return per year are required columns
  - checks: fee math identical to `edge.py`; every positive gap after fees falls inside an episode, and the reverse (design §4.3)
  - [x] built (2026-11-29): `analysis/research.py`, `python -m analysis.run research --from D --to D [--check]`; 32 tests (171 total)
  - [x] verified on Nov 16–27 (12 live days):
    - 2.7 million `pair_quotes` rows, 2.3–3.8 MB a day (Nov 16, a part day: 0.6 MB) → ~90 MB a month
    - **memory:** the first version peaked at 4.3 GB (held every day's rows in memory; fixed by writing in 20k-row batches), then ran out of memory under the server's 200 MB DuckDB cap (a window over a whole Polymarket day; replaced by a sort that spills to disk plus a streaming comparison in Python). Now **424 MB footprint / 513 MB max RSS** on the laptop for the 12-day run with the 200 MB cap; all 12 days identical to the first version's output
    - time: ~3 min for 12 days on the laptop (first run, incl. download); the capped run took 5.3 min while sharing the CPU
    - independent fee check: every stored gap and tradable flag recomputed with `edge.walk` for Nov 17 and Nov 24: 0 mismatches in 1.16 million direction-rows
    - against the episodes (`--check`): 13,907 episodes, 322,245 tradable rows; **0 tradable rows outside an episode, 0 episodes starting without a positive gap**
    - first numbers (share of covered time): positive gap after fees 15–34%; tradable 15–31%; tradable **and** beating the T-bill (arbitrage alone) 0–12%, falling from ~8% on Nov 17 to 0–3% on Nov 24–27. Most tradable time is on long-dated long-shot pairs (French 2027 candidates, 2027 Oscars) where fees are near zero: 0.1–6.6% a year, below the T-bill
    - the episodes are the heavy part of a nightly run: ~4–5 min and ~1.6 GB a day on the laptop (single core) → 3.G
  - [x] final review (fresh reviewer, 2026-11-29): no critical findings, 4 important, 8 minor. All 4 important findings concern the **seeded single-day run** (the nightly mode in 3.G), not the Nov 16–27 backfill:
    - fixed: `--check` wrote its unseeded tables to `--out`, replacing a published day → it now builds them in a temporary directory
    - fixed: a seeded run showed yesterday's prices as covered when the recorder died before midnight and restarted after it → the previous day counts as live until midnight
    - fixed: `load_seed` read the whole previous day into memory (seeded single-day runs peaked at 586–716 MB) → it keeps only each pair's last row: **468–507 MB max RSS** now (laptop, 200 MB DuckDB cap), ~20 s a day
    - accepted (Binoy, 2026-11-29): a pair in a coverage hole at midnight loses its still-current venue's state in a seeded run (a longer hole, never false prices); documented in design §3.6, and the research command logs the pairs that start a day in a hole
    - re-verified on real data: the current code equals the reported outputs on all 12 days, and seeded single-day runs for Nov 17–27 equal the multi-day tables (0 differing rows)
    - deferred minors: a seed for `--from` − 1 is applied to the first processed day even if `--from` had no books; `hole_min` drops the part of a hole after midnight (and counts today's open hole to a future midnight); §3.3 should say crash holes (no clean stop) are not in `hole_min`; the crash hole starts at the last top-of-book change, not the last book row (conservative); `check_against_episodes` tests only where a row starts and has no failing-case test; `daily_quality.markets` double-counts a market present in two files of one day; output writes are not atomic (→ 3.G); `_sql_str` placement
- [x] 3.G Nightly publishing on transient machines. **Done 2026-12-02**; results in design §4.12. Design approved 2026-11-29: [docs/RESEARCH_PAGE_DESIGN.md](docs/RESEARCH_PAGE_DESIGN.md) §4. Plans, in order:
  1. [x] [recorder image pin](docs/superpowers/plans/2026-11-29-recorder-image-pin.md): makes `infra/deploy.sh` safe again (Open questions 4). **Done** 2026-11-29: b4f144a, review fixes 9994d43; Binoy's plan-only run showed no recorder change
  2. [x] [daily analyses](docs/superpowers/plans/2026-11-29-daily-analyses.md): fixes 1 and 2, per-day seeding and midnight cuts, per-day result files, real-data checks. **Done** (8 of 8, reviewed): row order kept under the cap (07c1814); time-sorted book files + one-time re-sort (d623c21); results tables in the manifest and data views, state files readable (047b455); day seed from the previous day's end state (f479917); episodes per day, cut at midnight (69e9f49); maker models per day (d730c5e); command line per day by default + per-day files + completeness flags (9c7ff1d). real-data checks (Task 8) and the final review's three fixes (2394c94, 004cd12: capped DuckDB sort, summary counts an opportunity across midnight once, exit code 3 + flagged day when a day starts from empty books)
  3. [x] [transient jobs](docs/superpowers/plans/2026-11-29-transient-jobs.md): lock, status and catch-up, runner, nightly/refresh/rebuild, machine start-up, stack resources, deploy/ops commands, backfill and switch-over (with Binoy). **All 9 tasks done.** Tasks 1–8: S3 lock (88cdfb1); day status files and catch-up (987bab2); memory-gated job runner (234a251); nightly/refresh/rebuild flows with publishing, status files, catch-up and the jobs.main entry point (01c7358); CloudWatch metrics and log upload, job machine requirements (1655bc0); machine start-up script (bc1eae3); stack resources: job machines, schedules (disabled until switch-over), alarms, results Glue tables (44fc2e7); update.sh jobs + deployed commit, ops.sh job logs/run/rebuild/jobs (c2c9918). final review done, its fixes in eaa1097 (memory gate reserves running jobs' memory, reliable reaping, catch-up and rebuild re-fetch, logs kept, temp files on disk, Task 9 reordered). Task 9 (with Binoy), Steps 1–4 of 5 done 2026-11-30: job resources deployed (template staged in S3, afd4022; schedules disabled; recorder untouched); proof run on Nov 16 complete in 6 min (all jobs exit 0, peak 761 MB per job, six results tables published). Switched 02:37 UTC: the recorder machine runs only the recorder (timers removed by 4b58bdb, recorder restarted 02:35 with a one-minute gap), schedules enabled; first scheduled refresh 03:15 UTC OK (c7g.large, 2 min). **Backfill Nov 16–29 done** (05:36 UTC, 78 min on one m8g.2xlarge): all 14 days complete, 84 jobs exit 0, peak 1.1 GB per job; six results tables published for every day and readable in Athena; a laptop rerun of Nov 24 is identical to the published results; episodes Nov 16–27 add up to exactly the 3.F count (13,907) once the 147 midnight `continues` pieces are set aside. Fixed on the way: the lock's machine name (c2f1729). **Step 5, two nights watched:** Nov 30 incomplete (maker-baseline and maker-live l250 failed in a download-cache race between analyses starting together; fixed 5c58b70); Dec 1 complete, `results-missing` back to OK; 14 of 14 refreshes OK; no machine left running; the recorder machine's swap 445 MB → 28 MB. Nov 30 rebuilt complete after `update.sh jobs` (2026-12-02). Cost as run: ~$2 a month (nightly ~6–7 min, refresh ~2 min), not the ~$6 estimated
  - parked minor items from the final review (none affects results or the recorder machine): no `ops.sh` command to show or clear the lock, and release deletes without a version check; `run_rebuild` accepts today (in progress) as TO; `ops.sh logs` sorts by `lastEventTimestamp` (can be missing on a new stream); the status file's `processed` list is unused (a day without raw data still gets results); a failed research job leaves local files the next day's seed may prefer; the scheduler role allows RunInstances on any resource without a SourceAccount condition, and packages install from PyPI without hashes; scheduler retries carry no ClientToken (a retry could start a second machine, which then waits for the lock); `JobsAmiId` is resolved at deploy time, not per run; `results-missing` sits in ALARM from a deploy until the first nightly; `${JobsLogGroup.Arn}:*` gives a doubled `:*` (still matches); stale part files stay in S3 if a latency is removed from `LATENCIES_MS`
- [x] **Polymarket fees changed on 2026-11-21 (found 2026-12-02; Binoy: use each day's published rates). Done 2026-12-02 (3a5dff9, rebuild Nov 21–Dec 1).** The fee check on the daily snapshots: Nov 19–20 all 114 rates match the pairs file; from Nov 21 all 57 Polymarket taker rates differ: 29 pairs 0.05 → 0.01, 3 pairs 0.04 → 0.01, 25 pairs 0.04 → 0.05. The analyses take fees from the pairs file, so every published result from Nov 21 on uses the old rates (at a 50 c price: 1.25 c → 0.25 c per contract on 32 pairs, 1.0 c → 1.25 c on 25; typical gaps are ~1 c). Resolves the 3.E.0 question: the change covers the venue we record. Fix: the analyses take each pair's taker rates from the market snapshot on or before the day (Polymarket `feeSchedule.rate` with exponent 1, 0 when fees are off; Kalshi 0.07 × the series' `fee_multiplier` for the quadratic fee), the pairs file's rate where none is published; the nightly log prints a fee line; the fee check still compares the pairs file. On real data: Nov 16–20 rates unchanged (published = file), Nov 21 on the new ones, all 114 published. Rebuild Nov 21–Dec 1 (Binoy, 04:36–05:39 UTC 2026-12-02): 11/11 days complete, peak 1.15 GB per job; the nightly log's new fee line: 57 of 57 published on each venue, 57 differ from the pairs file. Effect over Nov 21–Dec 1 (before → after):
    - fee cut 0.05 → 0.01 (29 pairs; the 3 pairs at 0.04 → 0.01 show no gap time either way): time with a positive gap after fees 16.8% → 23.0%; tradable and beating the T-bill 3.1% → 5.9%; live maker fills 6,623 → 9,691, profit $2,188 → $3,428; actionable episodes 36 → 40. Episodes 11,731 → 7,806 because gaps that flickered around zero now stay open (episode hours 1,252 → 1,731; median start edge 0.42 c → 0.01 c)
    - fee raised 0.04 → 0.05 (25 pairs): positive gap 27.7% → 27.2%; beating the T-bill 0.9% → 0.7%; maker profit $178 → $77; actionable 22 → 21
  - after compaction, build yesterday's `pair_quotes`, episodes, maker fills (baseline and live), `daily_quality` and `pairs` → `curated/results/<table>/date=D/part-0.parquet`, listed in the manifest
  - Glue tables (partition projection) for the new tables; new columns `books.suspect_levels`, `trades.recv_ms`, `trades.tx_hash`
  - backfill from Nov 16
  - install DuckDB on the server (it was a laptop-only dependency in `requirements-dev.txt`; the job machines install it from `requirements-jobs.txt`, and the recorder machine does not have it)
  - the episodes and maker models start each run with no books; a nightly one-day run must seed from the previous day's end state (as `pair_quotes` does), or quiet markets stay "unknown" until their first change of the day
  - check before running the episodes/maker on the server: `replay._file_rows` streams a file without `ORDER BY`, relying on file order, but `PMA_DUCKDB_MEMORY` also sets `preserve_insertion_order = false`, under which DuckDB may return rows out of order (found 2026-11-28 while building 3.F, which sorts explicitly)
    - **confirmed 2026-11-29:** Nov 24 episodes, uncapped: 141 episodes, $2,093.63; with the 200 MB cap: 145 (6/10 rows differ). On a time-sorted file with the cap: 234 (wrong). With the cap and `preserve_insertion_order = true`: identical to uncapped (0 differing rows). The 3.F `--check` ran with the cap, so rerun it after the fix. Earlier laptop results were uncapped; the server never ran episodes
    - **fixed 2026-11-29** (daily-analyses plan, Task 1): the cap no longer sets `preserve_insertion_order = false`; `tests.test_data.LocalTest.test_memory_cap_keeps_row_order`
    - **checked on real data 2026-11-30** (daily-analyses Task 8): capped = uncapped for Nov 24 (141, 0 differing); re-sorted files give identical episodes (785 MB instead of 1,844 MB) and identical research tables; Nov 25 seeded from Nov 24 has exactly the continuous run's 154 new episodes plus 11 `continues` pieces; the 3.F check rerun: 13,907 episodes, 322,245 tradable rows, 0 outside, 0 starting without a gap
  - **memory depends on Polymarket's hold-back window:** the replay buffers rows for the file's maximum lateness (suspect Polymarket rows held back until their repair): 0.6 min on Nov 25 (job peak ~0.8 GB), 33 min on Nov 24 (~1.9 GB), 136 min on Nov 26, 281 min on Nov 20. With the Polymarket file sorted by time (stable, 13.6 s for Nov 24) the Nov 24 episodes are identical and peak at 0.80 GB (200 MB cap, order preserved)
  - **risk: memory.** Server (2026-11-28): 910 MB total, ~520 MB available, 445 MB of swap in use; the live maker model peaked at 1.5 GB on the laptop for two days; 3.F's seeded one-day run peaks at 468–507 MB on the laptop with the 200 MB DuckDB cap. Measure on the server; if it doesn't fit, bring options to Binoy (decision of 2026-11-17)
  - write each output file under a temporary name and rename it when complete, and publish only after a successful run (3.F review: an interrupted run can leave a partial file)
  - run each day only once it is complete (after midnight UTC), so the next day never seeds from a partial day
- [x] 3.H Query library. **Done 2026-12-03, merged to `main`.** Design approved 2026-12-02; plan [docs/superpowers/plans/2026-12-02-query-library.md](docs/superpowers/plans/2026-12-02-query-library.md) approved, subagent-driven, 10 of 10 tasks done, checked on real data (12 of 12 queries identical in DuckDB and Athena; results and the rulings made in execution in design §5.10); whole-branch review done and its fixes in (2026-12-03): [docs/RESEARCH_PAGE_DESIGN.md](docs/RESEARCH_PAGE_DESIGN.md) §5 (Q6 definition A chosen by Binoy; builder check done)
  - the 10 research questions as SQL, each with: question, why it matters, what one row is, columns, filters (parameters), caveats, engines
  - one version per engine where the SQL differs (e.g. DuckDB-only `ASOF JOIN`/`QUALIFY`, time conversion, percentiles); an automatic check that both engines return the same result on the same days
  - numbers rounded in the SQL so both engines display the same values
  - 3.H follow-ups from the final review (2026-12-03), all closed or moved: Q4-vs-Q3 guard test added (1142799; Q4 leaves out opportunities that start as a midnight `continues` piece, as designed); Q6 around a left-out incomplete day → design §5.7 known limit; the 3.I and 3.J items moved to those stages below
- [x] 3.I Research page: guided mode and SQL mode. **Design for 3.I–3.K approved 2026-12-03 ([design §6](docs/RESEARCH_PAGE_DESIGN.md)); plan [docs/superpowers/plans/2026-12-03-research-page.md](docs/superpowers/plans/2026-12-03-research-page.md) approved 2026-12-03; done 2026-12-04: all 18 tasks, deployed and checked live, final review fixed (results design §6.10, rulings §6.11)** (18 tasks: Task 1, then three parallel lanes — page, server, guidance — then deploy and live checks, then the 3.J and 3.K screens in parallel)
  - built so far (subagent-driven, each task reviewed; lane P = the page, on branch `lane-p` until Task 15 merges it):
    - [x] Task 1, header keys `short`/`group`/`tests` and the site bundle (`infra/site_bundle.py`, ed9abf7)
    - [x] Task 2, the query library in JavaScript (`infra/site/js/library.js`): same `fill()` result as Python on every case in `fill_cases.json` (acb8317)
    - [x] Task 3, DuckDB-WASM parity: both candidates gave the laptop's results on all 12 queries; chosen **1.33.1-dev57.0** (DuckDB 1.5.4) (a9696ce)
    - [x] Task 4, page frame, data views (the laptop's split: small tables all days, large tables the chosen days, only the tables a query names) and both engines (Athena by POST) (0373416)
    - [x] Task 5, results table: sort, filter, CSV (protected against spreadsheet formulas) and Excel (2e109a9)
    - [x] Task 6, guided mode: question list with hover card, pinned details panel and "All questions" page; filters beside the live SQL; links always carry the dates so they reproduce a result; a result made with other filters is dimmed with a note (407d120)
    - [x] Task 7, SQL mode: CodeMirror editor (a pinned bundle in `infra/site/vendor/`, because the CDN copies load two copies of one package), data range, engine control, "Open in SQL mode" carries the question's dates (1a4eb82)
    - [x] Task 8, headless-browser page check (`research/page_check.py`, local and live): per query rows, result hash, time, download (bytes actually fetched) and DuckDB's memory; the page's numbers equal the laptop's on Q1, Q3, Q9, Q10 (0523648)
    - [x] Task 15, merge the lanes (361fbab), deploy (Binoy, 2026-12-04, after a deploy.sh fix: the template is sent as written, ed42482), publish, live checks (all 12 queries equal the laptop's; Q3, Q6 on Athena equal the browser), measured engine rule: browser up to 50 MB, Q6 and Q8 on Athena (79b40c3; design §6.10)
  - carried from 3.H: the browser must build a `coverage` view for Q9 (done, Task 4); numbers below 1e-4 print differently in Python and JS in "Show SQL" (`min_gap_c`, `min_profit` allow 0.00005; both engines parse either form); a committed generator for the fill cases when the JS port adds cases; check whether any published fee rate has a 4th decimal (Q10 shows 3); check DuckDB-WASM's double-to-decimal cast and default NULL order (the parity check passed on all 12 queries, Task 3); the JS `fill()` must match `fill_cases.json` (done, Task 2); the rulings marked → in design §5.10
  - guided: pick a question, set filters, run; results table with sort, filter and CSV/Excel download; the SQL shown beside the filters and updated as they change; "Open in SQL mode"
  - **engine rule (Binoy, 2026-11-28):** both engines wherever possible, the browser by default; switch to Athena when the query and its data would likely exhaust browser memory or crash the tab. The page estimates the download from the manifest's file sizes; the threshold is set by measuring the real page; the user can override
  - no AWS credentials in the browser (password only, as today)
- [x] 3.J SQL-mode guidance (rule-based): table and column panel with plain-language descriptions (click to insert); autocomplete; "start from a question" templates; building blocks with blanks (date filter, read-close pairs only, pair names, per-minute buckets, share of time); checks before running (no date filter on a large table, size estimate, engine suggestion, DuckDB-only SQL sent to Athena). Same plan as 3.I (lane G):
  - [x] Task 13, table and column descriptions as data: `research/site_data/tables.json`, 9 tables and 187 columns, each with what an empty value means; a test ties it to the Glue tables (82856ff)
  - [x] Task 14, the library's lint rules as data (`research/site_data/lint_rules.json`, shared by Python and the page) and the page's checks (`infra/site/js/checks.js`, levels ok / hint / warn; checks never block Run) (5344182)
  - [x] Task 16, the guidance screens in SQL mode: tables panel with descriptions and size per day, search, "Start from a question", five building blocks, autocomplete with descriptions, checks under the editor (hints quiet, warnings visible, never blocking Run) (9841025; merged 6887b0d); live: the five kinds of warning fire on hand-written SQL (design §6.10)
  - carried from 3.H: a lint rule for a denominator without `nullif` (in `lint_rules.json`, Task 14); the library's lint (`research/library.py`) is the rule set to reuse
- [x] 3.K **Plain-English assistant: required** (Binoy, 2026-11-28). Same plan as 3.I (lane S):
  - the user types a research question in English and gets SQL for the chosen engine plus an explanation; they review, edit or run it; available from both modes
  - a server-side Claude call through the existing `/api` function, never from the browser; grounded on the table descriptions and the query library (3.H)
  - [x] Task 9, the API function in a file: Athena queries by POST, `ask` and `answer`, the $50 monthly cap (questions in flight held at their maximum cost) and the rate limit (5 a minute, 2 at a time) in a DynamoDB table (46a729e)
  - [x] Task 10, the worker: builds the prompt (tables, library, rules, the engine's dialect) with prompt caching, calls Claude on Bedrock, keeps every question and answer under `assistant/` in the data bucket, settles the cost exactly once (f795f7a)
  - [x] Task 11, stack, deploy and ops: the worker function, the spend table, two tagged Bedrock application profiles, budget $70, `/assistant/` never served to the page, `update.sh site`, `ops.sh assistant` (7014241); deployed 2026-12-04 (Task 15)
  - [x] Task 12, model comparison on 20 questions (56505f8; results in design §6.4): both models compiled 20/20; graded blind, Opus 5.5 20/20 right, Sonnet 5.5 19/20; Opus $0.075 a question (22 s typical), Sonnet $0.034 (13 s). **Binoy chose Opus 5.5.** Found on the way: these models no longer accept forced tool use, so the worker offers the answer tool with tool choice auto, and thinking (always on) needs a 12,000-token output limit; the most one question is held against the cap is $0.54 (ruling R25)
  - [x] Task 17, the assistant screens (the ask box above the editor, progress and Cancel, the answer card with the compile check, "Put in the editor", the spend line; "Ask in plain English" from guided mode; a busy Athena during the self-check shows "could not check it" and spends no retry; 1714e42, b9f7ab2; merged 97e09ff)
  - [x] Task 18, live checks and close: guidance and assistant checked live (19/20 compiled first try, Q20 timed out at the 140 s Bedrock read; **Binoy, 2026-12-04:** allow up to 5 minutes, 37a5394, 499d5c2, deployed; Q20 then answered); the $50 cap refuses with the cap message; 6 asks in a minute: 2 accepted, 3 refused in flight, 1 refused for the minute (design §6.10); rulings in design §6.11; final review (Opus): one critical race and the other findings fixed and checked live (§6.11 R34, R36, R37; c918842..e281dcd)
  - [x] follow-up (2026-12-05 or later): confirm in Cost Explorer that Bedrock's cost carries the `Project` tag; if not, bring the fallback (a separate Bedrock budget) to Binoy (done 2026-12-05: Cost Explorer filtered on `Project` shows "Claude Opus 5.5 (Amazon Bedrock Edition)" $2.34 on Dec 4, the day of the live checks, next to EC2, VPC, S3 and Athena; no fallback needed)
  - [ ] follow-up (parked in the final review, design §6.11 P1–P3): `common.charge` against a transaction in flight (retry on `TransactionConflictException`); the date warning's false positives on exclusive bounds and `<>`/`NOT IN`/`NOT BETWEEN`; cancel DuckDB's result at the row cap
  - [ ] follow-up: a Content-Security-Policy for the page (scripts only from the page and the two pinned CDNs, DuckDB-WASM's blob worker); defense in depth suggested by the final review, left out of 3.K because it can break DuckDB-WASM, CodeMirror or SheetJS loading and needs its own check (ruling R35)
  - measured cost: about $0.075 a question on Opus once the prompt is cached ($0.28 for the first question in five minutes, which writes the cache); 180–650 questions a month fit under the $50 cap
  - **decided (Binoy, 2026-12-03):** Claude through **AWS Bedrock** in our account (no API key; Opus 5.5, Sonnet 5.5 and Haiku 5.5 are available in us-east-2; the models must be enabled in the Bedrock console once); a **$50 monthly cap** (at the cap it stops answering until the next month; the other modes keep working); it **checks that its SQL compiles** in the browser's DuckDB (a plan, no data read) and fixes once on an error; questions and answers are **kept indefinitely** in the private data bucket to improve the library
- [x] 3.L Researcher guide `docs/RESEARCH_GUIDE.md`: the data, the hypothesis, the research questions and how to use the page (incl. the assistant); not the AWS details. **Done 2026-12-05** (results and rulings in [design §7.12–§7.13](docs/RESEARCH_PAGE_DESIGN.md)). Design approved 2026-12-04 ([design §7](docs/RESEARCH_PAGE_DESIGN.md)); plan [docs/superpowers/plans/2026-12-04-researcher-guide.md](docs/superpowers/plans/2026-12-04-researcher-guide.md). The guide (699 lines) and its test, checked against the data and walked on the live page; links from the README and the page header; Binoy's first read (step 10's Tests column and the narrative's numbers from the docs stay; he may ask more as he reads in detail); final review (Opus): 4 Important and 8 Minor fixed (8cf7ed7), re-reviewed clean. Merged to `main` 2026-12-05 (6b61a4e, pushed by Binoy); page published with `infra/update.sh site`; the header link checked live in both modes: it opens the guide on GitHub's `main`
  - [ ] follow-up: guide wording minors for Binoy's next round (design §7.13 R7): only Q7a shows the `uncertain` mark (L567 says "in their tables"); the glossary's "by default" for Q6 (L659)
  - [x] follow-up (with 3.M, design §7.13 R8): harden the page-word test (first-word match only for composed strings, so renames of "Run", "Ask", "Undo" fail it; the renames test less tied to exact source text; a tighter email allowance) **Done in 3.M** (whole-literal match except the composed "Caveats"; renames through `rename_literal` in every page file; email allowance is exactly README's two placeholders).
  - [x] follow-up (next query-library change): `q09_data_quality.sql`'s header says every other question leaves out incomplete days "unless asked"; Q10 has no such filter **Done in 3.M** (Q9's header now says the other questions leave such days out unless "Include incomplete days" is yes, and Q10 has no such filter).
  - [x] follow-up (with 3.M): `#frame`'s minimum height in `infra/site/index.html` assumes a one-line header (one row of extra scroll when the header wraps on phones) **Done in 3.M** (body is a column flex box and `#frame` fills the rest; the header also stays one line on a desktop).
- [x] 3.M Pair explorer (both venues' prices and the gap over time, with episodes and fills marked) and a daily report, as a view on the page that reuses the library questions (was 3.H). **Design approved 2026-12-06** ([RESEARCH_PAGE_DESIGN.md §8](docs/RESEARCH_PAGE_DESIGN.md), mockup in `docs/mockups/`); plan `docs/superpowers/plans/2026-12-06-pair-explorer-and-report.md` **Done 2026-12-06** (results and rulings: design §8.11, §8.12): two new tabs, Pair explorer and Daily report, live on the page; Q3 gained `end_utc`; every number checked against the laptop library on real data (Q3 on Athena, all 12 questions in DuckDB-WASM, the explorer's reads, the report's tiles and its whole 14-day strip); a typical pair-day draws in 1.1 s, a zoom in 0.5 s, the report in about 7 s (18 s the first time in a fresh browser).
  - [ ] follow-up (3.M, design §8.12 R19): three one-line race fixes in `infra/site/js/explorer.js` — a zoom window a day change cleared comes back when a pending Draw lands (take `model.view` only when the drawn days are the controls' days); a zoom within 250 ms of a Draw landing draws a window's detail into the new chart (`clearTimeout` of the zoom timer in `render()`); a Draw that ends in a message keeps an out-of-range `view` in the address (`state.view = values.view` in `draw()`)
  - [ ] follow-up (3.M): the report's first open in a fresh browser takes about 18 s against the design's ~10 s (DuckDB-WASM start and the first data downloads); later opens about 7 s. Revisit if it bothers researchers
- [x] 3.N Move the old `analysis/analyze_stream.py` and `analyze_maker.py` to `deprecated/`; update the docs (was 3.I). **Done 2026-12-05:** moved with `git mv` (history follows), each with the "DEPRECATED - do not use" header naming its replacement and how to run it from there (`PYTHONPATH=analysis`); the two reproduction tests (`tests/test_episodes.py`, `tests/test_maker_baseline.py`) still run his originals as the reference, now from `deprecated/`, and pass; `deprecated/README.md`, README, the layout table and the ported modules' docstrings updated
- Earlier notes folded into the design: per-level suspect flag; `pairs` table; research queries (DuckDB has `ASOF JOIN`, Athena doesn't)

## Stage 4 — Pair discovery & maintenance (expanded 2026-11-16 at Binoy's request)
Goal: a **separate agent** that periodically compares Kalshi and Polymarket and uses agentic exploration to find newly active cross-venue pairs and detect pairs that should be dropped, so the watched list stays current. The recorder already reloads the pairs list, so it follows the agent's updates.
- [ ] 4.0 Design questions to ask Binoy before building:
  - Autonomy: may the agent add pairs on its own, or only propose them for human approval? (Vihaan's rule-equivalence check is what makes a pair a real hedge.) Can it drop pairs automatically?
  - Where and how often it runs: locally, or on AWS on a schedule (e.g., EventBridge → Lambda/ECS task, or a timer on the existing EC2)?
  - Model and cost: which Claude model; monthly budget for API calls; where the Anthropic API key is stored (SSM)
  - Output: PR or commit to `pairs.json`, an S3 `ref/pairs/` version, an email summary, or a combination
  - Scope: categories (sports excluded for now), minimum liquidity or volume
- [ ] 4.1 Deterministic candidate generation (`match.py`): pull open markets on both venues (excluding sports, intraday crypto, weather) and fuzzy-match titles and dates
- [ ] 4.2 Agent step: compare both venues' rules text for candidates and judge equivalence, with reasoning and a confidence level
- [ ] 4.3 Drop detection: closed or settled markets, pairs whose rules changed, pairs that went illiquid
- [ ] 4.4 Publish a new `pairs.json` version (`valid_from`/`valid_to`) through the approval flow chosen in 4.0

## Stage 5 — Infrastructure (CloudFormation)
**Account findings (read-only inspection, 2026-11-16).** The AWS account is shared with company workloads: ~30 stacks (`Nemsis*`, `rule-engine-*`, `rymetrics-*`, …), 5 Athena workgroups and an existing budget. The active cost-allocation tag is `Project` (capital P). IAM Identity Center exists. The GitHub repo `dvihaan/PredictionMarketArb` is **public**, so nothing secret may be committed: alert emails, the CloudFront password and the account ID go in as deploy-time parameters or SSM values.

**Venue server locations** (third-party latency monitor; neither venue publishes them): Polymarket → AWS eu-west-2 (London), Kalshi → AWS us-east-2 (Ohio). The recorder stores each venue's server timestamps, so cross-venue alignment doesn't depend on where it runs.

- [x] 5.0 Binoy copied the Kalshi SSM parameters to **us-east-2** (2026-11-16) and deleted the us-east-1 originals. Verified: both are SecureString/Standard, tagged `Project`/`environment`/`owner`, the private key is a complete PEM, and a signed read-only Kalshi request using the us-east-2 key returned HTTP 200.
- [x] 5.1 `infra/stack.yaml` (CloudFormation, us-east-2): written; `cfn-lint` clean; accepted by `aws cloudformation validate-template`
  - **Network:** a dedicated VPC `10.42.0.0/24` with one public subnet, an internet gateway and a free S3 gateway endpoint; no NAT gateway
  - **Storage:** S3 bucket `prediction-market-arb-<account>-<region>` (private, Block Public Access, TLS-only, SSE-S3, `DeletionPolicy: Retain`, Standard forever); `athena-results/` expires after 7 days
  - **Compute:** EC2 t4g.nano from a launch template (AL2023 arm64 via SSM AMI parameter), 8 GB encrypted gp3, IMDSv2, security group with no inbound rules, SSM Session Manager
  - **IAM:** instance role scoped to the bucket's `raw/`, `curated/` and `ref/`, the Kalshi SSM parameters, and `PutMetricData` in one namespace
  - **Deployment:** UserData writes `/etc/pma.env`, clones the repo (branch parameter) and runs `infra/server/pma-update`, which runs `infra/server/setup.sh`:
    - installs Python 3.12 and git; adds 1 GB swap
    - creates the `pma` user (owns only `/opt/pma/data`) and the venv with pinned requirements
    - seeds `ref/pairs/current.json` from `watchlist.json` (first time only)
    - installs systemd units `pma-recorder.service` and `pma-compact.service`, plus `pma-compact.timer` at 00:30 UTC
  - **Logs:** **changed from the plan.** No CloudWatch Logs agent: it would use ~50–80 MB of the nano's 0.5 GB. Logs stay in `journalctl`, reachable through Session Manager. Alarms come from the recorder's own metrics. (Claude default; Binoy can ask for the agent.)
  - Bug caught in review: git as root refuses a checkout owned by another user ("dubious ownership"). Root now owns the code and venv; `pma` owns only its data.
- [x] 5.2 Monitoring:
  - `recorder/metrics.py` sends Heartbeat, KalshiMessages, PolyMessages, PolyMismatches and UploadFailures every minute; the nightly job sends NightlyOK
  - Alarms → SNS (1–2 emails from deploy-time parameters): recorder-down (no heartbeat for 10 min), kalshi-feed-silent and poly-feed-silent (15 min), upload-failures, nightly-job-missing (**expect one false alarm on day 1**), instance-recovery (with EC2 recover action), athena-daily-scan
- [x] 5.3 Glue database `prediction_market_arb` with tables `books`, `trades` and `coverage` (Parquet, partition projection on venue/date from 2026-11-01). Athena workgroup `prediction-market-arb`: 10 GiB per-query cutoff, engine v3, results to `athena-results/`, CloudWatch metrics on.
- [x] 5.4 Data access without AWS credentials: CloudFront (PriceClass_100, caching off because files are overwritten nightly) in front of the private bucket. A CloudFront Function checks the password, and only its SHA-256 is embedded. It accepts:
  - a `pma_auth` cookie set by `login.html`
  - `Authorization: Bearer <password>` (tools)
  - `Basic <any-user>:<password>` (browsers, curl)

  Unauthenticated HTML redirects to the login page; anything else gets a 401. The password is created by `infra/deploy.sh` in SSM `/prediction-market-arb/web/password`.
- [x] 5.5 Query front ends:
  - `infra/site/index.html`: one SQL page with two engines. **In this browser** runs DuckDB-WASM 1.29.0 over the files for the chosen dates, via `curated/manifest.json`. **On AWS** runs Athena through `/api/*`. Shows results and offers a CSV download.
  - Query Lambda (inline in the template): GET `/api/query|status|results|cancel`. Only one SELECT/WITH/SHOW/DESCRIBE/EXPLAIN statement is allowed, with at most 2 queries running. Reachable only through CloudFront (function URL with AWS_IAM + OAC). Read-only Glue/S3 permissions; writes only to `athena-results/`.
  - `tools/query.py`: the same views for DuckDB/pandas on a laptop (`PMA_URL` + `PMA_PASSWORD`). Tested locally and over HTTP: legacy and new data together, venue/date read from the file paths, date filter applied.
  - `tests/test_infra.py`: the password function runs in Node (9 cases, incl. a password containing a colon); the query Lambda runs with a fake Athena client (read-only checks, concurrency cap, status/results)
- [x] 5.6 AWS Budget **$20/month**, filter `TagKeyValue: user:Project$prediction-market-arb`, alerts at 80% actual and 100% forecast via SNS. `AWS::Budgets::Budget` deploys from us-east-2 (confirmed by the first deploy, 6.3). The amount was raised to $70 on 2026-12-03 (decisions log).
- [x] 5.7 Tags: stack tags from `deploy.sh` (`Project`, `environment`, `owner`) propagate to supported resources; explicit tags on the instance, volume, ENI (via the launch template) and the distribution
- [x] 5.8 `cfn-lint` clean; `requirements-dev.txt` holds local-only tools (duckdb, cfn-lint, PyYAML)
- Total tests: 68 passing
- [x] 5.9 Binoy approved the push (2026-11-16): `arch-redesign` pushed to GitHub at `138a500` after a scan for secrets and personal data (clean). Binoy runs `infra/deploy.sh` himself.

## Stage 6 — Deploy & verify
- [x] 6.1 `infra/deploy.sh` (password → `cloudformation deploy` → upload pages) and `infra/update.sh` (SSM → `pma-update`). The planned `infra/teardown.sh` is not written yet.
- [x] 6.2 Local smoke tests done in Stage 1: live runs on the Mac; Kalshi rebuilt books matched REST; Polymarket mismatches caught and repaired
- [x] 6.3 First deploy (done; Binoy ran `deploy.sh`, 2026-11-16 19:11 UTC): stack `prediction-market-arb` **CREATE_COMPLETE** in us-east-2 with no failures. The budget deployed fine from us-east-2.
  - Outputs: web address (CloudFront; printed by `deploy.sh`, kept out of the public repo), bucket `prediction-market-arb-<account>-us-east-2`, first instance `i-0f34f7009abfee82f` (replaced), workgroup `prediction-market-arb`, database `prediction_market_arb`
  - **Bug: server self-install failed.** On the t4g.nano (412 MB usable), `dnf install git` in UserData was OOM-killed ("Killed"). Swap was only created later, in setup.sh, so the boot script stopped before the clone and nothing was installed.
    - Fix: UserData creates 1 GB of swap before any `dnf`; setup.sh's swap step skips if it exists
    - Changing UserData creates a new launch template version, so the next deploy **replaces the instance** (the failed one holds no data)
  - [x] Fix pushed (`8bf70ca`); Binoy re-ran `deploy.sh` → UPDATE_COMPLETE; instance replaced by `i-0a830747039912ad2`
    - First-boot setup finished 19:39 UTC, after **~18 min** (mostly pip installs on the nano; only on first boot or a full reinstall)
    - Swap now active before `dnf`, so no OOM
  - [x] **Recorder live on AWS since 2026-11-16 19:39 UTC.** Checked after 36 min:
    - Kalshi accepts the key from AWS (connected, 56/56 books, 0 resyncs)
    - Polymarket 56/56 books, 21 mismatches corrected (≈ one per two 30 s checks, as on the Mac)
    - Alaska governor market closed and dropped on both venues
    - 5,060 trades backfilled
    - Raw files land in S3 every 5 min (~850 KB per Polymarket file)
    - Memory: recorder RSS ~115 MB, 165 MB available, swap 24 MB used
  - [x] Alarms all OK except `nightly-job-missing` (the expected day-1 false alarm until the first 00:31 UTC run). Metrics flowing: e.g. 927 Kalshi and 8,521 Polymarket messages per 5 min, 0 upload failures.
    - SNS: one subscription confirmed, one **PendingConfirmation** (both confirmed, checked 2026-12-04)
  - [x] Web checked with curl:
    - `/` redirects to login; `/login.html` is public
    - no password or wrong password → 401; right password via Bearer or Basic (any user) → 200
    - `/api` without password → 401; DROP rejected
    - `SHOW TABLES` via `/api` → books/coverage/trades; result CSV downloadable through CloudFront
  - [x] Legacy SQLite loaded into S3 with `tools/migrate_sqlite.py` (reconciled 1:1 as before)
  - [x] One-off partial processing of 2026-11-16 on the instance: 12 s, peak RSS ~256 MB, 7,033 Kalshi + 62,733 Polymarket book rows, manifest written. NightlyOK was not sent; tonight's run overwrites this with the full day.
  - [x] Athena via `/api`: books by venue/date/source over legacy + live data, scanning 3.3 KB. Unquoted `date` works.
  - [x] `tools/query.py` against the real address over HTTPS (no AWS credentials): live rows seconds old
  - [x] **Browser query page (DuckDB-WASM):** Binoy ran it (2026-11-16; done: the fixes below were uploaded and verified, and the page was later replaced by the research page, 3.I). Row counts matched Athena, but two display bugs showed up:
    - DATE shown as epoch ms
    - HUGEINT `sum()` shown as `"""\""0\"""""` in the CSV
    - Also, the default 7-day range hid Nov 9
    - Fixed in `db2b60d`: per-column Arrow-type formatting (date, timestamp, decimal, BigInt, lists) and an all-dates default, with a Node regression test
    - Binoy uploaded the new `index.html`. Live copy verified byte-identical through CloudFront; the same query via DuckDB over the live address returns the Athena result exactly.
    - [x] Binoy uploaded the quote fix (`f54d2f8`) too
  - [x] First nightly run (2026-11-17 00:31 UTC) succeeded:
    - processed all of Nov 16 (19:39–24:00): Kalshi 52,521 and Polymarket 447,426 book rows, 206 coverage events, ~5.9k trades
    - 88 s wall, 66 CPU-s
    - wrote the end-of-day checkpoint `date=2026-11-16.json`, the Nov 17 reference snapshot (57 + 57 markets, 0 errors) and the manifest
    - NightlyOK cleared the alarm
    - memory: 0 OOM kills since boot, swap 36 MB used of 1.4 GB, 178 MB available
  - [x] 03:15 UTC refresh (Nov 17) checked: the first day built on a saved checkpoint. Kalshi 49,291 rows, **all deltas** (no new snapshots, as expected) built on the Nov 16 checkpoint; first rows at 00:00:00.03 UTC.
    - Polymarket 316,864 rows; 63 s wall / 46 CPU-s
    - Repairs ~77/hour (270 in 3.5 h, 49 tokens), up from ~31/hour on the first evening → track this rate
  - [x] Check the first **full-day** nightly run (2026-11-18 00:31 UTC, ~5–6× Nov 16's 4.3 h): duration, swap, OOM. If memory gets tight, have `ParquetOut` write to a temp file instead of an in-memory buffer. (superseded by 3.G: the nightly processing left the recorder machine on 2026-11-30, so its memory no longer matters there; the nightlies of Nov 19–28 took ~7 min each, 3.E.1, and the job machine's run is measured in design §4.12)
- [x] 6.6 **3-hourly refresh of today's tables** (Binoy, 2026-11-16; done; since 2026-11-30 it runs on a transient c7g.large job machine at the same times, 3.G, and the `pma-refresh.timer` described below was removed from the recorder machine, `4b58bdb`). Until now, clean tables were rebuilt only nightly, so they lagged up to ~24.5 h.
  - `recorder.compact --today` rebuilds today's books, trades and coverage plus the manifest
  - Processing today never saves end-of-day books; only a past day does, enforced in `process_day` with a regression test. A mid-day snapshot saved as "end of day" would corrupt the next day if a nightly run failed.
  - `pma-refresh.timer` runs at 03,06,09,12,15,18,21:15 UTC (00:xx is left to the nightly job at 00:31) and sends no NightlyOK. Both jobs take `flock /opt/pma/data/compact.lock`, so they never overlap.
  - Cost: each refresh reprocesses today from midnight, ~5–7 min for a full day (estimate), within the nano's CPU allowance at this frequency
  - [x] Pushed (`001cd9e`, auto-synced); Binoy ran `infra/update.sh`. Server on `001cd9e`; recorder restarted 22:01:18 UTC (few-second gap). Timers: nightly 00:30 UTC, refresh 03:15 UTC; `systemd-analyze` confirms the calendar expression.
  - [x] Binoy deleted the mid-day checkpoint `curated/_state/books/date=2026-11-16.json` left by the earlier one-off run (verified: checkpoint folder empty; today's tables intact). Tonight's nightly run writes the correct one.
  - [x] Ran `pma-refresh` once by hand (22:05 UTC): success.
    - 2026-11-16 so far: Kalshi 31,929 and Polymarket 285,853 book rows; 53 s wall and 39 CPU-s for ~2.4 h of data
    - "day in progress: end-of-day books not saved", as designed
    - Extrapolation: ~6–7 min for a full day; ~30 CPU-min/day for 7 refreshes plus the nightly run, against ~144 CPU-min/day of t4g.nano baseline
    - Memory peak isn't reported by systemd for this unit; check during the nightly run
- [x] 6.4 Alarm test by stopping the recorder (Binoy chose the real outage test, 2026-11-16)
  - Recorder stopped 22:11:39 UTC (clean SIGINT: files closed and uploaded) and restarted early at 22:30:03 → **order-book gap 18 min 24 s**, recorded in coverage. Trades backfill from the watermarks.
  - Heartbeats stopped exactly at 22:11 UTC, as intended
  - **Finding: `recorder-down` did NOT fire within 18 min**; no email
    - Cause (documented by AWS): while ≥ EvaluationPeriods real datapoints remain in the alarm's look-back "evaluation range", CloudWatch evaluates those and *ignores* TreatMissingData=breaching. The size of that range isn't published, so heartbeat detection is late by an unknown amount.
    - `nightly-job-missing` has the same flaw once it has had a datapoint
  - [x] Experiment (Binoy OK'd, 2026-11-16): three temporary alarms (no actions) on a dummy metric in `PredictionMarketArb/AlarmTest`; 12 min of heartbeats, then stop at 22:46:08 UTC. Fired after:
    - **A, `FILL(m1,0)` with 1-min periods, 10 of 10: 10.1 min**
    - B, 1-min periods only: 15.6 min
    - C, current 5-min × 2: 20.6 min (consistent with no alarm by the 18.4-min restart)
    - Test alarms deleted (0 remain)
    - A first attempt failed: zsh didn't word-split a `$TAGS` variable; the experiment was redone in Python
  - [x] Fix in `infra/stack.yaml`:
    - `recorder-down` uses design A
    - `nightly-job-missing` uses FILL over **hourly** buckets, 26 of 26: it fires only if no success in the last 26 h (calendar-day buckets would fire nightly between midnight and the 00:30 run)
    - Regression tests in `tests/test_infra.py` (AlarmDesignTest)
  - [x] Binoy ran `deploy.sh` → UPDATE_COMPLETE 02:49 UTC (2026-11-17). Both alarms verified in AWS: metric math `FILL(m1, 0)`, 60 s × 10 and 3600 s × 26.
  - [x] `infra/ops.sh test-alarm`: recorder-down went ALARM at 02:52:07 and OK at 02:52:49 UTC. **Binoy confirmed the email arrived.** Detection timing is covered by the dummy-metric experiment (identical design); a second real outage is optional, at a quiet time.
  - [ ] Re-verify after the fix (method to be agreed; the dummy-metric test may be enough)
- [x] 6.8 **Recorder bug: raw-file overwrite on restarts within a 5-minute window** (found in 3.C, 2026-11-17)
  - Names were `<host>-<window>.jsonl.gz`; a restart in the same window reused the name, and its upload overwrote the previous run's S3 file (no versioning)
  - Lost ~80 s around the 2026-11-16 22:01 restart and ~60 s around the 2026-11-17 04:05 restart, across all streams
  - Fix `408f712`: names include the run's start ms (`<host>-<window>-<run>.jsonl.gz`); compaction orders by (window, run); regression tests
  - [x] Deployed 2026-11-17: Binoy pushed and ran `infra/update.sh` (server on `286be0e`)
    - **Verified in production:** the 15:55 UTC window holds separate files for the old-code run (stopped 15:57:24) and the new-code run (stopped 15:58:34); a third run started 15:58:50 with its own name → no overwrite across two restarts in one window
- [x] 6.7 `infra/ops.sh` operations helper (Binoy asked how to check and toggle state from the CLI):
  - commands: `status`, `logs [recorder|nightly|refresh] [n]`, `stop|start|restart`, `refresh`, `alarms`, `test-alarm [name]` (set-alarm-state, no outage), `shell` (Session Manager)
  - Read-only commands checked from both bash and zsh. SSM parameters are JSON-encoded via python3, to avoid shell word-splitting differences (the cause of a failed first attempt at the alarm experiment).
- [x] 6.5 Activate cost-allocation tags in Billing (manual); check Cost Explorer after 24 h. `Project` is Active (checked 2026-12-04), so the activation is done; `environment` and `owner` are optional. (done 2026-12-05: Cost Explorer filtered on `Project` shows the project's EC2, VPC, S3, Athena and Bedrock costs by day; tagged costs without the assistant were $0.42–0.44 on Dec 1, 3 and 4 and $0.86 on Dec 2; untagged items such as CloudWatch don't appear)

## Stage 7 — Docs
- [x] 7.1 Rewrite README: architecture, Kalshi key setup, deploy, querying (Athena + DuckDB), the research page (Guided and SQL modes, the assistant), publishing pages with `infra/update.sh site`, reading the assistant's records with `infra/ops.sh assistant`, cost, teardown (done 2026-12-04, 7f6fb92)
- [x] 7.2 Handoff notes for Vihaan (what changed and why): [docs/HANDOFF_NOTES.md](docs/HANDOFF_NOTES.md), outline approved by Binoy 2026-12-05 (no repeat of the guide or README; findings undated); written (96f1ea1), fact-checked against the sources and the code, fixed (05ce3e4), re-checked clean; Binoy's review (alarms stated plainly, the key goes to Binoy, no Windows steps; 671a7da, f5faf2a). **Done 2026-12-05**, merged to `main`
- [x] 7.3 `docs/KALSHI_API_KEY.md`: key-pair generation (macOS/Linux + Windows), read-only key creation, SSM storage, rotation. `*.pem` added to `.gitignore`.
  - [x] Fill in the recorder's key flags (`--kalshi-key-file`, `--kalshi-key-id`; SSM by default), 2026-12-04
  - [x] ~~Confirm the Windows steps on a Windows machine~~ dropped (Binoy, 2026-12-05: only he runs terminal commands; anyone on Windows sorts out problems with their own assistant)

---

## Decisions log
| Date | Decision | Approved by |
|---|---|---|
| 2026-11-15 | Polymarket venue: international CLOB (research only) | Binoy |
| 2026-11-15 | Capture via WebSocket on both venues; Kalshi key from Binoy's account for now, to be replaced with Vihaan's | Binoy |
| 2026-11-15 | Scope: curated pairs only, plus a local matching helper; no sports | Binoy |
| 2026-11-15 | Compute: EC2 t4g.nano on-demand, us-east-1 | Binoy |
| 2026-11-15 | IaC: CloudFormation; tags `project=prediction-market-arb`, `environment=dev`, `owner=binoy` | Binoy |
| 2026-11-15 | Storage: S3 Standard, kept forever | Binoy |
| 2026-11-15 | Analysis: Athena + Glue; port Vihaan's analyzers | Binoy |
| 2026-11-15 | Replace the AgentMail digest with CloudWatch alarms → SNS email | Binoy |
| 2026-11-15 | Kalshi key: Binoy's own RSA key pair, created read-only on the website (private key never leaves his machine) | Binoy |
| 2026-11-16 | Recorder runs as one Python process with independent per-venue connection tasks that reconnect on their own | Binoy |
| 2026-11-16 | Polymarket gap check: compare against REST books every **120 s** (configurable); on mismatch, log it and re-subscribe for a fresh snapshot | Binoy |
| 2026-11-16 | Server runtime: Python 3.12 from the Amazon Linux 2023 repo; develop and test locally on 3.12 | Binoy |
| 2026-11-16 | ~~Polymarket: subscribe to both YES and NO tokens~~ **Revised the same day:** YES token only. The NO book is an exact mirror (full depth matched on 3 pairs, mirror held after 91 live changes, shared exchange). NO-token trades still come from the REST trade history; the 120 s REST check catches any divergence. | Binoy |
| 2026-11-16 | The number of watched pairs comes from the pairs file and isn't hard-coded; it changes on reload | Binoy |
| 2026-11-16 | Polymarket REST check interval lowered from 120 s to **30 s** after live runs showed feed divergences | Binoy |
| 2026-11-16 | Old files are kept with a do-not-use header rather than deleted; first renamed with a `_deprecated` suffix, then (same day) moved into a `deprecated/` folder under their original names | Binoy |
| 2026-11-16 | Repository organized by role: `recorder/`, `analysis/`, `tools/`, `tests/`, `infra/`, `docs/`, `deprecated/`; compiled caches untracked | Binoy |
| 2026-11-16 | Nightly processing runs on the recorder's EC2 instance (systemd timer), not Lambda or locally | Binoy |
| 2026-11-16 | Clean book table: one row per book change, top 25 levels (Vihaan's format) | Binoy |
| 2026-11-16 | Polymarket mismatch windows: **flag and repair** (`suspect` column + a `rest_repair` row with the REST book) | Binoy |
| 2026-11-16 | Parquet written with pyarrow (zstd); nightly job lives in `recorder/`, next to the code it shares; SQLite migration in `tools/` | Claude default; Binoy can change |
| 2026-11-16 | Deploy to AWS (Stages 5–6) before porting the analyzers (Stage 3), so data starts accumulating | Binoy |
| 2026-11-16 | Use the existing shared AWS account (not a separate account) | Binoy |
| 2026-11-16 | Region **us-east-2 (Ohio)**, next to Kalshi's servers, instead of us-east-1 from the original plan; EU regions considered and rejected (Polymarket restrictions, untested Kalshi access, 10–15% cost) | Binoy |
| 2026-11-16 | Dedicated VPC for the project (not the default VPC) | Binoy |
| 2026-11-16 | Security priority: easy access for Vihaan from anywhere rather than tight lockdown | Binoy |
| 2026-11-16 | Data access without IAM credentials: CloudFront + username/password in front of a private bucket | Binoy |
| 2026-11-16 | Querying: browser DuckDB page + laptop DuckDB helper + Lambda/Athena query API | Binoy |
| 2026-11-16 | Athena guardrails: 10 GB per-query cutoff, read-only role, 2 concurrent queries, daily-scan alarm at 50 GB | Binoy |
| 2026-11-16 | Alerts go to two email addresses (Binoy's and Vihaan's), passed at deploy time and kept out of the public repo | Binoy |
| 2026-11-16 | Budget $20/month (the plan said $15) | Binoy |
| 2026-11-16 | Tag key `Project` (capital P, the account's active cost-allocation tag) instead of lowercase `project` | Binoy |
| 2026-11-16 | Code reaches the server by `git clone` from the public GitHub repo (not an S3 bundle) | Binoy |
| 2026-11-16 | Binoy copies the Kalshi key parameters to us-east-2 himself | Binoy |
| 2026-11-16 | Add a **3-hourly refresh** of today's clean tables, on top of the nightly run | Binoy |
| 2026-11-16 | Alarm test by real outage (accepted an ~18 min order-book gap); then test alarm fixes on a dummy metric, with no outage | Binoy |
| 2026-11-17 | Stage 3: analyzers run on the laptop **and** nightly on EC2, with results published as tables | Binoy |
| 2026-11-17 | Suspect data: per-level markers; results are "uncertain" only if the depth walk used a wrong level | Binoy |
| 2026-11-17 | Cross-venue alignment by our receive time | Binoy |
| 2026-11-17 | Capital hurdle: daily 3-month T-bill yield fetched from the US Treasury | Binoy |
| 2026-11-17 | Laptop data: password-protected web address + local cache | Binoy |
| 2026-11-17 | SQL: pairs + results tables + research queries, plus Claude's research suggestions (all accepted) | Binoy |
| 2026-11-17 | Acceptance: reproduce Vihaan's legacy episodes and maker fills | Binoy |
| 2026-11-17 | Maker sim improved now (new model next to the unchanged maker.py): queue tracking, hedge latency, markouts, caps + rebates | Binoy |
| 2026-11-17 | Research additions: latency sensitivity, gap time series, lead-lag and stale quotes, daily report page | Binoy |
| 2026-11-17 | Fees: per-pair rates from the daily pairs file only | Binoy |
| 2026-11-17 | Deploy 3.A immediately (before the first full-day nightly run) | Binoy |
| 2026-11-17 | Memory: stop optimizing; upgrade to **t4g.micro** (1 GB, +~$3/mo); measure the real nightly peak in 3.G | Binoy |
| 2026-11-17 | **Working principle:** Vihaan's code is exploratory, not a spec. Don't bend the design to reproduce it; surface questionable parts with details and ask. | Binoy |
| 2026-11-17 | Maker: run Vihaan's model unchanged as a **baseline** next to the new model (no exact-reproduction work) | Binoy |
| 2026-11-17 | Critically review the taker analysis and bring a list of proposed changes before 3.G | Binoy |
| 2026-11-17 | Taker review adopted: A1 carry, A2 dates (amended: hand date + worst case), A3 capital per venue, B1 at-start headline, B2 capital budgets, B3 actionable (without stale), C1 rule status, D1 group restart splits, D2 fee cross-check. Not adopted: B4 stale-leg flag. | Binoy |
| 2026-11-17 | A1 Kalshi APY kept in a dated rate file in the repo (no API); Polymarket holding-reward eligibility from the daily snapshot | Binoy |
| 2026-11-17 | **Working principle (again):** validate claims with data before proposing decisions built on them | Binoy |
| 2026-11-17 | Polymarket trade timing: transaction-hash matching only (~74% timed); no NO-token subscription for now | Binoy |
| 2026-11-17 | Drop rebates and liquidity rewards from the maker model | Binoy |
| 2026-11-17 | 3.E scope: join the best bid only; queue tracking, hedge latency, markouts, position caps | Binoy |
| 2026-11-17 | 3.E latency: one round-trip latency for placing, cancelling and hedging (a cancel takes L to land, so stale quotes can be hit); replaces Vihaan's 10 s minimum rest | Binoy |
| 2026-11-17 | 3.E partial fills: the unfilled remainder keeps its queue place (Vihaan requeued) | Binoy |
| 2026-11-17 | 3.E caps: capital committed (both legs, fees, unhedged legs), $1k per pair, $10k total | Binoy |
| 2026-11-17 | 3.E results at 250 ms, 1 s, 5 s latency x pessimistic / pro-rata cancels (6 runs), beside the baseline | Binoy |
| 2026-11-18 | Re-fetch Polymarket trades from Nov 16 (with transaction hashes) | Binoy |
| 2026-11-18 | Missed Polymarket trades: the live poll re-reads a longer window, and the nightly job re-fetches the previous day before building its tables | Binoy |
| 2026-11-18 | Deploys: Claude commits, Binoy runs `infra/update.sh` | Binoy |
| 2026-11-18 | Maker headline: read-close pairs only, as the taker "actionable"; template-read pairs shown separately as unverified rules | Binoy |
| 2026-11-16 | Expand Stage 4 into a separate, periodic pair-discovery agent (design questions in 4.0) | Binoy |
| 2026-11-28 | Research page: a guided mode and a SQL mode that complement each other (guided shows its SQL; SQL mode offers guidance); the research questions in `docs/RESEARCH_QUESTIONS.md` are the starting list | Binoy |
| 2026-11-28 | Break 3.F onward into stages 3.F–3.N (research tables, nightly publishing, query library, guided + SQL modes, SQL guidance, plain-English assistant, researcher guide, charts and report, cleanup); each designed, approved and checked before the next | Binoy |
| 2026-11-28 | One `pair_quotes` table plus library queries for lead-lag and stale quotes, instead of separate `gaps`/`leadlag`/`stale` tables; a small `daily_quality` table | Binoy (with the breakdown) |
| 2026-11-28 | Engines: both browser DuckDB and Athena wherever possible; browser by default; switch to Athena when the query and its data would likely exhaust browser memory or crash the tab | Binoy |
| 2026-11-28 | Plain-English assistant (English question → SQL + explanation) is **required**, planned now | Binoy |
| 2026-11-28 | Order: the assistant (3.K) before the researcher guide (3.L), so the guide covers it | Claude's proposal, for Binoy to confirm |
| 2026-11-28 | 3.F design: D1 gap after fees = `edge.py` top edge + size at the best prices + tradable flag (Kalshi round-up, Polymarket minimum); D2 live days only; D3 build SQL first, then Python. Claude's choices agreed: `dur_ms` per row, hole rows, midnight split, age = time since the best price changed, return per year arbitrage only, wide layout | Binoy |
| 2026-11-28 | **Working principle:** present substantial decision points with options, trade-offs and a recommendation, and report design and implementation choices in detail with their rationale | Binoy |
| 2026-11-29 | 3.F seeding: accept that a pair in a coverage hole at midnight waits for both venues in a seeded (nightly) run (option a: document + log the count), rather than a nightly state file (option b) | Binoy |
| 2026-11-29 | Keep `arch-redesign` as is; merge into `main` once all stages are done (no one else works on the project) | Binoy |
| 2026-11-29 | 3.G: nightly analyses run on a **separate transient machine** (option C), not on the recorder (A: bigger shared server, not practicable or future-proof; B: rework the algorithms to fit, not wanted now). **Design principle:** processing jobs run on transient machines and must not affect the recorder machine in any way, lowering the risk of gaps in the data. Measured per day under the 200 MB DuckDB cap: research tables 468–507 MB, episodes 789 MB / 4.2 min, maker (baseline + 6 live variants) 804 MB / 12.5 min on the laptop; the recorder machine has ~520 MB free | Binoy |
| 2026-11-29 | 3.G: the principle also covers the existing jobs: the nightly processing (compaction, Polymarket re-fetch, reference snapshot) and the 3-hourly refresh move to transient machines too, so the recorder machine runs only the recorder. Neither job needs anything local to the recorder (both read and write S3; only the recorder uses the Kalshi key). No measured harm from them today (recorder trouble events at the same rate in their windows, Nov 17–28) | Binoy |
| 2026-11-29 | 3.G: transient machines are **scheduled EC2 instances** (launched from a template by AWS's scheduler, run the job, terminate), not Fargate containers or AWS Batch. Size them so memory is never a problem and with enough processors to finish quickly: cost is optimized by finishing fast rather than running long | Binoy |
| 2026-11-29 | 3.G, Claude's proposals approved: non-throttled Graviton machines with independent jobs in parallel (one per core, ~0.8 GB each; no algorithm change); nightly at 00:30 = processing then yesterday's analyses, refresh 03:15…21:15 on a small machine (today's tables only, no analyses); results in `curated/results/<table>/date=D/` + manifest + Glue (plus the new books/trades columns); backfill Nov 16 onward once as one multi-day run on the same kind of machine; machines run the commit deployed with `update.sh`, logs to CloudWatch, lock in S3, hard time limit, missed-nightly alarm kept plus a missing-results alarm | Binoy |
| 2026-11-29 | 3.G machines: delete each machine as soon as its jobs end (success or failure), with an OS shutdown timer and the budget alert as backstops. Growth: one generous nightly size, m8g.2xlarge (8 cores, 32 GB, $0.359/h, ~6× today's parallel need, ~$0.40/month more than 16 GB) instead of choosing a size each night; the job runner starts jobs only while memory is free, and an alarm emails when a night's peak passes 50% of the machine's memory. Refresh on c7g.large (2 cores, 4 GB). Binoy approved Claude's sizing and asked for off-when-done and adaptive growth | Binoy |
| 2026-11-29 | 3.G days and midnight: **(A) each day stands alone**: books start from the previous day's end-of-day state; an episode open at midnight ends there and continues next day as a piece marked `continues` (joined to its predecessor by the query library; no stored chain id, Claude's call after the builder check); maker capital limits restart each day; nightly equals backfill (run day by day). Rejected: (B) continuous runs with state carried over (published days change afterwards; maker limits fill and fills stop), (C) blind single days (double counting). With **fix 1** (book files written in time order) and **fix 2** (DuckDB keeps row order under its memory cap), which make memory per job bounded (~0.8–0.9 GB on the busiest day) and fix wrong episode results under the cap | Binoy |
| 2026-11-29 | 3.G missing or incomplete days: **(a) catch up, publish, flag**: each nightly builds missing result days (up to 7 back) in date order, then yesterday; a day built on incomplete inputs (failed Polymarket re-fetch, previous day missing) is published with `daily_quality.complete = false` and a reason, `ResultsOK` withheld (alarm); `infra/ops.sh rebuild D` reruns D and every later day. Rejected: (b) withhold incomplete days, (c) no catch-up | Binoy |
| 2026-11-29 | 3.G design approved ([docs/RESEARCH_PAGE_DESIGN.md](docs/RESEARCH_PAGE_DESIGN.md) §4), including Claude's calls: seed validity from the previous day's `pair_quotes` covered flags; `continues` mark joined by the query library; laptop CLI cuts at midnight for live days (`--continuous` keeps one run); `daily_quality.complete`/`incomplete_reason`; `infra/ops.sh rebuild D`; `update.sh jobs`; m8g.2xlarge nightly, c7g.large refresh; recorder image pinned first | Binoy |
| 2026-11-30 | Episodes: a `continues` piece (open at the previous midnight) has `actionable` empty, like polling-era days: its start is a day boundary, not a moment a trader reacted to (option b; rejected: leave as computed, or false) | Binoy |
| 2026-12-02 | Fees: the analyses use each day's **published** taker rates from the venues' own records (daily market snapshot), the pairs file's rate only where a venue publishes none; replaces 2026-11-17's "pairs file only" after Polymarket changed most rates on 2026-11-21 unnoticed. Then rebuild Nov 21 onward, before 3.H | Binoy |
| 2026-12-02 | 3.H design from docs/RESEARCH_QUESTIONS.md as it stands (Binoy and Vihaan reviewed the questions) | Binoy |
| 2026-12-02 | 3.H design approved (design §5): `.sql` library with headers and `{{blank}}` filters, one text for both engines, Q6 definition A, Q3 one row per opportunity, exact medians, suspect time and incomplete days left out by default, Athena endpoint to a request body in 3.I | Binoy |
| 2026-12-02 | 3.H plan: Q6 minimum move default 0.5¢ (a 1¢ tick on one side moves the midpoint by 0.5¢); same-second opportunity ids kept as the summary counts them, logged as an open question; build subagent-driven | Binoy |
| 2026-12-02 | Opportunities (episodes summary and Q3) are counted by the design's rule: a day's episodes with one `opportunity_id` are one piece, and a piece holding a `continues` episode joins the previous day's piece that ended at midnight (the summary used to split a continues piece from its same-id siblings: Nov 21–Dec 1 5,644 → 5,525 opportunities). An opportunity is **actionable** when an episode of its first piece is (its true start; midnight continuation pieces don't count): 35 actionable on Nov 21–Dec 1 (38 before the fix, 36 counting continuation pieces) | Binoy |
| 2026-12-03 | 3.K assistant: Claude through AWS Bedrock in our account (no API key); $50 monthly cap; the assistant checks its SQL compiles in the browser's DuckDB and fixes once; questions and answers kept indefinitely in the private data bucket | Binoy |
| 2026-12-03 | 3.I–3.K designed together (they share the page and the API); 3.I's base built first, then 3.J and 3.K in parallel on separate module files; the page split into plain JavaScript modules (no build step); browser DuckDB-WASM moved to the newest stable release if it passes the engine checks | Claude's proposal (Binoy invited parallel subagents) |
| 2026-12-03 | 3.I–3.K page: layout A (question list left, filters beside the live SQL, results below); question details as a hover card, a pinned side panel and an "All questions" page; SQL mode with the tables panel, assistant above the editor, checks as you type (mockups) | Binoy |
| 2026-12-03 | AWS budget $20 → $70 a month, the assistant's Bedrock calls through a tagged inference profile so the budget sees them (fallback: a separate Bedrock budget) | Binoy |
| 2026-12-03 | Claude publishes the page and library (`update.sh site`, site files only) after each reviewed change; stack deploys stay Binoy's | Binoy |
| 2026-12-03 | Live-page checks read the page password from SSM inside the check script, in memory only, never printed, logged or written | Binoy |
| 2026-12-03 | 3.I–3.K design approved (design §6), with the builder check's answers folded in | Binoy |
| 2026-12-03 | 3.K assistant model: Claude Opus 5.5 (measured against Sonnet 5.5 on 20 questions, graded blind: 20/20 right vs 19/20, better on 6 vs 1; $0.075 vs $0.034 a question; design §6.4) | Binoy |
| 2026-12-03 | A late hedge (episodes `profit_50ms`…`profit_5000ms`) keeps its small loss (−$0.01 in 681 of 12,933 rows) rather than being clamped to 0; the column descriptions and Q4's caveat now say so | Binoy |
| 2026-12-04 | Deploys send the stack template as written: `deploy.sh` uploads the functions' code itself (a fixed-content zip, `code/lambda/<sha256>.zip`, passed as `ApiCodeBucket`/`ApiCodeKey`) instead of `aws cloudformation package`, whose rewrite of `!GetAtt` made CloudFormation want to replace the recorder (the guard stopped it; ed42482) | Binoy |
| 2026-12-04 | Research page engine rule (measured on the live page): Auto runs in the browser up to 50 MB of files and on Athena above; Q6 and Q8 always on Athena unless the user switches (Q8 needs 2 GB of browser memory over 18 days, Athena 11 s; Q6 62 s in the browser, 9 s on Athena); design §6 | Binoy |
| 2026-12-04 | The assistant may take up to 5 minutes: Bedrock read 270 s inside a 290 s worker deadline, function timeout 300 s, page waits 5½ minutes, server expiry 6 minutes (Q20 had failed at the 140 s Bedrock read, and its tokens went uncounted; design §6.10) | Binoy |
| 2026-12-04 | Guided mode, a required filter not chosen yet (Q2's pair): the SQL box shows the query with a highlighted blank where the pair goes, and Run (and Copy, Open in SQL mode) stay off until a pair is chosen; no automatic pick (Binoy found Q2's empty SQL box confusing) | Binoy |
| 2026-12-04 | The assistant's reservation stays at the maximum for 60,000 input tokens ($0.54 on Opus); with the longest inputs a question can need a little more, so the month may end a few cents over $50 as the library grows (final review I4; design §6.10) | Binoy |
| 2026-12-04 | Researcher guide (3.L): a research walkthrough (narrative, then a route along the chain of evidence, features introduced where needed, then a reference), in its own file `docs/RESEARCH_GUIDE.md` linked from the top of the README and from the research page's header | Binoy |
| 2026-12-04 | Researcher guide: it shows how to read the evidence and gives dated numbers from Nov 21 onward without declaring either claim proven; a researcher shares findings privately with the team (the guide names no channel) | Binoy |
| 2026-12-05 | Researcher guide, first read: step 10's "Tests" column (which claim each starter project tests) stays as written, and the narrative keeps the numbers taken from other documents (published research's 0.8¢ vs 3¢, the laptop's 51 of 62 hours lost, the fee changes); more questions may follow as Binoy reads in detail | Binoy |
| 2026-12-05 | The recorder and job machines keep pulling code from `arch-redesign` (the deploy default `RepoBranch`), not `main`: work happens there, and `main` catches up at the end of each stage | Binoy |
| 2026-12-05 | Binoy is the project's owner (he pays for the API keys, the cloud and the LLM tokens) and is never treated as an outside party: a key's owner may send it to him privately to store in SSM (the handoff notes and the Kalshi key guide say so) | Binoy |
| 2026-12-05 | Only Binoy runs terminal commands; researchers use the page. Docs carry no Windows variants or Windows-test caveats, and 7.3's Windows check is dropped | Binoy |
| 2026-12-05 | Handoff notes: the alarms email Binoy and Vihaan (stated plainly); no speculation about what the laptop recording lost | Binoy |
| 2026-12-05 | 3.M keeps both parts: the pair explorer, and the daily report as a view on the page that reuses the library questions (not a nightly static page); the report shows one day plus a 14-day strip of headline numbers (option B) | Binoy |
| 2026-12-06 | 3.M design approved (RESEARCH_PAGE_DESIGN.md §8): layout and behaviour as mocked; Claude's calls checked with it: ECharts 6.1.0 pinned from jsDelivr, Q3 gains `end_utc`, the report follows the questions on incomplete days and opens on the latest complete day, trades drawn at the venue's time, the explorer browser-only and at most 7 days | Binoy |
| 2026-12-06 | Pair explorer: when zoomed, the price and gap axes fit the visible window (the gap panel keeps a −20¢ floor and says when lower gaps are cut off); no other changes from Binoy's look at the live views | Binoy |
| 2026-12-21 | Pause data collection: enough data (2026-11-16 to 2026-12-20) for Vihaan to test the hypothesis; stop now rather than finish Dec 21; recorder machine stopped (disk kept), job schedules disabled, the alarms that treat silence as a fault muted; keep the bucket, page, API, assistant, Athena and Glue. Polymarket's trade-matching fix (live feed lost its transaction hash on 2026-12-15) not made: a known limit of the data | Binoy |
| 2026-12-24 | Rule review of the 34 open and 8 Taiwan pairs ([docs/RULE_REVIEW.md](docs/RULE_REVIEW.md)): 17 Oscars and 8 Taiwan pairs become `read-close`, KXOSCARDIR-27-JAV stays `template-read`. `watchlist.json` changed; the running copy (`ref/pairs/current.json`) and the published results are not | Vihaan |

## Open questions
1. **Recorded data is in git.** `data/books.sqlite` (86 MB) and its `-wal`/`-shm` files are committed. GitHub warns on files over 50 MB and blocks files over 100 MB. Proposal: stop tracking `data/` on this branch (`git rm --cached` + `.gitignore`) after migrating to S3. Purging it from git history is a destructive rewrite; Binoy and Vihaan decide.
2. **For Vihaan:** add Polymarket US later? Sports later? Does he agree with the methodology additions (capital-cost hurdle, rule basis risk)?
3. **Unknown until tested:** Kalshi's per-subscription market limit and Polymarket's per-connection asset limit. Kalshi documents 500,000 markets per subscription and Polymarket documents no limit (1.1); neither has been tested beyond 57 pairs, and both matter only if the scope grows.
4. ~~Urgent: do not run `infra/deploy.sh` until the recorder's machine image is pinned.~~ **Resolved 2026-11-29** ([recorder image pin plan](docs/superpowers/plans/2026-11-29-recorder-image-pin.md), commits b4f144a, 9994d43): `deploy.sh` stores the recorder's current image in SSM (`/prediction-market-arb/recorder-ami`) and points `AmiId` at it, creates every update as a change set and stops if it would change the recorder or remove/replace the data bucket (`infra/changeset_guard.py`; `ALLOW_RECORDER_CHANGE=1` overrides; `PLAN_ONLY=1` shows the changes without deploying). Binoy's plan-only run: no recorder or launch-template change (the pin registers as no change). It showed one change, `Modify AlertTopic`, only because one alert address was passed while the stack holds two: pass both (`ALERT_EMAILS="first,second"`). The stack's stored `AmiId` becomes the project parameter at the first real deploy.
5. **Same-second opportunity ids (for Binoy and Vihaan, logged 2026-12-02).** `opportunity_id` is the pair, direction and start time to the second, so separate episodes starting in the same second share one id and count as one opportunity (Nov 21–Dec 1: 1,315 ids cover 4,968 episodes, mostly flickers under 0.1 s); one second apart they count as two. The episodes summary has always counted this way (538 episodes → 379 opportunities) and the query library's Q3/Q4 reproduce it (Binoy: keep as is for now). A clean rule needs each episode's start in milliseconds (an episodes output change and a rebuild), then a chosen window within which flickers are one opportunity.
