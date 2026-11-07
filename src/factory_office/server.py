"""HTTP collector and office: events in from the factories, state and a live stream out.

Standard library only (ThreadingHTTPServer). Every request opens its own SQLite connection, so
handlers share nothing but the database file.

Every data route needs the office token (``Authorization: Bearer <token>``); there is one.

  GET  /                                     the office page (it asks for the token)
  GET  /static/<file>                        the page's scripts and styles
  GET  /health                               {"ok": true}
  POST /events   {"events": [...]}           {"accepted": n, "duplicates": m}; an empty batch
                                             is how a factory checks its link
  GET  /state                                repos, every job, last seq
  GET  /events?after=&limit=&last=&repo=&job_id=   events in arrival order
  GET  /stream?after=SEQ                     Server-Sent Events, one per new event
  POST /wiki?repo=owner/name   tar.gz vault  {"notes": n}; stores it and queues the site build
  GET  /wiki                                 {"wikis": [status per repo], "url": wiki origin}
  POST /wiki/ticket  {"repo": "owner/name"}  {"url": a sign-in link to that wiki, valid 60 s}

The wikis are served by a second server on their own origin (another port), so a page of a
wiki can never read the office token the office page keeps in its storage:

  GET  /_auth?ticket=&next=/owner/name/      trades a ticket for a session cookie, redirects
  GET  /owner/name/<path>                    the built site (session cookie required)
  GET  /_assets/<path>                       files every site shares (mermaid), public
  GET  /                                     the list of wikis (session cookie required)
  GET  /health                               {"ok": true}
"""

from __future__ import annotations

import html
import json
import threading
import time
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from factory_office import store, wiki

MAX_BODY = 8 * 1024 * 1024
MAX_BATCH = 1000
STREAM_POLL_S = 1.0
STREAM_PING_S = 15.0
SENDER = "office-token"  # recorded per event; one token means no per-machine identity

_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}
# Quartz pages carry inline scripts and styles, and its graph view (Pixi.js) compiles shaders
# with new Function and loads textures from blobs. The wiki origin holds no secret but its
# HttpOnly session cookie, so all that is allowed there and nowhere else; every source stays
# this origin (ADR 0003).
_WIKI_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; "
    "connect-src 'self' data: blob:; worker-src 'self' blob:; frame-ancestors 'none'; "
    "base-uri 'self'; form-action 'none'; object-src 'none'"
)
_WIKI_TYPES = {
    **_TYPES,
    ".xml": "application/xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ico": "image/x-icon",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".mjs": "text/javascript; charset=utf-8",
}
SESSION_COOKIE = "factory_office_wiki"
_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def _web_files() -> dict[str, tuple[bytes, str]]:
    """The page's files, read once: published name -> (bytes, content type)."""
    files: dict[str, tuple[bytes, str]] = {}
    root = resources.files("factory_office") / "web"
    for entry in root.iterdir():
        suffix = Path(entry.name).suffix
        if entry.is_file() and suffix in _TYPES:
            files[entry.name] = (entry.read_bytes(), _TYPES[suffix])
    return files


class OfficeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        db_path: Path,
        quiet: bool = True,
        wikis: wiki.Wikis | None = None,
        wiki_url: str | None = None,
    ) -> None:
        self.db_path = db_path
        self.quiet = quiet
        self.wikis = wikis
        self.wiki_url = (wiki_url or "").rstrip("/") or None
        self.stopping = threading.Event()
        self.web = _web_files()
        conn = store.connect(db_path)  # create or migrate the schema before the first request
        try:
            store.office_token(conn)
        finally:
            conn.close()
        super().__init__(address, Handler)

    def server_close(self) -> None:
        self.stopping.set()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: OfficeServer
    server_version = "factory-office/0.4.0"

    # ------------------------------------------------------------ plumbing

    def _headers(self, status: HTTPStatus, ctype: str, length: int | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def _send(self, status: HTTPStatus, body: Any, extra: dict[str, str] | None = None) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(data))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: HTTPStatus, message: str, **extra: Any) -> None:
        headers = {"WWW-Authenticate": "Bearer"} if status == HTTPStatus.UNAUTHORIZED else None
        self._send(status, {"error": message, **extra}, headers)

    def _token(self) -> bool:
        """True when the caller sent the office token; otherwise answers 401 and returns False."""
        header = self.headers.get("Authorization", "")
        raw = header[7:].strip() if header.lower().startswith("bearer ") else ""
        conn = store.connect(self.server.db_path)
        try:
            ok = store.check_token(conn, raw)
        finally:
            conn.close()
        if not ok:
            self._error(HTTPStatus.UNAUTHORIZED, "missing or wrong office token")
        return ok

    def log_message(self, format: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(format, *args)

    # ------------------------------------------------------------ routes

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path == "/health":
            self._send(HTTPStatus.OK, {"ok": True})
        elif url.path == "/":
            self._static("index.html")
        elif url.path.startswith("/static/"):
            self._static(url.path[len("/static/") :])
        elif url.path == "/state":
            if self._token():
                conn = store.connect(self.server.db_path)
                try:
                    self._send(HTTPStatus.OK, store.state(conn))
                finally:
                    conn.close()
        elif url.path == "/events":
            if self._token():
                self._events(query)
        elif url.path == "/stream":
            if self._token():
                self._stream(query)
        elif url.path == "/wiki":
            if self._token():
                wikis = self.server.wikis
                self._send(
                    HTTPStatus.OK,
                    {"wikis": wikis.all() if wikis else [], "url": self.server.wiki_url},
                )
        else:
            self._error(HTTPStatus.NOT_FOUND, f"no route {url.path}")

    def _static(self, name: str) -> None:
        found = self.server.web.get(name)  # exact names only: no paths, no traversal
        if found is None:
            self._error(HTTPStatus.NOT_FOUND, f"no file {name}")
            return
        data, ctype = found
        self._headers(HTTPStatus.OK, ctype, len(data))
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", _CSP)
        self.end_headers()
        self.wfile.write(data)

    @staticmethod
    def _int(query: dict[str, list[str]], key: str, default: int) -> int:
        return int(query.get(key, [str(default)])[0])

    def _events(self, query: dict[str, list[str]]) -> None:
        try:
            after = self._int(query, "after", 0)
            limit = self._int(query, "limit", 500)
            last = self._int(query, "last", 0)
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "'after', 'limit' and 'last' must be integers")
            return
        repo = query.get("repo", [None])[0]
        job_id = query.get("job_id", [None])[0]
        conn = store.connect(self.server.db_path)
        try:
            if last > 0:
                rows = store.last_events(conn, last, repo, job_id)
            else:
                rows = store.events_after(conn, after, limit, repo, job_id)
            self._send(HTTPStatus.OK, {"events": rows})
        finally:
            conn.close()

    def _stream(self, query: dict[str, list[str]]) -> None:
        """One SSE message per new event: the event plus its job's and repo's new state."""
        try:
            after = self._int(query, "after", 0)
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "'after' must be an integer")
            return
        if "Last-Event-ID" in self.headers:
            try:
                after = max(after, int(self.headers["Last-Event-ID"]))
            except ValueError:
                pass
        self._headers(HTTPStatus.OK, "text/event-stream; charset=utf-8")
        self.end_headers()
        conn = store.connect(self.server.db_path)
        quiet_since = time.monotonic()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while not self.server.stopping.is_set():
                rows = store.events_after(conn, after, 200)
                for row in rows:
                    payload = {
                        "event": row,
                        "job": store.job_state(conn, row["repo"], row["job_id"]),
                        "repos": store.repo_state(conn, row["repo"]),
                    }
                    message = (
                        f"id: {row['seq']}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    )
                    self.wfile.write(message.encode("utf-8"))
                    after = row["seq"]
                if rows:
                    quiet_since = time.monotonic()
                elif time.monotonic() - quiet_since >= STREAM_PING_S:
                    self.wfile.write(b": ping\n\n")
                    quiet_since = time.monotonic()
                self.wfile.flush()
                self.server.stopping.wait(STREAM_POLL_S)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            conn.close()

    def _read_body(self, limit: int) -> bytes | None:
        """The request body, or None after answering 411/400/413."""
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            self._error(HTTPStatus.LENGTH_REQUIRED, "Content-Length is required")
            return None
        try:
            length = int(length_header)
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "invalid Content-Length")
            return None
        if length < 0 or length > limit:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, f"body over {limit} bytes")
            return None
        return self.rfile.read(length)

    def do_POST(self) -> None:
        url = urlsplit(self.path)
        if url.path not in ("/events", "/wiki", "/wiki/ticket"):
            self._error(HTTPStatus.NOT_FOUND, f"no route {self.path}")
            return
        if not self._token():
            return
        if url.path == "/wiki":
            self._wiki_upload(parse_qs(url.query))
            return
        if url.path == "/wiki/ticket":
            self._wiki_ticket()
            return
        raw = self._read_body(MAX_BODY)
        if raw is None:
            return
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._error(HTTPStatus.BAD_REQUEST, "body is not valid JSON")
            return
        batch = body.get("events") if isinstance(body, dict) else None
        if not isinstance(batch, list):
            self._error(HTTPStatus.BAD_REQUEST, 'body must be {"events": [...]}')
            return
        if len(batch) > MAX_BATCH:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, f"more than {MAX_BATCH} events")
            return
        conn = store.connect(self.server.db_path)
        try:
            result = store.ingest(conn, batch, SENDER)
        except store.InvalidEvent as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc), index=exc.index)
            return
        finally:
            conn.close()
        self._send(HTTPStatus.OK, {"accepted": result.accepted, "duplicates": result.duplicates})

    def _wiki_upload(self, query: dict[str, list[str]]) -> None:
        wikis = self.server.wikis
        if wikis is None:
            self._error(HTTPStatus.NOT_FOUND, "this office does not keep wikis")
            return
        repo = query.get("repo", [""])[0]
        if not wiki.valid_repo(repo):
            self._error(HTTPStatus.BAD_REQUEST, "'repo' must be owner/name")
            return
        data = self._read_body(wiki.MAX_UPLOAD)
        if data is None:
            return
        try:
            notes = wikis.receive(repo, data)
        except wiki.UnsafeArchive as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        self._send(HTTPStatus.ACCEPTED, {"notes": notes})

    def _wiki_ticket(self) -> None:
        if self.server.wikis is None or not self.server.wiki_url:
            self._error(HTTPStatus.NOT_FOUND, "this office does not serve wikis")
            return
        raw = self._read_body(4096)
        if raw is None:
            return
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = None
        repo = body.get("repo") if isinstance(body, dict) else None
        if not isinstance(repo, str) or not wiki.valid_repo(repo):
            self._error(HTTPStatus.BAD_REQUEST, 'body must be {"repo": "owner/name"}')
            return
        conn = store.connect(self.server.db_path)
        try:
            token = store.office_token(conn)
        finally:
            conn.close()
        next_path = f"/{repo}/"
        ticket = wiki.make_ticket(token, next_path)
        query = urlencode({"ticket": ticket, "next": next_path})
        self._send(HTTPStatus.OK, {"url": f"{self.server.wiki_url}/_auth?{query}"})


