"""CLI.

    python -m jobagent run --profile profile.yaml --out ./out [--db sqlite:///jobs.db]
    python -m jobagent status <key> applied --db ...        # move a job along its lifecycle
    python -m jobagent history <key> --db ...
    python -m jobagent summary --db ...                      # jobs per status + recent runs
    python -m jobagent import-csv out/tracker.csv --db ...
    python -m jobagent export-csv tracker.csv --db ...
    python -m jobagent worker --profile profile.yaml --db ... --at 09:00 --tz Asia/Kolkata [--once]
    python -m jobagent notify out/2026-12-20/digest.json [--dry-run]   # (re)send a digest to Telegram
    python -m jobagent serve --db ... [--port 8000]          # JSON API for the dashboard, /docs for OpenAPI

`run` and `worker` take --telegram to send the digest (and, for the worker, a give-up alert) to the chat
in $TELEGRAM_CHAT_ID through the bot in $TELEGRAM_BOT_TOKEN.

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


def _telegram(args):
    """The Telegram client when --telegram was given, else None; exits early if it is not configured."""
    if not getattr(args, "telegram", False):
        return None
    from jobagent.telegram import Telegram
    client = Telegram.from_env()
    if client is None:
        sys.exit("--telegram needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
    return client


def _deliver(client, digest: Path) -> str | None:
    """Send digest.json next to digest.md. Returns an error message instead of raising: the run itself worked."""
    from jobagent.telegram import TelegramError, send_digest
    try:
        n = send_digest(client, digest.with_suffix(".json"))
    except (TelegramError, OSError, ValueError) as err:
        logging.getLogger("jobagent.telegram").error("digest not delivered: %s", err)
        return str(err)
    print(f"telegram: sent {n} message(s)")
    return None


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
    r.add_argument("--telegram", action="store_true", help="send the digest to Telegram (see `notify`)")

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
    w.add_argument("--telegram", action="store_true",
                   help="send each digest, and an alert when a day's retries run out, to Telegram")
    w.add_argument("--once", action="store_true",
                   help="run if today's slot is due, then exit (for cron or Windows Task Scheduler)")

    n = sub.add_parser("notify", help="send a digest.json to Telegram, or print the message with --dry-run")
    n.add_argument("digest", type=Path, help="out/<date>/digest.json (digest.md is accepted too)")
    n.add_argument("--dry-run", action="store_true", help="print the message instead of sending it")

    v = sub.add_parser("serve", parents=[db], help="JSON API over the tracker for the web dashboard")
    v.add_argument("--host", default="127.0.0.1",
                   help="bind address (default 127.0.0.1; any other needs $JOBAGENT_API_TOKEN)")
    v.add_argument("--port", type=int, default=8000)
    v.add_argument("--origin", action="append", dest="origins",
                   help="browser origin allowed to call the API (repeatable; default the dashboard dev server)")
    v.add_argument("--web", type=Path, default=None,
                   help="built dashboard to serve at / (default web/dist of this checkout, when built)")
    v.add_argument("--no-web", action="store_true", help="serve the API only")

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if args.cmd == "notify":
        _notify(args)
        return

    if args.cmd == "run":
        from jobagent.llm import LLMChain
        from jobagent.pipeline import run
        client = _telegram(args)
        store = _store(args) if args.db else None
        try:
            digest = run(args.profile, args.out, chain=None if args.no_llm else LLMChain(),
                         tailor_at=args.tailor_at, limit=args.limit, tracker=store)
        finally:
            if store:
                store.close()
        print(f"digest: {digest}")
        if client and (err := _deliver(client, digest)):
            sys.exit(f"digest written, but not delivered to Telegram: {err}")
        return

    if args.cmd == "worker":
        _worker(args)
        return

    if args.cmd == "serve":
        if not args.db:
            sys.exit("give --db or set JOBAGENT_DB_URL")
        try:
            from jobagent.api import DEFAULT_ORIGINS, WEB_DIST, serve
        except ImportError:
            sys.exit('the API needs: pip install -e ".[db,api]"')
        web = None if args.no_web else args.web or (WEB_DIST if (WEB_DIST / "index.html").is_file() else None)
        if web is not None and not (web / "index.html").is_file():
            sys.exit(f"no built dashboard in {web}: run `npm ci && npm run build` in web/, or pass --no-web")
        print(f"dashboard: http://{args.host}:{args.port}/" if web else "API only (no built dashboard found)")
        serve(args.db, args.host, args.port, tuple(args.origins or DEFAULT_ORIGINS), web)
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
    client = _telegram(args)
    store = _store(args)

    def task():
        digest = run(args.profile, args.out, chain=None if args.no_llm else LLMChain(), tailor_at=args.tailor_at,
                     limit=args.limit, tracker=store)
        if client:
            _deliver(client, digest)  # a delivery failure is logged; it must not make the run retry

    alert = None
    if client:
        from jobagent.telegram import format_alert

        def alert(failures, error, next_slot):
            client.send(format_alert(failures, error, f"{next_slot:%Y-%m-%d %H:%M} {args.tz}"))

    worker = Worker(store, task, schedule, retries=args.retries, retry_delay=timedelta(minutes=args.retry_minutes),
                    alert=alert)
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


def _notify(args) -> None:
    import json

    from jobagent.telegram import Telegram, format_digest
    path = args.digest.with_suffix(".json")
    try:
        text = format_digest(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError) as err:
        sys.exit(f"cannot read {path}: {err}")
    if args.dry_run:
        if hasattr(sys.stdout, "reconfigure"):  # a Windows console is cp1252 and can't print ≥ or ⭐
            sys.stdout.reconfigure(encoding="utf-8")
        print(text)
        return
    client = Telegram.from_env()
    if client is None:
        sys.exit("notify needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (or use --dry-run)")
    if err := _deliver(client, path):
        sys.exit(f"not delivered: {err}")


if __name__ == "__main__":
    main()
