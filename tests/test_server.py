"""The web interface works for its own page and for nobody else."""

import hashlib
import html
import http.client
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

from llmscan import cleaner, engine, server
from tests import ProjectTest


class ServerTests(ProjectTest):
    def setUp(self):
        super().setUp()
        home = self.root.parent / "home"
        home.mkdir()
        patch = mock.patch.dict(os.environ, {"HOME": str(home)})
        patch.start()
        self.addCleanup(patch.stop)
        self.server = server.Server(0)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response, response.read()

    def post(self, name, body, **headers):
        headers = {"X-Token": self.server.token, "Content-Type": "application/json", **headers}
        response, content = self.request("POST", f"/api/{name}", json.dumps(body), headers)
        return response.status, content

    def api(self, name, body, status=200):
        got, content = self.post(name, body)
        self.assertEqual(got, status, content)
        return json.loads(content)

    def scan(self, **body):
        status, content = self.post("scan", {"id": "s1", "path": str(self.root), **body})
        self.assertEqual(status, 200, content)
        messages = [json.loads(line) for line in content.splitlines()]
        messages[-1]["findings"] = [f for m in messages for f in m.get("found", [])]
        return messages

    # Security

    def test_page_carries_the_token_and_strict_headers(self):
        response, content = self.request("GET", "/")
        self.assertIn(self.server.token.encode(), content)
        self.assertNotIn(b"{{", content)
        policy = response.getheader("Content-Security-Policy")
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("unsafe", policy)
        self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
        self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")

    def test_only_known_files_are_served(self):
        for path in ("/../server.py", "/static/../../../../../../etc/hostname", "/%2e%2e/server.py", "//etc/hostname",
                     "/../../../../../../../../etc/hostname", "/server.py", "/.", "/app.js/../server.py", "/index.html%00"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path)[0].status, 404)
        for path in server.FILES:
            self.assertEqual(self.request("GET", path)[0].status, 200)
        self.assertNotIn("/fonts/LICENSE.txt", server.FILES)

    def test_only_fonts_are_kept_by_the_browser(self):
        for path, (kind, cache) in {"/": ("text/html; charset=utf-8", "no-store"), "/app.js": ("text/javascript; charset=utf-8", "no-store"),
                                    "/fonts/plex-sans.woff2": ("font/woff2", "max-age=86400")}.items():
            response = self.request("GET", path)[0]
            self.assertEqual((response.getheader("Content-Type"), response.getheader("Cache-Control")), (kind, cache))

    def test_requests_from_elsewhere_are_refused(self):
        self.write({"CLAUDE.md": ""})
        self.scan()
        host = f"127.0.0.1:{self.server.server_port}"
        for headers in ({}, {"X-Token": ""}, {"X-Token": "wrong"}, {"X-Token": "\u00e9"},
                        {"X-Token": self.server.token, "Origin": "https://evil.example"},
                        {"X-Token": self.server.token, "Origin": "null"},
                        {"X-Token": self.server.token, "Host": "evil.example"},
                        {"X-Token": self.server.token, "Host": f"evil.example:{self.server.server_port}"}):
            with self.subTest(headers=headers):
                response, _ = self.request("POST", "/api/clean", json.dumps({"scan": "s1", "selected": [0]}), headers)
                self.assertEqual(response.status, 403)
        self.assertTrue((self.root / "CLAUDE.md").exists())
        self.assertEqual(self.request("GET", "/", headers={"Host": "evil.example"})[0].status, 403)
        self.assertEqual(self.request("GET", "/", headers={"Host": host.replace("127.0.0.1", "localhost")})[0].status, 200)
        self.assertEqual(self.post("info", {}, Origin=f"http://{host}")[0], 200)
        self.assertNotIn(self.request("OPTIONS", "/api/clean", headers={"Origin": "https://evil.example"})[0].status, (200, 204))

    def test_listens_on_this_computer_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_malformed_requests(self):
        token = {"X-Token": self.server.token}
        for body, status in (("", 400), ("{", 400), ("[]", 400), ('{"path": 5}', 400), ('{"path": ""}', 400),
                             ('{"path": "relative"}', 400), ('{"path": "/no/such/folder", "id": "x"}', 400)):
            with self.subTest(body=body):
                self.assertEqual(self.request("POST", "/api/scan", body, token)[0].status, status)
        self.assertEqual(self.request("POST", "/api/nothing", "{}", token)[0].status, 404)
        self.assertEqual(self.request("POST", "/api/__init__", "{}", token)[0].status, 404)
        self.assertEqual(self.request("POST", "/", "{}", token)[0].status, 404)
        self.assertEqual(self.request("POST", "/api/info", None, {**token, "Content-Length": str(server.MAX_BODY + 1)})[0].status, 413)
        self.api("scan", {"path": str(self.root), "id": "x", "tools": ["gork"]}, 400)
        self.api("context", {"scan": "never", "index": 0}, 400)

    # Scanning

    def test_scan_stream(self):
        self.write({"CLAUDE.md": "", "a.py": "# Generated by Grok\n"})
        first, *_, last = self.scan()
        self.assertEqual((first["type"], first["root"]), ("start", str(self.root)))
        self.assertEqual((last["type"], len(last["findings"]), last["summary"]), ("done", 2, {"claude": 1, "grok": 1}))
        self.assertEqual(len(self.scan(tools=["grok"])[-1]["findings"]), 1)
        self.assertEqual(len(self.scan(exclude=["*.py"])[-1]["findings"]), 1)

    def test_progress_and_stop(self):
        self.write({f"{i % 20}/{i}.txt": "x" for i in range(2000)})
        self.write({"0/a.py": "# Generated by Grok\n"})
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        slow = server.engine.is_binary
        with mock.patch.object(server.engine, "is_binary", lambda data: time.sleep(0.001) or slow(data)):
            connection.request("POST", "/api/scan", json.dumps({"id": "slow", "path": str(self.root)}), {"X-Token": self.server.token})
            response = connection.getresponse()
            self.assertEqual(json.loads(response.readline())["type"], "start")
            found = []
            while not found:
                progress = json.loads(response.readline())
                found += progress["found"]
            self.assertTrue((self.root / progress["path"]).is_file(), "the file that is being read is shown")
            self.assertEqual(progress["files_listed"], 2001)
            self.assertTrue(0 < progress["share"] < 1)
            # Findings arrive and can be opened while the scan goes on, but cleaning has to wait for its end.
            self.assertEqual([f["path"] for f in found], ["0/a.py"])
            self.assertEqual(self.api("context", {"scan": "slow", "index": 0})["lines"][0]["text"], "# Generated by Grok")
            self.assertIn("still running", self.api("clean", {"scan": "slow", "selected": [0]}, 400)["error"])
            self.api("stop", {"scan": "slow"})
            last = [json.loads(line) for line in response.read().splitlines()][-1]
        self.assertEqual((last["type"], last["stopped"]), ("done", True))
        self.assertLess(last["files_scanned"], 2000)
        self.assertEqual(len(self.api("preview", {"scan": "slow", "selected": [0]})["edits"]), 1)

    def test_scan_ends_when_the_page_is_closed(self):
        self.write({f"{i}.txt": "x" for i in range(1500)})
        slow = server.engine.is_binary
        with mock.patch.object(server.engine, "is_binary", lambda data: time.sleep(0.002) or slow(data)):
            body = json.dumps({"id": "gone", "path": str(self.root)}).encode()
            with socket.create_connection(("127.0.0.1", self.server.server_port)) as s:
                s.sendall(f"POST /api/scan HTTP/1.0\r\nHost: 127.0.0.1:{self.server.server_port}\r\nX-Token: {self.server.token}\r\n"
                          f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
                s.recv(200)
            deadline = time.monotonic() + 5
            while not self.server.scans["gone"].stop.is_set() and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertTrue(self.server.scans["gone"].stop.is_set())

    def test_context(self):
        self.write({"a.py": "".join(f"x{i} = {i}\n" for i in range(20)) + "# Generated by Grok\n", ".claude/a": "", ".claude/b/c": "",
                    "CLAUDE.md": "one\ntwo", "b.py": 'T = """\n# Generated by Grok\n"""\n', "c.md": "Checked by the lead (Claude Code), then merged.\n",
                    "d.md": "one\n\nReviewer: Claude\n"})
        findings = self.scan()[-1]["findings"]
        at = {f["path"]: i for i, f in enumerate(findings)}
        got = {path: self.api("context", {"scan": "s1", "index": index}) for path, index in at.items()}
        # What cleaning would change, or why it would change nothing.
        self.assertEqual([row["line"] for row in got["a.py"]["lines"]], list(range(15, 22)))
        self.assertEqual(got["a.py"]["lines"][0], {"kind": " ", "line": 15, "text": "x14 = 14", "part": None})
        self.assertEqual(got["a.py"]["lines"][-1], {"kind": "-", "line": 21, "text": "# Generated by Grok", "part": None})
        self.assertIsNone(got["a.py"]["refused"])
        self.assertEqual(got["b.py"]["lines"][1], {"kind": " ", "line": 2, "text": "# Generated by Grok", "part": [2, 19]})
        self.assertEqual(got["b.py"]["refused"], "the text is part of the code")
        before, after = got["c.md"]["lines"]
        self.assertEqual((before["kind"], before["text"][slice(*before["part"])]), ("-", " (Claude Code)"))
        self.assertEqual((after["kind"], after["text"]), ("+", "Checked by the lead, then merged."))
        # Everything else is shown as it is.
        self.assertEqual([(row["kind"], row["text"], row["part"]) for row in got["d.md"]["lines"][:3]],
                         [(" ", "one", None), (" ", "", None), (" ", "Reviewer: Claude", [0, 16])])
        self.assertIsNone(got["d.md"]["refused"])
        self.assertEqual(got[".claude/"], {"files": ["a", "b/c"], "more": False})
        self.assertEqual([row["text"] for row in got["CLAUDE.md"]["lines"]], ["one", "two"])
        for index in (-1, 99, "0", True):
            self.api("context", {"scan": "s1", "index": index}, 400)

    # Cleaning

    def test_preview_clean_and_undo(self):
        self.write({"CLAUDE.md": "notes", "a.py": "# Generated by Grok\nx = 1\n", "b.py": 'T = """\n# Generated by Grok\n"""\n'})
        findings = self.scan()[-1]["findings"]
        everything = {"scan": "s1", "selected": list(range(len(findings)))}
        preview = self.api("preview", everything)
        self.assertEqual(preview["moves"], [{"path": "CLAUDE.md", "files": 1}])
        self.assertEqual([(e["path"], e["diff"]) for e in preview["edits"]], [("a.py", [
            {"kind": "-", "line": 1, "text": "# Generated by Grok", "part": None}, {"kind": " ", "line": 2, "text": "x = 1", "part": None}])])
        self.assertEqual(preview["kept"], [["b.py", "the text is part of the code"]])
        self.assertTrue((self.root / "CLAUDE.md").exists())

        outcome = self.api("clean", everything)
        self.assertEqual((outcome["moved"], outcome["edited"]), (["CLAUDE.md"], ["a.py"]))
        self.assertFalse((self.root / "CLAUDE.md").exists())
        self.assertEqual(len(self.api("backups", {"path": str(self.root)})["backups"]), 1)
        self.api("restore", {"path": str(self.root), "backup": outcome["backup"]})
        self.assertEqual((self.root / "CLAUDE.md").read_text(), "notes")
        self.assertEqual((self.root / "a.py").read_text(), "# Generated by Grok\nx = 1\n")
        for selected in ([5], [-1], ["0"], [True], "0"):
            self.api("clean", {"scan": "s1", "selected": selected}, 400)

    def test_a_change_far_to_the_right_is_shown(self):
        words = "word " * 150
        self.write({"a.md": f"{words}reviewed by the lead (Claude Code), then merged. {words}\n" + "\n" * 9 + "Built by Claude, tested by Bob.\n"})
        findings = self.scan()[-1]["findings"]
        for index, finding in enumerate(findings):
            shown = finding["match"]
            self.assertIn("Claude", shown[slice(*finding["highlight"])])
            self.assertLess(shown.index("Claude"), 60)
            line = next(row for row in self.api("context", {"scan": "s1", "index": index})["lines"] if row["kind"] == "-")
            self.assertEqual(line["line"], finding["line"])
            self.assertIn("Claude", line["text"][slice(*line["part"])] if line["part"] else line["text"])
            self.assertLess(len(line["text"]), 600)
        diff = self.api("preview", {"scan": "s1", "selected": [0, 1]})["edits"][0]["diff"]
        before, after = (next(row for row in diff if row["kind"] == kind) for kind in "-+")
        self.assertEqual((before["line"], after["line"]), (1, None))
        self.assertIn("(Claude Code)", before["text"][slice(*before["part"])])
        self.assertIn("reviewed by the lead, then merged", after["text"])
        self.assertNotIn("Claude", after["text"])
        self.assertEqual([row["line"] for row in diff if row["kind"] in "@-"], [1, None, 11])

    def test_changed_lines_are_matched_with_what_they_were(self):
        edit = cleaner.Edit("a", b"one\nGone altogether\nthe cat sat\nthe dog sat\n\nend\n", b"one\nthe cat\nthe  sat\n\nend\n", 3)
        rows = [(row["kind"], row["text"], row["part"] and row["text"][slice(*row["part"])]) for row in server._diff(edit)]
        self.assertEqual(rows, [(" ", "one", None), ("-", "Gone altogether", None), ("-", "the cat sat", " sat"), ("-", "the dog sat", "dog"),
                                ("+", "the cat", ""), ("+", "the  sat", ""), (" ", "", None), (" ", "end", None)])

    def test_a_cut_starts_with_a_word(self):
        for before, after, cut in (("https://a.example/?utm_source=chatgpt.com&utm_medium=x", "https://a.example/?utm_medium=x", "utm_source=chatgpt.com&"),
                                   ("the lead (Claude Code), then", "the lead, then", " (Claude Code)"),
                                   ("findings citeturn0search0 about", "findings about", "citeturn0search0 "),
                                   ("x = 1  # retries. Generated by Grok.", "x = 1  # retries.", " Generated by Grok.")):
            with self.subTest(before=before):
                rows = server._diff(cleaner.Edit("a", f"{before}\n".encode(), f"{after}\n".encode(), 1))
                self.assertEqual([row["text"][slice(*row["part"])] for row in rows], [cut, ""])

    def test_a_recorded_checksum_protects_a_file(self):
        text = "# Generated by Grok\nx = 1\n"
        self.write({"a.py": text, "SHA256SUMS": hashlib.sha256(text.encode()).hexdigest() + "  a.py\n"})
        self.scan()
        body = {"scan": "s1", "selected": [0]}
        self.assertEqual(self.api("preview", body), {
            "moves": [], "edits": [], "kept": [["a.py", "its checksum is recorded in SHA256SUMS"]], "pinned": 1, "all_lists": True})
        self.assertEqual(self.api("clean", body)["edited"], [])
        self.assertEqual(len(self.api("preview", {**body, "pinned": True})["edits"]), 1)
        self.assertEqual(self.api("clean", {**body, "pinned": True})["edited"], ["a.py"])

    def test_accepted_findings_stay_hidden(self):
        self.write({"a.py": "# Generated by Grok\n", "CLAUDE.md": ""})
        findings = self.scan()[-1]["findings"]
        index = next(i for i, f in enumerate(findings) if f["path"] == "a.py")
        where = {"path": str(self.root)}
        line = "a.py:grok-generated-comment"
        self.assertEqual(self.api("accept", {"scan": "s1", "selected": [index]}), {"root": str(self.root), "added": [line]})
        self.assertEqual(self.api("config", where)["accepted"], [line])
        self.assertEqual([f["path"] for f in self.scan()[-1]["findings"]], ["CLAUDE.md"])
        self.assertEqual(self.api("forget", {**where, "lines": [line]}), {"removed": 1})
        self.assertEqual(len(self.scan()[-1]["findings"]), 2)
        self.assertFalse((self.root / ".llmscanignore").exists())

    def test_home_folder_is_never_cleaned(self):
        home = Path(os.environ["HOME"])
        (home / ".claude").mkdir()
        self.assertEqual(len(self.scan(path="~")[-1]["findings"]), 1)
        self.assertIn("not a project folder", self.api("clean", {"scan": "s1", "selected": [0]}, 400)["error"])
        self.assertTrue((home / ".claude").exists())

    # Everything else

    def test_exports(self):
        self.write({"a.py": "# Generated by Grok\n"})
        self.scan()
        for kind in ("json", "csv", "html", "sarif"):
            status, content = self.post("export", {"scan": "s1", "format": kind})
            self.assertEqual(status, 200)
            self.assertIn(b"grok" if kind != "html" else b"Grok", content)
        self.api("export", {"scan": "s1", "format": "exe"}, 400)

    def test_settings(self):
        where = {"path": str(self.root)}
        self.assertEqual(self.api("config", where), {"root": str(self.root), "exists": False, "config": {}, "problem": None, "accepted": []})
        self.write({".llmscanrc.json": '{"llms": ["grok"]}'})
        self.api("save", {**where, "changes": {"respect_gitignore": True}})
        self.assertEqual(self.api("config", where)["config"], {"llms": ["grok"], "respect_gitignore": True})
        self.assertIn("not a valid regular expression", self.api("save", {**where, "changes": {
            "custom_patterns": [{"id": "x", "regex": "("}]}}, 400)["error"])
        self.write({".llmscanrc.json": "{broken"})
        self.assertIn("not valid JSON", self.api("config", where, 400)["error"])
        self.assertIn("not valid JSON", self.api("save", {**where, "changes": {}}, 400)["error"])
        self.assertIn("not valid JSON", self.api("scan", {**where, "id": "x"}, 400)["error"])

    def test_folder_suggestions(self):
        self.write({"Alpha/x": "", "alps/x": "", ".hidden/x": "", "file": ""})
        base = str(self.root)
        self.assertEqual(server.suggest_folders(f"{base}/al"), [f"{base}/Alpha", f"{base}/alps"])
        self.assertEqual(server.suggest_folders(f"{base}/."), [f"{base}/.hidden"])
        self.assertEqual(len(server.suggest_folders(f"{base}/")), 2)
        (Path(os.environ["HOME"]) / "work").mkdir()
        self.assertEqual(server.suggest_folders("~/w"), ["~/work"])
        self.assertEqual(server.suggest_folders("relative"), [])

    def test_folder_dialog(self):
        tools = self.root.parent / "bin"
        tools.mkdir()
        fake = tools / "zenity"
        fake.write_text(f'#!/bin/sh\n[ "$1" = --file-selection ] && echo {self.root}\n')
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        with mock.patch.dict(os.environ, {"PATH": f"{tools}:{os.environ['PATH']}", "DISPLAY": ":none"}):
            self.assertTrue(self.api("info", {})["browse"])
            self.assertEqual(self.api("browse", {"path": ""}), {"path": str(self.root)})
            fake.write_text("#!/bin/sh\nexit 1\n")
            self.assertEqual(self.api("browse", {"path": "/no/such"}), {"path": None})
        with mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
            self.assertFalse(self.api("info", {})["browse"])

    def test_busy_port(self):
        with mock.patch.object(server, "PORT", self.server.server_port):
            other = server.listen()
            self.addCleanup(other.server_close)
            self.assertGreater(other.server_port, self.server.server_port)
            with self.assertRaisesRegex(OSError, "already in use, choose another one with --port"):
                server.listen(self.server.server_port)

    def test_command(self):
        source = Path(server.__file__).parent.parent
        run = subprocess.Popen([sys.executable, "-m", "llmscan.server", "--no-open", "--port", "0", str(self.root)],
                               env={**os.environ, "PYTHONPATH": str(source)}, stdout=subprocess.PIPE, text=True)
        self.addCleanup(run.stdout.close)
        self.addCleanup(run.wait)
        self.addCleanup(run.terminate)
        port = int(re.search(r"127\.0\.0\.1:(\d+)/", run.stdout.readline()).group(1))
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", "/")
        self.assertIn(str(self.root).encode(), connection.getresponse().read())


class PageTests(ProjectTest):
    """What the page says is what the program does."""

    page = (server.STATIC / "index.html").read_text(encoding="utf-8")

    def clean(self):
        options = engine.options_for(self.root)
        findings = engine.scan(self.root, options).findings
        cleaner.apply(cleaner.plan(self.root, findings, options))
        return findings

    def test_every_file_it_asks_for_is_there(self):
        for path, kind in server.FILES.values():
            if kind.startswith(("text/", "image/")):
                for groups in re.findall(r'(?:src|href)="([^"#]+)"|url\("([^"]+)"\)|from "([^"]+)"', path.read_text(encoding="utf-8")):
                    with self.subTest(file=path.name, asks_for=groups):
                        self.assertIn(re.sub(r"^\./", "/", "".join(groups)), server.FILES)

    def test_the_example_on_the_first_page(self):
        sheet = self.page[self.page.index('class="sheet'):self.page.index("</figure>")]
        moved = re.findall(r"<mark>([^<]+)</mark></span><em>moved to the backup", sheet)
        self.assertEqual(moved, [".cursor/", "CLAUDE.md"])
        self.write({path + "rules" * path.endswith("/"): "x" for path in moved})
        expected = {}
        for path, lines in re.findall(r"</svg>([\w/.]+)</h3>(.*?)(?=<h3>|$)", sheet, re.S):
            before, after = [], []
            for gone, number, text in re.findall(r'<div( class="gone")?><p data-line="(\d+)"><span>(.*?)</span>(?:<em>|</p>)', lines):
                blank = [""] * (int(number) - len(before) - 1)
                before += [*blank, html.unescape(re.sub(r"</?mark>", "", text))]
                after += [*blank, *([] if gone else [html.unescape(re.sub(r"<mark>.*?</mark>", "", text))])]
            self.write({path: "\n".join(before) + "\n"})
            expected[path] = "\n".join(after) + "\n"
        self.assertEqual(len(expected), 2)
        self.clean()
        self.assertEqual({path: (self.root / path).read_text() for path in expected}, expected)
        self.assertFalse([path for path in moved if (self.root / path).exists()])

    def test_the_examples_on_the_about_page(self):
        table = self.page[self.page.index('class="outcomes"'):self.page.index("What keeps your project safe")]
        actions = {"Moved to the backup": "move", "Text removed": "strip", "Cut out if you tick it": "suggest", "Only reported": "report"}
        seen = 0
        for part in table.split("<section>")[1:]:
            action = actions[re.search(r"</svg>(.*?)</h3>", part).group(1)]
            for example in map(html.unescape, re.findall(r"<code>(.*?)</code>", part)):
                with self.subTest(example=example):
                    seen += 1
                    root = self.root / str(seen)
                    if action == "move":
                        self.write({f"{seen}/{example}" + "x" * example.endswith("/"): ""})
                    else:
                        shown = {"?": f"# https://a.example/{example}", "#": example, "U": "# a\U000e0068\U000e0069b"}.get(example[0], f"# {example}")
                        self.write({f"{seen}/a.py": shown + "\n"})
                    self.assertEqual([f.action for f in engine.scan(root, engine.options_for(root)).findings], [action])
        self.assertGreater(seen, 15)
