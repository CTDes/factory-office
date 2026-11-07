"""Wikis: safe unpacking, building, serving on the wiki origin and signing in to it."""

from __future__ import annotations

import io
import json
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from factory_office import server, store, wiki


def vault(files: dict[str, str] | None = None, extra: list[tarfile.TarInfo] | None = None) -> bytes:
    files = files or {"index.md": "# Home\n", "tickets/12.md": "# #12\n", ".factory-vault": "x"}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for info in extra or []:
            tar.addfile(info)
    return buf.getvalue()


def fake_builder(repo: str, content: Path, out: Path) -> None:
    """Quartz stand-in: x.md -> x.html, plus a 404 page."""
    for md in content.rglob("*.md"):
        target = out / md.relative_to(content).with_suffix(".html")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"<html>{md.read_text()}</html>")
    (out / "404.html").write_text("<html>not here</html>")


def failing_builder(repo: str, content: Path, out: Path) -> None:
    raise wiki.BuildError("quartz exploded")


class UnpackTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dest = Path(tempfile.mkdtemp())

    def test_extracts_notes_and_counts_them(self) -> None:
        self.assertEqual(wiki.unpack(vault(), self.dest), 2)
        self.assertEqual((self.dest / "tickets" / "12.md").read_text(), "# #12\n")

    def test_rejects_unsafe_paths(self) -> None:
        for name in ("../evil.md", "/abs.md", "a/../../b.md", "./a.md", "a//b.md", "a\\b.md"):
            with self.subTest(name=name), self.assertRaises(wiki.UnsafeArchive):
                wiki.unpack(vault({name: "x"}), Path(tempfile.mkdtemp()))
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_rejects_links_and_other_file_types(self) -> None:
        link = tarfile.TarInfo("link.md")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        with self.assertRaisesRegex(wiki.UnsafeArchive, "regular files"):
            wiki.unpack(vault(extra=[link]), self.dest)
        with self.assertRaisesRegex(wiki.UnsafeArchive, "markdown"):
            wiki.unpack(vault({"index.md": "x", "run.sh": "x"}), Path(tempfile.mkdtemp()))

    def test_rejects_garbage_and_empty_archives(self) -> None:
        with self.assertRaisesRegex(wiki.UnsafeArchive, "tar.gz"):
            wiki.unpack(b"not a tar", self.dest)
        with self.assertRaisesRegex(wiki.UnsafeArchive, "no notes"):
            wiki.unpack(vault({".factory-vault": "x"}), self.dest)


