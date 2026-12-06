"""The page check: run the research page's library queries in a headless browser and report what the page shows.

    python -m research.page_check --url URL --password-from-ssm NAME
    python -m research.page_check --url URL --password-from-ssm NAME --only q01,q05 --from 2026-11-24 --to 2026-11-26
    python -m research.page_check --url URL --password-from-ssm NAME --engine athena        # Q3 and Q6 on Athena
    python -m research.page_check --url URL --password-from-ssm NAME --json measurements.json

Signs in as infra/site/login.html does (a `pma_auth` cookie holding the SHA-256 of the password), opens each library query
in Guided mode with its defaults on a fresh page, presses Run and reads the table the page draws. The password comes from the
SecureString parameter `--password-from-ssm` names (boto3, `WithDecryption`) and is held in memory only: never printed,
logged, written to a file or put in an address. The cookie takes its hash; the password and the hash stay in a list of
secrets, only so that they are blanked out of any message the command prints. The address of the site is `--url`; there is
no default, and nothing here prints it.

`--only` names queries (q01, q07a, q03_opportunities), default every query. `--from` and `--to` go to the queries that have
those filters, `--pair` to the one whose pair filter has no default (Q2; without it, the first pair of the list). `--engine`
is the page's engine control: `auto` (the default) leaves it on Auto, `browser` or `athena` presses the switch; `--engine
athena` without `--only` runs only Q3 and Q6.

Prints one line per query, `q01_gap_overview  browser  57 rows  3f2a1b9c0d4e  1.84 s  main heap 42.10 MB  wasm memory
1043.92 MB  download 12.40 MB` (and `  pair A` for a question that needed a pair chosen): the engine the page used, the rows,
the first 12 characters of the SHA-256 of the result's rows as `check_engines.normalize` text (in order, so the same as
`rows_hash` of the laptop's rows), the browser time from Run to the result drawn, the peak main heap and the peak wasm
memory (below) and the megabytes of Parquet files fetched during the run (Playwright's response events for GET requests:
content-length, or the length of the body when there is none; a HEAD, which DuckDB-WASM sends for each file and whose
content-length is the size of the whole file, adds nothing; an Athena run fetches none). The last line sums up, `12 of 12
queries ran  total 21.40 s  peak main heap 210.30 MB  peak wasm memory 1043.92 MB  downloaded 480.20 MB`. A query that fails
is an `ERROR` line and the check goes on. Exit code 0 when every query ran, 1 when one did not, 2 when the check cannot start
(no Playwright, not signed in, bad arguments, a `--json` path that cannot be written). `--json PATH` also writes the
measurements, with the full hashes and the sizes in bytes.

Two memories, labelled as what they are. "main heap" is the page's JS heap on the main thread (CDP `Performance.getMetrics`
`JSHeapUsedSize`, sampled every 250 ms from Run until the result is drawn): mostly the result turned into rows. "wasm
memory" is the WebAssembly memory of DuckDB-WASM's worker, where the query runs: V8's heap figures for the worker do not
include it, so it is read from DuckDB-WASM's own module in the worker (`DUCKDB_BINDINGS._instance.HEAPU8.byteLength`, over
CDP `Target.setAutoAttach` to the worker and `Runtime.evaluate`). WebAssembly memory only grows, so the value read when the
run is over is the peak of that page's life (a fresh page per query, so of start-up and the run); it starts at 16 MiB. A
worker that is busy answers when it is free, so the questions are sent without waiting. When the module is not there (another
version of DuckDB-WASM) it reads `n/a`.

`serve_local(store_dir, bundle_dir)` serves a built bundle (infra/site_bundle.py) and a store folder (curated/manifest.json
and the Parquet files) over HTTP on localhost with no password, for tests/test_page_check.py.
"""
import argparse
import collections
import contextlib
import datetime
import hashlib
import http.server
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from research import library  # noqa: E402
from research.check_engines import normalize  # noqa: E402
from research.query import scrub, source_secrets  # noqa: E402

try:
    from playwright.sync_api import Error as PlaywrightError
except ImportError:                                  # without Playwright only the pure parts and `serve_local` work
    class PlaywrightError(Exception):
        pass

