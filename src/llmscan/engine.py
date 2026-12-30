"""Walk a project and collect findings."""

from __future__ import annotations

import fnmatch
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Callable, Iterable, Optional

from llmscan import config, gitignore
from llmscan.matcher import Finder, Lines
from llmscan.rules import (CONFIDENCE, FILENAME_RULES, LOW, MOVE, PATH_RULES, REPORT, TEXT_RULES, TOOL_LABELS,
                           PathRule, TextRule)

BACKUP_DIR = ".llmscan-backup"

SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "dist", "build", ".eggs", ".idea", ".vscode", ".gradle", "site-packages", BACKUP_DIR,
})
_ENVIRONMENTS = frozenset({".venv", "venv", "env", ".env"})  # skipped when Python made them
_PACKAGE = Path(__file__).resolve().parent
OWN_SOURCE = str(_PACKAGE.parents[1]) if _PACKAGE.parent.name == "src" else None  # full of examples of traces
OWN_FILES = frozenset({config.CONFIG_NAME, config.BASELINE_NAME})
# How the reports of report.py start: JSON, CSV, HTML and SARIF. One that is saved in the project is not a trace.
OWN_REPORT = re.compile(
    rb'\{\s*"root": "(?:[^"\\\n]|\\.)*",\s*"files_scanned": \d|path,line,column,llm,id,description,match,|'
    rb'<!doctype html>\s*<html lang="en">\s*<meta charset="utf-8">\s*<meta name="viewport"[^>\n]*>\s*<title>AI traces in |'
    rb'\{\s*"\$schema": "[^"\n]*sarif[^"\n]*",\s*"version": "2\.1\.0",\s*"runs": \[\s*\{\s*"tool": \{\s*"driver": \{\s*"name": "llm-trace-scanner"')
BINARY = frozenset("""
    .png .jpg .jpeg .gif .bmp .ico .webp .tif .tiff .heic .avif .psd .mp3 .mp4 .avi .mov .mkv .webm .wav .flac .ogg
    .zip .gz .tgz .tar .bz2 .xz .7z .rar .zst .lz4 .pdf .doc .docx .xls .xlsx .ppt .pptx .odt
    .pyc .pyo .pyd .so .dll .dylib .exe .o .a .lib .whl .egg .class .jar .war .aar .aab .apk .dex .wasm
    .db .sqlite .sqlite3 .parquet .arrow .feather .npy .npz .pkl .pickle .joblib .h5 .hdf5 .pt .pth .ckpt .onnx
    .safetensors .bin .ttf .otf .woff .woff2 .eot
""".split())

_MAX_COUNTED = 10_000
PLACES = 20  # remembered of a finding that is reported once for all places in a file
MOST = 10_000  # findings of one phrase or pattern of the user, because "the" is in every file


class _Cancelled(Exception):
    pass


@dataclass
class Finding:
    path: str  # relative to the scanned folder, "/" separated; folders end in "/"
    llm: str
    id: str
    description: str
    severity: str
    category: str  # file | content | filename
    confidence: str
    action: str
    line: Optional[int] = None
    column: Optional[int] = None
    match: Optional[str] = None
    highlight: Optional[tuple[int, int]] = None  # the part of match that cleaning is about, or None for all of it
    replacement: str = ""  # what cleaning puts in the place of the text, for a phrase of the user
    count: int = 1  # occurrences in the file, or files in the folder
    first_file: Optional[str] = None
    places: list[tuple[int, int, str]] = field(default_factory=list)  # line, column and text of the first ones, for the page
    covers: tuple[str, ...] = ()  # the user's phrases that are in it
    yours: str = ""  # words of the user that are in it, which is why cleaning leaves it alone

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self) if f.name not in ("places", "covers", "yours")}


