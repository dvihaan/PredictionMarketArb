"""Run analyses over the recorded data.

    python -m analysis.run episodes --from 2026-11-16 --to 2026-11-17          # source from PMA_URL/PMA_PASSWORD
    python -m analysis.run episodes --source data/raw-local --out data/analysis
    python -m analysis.run episodes --source s3://<bucket> --from 2026-11-09 --to 2026-11-12
    python -m analysis.run maker-baseline --from 2026-11-16           # Vihaan's maker model, unchanged, as a baseline
    python -m analysis.run maker-live --from 2026-11-16               # live maker model, beside the baseline
    python -m analysis.run fee-check --live                           # pairs-file fees vs the venues' published fees
    python -m analysis.run research --from 2026-11-16 --to 2026-11-27 [--check]   # research tables (live days)

Writes <out>/episodes.csv (and .parquet) and prints a summary. Sources: a web address (with PMA_PASSWORD),
s3://bucket, or a local store directory; remote files are cached locally (see analysis/data.py).

Live days run one at a time by default (docs/RESEARCH_PAGE_DESIGN.md §4.5), as the published results do: each day
starts from the previous day's end state (its end-of-day books, and its pair_quotes from <out>/results or the
source), an episode open at midnight ends there and continues the next day ("continues"), and the maker models'
capital limits restart daily. --continuous runs the whole range as one run instead (polling-era days always do).
--partitioned writes one Parquet file per day under <out>/results/<table>/date=D/ (the published layout) instead
of a single CSV and Parquet file; live maker fills get one file per reaction time (part-l<ms>.parquet).
"""
import argparse
import csv
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from analysis import episodes, feecheck, maker_baseline, maker_live, research  # noqa: E402
from analysis.data import open_data  # noqa: E402