DEFAULT_REGION = "us-east-2"
ATHENA_QUERIES = ("q03", "q06")                      # what `--engine athena` runs when `--only` names none
COOKIE = "pma_auth"
START_TIMEOUT_S = 180                                # the page loads DuckDB-WASM before it shows a question
RUN_TIMEOUT_S = 600                                  # one query, from Run to the table
SAMPLE_S = 0.25                                      # between two samples of the heap
MAX_PAGES = 1000                                     # pages of 1,000 rows read from a result: a million rows
WASM_WAIT_S = 5                                      # the longest wait for a worker's answer once the run is over
VIEWPORT = {"width": 1280, "height": 900}
ERROR_WIDTH = 300


class PageCheckError(RuntimeError):
    """Something the check could report in words: the page did not start, a query failed in the page, a run timed out."""


@dataclass
class Outcome:
    """What one query measured: `rows` and `columns` (as the page shows them) only when `check_query` was asked to keep
    them."""
    id: str
    engine: str
    row_count: int
    hash: str
    seconds: float
    main_heap_bytes: int                             # the peak JS heap of the page's main thread
    wasm_bytes: int | None                           # DuckDB-WASM's memory in its worker; None when it could not be read
    download_bytes: int
    pair: str | None = None                          # the pair a question that needs one was run on
    columns: list = None
    rows: list = None


# ---- the result, as a hash -------------------------------------------------------------------------------------------

