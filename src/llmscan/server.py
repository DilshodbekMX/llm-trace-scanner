"""The web interface, served to this computer only.

The page can read and change files, so every request has to prove that it comes from the page itself: it must carry
the token that was put into the page and name this server as its host. Other web sites can do neither.
"""

from __future__ import annotations

import argparse
import contextlib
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
import time
import traceback
import webbrowser
from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass, field, fields, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count, groupby
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Union

from llmscan import __version__, cleaner, config, editing, engine, examples, report, saved, unlock
from llmscan.cleaner import LOCKED, NEEDED, PINNED
from llmscan.matcher import decode
from llmscan.rules import (FILENAME_RULES, LOW, MOVE, PATH_RULES, REPORT, RULE_IDS, SEVERITY, STRIP, SUGGEST, TEXT_RULES, TOOLS,
                           Phrase, TextRule, phrase)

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
MAX_BODY = 16 * 1024 * 1024  # a text that is edited comes in one piece
KEEP_SCANS = 4
DIFF_LINES = 300
SHOWN_FILES = 100  # when more files change, the page asks for the changes of the others when it needs them
AROUND = 6  # lines before and after a finding
FIRST_LINES = 40  # of a file that is a trace as a whole, or that is named after a tool
LONG_LINE = 400  # characters; of longer lines the page gets what surrounds the part that matters
AT_ONCE = 5000  # findings in one message, when the results of an earlier scan are sent
VIEWS = {MOVE: "clean", STRIP: "clean", SUGGEST: "sentences", REPORT: "reported"}  # where the page lists them
TOTALS = [f.name for f in fields(engine.ScanResult) if f.name not in ("root", "findings", "read")]
# How long the steps of a change take for the same files, compared with each other, so that the percentage goes up evenly.
# A file is looked at again as soon as it has changed, and that is counted as a part of the change.
FINAL = {"check", "change", "move", "back"}  # after these, a file is done
COSTS = {"lists": 0, "check": 25, "find": 1, "unlock": 0, "copy": 1, "change": 12, "back": 12, "move": 1}


Put = dict[str, Optional[str]]  # what takes the place of words that are only reported: others, nothing, or None when they are to stay


class BadRequest(ValueError):
    pass


def _stamp(root: Path, rel: str) -> Optional[list[int]]:
    """What is different after someone has written to a file. None when it is not there, and nothing to compare for a folder."""
    try:
        got = os.lstat(cleaner.locate(root, rel))
    except (OSError, cleaner.CleanError):
        return None
    return [] if rel.endswith("/") else [got.st_mtime_ns, got.st_ctime_ns, got.st_size]


def _in_order(findings: Iterable[engine.Finding]) -> list[engine.Finding]:
    return sorted(findings, key=lambda f: (f.path, f.line or 0, f.column or 0))


def _told(finding: engine.Finding) -> dict:
    """A finding for the page."""
    own = {"covers": finding.covers, "yours": finding.yours, "stays": not cleaner.can_change(finding)}
    return {**finding.to_dict(), **{key: value for key, value in own.items() if value}}


