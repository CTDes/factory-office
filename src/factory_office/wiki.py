"""Project wikis: the vault each repository uploads, the site built from it, and wiki sign-in.

A factory sends its vault (software-factory's `factory-job vault`, see its DESIGN.md · Wiki
publishing) as a tar.gz of markdown notes. The office keeps one folder per repository:

    <wiki dir>/<owner>/<name>/
      content/      the last vault received (only .md files and the vault marker)
      site/         the site built from it (Quartz), served by the wiki server
      status.json   uploaded_at, notes, built_at, error

Uploads replace `content/` and queue a build; one worker thread builds one repository at a time
and always from the latest content, then swaps `site/` in whole. The builder is a function, so
tests (and an office without Quartz) can use another one.

Sign-in to the wiki origin is stateless and derived from the office token: the office page asks
for a ticket (valid 60 s, bound to the page it opens) and the wiki server trades it for a session
cookie (12 h). Rotating the office token invalidates both.

Standard library only; this module knows files and processes, not HTTP or SQLite.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

MAX_UPLOAD = 20 * 1024 * 1024  # compressed body
MAX_UNPACKED = 64 * 1024 * 1024
MAX_FILES = 5000
MARKER = ".factory-vault"
TICKET_S = 60
SESSION_S = 12 * 3600
BUILD_TIMEOUT_S = 300

_PART = r"[A-Za-z0-9_.-]{1,100}"
REPO_RE = re.compile(rf"^{_PART}/{_PART}$")

# (repository, content folder, empty output folder); raises on failure
Builder = Callable[[str, Path, Path], None]


class UnsafeArchive(ValueError):
    """The upload is not a vault this office will store."""


class BuildError(RuntimeError):
    pass


def valid_repo(repo: str) -> bool:
    return bool(REPO_RE.match(repo)) and not any(p in (".", "..") for p in repo.split("/"))


# ---------------------------------------------------------------- unpacking


def _member_path(name: str) -> PurePosixPath:
    # Check the raw name: PurePosixPath would quietly drop "." and empty parts.
    if (
        not name
        or "\\" in name
        or name.startswith("/")
        or any(p in ("", ".", "..") for p in name.split("/"))
    ):
        raise UnsafeArchive(f"unsafe path in archive: {name!r}")
    path = PurePosixPath(name)
    if len(path.parts) > 12:
        raise UnsafeArchive(f"path too deep: {name!r}")
    if path.suffix != ".md" and path.name != MARKER:
        raise UnsafeArchive(f"only markdown notes are accepted: {name!r}")
    return path


def unpack(data: bytes, dest: Path) -> int:
    """Extract a vault into the empty folder ``dest``. Returns the number of notes."""
    try:
        tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise UnsafeArchive(f"not a tar.gz archive: {exc}") from exc
    files = total = notes = 0
    with tar:
        try:
            for member in tar:
                if member.isdir():
                    continue
                if not member.isfile():
                    raise UnsafeArchive(f"only regular files are accepted: {member.name!r}")
                rel = _member_path(member.name)
                files += 1
                total += member.size
                if files > MAX_FILES or total > MAX_UNPACKED:
                    raise UnsafeArchive("archive too large")
                source = tar.extractfile(member)
                if source is None:
                    raise UnsafeArchive(f"unreadable member: {member.name!r}")
                target = dest.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read(member.size + 1)[: member.size])
                notes += rel.suffix == ".md"
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise UnsafeArchive(f"broken archive: {exc}") from exc
    if notes == 0:
        raise UnsafeArchive("the archive holds no notes")
    return notes


# ---------------------------------------------------------------- builders


def quartz_builder(
    quartz_dir: Path, wiki_url: str = "", timeout_s: int = BUILD_TIMEOUT_S
) -> Builder:
    """Build with a Quartz checkout (its node_modules installed) at ``quartz_dir``.

    The office's quartz.config.ts reads the page title and base URL from the environment.
    """
    host = re.sub(r"^https?://", "", wiki_url).rstrip("/") or "localhost"

    def build(repo: str, content: Path, out: Path) -> None:
        cmd = [
            "node",
            str(quartz_dir / "quartz" / "bootstrap-cli.mjs"),
            "build",
            "--directory",
            str(content),
            "--output",
            str(out),
        ]
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", "/tmp"),
            "QUARTZ_TITLE": repo,
            "QUARTZ_BASE_URL": f"{host}/{repo}",
        }
        try:
            proc = subprocess.run(
                cmd, cwd=quartz_dir, env=env, capture_output=True, text=True, timeout=timeout_s
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BuildError(f"quartz did not run: {exc}") from exc
        if proc.returncode != 0:
            tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-20:])
            raise BuildError(f"quartz exited with {proc.returncode}:\n{tail}")

    return build


# ---------------------------------------------------------------- the wikis


class Wikis:
    """Every repository's wiki under ``root``. Thread-safe; one build at a time."""

    def __init__(self, root: Path, builder: Builder | None) -> None:
        self.root = root
        self.builder = builder
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._queue: list[str] = []
        self._building: str | None = None
        self._worker: threading.Thread | None = None

    def folder(self, repo: str) -> Path:
        if not valid_repo(repo):
            raise ValueError(f"invalid repository name: {repo!r}")
        return self.root / repo

    # -- status

    def _status_path(self, repo: str) -> Path:
        return self.folder(repo) / "status.json"

    def status(self, repo: str) -> dict[str, Any]:
        try:
            data: dict[str, Any] = json.loads(self._status_path(repo).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        with self._lock:
            data["building"] = self._building == repo or repo in self._queue
        data["repo"] = repo
        data["built"] = (self.folder(repo) / "site" / "index.html").is_file()
        return data

    def _update_status(self, repo: str, **changes: Any) -> None:
        path = self._status_path(repo)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.update(changes)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)

    def all(self) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        repos = [
            f"{owner.name}/{name.name}"
            for owner in sorted(self.root.iterdir())
            if owner.is_dir()
            for name in sorted(owner.iterdir())
            if name.is_dir() and valid_repo(f"{owner.name}/{name.name}")
        ]
        return [self.status(r) for r in repos]

    # -- upload

    def receive(self, repo: str, data: bytes) -> int:
        """Store a vault for ``repo`` and queue its build. Returns the number of notes."""
        folder = self.folder(repo)
        folder.mkdir(parents=True, exist_ok=True)
        incoming = folder / "content.new"
        shutil.rmtree(incoming, ignore_errors=True)
        incoming.mkdir()
        try:
            notes = unpack(data, incoming)
        except BaseException:
            shutil.rmtree(incoming, ignore_errors=True)
            raise
        with self._lock:  # never swap content while the worker copies it
            old = folder / "content.old"
            shutil.rmtree(old, ignore_errors=True)
            if (folder / "content").exists():
                (folder / "content").rename(old)
            incoming.rename(folder / "content")
            shutil.rmtree(old, ignore_errors=True)
        self._update_status(repo, uploaded_at=time.time(), notes=notes)
        self.queue(repo)
        return notes

    # -- building

    def queue(self, repo: str) -> None:
        with self._lock:
            if repo not in self._queue:
                self._queue.append(repo)
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name="wiki-builder", daemon=True)
                self._worker.start()
            self._wake.notify_all()

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """For tests and shutdown: wait until nothing is queued or building."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while self._queue or self._building:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._wake.wait(left)
        return True

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._worker = None
                    self._wake.notify_all()
                    return
                repo = self._queue.pop(0)
                folder = self.folder(repo)
                if not (folder / "content").is_dir():
                    continue
                self._building = repo
                work = folder / "build"
                shutil.rmtree(work, ignore_errors=True)
                work.mkdir(parents=True)
                shutil.copytree(folder / "content", work / "content")
            try:
                self._build(repo, folder, work)
            finally:
                shutil.rmtree(work, ignore_errors=True)
                with self._lock:
                    self._building = None
                    self._wake.notify_all()

    def _build(self, repo: str, folder: Path, work: Path) -> None:
        if self.builder is None:
            self._update_status(
                repo, error="this office has no site builder (Quartz) configured", built_at=None
            )
            return
        out = work / "site"
        out.mkdir()
        started = time.time()
        try:
            self.builder(repo, work / "content", out)
            if not (out / "index.html").is_file():
                raise BuildError("the builder produced no index.html")
        except Exception as exc:
            self._update_status(repo, error=str(exc)[-2000:], failed_at=time.time())
            return
        old = folder / "site.old"
        shutil.rmtree(old, ignore_errors=True)
        if (folder / "site").exists():
            (folder / "site").rename(old)
        out.rename(folder / "site")
        shutil.rmtree(old, ignore_errors=True)
        self._update_status(
            repo, built_at=time.time(), build_s=round(time.time() - started, 2), error=None
        )

    # -- serving

    def site_file(self, repo: str, rel: str) -> Path | None:
        """The built file for a URL path in the site, Quartz style (x → x.html, x/ → index)."""
        if not valid_repo(repo):
            return None
        site = (self.folder(repo) / "site").resolve()
        parts = [p for p in rel.split("/") if p]
        if any(p in (".", "..") or "\\" in p for p in parts):
            return None
        base = site.joinpath(*parts)
        candidates = [base / "index.html"] if rel.endswith("/") or not parts else []
        candidates += [base, base.with_name(base.name + ".html"), base / "index.html"]
        for c in candidates:
            try:
                resolved = c.resolve()
            except OSError:
                continue
            if resolved.is_file() and (resolved == site or site in resolved.parents):
                return resolved
        return None


# ---------------------------------------------------------------- sign-in to the wiki origin


def _sig(token: str, message: str) -> str:
    key = hashlib.sha256(("factory-office wiki\0" + token).encode()).digest()
    return hmac.new(key, message.encode(), hashlib.sha256).hexdigest()


def make_ticket(token: str, next_path: str, now: float | None = None) -> str:
    exp = int(now if now is not None else time.time()) + TICKET_S
    return f"{exp}.{_sig(token, f'ticket:{exp}:{next_path}')}"


def make_session(token: str, now: float | None = None) -> str:
    exp = int(now if now is not None else time.time()) + SESSION_S
    return f"{exp}.{_sig(token, f'session:{exp}')}"


def _check(token: str, value: str, message_for: Callable[[int], str], now: float | None) -> bool:
    exp_text, _, sig = (value or "").partition(".")
    if not exp_text.isdigit() or not sig:
        return False
    exp = int(exp_text)
    if exp < (now if now is not None else time.time()):
        return False
    return hmac.compare_digest(sig, _sig(token, message_for(exp)))


def check_ticket(token: str, ticket: str, next_path: str, now: float | None = None) -> bool:
    return _check(token, ticket, lambda exp: f"ticket:{exp}:{next_path}", now)


def check_session(token: str, value: str, now: float | None = None) -> bool:
    return _check(token, value, lambda exp: f"session:{exp}", now)
