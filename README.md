**Doing research?** Start with the [researcher guide](docs/RESEARCH_GUIDE.md).

# PredictionMarketArb

Records the public order books and trades of matched Kalshi and Polymarket markets, and measures whether
cross-venue arbitrage exists after fees. It is read-only: it places no orders.

## What it is

The same event is sometimes priced differently on the two venues. Then YES on one and NO on the other together cost less
than $1 after fees, and exactly one of them pays $1. This project records every order-book change and every trade for the matched pairs
in [`watchlist.json`](watchlist.json) (57 at the start) and asks two questions: do such gaps exist after fees, and could
anyone trade them? It measures two ways to trade a gap:

- **Taker on both legs:** buy both sides at once from the posted offers.
- **Maker on one leg:** rest a bid on one venue and, when it fills, hedge as a taker on the other.

In the pairs file, 56 pairs are marked `read-close` and 1 `template-read`, by how far their rules were checked
([`docs/RULE_REVIEW.md`](docs/RULE_REVIEW.md); the running system's copy still has the earlier 31 and 26). Neither
mark clears a pair for trading. The running recorder reads its own copy, `ref/pairs/current.json` in the data bucket, every
5 minutes. Setup seeds that copy from `watchlist.json` once, so later edits to the file do not reach a running system by
themselves: to change the watched pairs, replace that file in S3. A market that closes stops being recorded.

The original recorder, the fee-aware edge math, the maker simulation and the first analyzers are Vihaan's, built on his
hand-matched, rule-checked pairs; `analysis/edge.py` and `analysis/maker.py` are kept unchanged. The AWS system, nightly
publishing and research page are built around them. How to do research with the data is in the researcher guide
([`docs/RESEARCH_GUIDE.md`](docs/RESEARCH_GUIDE.md), written and checked against the data and the live page on
2026-12-04/05). The first version, a laptop recorder writing SQLite, is in [`deprecated/README.md`](deprecated/README.md).

## How it works

```mermaid
flowchart LR
  K[Kalshi WebSocket] --> R
  P[Polymarket WebSocket and REST] --> R
  R["recorder<br/>small EC2 machine"] -->|"raw files, every 5 min"| S3[("S3 data bucket")]
  SCH["EventBridge Scheduler<br/>00:30 and every 3 h, UTC"] --> J["job machines<br/>start, work, delete themselves"]
  J <--> S3
  S3 --- GL["Glue tables"] --- AT["Athena"]
  S3 --> CF["CloudFront<br/>password"]
  CF --> PG["research page<br/>DuckDB in the browser"]
  CF --> API["API function"]
  API --> AT
  API --> AW["assistant function"] --> BR["Claude on Bedrock"]
```

- **Recorder** (`recorder/`). One small EC2 machine (t4g.micro) with a public IPv4 address (Kalshi has no IPv6) and no
  inbound ports. It streams Kalshi (WebSocket, needs a read-only API key) and Polymarket (public WebSocket, YES tokens only),
  rebuilds every book, checks Polymarket's books against REST every 30 s, and polls REST trades every minute. It writes
  compressed raw files in 5-minute windows, uploads them to S3, and sends a heartbeat to CloudWatch every minute. It runs
  nothing else, so processing can never cause a gap in the data.
- **Job machines** (`jobs/`, `infra/jobs/boot.sh`). EventBridge Scheduler starts a fresh EC2 machine at 00:30 UTC (the
  nightly job) and at 03:15, 06:15, … 21:15 UTC (the refresh). It installs the commit last deployed with `infra/update.sh`,
  takes a lock in S3, does its job and deletes itself.
  - **Nightly:** re-fetches yesterday's Polymarket trades (the venue publishes them minutes late), turns the raw files into
    clean Parquet tables (`books`, `trades`, `coverage`), takes the day's reference snapshot (pairs, market rules and status,
    the 3-month T-bill yield), then runs the analyses side by side and publishes their tables: `pair_quotes`, `episodes`,
    `maker_fills_baseline`, `maker_fills_live`, `pairs` and `daily_quality`.
  - **Refresh:** rebuilds today's clean tables so far. It runs no analyses.