def rows_hash(rows):
    """The SHA-256 (hex) of `rows` as `check_engines.normalize` text, in order: of the laptop's rows (`library.run`) and of the
    text the page shows alike, since the text of text is itself. Each row is written as a JSON list, so where one cell ends
    and the next begins counts."""
    digest = hashlib.sha256()
    for row in rows:
        digest.update(json.dumps([normalize(v) for v in row], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


# ---- signing in ------------------------------------------------------------------------------------------------------

def read_password(name, region=DEFAULT_REGION, ssm=None):
    """The value of the SecureString parameter `name`, decrypted, through boto3 (`ssm` is a client; one for `region` when None).
    The caller must not print it."""
    if ssm is None:
        import boto3
        ssm = boto3.client("ssm", region_name=region)
    return ssm.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


def auth_cookie(password):
    """The value of the `pma_auth` cookie: the SHA-256 of the password in hex, as infra/site/login.html writes it and the site's
    password check (the stack's AuthFunction) reads it."""
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


# ---- a local site, for tests -----------------------------------------------------------------------------------------

TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
         ".css": "text/css", ".sql": "text/plain; charset=utf-8", ".wasm": "application/wasm"}


def _file_of(roots, request_path):
    """The file a request path names inside the first of `roots` that has it, or None. A path that climbs out (`..`, also
    percent-encoded) is not served."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(request_path).path)
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if ".." in parts or any("\\" in p or "\0" in p for p in parts):
        return None
    if path.endswith("/") or not parts:
        parts.append("index.html")
    for root in roots:
        full = os.path.join(root, *parts)
        if os.path.isfile(full) and os.path.realpath(full).startswith(os.path.realpath(root) + os.sep):
            return full
    return None


def _byte_range(header, size):
    """(start, end) of a `Range: bytes=...` header over a file of `size` bytes, end included; None for a header that is not one
    simple range (the whole file is then sent); "unsatisfiable" for a range outside the file."""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", (header or "").strip())
    if not m or (m[1] == "" and m[2] == ""):
        return None
    if m[1] == "":                                   # the last n bytes
        n = int(m[2])
        start, end = max(0, size - n), size - 1
        return "unsatisfiable" if n == 0 or size == 0 else (start, end)
    start = int(m[1])
    end = min(int(m[2]), size - 1) if m[2] else size - 1
    return "unsatisfiable" if start >= size or start > end else (start, end)


def _signed_in(headers, cookie):
    """Whether the request carries the cookie `pma_auth=<cookie>` (what the site's password check asks for)."""
    sent = [pair.strip() for pair in (headers.get("Cookie") or "").split(";")]
    return "%s=%s" % (COOKIE, cookie) in sent


Request = collections.namedtuple("Request", "method path status length")     # what `serve_local` logs: length is Content-Length


def _handler(roots, cookie=None, log=None):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def note(self, status, length):
            if log is not None:
                log.append(Request(self.command, urllib.parse.urlsplit(self.path).path, status, length))

        def send(self, head):
            if cookie is not None and not self.path.startswith("/login.html") and not _signed_in(self.headers, cookie):
                self.note(401, 0)
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            full = _file_of(roots, self.path)
            if full is None:
                self.note(404, 0)
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            size = os.path.getsize(full)
            chosen = _byte_range(self.headers.get("Range"), size)
            if chosen == "unsatisfiable":
                self.note(416, 0)
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = chosen if chosen else (0, size - 1)
            length = end - start + 1 if size else 0
            self.note(206 if chosen else 200, length)
            self.send_response(206 if chosen else 200)
            if chosen:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Content-Type", TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head and size:
                with open(full, "rb") as f:
                    f.seek(start)
                    self.wfile.write(f.read(end - start + 1))

        def do_GET(self):
            self.send(head=False)

        def do_HEAD(self):
            self.send(head=True)

    return Handler


class LocalServer(str):
    """The address of a running local site (`http://127.0.0.1:PORT`, a str) that `close()`s it; also a context manager. Its
    `requests` lists each request answered so far as a Request (method, path without the query, status, length): for a GET
    the bytes sent, for a HEAD the bytes a GET would send."""

    def __new__(cls, url, httpd, thread, requests):
        server = super().__new__(cls, url)
        server._httpd, server._thread, server._closed, server.requests = httpd, thread, False, requests
        return server

    def close(self):
        if not self._closed:
            self._closed = True
            self._httpd.shutdown()
            self._httpd.server_close()
            self._thread.join(5)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def serve_local(store_dir, bundle_dir, cookie=None):
    """Serves `bundle_dir` (a bundle built by infra/site_bundle.py: index.html, js/, library/, vendor/) and `store_dir` (the
    store holding curated/manifest.json and the Parquet files) from one address over HTTP on localhost, with no password and
    with Range requests, as the site serves them. Returns the address, a str (`http://127.0.0.1:PORT`) with a `close()` that
    stops the server; use it in a `with` or call `close()`. The bundle's files win over the store's. With `cookie` (a value of
    `pma_auth`, see `auth_cookie`) it asks to be signed in as the site does: every request but the sign-in page's must carry
    that cookie, or the answer is 401 (for testing the sign-in). The server's `requests` log lets a test check what was sent."""
    requests = []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler([bundle_dir, store_dir], cookie, requests))
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return LocalServer("http://127.0.0.1:%d" % httpd.server_address[1], httpd, thread, requests)


# ---- driving the page ------------------------------------------------------------------------------------------------

SIGNED_OUT = "the site sent the page back to the sign-in page (the password was not accepted, or the sign-in expired)"

# True once the page shows a question, SQL mode or a start-up message of its own (a direct child of #main: the form's empty
# error line is not).
READY = ("!!document.querySelector('#main h2, #main .sqlbox') || "
         "!!document.querySelector('#main > p.bad:not(.gstatus)')")

# Before Run: times the click to the table drawn (or the failure written) with the page's own clock, so the time does not
# include the pause between two samples of the heap.
WATCH = """() => {
  const w = (window.__pageCheck = { start: null, end: null, outcome: null });
  document.querySelector('[data-check="run"]').addEventListener("click", () => {
    w.start = performance.now(); w.end = null; w.outcome = null;
  }, { capture: true });
  const finish = () => {
    if (w.start === null || w.end !== null) return;
    const outcome = document.querySelector('[data-check="results"] table') ? "ok"
                  : document.querySelector('[data-check="status"].bad') ? "failed" : null;
    if (outcome !== null) { w.end = performance.now(); w.outcome = outcome; }
  };
  new MutationObserver(finish).observe(document.getElementById("main"), { childList: true, subtree: true, attributes: true });
}"""

# The table the page drew, all of it: "Show more" is pressed until it is gone, so long as the table has no more than `maxPages`
# pages of 1,000 rows (null otherwise, with nothing read). Cells are read as the page shows them. The columns are the ones with a
# header button, which the result's columns are: the last column of "Explore" links (no button) is not part of the result.
READ_ROWS = """(maxPages) => {
  const results = document.querySelector('[data-check="results"]');
  const more = () => results.querySelector('[data-check="more"]');
  let pages = 1;
  for (let button = more(); button; button = more()) {
    if (++pages > maxPages) return null;
    button.click();
  }
  const table = results.querySelector("table");
  const heads = [...table.tHead.rows[0].cells].filter((th) => th.querySelector("button"));
  return [
    heads.map((th) => th.querySelector("button").firstChild.textContent),
    [...table.tBodies[0].rows].map((tr) => [...tr.cells].slice(0, heads.length).map((td) => td.textContent)),
  ];
}"""


def address(qid, values=None):
    """The address of a question in Guided mode with these filter values: `#guided/q01_gap_overview?from=...&to=...`."""
    quoted = ((urllib.parse.quote(k, safe=""), urllib.parse.quote(v, safe="")) for k, v in (values or {}).items())
    query = "&".join("%s=%s" % pair for pair in quoted)
    return "#guided/%s%s" % (qid, "?" + query if query else "")


def open_address(page, base_url, hash_="", timeout_s=START_TIMEOUT_S):
    """Opens the page at `hash_` ("#guided/q01_gap_overview", "#sql") and waits for the mode to be on screen. A PageCheckError
    says it when the page could not start, did not in `timeout_s` seconds, or sent the browser to the sign-in page."""
    page.goto(base_url + "/" + hash_, wait_until="domcontentloaded")
    try:
        page.wait_for_function(READY, timeout=timeout_s * 1000)
    except PlaywrightError as e:
        if "/login.html" in page.url:
            raise PageCheckError(SIGNED_OUT) from None
        if type(e).__name__ == "TimeoutError":
            raise PageCheckError("the page did not start within %d s" % timeout_s) from None
        raise
    if "/login.html" in page.url:
        raise PageCheckError(SIGNED_OUT)
    failed = page.query_selector("#main > p.bad:not(.gstatus)")
    if failed:
        raise PageCheckError(failed.inner_text())


def _choose_pair(page, query):
    """The pair a question that needs one runs on (None for any other question). One that was not given in the address and
    is not chosen (its list starts at "Choose a pair…") takes the first of the list."""
    if not any(p.name == "pair" and p.default == "" for p in query.params):
        return None
    pair = page.locator("#f-pair")
    if pair.input_value() == "":
        if pair.locator("option").count() < 2:
            raise PageCheckError("the data has no pairs to choose from")
        pair.select_option(index=1)
    return pair.input_value()


def _use_engine(page, wanted):
    """Presses the page's engine switch when `wanted` ("auto" leaves the page's choice; "browser" or "athena") is not where the
    question would run; the engine it will run on. The switch names the engine it switches to (data-to). A PageCheckError when
    the filters cannot be used (Run is disabled, the page says why) and so there is no switch to read."""
    if page.is_disabled('[data-check="run"]'):
        problem = page.locator('form [role="alert"]').first.inner_text()
        raise PageCheckError("the filters cannot be used%s" % (": " + problem if problem else ""))
    switch = page.locator('[data-check="engine-switch"]')
    other = switch.get_attribute("data-to", timeout=10_000)
    if other not in ("browser", "athena"):
        raise PageCheckError("the page does not say where the question would run")
    if wanted != "auto" and other == wanted:
        switch.click()
        other = switch.get_attribute("data-to")
    if other not in ("browser", "athena"):
        raise PageCheckError("the page does not say where the question runs after the switch")
    engine = "athena" if other == "browser" else "browser"
    if wanted not in ("auto", engine):
        raise PageCheckError("the page could not be made to run on %s" % wanted)
    return engine


def _heap(cdp):
    """JSHeapUsedSize of the page now, in bytes."""
    return int(next(m["value"] for m in cdp.send("Performance.getMetrics")["metrics"] if m["name"] == "JSHeapUsedSize"))


def _wait_for_result(page, cdp, wasm, timeout_s, sample_s):
    """(the page's {start, end, outcome}, the peak main heap): samples the heap (and asks the worker for its memory) until the
    page says the run ended."""
    peak, deadline = 0, time.monotonic() + timeout_s
    while True:
        try:
            state = page.evaluate("window.__pageCheck")
            peak = max(peak, _heap(cdp))
            wasm.ask()
        except PlaywrightError:
            if "/login.html" in page.url:
                raise PageCheckError(SIGNED_OUT) from None
            raise
        if state is None:
            raise PageCheckError("the page was reloaded during the run")
        if state["end"] is not None:
            return state, peak
        if time.monotonic() > deadline:
            raise PageCheckError("the query did not finish within %d s" % timeout_s)
        page.wait_for_timeout(sample_s * 1000)


class WorkerMemory:
    """DuckDB-WASM's memory: WebAssembly linear memory in its worker, which V8's heap figures do not include. It is read from
    DuckDB-WASM's own module in the worker (`DUCKDB_BINDINGS._instance.HEAPU8.byteLength`) over the page's CDP session:
    `Target.setAutoAttach` (not flattened, as Playwright's `send` has no session to name) attaches to the worker, and
    `Runtime.evaluate` runs in it by `Target.sendMessageToTarget`. The worker is busy while it runs a query and answers when it
    is free, so `ask` sends a question without waiting for the answer, which arrives as an event, and `finish` waits at the end.
    WebAssembly memory only grows, so the largest answer is the peak. Create it before the page opens, so it sees the worker
    start. `peak` is None while nothing has answered with a number (another version of DuckDB-WASM has no such module)."""

    EXPRESSION = "globalThis.DUCKDB_BINDINGS?._instance?.HEAPU8?.byteLength ?? null"

    def __init__(self, cdp):
        self.cdp, self.peak, self.workers, self.asked, self.last_id = cdp, None, set(), {}, 0
        cdp.on("Target.attachedToTarget", self._attached)
        cdp.on("Target.detachedFromTarget", self._detached)
        cdp.on("Target.receivedMessageFromTarget", self._answered)
        cdp.send("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": False})

    def _attached(self, event):
        if event["targetInfo"]["type"] == "worker":
            self.workers.add(event["sessionId"])

    def _detached(self, event):
        self.workers.discard(event["sessionId"])
        self.asked = {i: w for i, w in self.asked.items() if w != event["sessionId"]}      # it will never answer

    def _answered(self, event):
        message = json.loads(event["message"])
        if self.asked.pop(message.get("id"), None) is None:
            return
        value = message.get("result", {}).get("result", {}).get("value")
        if isinstance(value, (int, float)):
            self.peak = max(self.peak or 0, int(value))

    def ask(self):
        """Asks every worker for its memory, without waiting for the answers."""
        for worker in sorted(self.workers):
            self.last_id += 1
            self.asked[self.last_id] = worker
            question = {"id": self.last_id, "method": "Runtime.evaluate",
                        "params": {"expression": self.EXPRESSION, "returnByValue": True}}
            try:
                self.cdp.send("Target.sendMessageToTarget", {"sessionId": worker, "message": json.dumps(question)})
            except PlaywrightError:                  # the worker has gone
                self.workers.discard(worker)
                self.asked.pop(self.last_id, None)

    def finish(self, page, wait_s=WASM_WAIT_S):
        """The peak, once the workers have answered a last question (waiting at most `wait_s` seconds: the answers arrive as
        events while `page` waits)."""
        self.ask()
        deadline = time.monotonic() + wait_s
        while self.asked and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        return self.peak


