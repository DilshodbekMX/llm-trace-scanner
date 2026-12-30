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


class ServerTest(ProjectTest):
    """A project, and a server to ask about it."""

    def setUp(self):
        super().setUp()
        home = self.root.parent / "home"
        home.mkdir()
        patch = mock.patch.dict(os.environ, {"HOME": str(home), "XDG_CACHE_HOME": ""})  # so that nothing is kept in the real one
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
        """The answer of the scanner. When that comes after messages about how far it is, these are left out."""
        got, content = self.post(name, body)
        self.assertEqual(got, status, content)
        answer = json.loads(content.splitlines()[-1])
        if "type" in answer:
            self.assertEqual(answer.pop("type"), "done", answer)
        return answer

    def scan(self, **body):
        status, content = self.post("scan", {"id": "s1", "path": str(self.root), **body})
        self.assertEqual(status, 200, content)
        messages = [json.loads(line) for line in content.splitlines()]
        messages[-1]["findings"] = [f for m in messages for f in m.get("found", [])]
        return messages

    def results(self):
        """Path, line, id and replacement of all results, the way the exports have them."""
        return [(f["path"], f["line"], f["id"], f["replacement"]) for f in json.loads(self.post("export", {"scan": "s1", "format": "json"})[1])["findings"]]

    def start(self, name, body):
        """Send a request and read the answer line by line."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("POST", f"/api/{name}", json.dumps({"scan": "s1", "work": "w1", **body}), {"X-Token": self.server.token})
        return connection.getresponse()

    def until(self, response, step, done):
        """The first message that says that so many files are done in this step."""
        while True:
            message = json.loads(response.readline())
            if message["type"] != "progress" or message["step"] == step and message["files_done"] >= done:
                return message


class ServerTests(ServerTest):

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
        self.assertEqual(got[".claude/"], {"files": ["a", "b/c"], "more": False, "name": [[0, 7]]})
        self.assertEqual([row["text"] for row in got["CLAUDE.md"]["lines"]], ["one", "two"])
        self.assertEqual((got["CLAUDE.md"]["name"], got["CLAUDE.md"]["more"], got["d.md"]["more"]), ([[0, 9]], 0, 0))
        self.assertNotIn("name", got["d.md"])
        for index in (-1, 99, "0", True):
            self.api("context", {"scan": "s1", "index": index}, 400)

    def pointed_out(self, context: dict) -> list:
        """The lines of a context that have something to point out, with what it is, and None for lines left out."""
        parts = [(row["line"], [row["text"][slice(*part)] for part in (row["part"], *row.get("also", [])) if part]) for row in context["lines"]]
        return [(line, *words) if line else None for line, words in parts if words or not line]

    def test_all_places_of_a_result_are_pointed_out(self):
        gap = "\n" * 20
        self.write({
            "review.md": f"Reviewer: Claude\r\n{gap}Reviewer: Claude\n\n\n\n\n\nReviewer: Claude\n",
            "many.md": "Reviewer: Claude\n\n" * 50,
            "deploy.py": "# Ask Claude, or let Claude Code do it, says Claude.\nx = 1\n",
            "long.md": "word " * 200 + "Ask Claude, " + "word " * 200 + "or Claude.\n",
        })
        findings = self.scan()[-1]["findings"]
        self.assertNotIn("places", findings[0])
        got = {f["path"]: (f, self.api("context", {"scan": "s1", "index": i})) for i, f in enumerate(findings)}
        finding, context = got["review.md"]
        self.assertEqual((finding["count"], context["more"]), (3, 0))
        self.assertEqual(self.pointed_out(context), [(1, "Reviewer: Claude"), None, (22, "Reviewer: Claude"), (28, "Reviewer: Claude")])
        self.assertEqual([row["line"] for row in context["lines"]], [*range(1, 8), None, *range(20, 30)])  # 25 is not worth a gap
        finding, context = got["many.md"]
        self.assertEqual((finding["count"], len(self.pointed_out(context)), context["more"]), (50, 20, 30))
        self.assertEqual(self.pointed_out(got["deploy.py"][1]), [(1, "Claude", "Claude Code", "Claude")])
        row = got["long.md"][1]["lines"][0]
        self.assertEqual(row["text"][slice(*row["part"])], "Claude")
        self.assertNotIn("also", row)  # too far away to be on the page
        # A file that was changed after the scan
        self.write({"review.md": "Reviewer: Claude\n"})
        self.assertEqual(self.pointed_out(self.api("context", {"scan": "s1", "index": findings.index(got["review.md"][0])})), [(1, "Reviewer: Claude")])

    def test_the_name_of_a_file_is_pointed_out(self):
        self.write({
            "qwen3_0.6b.json": '{\n "model": "qwen3_0.6b",\n "repo": "Qwen/Qwen3-Embedding",\n "qwenlike": 1\n}\n' + "\n" * 50 + '"QWEN_HOME"\n',
            "late_qwen.py": "x = 1\n" * 30 + "def load_qwen():\n    pass\n",
            "qwen.csv": "a,b\n1,2\n",
            "ChatGPT Image 1.png": b"\x89PNG\0\0",
        })
        findings = self.scan()[-1]["findings"]
        got = {f["path"]: self.api("context", {"scan": "s1", "index": i}) for i, f in enumerate(findings) if f["category"] == "filename"}
        context = got["qwen3_0.6b.json"]
        self.assertEqual((context["name"], context["only_name"]), ([[0, 4]], False))
        self.assertEqual(self.pointed_out(context), [(2, "qwen"), (3, "Qwen", "Qwen"), None, (56, "QWEN")])
        self.assertEqual(context["lines"][0]["line"], 1)
        context = got["late_qwen.py"]
        self.assertEqual((context["name"], self.pointed_out(context), context["lines"][0]["line"]), ([[5, 9]], [(31, "qwen")], 25))
        self.assertEqual((got["qwen.csv"]["only_name"], self.pointed_out(got["qwen.csv"])), (True, []))
        self.assertEqual(got["ChatGPT Image 1.png"], {"lines": [], "refused": None, "binary": True, "name": [[0, 7]]})

    # Editing by hand

    def test_edit_a_file_and_undo_it(self):
        before = "# Generated by Grok\r\nx = 1\r\n# Reviewer: Claude\r\n"
        self.write({"a.py": "# Written by Claude Code\n", "b.py": before, "c.py": "# Generated by Grok\n"})
        found = self.scan()[-1]["findings"]
        self.assertEqual([(f["path"], f["line"]) for f in found], [("a.py", 1), ("b.py", 1), ("b.py", 3), ("c.py", 1)])
        file = self.api("edit", {"scan": "s1", "path": "b.py"})
        self.assertEqual((file["text"], file["encoding"], file["line_ends"]), (before.replace("\r", ""), "UTF-8", "CRLF"))
        self.assertEqual([m["what"] for m in file["marks"]], ["Credits Grok", "Credits Claude"])

        text = "x = 1\n# Reviewer: Claude\n"
        edit = {"scan": "s1", "path": "b.py", "text": text, "version": file["version"]}
        checked = self.api("check", {**edit, "diff": True})
        self.assertEqual([text[m["start"]:m["end"]] for m in checked["marks"]], ["Reviewer: Claude"])
        self.assertEqual([(row["kind"], row["text"]) for row in checked["diff"]][0], ("-", "# Generated by Grok"))
        self.assertIsNone(checked["problem"])
        checked = self.api("check", {**edit, "text": "x = ("})
        self.assertEqual((checked["problem"]["line"], "diff" in checked), (1, False))
        self.assertEqual((self.root / "b.py").read_bytes(), before.encode())  # so far nothing is saved

        part = self.api("cut", {**edit, "text": file["text"], "start": file["marks"][0]["start"]})
        self.assertEqual(file["text"][:part["start"]] + part["text"] + file["text"][part["end"]:], text)
        self.assertIn("problems", self.api("write", {**edit, "text": "x = ("}))
        saved = self.api("write", edit)
        self.assertEqual((self.root / "b.py").read_bytes(), b"x = 1\r\n# Reviewer: Claude\r\n")
        for name in ("write", "check"):  # the version is no longer the one that was opened
            self.assertIn("another program has changed this file", self.api(name, edit, 400)["error"])

        # Only this file is scanned again, and the results of others keep their numbers.
        again = self.api("again", {"scan": "s1", "paths": ["b.py"]})
        self.assertEqual([(r["index"], r["finding"]["line"], r["finding"]["description"]) for r in again["found"]], [(1, 2, "Credits Claude")])
        self.assertEqual(again["gone"], [2])
        self.api("context", {"scan": "s1", "index": 2}, 400)
        self.api("preview", {"scan": "s1", "selected": [2]}, 400)
        self.assertEqual([e["path"] for e in self.api("preview", {"scan": "s1", "selected": [3]})["edits"]], ["c.py"])
        self.assertEqual([f["path"] for f in json.loads(self.post("export", {"scan": "s1", "format": "json"})[1])["findings"]], ["a.py", "b.py", "c.py"])

        self.api("restore", {"path": str(self.root), "backup": saved["backup"]})
        self.assertEqual((self.root / "b.py").read_bytes(), before.encode())
        again = self.api("again", {"scan": "s1", "paths": ["b.py"]})
        self.assertEqual(([r["index"] for r in again["found"]], again["gone"]), ([1, 2], []))
        self.write({"b.py": "\n".join(["# Generated by Grok"] * 3)})  # more than there were
        self.assertEqual([r["index"] for r in self.api("again", {"scan": "s1", "paths": ["b.py"]})["found"]], [1, 2, 4])
        file = self.api("edit", {"scan": "s1", "path": "b.py"})
        self.api("write", {"scan": "s1", "path": "b.py", "text": "x = 1\n", "version": file["version"]})
        self.assertEqual(self.api("again", {"scan": "s1", "paths": ["b.py"]}), {"found": [], "gone": [1, 2, 4], "turn": 4})
        self.assertEqual(self.api("edit", {"scan": "s1", "path": "b.py"})["marks"], [])  # editing can go on without a result
        (self.root / "b.py").unlink()
        self.assertIn("no longer there", self.api("edit", {"scan": "s1", "path": "b.py"}, 400)["error"])
        self.assertEqual(self.api("again", {"scan": "s1", "paths": ["b.py"]}), {"found": [], "gone": [1, 2, 4], "turn": 5})

    def test_only_files_with_results_can_be_edited(self):
        self.write({"a.py": "# Generated by Grok\n", "b.py": "x = 1\n", ".claude/a": "", "Copilot_20260101_120000.png": b"\x89PNG\0"})
        found = [f["path"] for f in self.scan()[-1]["findings"]]
        self.assertIn("not a text file", self.api("edit", {"scan": "s1", "path": "Copilot_20260101_120000.png"}, 400)["error"])
        self.assertIn("it is a folder", self.api("edit", {"scan": "s1", "path": ".claude/"}, 400)["error"])
        for name in ("edit", "check", "cut", "write", "again", "find", "replace"):
            body = {"scan": "s1", "text": "", "version": "", "start": 0, "words": "x = 1", "by": ""}
            for path in ("b.py", "../a.py", str(self.root / "a.py"), ".claude/a"):
                self.assertIn("no result in this file", self.api(name, {**body, "path": path, "paths": ["a.py", path]}, 400)["error"])
            self.api(name, {**body, "path": "a.py", "paths": ["a.py"], "scan": "never"}, 400)
        self.assertEqual((self.root / "b.py").read_text(), "x = 1\n")
        context = self.api("context", {"scan": "s1", "index": found.index("a.py")})
        self.assertEqual((context["unfit"], context["lock"]), (None, None))
        self.assertNotIn("unfit", self.api("context", {"scan": "s1", "index": found.index(".claude/")}))
        # What the user has hidden is not marked any more.
        self.assertEqual(len(self.api("edit", {"scan": "s1", "path": "a.py"})["marks"]), 1)
        self.api("accept", {"scan": "s1", "selected": [found.index("a.py")]})
        self.assertEqual(self.api("edit", {"scan": "s1", "path": "a.py"})["marks"], [])

    def test_replace_words_in_many_files(self):
        self.write({"docs/a.md": "# Notes\r\n\r\nWritten by Claude Code\r\n", "docs/b.md": "written by claude code\n\nWritten by Claude Code.\nWritten by Claude Code\n",
                    "docs/c.md": "Reviewer: Claude\n", "x.py": "# Written by Claude Code\nx = 'Written by Claude Code'\n", "paper.tex": "Written by Claude Code.\n",
                    "unseen.txt": "Written by nobody\n"})
        self.scan()
        everything = {"scan": "s1", "words": "Written by Claude Code", "by": "Written by Ann", "paths": ["docs/a.md", "docs/b.md", "docs/c.md", "x.py", "paper.tex"]}

        def find(**body):
            status, content = self.post("find", {**everything, **body})
            self.assertEqual(status, 200, content)
            return json.loads(content.splitlines()[-1])

        found = find()
        self.assertEqual([(f["path"], f["count"], f["caution"] and f["caution"][:15]) for f in found["files"]],
                         [("docs/a.md", 1, None), ("docs/b.md", 2, None), ("x.py", 2, "the text is par"), ("paper.tex", 1, "this is a paper")])
        self.assertEqual([(row["kind"], row["text"]) for row in found["files"][0]["diff"] if row["kind"] in "+-"], [("-", "Written by Claude Code"), ("+", "Written by Ann")])
        self.assertEqual([f["count"] for f in find(exact=False)["files"]], [1, 3, 2, 1])
        self.assertEqual((find(words="Written by nobody")["files"], find(words=".")["files"][0]["count"]), ([], 1))  # a point is a point
        found = find(words="written by claude code", by="Written by Claude Code", exact=False)
        self.assertEqual(([f["path"] for f in found["files"]], found["same"]), (["docs/b.md"], ["docs/a.md", "x.py", "paper.tex"]))
        self.api("find", {**everything, "words": ""}, 400)
        with mock.patch.object(server, "SHOWN_FILES", 1):
            self.assertEqual([(len(f["diff"]) > 0, f["more"] is None) for f in find()["files"]], [(True, False), (False, True), (False, True), (False, True)])

        result = self.api("replace", {**everything, "paths": ["docs/a.md", "docs/b.md", "docs/c.md"]})
        self.assertEqual((result["edited"], result["count"], result["kept"]), (["docs/a.md", "docs/b.md"], 3, []))
        self.assertEqual((self.root / "docs/a.md").read_bytes(), b"# Notes\r\n\r\nWritten by Ann\r\n")
        self.assertEqual((self.root / "docs/b.md").read_text(), "written by claude code\n\nWritten by Ann.\nWritten by Ann\n")
        self.assertIn("Claude", (self.root / "x.py").read_text())
        self.assertNotIn("docs/a.md", [r["finding"]["path"] for r in result["found"]])
        self.assertEqual({r["finding"]["path"] for r in result["found"]}, {"docs/b.md"})
        self.assertEqual(self.api("restore", {"path": result["root"], "backup": result["backup"]})["edited"], ["docs/a.md", "docs/b.md"])
        self.assertIn(b"Written by Claude Code\r\n", (self.root / "docs/a.md").read_bytes())

    def test_look_again_after_cleaning(self):
        self.write({"CLAUDE.md": "", ".cursor/rules": "", "a.py": "# Generated by Grok\nx = 1  # Generated by Qwen\n", "b.py": "# Generated by Grok\n"})
        before = self.scan()[-1]["findings"]
        self.assertEqual([f["path"] for f in before], [".cursor/", "CLAUDE.md", "a.py", "a.py", "b.py"])
        done = self.api("clean", {"scan": "s1", "selected": [0, 1, 2]})
        changed = done["moved"] + done["edited"]
        self.assertEqual(sorted(changed), [".cursor/", "CLAUDE.md", "a.py"])
        self.assertEqual([(r["index"], r["finding"]["line"]) for r in done["found"]], [(2, 1)])
        self.assertEqual((sorted(done["gone"]), done["turn"]), ([0, 1, 3], 1))
        self.assertEqual([path for path, *_ in self.results()], ["a.py", "b.py"])
        again = self.api("again", {"scan": "s1", "paths": changed})  # as after saving a file in the editor
        self.assertEqual((again["found"], sorted(again["gone"]), again["turn"]), (done["found"], sorted(done["gone"]), 2))
        back = self.api("restore", {"path": str(self.root), "backup": done["backup"], "scan": "s1"})
        self.assertEqual([r["finding"] for r in sorted(back["found"], key=lambda r: r["index"])], before[:4])
        self.assertEqual((back["gone"], back["turn"]), ([], 3))
        exported = json.loads(self.post("export", {"scan": "s1", "format": "json"})[1])["findings"]
        self.assertEqual(exported, before)

    # The user's own phrases

    def phrases(self, *phrases):
        """Save them in the settings, and say what they are called in the results."""
        saved = self.api("save", {"path": str(self.root), "changes": {"custom_phrases": [{"find": find, "replace": by} for find, by in phrases]}})
        return [phrase["id"] for phrase in saved["phrases"]]

    def look(self):
        """What has changed in the results, and all messages."""
        got, content = self.post("look", {"scan": "s1"})
        self.assertEqual(got, 200, content)
        messages = [json.loads(line) for line in content.splitlines()]
        parts = [m for m in messages if m["type"] != "progress"]
        self.assertEqual([m["type"] for m in parts], ["part", "done"])
        self.assertEqual(parts[1]["turn"], parts[0]["turn"] + 1)
        return [r for m in parts for r in m["found"]], [index for m in parts for index in m["gone"]], messages

    def test_phrases_are_found_without_another_scan(self):
        self.write({"a.md": "Written by Gemini.\n\nMade by us.\n", "b.py": "# Made by us\nx = 1\n", "c.txt": "x\n", "d.md": "Written by Claude.\n\nGenerated by Grok\n"})
        self.assertEqual([(f["path"], f["id"]) for f in self.scan()[-1]["findings"]],
                         [("a.md", "gemini-generated-comment"), ("d.md", "claude-generated-comment"), ("d.md", "grok-generated-comment")])
        ids = self.phrases(("made by us", ""))
        self.assertEqual(ids, ["phrase-made-by-us"])
        found, gone, messages = self.look()
        self.assertEqual(([(r["index"], r["finding"]["path"], r["finding"]["id"]) for r in found], gone), ([(3, "a.md", ids[0]), (4, "b.py", ids[0])], []))
        # First come the files that have results already, and what is in them can be used while the others are looked at.
        at = [m["type"] for m in messages].index("part")
        self.assertEqual([(m["with_results"], m["files_done"], m["files_listed"], m["places"]) for m in (messages[at - 1], messages[-2])], [(True, 2, 2, 1), (False, 4, 4, 2)])
        self.assertEqual([r["index"] for r in messages[at]["found"]], [3])
        self.assertEqual({key: messages[-1][key] for key in ("stopped", "files", "turn", "too_many")}, {"stopped": False, "files": 4, "turn": 2, "too_many": []})

        # A phrase with a replacement takes the place of the credit, and what it puts in is left alone from now on.
        self.phrases(("made by us", ""), ("written by gemini", "written by claude"))
        found, gone, _ = self.look()
        self.assertEqual([(r["index"], r["finding"]["path"], r["finding"]["replacement"], r["finding"].get("yours")) for r in found],
                         [(5, "a.md", "Written by Claude", None), (6, "d.md", "", "written by claude")])
        self.assertEqual(gone, [0, 1])
        self.assertIn("have changed in the meantime", self.api("preview", {"scan": "s1", "selected": [0]}, 400)["error"])
        self.assertIn("no longer there", self.api("context", {"scan": "s1", "index": 0}, 400)["error"])

        done = self.api("clean", {"scan": "s1", "selected": [3, 4, 5]})
        self.assertEqual((self.root / "a.md").read_text(), "Written by Claude.\n")
        self.assertEqual((self.root / "b.py").read_text(), "x = 1\n")
        self.assertEqual(([(r["finding"]["id"], r["finding"]["action"]) for r in done["found"]], done["turn"]), ([("claude-generated-comment", "report")], 5))

        # Without the phrases, everything is as it was before them.
        self.assertEqual(self.api("restore", {"path": str(self.root), "backup": done["backup"], "scan": "s1"})["turn"], 6)
        self.phrases()
        self.look()
        self.assertEqual(self.results(), [("a.md", 1, "gemini-generated-comment", ""), ("d.md", 1, "claude-generated-comment", ""), ("d.md", 3, "grok-generated-comment", "")])
        self.assertEqual(self.look()[:2], ([], []))

    def test_a_phrase_inside_a_credit(self):
        self.write({"a.md": "Generated by Claude Code; no human has reviewed it.\n"})
        self.scan()
        ids = self.phrases(("no human has reviewed it", ""))
        [change] = self.look()[0]
        self.assertEqual((change["index"], change["finding"]["id"], change["finding"]["covers"]), (0, "claude-generated-comment", ids))
        self.phrases()
        [change] = self.look()[0]
        self.assertNotIn("covers", change["finding"])

    def test_stop_looking_for_phrases(self):
        self.write({f"{i % 20}/{i}.txt": "x" for i in range(2000)})
        self.write({"0/0.txt": "made by us\n", "9/9.txt": "Generated by Grok, made by us\n", "19/99.txt": "made by us\n"})
        self.scan()
        self.phrases(("made by us", ""))
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        slow = server.engine.is_binary
        with mock.patch.object(server.engine, "is_binary", lambda data: time.sleep(0.001) or slow(data)):
            connection.request("POST", "/api/look", json.dumps({"scan": "s1"}), {"X-Token": self.server.token})
            response = connection.getresponse()
            while json.loads(response.readline()).get("places", 0) < 2:
                pass
            self.api("stop", {"scan": "s1"})
            done = json.loads(response.read().splitlines()[-1])
        self.assertEqual((done["type"], done["stopped"], [r["finding"]["path"] for r in done["found"]]), ("done", True, ["0/0.txt"]))
        self.assertLess(done["files"], 2000)
        self.assertEqual([path for path, _, id, _ in self.results() if id == "phrase-made-by-us"], ["0/0.txt", "9/9.txt"])
        found, gone, messages = self.look()  # in all files, because the other look did not get to the end
        self.assertEqual(([r["finding"]["path"] for r in found], gone, messages[-1]["stopped"], messages[-1]["files"]), (["19/99.txt"], [], False, 2000))
        found, gone, messages = self.look()  # and now there is nothing new
        self.assertEqual((found, gone, messages[-1]["files"]), ([], [], 0))

    def test_looking_for_phrases_needs_a_scan(self):
        self.assertIn("no longer in memory", self.api("look", {"scan": "s1"}, 400)["error"])
        self.scan()
        self.write({".llmscanrc.json": '{"custom_phrases": [{"find": "a"}]}'})
        self.assertIn("only one letter", self.api("look", {"scan": "s1"}, 400)["error"])
        self.assertIn("only one letter", self.api("config", {"path": str(self.root)})["problem"])

    def test_a_file_that_is_cleaned_while_phrases_are_looked_for(self):
        """What was read before the file changed must not come back."""
        self.write({"a.md": "Made by us\n", "b.md": "Made by us\n\nGenerated by Grok\n"})
        self.scan()
        self.phrases(("made by us", ""))
        scan, look = self.server.scans["s1"], server.engine.scan

        def cleaned_meanwhile(root, options, **more):
            result = look(root, options, **more)
            if more.get("only_with") and more.get("files") is None:
                self.write({"a.md": "x\n", "b.md": "x\n"})
                scan.again(["a.md", "b.md"])
            return result

        with mock.patch.object(server.engine, "scan", cleaned_meanwhile):
            self.assertEqual(self.post("look", {"scan": "s1"})[0], 200)
        self.assertEqual(self.results(), [])

    def test_words_of_a_file_name_are_marked(self):
        text = '{"model": "Qwen3-8B",\n "note": "\U0001f642 run_qwen_body"}\n'
        self.write({"qwen_body.json": text})
        self.scan()
        marks = self.api("edit", {"scan": "s1", "path": "qwen_body.json"})["marks"]
        units = text.encode("utf-16-le")
        self.assertEqual([(units[2 * m["start"]:2 * m["end"]].decode("utf-16-le"), m["what"]) for m in marks],
                         [("Qwen3-8B", "Qwen model name"), ("qwen", "")])

    # Cleaning

    def test_preview_clean_and_undo(self):
        self.write({"CLAUDE.md": "notes", "a.py": "# Generated by Grok\nx = 1\n", "b.py": 'T = """\n# Generated by Grok\n"""\n'})
        findings = self.scan()[-1]["findings"]
        everything = {"scan": "s1", "selected": list(range(len(findings)))}
        preview = self.api("preview", everything)
        self.assertEqual(preview["moves"], [{"path": "CLAUDE.md", "files": 1, "lock": None}])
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

    # What is only reported

    def test_words_that_are_only_reported(self):
        before = {"a.md": "Reviewer: Claude\n\nSeen by the lead (Claude Code), then merged.\n", "b.json": '{"written_by": "Claude Code"}\n',
                  "c.py": "import claude\nWHO = 'Claude'\n", "d.md": "Generated by Grok\n\nEnd\n", "ask_claude.txt": "Hi\n"}
        self.write(before)
        findings = self.scan()[-1]["findings"]
        self.assertEqual([(f["path"], f["action"], f.get("stays", False)) for f in findings if f["path"] in ("ask_claude.txt", "d.md")], [("ask_claude.txt", "report", True), ("d.md", "strip", False)])
        body = {"scan": "s1", "selected": [i for i, f in enumerate(findings) if not f.get("stays")]}
        preview = self.api("preview", body)
        self.assertEqual(preview["words"], [["Claude", 2, 2], ["Claude Code", 2, 2]], "without the name of the module")
        self.assertEqual([edit["path"] for edit in preview["edits"]], ["a.md", "b.json", "d.md"])
        [held] = preview["held"]
        self.assertEqual((held["path"], held["why"], held["names"]), ("c.py", {"needed": "the words are outside of comments, where a program may need them"}, 1))

        body["put"] = {"Claude": None, "Claude Code": "Ann"}
        preview = self.api("preview", body)
        self.assertEqual([(edit["path"], edit["count"], [row["text"] for row in edit["diff"] if row["kind"] == "+"]) for edit in preview["edits"]],
                         [("a.md", 1, ["Seen by the lead (Ann), then merged."]), ("b.json", 1, ['{"written_by": "Ann"}']), ("d.md", 1, [])])
        self.assertEqual((len(preview["words"]), preview["held"], preview["kept"]), (2, [], []), "words that stay are listed as well")
        done = self.api("clean", body)
        self.assertEqual((done["edited"], done["kept"]), (["a.md", "b.json", "d.md"], []))
        self.assertEqual((self.root / "a.md").read_text(), "Reviewer: Claude\n\nSeen by the lead (Ann), then merged.\n")
        self.assertEqual({(path, id) for path, _, id, _ in self.results()}, {("a.md", "claude-generated-comment"), ("c.py", "claude-mention"), ("ask_claude.txt", "claude-named-file")})
        self.api("restore", {"path": str(self.root), "backup": done["backup"], "scan": "s1"})
        self.assertEqual({path: (self.root / path).read_text() for path in before}, before)

    def test_words_that_a_program_may_need(self):
        self.write({"c.py": "import claude\nWHO = 'Claude'\n"})
        self.scan()
        body = {"scan": "s1", "selected": [0], "put": {"Claude": "Ann"}}
        for insist in ([], ["locked", "pinned"]):
            self.assertEqual(self.api("clean", {**body, "insist": insist})["edited"], [])
        self.assertEqual(self.api("clean", {**body, "insist": ["needed"]})["edited"], ["c.py"])
        self.assertEqual((self.root / "c.py").read_text(), "import claude\nWHO = 'Ann'\n")

    def test_other_words_are_not_worked_out_twice(self):
        self.write({f"{i}.md": "Reviewer: Claude\n" for i in range(3)})
        self.scan()
        body, scan = {"scan": "s1", "selected": [0, 1, 2]}, self.server.scans["s1"]
        with mock.patch.object(cleaner, "Picked", side_effect=cleaner.Picked) as read, mock.patch.object(cleaner, "plan", side_effect=cleaner.plan) as planned:
            for by in ("", "A", "An", "Ann"):
                self.api("preview", {**body, "put": {"Claude": by}})
            self.assertEqual((read.call_count, planned.call_count), (3, 4))
            self.assertEqual(self.api("clean", {**body, "put": {"Claude": "Ann"}})["edited"], ["0.md", "1.md", "2.md"])
            self.assertEqual((read.call_count, planned.call_count), (3, 4))
        self.assertEqual((scan.reviewed, scan.picked, (self.root / "1.md").read_text()), (None, None, "Reviewer: Ann\n"))

    def test_changes_that_are_sent_later(self):
        self.write({f"{i:03}.md": f"Reviewer: Claude\nStep {i}\n" for i in range(server.SHOWN_FILES + 5)})
        findings = self.scan()[-1]["findings"]
        body = {"scan": "s1", "selected": [*range(len(findings))]}
        edits = self.api("preview", body)["edits"]
        self.assertEqual([edit["more"] for edit in edits], [0] * server.SHOWN_FILES + [None] * 5)
        self.assertEqual(edits[-1]["diff"], [])
        [change] = [self.api("change", {"scan": "s1", "path": edits[-1]["path"]})]
        self.assertEqual((change["path"], [(row["kind"], row["text"]) for row in change["diff"]], change["more"]), ("104.md", [("-", "Reviewer: Claude"), (" ", "Step 104")], 0))
        self.write({"other.md": "x\n"})
        self.api("change", {"scan": "s1", "path": "other.md"}, 400)
        self.api("cancel", {"scan": "s1"})
        self.assertIn("open it again", self.api("change", {"scan": "s1", "path": "104.md"}, 400)["error"])

    def test_wrong_words(self):
        self.write({"a.md": "Reviewer: Claude\n"})
        self.scan()
        for put in ([], "x", {"Claude": 1}, {"Claude": ["Ann"]}, {"Claude": "Ann\nLee"}, {"Claude": "\x1b[0m"}):
            for name in ("preview", "clean"):
                self.api(name, {"scan": "s1", "selected": [0], "put": put}, 400)
        self.assertEqual((self.root / "a.md").read_text(), "Reviewer: Claude\n")

    # How far that is

    def many(self, count=40):
        """A project with that many files to edit, one to move and one that is left alone. Returns the results."""
        self.write({f"d{i % 4}/{i:03}.py": f"# Generated by Grok\nx = {i}  # Generated by Qwen\n" for i in range(count)})
        self.write({"CLAUDE.md": "notes", "z/kept.py": 'T = """\n# Generated by Grok\n"""\n'})
        return self.scan()[-1]["findings"]

    def follow(self, name, body):
        """All messages of the scanner, and the last one."""
        with mock.patch.object(cleaner.Progress, "PAUSE", 0):
            status, content = self.post(name, body)
        self.assertEqual(status, 200, content)
        *messages, last = [json.loads(line) for line in content.splitlines()]
        self.assertEqual({m["type"] for m in messages} | {last["type"]}, {"progress", "done"} if messages else {"done"})
        shares = [m["share"] for m in messages if m["share"] is not None]
        self.assertEqual((shares, shares[-1:]), (sorted(shares), [1]))
        return messages, last

    @staticmethod
    def folders_of(messages):
        """How far each folder was at the end, after making sure that it never went back."""
        rows = [m["folders"]["rows"] for m in messages]
        for before, after in zip(rows, rows[1:]):
            assert [row[:2] for row in before] == [row[:2] for row in after]
            assert all(a[2] >= b[2] and a[3] >= b[3] and a[1] >= a[2] + a[3] for b, a in zip(before, after)), (before, after)
        assert messages[-1]["share"] < 1 or all(files == done + left for _, files, done, left in rows[-1]), rows[-1]
        return messages[-1]["folders"]["above"], rows[-1]

    def test_the_page_sees_how_far_it_is(self):
        findings = self.many()
        files = sorted({f["path"] for f in findings})
        everything = {"scan": "s1", "selected": list(range(len(findings)))}
        messages, review = self.follow("preview", everything)
        self.assertEqual((messages[0]["steps"], {m["step"] for m in messages}), (["lists", "check"], {"lists", "check"}))
        folders = [["", 1, 1, 0], *(["d%d/" % i, 10, 10, 0] for i in range(4))]
        self.assertEqual((self.folders_of(messages), len(review["edits"])), (("", [*folders, ["z/", 1, 0, 1]]), 40))

        messages, done = self.follow("clean", everything)
        self.assertEqual((messages[0]["steps"], list(dict.fromkeys(m["step"] for m in messages))), (["copy", "change", "move"],) * 2)
        self.assertEqual(self.folders_of(messages), ("", [*folders[1:], folders[0], ["z/", 1, 0, 1]]))  # in the order of the work
        self.assertEqual({row[2] for m in messages if m["step"] == "copy" for row in m["folders"]["rows"]}, {0}, "only saved, not cleaned yet")
        self.assertTrue(next(m for m in messages if m["step"] == "change")["share"] < 0.1, "saving the originals takes less time than changing them")
        self.assertEqual((len(done["edited"]), done["moved"], done["stopped"], done["found"][0]["finding"]["path"] if done["found"] else None), (40, ["CLAUDE.md"], False, None))
        self.assertEqual(self.results(), [("z/kept.py", 2, "grok-generated-comment", "")])

        messages, back = self.follow("restore", {"path": str(self.root), "backup": done["backup"], "scan": "s1"})
        self.assertEqual((messages[0]["steps"], self.folders_of(messages), len(back["found"])), (["back"], ("", [*folders[1:], folders[0]]), 81))
        self.assertEqual(self.results(), [(f["path"], f["line"], f["id"], "") for f in findings])
        messages, _ = self.follow("replace", {"scan": "s1", "paths": [*files[2:10], "z/kept.py"], "words": "Generated", "by": "Written"})
        self.assertEqual((messages[0]["steps"], self.folders_of(messages)), (["find", "copy", "change"], ("", [["d0/", 8, 8, 0], ["z/", 1, 1, 0]])))

    def test_the_folders_in_the_chart(self):
        def rows(paths, done=(), left=()):
            folders = server._Folders(paths)
            folders.count(list(done), True)
            folders.count(list(left), False)
            return tuple(folders.told().values())
        self.assertEqual(rows([]), ("", []))
        self.assertEqual(rows(["a.py", "b/c.py", "b/d/", ".claude/"], ["b/d/", ".claude/"], ["a.py"]), ("", [["", 2, 1, 1], ["b/", 2, 1, 0]]))
        self.assertEqual(rows(["x/ab/1", "x/ac/2/", "x/ac/d/3", "x/e/"]), ("x/", [["ab/", 1, 0, 0], ["ac/", 2, 0, 0], ["", 1, 0, 0]]))
        self.assertEqual(rows(["x/y/1", "x/y/2"], ["x/y/2"]), ("x/y/", [["", 2, 1, 0]]))
        many = [f"{chr(97 + i)}/{n}" for i in range(12) for n in range(i % 5 + 1)]
        above, told = rows(many, many[:20], many[20:])
        self.assertEqual((len(told), told[-1][0], sum(row[1] for row in told), sum(row[2] for row in told), sum(row[3] for row in told)), (8, None, len(many), 20, len(many) - 20))
        self.assertEqual([row[0] for row in told[:-1]], sorted(row[0] for row in told[:-1]))

    def test_the_review_is_not_worked_out_twice(self):
        self.many(3)
        body, plan = {"scan": "s1", "selected": [1, 2, 3]}, cleaner.plan
        with mock.patch.object(cleaner, "plan", side_effect=plan) as planned:
            self.api("preview", body)
            self.write({"d0/000.py": "x = 'mine'\n"})
            done = self.api("clean", body)
            self.assertEqual((planned.call_count, done["edited"], done["kept"]), (1, ["d1/001.py"], [["d0/000.py", "changed in the meantime"]]))
            self.assertEqual((self.root / "d0/000.py").read_text(), "x = 'mine'\n")
            self.assertIsNone(self.server.scans["s1"].reviewed)
            self.api("restore", {"path": str(self.root), "backup": done["backup"], "scan": "s1"})

            self.api("preview", {**body, "selected": [3, 4]})
            self.api("clean", {**body, "selected": [3]})  # something else than what was reviewed
            self.assertEqual(planned.call_count, 3)
            self.api("preview", {**body, "selected": [5]})
            self.api("cancel", {"scan": "s1"})
            self.assertIsNone(self.server.scans["s1"].reviewed)
            self.api("preview", {**body, "selected": [5]})
            self.api("again", {"scan": "s1", "paths": ["d1/001.py"]})  # the numbers may stand for something else now
            self.api("clean", {**body, "selected": [5]})
            self.assertEqual(planned.call_count, 6)

    def slow_cleaner(self):
        """Let the cleaner take longer for every file."""
        for owner, name in ((cleaner.Picked, "edit"), (cleaner, "_overwrite")):
            real = getattr(owner, name)
            patch = mock.patch.object(owner, name, lambda *args, real=real, **more: time.sleep(0.005) or real(*args, **more))
            patch.start()
            self.addCleanup(patch.stop)

    def test_stop(self):
        before = self.many(120)
        everything = {"selected": list(range(len(before)))}
        self.slow_cleaner()
        response = self.start("preview", everything)
        self.assertEqual(self.until(response, "check", 5)["type"], "progress")
        self.api("stop", {"work": "somebody else's"})
        self.api("stop", {"work": "w1"})
        last = json.loads(response.read().splitlines()[-1])
        self.assertEqual((last["type"], last["stopped"], last["backup"]), ("done", True, None))
        self.assertEqual(self.api("backups", {"path": str(self.root)})["backups"], [])

        response = self.start("clean", everything)
        self.assertEqual(self.until(response, "change", 10)["type"], "progress")
        self.api("stop", {"work": "w1"})
        last = json.loads(response.read().splitlines()[-1])
        self.assertTrue(last["stopped"])
        self.assertTrue(10 <= len(last["edited"]) < 120, len(last["edited"]))
        self.assertEqual((last["moved"], self.server.works), ([], {}))
        # The results fit what is in the files, although it was stopped.
        shown = self.results()
        self.assertEqual({path for path, *_ in shown}, {f["path"] for f in before}.difference(last["edited"]))
        self.assertEqual(shown, [(f["path"], f["line"], f["id"], "") for f in self.scan(id="s2")[-1]["findings"]])
        self.api("restore", {"path": str(self.root), "backup": last["backup"], "scan": "s1"})
        self.assertEqual(self.scan(id="s3")[-1]["findings"], before)

    def test_closing_the_page_in_the_meantime(self):
        """Working something out for the page ends with it. But what the user has asked for is done."""
        found = self.many(120)
        self.slow_cleaner()
        for name, step in (("preview", "check"), ("clean", "check")):
            response = self.start(name, {"selected": list(range(len(found)))})
            self.assertEqual(self.until(response, step, 5)["type"], "progress")
            response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
            response.close()
            deadline = time.monotonic() + 8
            while self.server.works and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(self.server.works, {})
            self.assertEqual(len(self.results()), 1 if name == "clean" else len(found))
        with self.server.changing:
            self.assertEqual([b["edited"] for b in cleaner.backups(self.root)], [120])
        self.assertEqual([f["path"] for f in self.scan()[-1]["findings"]], ["z/kept.py"])

    def test_something_goes_wrong_in_the_middle(self):
        self.many(3)
        with mock.patch.object(cleaner, "_back_up", side_effect=cleaner.CleanError("nothing was changed, the disk is full")):
            status, content = self.post("clean", {"scan": "s1", "selected": [1]})
        self.assertEqual((status, json.loads(content.splitlines()[-1])), (200, {"type": "error", "message": "nothing was changed, the disk is full"}))
        self.assertIn("no backup called", self.api("restore", {"path": str(self.root), "backup": "x"}, 400)["error"])

    def test_an_older_backup_adds_to_the_results(self):
        """What comes back was cleaned before this scan, which has never seen it."""
        found = self.many(2)
        self.write({".claude/agents/a.md": "", ".claude/settings.json": "{}"})
        everything = [f["path"] for f in self.scan()[-1]["findings"]]
        self.assertEqual(everything[0], ".claude/")
        backup = self.api("clean", {"scan": "s1", "selected": list(range(len(everything)))})["backup"]
        self.assertEqual([f["path"] for f in self.scan(id="s2")[-1]["findings"]], ["z/kept.py"])
        back = self.api("restore", {"path": str(self.root), "backup": backup, "scan": "s2"})
        self.assertEqual(sorted(r["finding"]["path"] for r in back["found"]), sorted(path for path in everything if path != "z/kept.py"))
        self.assertEqual(len(everything), len(found) + 1)
        folder = next(r["finding"] for r in back["found"] if r["finding"]["path"] == ".claude/")
        self.assertEqual((folder["count"], folder["action"]), (2, "move"))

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

    def test_other_words_are_pointed_out_as_a_whole(self):
        for before, after, was, now in (("by Claude Code (1)", "by Ann Lee (1)", "Claude Code", "Ann Lee"), ("by Claude, 2", "by Carl, 2", "Claude", "Carl"), ("x = 'gemini'", "x = 'gemma'", "gemini", "gemma"),
                                        ("a b", "a new b", "", "new "), ("Seen by Claude", "Seen by Cla", "ude", ""), ("in /tmp/claude-1/x", "in /tmp/work/x", "claude-1", "work")):
            with self.subTest(before=before):
                rows = server._diff(cleaner.Edit("a", f"{before}\n".encode(), f"{after}\n".encode(), 1))
                self.assertEqual([row["text"][slice(*row["part"])] for row in rows], [was, now])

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
        reason = "its checksum is recorded in SHA256SUMS"
        for _ in range(2):  # the second time, what was worked out for the review is not used
            preview = self.api("preview", body)
            [held] = preview.pop("held")
            self.assertEqual(preview, {"words": [], "moves": [], "edits": [], "kept": [["a.py", reason]], "all_lists": True})
            self.assertEqual((held["path"], held["why"], held["count"], [row["kind"] for row in held["diff"]]), ("a.py", {"pinned": reason}, 1, ["-", " "]))
            for insist in ([], ["locked"]):
                self.assertEqual(self.api("clean", {**body, "insist": insist})["edited"], [])
        self.assertEqual(self.api("clean", {**body, "insist": ["pinned"]})["edited"], ["a.py"])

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
        (home / "a.py").write_text("# Generated by Grok\n")
        self.scan(path="~")
        for name, body in {"edit": {"path": "a.py"}, "find": {"paths": ["a.py"], "words": "Grok", "by": "Ann"}, "replace": {"paths": ["a.py"], "words": "Grok", "by": "Ann"}}.items():
            self.assertIn("not a project folder", self.api(name, {"scan": "s1", **body}, 400)["error"])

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
        self.assertEqual(self.api("config", where), {"root": str(self.root), "exists": False, "config": {}, "problem": None, "phrases": [], "accepted": []})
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
        table = self.page[self.page.index('class="outcomes"', self.page.index('id="view-about"')):self.page.index("Other words, and other changes")]
        actions = {"Moved to the backup": "move", "Text removed": "strip", "Cut out if you tick it": "suggest", "Only reported, until you tick it": "report"}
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
