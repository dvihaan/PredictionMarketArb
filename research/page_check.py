"""The page check: run the research page's library queries in a headless browser and report what the page shows.

    python -m research.page_check --url URL --password-from-ssm NAME
    python -m research.page_check --url URL --password-from-ssm NAME --only q01,q05 --from 2026-11-24 --to 2026-11-26
    python -m research.page_check --url URL --password-from-ssm NAME --engine athena        # Q3 and Q6 on Athena
    python -m research.page_check --url URL --password-from-ssm NAME --json measurements.json

Signs in as infra/site/login.html does (a `pma_auth` cookie holding the SHA-256 of the password), opens each library query
in Guided mode with its defaults on a fresh page, presses Run and reads the table the page draws. The password comes from the
SecureString parameter `--password-from-ssm` names (boto3, `WithDecryption`), is held in memory only, and is never printed,
logged, written to a file or put in an address: the command keeps the hash for the cookie and drops the password at once.
The address of the site is `--url`; there is no default, and nothing here prints it.

`--only` names queries (q01, q07a, q03_opportunities), default every query. `--from` and `--to` go to the queries that have
those filters, `--pair` to the one whose pair filter has no default (Q2; without it, the first pair of the list). `--engine`
is the page's engine control: `auto` (the default) leaves it on Auto, `browser` or `athena` presses the switch; `--engine
athena` without `--only` runs only Q3 and Q6.

Prints one line per query, `q01_gap_overview  browser  57 rows  3f2a1b9c0d4e  1.84 s  heap 42.10 MB  download 12.40 MB`:
the engine the page used, the rows, the first 12 characters of the SHA-256 of the result's rows as `check_engines.normalize`
text (in order, so the same as `rows_hash` of the laptop's rows), the browser time from Run to the result drawn, the peak
JS heap of the page (CDP `Performance.getMetrics` `JSHeapUsedSize`, sampled every 250 ms from Run until the result is drawn)
and the megabytes of Parquet files fetched during the run (Playwright's response events: content-length, or the length of
the body when there is none; an Athena run fetches none). The last line sums up, `12 of 12 queries ran  total 21.40 s  peak
heap 210.30 MB  downloaded 480.20 MB`. A query that fails is an `ERROR` line and the check goes on. Exit code 0 when every
query ran, 1 when one did not, 2 when the check cannot start (no Playwright, not signed in, bad arguments). `--json PATH`
also writes the measurements, with the full hashes and the sizes in bytes.

The heap is the page's own (the main thread); DuckDB-WASM's memory lives in its worker and is not in it, so read the heap
together with the download size.

`serve_local(store_dir, bundle_dir)` serves a built bundle (infra/site_bundle.py) and a store folder (curated/manifest.json
and the Parquet files) over HTTP on localhost with no password, for tests/test_page_check.py.
"""
import argparse
import contextlib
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
from research.check_engines import _date, normalize  # noqa: E402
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
VIEWPORT = {"width": 1280, "height": 900}
ERROR_WIDTH = 300


class PageCheckError(RuntimeError):
    """Something the check could report in words: the page did not start, a query failed in the page, a run timed out."""


@dataclass
class Outcome:
    """What one query measured: `rows` and `columns` (as the page shows them) only when `check_query` was asked to keep them."""
    id: str
    engine: str
    row_count: int
    hash: str
    seconds: float
    heap_bytes: int
    download_bytes: int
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


