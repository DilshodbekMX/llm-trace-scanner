"""The web interface, served to this computer only.

The page can read and change files, so every request has to prove that it comes from the page itself: it must carry
the token that was put into the page and name this server as its host. Other web sites can do neither.
"""

from __future__ import annotations

import argparse
import errno
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import traceback
import webbrowser
from collections import OrderedDict
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import groupby
from pathlib import Path
from typing import Any, Optional

from llmscan import __version__, cleaner, config, engine, report
from llmscan.matcher import decode
from llmscan.rules import FILENAME_RULES, MOVE, PATH_RULES, RULE_IDS, SEVERITY, STRIP, SUGGEST, TEXT_RULES, TOOLS

PORT = 8577
STATIC = Path(__file__).parent / "static"
TYPES = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml", ".woff2": "font/woff2"}
FILES = {"/": (STATIC / "index.html", "text/html"),
         **{f"/{path.relative_to(STATIC).as_posix()}": (path, TYPES[path.suffix]) for path in STATIC.rglob("*") if path.suffix in TYPES}}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}
MAX_BODY = 4 * 1024 * 1024
KEEP_SCANS = 4
DIFF_LINES = 300
AROUND = 6  # lines before and after a finding
FIRST_LINES = 40  # of a file that is a trace as a whole
LONG_LINE = 400  # characters; of longer lines the page gets what surrounds the part that matters


class BadRequest(ValueError):
    pass


@dataclass
class Scan:
    root: Path
    options: engine.Options
    stop: threading.Event = field(default_factory=threading.Event)
    findings: list[engine.Finding] = field(default_factory=list)  # what the page has been told so far
    result: Optional[engine.ScanResult] = None  # set when the scan is over
    recorded: Optional[cleaner.Checksums] = None

    def checksums(self, ignore: bool) -> cleaner.Checksums:
        """The checksums that cleaning must not break, looked up once per scan."""
        if ignore:
            return cleaner.Checksums()
        if self.recorded is None:
            self.recorded = cleaner.recorded_checksums(self.root)
        return self.recorded


def _get(body: dict, key: str, kind: type, default: Any = None) -> Any:
    value = body.get(key, default)
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise BadRequest(f"{key} is missing or has the wrong type")
    return value


def _strings(body: dict, key: str) -> list[str]:
    value = _get(body, key, list, [])
    if not all(isinstance(item, str) for item in value):
        raise BadRequest(f"{key} must be a list of strings")
    return value


def _folder(body: dict) -> Path:
    typed = _get(body, "path", str).strip()
    if not typed:
        raise BadRequest("enter the folder to scan")
    path = Path(typed).expanduser()
    if not path.is_absolute():
        raise BadRequest("enter the full path of the folder, starting with / or ~")
    if not path.is_dir():
        raise BadRequest(f"there is no folder {typed}")
    return path.resolve()


def suggest_folders(typed: str) -> list[str]:
    """Folders that could complete what was typed, written the way it was typed."""
    head, _, start = typed.rpartition("/")
    parent = Path(head + "/").expanduser()
    if not parent.is_absolute():
        return []
    try:
        names = [e.name for e in os.scandir(parent)
                 if e.name.lower().startswith(start.lower()) and e.name.startswith(".") <= start.startswith(".") and e.is_dir()]
    except OSError:
        return []
    return [f"{head}/{name}" for name in sorted(names, key=str.lower)[:50]]


def _dialog(start: str) -> Optional[list[str]]:
    """The command that shows this desktop's own folder dialog."""
    if sys.platform == "darwin":
        return ["osascript", "-e", 'POSIX path of (choose folder with prompt "Choose a project")']
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return None
    if shutil.which("zenity"):
        return ["zenity", "--file-selection", "--directory", "--title=Choose a project", f"--filename={start}/"]
    if shutil.which("kdialog"):
        return ["kdialog", "--title", "Choose a project", "--getexistingdirectory", start]
    return None