def write_rows(path_base, rows, fieldnames):
    os.makedirs(os.path.dirname(path_base) or ".", exist_ok=True)
    with open(path_base + ".csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames)
        w.writeheader()
        w.writerows(rows)
    import pyarrow as pa
    import pyarrow.parquet as pq
    if rows:
        pq.write_table(pa.Table.from_pylist(rows), path_base + ".parquet", compression="zstd")


def write_day_files(out_dir, table, rows_by_date, schema, part="part-0"):
    """One Parquet file per date under <out_dir>/results/<table>/date=D/<part>.parquet (a date with no rows gets a
    file with no rows, so a re-run replaces an earlier one). Returns the paths written."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    paths = []
    for d, rows in sorted(rows_by_date.items()):
        path = os.path.join(out_dir, "results", table, f"date={d}", f"{part}.parquet")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        pq.write_table(pa.Table.from_pylist(rows, schema=schema), path, compression="zstd")
        paths.append(path)
    return paths


def _dates(data, args, skip=()):
    return [d for d in data.dates("books") if (not args.from_date or d >= args.from_date)
            and (not args.to_date or d <= args.to_date) and d not in skip]


def _by_date(rows, key, dates):
    out = {d: [] for d in dates}
    for r in rows:
        out.setdefault(r[key][:10], []).append(r)
    return out


def _log(s):
    print(s, file=sys.stderr, flush=True)


EMPTY_START = 3            # exit code: a day started from empty books although the day before was recorded


def _empty_start_code(days):
    """Exit code for days that started from empty books for want of the previous day's results (design §4.3): the
    files are written, and the nightly job flags those days incomplete."""
    if days:
        _log(f"started from empty books (previous day's results missing): {', '.join(days)}")
        return EMPTY_START
    return 0


def cmd_episodes(args):
    data = open_data(args.source, None, args.from_date, args.to_date, args.cache)
    rows, run = episodes.run_episodes(data, args.from_date, args.to_date, args.max_gap, log=_log,
                                      cut=not args.continuous, results_dir=args.out)
    if args.partitioned:
        paths = write_day_files(args.out, "episodes", _by_date(rows, "start_utc", _dates(data, args)),
                                episodes.EPISODES_SCHEMA)
        written = f"{len(paths)} daily files under {os.path.join(args.out, 'results', 'episodes')}"
    else:
        base = os.path.join(args.out, "episodes")
        write_rows(base, rows, episodes.fields())
        written = f"{base}.csv"
    print("\n".join(episodes.summary(rows, run)))
    print(f"\nWritten to {written}")
    return _empty_start_code(getattr(run, "unseeded_days", []))


def cmd_maker_baseline(args):
    data = open_data(args.source, None, args.from_date, args.to_date, args.cache)
    rows, stats, b = maker_baseline.run_baseline(
        data, args.from_date, args.to_date, log=_log, size=args.size, min_edge_c=args.min_edge,
        min_ann_pct=args.min_ann, min_rest_s=args.min_rest, cut=not args.continuous, results_dir=args.out)
    if args.partitioned:
        paths = write_day_files(args.out, "maker_fills_baseline", _by_date(rows, "fill_utc", _dates(data, args)),
                                maker_baseline.SCHEMA)
        written = f"{len(paths)} daily files under {os.path.join(args.out, 'results', 'maker_fills_baseline')}"
    else:
        base = os.path.join(args.out, "maker_fills_baseline")
        write_rows(base, rows, maker_baseline.FIELDS)
        written = f"{base}.csv"
    print("\n".join(maker_baseline.summary(rows, stats, b)))
    print(f"\nWritten to {written}")
    return _empty_start_code(getattr(b, "unseeded_days", []))


def cmd_maker_live(args):
    data = open_data(args.source, None, args.from_date, args.to_date, args.cache)
    cut = not args.continuous
    rows, m = maker_live.run_live(
        data, args.from_date, args.to_date, log=_log, latencies=args.latency, cancel_models=args.cancel_model,
        size=args.size, min_edge_c=args.min_edge, min_ann_pct=args.min_ann, cap_pair=args.cap_pair,
        cap_total=args.cap_total, reconcile_ms=args.reconcile_ms, cut=cut, results_dir=args.out)
    live_days = _dates(data, args, skip=m.skipped_days)
    if args.partitioned:
        n = 0
        for lat in args.latency:
            n += len(write_day_files(args.out, "maker_fills_live",
                                     _by_date([r for r in rows if r["latency_ms"] == lat], "fill_utc", live_days),
                                     maker_live.SCHEMA, part=f"part-l{lat}"))
        written = f"{n} daily files under {os.path.join(args.out, 'results', 'maker_fills_live')}"
    else:
        base = os.path.join(args.out, "maker_fills_live")
        write_rows(base, rows, maker_live.FIELDS)
        written = f"{base}.csv"
    baseline = None
    if not args.no_baseline and live_days:
        baseline = maker_baseline.run_baseline(data, live_days[0], live_days[-1], log=_log, size=args.size,
                                               min_edge_c=args.min_edge, min_ann_pct=args.min_ann, cut=cut,
                                               results_dir=args.out)
    print("\n".join(maker_live.summary(rows, m, baseline)))
    print(f"\nWritten to {written}")
    return _empty_start_code(getattr(m, "unseeded_days", []))


def cmd_research(args):
    log = lambda s: print(s, file=sys.stderr, flush=True)  # noqa: E731
    data = open_data(args.source, None, args.from_date, args.to_date, args.cache)
    if args.check:
        # The episodes start each run with no books, so the check run starts empty too. Its tables go to a
        # temporary directory: an unseeded day must never replace a published (seeded) one in --out.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            dates = research.run_research(data, args.from_date, args.to_date, log=log,
                                          sink=research.FileSink(tmp, data.con))
            print("\n".join(research.summary_from_files(tmp, dates)))
            if dates:
                _check_research(data, tmp, dates, log)
        print(f"\n--check: tables built in a temporary directory and discarded; {args.out} is unchanged")
        return
    seed = research.load_seed(args.out, args.from_date, data) if args.from_date else None
    if seed:
        log(f"starting from the previous day's last rows ({len(seed)} pairs)")
        # Known limit (design §3.6): a pair in a hole at midnight waits for both venues; count them to see if it matters.
        holes = [r["pair_id"] for r in seed if not r["covered"]]
        if holes:
            log(f"{len(holes)} pair{'s' if len(holes) > 1 else ''} in a coverage hole at midnight: {', '.join(holes)}")
    dates = research.run_research(data, args.from_date, args.to_date, seed=seed, log=log,
                                  incomplete=args.incomplete,
                                  sink=research.FileSink(args.out, data.con))
    print("\n".join(research.summary_from_files(args.out, dates)))
    print(f"\nWritten under {os.path.join(args.out, 'results')}")
    import pyarrow.parquet as pq
    quality = {d: pq.ParquetFile(research._table_path(args.out, "daily_quality", d)).read().to_pylist() for d in dates}
    flagged = [d for d, rows in quality.items()
               if any(research.MISSING_PREVIOUS in (q["incomplete_reason"] or "") for q in rows)]
    return _empty_start_code(flagged)


def _check_research(data, out, dates, log):
    run = episodes.Run(data, log=log)
    run.run(dates)
    # Only rows with a positive gap matter to the check (see research.check_against_episodes).
    files = ", ".join(f"'{research._table_path(out, 'pair_quotes', d)}'" for d in dates)
    cols = "pair_id, ts_ms, dur_ms, covered, gap_pyes_kno_c, gap_pno_kyes_c, tradable_pyes_kno, tradable_pno_kyes"
    rel = data.con.execute(f"SELECT {cols} FROM read_parquet([{files}]) WHERE covered "
                           f"AND greatest(coalesce(gap_pyes_kno_c, -1), coalesce(gap_pno_kyes_c, -1)) > 0")
    names = [c.strip() for c in cols.split(",")]
    quotes = [dict(zip(names, r)) for r in rel.fetchall()]
    print("\ncheck against the episodes:", research.check_against_episodes(quotes, run.tracker.done))


def cmd_fee_check(args):
    from datetime import datetime, timezone
    d = args.date or datetime.now(timezone.utc).date().isoformat()
    data = open_data(args.source, None, None, None, args.cache)
    rows = feecheck.check(data, d, live=args.live)
    base = os.path.join(args.out, "fee_check")
    write_rows(base, rows, ["pair_id", "venue", "item", "pairs_file", "published", "ok"])
    print("\n".join(feecheck.summary(rows)))
    print(f"\nWritten to {base}.csv")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    e = sub.add_parser("episodes", help="taker-on-both-legs episodes (port of analyze_stream.py)")
    m = sub.add_parser("maker-baseline", help="Vihaan's maker simulation, unchanged, as a baseline")
    lv = sub.add_parser("maker-live", help="live maker model (queue tracking, latency, markouts, caps)")
    f = sub.add_parser("fee-check", help="compare pairs-file fees with the venues' published fees")
    rs = sub.add_parser("research", help="research tables: pair_quotes, pairs, daily_quality (live days)")
    for p in (e, m, lv, f, rs):
        p.add_argument("--source", help="web address, s3://bucket or local store (default: PMA_URL)")
        p.add_argument("--from", dest="from_date", help="first date, YYYY-MM-DD")
        p.add_argument("--to", dest="to_date", help="last date, YYYY-MM-DD")
        p.add_argument("--out", default=os.path.join(ROOT, "data", "analysis"), help="output folder")
        p.add_argument("--cache", help="cache folder for downloaded files")
    for p in (e, m, lv):
        p.add_argument("--continuous", action="store_true",
                       help="one uninterrupted run over the range instead of one run per live day")
        p.add_argument("--partitioned", action="store_true",
                       help="write one Parquet file per day under <out>/results/<table>/date=D/ (published layout)")
    rs.add_argument("--incomplete", action="append", default=[], metavar="REASON",
                    help="mark the days built in this run incomplete in daily_quality, with this reason (repeatable)")
    e.add_argument("--max-gap", type=float, default=30,
                   help="legacy data: a longer gap between polling cycles counts as lost coverage (seconds)")
    m.add_argument("--size", type=float, default=100, help="contracts per quote (default 100)")
    m.add_argument("--min-edge", type=float, default=0.0, help="quote only above this hedged edge, cents")
    m.add_argument("--min-ann", type=float, default=10.0, help="quote only above this annualized return, percent")
    m.add_argument("--min-rest", type=float, default=10.0, help="seconds a quote rests before a fill (his model)")
    lv.add_argument("--latency", type=int, nargs="+", default=list(maker_live.LATENCIES_MS),
                    help="round-trip latencies to run, ms (default 250 1000 5000)")
    lv.add_argument("--cancel-model", nargs="+", choices=maker_live.CANCEL_MODELS,
                    default=list(maker_live.CANCEL_MODELS), help="where unexplained size drops come from")
    lv.add_argument("--size", type=float, default=100, help="contracts per quote (default 100)")
    lv.add_argument("--min-edge", type=float, default=0.0, help="quote only above this hedged edge, cents")
    lv.add_argument("--min-ann", type=float, default=10.0, help="quote only above this annualized return, percent")
    lv.add_argument("--cap-pair", type=float, default=maker_live.CAP_PAIR, help="capital cap per pair, $")
    lv.add_argument("--cap-total", type=float, default=maker_live.CAP_TOTAL, help="capital cap in total, $")
    lv.add_argument("--reconcile-ms", type=int, default=maker_live.RECONCILE_MS,
                    help="how long a size drop waits for its trade before counting as a cancellation, ms")
    lv.add_argument("--no-baseline", action="store_true", help="skip running Vihaan's baseline alongside")
    f.add_argument("--date", help="day whose pairs and snapshot to check (default today, UTC)")
    f.add_argument("--live", action="store_true", help="fetch the venues' current records instead of the snapshot")
    rs.add_argument("--check", action="store_true",
                    help="build the tables unseeded in a temporary directory (not --out), run the episodes over "
                         "the same days and check the two agree")
    args = ap.parse_args(argv)
    return {"episodes": cmd_episodes, "maker-baseline": cmd_maker_baseline, "maker-live": cmd_maker_live,
            "fee-check": cmd_fee_check, "research": cmd_research}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