def _is_parquet(response):
    """Whether this is a GET answer carrying part or all of a Parquet file. A HEAD is not: DuckDB-WASM sends one for each file,
    and its content-length is the size of the whole file, not bytes that came over."""
    return (response.request.method == "GET" and urllib.parse.urlsplit(response.url).path.endswith(".parquet")
            and response.status in (200, 206))


def _size(response):
    """The bytes of one response: its content-length, else the length of its body (0 when that is not available either)."""
    length = response.headers.get("content-length")
    if length is not None and length.isdigit():
        return int(length)
    try:
        return len(response.body())
    except PlaywrightError:
        return 0


def downloaded(responses):
    """The bytes of Parquet files that came over in `responses` (Playwright Responses): those of GET answers (`_is_parquet`)."""
    return sum(_size(r) for r in responses if _is_parquet(r))


def check_query(context, base_url, query, *, engine="auto", values=None, timeout_s=RUN_TIMEOUT_S, sample_s=SAMPLE_S,
                keep_rows=False, max_pages=MAX_PAGES):
    """Opens `query` (a library Query) in Guided mode on a fresh page of the Playwright BrowserContext `context`, with `values`
    ({filter name: text}, written into the address) and `engine` ("auto", "browser" or "athena"), runs it and returns its
    Outcome. A PageCheckError when the page cannot be used, the query fails or the result has more than `max_pages` pages of
    1,000 rows; `keep_rows` keeps the columns and rows in the Outcome."""
    page = context.new_page()
    fetched, recording = [], [False]
    page.on("response", lambda r: fetched.append(r) if recording[0] and _is_parquet(r) else None)
    try:
        cdp = context.new_cdp_session(page)
        cdp.send("Performance.enable")
        wasm = WorkerMemory(cdp)                                         # before the page opens: it must see the worker start
        open_address(page, base_url, address(query.id, values))
        notice = page.query_selector('[data-check="notice"]')
        if notice:
            raise PageCheckError("the page could not use the address: " + notice.inner_text())
        pair = _choose_pair(page, query)
        used = _use_engine(page, engine)
        cdp.send("HeapProfiler.collectGarbage")                          # the peak is of this run, not of start-up's garbage
        page.evaluate(WATCH)
        recording[0] = True
        page.click('[data-check="run"]')
        state, peak = _wait_for_result(page, cdp, wasm, timeout_s, sample_s)
        recording[0] = False
        if state["outcome"] == "failed":
            raise PageCheckError(page.inner_text('[data-check="status"]'))
        table = page.evaluate(READ_ROWS, max_pages)
        if table is None:
            raise PageCheckError("the result has more than %d pages of 1,000 rows: not read" % max_pages)
        columns, rows = table
        return Outcome(id=query.id, engine=used, row_count=len(rows), hash=rows_hash(rows),
                       seconds=(state["end"] - state["start"]) / 1000, main_heap_bytes=peak,
                       wasm_bytes=wasm.finish(page), download_bytes=downloaded(fetched), pair=pair,
                       columns=columns if keep_rows else None, rows=rows if keep_rows else None)
    finally:
        recording[0] = False
        page.close()