- **Storage.** One private S3 bucket, kept forever:

  | Prefix | Holds |
  |---|---|
  | `raw/` | the recorder's raw files: every WebSocket message with our receive time |
  | `curated/` | clean Parquet by venue and date (`books/`, `trades/`, `coverage/`), the analysis tables (`results/<table>/`), `manifest.json` (the file list the page and laptop cache read), `_state/` (end-of-day books) |
  | `ref/` | the pairs file and a daily copy, market rules and status, the T-bill rate |
  | `assistant/` | the assistant's questions and answers (never served to the page) |
  | `athena-results/`, `jobs/`, `code/`, `deploy/` | Athena output (deleted after 7 days), the job lock and start-up logs, the API functions' code, the staged template |

- **Querying.** A Glue database describes nine tables (`books`, `trades`, `coverage` and the six result tables). An Athena
  workgroup cuts off any query that scans more than 10 GiB. CloudFront sits in front of the bucket: a function checks the
  password, then serves the research page, the data files and `/api/*`. The API function runs read-only Athena queries and
  takes the assistant's questions; a second function asks Claude on Amazon Bedrock; a DynamoDB table counts the month's spend.
- **Alarms.** Nine CloudWatch alarms and the budget email through one SNS topic ([Operations](#operations)).

The AWS side is one CloudFormation stack, [`infra/stack.yaml`](infra/stack.yaml), in `us-east-2` (next to Kalshi's servers).
[`docs/ARCHITECTURE_PLAN.md`](docs/ARCHITECTURE_PLAN.md) is the foundational plan; a note at its top lists what has changed
since. Where documents and code disagree, the code and TASKS.md win.

## Repository layout

| Folder | Contents |
|---|---|
| `recorder/` | The live recorder (`python -m recorder.main`) and the processing code the job machines run (`python -m recorder.compact`, the trade re-fetch, reference snapshots) |
| `analysis/` | The edge and maker math (`edge.py`, `maker.py`: Vihaan's, unchanged), the taker episodes, the maker models, the research tables, data access (`data.py`) and `python -m analysis.run` (rebuilds the analyses on a laptop; options in its docstring). |
| `jobs/` | What a job machine runs: nightly, refresh and rebuild, the S3 lock, day status files, the parallel job runner |
| `research/` | The query library (`queries/*.sql`, one file per question) and its loader, the page's shared data (`site_data/`), and the checks that compare engines and the live page |
| `infra/` | The stack, `deploy.sh`, `update.sh`, `ops.sh`, the change-set guard, the API functions (`api/`), the research page (`site/`), and the machines' start-up scripts (`server/`, `jobs/`) |
| `tools/` | Utilities outside the running system: `query.py` (SQL from a laptop), `migrate_sqlite.py`, `probe_ws.py`, `wasm/` (the browser parity check and the explorer reads check, which share `wasm_store.mjs`) |
| `tests/` | All tests, with captured feed messages in `tests/fixtures/` |
| `docs/` | Designs, the research questions and guides ([Documents](#documents)) |
| `deprecated/` | The original laptop recorder, Vihaan's original analyzers (`analyze_stream.py`, `analyze_maker.py`) and scripts, reference only |
| `data/` | The original laptop recording (SQLite) and its CSV outputs, still in git (TASKS.md open question 1) |
| root | `watchlist.json`, `requirements.txt` (recorder), `requirements-jobs.txt` (job machines), `requirements-dev.txt` (laptop), `TASKS.md` |

## The research page

Open the address from the stack's `WebUrl` output and sign in with the web password, which `infra/deploy.sh` creates once and
keeps in SSM Parameter Store. Anyone who runs the stack can read both (researchers without AWS access are given them):

```bash
out() { aws cloudformation describe-stacks --region us-east-2 --stack-name prediction-market-arb \
          --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
out WebUrl                                   # the page's address
aws ssm get-parameter --region us-east-2 --name /prediction-market-arb/web/password --with-decryption \
  --query Parameter.Value --output text      # the password
```

Later commands reuse the `out` helper.

- **Guided mode.** Pick a question, set its filters and press Run. The SQL it runs is shown beside the filters and changes as
  you do. The list is the query library: ten questions as twelve queries (Q7 is three), in four groups. Results can be sorted,
  filtered, and downloaded as CSV or Excel. "Open in SQL mode" copies the SQL into the editor, and the address keeps the
  question and filters, so a link reproduces a result.
- **Pair explorer and daily report.** Two views that draw what the questions count: one pair's prices on both venues and the
  gap after fees over time, with the evidence marked, and one day from six questions with a 14-day strip. Rows of Q1, Q2, Q3
  and Q7a link to the explorer. Charts are drawn with ECharts, loaded from jsDelivr when either view opens.
- **SQL mode.** An editor with highlighting and autocomplete. A panel lists the nine tables with plain descriptions, columns
  and rough size per day, and inserts them on click. Start from any library query or from building blocks (a date filter,
  read-close pairs only, pair names, per-minute buckets, share of time). Checks run as you type (a big table without a
  date filter, DuckDB-only SQL sent to Athena). They warn and never block Run.
- **Assistant.** Type a question in English. Claude (Opus 5.5 by default) writes SQL and a short explanation for the engine you
  chose. The page checks that the SQL compiles (a plan, no data read) and asks once more on an error. Nothing runs until you
  press Run, and the SQL goes into the editor only on "Put in the editor". It is available from both modes. Limits: **$50 per
  calendar month** for everyone together (at the cap the box says so, and the other modes keep working), 5 questions a minute,
  2 at a time, and an answer may take up to 5 minutes. Questions and answers are kept in the bucket and cannot be read from
  the page; `infra/ops.sh assistant` lists them.
- **Where a query runs.** With the engine on Auto, the browser (DuckDB-WebAssembly) runs a query when the files it needs
  total up to 50 MB, and Athena runs it above that. Q6 and Q8 run on Athena unless you switch (too heavy for the browser: time
  for Q6, memory for Q8). In SQL mode one day of `books` runs in the browser and two or more go to Athena. You can force either
  engine. The browser keeps at most 200,000 result rows. Athena takes one read-only statement (SELECT, WITH, SHOW, DESCRIBE
  or EXPLAIN) and shows the bytes scanned.

Publish a change to the page or the library with `infra/update.sh site` ([Setup and deploy](#setup-and-deploy)).

## Querying from a laptop

With the same address and password (set up as in [Setup and deploy](#setup-and-deploy)):

```bash
export PMA_URL="$(out WebUrl)"
export PMA_PASSWORD="$(aws ssm get-parameter --region us-east-2 --name /prediction-market-arb/web/password \
  --with-decryption --query Parameter.Value --output text)"

.venv/bin/python -m research.query q01                         # a library query, default filters
.venv/bin/python -m research.query q02 --set pair=KXTIME-26-ZOH --set from=2026-11-25 --set to=2026-11-25
.venv/bin/python -m research.query q01 --sql                   # the filled SQL only, to paste into Athena
.venv/bin/python -m research.query q03 --csv q03.csv           # every row to a file (the screen shows 50)
.venv/bin/python tools/query.py "SELECT venue, date, count(*) FROM books GROUP BY ALL ORDER BY 2, 1"
```

Files are downloaded once into `~/.cache/prediction-market-arb/` and fetched again only when they change. In Python, from the
repository root, the same tables come back as a DuckDB connection:

```python
from analysis.data import open_data
data = open_data(from_date="2026-11-16")        # address and password from PMA_URL and PMA_PASSWORD
data.con.sql("SELECT venue, count(*) FROM books GROUP BY venue").show()
```

With AWS credentials, `open_data("s3://<bucket>")` reads the bucket directly, and Athena runs the same SQL over the full data.
Filter on `date` (text, `'2026-11-25'`) so a query scans only the days it needs:

```bash
QID="$(aws athena start-query-execution --region us-east-2 --work-group "$(out AthenaWorkGroupName)" \
  --query-execution-context Database="$(out GlueDatabaseName)" \
  --query-string "SELECT venue, count(*) FROM books WHERE date = '2026-11-25' GROUP BY venue" \
  --query QueryExecutionId --output text)"
aws athena get-query-execution --region us-east-2 --query-execution-id "$QID" --query QueryExecution.Status.State
aws athena get-query-results --region us-east-2 --query-execution-id "$QID"       # when the state is SUCCEEDED
```

## Setup and deploy

**Prerequisites.** The AWS CLI with credentials for the account, `git` and `python3`. For development, Python 3.12 in a
virtual environment (and Node, with no packages, to run the page's tests):

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

**Kalshi API key.** Kalshi's live feed accepts only signed connections, even for public data. Create a read-only key as
[`docs/KALSHI_API_KEY.md`](docs/KALSHI_API_KEY.md) describes, and store it in us-east-2 as the SecureString parameters
`/prediction-market-arb/kalshi/key-id` and `/prediction-market-arb/kalshi/private-key`. `deploy.sh` stops if either is
missing. Polymarket needs no key. This repository is public: alert emails are passed at deploy
time, and the web password and the Kalshi key live in SSM.

**Deploy.** `infra/deploy.sh` creates or updates the stack, then uploads the pages. Look first, then deploy:

```bash
PLAN_ONLY=1 ALERT_EMAILS="first@example.com,second@example.com" infra/deploy.sh   # show what would change, then stop
ALERT_EMAILS="first@example.com,second@example.com" infra/deploy.sh               # deploy
```

`ALERT_EMAILS` is one or two comma-separated addresses; each must click the confirmation link AWS sends. On an existing
stack, pass every address it already has: one left out is unsubscribed. A first deploy also needs
`DEPLOY_BUCKET=<an existing bucket in us-east-2>` to stage the template (it is over CloudFormation's inline limit) and
takes about 10 minutes; the recorder's first boot then installs its software. The script:

- Creates the web password in SSM if missing (only its SHA-256 goes to CloudFormation).
- Once the stack exists, stores the recorder's current machine image in SSM (`/prediction-market-arb/recorder-ami`) and points
  the stack at it. Otherwise a newer Amazon Linux image would change the recorder's launch template and replace the machine,
  leaving a gap in the data.
- Zips `infra/api/*.py` and uploads it to the bucket as `code/lambda/<sha256>.zip`, stages the template under `deploy/`, and
  sends the template exactly as written.
- Creates a change set and runs `infra/changeset_guard.py`, which **stops the deploy** if the change set would change the
  recorder machine or remove or replace the data bucket. Set `ALLOW_RECORDER_CHANGE=1` only when you mean it. Then it executes
  the change set and runs `infra/update.sh site`. (`PLAN_ONLY=1` stops before executing.)

`PLAN_ONLY=1` uploads no pages (the functions' code is still uploaded). Other options are environment variables, as in the
header of `infra/deploy.sh`:

| Variable | Meaning |
|---|---|
| `SCHEDULES_STATE=ENABLED\|DISABLED` | switch the nightly and refresh schedules. A new stack starts with them **DISABLED**: nothing is processed or published until you enable them |
| `NIGHTLY_INSTANCE_TYPE`, `REFRESH_INSTANCE_TYPE` | job machine sizes (stack defaults m8g.2xlarge and c7g.large) |
| `ASSISTANT_CAP_USD`, `ASSISTANT_MODEL` | the assistant's monthly cap (first deploy: 50) and model, `opus-5-5` (first deploy) or `sonnet-5-5` |
| `BUDGET_AMOUNT` | monthly budget in USD (default 70) |
| `BRANCH`, `REGION`, `STACK`, `INSTANCE_TYPE` | defaults `arch-redesign`, `us-east-2`, `prediction-market-arb`, `t4g.micro` (the recorder) |

A deploy always passes the branch, the recorder's size and the budget. The other settings (schedules, job machine sizes, the
assistant's cap and model) are passed only when you set them, and the stack keeps its stored value otherwise. The assistant also needs the Claude models enabled once in the account's Bedrock console (TASKS.md 3.K).

**Update code.** The recorder and job machines clone this repository from GitHub, so **push your commits first** (`site` needs
no push). Then pick the smallest update:

| Command | Does | Use for |
|---|---|---|
| `infra/update.sh` | records the branch's latest commit as the one job machines run and updates the recorder to it (it restarts: a few seconds without data) | a change in `recorder/` |
| `infra/update.sh jobs` | records the commit for job machines only; the recorder is not touched | most analysis-only changes (`analysis/`, `jobs/`) |
| `infra/update.sh site` | builds the page and library from this working copy and uploads them; touches neither machine | a change to `infra/site/` or `research/queries/` |

A change to `infra/stack.yaml` or `infra/api/` goes out with `infra/deploy.sh`.

## Operations

From your own computer, with the AWS CLI. `infra/ops.sh` with an unknown command prints the list.

| Command | Does |
|---|---|
| `status` (the default) | recorder state, code version and memory, recent log, alarms, last heartbeat |
| `logs [recorder] [lines]` | the recorder machine's journal |
| `logs nightly\|refresh\|rebuild [lines]` | the latest job machine run, from CloudWatch Logs |
| `stop`, `start`, `restart` | control the recorder service (stopped means no order-book data) |
| `jobs` | job machines running now |
| `run nightly\|refresh` | start a job machine now (the nightly one processes yesterday) |
| `rebuild FROM [TO]` | start a machine that redoes the nights FROM..TO (default yesterday, UTC), with the Polymarket re-fetch, then the results |
| `bootlog` | the latest job machine's start-up log, for one that failed to start |
| `assistant [N]` | the last N assistant questions (default 10): time, model, cost, state, the start of the question |
| `alarms` | the state of every project alarm |
| `test-alarm [name]` | force an alarm to ALARM to test the email path (default `recorder-down`) |
| `shell` | a shell on the recorder (needs the Session Manager plugin) |

**Alarms** email through one SNS topic:
- `recorder-down`: no heartbeat for 10 minutes. `kalshi-feed-silent` and `poly-feed-silent`: the recorder runs but got no
  messages from that venue for 15 minutes. `upload-failures`: 3 or more failed S3 uploads in 15 minutes.
- `instance-recovery`: AWS reports a hardware problem on the recorder machine (it is also recovered automatically).
- `nightly-job-missing`: no successful nightly processing in 26 hours. `results-missing`: no complete set of nightly results
  in 26 hours (a job failed, or a day started from empty books).
- `jobs-peak-memory`: a nightly run used more than half its machine's memory, so pick a bigger size.
  `athena-daily-scan`: a day's Athena scanning passed 50 GB.

The budget emails at 80% of its amount spent and at a forecast of 100%.

## Cost

Rough monthly figures and where each comes from; none is a bill. Cost Explorer filtered on the `Project` tag (TASKS.md 6.5,
2026-12-05) shows the project's EC2, VPC, S3, Athena and Bedrock costs by day: tagged costs without the assistant were
$0.42–0.44 on Dec 1, 3 and 4 and $0.86 on Dec 2. Untagged items such as CloudWatch don't appear under the tag.

| What | About | Source |
|---|---|---|
| Recorder: t4g.micro machine, public IPv4, 8 GB disk, CloudWatch | $13.50 | TASKS.md 3.C.1, 2026-11-17 (`ARCHITECTURE_PLAN.md` §3 itemised about $9 for a t4g.nano) |
| Job machines: one nightly and seven refresh runs a day, each deleted when done | $2 | `RESEARCH_PAGE_DESIGN.md` §4.12, measured Nov 30 to Dec 2 (§4.4 had estimated $6) |
| S3 | grows | about 10 GB of raw files a month (TASKS.md 2.0, an early measurement); each month kept adds about $0.24 a month to later bills, before the clean tables |
| Athena | cents | a query is cut off at 10 GiB scanned, about $0.05 (the stack's own description) |
| The assistant | up to $50 | capped per calendar month (`AssistantCapUsd`); about $0.075 a question on Opus 5.5 once the prompt is cached, $0.034 on Sonnet 5.5 (`RESEARCH_PAGE_DESIGN.md` §6.4) |
| CloudFront, the functions, DynamoDB, Glue | not itemised | not in the design documents |

**Paused since 2026-12-21** ([docs/PAUSE_AND_RESUME.md](docs/PAUSE_AND_RESUME.md)): the recorder and the job machines are stopped, so about $2 a month remains (the recorder's disk, the alarms, S3) plus use of the page and the assistant.

While running, without the assistant that is about $15.50 a month (the first two rows) plus storage growth. The **AWS Budget** is $70 a month
(the stack's `BudgetAmount` default, `BUDGET_AMOUNT`) on costs tagged `Project=prediction-market-arb`: the recorder, the jobs
and up to the assistant's cap. The assistant's calls carry that tag through tagged Bedrock inference profiles, and Cost
Explorer shows them under it: "Claude Opus 5.5 (Amazon Bedrock Edition)" was $2.34 on Dec 4, the day of the live checks.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests
```

This also runs the page's Node tests when `node` is installed (`node --test infra/site/test/` runs them alone).
`.venv/bin/cfn-lint infra/stack.yaml` checks the template and `.venv/bin/python -m research.query --lint` the query library.
Checks against live data are in the docstrings of `research/check_engines.py` (every library query in DuckDB and Athena, rows
compared; costs a fraction of a cent), `research/wasm_parity.py` (DuckDB-WebAssembly against the laptop's DuckDB; run
`npm install` in `tools/wasm/` first), `research/page_check.py` (the live page in a headless browser) and
`research/crosscheck.py` (four answers recomputed in plain Python).

Two studies re-read the recorded data and change nothing: `python -m research.verdict` (the taker and maker results
with the reviewed rule statuses, on one fixed bankroll) and `python -m research.us_prices` (the maker model with its hedge at
Polymarket US prices, from that venue's public price history: no recorder needed). Their docstrings say what they assume.

## Teardown

There is no teardown script yet (TASKS.md 6.1). Deleting the stack removes what it created **except the data bucket**, which
has `DeletionPolicy: Retain` (the only resource with one). The bucket keeps all its files and does not need emptying.

Before you delete:

1. Write down the bucket name, because the stack's outputs go with the stack: `out DataBucketName`.
2. Stop the recorder cleanly, so its open raw files are closed and uploaded: `infra/ops.sh stop`.
3. Turn the job machines' schedules off, so none starts during the delete (pass the stack's current addresses, as for any
   update): `SCHEDULES_STATE=DISABLED ALERT_EMAILS="first@example.com,second@example.com" infra/deploy.sh`. Then check that
   `infra/ops.sh jobs` shows no running job machine: they sit in the stack's network, so one still running will likely
   block the delete.

```bash
aws cloudformation delete-stack --region us-east-2 --stack-name prediction-market-arb
```

| Removed with the stack | Kept |
|---|---|
| the recorder machine and its disk (only unuploaded raw files and trade bookmarks), the job machine templates and schedules | the data bucket and everything in it: raw, clean and result files, the assistant's records, the function code zips |
| the network, CloudFront and the password function, the API and assistant functions with their logs | the SSM parameters, created by you and by `deploy.sh` outside the stack: the Kalshi key, the web password, the recorder image, the deployed commit |
| the Glue database and tables, the Athena workgroup with its query history | the Kalshi API key itself, on Kalshi's website |
| the assistant's spend counter (the month's total), the Bedrock inference profiles | |
| the alarms, the alert topic, the budget, the job log group (`/prediction-market-arb/jobs`) | |

With the stack gone nothing serves the bucket (no page, no Athena tables); it stays private and keeps costing its storage. Its
name is fixed in the template, so a later deploy cannot create it while it exists: copy out what you need, then empty and
remove it (use the name you wrote down).

## Documents

| Document | What it is |
|---|---|
| [`TASKS.md`](TASKS.md) | The tracker: stages, status, the decisions log (who decided what, when) and open questions |
| [`docs/ARCHITECTURE_PLAN.md`](docs/ARCHITECTURE_PLAN.md) | The foundational plan (2026-11-15): analysis of the original, decisions, first architecture. A note at its top lists what changed |
| [`docs/STAGE3_DESIGN.md`](docs/STAGE3_DESIGN.md) | The analysis design: episodes, the live maker model, upstream data changes, the checks. History for stages 3.A–3.E |
| [`docs/RESEARCH_PAGE_DESIGN.md`](docs/RESEARCH_PAGE_DESIGN.md) | The research tables (§3), nightly publishing on job machines (§4), the query library (§5), the page, SQL guidance and assistant (§6), the guide (§7), the pair explorer and daily report (§8), and the rulings made while building them |
| [`docs/RESEARCH_QUESTIONS.md`](docs/RESEARCH_QUESTIONS.md) | The hypothesis and the ten research questions the library answers |
| [`docs/RULE_REVIEW.md`](docs/RULE_REVIEW.md) | Both venues' resolution rules compared for the 34 open pairs and the 8 Taiwan pairs (2026-12-24), and the status changes made from it |
| [`docs/TAKER_REVIEW.md`](docs/TAKER_REVIEW.md) | A review of the taker analysis's assumptions and which changes were adopted |
| [`docs/KALSHI_API_KEY.md`](docs/KALSHI_API_KEY.md) | Creating the read-only Kalshi key and storing it |
| [`docs/RESEARCH_GUIDE.md`](docs/RESEARCH_GUIDE.md) | The researcher guide: the data, the questions and how to use the page (written and checked 2026-12-04/05) |
| [`docs/mockups/`](docs/mockups/) | The approved mockups of the pair explorer and daily report (their numbers are made up; where they differ from the design's §8.4, the text wins) |
| [`docs/PAUSE_AND_RESUME.md`](docs/PAUSE_AND_RESUME.md) | Pausing and resuming data collection: the commands, the checks, what stays up (paused since 2026-12-21; data 2026-11-16 to 2026-12-20) |
| [`docs/HANDOFF_NOTES.md`](docs/HANDOFF_NOTES.md) | Handoff notes for Vihaan: what stayed his, what changed since 2026-11-15 and why, and what is waiting on him |
| [`docs/superpowers/plans/`](docs/superpowers/plans/) | The implementation plan written for each stage |
| [`deprecated/README.md`](deprecated/README.md) | The original laptop recorder and analyzers, and what replaced each file |