@dataclass
class ScanResult:
    root: str
    findings: list[Finding] = field(default_factory=list)
    files_scanned: int = 0
    dirs_scanned: int = 0
    suppressed: int = 0
    skipped: Counter = field(default_factory=Counter)  # files: binary | too large | unreadable
    skipped_dirs: Counter = field(default_factory=Counter)  # by name, such as node_modules
    failed: list[str] = field(default_factory=list)  # files that a rule could not deal with
    below: int = 0  # findings left out because they are less certain than asked for
    too_many: list[str] = field(default_factory=list)  # descriptions of the user's rules that are in more places than are listed
    read: set[str] = field(default_factory=set)  # when only files with certain text are looked at: which ones that were
    elapsed: float = 0.0
    stopped: bool = False

    @property
    def summary(self) -> dict[str, int]:
        return dict(Counter(f.llm for f in self.findings).most_common())

    def to_dict(self) -> dict:
        return {
            "root": self.root, "files_scanned": self.files_scanned, "dirs_scanned": self.dirs_scanned,
            "suppressed": self.suppressed, "below": self.below, "too_many": self.too_many, "skipped": dict(self.skipped),
            "skipped_dirs": dict(self.skipped_dirs), "failed": self.failed[:20], "elapsed": round(self.elapsed, 2), "stopped": self.stopped,
            "summary": self.summary, "findings": [f.to_dict() for f in self.findings],
        }


@dataclass(frozen=True)
class Options:
    tools: Optional[frozenset[str]] = None
    exclude: tuple[str, ...] = ()
    gitignore: bool = False
    max_file_size: int = config.MAX_FILE_SIZE
    custom_rules: tuple[TextRule, ...] = ()
    severity: dict[str, str] = field(default_factory=dict)
    baseline: config.Baseline = field(default_factory=config.Baseline)
    min_confidence: str = LOW


def _inside(root: Path, pattern: str) -> str:
    """Turn a full path into the project into a pattern relative to it."""
    path = os.path.expanduser(pattern.strip())
    return path[len(str(root)):] if path.startswith(f"{root}{os.sep}") else pattern


def options_for(root: Path, *, tools: Iterable[str] = (), exclude: Iterable[str] = (), gitignore: bool = False,
                use_config: bool = True, use_baseline: bool = True, min_confidence: str = LOW, phrases: Iterable[dict] = ()) -> Options:
    """Combine what the user asked for now with the project's settings file."""
    cfg = config.load(root) if use_config else config.Config()
    added = config.phrases(list(phrases))
    chosen = config.check_tools(tools)
    return Options(
        tools=chosen or cfg.llms,
        exclude=tuple(_inside(root, pattern) for pattern in (*cfg.exclude, *exclude)),
        gitignore=gitignore or cfg.respect_gitignore,
        max_file_size=cfg.max_file_size,
        custom_rules=(*added, *(rule for rule in cfg.custom_rules if rule.id not in {own.id for own in added})),
        severity=cfg.severity,
        baseline=config.Baseline.load(root) if use_baseline else config.Baseline(),
        min_confidence=min_confidence,
    )


def _path_tables(tools: Optional[frozenset[str]]):
    tables: dict[bool, dict[str, list[PathRule]]] = {True: {}, False: {}}
    globs: list[tuple[re.Pattern[str], PathRule]] = []
    for rule in PATH_RULES:
        if tools is not None and rule.tool not in tools:
            continue
        name = rule.pattern.rstrip("/").rsplit("/", 1)[-1]
        if "*" in name:
            globs.append((re.compile(fnmatch.translate(name)), rule))
        else:
            tables[rule.pattern.endswith("/")].setdefault(name, []).append(rule)
    return tables, globs