# ---- output ----------------------------------------------------------------------------------------------------------

def _megabytes(n):
    return "n/a" if n is None else "%.2f MB" % (n / 1e6)


def format_line(o):
    """`q01_gap_overview  browser  57 rows  3f2a1b9c0d4e  1.84 s  main heap 42.10 MB  wasm memory 1043.92 MB  download
    12.40 MB`, and `  pair A` after it for a question that needed a pair chosen."""
    return "%s  %s  %d row%s  %s  %.2f s  main heap %s  wasm memory %s  download %s%s" % (
        o.id, o.engine, o.row_count, "" if o.row_count == 1 else "s", o.hash[:12], o.seconds, _megabytes(o.main_heap_bytes),
        _megabytes(o.wasm_bytes), _megabytes(o.download_bytes), "  pair " + o.pair if o.pair else "")


def format_summary(done, total):
    """The last line: how many of the `total` queries ran (`done` are their Outcomes), their time added up, the highest peak
    main heap and wasm memory (n/a when no query could read it), the downloads added up."""
    wasm = [o.wasm_bytes for o in done if o.wasm_bytes is not None]
    return "%d of %d queries ran  total %.2f s  peak main heap %s  peak wasm memory %s  downloaded %s" % (
        len(done), total, sum(o.seconds for o in done), _megabytes(max((o.main_heap_bytes for o in done), default=0)),
        _megabytes(max(wasm) if wasm else None), _megabytes(sum(o.download_bytes for o in done)))