def _handler(roots, cookie=None):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, head):
            if cookie is not None and not self.path.startswith("/login.html") and not _signed_in(self.headers, cookie):
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            full = _file_of(roots, self.path)
            if full is None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            size = os.path.getsize(full)
            chosen = _byte_range(self.headers.get("Range"), size)
            if chosen == "unsatisfiable":
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = chosen if chosen else (0, size - 1)
            self.send_response(206 if chosen else 200)
            if chosen:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Content-Type", TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))
            self.send_header("Content-Length", str(end - start + 1 if size else 0))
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
    """The address of a running local site (`http://127.0.0.1:PORT`, a str) that `close()`s it; also a context manager."""

    def __new__(cls, url, httpd, thread):
        server = super().__new__(cls, url)
        server._httpd, server._thread, server._closed = httpd, thread, False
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
    that cookie, or the answer is 401 (for testing the sign-in)."""
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler([bundle_dir, store_dir], cookie))
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return LocalServer("http://127.0.0.1:%d" % httpd.server_address[1], httpd, thread)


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

# The table the page drew, all of it: "Show more" is pressed until it is gone. Cells are read as the page shows them.
READ_ROWS = """() => {
  const results = document.querySelector('[data-check="results"]');
  const more = () => results.querySelector('[data-check="more"]');
  for (let button = more(); button; button = more()) button.click();
  const table = results.querySelector("table");
  return [
    [...table.tHead.rows[0].cells].map((th) => th.querySelector("button").firstChild.textContent),
    [...table.tBodies[0].rows].map((tr) => [...tr.cells].map((td) => td.textContent)),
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


def _choose_pair(page):
    """A pair for a question that needs one and has none chosen (its list starts at "Choose a pair…"): the first of the
    list."""
    pair = page.locator("#f-pair")
    if pair.count() and pair.input_value() == "":
        if pair.locator("option").count() < 2:
            raise PageCheckError("the data has no pairs to choose from")
        pair.select_option(index=1)


def _use_engine(page, wanted):
    """Presses the page's engine switch when `wanted` ("auto" leaves the page's choice; "browser" or "athena") is not where the
    question would run; the engine it will run on. The switch names the engine it switches to (data-to)."""
    switch = page.locator('[data-check="engine-switch"]')
    other = switch.get_attribute("data-to", timeout=10_000)
    if wanted != "auto" and other == wanted:
        switch.click()
        other = switch.get_attribute("data-to")
    engine = "athena" if other == "browser" else "browser"
    if wanted not in ("auto", engine):
        raise PageCheckError("the page could not be made to run on %s" % wanted)
    return engine


def _heap(cdp):
    """JSHeapUsedSize of the page now, in bytes."""
    return int(next(m["value"] for m in cdp.send("Performance.getMetrics")["metrics"] if m["name"] == "JSHeapUsedSize"))


def _wait_for_result(page, cdp, timeout_s, sample_s):
    """(the page's {start, end, outcome}, the peak heap): samples the heap until the page says the run ended."""
    peak, deadline = 0, time.monotonic() + timeout_s
    while True:
        try:
            state = page.evaluate("window.__pageCheck")
            peak = max(peak, _heap(cdp))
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


def _is_parquet(response):
    return urllib.parse.urlsplit(response.url).path.endswith(".parquet") and response.status in (200, 206)


def _size(response):
    """The bytes of one response: its content-length, else the length of its body (0 when that is not available either)."""
    length = response.headers.get("content-length")
    if length is not None and length.isdigit():
        return int(length)
    try:
        return len(response.body())
    except PlaywrightError:
        return 0


def check_query(context, base_url, query, *, engine="auto", values=None, timeout_s=RUN_TIMEOUT_S, sample_s=SAMPLE_S,
                keep_rows=False):
    """Opens `query` (a library Query) in Guided mode on a fresh page of the Playwright BrowserContext `context`, with `values`
    ({filter name: text}, written into the address) and `engine` ("auto", "browser" or "athena"), runs it and returns its
    Outcome. A PageCheckError when the page cannot be used or the query fails; `keep_rows` keeps the columns and rows in the
    Outcome."""
    page = context.new_page()
    fetched, recording = [], [False]
    page.on("response", lambda r: fetched.append(r) if recording[0] and _is_parquet(r) else None)
    try:
        cdp = context.new_cdp_session(page)
        cdp.send("Performance.enable")
        open_address(page, base_url, address(query.id, values))
        notice = page.query_selector('[data-check="notice"]')
        if notice:
            raise PageCheckError("the page could not use the address: " + notice.inner_text())
        _choose_pair(page)
        used = _use_engine(page, engine)
        cdp.send("HeapProfiler.collectGarbage")                          # the peak is of this run, not of start-up's garbage
        page.evaluate(WATCH)
        recording[0] = True
        page.click('[data-check="run"]')
        state, peak = _wait_for_result(page, cdp, timeout_s, sample_s)
        recording[0] = False
        if state["outcome"] == "failed":
            raise PageCheckError(page.inner_text('[data-check="status"]'))
        columns, rows = page.evaluate(READ_ROWS)
        return Outcome(id=query.id, engine=used, row_count=len(rows), hash=rows_hash(rows),
                       seconds=(state["end"] - state["start"]) / 1000, heap_bytes=peak,
                       download_bytes=sum(_size(r) for r in fetched),
                       columns=columns if keep_rows else None, rows=rows if keep_rows else None)
    finally:
        recording[0] = False
        page.close()


# ---- output ----------------------------------------------------------------------------------------------------------

def _megabytes(n):
    return "%.2f MB" % (n / 1e6)


def format_line(o):
    """`q01_gap_overview  browser  57 rows  3f2a1b9c0d4e  1.84 s  heap 42.10 MB  download 12.40 MB`"""
    return "%s  %s  %d row%s  %s  %.2f s  heap %s  download %s" % (
        o.id, o.engine, o.row_count, "" if o.row_count == 1 else "s", o.hash[:12], o.seconds, _megabytes(o.heap_bytes),
        _megabytes(o.download_bytes))


def format_summary(done, total):
    """The last line: how many of the `total` queries ran (`done` are their Outcomes), their time added up, the highest peak
    heap, the downloads added up."""
    return "%d of %d queries ran  total %.2f s  peak heap %s  downloaded %s" % (
        len(done), total, sum(o.seconds for o in done), _megabytes(max((o.heap_bytes for o in done), default=0)),
        _megabytes(sum(o.download_bytes for o in done)))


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
    for query in queries:
        try:
            outcome = check(context, base, query, engine=args.engine, values=query_values(query, args), timeout_s=args.timeout)
        except Exception as e:                       # one query failing must not stop the others
            failed += 1
            text = _error_text(e, secrets)
            print("%s  ERROR  %s" % (query.id, text), flush=True)
            written.append({"id": query.id, "error": text})
            continue
        done.append(outcome)
        print(format_line(outcome), flush=True)
        written.append({"id": outcome.id, "engine": outcome.engine, "rows": outcome.row_count, "hash": outcome.hash,
                        "seconds": outcome.seconds, "peak_heap_bytes": outcome.heap_bytes,
                        "download_bytes": outcome.download_bytes})
    print(format_summary(done, len(queries)), flush=True)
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
    ap.add_argument("--from", dest="from_date", type=_date, metavar="DATE", help="From for the queries that have it")
    ap.add_argument("--to", dest="to_date", type=_date, metavar="DATE", help="To for the queries that have it")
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
    secrets = source_secrets(base)
    cookie = None
    if args.password_from_ssm:
        try:
            password = read_password(args.password_from_ssm, args.region, ssm)
        except Exception as e:                       # the message may carry an account number: scrubbed
            print("error: the password could not be read: %s" % _error_text(e, secrets), file=sys.stderr)
            return 2
        cookie = auth_cookie(password)
        secrets += [password, cookie]
        del password                                 # only the hash is kept, for the cookie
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