@dataclass
class Scan:
    root: Path
    options: engine.Options
    asked: dict[str, list[str]] = field(default_factory=dict)  # which tools to look for and what to skip, as the user entered it
    began: float = field(default_factory=time.time)
    stop: threading.Event = field(default_factory=threading.Event)  # for the scan, and later for a look
    findings: list[engine.Finding] = field(default_factory=list)  # what the page has been told so far
    result: Optional[engine.ScanResult] = None  # set when the scan is over
    recorded: Optional[cleaner.Checksums] = None
    gone: set[int] = field(default_factory=set)  # numbers of findings that were edited away
    known: tuple[TextRule, ...] = ()  # the user's phrases and patterns that have been looked for in all files
    looking: threading.Lock = field(default_factory=threading.Lock)
    renewed: set[str] = field(default_factory=set)  # files that were looked at again since the last look began
    turn: int = 0  # how often the results have changed, because the page has to follow in the same order
    stamps: dict[str, Optional[list[int]]] = field(default_factory=dict)  # of the files that have or had a result, when they were read
    over: threading.Event = field(default_factory=threading.Event)  # set when the scan is
    kept: bool = True  # whether the results are kept for the next time
    version: str = __version__  # of the scanner that has scanned
    reviewed: Optional[tuple[tuple, cleaner.Plan]] = None  # what the page shows of a cleaning, and what that is for
    picked: Optional[tuple[tuple, dict[str, cleaner.Picked]]] = None  # the files that were read for it, and the results in them

    @classmethod
    def start(cls, root: Path, tools: list[str], exclude: list[str], **more: Any) -> "Scan":
        return cls(root, engine.options_for(root, tools=tools, exclude=exclude), {"tools": tools, "exclude": exclude}, **more)

    @classmethod
    def reopened(cls, root: Path) -> Optional["Scan"]:
        """The last scan of a folder, the way its results were kept."""
        found = saved.load(root)
        if found is None:
            return None
        head, rest, findings = found
        scan = cls.start(root, head["tools"], head["exclude"], began=head["when"], version=head["version"], findings=findings,
                         gone=set(rest["gone"]), stamps=rest["stamps"], known=config.parse(rest["rules"]).custom_rules)
        scan.result = engine.ScanResult(str(root), _in_order(finding for _, finding in scan.there()), **rest["totals"])
        scan.over.set()
        return scan

    def keep(self) -> bool:
        """Write the results down, so that the page can show them again when the user comes back to this folder."""
        if not self.kept:
            return False
        try:
            accepted = self.options_now().baseline
            sums = Counter(VIEWS[f.action] for _, f in self.there() if f.confidence != LOW and not accepted.covers(f.path, f.id))
            saved.save(self.root, {
                "when": self.began, "version": self.version, "stopped": self.result.stopped, **self.asked, **{view: sums[view] for view in VIEWS.values()},
            }, {
                "totals": {name: getattr(self.result, name) for name in TOTALS}, "rules": config.written(self.known),
                "gone": sorted(self.gone), "stamps": self.stamps,
            }, self.findings)
        except (OSError, config.ConfigError) as e:
            print(f"The results of this scan are not kept for later: {e}", file=sys.stderr)
            return False
        return True

    def catch_up(self, tell: Callable[..., None]) -> bool:
        """Look again at the files that have changed since they were read, and number the results from the first file to the last."""
        changed = [rel for rel, stamp in self.stamps.items() if _stamp(self.root, rel) != stamp]
        if changed:
            self.again(changed, on_progress=lambda data: tell("progress", **{**data, "found": []}), cancelled=self.stop.is_set)
        first = {path: number for number, path in enumerate(dict.fromkeys(finding.path for finding in self.findings))}
        there = sorted((finding for _, finding in self.there()), key=lambda f: (first[f.path], f.line or 0, f.column or 0))
        gone = [self.findings[index] for index in sorted(self.gone)]  # one of them may come back when the user undoes a change
        self.findings, self.gone, self.turn = there + gone, set(range(len(there), len(there) + len(gone))), 0
        return bool(changed)

    def options_now(self) -> engine.Options:
        """The options of the scan, with what the user has hidden since."""
        return replace(self.options, baseline=config.Baseline.load(self.root))

    def add(self, findings: list[engine.Finding]) -> None:
        """What the scan has just found."""
        self.findings += findings
        self.stamps.update({finding.path: _stamp(self.root, finding.path) for finding in findings})

    def there(self) -> list[tuple[int, engine.Finding]]:
        """The results that have not been edited away, with their numbers."""
        return [(index, finding) for index, finding in enumerate(self.findings) if index not in self.gone]

    def again(self, paths: list[str], **watch: Any) -> dict:
        """Look at some files again after a change."""
        renewal = _Renewal(self)
        renewal.look(paths, **watch)
        return renewal.take()

    def _put_in_order(self, new: dict[str, list[engine.Finding]]) -> int:
        """Replace the results for these files in what is exported. Returns the number of this change."""
        self.result.findings = _in_order([f for f in self.result.findings if f.path not in new] + [f for now in new.values() for f in now])
        self.turn += 1
        return self.turn

    def look(self, cfg: config.Config, tell: Callable[..., None], changing: threading.Lock) -> None:
        """Look for the phrases and patterns that the user has added since the scan, and forget those that are gone.

        The files with results come first. They have most of the places, while looking in all the others can take minutes.
        """
        rules = cfg.custom_rules
        new, old = [rule for rule in rules if rule not in self.known], [rule for rule in self.known if rule not in rules]
        put_in = {rule.by for rule in (*new, *old) if isinstance(rule, Phrase) and rule.by}
        ids, own = {rule.id for rule in (*new, *old)}, {rule.id for rule in rules}
        self.options = replace(self.options, custom_rules=rules, severity=cfg.severity)
        self.renewed.clear()
        options, seen, places = self.options_now(), set(), 0
        stamps: dict[str, Optional[list[int]]] = {}

        def run(files: Optional[list[str]] = None) -> engine.ScanResult:
            def progress(data: dict) -> None:
                nonlocal places
                stamps.update({finding.path: _stamp(self.root, finding.path) for finding in data["found"]})
                places += sum(f.path not in seen and not own.isdisjoint((f.id, *f.covers)) for f in data["found"])
                tell("progress", with_results=files is not None, places=places,
                     **{key: data[key] for key in ("path", "share", "files_done", "files_listed", "elapsed")})

            if not new:
                return engine.ScanResult(str(self.root))
            # Also for what they put in, because cleaning has to leave that alone from now on.
            return engine.scan(self.root, options, on_progress=progress, cancelled=self.stop.is_set, files=files, only_with=[*new, *map(phrase, put_in)])

        def take(paths: set[str], findings: Iterable[engine.Finding]) -> dict:
            now: dict[str, list[engine.Finding]] = {rel: [] for rel in sorted(paths.difference(self.renewed))}
            for finding in findings:
                if finding.path in now:
                    now[finding.path].append(finding)
            self.stamps.update({rel: stamps[rel] if rel in stamps else _stamp(self.root, rel) for rel in now})
            return self._take(now)

        there = [finding for _, finding in self.there() if not finding.path.endswith("/")]
        first = run(sorted({f.path for f in there}))
        others = {f.path for f in there if ids.intersection((f.id, *f.covers)) or f.yours in put_in} - first.read
        in_others = engine.scan(self.root, options, files=sorted(others)).findings
        with changing:
            part = take(first.read | others, (*first.findings, *in_others))
        tell("part", **part)
        seen = first.read

        rest = first if first.stopped else run()
        too_many = list(dict.fromkeys(first.too_many + rest.too_many))
        with changing:
            self.known = tuple(rule for rule in rules if rule in self.known) if rest.stopped else rules
            still = {rule.description for rule in rules if rule not in new}
            self.result.too_many = [what for what in self.result.too_many if what in still] + too_many
            part = take(rest.read - seen, rest.findings)
        tell("done", stopped=rest.stopped, files=rest.files_scanned, too_many=too_many, **part)

    def _take(self, new: dict[str, list[engine.Finding]]) -> dict:
        """Put the results for some files in the place of the earlier ones. A number never gets another meaning,
        because the page may be about to clean what it stands for."""
        def key(finding: engine.Finding) -> tuple:
            return finding.path, finding.id, finding.line, finding.column, finding.match, finding.action, finding.replacement

        old = {key(f): i for i, f in enumerate(self.findings) if f.path in new and i not in self.gone}
        found = []
        for finding in (f for findings in new.values() for f in findings):
            index = old.pop(key(finding), len(self.findings))
            same = index < len(self.findings) and _told(self.findings[index]) == _told(finding)
            self.findings[index:index + 1] = [finding]  # at the end, this adds it
            if not same:
                found.append({"index": index, "finding": _told(finding)})
        self.gone.update(old.values())
        return {"found": found, "gone": sorted(old.values()), "turn": self._put_in_order(new)}

    def planned(self, chosen: list[int], put: Put) -> Optional[cleaner.Plan]:
        """What cleaning these results would do, if that was worked out already and nothing has changed since."""
        return self.reviewed[1] if self.reviewed and self.reviewed[0] == (chosen, put, self.turn) else None

    def plan(self, chosen: list[int], put: Put, **watch: Any) -> cleaner.Plan:
        """Work out what cleaning these results would do. That takes a while, so it is remembered from the review until the cleaning."""
        what, findings = (chosen, self.turn), [self.findings[i] for i in chosen]
        if self.recorded is None:
            self.recorded = cleaner.recorded_checksums(self.root, **watch)
        if self.picked is None or self.picked[0] != what:
            self.picked = what, {}
        plan = cleaner.plan(self.root, findings, self.options, checksums=self.recorded, put=put, picked=self.picked[1], **watch)
        self.reviewed = (chosen, put, self.turn), plan
        return plan

    def forget_review(self) -> None:
        """It can be as large as all files that it changes."""
        self.reviewed = self.picked = None