class WikisTest(unittest.TestCase):
    def make(self, builder: wiki.Builder | None = fake_builder) -> wiki.Wikis:
        return wiki.Wikis(Path(tempfile.mkdtemp()) / "wiki", builder)

    def test_receive_builds_and_serves_quartz_style_paths(self) -> None:
        w = self.make()
        self.assertEqual(w.receive("CTDes/textkit", vault()), 2)
        self.assertTrue(w.wait_idle())
        status = w.status("CTDes/textkit")
        self.assertTrue(status["built"])
        self.assertIsNone(status["error"])
        self.assertEqual(status["notes"], 2)
        self.assertEqual(w.site_file("CTDes/textkit", "").name, "index.html")  # type: ignore[union-attr]
        self.assertEqual(w.site_file("CTDes/textkit", "tickets/12").name, "12.html")  # type: ignore[union-attr]
        self.assertIsNone(w.site_file("CTDes/textkit", "../../etc/passwd"))
        self.assertIsNone(w.site_file("CTDes/textkit", "nope"))
        self.assertEqual([s["repo"] for s in w.all()], ["CTDes/textkit"])

    def test_a_new_upload_replaces_the_old_notes(self) -> None:
        w = self.make()
        w.receive("o/r", vault({"index.md": "one", "old.md": "x"}))
        w.wait_idle()
        w.receive("o/r", vault({"index.md": "two"}))
        w.wait_idle()
        self.assertIsNone(w.site_file("o/r", "old"))
        self.assertIn("two", w.site_file("o/r", "index").read_text())  # type: ignore[union-attr]

    def test_a_failed_build_keeps_the_previous_site(self) -> None:
        w = self.make()
        w.receive("o/r", vault())
        w.wait_idle()
        w.builder = failing_builder
        w.receive("o/r", vault({"index.md": "new"}))
        w.wait_idle()
        status = w.status("o/r")
        self.assertIn("quartz exploded", status["error"])
        self.assertTrue(status["built"])
        self.assertIn("Home", w.site_file("o/r", "index").read_text())  # type: ignore[union-attr]

    def test_without_a_builder_the_vault_is_kept_and_the_reason_shown(self) -> None:
        w = self.make(builder=None)
        w.receive("o/r", vault())
        w.wait_idle()
        status = w.status("o/r")
        self.assertFalse(status["built"])
        self.assertIn("no site builder", status["error"])
        self.assertTrue((w.root / "o" / "r" / "content" / "index.md").exists())

    def test_repo_names_are_checked(self) -> None:
        for bad in ("a", "a/b/c", "../x", "a/..", "a b/c"):
            self.assertFalse(wiki.valid_repo(bad), bad)
        self.assertTrue(wiki.valid_repo("CTDes/factory-office"))
        with self.assertRaises(ValueError):
            self.make().receive("../x", vault())