class PathMatcher:
    """Finds the rule for a file or folder that an AI tool creates."""

    def __init__(self, tools: Optional[frozenset[str]] = None):
        self.tables, self.globs = _path_tables(tools)

    def match(self, rel: str, is_dir: bool) -> Optional[PathRule]:
        name = rel.rsplit("/", 1)[-1]
        for rule in self.tables[is_dir].get(name, ()):
            wanted = rule.pattern.rstrip("/")
            if rel == wanted or rel.endswith("/" + wanted):
                return rule
        for regex, rule in self.globs:
            if regex.match(name):
                return rule
        return None

    def match_folder_above(self, rel: str) -> Optional[tuple[str, PathRule]]:
        parts = rel.split("/")
        for n in range(1, len(parts)):
            folder = "/".join(parts[:n])
            rule = self.match(folder, True)
            if rule:
                return folder, rule
        return None


def text_rules(options: Options) -> list[TextRule]:
    built_in = [r for r in TEXT_RULES if options.tools is None or r.tool in options.tools]
    return built_in + list(options.custom_rules)


def is_skipped_dir(path: str) -> bool:
    if path == OWN_SOURCE:
        return True
    name = os.path.basename(path)
    if name in _ENVIRONMENTS:
        return any(os.path.lexists(os.path.join(path, part)) for part in ("pyvenv.cfg", "conda-meta", "bin/activate"))
    return name in SKIP_DIRS or name.endswith(".egg-info")


def is_binary(data: bytes) -> bool:
    return b"\0" in data[:8192]