class _Folders:
    """How far some work is in each folder. The folders with the most files are told apart, in the order in which it gets to them."""

    ROWS = 8

    def __init__(self, paths: Iterable[str], left: Iterable[str] = ()):
        left = list(left)
        paths = [*paths, *left]
        above = os.path.commonprefix([self._folder(path) for path in paths])
        self.above = above[:above.rfind("/") + 1]  # the folder that all of them are in
        files = Counter(map(self._row, paths))
        apart = {name for name, _ in files.most_common(self.ROWS if len(files) <= self.ROWS else self.ROWS - 1)}
        self.rows = {name: [name, count, 0, 0] for name, count in files.items() if name in apart}
        if len(apart) < len(files):
            self.rows[None] = [None, sum(files.values()) - sum(row[1] for row in self.rows.values()), 0, 0]
        self.count(left, False)

    @staticmethod
    def _folder(path: str) -> str:
        return path[:path.rstrip("/").rfind("/") + 1]

    def _row(self, path: str) -> str:
        """The folder right below, or nothing for a file that is in none of them."""
        below = path[len(self.above):].rstrip("/")
        return below[:below.find("/") + 1]

    def count(self, paths: list[str], done: bool) -> None:
        for path in paths:
            name = self._row(path)
            self.rows[name if name in self.rows else None][2 if done else 3] += 1

    def told(self) -> dict:
        """Name, files, those that are done and those that were left alone, for each row."""
        return {"above": self.above, "rows": list(self.rows.values())}


class _Renewal:
    """Looks at files that have changed, some at a time, and in the end puts what is in them in the place of their earlier results."""

    def __init__(self, scan: Scan):
        self.scan, self.options = scan, scan.options_now()
        self.known = {finding.path for finding in scan.findings}
        self.stamps: dict[str, Optional[list[int]]] = {}
        self.new: dict[str, list[engine.Finding]] = {}

    def look(self, paths: list[str], **watch: Any) -> None:
        root, stamps = self.scan.root, {rel: _stamp(self.scan.root, rel) for rel in paths}
        self.scan.renewed.update(paths)
        files: list[str] = []
        for rel in paths:
            if not rel.endswith("/"):
                files += [rel] * (stamps[rel] is not None)
            elif stamps[rel] is not None and rel not in self.known:  # it comes from a backup that is older than the scan
                files += [os.path.join(base, name)[len(str(root)) + 1:] for base, _, names in os.walk(root / rel) for name in sorted(names)]
        result = engine.scan(root, self.options, files=files, **watch)
        if result.stopped:
            raise cleaner.Stopped
        self.stamps.update(stamps)
        self.new.update({rel: [] for rel in paths})
        for finding in result.findings:
            self.new.setdefault(finding.path, []).append(finding)

    def take(self) -> dict:
        """What is found in a file takes the numbers of its earlier results."""
        scan, old = self.scan, {rel: [] for rel in self.new}
        for index, finding in enumerate(scan.findings):
            if finding.path in old:
                old[finding.path].append(index)
        found, gone = [], []
        for rel, numbers in old.items():
            if rel.endswith("/") and rel in self.known and self.stamps[rel] is not None:
                self.new[rel] = [scan.findings[i] for i in numbers]  # there is nothing to read in a folder
            now = self.new[rel]
            numbers += range(len(scan.findings), len(scan.findings) + len(now) - len(numbers))  # new ones, if there are more than before
            for index, finding in zip(numbers, now):
                scan.findings[index:index + 1] = [finding]  # at the end, this adds it
                found.append({"index": index, "finding": _told(finding)})
            gone += numbers[len(now):]
        scan.gone = scan.gone.difference(*old.values()).union(gone)
        scan.stamps.update(self.stamps)
        return {"found": found, "gone": gone, "turn": scan._put_in_order(self.new)}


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