class SignInTest(unittest.TestCase):
    def test_ticket_is_bound_to_page_and_time(self) -> None:
        t = wiki.make_ticket("tok", "/o/r/", now=1000)
        self.assertTrue(wiki.check_ticket("tok", t, "/o/r/", now=1030))
        self.assertFalse(wiki.check_ticket("tok", t, "/o/other/", now=1030))
        self.assertFalse(wiki.check_ticket("tok", t, "/o/r/", now=1000 + wiki.TICKET_S + 1))
        self.assertFalse(wiki.check_ticket("rotated", t, "/o/r/", now=1030))

    def test_session_expires_and_is_not_a_ticket(self) -> None:
        s = wiki.make_session("tok", now=1000)
        self.assertTrue(wiki.check_session("tok", s, now=2000))
        self.assertFalse(wiki.check_session("tok", s, now=1000 + wiki.SESSION_S + 1))
        self.assertFalse(wiki.check_ticket("tok", s, "/o/r/", now=1001))
        for junk in ("", "x", "1.", ".abc", "99999999999.zz"):
            self.assertFalse(wiki.check_session("tok", junk, now=1000))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class WikiRoutesTest(unittest.TestCase):
    """Both servers, on 127.0.0.1, sharing one database and one wiki folder."""

    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.db = tmp / "office.db"
        self.wikis = wiki.Wikis(tmp / "wiki", fake_builder)
        self.wiki_srv = server.make_wiki_server(self.db, self.wikis, port=0)
        self.wiki_base = f"http://127.0.0.1:{self.wiki_srv.server_address[1]}"
        self.office = server.make_server(self.db, port=0, wikis=self.wikis, wiki_url=self.wiki_base)
        self.base = f"http://127.0.0.1:{self.office.server_address[1]}"
        for srv in (self.office, self.wiki_srv):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        conn = store.connect(self.db)
        self.token = store.office_token(conn)
        conn.close()
        self.opener = urllib.request.build_opener(_NoRedirect)

    def call(
        self,
        method: str,
        url: str,
        data: bytes | None = None,
        token: str | None = "default",
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(url, data=data, method=method)
        if token is not None:
            req.add_header("Authorization", f"Bearer {self.token if token == 'default' else token}")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with self.opener.open(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, dict(err.headers), err.read()

    def upload(self, repo: str = "CTDes/textkit", body: bytes | None = None) -> int:
        status, _, _ = self.call("POST", f"{self.base}/wiki?repo={repo}", body or vault())
        self.wikis.wait_idle()
        return status

    def sign_in(self, repo: str = "CTDes/textkit") -> str:
        status, _, body = self.call(
            "POST", f"{self.base}/wiki/ticket", json.dumps({"repo": repo}).encode()
        )
        self.assertEqual(status, 200)
        url = json.loads(body)["url"]
        self.assertTrue(url.startswith(self.wiki_base + "/_auth?"))
        status, headers, _ = self.call("GET", url, token=None)
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], f"/{repo}/")
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        return cookie.split(";")[0]

    def test_upload_needs_the_token_and_a_valid_repo(self) -> None:
        self.assertEqual(
            self.call("POST", f"{self.base}/wiki?repo=o/r", vault(), token="no")[0], 401
        )
        self.assertEqual(self.call("POST", f"{self.base}/wiki?repo=..%2Fx", vault())[0], 400)
        self.assertEqual(self.call("POST", f"{self.base}/wiki?repo=o/r", b"junk")[0], 400)
        self.assertEqual(self.upload(), 202)

    def test_list_shows_status_and_the_wiki_origin(self) -> None:
        self.upload()
        status, _, body = self.call("GET", f"{self.base}/wiki")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(data["url"], self.wiki_base)
        [w] = data["wikis"]
        self.assertEqual((w["repo"], w["built"], w["notes"]), ("CTDes/textkit", True, 2))
        self.assertEqual(self.call("GET", f"{self.base}/wiki", token=None)[0], 401)

    def test_wiki_pages_need_a_session_from_a_ticket(self) -> None:
        self.upload()
        status, headers, body = self.call("GET", f"{self.wiki_base}/CTDes/textkit/", token=None)
        self.assertEqual(status, 401)
        self.assertIn(b"from the office", body)
        # the office token itself is not a wiki credential
        self.assertEqual(self.call("GET", f"{self.wiki_base}/CTDes/textkit/")[0], 401)
        cookie = self.sign_in()
        status, headers, body = self.call(
            "GET",
            f"{self.wiki_base}/CTDes/textkit/tickets/12",
            token=None,
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 200)
        self.assertIn(b"#12", body)
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        # Quartz's graph view (Pixi.js) needs eval; nothing may load from other hosts
        csp = headers["Content-Security-Policy"]
        self.assertIn("'unsafe-eval'", csp)
        self.assertNotIn("http", csp)

    def test_expired_or_tampered_ticket_is_refused(self) -> None:
        bad = wiki.make_ticket(self.token, "/CTDes/textkit/", now=0)
        status, headers, _ = self.call(
            "GET", f"{self.wiki_base}/_auth?ticket={bad}&next=/CTDes/textkit/", token=None
        )
        self.assertEqual(status, 401)
        self.assertNotIn("Set-Cookie", headers)
        good = wiki.make_ticket(self.token, "/CTDes/textkit/")
        for nxt in ("//evil.example/", "https://evil.example/", "/CTDes/other/"):
            status, _, _ = self.call(
                "GET", f"{self.wiki_base}/_auth?ticket={good}&next={nxt}", token=None
            )
            self.assertEqual(status, 401, nxt)

    def test_missing_page_and_unbuilt_repo(self) -> None:
        self.upload()
        cookie = self.sign_in()
        status, _, body = self.call(
            "GET", f"{self.wiki_base}/CTDes/textkit/nope", token=None, headers={"Cookie": cookie}
        )
        self.assertEqual((status, body), (404, b"<html>not here</html>"))
        status, _, body = self.call(
            "GET", f"{self.wiki_base}/CTDes/other/", token=None, headers={"Cookie": cookie}
        )
        self.assertEqual(status, 404)
        self.assertIn(b"No wiki for CTDes/other yet", body)

    def test_repo_root_redirects_to_slash_and_index_lists_wikis(self) -> None:
        self.upload()
        cookie = self.sign_in()
        status, headers, _ = self.call(
            "GET", f"{self.wiki_base}/CTDes/textkit", token=None, headers={"Cookie": cookie}
        )
        self.assertEqual((status, headers["Location"]), (303, "/CTDes/textkit/"))
        status, _, body = self.call(
            "GET", f"{self.wiki_base}/", token=None, headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        self.assertIn(b'href="/CTDes/textkit/"', body)

    def test_office_without_wikis_says_so(self) -> None:
        bare = server.make_server(self.db, port=0)
        threading.Thread(target=bare.serve_forever, daemon=True).start()
        self.addCleanup(bare.server_close)
        self.addCleanup(bare.shutdown)
        base = f"http://127.0.0.1:{bare.server_address[1]}"
        self.assertEqual(self.call("POST", f"{base}/wiki?repo=o/r", vault())[0], 404)
        status, _, body = self.call("GET", f"{base}/wiki")
        self.assertEqual((status, json.loads(body)), (200, {"wikis": [], "url": None}))


class AssetsTest(WikiRoutesTest):
    def setUp(self) -> None:
        super().setUp()
        self.assets = Path(tempfile.mkdtemp())
        (self.assets / "mermaid").mkdir()
        (self.assets / "mermaid" / "mermaid.esm.min.mjs").write_text("export default {}")
        self.wiki_srv.assets = self.assets.resolve()

    def test_assets_are_public_and_confined(self) -> None:
        status, headers, body = self.call(
            "GET", f"{self.wiki_base}/_assets/mermaid/mermaid.esm.min.mjs", token=None
        )
        self.assertEqual((status, body), (200, b"export default {}"))
        self.assertEqual(headers["Content-Type"], "text/javascript; charset=utf-8")
        for bad in ("../office.db", "mermaid/../../x", "%2e%2e/x", "nope.mjs"):
            self.assertEqual(
                self.call("GET", f"{self.wiki_base}/_assets/{bad}", token=None)[0], 404
            )


class QuartzBuilderTest(unittest.TestCase):
    def test_runs_quartz_with_title_and_base_url(self) -> None:
        quartz = Path(tempfile.mkdtemp())
        (quartz / "quartz").mkdir()
        # a stand-in bootstrap-cli.mjs: records its environment and arguments as index.html
        (quartz / "quartz" / "bootstrap-cli.mjs").write_text(
            "import fs from 'node:fs';"
            " const out = process.argv[process.argv.indexOf('--output') + 1];"
            "fs.writeFileSync(out + '/index.html', JSON.stringify({t: process.env.QUARTZ_TITLE,"
            " b: process.env.QUARTZ_BASE_URL, a: process.argv.slice(2)}));"
        )
        out = Path(tempfile.mkdtemp())
        build = wiki.quartz_builder(quartz, "https://wiki.example.org/")
        try:
            build("CTDes/textkit", Path("/content"), out)
        except wiki.BuildError as exc:
            if "did not run" in str(exc):
                self.skipTest("node is not installed")
            raise
        data = json.loads((out / "index.html").read_text())
        self.assertEqual(data["t"], "CTDes/textkit")
        self.assertEqual(data["b"], "wiki.example.org/CTDes/textkit")
        self.assertEqual(data["a"][:3], ["build", "--directory", "/content"])

    def test_failure_reports_the_tail(self) -> None:
        quartz = Path(tempfile.mkdtemp())
        (quartz / "quartz").mkdir()
        (quartz / "quartz" / "bootstrap-cli.mjs").write_text(
            "console.error('boom'); process.exit(3)"
        )
        build = wiki.quartz_builder(quartz)
        try:
            build("o/r", Path("/c"), Path(tempfile.mkdtemp()))
        except wiki.BuildError as exc:
            if "did not run" in str(exc):
                self.skipTest("node is not installed")
            self.assertIn("exited with 3", str(exc))
            self.assertIn("boom", str(exc))
        else:
            self.fail("no BuildError")