def _error_text(e, secrets):
    """What an error says, without the address, the password, an account number or an s3 address: a PageCheckError's message as
    it is, any other error as `Type: first line`."""
    first = (str(e).strip().splitlines() or [""])[0]
    return scrub(first if isinstance(e, PageCheckError) else "%s: %s" % (type(e).__name__, first), secrets)[:ERROR_WIDTH]


# ---- the command -----------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def launch_context(headless=True):
    """A Playwright BrowserContext on headless Chromium, closed on leaving."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise PageCheckError("Playwright is not installed "
                             "(pip install -r requirements-dev.txt; playwright install chromium)") from None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        try:
            yield browser.new_context(viewport=VIEWPORT)
        finally:
            browser.close()


def _day(text):
    """`text` as a day (YYYY-MM-DD), or an argparse error."""
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            raise ValueError
        datetime.date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a date (YYYY-MM-DD)" % text) from None
    return text


def query_values(query, args):
    """The filter values `--from`, `--to` and `--pair` give a query: only for the filters it has (`--pair` only where the
    pair is required, i.e. has no default)."""
    params = {p.name: p for p in query.params}
    values = {}
    for name, value in (("from", args.from_date), ("to", args.to_date)):
        if value and name in params:
            values[name] = value
    if args.pair and "pair" in params and params["pair"].default == "":
        values["pair"] = args.pair
    return values


def _run(args, queries, base, context, secrets, check):
    done, failed, written = [], 0, []
    try:
        for query in queries:
            try:
                outcome = check(context, base, query, engine=args.engine, values=query_values(query, args),
                                timeout_s=args.timeout)
            except Exception as e:                   # one query failing must not stop the others
                failed += 1
                text = _error_text(e, secrets)
                print("%s  ERROR  %s" % (query.id, text), flush=True)
                written.append({"id": query.id, "error": text})
                continue
            done.append(outcome)
            print(format_line(outcome), flush=True)
            written.append({"id": outcome.id, "engine": outcome.engine, "rows": outcome.row_count, "hash": outcome.hash,
                            "seconds": outcome.seconds, "peak_main_heap_bytes": outcome.main_heap_bytes,
                            "peak_wasm_bytes": outcome.wasm_bytes, "download_bytes": outcome.download_bytes,
                            "pair": outcome.pair})
        print(format_summary(done, len(queries)), flush=True)
    finally:                                         # also when interrupted: what was measured is kept
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump({"queries": written, "ran": len(done), "of": len(queries)}, f, indent=1)
    return 0 if failed == 0 else 1


def main(argv=None, ssm=None, launch=launch_context, check=check_query):
    """Run the check. `ssm` is a boto3 SSM client (one for --region when None), `launch()` a context manager that gives a
    Playwright BrowserContext, `check` what runs one query (`check_query`); the arguments exist so tests can run without AWS
    or a browser."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="the address of the site (there is no default)")
    ap.add_argument("--password-from-ssm", metavar="NAME", help="the SecureString parameter that holds the site's password")
    ap.add_argument("--region", default=DEFAULT_REGION, help="the region of that parameter")
    ap.add_argument("--only", metavar="Q01,Q05", help="query ids to run, comma-separated (default: every query)")
    ap.add_argument("--from", dest="from_date", type=_day, metavar="DATE", help="From for the queries that have it")
    ap.add_argument("--to", dest="to_date", type=_day, metavar="DATE", help="To for the queries that have it")
    ap.add_argument("--pair", metavar="ID", help="the pair for the question that needs one (default: the first in the list)")
    ap.add_argument("--engine", choices=("auto", "browser", "athena"), default="auto",
                    help="auto leaves the page's choice; athena without --only runs only Q3 and Q6")
    ap.add_argument("--timeout", type=int, default=RUN_TIMEOUT_S, metavar="SECONDS", help="longest wait for one query")
    ap.add_argument("--json", metavar="PATH", help="also write the measurements to this file")
    args = ap.parse_args(argv)
    if args.from_date and args.to_date and args.from_date > args.to_date:
        print("error: --from %s is after --to %s" % (args.from_date, args.to_date), file=sys.stderr)
        return 2
    parts = urllib.parse.urlsplit(args.url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        print("error: --url must be an http:// or https:// address", file=sys.stderr)
        return 2
    base = "%s://%s" % (parts.scheme, parts.netloc)
    ids = ([i.strip() for i in args.only.split(",") if i.strip()] if args.only
           else list(ATHENA_QUERIES) if args.engine == "athena" else None)
    try:
        queries = [library.load(i) for i in ids] if ids is not None else library.load_all()
    except (FileNotFoundError, ValueError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    if not queries:
        print("error: no queries to run", file=sys.stderr)
        return 2
    if args.json:
        try:
            open(args.json, "a", encoding="utf-8").close()           # a bad path fails now, not after a long run
        except OSError as e:
            print("error: --json %s cannot be written: %s" % (args.json, e.strerror or e), file=sys.stderr)
            return 2
    secrets = source_secrets(base)
    cookie = None
    if args.password_from_ssm:
        try:
            password = read_password(args.password_from_ssm, args.region, ssm)
        except Exception as e:                       # the message may carry an account number: scrubbed
            print("error: the password could not be read: %s" % _error_text(e, secrets), file=sys.stderr)
            return 2
        cookie = auth_cookie(password)
        secrets += [password, cookie]                # kept only to be blanked out of messages (`_error_text`)
        del password
    try:
        with launch() as context:
            if cookie:
                context.add_cookies([{"name": COOKIE, "value": cookie, "url": base, "secure": parts.scheme == "https",
                                      "sameSite": "Strict"}])
            if context.request.get(base + "/curated/manifest.json").status in (401, 403):
                print("error: the site did not let the check sign in" + (" (is the password right?)" if cookie
                      else ": it asks for a password, give --password-from-ssm NAME"), file=sys.stderr)
                return 2
            return _run(args, queries, base, context, secrets, check)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as e:                           # nothing could be checked; say why without the address or password
        print("error: %s" % _error_text(e, secrets), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