def _put(body: dict) -> Put:
    put = _get(body, "put", dict, {})
    if not all(by is None or isinstance(by, str) and by.isprintable() for by in put.values()):
        raise BadRequest("put must be an object that has a line of text or null for some words")
    return put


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


def _phrases(root: Path) -> list[dict]:
    """The phrases of the user, with the names that their results have."""
    return [{"id": rule.id, "find": rule.words, "replace": rule.by, "match_case": rule.exact}
            for rule in config.load(root).custom_rules if isinstance(rule, Phrase)]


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


def _excerpt(line: str, part: Optional[tuple[int, int]] = None, *also: tuple[int, int]) -> dict:
    """A line for the page, shortened when it is long, and which parts of it to point out."""
    start, end = part or (0, 0)
    left, right = 0, len(line)
    if len(line) > LONG_LINE:
        left = max(start - LONG_LINE // 3, 0)
        right = min(max(end + LONG_LINE // 3, left + LONG_LINE), left + 4 * LONG_LINE, len(line))
    shift = (left > 0) - left
    row = {"text": "\u2026" * (left > 0) + line[left:right] + "\u2026" * (right < len(line)),
           "part": part and (start + shift, min(end, right) + shift)}
    others = [(a + shift, min(b, right) + shift) for a, b in also if a < right]
    return {**row, "also": others} if others else row


def _slide(text: str, start: int, end: int) -> int:
    """How far to the left a cut can be shown so that it starts with a word: a=[1&a=]2 is the same cut as [a=1&]a=2."""
    back = 0
    while 0 < start - back and text[start - back - 1] == text[end - back - 1]:
        back += 1
        if text[start - back].isalnum() and not re.match(r"\w", text[start - back - 1:start - back]):
            return back
    return 0


def _whole_words(old: str, new: str, start: int, end: int) -> tuple[int, int]:
    """How much two lines have in common at their ends, without parts of a word: "Claude" is not "Carl" with another end."""
    while start and old[start - 1].isalnum() and (old[start:start + 1].isalnum() or new[start:start + 1].isalnum()):
        start -= 1
    while end and old[-end].isalnum() and (old[-end - 1:-end].isalnum() or new[-end - 1:-end].isalnum()):
        end -= 1
    return start, end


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
            (start, end), before, back = shared[best], candidates[best]["text"], 0
            if start + end == len(row["text"]):  # something was only taken out
                back = _slide(before, start, len(before) - end)
            elif start + end < len(before):
                start, end = _whole_words(before, row["text"], start, end)
            for one in (candidates[best], row):
                one["part"] = start - back, len(one["text"]) - end - back
            at += best + 1
    return [{**row, **_excerpt(row["text"], row.get("part"))} for row in rows]


def _edit(edit: cleaner.Edit, lines: int = DIFF_LINES) -> dict:
    """An edit for the page. Without lines, it says that there are more to ask for."""
    diff = _diff(edit) if lines else []
    return {"path": edit.path, "count": edit.count, "names": edit.names, "diff": diff[:lines], "more": max(len(diff) - lines, 0) if lines else None, "lock": edit.lock and asdict(edit.lock)}


def _named(finding: engine.Finding, text: str) -> list[tuple[int, int]]:
    """Where a text has the word for which the name of a file was reported."""
    return [m.span() for m in re.finditer(rf"(?<![a-z]){re.escape(finding.llm)}(?![a-z])", text, re.I)]


def _parts(finding: engine.Finding, lines: list[str]) -> dict[int, list[tuple[int, int]]]:
    """Which parts of which lines a finding is about."""
    if finding.category == "filename":
        return {number: parts for number, line in enumerate(lines, 1) if (parts := _named(finding, line))}
    found: dict[int, list[tuple[int, int]]] = {}
    for number, column, trace in finding.places:
        at = lines[number - 1].find(trace, column - 1) if number <= len(lines) else -1
        if trace and at >= 0:
            found.setdefault(number, []).append((at, at + len(trace)))
    return found


def _marks(scan: Scan, rel: str, text: str) -> dict:
    """The places to mark in the text of a file while it is edited."""
    named = next((finding for finding in scan.findings if finding.path == rel and finding.category == "filename"), None)
    return editing.marks(rel, text, scan.options_now(), _named(named, text) if named else ())


def _pointed_out(finding: engine.Finding, lines: list[str], parts: dict[int, list[tuple[int, int]]]) -> dict:
    """The lines around a finding or the first ones of its file, those around its other places, and how many more there are."""
    places = sorted(parts)[:engine.PLACES]
    focus = finding.line or (places[0] if places and places[0] > 2 * AROUND else None)
    shown = set(range(focus - AROUND, focus + AROUND + 1) if focus else range(1, FIRST_LINES + 1))
    shown.update(number + near for number in places for near in range(-2, 3))
    shown.update([number + 1 for number in shown if number + 2 in shown])  # leaving out a single line saves nothing
    rows: list[dict] = []
    for number in sorted(shown.intersection(range(1, len(lines) + 1))):
        if rows and rows[-1]["line"] != number - 1:
            rows.append({"kind": "@", "line": None, **_excerpt("")})
        rows.append({"kind": " ", "line": number, **_excerpt(lines[number - 1], *parts.get(number, ()))})
    more = finding.count - len(finding.places) if finding.places else sum(len(parts[number]) for number in parts if number not in shown)
    return {"lines": rows, "more": more}


def _context(scan: Scan, finding: engine.Finding) -> dict:
    """What surrounds a finding: the lines around a text, the start of a file or the files in a folder.

    For a text that can be removed, the lines show what cleaning only this one would change. When a finding is about a
    name, "name" has the parts of that name to point out.
    """
    base = finding.path.rstrip("/").rsplit("/", 1)[-1]
    word = _named(finding, base) if finding.category == "filename" else []
    name: dict[str, Any] = {} if finding.category == "content" else {"name": word or [(0, len(base))]}
    path = cleaner.locate(scan.root, finding.path)
    if path.is_dir():
        inside = []
        for base, dirs, files in os.walk(path):
            dirs.sort()
            inside += [report.printable(os.path.relpath(os.path.join(base, f), path)) for f in sorted(files)]
            if len(inside) > 200:
                break
        return {"files": inside[:200], "more": len(inside) > 200, **name}
    with open(path, "rb") as f:
        data = f.read(scan.options.max_file_size)
    if engine.is_binary(data):
        return {"lines": [], "refused": None, "binary": True, **name}
    refused = None
    change = {"unfit": editing.unfit(path), "lock": _lock(path)}
    if finding.action in (STRIP, SUGGEST):
        try:
            plan = cleaner.plan(scan.root, [finding], scan.options, checksums={}).insist({LOCKED})
            if plan.edits:
                return {"lines": _diff(plan.edits[0], AROUND), "refused": None, **change}
            refused = plan.kept[0][1]
        except cleaner.CleanError as e:
            refused = str(e)
    lines = [line.rstrip("\r") for line in decode(data)[0].split("\n")]
    parts = _parts(finding, lines)
    if finding.category == "filename":
        name["only_name"] = not parts and len(data) < scan.options.max_file_size
    return {**_pointed_out(finding, lines, parts), "refused": refused, **change, **name}


def _lock(path: Path) -> Optional[dict]:
    """Whether a file is read-only, and whose it is."""
    try:
        lock = unlock.lock_of(path)
        return lock and asdict(lock)
    except OSError:
        return None


def _installed() -> str:
    """The version on the disk, which is another one when the scanner was updated while it was running."""
    try:
        return re.findall(r'^__version__ = "(.+)"', Path(__file__).with_name("__init__.py").read_text(encoding="utf-8"), re.M)[0]
    except (OSError, IndexError):
        return __version__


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
        found = self.server.files.get(self.path.split("?", 1)[0])
        if not found:
            return self._error(404, "not found")
        content, kind = found
        if kind == "text/html":
            for key, value in (("TOKEN", self.server.token), ("START", self.server.start), ("VERSION", __version__), ("INSTALLED", _installed())):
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
            raise BadRequest("the scanner has these results no longer in memory, open the folder again")
        if finished and scan.result is None:
            raise BadRequest("the scan is still running")
        return scan

    def _selected(self, body: dict, finished: bool = True) -> tuple[Scan, list[int]]:
        scan = self._scan_of(body, finished)
        chosen = _get(body, "selected", list)
        if not all(type(i) is int and 0 <= i < len(scan.findings) for i in chosen):
            raise BadRequest("selected must be a list of result numbers")
        if not scan.gone.isdisjoint(chosen):
            raise BadRequest("some of these results have changed in the meantime, close this and look at them again")
        return scan, sorted(set(chosen))

    def _files(self, body: dict) -> tuple[Scan, list[str]]:
        """Files that have or had a result, because no others can be changed."""
        scan, paths = self._scan_of(body), _strings(body, "paths")
        if not {finding.path for finding in scan.findings}.issuperset(paths):
            raise BadRequest("there is no result in this file")
        return scan, paths

    def _file(self, body: dict) -> tuple[Scan, str]:
        scan, [rel] = self._files({**body, "paths": [_get(body, "path", str)]})
        return scan, rel

    def _stream(self, work: Callable[[Callable[..., None]], None]) -> None:
        """Answer with one JSON object per line while the work goes on. It gets a function to send them."""
        self.send_response(200)
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()

        def send(kind: str, **data: Any) -> None:
            self.wfile.write(json.dumps({"type": kind, **data}).encode() + b"\n")
            self.wfile.flush()

        try:
            work(send)
        except (BrokenPipeError, ConnectionError):
            pass  # the page was closed
        except (config.ConfigError, cleaner.CleanError, OSError) as e:
            send("error", message=str(e))
        except Exception as e:
            traceback.print_exc()
            send("error", message=f"this failed: {e}")

    def _watched(self, body: dict, steps: list[str], work: Callable[..., None], *, changes: bool = True) -> None:
        """Do something with many files, and tell the page how far it is. The page gives it a name, by which it can stop it.

        The work gets a function for its answer, another one to say which files it is about and which of them are left alone,
        and what it needs to be watched.
        When the page is closed in the meantime, something that changes files goes on to its end, because that is what the
        user has asked for.
        """
        name, stop = _get(body, "work", str, ""), threading.Event()
        costs, folders = [COSTS[step] for step in steps], []

        def run(send: Callable[..., None]) -> None:
            def tell(kind: str, **data: Any) -> None:
                try:
                    send(kind, **data)
                except OSError:
                    if not changes:
                        stop.set()

            def progress(data: dict) -> None:
                at, share, ready, kept = steps.index(data["step"]), data["share"], data.pop("ready"), data.pop("kept")
                for one in folders:
                    one.count(ready if data["step"] in FINAL else [], True)
                    one.count(kept, False)
                    data["folders"] = one.told()
                tell("progress", **{**data, "steps": steps, "share": None if share is None else (sum(costs[:at]) + costs[at] * share) / sum(costs)})

            try:
                work(lambda **answer: tell("done", **answer), lambda paths, left=(): folders.append(_Folders(paths, left)), on_progress=progress, cancelled=stop.is_set)
            except cleaner.Stopped:
                tell("done", stopped=True, backup=None)

        if name:
            self.server.works[name] = stop
        try:
            self._stream(run)
        finally:
            self.server.works.pop(name, None)

    def _permission(self, folder: Path, on_progress: Callable[[dict], None], cancelled: Callable[[], bool]) -> Optional[unlock.Root]:
        """The permission to change the files of somebody else, for which the system asks for the password. If it cannot, these files stay as they are."""
        if unlock.way() is None:
            return None
        if not self.server.allowed(folder):
            on_progress({"step": "unlock", "path": "", "share": None, "files_done": 0, "files_listed": 0, "ready": [], "kept": []})
        try:
            return self.server.permission(folder, cancelled)
        except unlock.NotAllowed as e:
            if cancelled():
                raise cleaner.Stopped from None
            raise cleaner.CleanError(f"nothing was changed, because {e}") from None

    def api_info(self, body: dict) -> None:
        self._json({
            "tools": [{"id": t.id, "label": t.label, "paths": [r.pattern for r in PATH_RULES if r.tool == t.id and r.action == MOVE],
                       "text": sum(r.tool == t.id for r in (*TEXT_RULES, *FILENAME_RULES))} for t in TOOLS],
            "rules": sorted(RULE_IDS), "severities": SEVERITY, "skipped": sorted(engine.SKIP_DIRS),
            "phrases": [group._asdict() for group in examples.GROUPS],
            "browse": _dialog("") is not None, "asks": unlock.way(),
            "recent": saved.recent(), "kept_in": saved.where(),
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
        scan = Scan.start(root, _strings(body, "tools"), _strings(body, "exclude"))
        self.server.remember(_get(body, "id", str), scan)

        def work(send: Callable[..., None]) -> None:
            tell = self._teller(send, scan)

            def progress(data: dict) -> None:
                scan.add(data["found"])
                tell("progress", **{**data, "found": [_told(f) for f in data["found"]]})

            try:
                tell("start", root=str(root))
                scan.result = engine.scan(root, scan.options, on_progress=progress, cancelled=scan.stop.is_set)
                scan.known = () if scan.result.stopped else scan.options.custom_rules
                before = saved.head_of(root) if scan.result.stopped else None
                scan.kept = before is None or before["stopped"]  # one that went to its end is worth more
                with self.server.changing:
                    kept = scan.keep()
            finally:
                scan.over.set()
            tell("done", kept=kept, **self._totals(scan))

        self._stream(work)

    @staticmethod
    def _totals(scan: Scan) -> dict:
        totals = scan.result.to_dict()
        del totals["findings"]  # the page already has them
        return totals

    def api_open(self, body: dict) -> None:
        """Show the results of the last scan of a folder again. Only files that have changed since are read once more."""
        root = _folder(body)
        for other in list(self.server.scans.values()):
            if other.root == root:
                other.over.wait(1)  # when the page was reloaded during a scan, it is about to end
        scan = Scan.reopened(root)
        if scan is None:
            return self._stream(lambda send: send("done", nothing=True))
        self.server.remember(_get(body, "id", str), scan)

        def work(send: Callable[..., None]) -> None:
            tell = self._teller(send, scan)
            tell("start", root=str(root), **scan.asked)
            with self.server.changing:
                try:
                    changed = scan.catch_up(tell)
                except cleaner.Stopped:
                    return
                if changed:
                    scan.keep()
                else:
                    saved.touch(root)
            accepted, there = scan.options_now().baseline, [finding for _, finding in scan.there()]
            for at in range(0, len(there), AT_ONCE):
                part = there[at:at + AT_ONCE]
                tell("found", found=[_told(f) for f in part], hidden=[at + i for i, f in enumerate(part) if accepted.covers(f.path, f.id)])
            tell("done", when=scan.began, version=scan.version, outdated=scan.known != scan.options.custom_rules, **self._totals(scan))

        self._stream(work)

    def api_leave(self, body: dict) -> None:
        """The page shows something else now."""
        self.server.leave(_get(body, "scan", str))
        self._json({})

    def api_drop(self, body: dict) -> None:
        """Delete what is kept of a folder, which may not be there any more."""
        root = Path(_get(body, "path", str))
        with self.server.changing:
            for scan in self.server.scans.values():
                scan.kept = scan.kept and scan.root != root
            saved.forget(root)
        self._json({})

    @staticmethod
    def _teller(send: Callable[..., None], scan: Scan) -> Callable[..., None]:
        """A function that sends something to the page and stops the scan when the page is closed."""
        def tell(kind: str, **data: Any) -> None:
            try:
                send(kind, **data)
            except OSError:
                scan.stop.set()
        return tell

    def api_look(self, body: dict) -> None:
        """Look for the user's own phrases and patterns after they have changed, which takes much less time than a new scan."""
        scan = self._scan_of(body)
        cfg = config.load(scan.root)
        scan.stop.set()  # another look that is still going on is out of date
        with scan.looking:
            scan.stop = threading.Event()

            def work(send: Callable[..., None]) -> None:
                scan.look(cfg, self._teller(send, scan), self.server.changing)
                with self.server.changing:
                    scan.keep()

            self._stream(work)

    def api_stop(self, body: dict) -> None:
        """End a scan, or some work that has a name."""
        scan, work = self.server.scans.get(_get(body, "scan", str, "")), self.server.works.get(_get(body, "work", str, ""))
        if scan:
            scan.stop.set()
        if work:
            work.set()
        self._json({})

    def api_context(self, body: dict) -> None:
        scan = self._scan_of(body, finished=False)
        index = _get(body, "index", int)
        if not 0 <= index < len(scan.findings) or index in scan.gone:
            raise BadRequest("this result is no longer there")
        self._json(_context(scan, scan.findings[index]))

    # Editing a file by hand

    def api_edit(self, body: dict) -> None:
        scan, rel = self._file(body)
        cleaner.check_root(scan.root)
        file = editing.opened(editing.read(scan.root, rel))
        self._json({**file, **_marks(scan, rel, file["text"]), "lock": _lock(scan.root / rel)})

    def api_check(self, body: dict) -> None:
        """What is in an edited text that is not saved yet, and with "diff" also how it differs from the file."""
        scan, rel = self._file(body)
        text = _get(body, "text", str)
        data = editing.read(scan.root, rel, _get(body, "version", str))
        after = editing.encoded(data, text)
        answer = {**_marks(scan, rel, text), "problem": editing.broken(rel, data, after)}
        if body.get("diff") is True:
            diff = _diff(cleaner.Edit(rel, data, after, 0)) if after != data else []
            answer.update(diff=diff[:DIFF_LINES], more_lines=max(len(diff) - DIFF_LINES, 0))
        self._json(answer)

    def api_cut(self, body: dict) -> None:
        scan, rel = self._file(body)
        self._json(editing.cut(rel, _get(body, "text", str), scan.options_now(), _get(body, "start", int)))

    def api_write(self, body: dict) -> None:
        scan, rel = self._file(body)
        anyway, unlocked, lock = body.get("anyway") is True, body.get("unlocked") is True, _lock(scan.root / rel)
        try:
            helper = self.server.permission(scan.root) if lock and not lock["own"] and (anyway or unlocked) else None
        except unlock.NotAllowed as e:
            raise cleaner.CleanError(f"the file was not saved, because {e}") from None
        with self.server.changing:
            self._json(editing.save(scan.root, rel, _get(body, "text", str), _get(body, "version", str), anyway, unlocked, helper))

    # Replacing words in many files

    def _replacement(self, body: dict) -> editing.Replacement:
        words = _get(body, "words", str)
        if not words:
            raise BadRequest("there is nothing to look for")
        return editing.Replacement(words, _get(body, "by", str), body.get("exact") is not False)

    def api_find(self, body: dict) -> None:
        """Look for words in some files and show what replacing them would change."""
        scan, paths = self._files(body)
        cleaner.check_root(scan.root)
        replacement = self._replacement(body)

        def work(send: Callable[..., None]) -> None:
            files, kept, same, told = [], [], [], 0.0
            for number, rel in enumerate(paths):
                if time.monotonic() - told > 0.1:
                    told = time.monotonic()
                    send("progress", done=number)
                try:
                    edit = replacement.edit(scan.root, rel)
                    if edit and edit.after == edit.before:
                        same.append(rel)
                    elif edit:
                        files.append({"caution": replacement.caution(scan.root, edit), **(_edit(edit) if len(files) < SHOWN_FILES else _edit(edit, 0))})
                except (cleaner.CleanError, OSError) as e:
                    kept.append((rel, str(e)))
            send("done", files=files, kept=kept, same=same)

        self._stream(work)

    def api_replace(self, body: dict) -> None:
        scan, paths = self._files(body)
        cleaner.check_root(scan.root)
        replacement, insist = self._replacement(body), {LOCKED}.intersection(_strings(body, "insist"))
        locks = [_lock(cleaner.locate(scan.root, rel)) for rel in paths] if insist else []
        foreign = any(lock and not lock["own"] for lock in locks)

        def work(answer: Callable[..., None], expect: Callable[..., None], **watch: Any) -> None:
            expect(paths)
            helper = self._permission(scan.root, **watch) if foreign else None
            with self.server.changing:
                renewal = _Renewal(scan)
                outcome, count = replacement.apply(scan.root, paths, insist, helper=helper, then=renewal.look, **watch)
                answer(root=str(scan.root), count=count, **outcome.to_dict(), **renewal.take())
                scan.keep()

        self._watched(body, [*(["unlock"] if foreign else []), "find", "copy", "change"], work)

    # Cleaning

    def api_preview(self, body: dict) -> None:
        """What cleaning would do.

        It also tells what is held back, so that the page can show that as well when the user insists on it, and the words that
        are only reported, so that the user can put others in their place.
        """
        (scan, chosen), put = self._selected(body), _put(body)
        cleaner.check_root(scan.root)
        for other in list(self.server.scans.values()):
            if other is not scan:
                other.forget_review()
        numbers = count()

        def shown(change: Union[cleaner.Edit, cleaner.Move]) -> dict:
            return asdict(change) if isinstance(change, cleaner.Move) else _edit(change) if next(numbers) < SHOWN_FILES else _edit(change, 0)

        def work(answer: Callable[..., None], expect: Callable[..., None], **watch: Any) -> None:
            expect(dict.fromkeys(scan.findings[i].path for i in chosen))
            plan = scan.plan(chosen, put, **watch)
            words = sorted(([text, places, files] for text, (places, files) in plan.words.items()), key=lambda row: (-row[2], -row[1], row[0]))
            answer(words=words, moves=[*map(shown, plan.moves)], edits=[*map(shown, plan.edits)], kept=plan.kept,
                   held=[{**shown(one.change), "why": one.why} for one in plan.held], all_lists=plan.all_lists)

        self._watched(body, ["lists", "check"], work, changes=False)

    def api_change(self, body: dict) -> None:
        """The changes in one of the files that are reviewed, when there were too many to send those of all."""
        scan, rel = self._file(body)
        plan = scan.reviewed[1] if scan.reviewed else cleaner.Plan(scan.root)
        edit = next((edit for edit in (*plan.edits, *(one.change for one in plan.held)) if isinstance(edit, cleaner.Edit) and edit.path == rel), None)
        if edit is None:
            raise BadRequest("this review is no longer up to date, close it and open it again")
        self._json(_edit(edit))

    def api_cancel(self, body: dict) -> None:
        """The user has closed the review."""
        self._scan_of(body).forget_review()
        self._json({})

    def api_clean(self, body: dict) -> None:
        """Clean what was reviewed, and look at every file again right after it has changed."""
        (scan, chosen), put = self._selected(body), _put(body)
        cleaner.check_root(scan.root)
        insist, whole = {PINNED, LOCKED, NEEDED}.intersection(_strings(body, "insist")), {scan.findings[i].category == "file" for i in chosen}
        reviewed = scan.planned(chosen, put)
        steps = ["lists", "check"] if reviewed is None else []
        steps += ["unlock"] if LOCKED in insist and (reviewed is None or reviewed.insist(insist).needs_password) else []
        steps += ["copy", "change"] if False in whole else []
        steps += ["move"] if True in whole else []

        def work(answer: Callable[..., None], expect: Callable[..., None], **watch: Any) -> None:
            plan = (scan.plan(chosen, put, **watch) if reviewed is None else reviewed).insist(insist)
            expect((change.path for change in (*plan.edits, *plan.moves)), (path for path, _ in plan.kept))
            helper = self._permission(scan.root, **watch) if plan.needs_password else None
            with self.server.changing:
                renewal = _Renewal(scan)
                outcome = cleaner.apply(plan, helper=helper, then=renewal.look, **watch)
                scan.forget_review()  # but not when it was stopped before the first change, because then the user is back at the review
                answer(root=str(scan.root), **outcome.to_dict(), **renewal.take())
                scan.keep()

        self._watched(body, steps, work)

    def api_again(self, body: dict) -> None:
        scan, paths = self._files(body)
        with self.server.changing:
            self._json(scan.again(paths))
            scan.keep()

    def api_accept(self, body: dict) -> None:
        """The user says these are no traces: leave them out of future scans."""
        scan, chosen = self._selected(body, finished=False)
        with self.server.changing:
            self._json({"root": str(scan.root), "added": config.extend_baseline(scan.root, ((f.path, f.id) for f in map(scan.findings.__getitem__, chosen)))})
            if scan.result:
                scan.keep()

    def api_forget(self, body: dict) -> None:
        """The opposite of accept, for lines of the baseline."""
        with self.server.changing:
            self._json({"removed": config.shrink_baseline(_folder(body), _strings(body, "lines"))})

    def api_backups(self, body: dict) -> None:
        self._json({"backups": cleaner.backups(_folder(body))})

    def api_restore(self, body: dict) -> None:
        """Put back what is in a backup. When the page has results of this folder, it also gets what these files add to them."""
        root, backup = _folder(body), _get(body, "backup", str)
        scan = self.server.scans.get(_get(body, "scan", str, ""))
        foreign = cleaner.restoring_needs_password(root, backup)

        def work(answer: Callable[..., None], expect: Callable[..., None], **watch: Any) -> None:
            helper = None
            expect(cleaner.paths_in(root, backup))
            if foreign:
                with contextlib.suppress(cleaner.CleanError):  # without the password, all others are put back
                    helper = self._permission(root, **watch)
            with self.server.changing:
                renewal = _Renewal(scan) if scan and scan.result and scan.root == root else None
                outcome = cleaner.restore(root, backup, helper=helper, then=renewal.look if renewal else None, **watch)
                answer(**outcome.to_dict(), **(renewal.take() if renewal else {}))
                if renewal:
                    scan.keep()

        self._watched(body, [*(["unlock"] if foreign else []), "back"], work)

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
        own, problem = [], None
        try:
            own = _phrases(root)
        except config.ConfigError as e:
            problem = str(e)
        self._json({"root": str(root), "exists": raw is not None, "config": raw or {}, "problem": problem, "phrases": own,
                    "accepted": config.baseline_lines(root)})

    def api_save(self, body: dict) -> None:
        root = _folder(body)
        with self.server.changing:
            self._json({"file": str(config.save(root, _get(body, "changes", dict))), "phrases": _phrases(root)})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, start: str = ""):
        self.roots: dict[Path, unlock.Root] = {}  # the permission to change the files of others, for each folder
        super().__init__(("127.0.0.1", port), Handler)
        self.start = start
        self.token = secrets.token_urlsafe(24)
        self.hosts = {f"{name}:{self.server_port}" for name in ("127.0.0.1", "localhost")}
        self.files = {name: (path.read_bytes(), kind) for name, (path, kind) in FILES.items()}  # so that an update does not change half of the program
        self.scans: "OrderedDict[str, Scan]" = OrderedDict()
        self.works: dict[str, threading.Event] = {}  # what is going on and can be stopped
        self.changing = threading.Lock()
        self.asking = threading.Lock()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/"

    def remember(self, key: str, scan: Scan) -> None:
        self.scans[key] = scan
        while len(self.scans) > KEEP_SCANS:
            self.leave(next(iter(self.scans)))

    def leave(self, key: str) -> None:
        scan = self.scans.pop(key, None)
        if scan:
            scan.stop.set()

    def allowed(self, folder: Path) -> bool:
        return folder in self.roots and self.roots[folder].alive

    def permission(self, folder: Path, cancelled: Optional[Callable[[], bool]] = None) -> unlock.Root:
        """The permission to change the files of others in a folder. It lasts for a few minutes, and then the system asks for the password again."""
        with self.asking:
            if not self.allowed(folder):
                self.roots[folder] = unlock.Root.ask(folder, cancelled)
            return self.roots[folder]

    def server_close(self) -> None:
        super().server_close()
        for root in self.roots.values():
            root.close()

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