class _Scan:
    """One run. All folders are listed before the first file is read, so that the progress is known."""

    def __init__(self, root: Path, options: Options, on_progress, cancelled, only_with=None):
        self.root = root
        self.options = options
        self.on_progress = on_progress
        self.cancelled = cancelled
        self.result = ScanResult(str(root))
        self.started = self.reported = time.monotonic()
        self.path = ""  # what is being looked at right now
        self.shown = 0  # findings already passed to on_progress
        self.queue: list[tuple[str, int]] = []  # files to read and their sizes
        self.reading = False
        self.files_done = self.bytes_done = self.bytes_total = 0

        self.paths = PathMatcher(options.tools)
        self.finder = Finder(text_rules(options))
        self.wanted = Finder(only_with) if only_with is not None else None
        self.own = Counter({rule.id: 0 for rule in options.custom_rules})  # findings of the user's rules
        self.filenames = [r for r in FILENAME_RULES if options.tools is None or r.tool in options.tools]
        self.exclude = gitignore.Ignore(gitignore.parse(options.exclude))
        self.severity = [(re.compile(fnmatch.translate(k)), v) for k, v in options.severity.items()]
        self.threshold = CONFIDENCE.index(options.min_confidence)

    def run(self, files: Optional[Iterable[str]], read: Optional[Callable[[str], bytes]]) -> ScanResult:
        try:
            if files is None:
                self.list_folders()
            else:
                self.list_files(files)
            self.read_files(read or self.read)
        except _Cancelled:
            self.result.stopped = True
        self.report()
        self.result.findings.sort(key=lambda f: (f.path, f.line or 0, f.column or 0))
        self.result.elapsed = time.monotonic() - self.started
        return self.result

    def tick(self, path: str) -> None:
        self.path = path
        if self.cancelled and self.cancelled():
            raise _Cancelled
        if time.monotonic() - self.reported >= 0.1:
            self.report()

    def report(self) -> None:
        self.reported = time.monotonic()
        if not self.on_progress:
            return
        findings = self.result.findings
        found, self.shown = findings[self.shown:], len(findings)
        self.on_progress({
            "path": self.path, "files_listed": len(self.queue), "files_done": self.files_done,
            "bytes_done": self.bytes_done, "bytes_total": self.bytes_total,
            "share": self.bytes_done / max(self.bytes_total, 1) if self.reading else None,
            "findings": len(findings), "found": found,  # the number of all findings, and those new since the last call
            "elapsed": round(self.reported - self.started, 1),
        })

    def add(self, finding: Finding) -> None:
        if CONFIDENCE.index(finding.confidence) < self.threshold:
            self.result.below += 1
            return
        if self.options.baseline.covers(finding.path, finding.id):
            self.result.suppressed += 1
            return
        for regex, level in self.severity:
            if regex.match(finding.id):
                finding.severity = level
        self.result.findings.append(finding)

    def add_path(self, rel: str, rule: PathRule, count: int = 1, first_file: Optional[str] = None) -> None:
        self.add(Finding(rel, rule.tool, rule.id, rule.description, "info" if rule.action == REPORT else "warn",
                         "file", rule.confidence, rule.action, count=count, first_file=first_file))

    def count_files(self, folder: Path) -> tuple[int, Optional[str]]:
        count, first = 0, None
        for base, dirs, files in os.walk(folder):
            dirs.sort()
            if files and first is None:
                first = (Path(base) / min(files)).relative_to(self.root).as_posix()
            count += len(files)
            if count >= _MAX_COUNTED:
                return _MAX_COUNTED, first
        return count, first

    def list_folders(self) -> None:
        inherited = gitignore.load_above(self.root) if self.options.gitignore else None
        stack: list[tuple[str, Optional[gitignore.Ignore]]] = [("", inherited)]
        while stack:
            folder, inherited = stack.pop()
            path = self.root / folder if folder else self.root
            prefix = folder + "/" if folder else ""
            entries = []
            try:
                with os.scandir(path) as listing:
                    for entry in listing:
                        entries.append(entry)
                        self.tick(prefix + entry.name)
            except OSError:
                self.result.skipped["unreadable"] += 1
                continue
            entries.sort(key=lambda e: e.name)
            self.result.dirs_scanned += 1
            ignored = gitignore.load(path, prefix, inherited) if self.options.gitignore else None

            below = []
            for entry in entries:
                rel = prefix + entry.name
                is_dir = entry.is_dir(follow_symlinks=False)
                if self.exclude.matches(rel, is_dir) or (ignored and ignored.matches(rel, is_dir)):
                    continue
                if not is_dir:
                    self.list_entry(rel, entry)
                elif is_skipped_dir(entry.path):
                    if entry.name != BACKUP_DIR:
                        self.result.skipped_dirs[entry.name] += 1
                else:
                    rule = self.paths.match(rel, True)
                    if rule:
                        self.add_path(rel + "/", rule, *self.count_files(path / entry.name))
                    else:
                        below.append((rel, ignored))
            stack.extend(reversed(below))

    def list_entry(self, rel: str, entry: "os.DirEntry[str]") -> None:
        if entry.name in OWN_FILES:
            return
        rule = self.paths.match(rel, False)
        if not rule and entry.is_symlink() and entry.is_dir():
            rule = self.paths.match(rel, True)
        if self.check_name(rel, rule):
            return
        try:
            if entry.is_symlink() or not entry.is_file():
                return
            size = entry.stat().st_size
        except OSError:
            self.result.skipped["unreadable"] += 1
            return
        if os.path.splitext(rel)[1].lower() in BINARY:
            self.result.skipped["binary"] += 1
        elif size > self.options.max_file_size:
            self.result.skipped["too large"] += 1
        else:
            self.queue.append((rel, size))

    def list_files(self, files: Iterable[str]) -> None:
        """Take a list of files instead of a folder, for example what changed in git."""
        folders: dict[str, tuple[PathRule, list[str]]] = {}
        for rel in files:
            parts = rel.split("/")
            above = (os.path.join(self.root, *parts[:n]) for n in range(1, len(parts)))
            if parts[-1] in OWN_FILES or any(map(is_skipped_dir, above)) or self.exclude.covers(rel):
                continue
            above = self.paths.match_folder_above(rel)
            if above:
                folders.setdefault(above[0], (above[1], []))[1].append(rel)
            elif not self.check_name(rel, self.paths.match(rel, False)):
                if os.path.splitext(rel)[1].lower() in BINARY:
                    self.result.skipped["binary"] += 1
                else:
                    self.queue.append((rel, self.size_of(rel)))
        for folder, (rule, inside) in folders.items():
            self.add_path(folder + "/", rule, len(inside), inside[0])

    def size_of(self, rel: str) -> int:
        """For the progress only. The file may be another one than in git, or not there at all."""
        try:
            return os.path.getsize(os.path.join(self.root, rel))
        except OSError:
            return 1

    def check_name(self, rel: str, rule: Optional[PathRule]) -> bool:
        """Report a file for its name. True when the whole file is a trace, so there is no need to read it."""
        if rule:
            self.add_path(rel, rule)
            if rule.action == MOVE:
                return True
        name = rel.rsplit("/", 1)[-1]
        for filename in self.filenames:
            if filename.regex.fullmatch(name):
                self.add(Finding(rel, filename.tool, filename.id, filename.description, "info", "filename",
                                 filename.confidence, REPORT))
        return False

    def read(self, rel: str) -> bytes:
        with open(os.path.join(self.root, rel), "rb") as f:
            return f.read()

    def read_files(self, read: Callable[[str], bytes]) -> None:
        self.reading = True
        self.bytes_total = sum(size for _, size in self.queue)
        for rel, size in self.queue:
            self.tick(rel)
            try:
                self.scan_text(rel, read(rel))
            except OSError:
                self.result.skipped["unreadable"] += 1
            except _Cancelled:
                raise
            except Exception:  # a mistake in a rule must not cost the user the results for all other files
                self.result.skipped["that caused an error"] += 1
                self.result.failed.append(rel)
            self.files_done += 1
            self.bytes_done += size

    def scan_text(self, rel: str, data: bytes) -> None:
        if len(data) > self.options.max_file_size:
            self.result.skipped["too large"] += 1
            return
        if is_binary(data):
            self.result.skipped["binary"] += 1
            return
        if OWN_REPORT.match(data):
            self.result.skipped["from this scanner"] += 1
            return
        self.result.files_scanned += 1
        suffix = os.path.splitext(rel)[1].lower()
        if self.wanted:
            if not self.wanted.find(data, suffix)[1]:
                return
            self.result.read.add(rel)
        text, matches = self.finder.find(data, suffix)
        if not matches:
            return
        lines = Lines(text)
        reported: dict[tuple[str, str, str], Finding] = {}
        for m in matches:
            kind = m.rule.id, m.confidence, m.yours
            before = reported.get(kind) if m.action == REPORT else None
            if before:
                before.count += 1
                if before.count > PLACES:
                    continue
            line, column = lines.locate(m.start)
            place = line + 1, column + 1, text[m.start:min(m.end, m.start + 200)].split("\n", 1)[0].rstrip("\r")
            if before:
                before.places.append(place)
                continue
            if m.rule.id in self.own:
                self.own[m.rule.id] += 1
                if self.own[m.rule.id] > MOST:
                    if m.rule.description not in self.result.too_many:
                        self.result.too_many.append(m.rule.description)
                    continue
            finding = Finding(rel, m.rule.tool, m.rule.id, m.rule.description,
                              "info" if m.action == REPORT else "warn", "content", m.confidence, m.action,
                              line + 1, column + 1, m.text[:200], m.highlight, m.by, places=[place], covers=m.covers, yours=m.yours)
            if m.action == REPORT:
                reported[kind] = finding
            self.add(finding)


def scan(root: Path, options: Options, *, on_progress: Optional[Callable[[dict], None]] = None,
         cancelled: Optional[Callable[[], bool]] = None, files: Optional[Iterable[str]] = None,
         read: Optional[Callable[[str], bytes]] = None, only_with: Optional[Iterable[TextRule]] = None) -> ScanResult:
    """Scan a folder, or only the listed files in it. A cancelled scan returns what it found so far.

    With "only_with", nothing is looked for in files that have no match for these rules, which takes much less time.
    """
    return _Scan(Path(root).resolve(), options, on_progress, cancelled, only_with).run(files, read)


def tool_name(tool: str) -> str:
    return TOOL_LABELS.get(tool, tool)