# ---------------------------------------------------------------- the wiki origin


class WikiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        db_path: Path,
        wikis: wiki.Wikis,
        quiet: bool = True,
        assets: Path | None = None,
    ) -> None:
        self.db_path = db_path
        self.wikis = wikis
        self.assets = assets.resolve() if assets else None  # /_assets/: mermaid for every site
        self.quiet = quiet
        self.secure = False  # set when served over https (adds Secure to the cookie)
        super().__init__(address, WikiHandler)


_PAGE = (
    "<!doctype html><html lang=en><meta charset=utf-8><title>{title}</title>"
    '<body style="font:16px system-ui;background:#1a1724;color:#efe9dc;padding:2rem">'
    "<h1>{title}</h1>{body}</body></html>"
)


class WikiHandler(BaseHTTPRequestHandler):
    server: WikiServer
    server_version = "factory-office-wiki/0.4.0"

    def log_message(self, format: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(format, *args)

    def _token(self) -> str:
        conn = store.connect(self.server.db_path)
        try:
            return store.office_token(conn)
        finally:
            conn.close()

    def _page(self, status: HTTPStatus, title: str, body: str) -> None:
        data = _PAGE.format(title=html.escape(title), body=body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", _WIKI_CSP)
        self.end_headers()
        self.wfile.write(data)

    def _session_ok(self) -> bool:
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        morsel = jar.get(SESSION_COOKIE)
        return morsel is not None and wiki.check_session(self._token(), morsel.value)

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path == "/health":
            data = b'{"ok": true}'
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if url.path == "/_auth":
            self._auth(parse_qs(url.query))
            return
        if url.path.startswith("/_assets/"):
            self._asset(unquote(url.path[len("/_assets/") :]))
            return
        if not self._session_ok():
            self._page(
                HTTPStatus.UNAUTHORIZED,
                "Open this wiki from the office",
                "<p>Click the whiteboard in the repository's room in the factory office.</p>",
            )
            return
        parts = [p for p in unquote(url.path).split("/") if p]
        if len(parts) < 2:
            self._index()
            return
        repo, rel = "/".join(parts[:2]), "/".join(parts[2:])
        if not wiki.valid_repo(repo):
            self._page(HTTPStatus.NOT_FOUND, "Not found", "")
            return
        if len(parts) == 2 and not url.path.endswith("/"):
            self._redirect(f"/{repo}/")
            return
        path = self.server.wikis.site_file(repo, rel + ("/" if url.path.endswith("/") else ""))
        if path is None:
            self._missing(repo)
            return
        self._file(path)

    def _asset(self, rel: str) -> None:
        """Shared, public files the sites load (mermaid): no session needed."""
        root = self.server.assets
        parts = [p for p in rel.split("/") if p]
        if root is None or not parts or any(p in (".", "..") or "\\" in p for p in parts):
            self._page(HTTPStatus.NOT_FOUND, "Not found", "")
            return
        path = root.joinpath(*parts).resolve()
        if not path.is_file() or root not in path.parents:
            self._page(HTTPStatus.NOT_FOUND, "Not found", "")
            return
        self._file(path)

    def _auth(self, query: dict[str, list[str]]) -> None:
        ticket = query.get("ticket", [""])[0]
        next_path = query.get("next", [""])[0]
        parts = [p for p in next_path.split("/") if p]
        well_formed = (
            next_path.startswith("/")
            and len(parts) == 2
            and wiki.valid_repo("/".join(parts))
            and next_path == f"/{'/'.join(parts)}/"
        )
        token = self._token()
        if not well_formed or not wiki.check_ticket(token, ticket, next_path):
            self._page(
                HTTPStatus.UNAUTHORIZED,
                "This link has expired",
                "<p>Open the wiki again from the whiteboard in the office.</p>",
            )
            return
        cookie = (
            f"{SESSION_COOKIE}={wiki.make_session(token)}; Path=/; HttpOnly; SameSite=Lax; "
            f"Max-Age={wiki.SESSION_S}" + ("; Secure" if self.server.secure else "")
        )
        self._redirect(next_path, cookie)

    def _redirect(self, location: str, cookie: str | None = None) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _index(self) -> None:
        items = "".join(
            f'<li><a href="/{html.escape(w["repo"])}/" style="color:#e9c46a">'
            f"{html.escape(w['repo'])}</a></li>"
            for w in self.server.wikis.all()
            if w["built"]
        )
        self._page(HTTPStatus.OK, "Wikis", f"<ul>{items}</ul>" if items else "<p>No wikis yet.</p>")

    def _missing(self, repo: str) -> None:
        not_found = self.server.wikis.site_file(repo, "404.html")
        if not_found is not None:
            self._file(not_found, HTTPStatus.NOT_FOUND)
            return
        status = self.server.wikis.status(repo)
        detail = (
            f"<pre>{html.escape(str(status['error']))}</pre>"
            if status.get("error")
            else "<p>It is being built, or nothing has been published yet.</p>"
        )
        self._page(HTTPStatus.NOT_FOUND, f"No wiki for {repo} yet", detail)

    def _file(self, path: Path, status: HTTPStatus = HTTPStatus.OK) -> None:
        ctype = _WIKI_TYPES.get(path.suffix.lower(), "application/octet-stream")
        data = path.read_bytes()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", _WIKI_CSP)
        self.end_headers()
        self.wfile.write(data)


def make_server(
    db_path: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    wikis: wiki.Wikis | None = None,
    wiki_url: str | None = None,
) -> OfficeServer:
    return OfficeServer((host, port), db_path, wikis=wikis, wiki_url=wiki_url)


def make_wiki_server(
    db_path: Path,
    wikis: wiki.Wikis,
    host: str = "127.0.0.1",
    port: int = 8766,
    assets: Path | None = None,
) -> WikiServer:
    return WikiServer((host, port), db_path, wikis, assets=assets)
