"""CLI.

    python -m jobagent run --profile profile.yaml --out ./out [--db sqlite:///jobs.db]
    python -m jobagent status <key> applied --db ...        # move a job along its lifecycle
    python -m jobagent history <key> --db ...
    python -m jobagent summary --db ...                      # jobs per status + recent runs
    python -m jobagent import-csv out/tracker.csv --db ...
    python -m jobagent export-csv tracker.csv --db ...
    python -m jobagent worker --profile profile.yaml --db ... --at 09:00 --tz Asia/Kolkata [--once]

--db takes a SQLite path or URL, or a postgresql:// URL; it defaults to $JOBAGENT_DB_URL.
Without either, `run` keeps using out/tracker.csv as before.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path


def _store(args):
    if not args.db:
        sys.exit("give --db or set JOBAGENT_DB_URL")
    try:
        from jobagent.store import Store
    except ImportError:
        sys.exit('the database store needs: pip install -e ".[db]"')
    return Store(args.db)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="jobagent")
    db = argparse.ArgumentParser(add_help=False)
    db.add_argument("--db", default=os.environ.get("JOBAGENT_DB_URL"),
                    help="SQLite path/URL or postgresql:// URL (default: $JOBAGENT_DB_URL)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", parents=[db], help="discover, score, tailor and write today's digest")
    r.add_argument("--profile", type=Path, required=True)
    r.add_argument("--out", type=Path, default=Path("out"))
    r.add_argument("--no-llm", action="store_true", help="deterministic tailoring only")
    r.add_argument("--tailor-at", type=float, default=70)
    r.add_argument("--limit", type=int, default=30)

    s = sub.add_parser("status", parents=[db], help="set a job's status, e.g. applied or interviewing")
    s.add_argument("key", help="job key from the tracker (6+ characters)")
    s.add_argument("status")
    s.add_argument("--note", default="")
    s.add_argument("--force", action="store_true", help="allow a jump the lifecycle doesn't (e.g. rejected -> applied)")

    h = sub.add_parser("history", parents=[db], help="every status a job has had")
    h.add_argument("key")
    sub.add_parser("summary", parents=[db], help="jobs per status and the last runs")
    i = sub.add_parser("import-csv", parents=[db], help="load an existing tracker.csv")
    i.add_argument("csv", type=Path)
    e = sub.add_parser("export-csv", parents=[db], help="write the tracker.csv columns from the database")
    e.add_argument("csv", type=Path)

    w = sub.add_parser("worker", parents=[db], help="run the pipeline every day at a set local time")
    w.add_argument("--profile", type=Path, required=True)
    w.add_argument("--out", type=Path, default=Path("out"))
    w.add_argument("--no-llm", action="store_true")
    w.add_argument("--tailor-at", type=float, default=70)
    w.add_argument("--limit", type=int, default=30)
    w.add_argument("--at", default="09:00", help="local time of the daily run, HH:MM (default 09:00)")
    w.add_argument("--tz", default="Asia/Kolkata", help="IANA time zone for --at (default Asia/Kolkata)")
    w.add_argument("--retries", type=int, default=2, help="retries after a failed run, per day (default 2)")
    w.add_argument("--retry-minutes", type=float, default=15)
    w.add_argument("--once", action="store_true",
                   help="run if today's slot is due, then exit (for cron or Windows Task Scheduler)")

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if args.cmd == "run":
        from jobagent.llm import LLMChain
        from jobagent.pipeline import run
        store = _store(args) if args.db else None
        try:
            digest = run(args.profile, args.out, chain=None if args.no_llm else LLMChain(),
                         tailor_at=args.tailor_at, limit=args.limit, tracker=store)
        finally:
            if store:
                store.close()
        print(f"digest: {digest}")
        return

    if args.cmd == "worker":
        _worker(args)
        return

    store = _store(args)
    from jobagent.store import StatusError
    try:
        if args.cmd == "status":
            job = store.set_status(args.key, args.status, args.note, args.force)
            print(f"{job['key']} {job['company']} · {job['title']}: {job['previous']} -> {job['status']}")
        elif args.cmd == "history":
            for ev in store.history(args.key):
                print(f"{ev['at']:%Y-%m-%d %H:%M}  {ev['status']:<14} {ev['note']}")
        elif args.cmd == "summary":
            counts = store.counts()
            for status, n in counts.most_common():
                print(f"{status:<18} {n}")
            print(f"{'total':<18} {sum(counts.values())}")
            for run_ in store.runs(5):
                when = f"run {run_['started_at']:%Y-%m-%d %H:%M} UTC ({run_['trigger']})"
                if run_["status"] != "ok":
                    print(f"{when}: FAILED {run_['error']}")
                    continue
                print(f"{when}: fetched {run_['fetched']}, relevant & new {run_['relevant']}, "
                      f"tailored {run_['tailored']} ({run_['sources']})")
        elif args.cmd == "import-csv":
            print(store.import_csv(args.csv))
        elif args.cmd == "export-csv":
            print(f"{store.export_csv(args.csv)} jobs -> {args.csv}")
    except StatusError as err:
        sys.exit(str(err))
    finally:
        store.close()


def _worker(args) -> None:
    import time
    from datetime import timedelta

    from jobagent.llm import LLMChain
    from jobagent.pipeline import run
    from jobagent.worker import Schedule, Worker

    if not args.db:
        sys.exit("the worker keeps its schedule in the database: give --db or set JOBAGENT_DB_URL")
    schedule = Schedule.parse(args.at, args.tz)
    store = _store(args)

    def task():
        run(args.profile, args.out, chain=None if args.no_llm else LLMChain(), tailor_at=args.tailor_at,
            limit=args.limit, tracker=store)

    worker = Worker(store, task, schedule, retries=args.retries, retry_delay=timedelta(minutes=args.retry_minutes))
    try:
        if args.once:
            outcome, wait = worker.tick()
            print(f"{outcome}; next check in {str(wait).split('.')[0]}")
            if outcome == "failed":
                sys.exit(1)
        else:
            print(f"worker: daily at {args.at} {args.tz}; Ctrl+C to stop")
            worker.serve(time.sleep)
    except KeyboardInterrupt:
        print("worker stopped")
    finally:
        store.close()


if __name__ == "__main__":
    main()