def _excerpt(line: str, part: Optional[tuple[int, int]] = None) -> dict:
    """A line for the page, shortened when it is long, and which part of it to point out."""
    start, end = part or (0, 0)
    left, right = 0, len(line)
    if len(line) > LONG_LINE:
        left = max(start - LONG_LINE // 3, 0)
        right = min(max(end + LONG_LINE // 3, left + LONG_LINE), left + 4 * LONG_LINE, len(line))
    shift = (left > 0) - left
    return {"text": "\u2026" * (left > 0) + line[left:right] + "\u2026" * (right < len(line)),
            "part": part and (start + shift, min(end, right) + shift)}


def _slide(text: str, start: int, end: int) -> int:
    """How far to the left a cut can be shown so that it starts with a word: a=[1&a=]2 is the same cut as [a=1&]a=2."""
    back = 0
    while 0 < start - back and text[start - back - 1] == text[end - back - 1]:
        back += 1
        if text[start - back].isalnum() and not re.match(r"\w", text[start - back - 1:start - back]):
            return back
    return 0


def _diff(edit: cleaner.Edit, context: int = 2) -> list[dict]:
    """The lines that change and their neighbours, numbered as in the file before the change."""
    rows: list[dict] = []
    number = 0
    for line in edit.diff(context):
        kind, text = line[0], line[1:]
        if kind == "@":
            number = int(re.findall(r"\d+", text)[0])
            if rows:
                rows.append({"kind": kind, "line": None, "text": ""})
            continue
        rows.append({"kind": kind, "line": number if kind != "+" else None, "text": text})
        number += kind != "+"

    for changed, run in groupby(rows, key=lambda row: row["kind"] in "-+"):
        if not changed:
            continue
        old, new = [], []
        for row in run:
            (new if row["kind"] == "+" else old).append(row)
        dropped, at = len(old) - len(new), 0
        for i, row in enumerate(new):  # find the line it was before; lines that are gone altogether come in between
            candidates = old[at:i + dropped + 1]
            if not candidates:
                break
            shared = [cleaner.common_ends(before["text"], row["text"]) for before in candidates]
            best = max(range(len(shared)), key=lambda n: sum(shared[n]))
            start, end = shared[best]
            back = _slide(candidates[best]["text"], start, len(candidates[best]["text"]) - end) if start + end == len(row["text"]) else 0
            for one in (candidates[best], row):
                one["part"] = start - back, len(one["text"]) - end - back
            at += best + 1
    return [{**row, **_excerpt(row["text"], row.get("part"))} for row in rows]


def _context(scan: Scan, finding: engine.Finding) -> dict:
    """What surrounds a finding: the lines around a text, the start of a file or the files in a folder.

    For a text that can be removed, the lines show what cleaning only this one would change.
    """
    path = cleaner.locate(scan.root, finding.path)
    if path.is_dir():
        inside = []
        for base, dirs, files in os.walk(path):
            dirs.sort()
            inside += [report.printable(os.path.relpath(os.path.join(base, f), path)) for f in sorted(files)]
            if len(inside) > 200:
                break
        return {"files": inside[:200], "more": len(inside) > 200}
    with open(path, "rb") as f:
        data = f.read(scan.options.max_file_size)
    if engine.is_binary(data):
        return {"lines": [], "refused": None}
    refused = None
    if finding.action in (STRIP, SUGGEST):
        try:
            plan = cleaner.plan(scan.root, [finding], scan.options, checksums={})
            if plan.edits:
                return {"lines": _diff(plan.edits[0], AROUND), "refused": None}
            refused = plan.kept[0][1]
        except cleaner.CleanError as e:
            refused = str(e)
    lines = decode(data)[0].split("\n")
    focus = finding.line
    first = max(focus - AROUND - 1, 0) if focus else 0
    shown = []
    for number, line in enumerate(lines[first:first + (2 * AROUND + 1 if focus else FIRST_LINES)], first + 1):
        part = None
        if number == focus:
            trace = finding.match[slice(*finding.highlight or (None,))]
            at = line.find(trace, finding.column - 1)
            part = (at, at + len(trace)) if at >= 0 else None
        shown.append({"kind": " ", "line": number, **_excerpt(line.rstrip("\r"), part)})
    return {"lines": shown, "refused": refused}


class Handler(BaseHTTPRequestHandler):
    server: "Server"
    server_version = "llm-trace-scanner"
    sys_version = ""
    timeout = 60

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _trusted(self) -> bool:
        """Whether the browser really wanted this server, and not a name that someone pointed at it."""
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        return host in self.server.hosts and origin in (None, f"http://{host}")

    def _send(self, status: int, content: bytes, kind: str, extra: Optional[dict[str, str]] = None) -> None:
        self.send_response(status)
        for name, value in {**HEADERS, **(extra or {})}.items():
            self.send_header(name, value)
        self.send_header("Content-Type", kind if kind.startswith("font/") else f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def _json(self, data: Any, status: int = 200) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def do_GET(self) -> None:
        if not self._trusted():
            return self._error(403, "open this page at the address shown in the terminal")
        found = FILES.get(self.path.split("?", 1)[0])
        if not found:
            return self._error(404, "not found")
        path, kind = found
        content = path.read_bytes()
        if kind == "text/html":
            for key, value in (("TOKEN", self.server.token), ("START", self.server.start), ("VERSION", __version__)):
                content = content.replace(f"{{{{{key}}}}}".encode(), html.escape(value).encode())
        self._send(200, content, kind, {"Cache-Control": "max-age=86400"} if kind.startswith("font/") else None)

    do_HEAD = do_GET

    def do_POST(self) -> None:
        token = self.headers.get("X-Token", "")
        if not self._trusted() or not secrets.compare_digest(token.encode(), self.server.token.encode()):
            return self._error(403, "this page is from an earlier start of the scanner, reload it")
        run = getattr(self, "api_" + self.path.removeprefix("/api/"), None) if self.path.startswith("/api/") else None
        if run is None:
            return self._error(404, "not found")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._error(411, "the length is missing")
        if not 0 <= length <= MAX_BODY:
            return self._error(413, "the request is too large")
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise BadRequest("the request must be a JSON object")
            run(body)
        except (BadRequest, config.ConfigError, cleaner.CleanError, OSError, json.JSONDecodeError) as e:
            if isinstance(e, (BrokenPipeError, ConnectionResetError)):
                return
            self._error(400, str(e))
        except Exception:
            traceback.print_exc()
            self._error(500, "something went wrong, the details are in the terminal")

    def _scan_of(self, body: dict, finished: bool = True) -> Scan:
        scan = self.server.scans.get(_get(body, "scan", str))
        if scan is None:
            raise BadRequest("this scan is no longer available, scan again")
        if finished and scan.result is None:
            raise BadRequest("the scan is still running")
        return scan

    def _selected(self, body: dict, finished: bool = True) -> tuple[Scan, list[engine.Finding]]:
        scan = self._scan_of(body, finished)
        findings = scan.findings
        chosen = _get(body, "selected", list)
        if not all(type(i) is int and 0 <= i < len(findings) for i in chosen):
            raise BadRequest("selected must be a list of result numbers")
        return scan, [findings[i] for i in sorted(set(chosen))]

    def api_info(self, body: dict) -> None:
        self._json({
            "tools": [{"id": t.id, "label": t.label, "paths": [r.pattern for r in PATH_RULES if r.tool == t.id and r.action == MOVE],
                       "text": sum(r.tool == t.id for r in (*TEXT_RULES, *FILENAME_RULES))} for t in TOOLS],
            "rules": sorted(RULE_IDS), "severities": SEVERITY, "skipped": sorted(engine.SKIP_DIRS),
            "browse": _dialog("") is not None,
        })

    def api_folders(self, body: dict) -> None:
        self._json({"folders": suggest_folders(_get(body, "path", str))})

    def api_browse(self, body: dict) -> None:
        start = Path(_get(body, "path", str) or "~").expanduser()
        command = _dialog(str(start if start.is_dir() else Path.home()))
        if command is None:
            raise BadRequest("no folder dialog is installed, type the path instead")
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self._json({"path": done.stdout.strip().rstrip("/") or None if done.returncode == 0 else None})

    def api_scan(self, body: dict) -> None:
        root = _folder(body)
        scan = Scan(root, engine.options_for(root, tools=_strings(body, "tools"), exclude=_strings(body, "exclude")))
        self.server.remember(_get(body, "id", str), scan)
        self.send_response(200)
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()

        def send(kind: str, data: dict) -> None:
            try:
                self.wfile.write(json.dumps({"type": kind, **data}).encode() + b"\n")
                self.wfile.flush()
            except OSError:
                scan.stop.set()  # the page was closed

        def progress(data: dict) -> None:
            scan.findings += data["found"]
            send("progress", {**data, "found": [f.to_dict() for f in data["found"]]})

        send("start", {"root": str(root)})
        try:
            scan.result = engine.scan(root, scan.options, on_progress=progress, cancelled=scan.stop.is_set)
            totals = scan.result.to_dict()
            del totals["findings"]  # the page already has them
            send("done", totals)
        except Exception as e:
            traceback.print_exc()
            send("error", {"message": f"the scan failed: {e}"})

    def api_stop(self, body: dict) -> None:
        scan = self.server.scans.get(_get(body, "scan", str))
        if scan:
            scan.stop.set()
        self._json({})

    def api_context(self, body: dict) -> None:
        scan = self._scan_of(body, finished=False)
        index = _get(body, "index", int)
        if not 0 <= index < len(scan.findings):
            raise BadRequest("there is no such result")
        self._json(_context(scan, scan.findings[index]))

    def api_preview(self, body: dict) -> None:
        scan, findings = self._selected(body)
        plan = cleaner.plan(scan.root, findings, scan.options, checksums=scan.checksums(body.get("pinned") is True))
        edits = []
        for edit in plan.edits:
            diff = _diff(edit)
            edits.append({"path": edit.path, "count": edit.count, "diff": diff[:DIFF_LINES], "more": max(len(diff) - DIFF_LINES, 0)})
        self._json({"moves": [{"path": m.path, "files": m.files} for m in plan.moves], "edits": edits, "kept": plan.kept,
                    "pinned": plan.pinned, "all_lists": plan.all_lists})

    def api_clean(self, body: dict) -> None:
        scan, findings = self._selected(body)
        with self.server.changing:
            checksums = scan.checksums(body.get("pinned") is True)
            outcome = cleaner.apply(cleaner.plan(scan.root, findings, scan.options, checksums=checksums))
        self._json({"root": str(scan.root), **outcome.to_dict()})

    def api_accept(self, body: dict) -> None:
        """The user says these are no traces: leave them out of future scans."""
        scan, findings = self._selected(body, finished=False)
        with self.server.changing:
            added = config.extend_baseline(scan.root, ((f.path, f.id) for f in findings))
        self._json({"root": str(scan.root), "added": added})

    def api_forget(self, body: dict) -> None:
        """The opposite of accept, for lines of the baseline."""
        with self.server.changing:
            self._json({"removed": config.shrink_baseline(_folder(body), _strings(body, "lines"))})

    def api_backups(self, body: dict) -> None:
        self._json({"backups": cleaner.backups(_folder(body))})

    def api_restore(self, body: dict) -> None:
        root = _folder(body)
        with self.server.changing:
            self._json(cleaner.restore(root, _get(body, "backup", str)).to_dict())

    def api_export(self, body: dict) -> None:
        scan = self._scan_of(body)
        kind = _get(body, "format", str)
        if kind not in report.EXPORTS:
            raise BadRequest(f"unknown format: {kind}")
        extension, media, render = report.EXPORTS[kind]
        self._send(200, render(scan.result).encode("utf-8", "backslashreplace"), media,
                   {"Content-Disposition": f'attachment; filename="ai-traces.{extension}"'})

    def api_config(self, body: dict) -> None:
        root = _folder(body)
        raw = config.read_raw(root)
        try:
            config.load(root)
            problem = None
        except config.ConfigError as e:
            problem = str(e)
        self._json({"root": str(root), "exists": raw is not None, "config": raw or {}, "problem": problem,
                    "accepted": config.baseline_lines(root)})

    def api_save(self, body: dict) -> None:
        self._json({"file": str(config.save(_folder(body), _get(body, "changes", dict)))})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, start: str = ""):
        super().__init__(("127.0.0.1", port), Handler)
        self.start = start
        self.token = secrets.token_urlsafe(24)
        self.hosts = {f"{name}:{self.server_port}" for name in ("127.0.0.1", "localhost")}
        self.scans: "OrderedDict[str, Scan]" = OrderedDict()
        self.changing = threading.Lock()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/"

    def remember(self, key: str, scan: Scan) -> None:
        self.scans[key] = scan
        while len(self.scans) > KEEP_SCANS:
            self.scans.popitem(last=False)[1].stop.set()

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


def listen(port: Optional[int] = None, start: str = "") -> Server:
    """Start on the given port, or on the first free one from the default port upwards."""
    for candidate in [port] if port is not None else range(PORT, PORT + 50):
        try:
            return Server(candidate, start)
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
    raise OSError(f"port {port} is already in use, choose another one with --port" if port is not None
                  else f"ports {PORT} to {PORT + 49} are all in use, choose another one with --port")


def _open(url: str) -> None:
    opener = shutil.which("xdg-open") if sys.platform.startswith("linux") else None
    if opener:
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        webbrowser.open(url)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="llm-scan-ui", description="Open the scanner in the browser.")
    parser.add_argument("path", nargs="?", help="project to fill in")
    parser.add_argument("--port", type=int, help=f"default: {PORT}, or the next free port")
    parser.add_argument("--no-open", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)
    try:
        server = listen(args.port, str(Path(args.path).expanduser().resolve()) if args.path else "")
    except (OSError, OverflowError) as e:
        print(f"llm-scan-ui: {e}", file=sys.stderr)
        return 2
    if args.port is None and server.server_port != PORT:
        print(f"Port {PORT} is in use, so this one runs on port {server.server_port}.")
    print(f"LLM Trace Scanner {__version__} is running at {server.url}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_open:
        _open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
