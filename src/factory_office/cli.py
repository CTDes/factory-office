"""factory-office: serve the collector, manage machine tokens, and read the office from a shell."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sqlite3
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from factory_office import server, store, wiki

DB_ENV = "FACTORY_OFFICE_DB"
WIKI_DIR_ENV = "FACTORY_OFFICE_WIKI_DIR"
QUARTZ_ENV = "FACTORY_OFFICE_QUARTZ"
WIKI_URL_ENV = "FACTORY_OFFICE_WIKI_URL"
WIKI_ASSETS_ENV = "FACTORY_OFFICE_WIKI_ASSETS"
FINISHED = ("done", "rejected")
STAGE_ORDER = (
    "intake",
    "needs-info",
    "build",
    "gate",
    "review",
    "merging",
    "ready",
    "needs-human",
    "building",
    "final-gate",
    "final-review",
    "final-build",
)


def default_db() -> Path:
    env = os.environ.get(DB_ENV, "").strip()
    if env:
        return Path(env).expanduser()
    base = Path(os.environ.get("XDG_DATA_HOME", "~/.local/share")).expanduser()
    return base / "factory-office" / "office.db"


# ---------------------------------------------------------------- formatting


def local_time(ts: str) -> str:
    try:
        return dt.datetime.fromtimestamp(store.parse_ts(ts)).strftime("%m-%d %H:%M:%S")
    except ValueError:
        return ts


def format_event(e: dict[str, Any]) -> str:
    return (
        f"{local_time(e['ts'])}  {e['repo']:<28}  {e['job_id'][:36]:<36}  "
        f"{e['from']} → {e['to']:<12}  {e['reason']}"
    )


def _rank(stage: str) -> int:
    return STAGE_ORDER.index(stage) if stage in STAGE_ORDER else len(STAGE_ORDER)


def format_state(snapshot: dict[str, Any], show_all: bool = False) -> str:
    lines: list[str] = []
    by_repo: dict[str, list[dict[str, Any]]] = {}
    for job in snapshot["jobs"]:
        by_repo.setdefault(job["repo"], []).append(job)
    seen: dict[str, list[str]] = {}
    for r in snapshot["repos"]:
        seen.setdefault(r["repo"], []).append(f"{r['machine']} · {local_time(r['last_seen'])}")
    for repo in sorted(set(by_repo) | set(seen)):
        jobs = by_repo.get(repo, [])
        counts = Counter(j["stage"] for j in jobs)
        live = [j for j in jobs if show_all or j["stage"] not in FINISHED]
        finished = ", ".join(f"{counts[s]} {s}" for s in FINISHED if counts[s])
        lines.append(f"{repo}  ({'; '.join(seen.get(repo, []))})")
        lines.append(f"  {len(live)} active" + (f" · {finished}" if finished else ""))
        for j in sorted(live, key=lambda j: (_rank(j["stage"]), j["job_id"])):
            snap = j.get("job") or {}
            extra = []
            if snap.get("round"):
                extra.append(f"round {snap['round']}")
            if snap.get("risk"):
                extra.append(str(snap["risk"]))
            if snap.get("pr"):
                extra.append(f"PR #{snap['pr']}")
            title = snap.get("title") or ""
            detail = " · ".join(extra)
            lines.append(f"  {j['stage']:<12} {j['job_id'][:40]:<40} {detail:<24} {title}".rstrip())
        lines.append("")
    return "\n".join(lines).rstrip() or "no events yet"


# ---------------------------------------------------------------- commands


def _with_db(db: Path, fn: Callable[[sqlite3.Connection], int]) -> int:
    conn = store.connect(db)
    try:
        return fn(conn)
    finally:
        conn.close()


def wiki_settings(args: argparse.Namespace) -> tuple[Path, Path | None, str]:
    """Where wikis live, the Quartz checkout (if any) and the wiki origin browsers open."""
    folder = Path(args.wiki_dir or os.environ.get(WIKI_DIR_ENV, "") or args.db.parent / "wiki")
    quartz_text = args.quartz or os.environ.get(QUARTZ_ENV, "")
    quartz = Path(quartz_text).expanduser() if quartz_text else None
    browser_host = "127.0.0.1" if args.host in ("0.0.0.0", "", "::") else args.host
    url = (
        args.wiki_url
        or os.environ.get(WIKI_URL_ENV, "")
        or f"http://{browser_host}:{args.wiki_port}"
    )
    return folder.expanduser(), quartz, url.rstrip("/")


def cmd_serve(args: argparse.Namespace) -> int:
    wikis: wiki.Wikis | None = None
    wiki_srv: server.WikiServer | None = None
    wiki_url: str | None = None
    if not args.no_wiki:
        folder, quartz, wiki_url = wiki_settings(args)
        wikis = wiki.Wikis(folder, wiki.quartz_builder(quartz, wiki_url) if quartz else None)
        assets_text = args.wiki_assets or os.environ.get(WIKI_ASSETS_ENV, "")
        assets = Path(assets_text).expanduser() if assets_text else None
        wiki_srv = server.make_wiki_server(args.db, wikis, args.host, args.wiki_port, assets)
        wiki_srv.quiet = not args.verbose
        wiki_srv.secure = wiki_url.startswith("https://")
        threading.Thread(target=wiki_srv.serve_forever, name="wiki-server", daemon=True).start()
    srv = server.OfficeServer(
        (args.host, args.port), args.db, quiet=not args.verbose, wikis=wikis, wiki_url=wiki_url
    )
    host, port = srv.server_address[:2]
    print(f"factory-office: office at http://{host!s}:{port}/ · db {args.db}", flush=True)
    if wiki_srv is not None and wikis is not None:
        builder = "Quartz" if wikis.builder else "no site builder (set --quartz)"
        print(f"factory-office: wikis at {wiki_url}/ · {wikis.root} · {builder}", flush=True)
    print("factory-office: show the office token with: factory-office token", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if wiki_srv is not None:
            wiki_srv.shutdown()
            wiki_srv.server_close()
    return 0


def cmd_token(args: argparse.Namespace) -> int:
    def run(conn: sqlite3.Connection) -> int:
        if args.rotate:
            print(store.rotate_token(conn))
            print(
                "Rotated. Every linked repository must link again: factory-job office link <token>",
                file=sys.stderr,
            )
            return 0
        print(store.office_token(conn))
        return 0

    return _with_db(args.db, run)


def cmd_state(args: argparse.Namespace) -> int:
    return _with_db(args.db, lambda conn: _print(format_state(store.state(conn), args.all)))


def _print(text: str) -> int:
    print(text)
    return 0


def cmd_tail(args: argparse.Namespace) -> int:
    def run(conn: sqlite3.Connection) -> int:
        last = 0
        for e in store.last_events(conn, args.lines, args.repo):
            print(format_event(e))
            last = e["seq"]
        if not args.follow:
            return 0
        if last == 0:
            row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()
            last = int(row[0])
        try:
            while True:
                for e in store.events_after(conn, last, 500, args.repo):
                    print(format_event(e), flush=True)
                    last = e["seq"]
                time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0

    return _with_db(args.db, run)


# ---------------------------------------------------------------- entry point


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="factory-office", description="Collector and office view for software-factory events"
    )
    p.add_argument(
        "--db", type=Path, default=None, help=f"SQLite file (default: ${DB_ENV} or ~/.local/share)"
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the collector")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--verbose", action="store_true", help="log every request")
    s.add_argument("--wiki-port", type=int, default=8766, help="port of the wiki origin")
    s.add_argument("--no-wiki", action="store_true", help="do not accept or serve wikis")
    s.add_argument(
        "--wiki-url", help=f"wiki origin as browsers reach it (${WIKI_URL_ENV}; default host+port)"
    )
    s.add_argument("--wiki-dir", help=f"where wikis are kept (${WIKI_DIR_ENV}; default next to db)")
    s.add_argument("--quartz", help=f"Quartz checkout that builds the sites (${QUARTZ_ENV})")
    s.add_argument(
        "--wiki-assets", help=f"files served at /_assets/ on the wiki origin (${WIKI_ASSETS_ENV})"
    )
    s.set_defaults(fn=cmd_serve)

    t = sub.add_parser("token", help="print the office token (factories link with it)")
    t.add_argument("--rotate", action="store_true", help="replace it; every repo links again")
    t.set_defaults(fn=cmd_token)

    st = sub.add_parser("state", help="latest state of every repo and job")
    st.add_argument("--all", action="store_true", help="include done and rejected jobs")
    st.set_defaults(fn=cmd_state)

    tl = sub.add_parser("tail", help="recent events, like events.log for every repo")
    tl.add_argument("-n", "--lines", type=int, default=20)
    tl.add_argument("-f", "--follow", action="store_true")
    tl.add_argument("--repo")
    tl.add_argument("--interval", type=float, default=1.0, help=argparse.SUPPRESS)
    tl.set_defaults(fn=cmd_tail)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.db is None:
        args.db = default_db()
    result: int = args.fn(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
