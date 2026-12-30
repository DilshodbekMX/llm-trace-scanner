"""Remove traces from a project, always with a way back.

Files and folders are moved to a backup folder and edited files are copied there first, so restore() can undo a
clean completely. Only files that still look the way they did during the scan are touched, and files whose checksum
is written down somewhere in the project only when the caller insists. What is only reported stays, unless the caller
picks it, and then other words can take its place.
"""

from __future__ import annotations

import ast
import contextlib
import difflib
import hashlib
import itertools
import json
import os
import re
import shutil
import stat
import time
import warnings
from collections import Counter, deque
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Mapping, Optional, Sequence, Union

from llmscan import as_root, config, unlock
from llmscan.engine import BACKUP_DIR, Finding, Options, PathMatcher, ScanResult, is_skipped_dir, text_rules
from llmscan.matcher import JSON, LATEX, NESTED, PATCHES, Finder, Lines, Match, by_name, changes, decode, in_program, is_name, remove, side_by_side, words_of
from llmscan.rules import MOVE, REPORT, STRIP, SUGGEST, YOUR_PHRASE

MANIFEST, FILES = "manifest.json", "files"
PYTHON = frozenset({".py", ".pyi"})
# Why a file is left alone unless the user insists: its checksum is recorded, it is read-only, or it may need the words that are only reported.
PINNED, LOCKED, NEEDED = "pinned", "locked", "needed"

_CHECKSUM_LIST = re.compile(r"(?:.*[^a-z])?(?:sha-?\d*|md5|b2|check)[_-]?sums?(?:[^a-z].*)?|.*\.(?:sha(?:1|256|512)|md5)", re.I)
_CHECKSUM = re.compile(rb"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{128}|[0-9a-fA-F]{64}|[0-9a-fA-F]{40}|[0-9a-fA-F]{32})(?![0-9a-fA-F])")
_MAX_ENTRIES = 5000  # a folder with more files than this holds data
_MAX_LIST = 20_000_000  # bytes


class CleanError(RuntimeError):
    pass


class Stopped(Exception):
    """Somebody did not want to wait for it. Nothing has been changed."""


class Progress:
    """How far some work on many files is, and whether it should stop.

    It is told at the start and the end of every step, and in between not more than ten times a second. What comes after a
    file was changed is done for some files at a time, and only then do they count as ready.
    """

    PAUSE = 0.1  # seconds
    AT_ONCE = 50, 250_000  # files and bytes
    OPENING = 2000  # bytes that can be read in the time that it takes to open a file

    def __init__(self, on_progress: Optional[Callable[[dict], None]] = None, cancelled: Optional[Callable[[], bool]] = None,
                 then: Optional[Callable[[list[str]], None]] = None):
        self.on_progress, self.cancelled, self.then = on_progress, cancelled, then

    def begin(self, step: str, sizes: Optional[Mapping[str, int]] = None) -> None:
        """Start a step with these files, or one of which nobody knows how long it takes."""
        self.step, self.sizes, self.path = step, sizes, ""
        self.whole = sum(sizes.values()) + len(sizes) * self.OPENING if sizes else 0
        self.done = self.files_done = 0
        self.ready: list[str] = []  # since the last time it was told
        self.kept: list[str] = []
        self.waiting: list[str] = []  # for what comes after
        self.tell()

    def stopped(self) -> bool:
        return self.cancelled is not None and self.cancelled()

    def go_on(self) -> None:
        if self.stopped():
            raise Stopped

    def at(self, path: str) -> None:
        """This file is next."""
        self.path = path
        if time.monotonic() - self.told >= self.PAUSE:
            self.tell()

    def leave(self, path: str) -> None:
        """This file stays as it is."""
        self.kept.append(path)
        self._count([path])

    def finish(self, path: str) -> None:
        """This file is done, apart from what comes after."""
        self.waiting.append(path)
        files, size = self.AT_ONCE
        if not self.then or len(self.waiting) >= files or sum(self.sizes[path] for path in self.waiting) >= size:
            self._after()

    def end(self) -> None:
        self._after()
        self.tell()

    def _after(self) -> None:
        if self.waiting and self.then:
            self.then(self.waiting)
        self.ready += self.waiting
        self._count(self.waiting)
        self.waiting = []

    def _count(self, paths: list[str]) -> None:
        self.files_done += len(paths)
        self.done += sum(self.sizes[path] + self.OPENING for path in paths)

    def tell(self) -> None:
        self.told = time.monotonic()
        if self.on_progress and self.sizes != {}:
            with contextlib.suppress(OSError):  # the work goes on when nobody can see it any more
                self.on_progress({"step": self.step, "path": self.path, "share": self.done / self.whole if self.whole else None,
                                  "files_done": self.files_done, "files_listed": len(self.sizes or ()), "ready": self.ready, "kept": self.kept})
        self.ready, self.kept = [], []


class Checksums(dict):
    """Checksums in lower case, each with the path of the list it is written in."""

    complete = True  # False when there was no time to look for all lists


def common_ends(a: Sequence, b: Sequence) -> tuple[int, int]:
    """How much two texts or lists have in common at their start and, apart from that, at their end."""
    shorter = min(len(a), len(b))
    start = next((i for i in range(shorter) if a[i] != b[i]), shorter)
    end = next((i for i in range(shorter - start) if a[-1 - i] != b[-1 - i]), shorter - start)
    return start, end


@dataclass
class Edit:
    path: str
    before: bytes
    after: bytes
    count: int
    lock: Optional[unlock.Lock] = None  # when the user may only read the file
    names: int = 0  # places that were picked as well, but stay as they are, because they are names in the code or in a link

    def diff(self, context: int = 2) -> list[str]:
        """A unified diff without the file header."""
        old, new = (decode(b)[0].split("\n") for b in (self.before, self.after))
        if old[-1] == new[-1] == "":  # the end of the last line, not a line
            old.pop()
            new.pop()
        start, end = common_ends(old, new)
        # difflib is slow on long files, so leave out the equal lines at both ends
        skip, drop = max(start - context, 0), max(end - context, 0)
        lines = difflib.unified_diff(old[skip:len(old) - drop], new[skip:len(new) - drop], n=context, lineterm="")
        out = []
        for line in list(lines)[2:]:
            if line.startswith("@@") and skip:
                line = _shift(line, skip)
            out.append(line.rstrip("\r"))
        return out


@dataclass
class Move:
    path: str
    files: int
    lock: Optional[unlock.Lock] = None  # when the user may not take it out of its folder


@dataclass
class Held:
    """A change that is only made when the user insists on it."""
    change: Union[Edit, Move]
    why: dict[str, str]  # PINNED, LOCKED or NEEDED, and that in words


@dataclass
class Plan:
    root: Path
    moves: list[Move] = field(default_factory=list)
    edits: list[Edit] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)  # path and the reason it stays as it is
    held: list[Held] = field(default_factory=list)  # those of them that can be changed as well
    all_lists: bool = True  # False when a list of checksums may have been missed
    words: dict[str, list[int]] = field(default_factory=dict)  # those that are only reported: in how many places and files they are

    def __bool__(self) -> bool:
        return bool(self.moves or self.edits)

    def count_held(self, kind: str) -> int:
        return sum(kind in one.why for one in self.held)

    def insist(self, on: Collection[str]) -> "Plan":
        """The same plan, but without holding back what is PINNED, LOCKED or NEEDED."""
        held = [Held(one.change, {kind: reason for kind, reason in one.why.items() if kind not in on}) for one in self.held]
        free, reasons = [one.change for one in held if not one.why], {one.change.path: next(iter(one.why.values())) for one in held if one.why}
        paths = {change.path for change in free}
        return replace(self, moves=self.moves + [change for change in free if isinstance(change, Move)], edits=self.edits + [change for change in free if isinstance(change, Edit)],
                       kept=[(path, reasons.get(path, reason)) for path, reason in self.kept if path not in paths], held=[one for one in held if one.why])

    @property
    def needs_password(self) -> bool:
        """Whether there are files of somebody else among those that change."""
        return any(change.lock and not change.lock.own for change in (*self.edits, *self.moves))


@dataclass
class Outcome:
    backup: Optional[str] = None  # id to pass to restore()
    moved: list[str] = field(default_factory=list)
    edited: list[str] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)
    stopped: bool = False  # before the end, so that the other files are as they were

    def to_dict(self) -> dict:
        return asdict(self)


def _shift(header: str, by: int) -> str:
    def moved(part: str) -> str:
        start, _, length = part[1:].partition(",")
        return part[0] + str(int(start) + by) + ("," + length if length else "")
    _, old, new, _ = header.split(" ", 3)
    return f"@@ {moved(old)} {moved(new)} @@"


def _home() -> Path:
    return Path(os.path.expanduser("~")).resolve()  # unlike Path.home() this also works for a user without one


def check_root(root: Path) -> None:
    """Refuse folders where "AI files" are the user's own tools and settings rather than leftovers."""
    home = _home()
    if root == Path(root.anchor) or root == home or root in home.parents:
        raise CleanError(f"{root} is not a project folder. It holds the settings of the AI tools you use, "
                         "so nothing here will be changed. Choose a project inside it.")
    inside = PathMatcher().match_folder_above(root.as_posix().lstrip("/") + "/x")
    if inside and inside[0].rsplit("/", 1)[-1].startswith("."):
        raise CleanError(f"{root} belongs to {inside[1].description}. Choose the project folder instead.")


def locate(root: Path, rel: str) -> Path:
    """The path of a finding, making sure that it is inside the project and not reached through a link."""
    parts = rel.rstrip("/").split("/")
    if not all(parts) or {".", "..", BACKUP_DIR} & set(parts) or Path(rel).is_absolute():
        raise CleanError("not a path inside the project")
    path = root
    for part in parts[:-1]:
        path = path / part
        if path.is_symlink():
            raise CleanError("reached through a link")
    return path / parts[-1]


def recorded_checksums(root: Path, seconds: float = 20.0, **watch: Any) -> Checksums:
    """Find the checksums in lists such as SHA256SUMS, also in folders that a scan leaves out.

    Nothing outside of the root is read. The folders closest to it come first, in case the time is not enough for all.
    """
    found, progress = Checksums(), Progress(**watch)
    root = Path(root).resolve()
    folders, until = deque([str(root)]), time.monotonic() + seconds
    progress.begin("lists")
    while folders:
        if time.monotonic() > until:
            found.complete = False
            break
        progress.go_on()
        folder = folders.popleft()
        inside = folder[len(str(root)) + 1:]
        progress.at(inside and inside + "/")
        folders += _read_lists(folder, root, found)
    return found


def recorded_beside(root: Path, rel: str, data: bytes, lists: Optional[dict[Path, Checksums]] = None) -> Optional[str]:
    """The list with the checksum of a file, in its folder or one above it. When asked for many files, give the same "lists"."""
    lists = {} if lists is None else lists
    for folder in (root / rel).parents:
        if folder not in lists:
            lists[folder] = Checksums()
            _read_lists(str(folder), root, lists[folder])
        where = recorded_in(data, lists[folder])
        if where or folder == root:
            return where
    return None


def _read_lists(folder: str, root: Path, found: Checksums) -> list[str]:
    """Add the checksums that are listed in a folder, and return the folders inside it."""
    inside = []
    try:
        with os.scandir(folder) as entries:
            for entry in itertools.islice(entries, _MAX_ENTRIES):
                if entry.is_dir(follow_symlinks=False):
                    if not is_skipped_dir(entry.path):
                        inside.append(entry.path)
                elif (_CHECKSUM_LIST.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)
                      and entry.stat().st_size <= _MAX_LIST):
                    rel = Path(entry.path).relative_to(root).as_posix()
                    for checksum in _CHECKSUM.findall(Path(entry.path).read_bytes()):
                        found.setdefault(checksum.decode().lower(), rel)
    except OSError:
        pass
    return inside


def recorded_in(data: bytes, checksums: Mapping[str, str]) -> Optional[str]:
    """The list that has the checksum of a file."""
    kinds = ("sha256", "sha1", "md5", "sha512") if checksums else ()
    return next(filter(None, (checksums.get(hashlib.new(kind, data).hexdigest()) for kind in kinds)), None)


def _reasons(where: Optional[str], lock: Optional[unlock.Lock]) -> dict[str, str]:
    """Why a change should not be made just like that."""
    return {**({PINNED: f"its checksum is recorded in {where}"} if where else {}), **({LOCKED: str(lock)} if lock else {})}


def _parsed(source: bytes) -> Optional[ast.Module]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


class _Python:
    """Compares a Python file before and after an edit.

    Most of it stays the same in an edit, and statements with the same text need not be looked into. That saves nearly all of the time.
    """

    BLOCKS = frozenset({"body", "orelse", "finalbody", "handlers", "cases"})

    def __init__(self, before: bytes, after: bytes, strings: bool = True):
        self.before, self.after = _parsed(before), _parsed(after)
        self.lines, self.strings = (before.splitlines(), after.splitlines()), strings

    def same(self) -> bool:
        """Whether it does the same, leaving out docstrings and comments, and all other strings if asked to."""
        try:
            return self.after is not None and self._alike(self.before, self.after)
        except RecursionError:
            return False

    def _alike(self, a: Any, b: Any) -> bool:
        if type(a) is not type(b):
            return False
        if self._place(a, 0) == self._place(b, 1) is not None:
            return True
        for name in a._fields:
            x, y = getattr(a, name, None), getattr(b, name, None)
            if name in self.BLOCKS and isinstance(x, list):
                if name == "body":
                    x, y = self._doing(x), self._doing(y)
                if len(x) != len(y) or not all(map(self._alike, x, y)):
                    return False
            elif self._dump(x) != self._dump(y):
                return False
        return True

    def _place(self, node: Any, version: int) -> Optional[tuple]:
        """The whole lines of a statement, and where it starts and ends in them."""
        if not hasattr(node, "end_lineno"):
            return None
        first = min([node.lineno, *(decorator.lineno for decorator in getattr(node, "decorator_list", ()))])
        return node.col_offset, node.end_col_offset, self.lines[version][first - 1:node.end_lineno]

    @staticmethod
    def _doing(body: list) -> list:
        """The statements without strings on their own, which do nothing wherever they stand."""
        return [n for n in body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str))]

    def _dump(self, value: Any) -> Any:
        if isinstance(value, list):
            return [self._dump(one) for one in value]
        if not isinstance(value, ast.AST):
            return repr(value)
        for node in ast.walk(value) if not self.strings else ():
            if isinstance(node, ast.JoinedStr):
                node.values[:] = [part for part in node.values if not isinstance(part, ast.Constant)]
            elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
                node.value = ""
        return ast.dump(value)


_QUOTED = r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'"""
_COMMENTS = {suffix: (re.compile(rf"(?P<line>{line})|(?P<block>{block})|{quoted}"), re.compile(end)) for line, block, end, quoted, suffixes in (
    ("//", r"/\*", r"/\*|\*/", _QUOTED + r"|`(?:\\.|[^`\\])*`", ".js .mjs .cjs .jsx .ts .mts .cts .tsx .go"),
    ("//", r"/\*", r"/\*|\*/", _QUOTED, ".c .h .cc .cpp .cxx .hh .hpp .cs .java .kt .kts .rs .swift .scala .dart .groovy .gradle .proto .sol .scss .less"),
    (r"//|#(?!\[)", r"/\*", r"/\*|\*/", _QUOTED, ".php"), (r"(?!)", r"/\*", r"/\*|\*/", _QUOTED, ".css"), ("--", r"/\*", r"/\*|\*/", _QUOTED, ".sql"),
    (r"(?!)", r"/\*|<!--", r"/\*|\*/|-->", _QUOTED, ".html .htm .xhtml .xml .svg .vue .svelte")) for suffix in suffixes.split()}


_END_OF_LINE, _END_OF_LINE_IN_PHP = re.compile("\n"), re.compile(r"\n|\?>")
_MARKUP = frozenset({".html", ".htm", ".xhtml", ".xml", ".svg"})


def _without_comments(source: str, suffix: str, strings: bool = True) -> str:
    """What is left of a file without its comments and white space, and without its strings if asked to.

    An unfinished comment takes the rest of the file.
    """
    (part, border), code, pos = _COMMENTS[suffix], [], 0
    while True:
        m = part.search(source, pos)
        if m is None or not m.lastgroup:
            code.append(source[pos:(m.end() if strings else m.start()) if m else None])
            if m is None:
                break
            pos = m.end()
            continue
        code.append(source[pos:m.start()])
        pos = m.end()
        if m.lastgroup == "line":
            end = (_END_OF_LINE_IN_PHP if suffix == ".php" else _END_OF_LINE).search(source, pos)
            pos = end.start() if end else len(source)
            continue
        depth = 1
        while depth:
            m = border.search(source, pos)
            pos = m.end() if m else len(source)
            depth = 0 if m is None else depth + (suffix in NESTED) if m.group() == "/*" else depth - 1
    whole = "".join("".join(code).split())
    return whole.replace("{}", "") if suffix in (".jsx", ".tsx", ".js", ".ts") else whole  # {/* a comment */} between tags


def _is_json(data: bytes) -> bool:
    try:
        json.loads(data)
        return True
    except (ValueError, RecursionError):
        return False


def encode(text: str, encoding: str) -> bytes:
    try:
        return text.encode(encoding)
    except UnicodeEncodeError as e:
        raise CleanError(f"\u201c{e.object[e.start]}\u201d cannot be saved, because this file is not in UTF-8" if encoding == "latin-1"
                         else "the text has a character that cannot be saved") from None


_TAG = re.compile(r"<(/?)([a-z][\w:-]*)?[^<>]*>", re.I)


def _tags(text: str) -> str:
    """The tags in a text, without what stands in quotation marks in them."""
    return re.sub(_QUOTED, "", "".join(m.group() for m in _TAG.finditer(text)))


def _is_whole(markup: str) -> bool:
    """Whether every tag in a part of a page is opened and closed in it: "<b>NAME</b>"."""
    waiting: list[Optional[str]] = []
    for m in _TAG.finditer(markup):
        if not m[1]:
            waiting.append(m[2])
        elif not waiting or waiting.pop() != m[2]:
            return False
    return not waiting


def _breaks_code(suffix: str, text: str, phrases: Sequence[Match]) -> bool:
    """Whether what the user has chosen is in more than the texts and comments of a program."""
    if suffix in _MARKUP:
        rest, at = [], 0
        for m in sorted(phrases, key=lambda m: m.start):
            rest.append(text[at:m.start])
            at = m.end
        whole = all(_is_whole(text[m.start:m.end]) for m in phrases)  # a name can go together with the tags around it
        return not whole or _tags("".join([*rest, text[at:]])) != _tags(remove(text, phrases, suffix))
    words = [m for m in phrases if " " not in (m.rule.words if m.rule.kind == "phrase" else text[m.start:m.end].strip())]  # more is a text between tags
    return bool(words) and _without_comments(text, suffix, False) != _without_comments(remove(text, words, suffix), suffix, False)


def objection(suffix: str, before: bytes, after: bytes, text: str, chosen: Sequence[Match]) -> Optional[str]:
    """Why an edit must not be made, if it would break the file.

    The phrases of the user, and what is only reported but was picked by the user, may also be in the strings of a program.
    """
    phrases = [m for m in chosen if m.rule.kind == "phrase" or m.action == REPORT]
    if suffix in PYTHON:
        code = _Python(before, after)
        if code.before is not None and not code.same() and not (phrases and _Python(before, after, strings=False).same()
                                                                and _Python(remove(text, phrases, suffix).encode("utf-8", "replace"), after).same()):
            return "the text is part of the code"
    elif suffix in JSON and _is_json(before) and not _is_json(after):
        return "the file would no longer be valid JSON"
    elif suffix in _COMMENTS:
        # Tracking parameters and invisible characters are taken out of strings as well, but credits only out of comments.
        expected = remove(text, [m for m in chosen if m.action == REPORT or m.rule.kind not in ("credit", "attribution", "trailer", "statement")], suffix)
        if _without_comments(expected, suffix) != _without_comments(decode(after)[0], suffix) or phrases and _breaks_code(suffix, text, phrases):
            return "the text is part of the code"
    return None


def _names_in(data: bytes) -> Optional[list[str]]:
    """The names of the values in a JSON file, in their order."""
    names: list[str] = []
    try:
        json.loads(data, object_pairs_hook=lambda pairs: names.extend(name for name, _ in pairs))
    except (ValueError, RecursionError):
        return None
    return names


def _needed(suffix: str, before: bytes, after: bytes, text: str, reported: Sequence[Match]) -> Optional[str]:
    """Who may need what is only reported in a file, so that somebody should look at the change first."""
    if not reported:
        return None
    if suffix in LATEX:
        return "it is a paper, and publishers ask authors to say which AI they used"
    if suffix in PATCHES:
        return "it is a patch, and may not apply any more"
    code = _Python(before, after) if suffix in PYTHON else None
    if any(in_program(text, m, suffix) for m in reported) or code and code.before is not None and not code.same():
        return "the words are outside of comments, where a program may need them"
    if suffix in JSON and _names_in(before) != _names_in(after):
        return "the words are the name of a value, by which a program may look for it"
    return None


class Picked:
    """What the user has picked in a file. The file is read once, also when other words are to take the place of those in it."""

    def __init__(self, root: Path, rel: str, wanted: list[Finding], finder: Finder):
        self.rel, self.path = rel, locate(root, rel)
        if self.path.is_symlink() or not self.path.is_file():
            raise CleanError("no longer there")
        self.before, self.suffix = self.path.read_bytes(), self.path.suffix.lower()
        self.text, matches = finder.find(self.before, self.suffix)
        self.cleaned: list[Match] = []
        self.reported: list[tuple[str, Match]] = []  # with the words that others can take the place of
        self.names: list[Match] = []  # these stay, because a program works with them, or because they are a part of a link
        self.last: Optional[tuple[dict, Union[Held, CleanError, None]]] = None  # what was put in, and what came of it
        lines = Lines(self.text)
        here: dict[tuple, list[Match]] = {}
        for m in matches:  # what is only reported is one finding for all of its places in a file
            here.setdefault((m.rule.id, m.confidence, m.yours) if m.action == REPORT else (m.rule.id, *lines.locate(m.start)), []).append(m)
        for finding in wanted:
            place, reported = ((finding.line or 0) - 1, (finding.column or 0) - 1), finding.action == REPORT
            found = here.get((finding.id, finding.confidence, finding.yours) if reported else (finding.id, *place), [])
            if len(found) != (finding.count if reported else 1) or found[0].text[:200] != finding.match or lines.locate(found[0].start) != place:
                raise CleanError("changed since the scan, scan again")
            if reported:
                for one in (one for m in found for one in by_name(self.text, m, self.suffix)):
                    if is_name(self.text, one, self.suffix):
                        self.names.append(one)
                    else:
                        self.reported.append((words_of(self.text, one), one))
            else:
                self.cleaned += found

    def edit(self, put: Mapping[str, Optional[str]], checksums: Mapping[str, str]) -> Optional[Held]:
        """The edit that takes care of all of it. None when the user wants all of these words to stay."""
        used, last = {words: put.get(words, "") for words, _ in self.reported}, self.last
        if last is None or last[0] != used:
            try:
                last = used, self._edit(used, checksums)
            except CleanError as e:
                last = used, e
            self.last = last
        if isinstance(last[1], CleanError):
            raise last[1]
        return last[1]

    def _edit(self, put: Mapping[str, Optional[str]], checksums: Mapping[str, str]) -> Optional[Held]:
        wanted = [(m, by) for words, m in self.reported for by in [put[words]] if by is not None]
        reported = changes(self.text, wanted, self.suffix)
        chosen = side_by_side(self.text, [*self.cleaned, *reported], self.suffix) if reported else self.cleaned
        if not chosen:
            if self.names and not self.reported:
                in_code = any(in_program(self.text, m, self.suffix) for m in self.names)
                raise CleanError(f"the text is part of {'the code' if in_code else 'a link or a path'}")
            return None
        after = encode(remove(self.text, chosen, self.suffix), decode(self.before)[1])
        problem = objection(self.suffix, self.before, after, self.text, chosen)
        if problem:
            raise CleanError(problem)
        edit = Edit(self.rel, self.before, after, len(self.cleaned) + len(wanted), unlock.lock_of(self.path), len(self.names))
        needed = _needed(self.suffix, self.before, after, self.text, reported)
        return Held(edit, {**({NEEDED: needed} if needed else {}), **_reasons(recorded_in(self.before, checksums), edit.lock)})


def size_of(root: Path, rel: str) -> int:
    """For the progress only. The file may not be there any more."""
    try:
        got = os.lstat(root / rel)
        return got.st_size if stat.S_ISREG(got.st_mode) else 0
    except OSError:
        return 0


def _plan_move(root: Path, finding: Finding, paths: PathMatcher, checksums: Mapping[str, str]) -> Held:
    path = locate(root, finding.path)
    rule = paths.match(finding.path.rstrip("/"), path.is_dir())
    if not os.path.lexists(path):
        raise CleanError("no longer there")
    if rule is None or rule.action not in (MOVE, finding.action):  # what other programs create as well is only reported
        raise CleanError("not something an AI tool creates")
    where = recorded_in(path.read_bytes(), checksums) if checksums and path.is_file() and not path.is_symlink() else None
    move = Move(finding.path, finding.count, unlock.lock_of_move(path))
    return Held(move, _reasons(where, move.lock))


def can_change(finding: Finding) -> bool:
    """Whether a finding can be cleaned at all.

    The name of a file cannot, and nor can words that the user has put there, or a phrase of the user where it is a name in the code.
    """
    return finding.action != REPORT or finding.category != "filename" and not finding.yours and not finding.description.startswith(YOUR_PHRASE)


def plan(root: Path, findings: Iterable[Finding], options: Options, *, checksums: Optional[Mapping[str, str]] = None,
         put: Optional[Mapping[str, Optional[str]]] = None, picked: Optional[dict[str, Picked]] = None, **watch: Any) -> Plan:
    """Work out what cleaning these findings would do, without changing anything.

    Files with one of the checksums are held back, and so are files that the user may only read. By default these checksums
    are the ones recorded in the project; pass an empty mapping to clean such files as well. With "on_progress" and
    "cancelled" the caller can watch it and end it.
    For words that are only reported, "put" says what takes their place: other words, nothing, or None when they are to stay.
    To do this again for the same findings with other words, pass the same "picked" as before. Then no file is read twice.
    """
    root = Path(root).resolve()
    check_root(root)
    if checksums is None:
        checksums = recorded_checksums(root, **watch)
    result, picked = Plan(root, all_lists=getattr(checksums, "complete", True)), {} if picked is None else picked
    paths, finder, progress = PathMatcher(), Finder(text_rules(options)), Progress(**watch)
    moves: dict[str, Finding] = {}
    edits: dict[str, list[Finding]] = {}
    for finding in filter(can_change, findings):
        if finding.category == "file":
            moves.setdefault(finding.path, finding)
        else:
            edits.setdefault(finding.path, []).append(finding)

    sizes = {rel: size_of(root, rel) for rel in (*moves, *edits)}
    progress.begin("check", sizes)
    for rel in sizes:
        progress.go_on()
        progress.at(rel)
        try:
            if rel in moves:
                planned = _plan_move(root, moves[rel], paths, checksums)
            else:
                file = picked[rel] = picked.get(rel) or Picked(root, rel, edits[rel], finder)
                for words, places in Counter(words for words, _ in file.reported).items():
                    count = result.words.setdefault(words, [0, 0])
                    count[:] = count[0] + places, count[1] + 1
                planned = file.edit(put or {}, checksums)
        except (CleanError, OSError) as e:
            result.kept.append((rel, str(e)))
            progress.leave(rel)
            continue
        if planned is None:
            progress.finish(rel)
        elif planned.why:
            result.held.append(planned)
            result.kept.append((rel, next(iter(planned.why.values()))))
            progress.leave(rel)
        else:
            (result.moves if rel in moves else result.edits).append(planned.change)
            progress.finish(rel)
    progress.end()
    return result


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _new_backup(root: Path, insist: bool, helper: Optional[unlock.Root]) -> Path:
    home = root / BACKUP_DIR
    lock = None if home.is_dir() else unlock.lock_of(root)
    if lock and not lock.own and helper:
        helper.make_backups()
    else:
        with unlock.writable(root) if lock and lock.own and insist else contextlib.nullcontext():
            home.mkdir(exist_ok=True)
    (home / ".gitignore").write_text("*\n")
    name = datetime.now().strftime("%Y%m%d-%H%M%S")
    for attempt in range(100):
        folder = home / (f"{name}-{attempt + 1}" if attempt else name)
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue
    raise CleanError(f"cannot create a backup folder in {home}")


def _back_up(plan: Plan, helper: Optional[unlock.Root], progress: Progress) -> tuple[Path, str]:
    """Copy the files that are about to change, and write down what a backup is for. Returns its folder and when that was."""
    created, backup = datetime.now().astimezone().isoformat(timespec="seconds"), None
    try:
        backup = _new_backup(plan.root, any(change.lock for change in (*plan.edits, *plan.moves)), helper)
        progress.begin("copy", {edit.path: len(edit.before) for edit in plan.edits})
        for edit in plan.edits:
            progress.go_on()
            progress.at(edit.path)
            copy = backup / FILES / edit.path
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(edit.before)
            progress.finish(edit.path)
        _write_manifest(backup, created, plan.moves, plan.edits)
        progress.end()
        progress.go_on()
        return backup, created
    except BaseException as e:
        if backup:
            _discard(backup)
        if isinstance(e, OSError):
            raise CleanError(f"nothing was changed, the backup could not be written: {e}") from None
        raise


def _write_manifest(backup: Path, created: str, moves: Iterable[Move], edits: Iterable[Edit]) -> None:
    config.write_atomic(backup / MANIFEST, config.to_json({
        "created": created, "moved": [m.path for m in moves],
        "edited": [{"path": e.path, "before": _hash(e.before), "after": _hash(e.after)} for e in edits],
    }))


def _overwrite(root: Path, rel: str, before: bytes, after: bytes, lock: Optional[unlock.Lock], helper: Optional[unlock.Root]) -> None:
    """Change a file in place, so owner, permissions and links stay. When that fails, it gets back what it had."""
    path = root / rel
    if lock and not lock.own:
        if not helper:
            raise unlock.NotAllowed(str(lock))
        return helper.overwrite(rel, before, after)
    with unlock.writable(path) if lock else contextlib.nullcontext():
        file = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        try:
            as_root.put(file, before, after)
        finally:
            os.close(file)


def _move(root: Path, source: str, target: str, lock: Optional[unlock.Lock], helper: Optional[unlock.Root]) -> None:
    """Move a file or folder to a place in the project where there is nothing yet."""
    (root / target).parent.mkdir(parents=True, exist_ok=True)
    if lock and not lock.own:
        if not helper:
            raise unlock.NotAllowed(str(lock))
        return helper.move(source, target)
    unlock.move(root / source, root / target)


def _has(path: Path, data: bytes) -> bool:
    try:
        return not path.is_symlink() and path.read_bytes() == data
    except OSError:
        return False


def apply(plan: Plan, *, helper: Optional[unlock.Root] = None, then: Optional[Callable[[list[str]], None]] = None, **watch: Any) -> Outcome:
    """Carry out a plan. The backup is complete before the first file changes.

    When this is cancelled before that, Stopped is raised and nothing has changed. Later it ends after the file that it
    is at, and what was done until then can be undone. "then" gets the paths of some files after they have changed.
    The files of somebody else can only be changed with a helper.
    """
    outcome = Outcome(kept=list(plan.kept))
    if not plan:
        return outcome
    progress = Progress(**watch, then=then)
    backup, created = _back_up(plan, helper, Progress(**watch))
    done: list[Edit] = []
    progress.begin("change", {edit.path: len(edit.before) for edit in plan.edits})
    for edit in plan.edits:
        if progress.stopped():
            outcome.stopped = True
            break
        progress.at(edit.path)
        path, copy = plan.root / edit.path, backup / FILES / edit.path
        try:
            if not _has(locate(plan.root, edit.path), edit.before):
                raise CleanError("changed in the meantime")
            _overwrite(plan.root, edit.path, edit.before, edit.after, edit.lock, helper)
        except (CleanError, OSError) as e:
            whole = isinstance(e, CleanError) or _has(path, edit.before)
            outcome.kept.append((edit.path, str(e) if whole else f"{e}. The original is in {copy}"))
            if not whole:
                done.append(edit)
            progress.leave(edit.path)
        else:
            outcome.edited.append(edit.path)
            done.append(edit)
            progress.finish(edit.path)
    progress.end()

    moved: list[Move] = []
    progress.begin("move", {move.path: 0 for move in plan.moves})
    for move in plan.moves:
        if outcome.stopped or progress.stopped():
            outcome.stopped = True
            break
        progress.at(move.path)
        rel = move.path.rstrip("/")
        try:
            if not os.path.lexists(locate(plan.root, rel)):
                raise CleanError("no longer there")
            _move(plan.root, rel, f"{BACKUP_DIR}/{backup.name}/{FILES}/{rel}", move.lock, helper)
        except (CleanError, shutil.Error, OSError) as e:
            outcome.kept.append((move.path, str(e)))
            progress.leave(move.path)
        else:
            outcome.moved.append(move.path)
            moved.append(move)
            progress.finish(move.path)
    progress.end()

    if not done and not moved:
        _discard(backup)
        return outcome
    outcome.backup = backup.name
    if len(done) < len(plan.edits) or len(moved) < len(plan.moves):  # the others are as they were
        with contextlib.suppress(OSError):  # with too much in it, a backup is as good
            _write_manifest(backup, created, moved, done)
            for rel in {edit.path for edit in plan.edits}.difference(edit.path for edit in done):
                (backup / FILES / rel).unlink(missing_ok=True)
    return outcome


def _discard(backup: Path) -> None:
    shutil.rmtree(backup, ignore_errors=True)
    if {p.name for p in backup.parent.iterdir()} <= {".gitignore"}:
        shutil.rmtree(backup.parent, ignore_errors=True)


def backups(root: Path) -> list[dict]:
    """All backups of a project, newest first."""
    found = []
    for manifest in sorted((Path(root) / BACKUP_DIR).glob(f"*/{MANIFEST}"), reverse=True):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            found.append({"id": manifest.parent.name, "created": data["created"],
                          "moved": len(data["moved"]), "edited": len(data["edited"])})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def _in_backup(root: Path, backup: str) -> tuple[Path, dict]:
    """The folder of a backup, and what it is for."""
    if backup not in {b["id"] for b in backups(root)}:
        raise CleanError(f"there is no backup called {backup}")
    folder = root / BACKUP_DIR / backup
    return folder, json.loads((folder / MANIFEST).read_text(encoding="utf-8"))


def paths_in(root: Path, backup: str) -> list[str]:
    """What restoring a backup puts back, in the order in which that happens."""
    manifest = _in_backup(Path(root).resolve(), backup)[1]
    return [*(item["path"] for item in manifest["edited"]), *manifest["moved"]]


def _lock_on_the_way_back(root: Path, folder: Path, rel: str) -> Optional[unlock.Lock]:
    """What keeps the user from moving something from a backup to where it was."""
    parent = (root / rel).parent
    return unlock.lock_of_move(folder / FILES / rel.rstrip("/")) or (unlock.lock_of(parent) if parent.is_dir() else None)


def restoring_needs_password(root: Path, backup: str) -> bool:
    """Whether files of somebody else have to be changed to undo a clean."""
    root = Path(root).resolve()
    folder, manifest = _in_backup(root, backup)

    def foreign(find: Callable[[], Optional[unlock.Lock]]) -> bool:
        try:
            lock = find()
            return lock is not None and not lock.own
        except (CleanError, OSError):
            return False
    return (any(foreign(lambda rel=item["path"]: unlock.lock_of(locate(root, rel))) for item in manifest["edited"])
            or any(foreign(lambda rel=rel: _lock_on_the_way_back(root, folder, rel)) for rel in manifest["moved"]))


def restore(root: Path, backup: str, *, helper: Optional[unlock.Root] = None, then: Optional[Callable[[list[str]], None]] = None, **watch: Any) -> Outcome:
    """Put everything from a backup back. Files that changed since the clean are left alone and stay in the backup.

    When this is cancelled, it ends after the file that it is at. The backup stays, and the next time goes on from there.
    """
    root = Path(root).resolve()
    folder, manifest = _in_backup(root, backup)
    outcome, progress = Outcome(backup=backup), Progress(**watch, then=then)
    edits = {item["path"]: item for item in manifest["edited"]}

    def put_back(rel: str) -> bool:
        """Undo an edit. False when there is nothing to undo."""
        path, copy = locate(root, rel), folder / FILES / rel
        now = path.read_bytes() if path.is_file() and not path.is_symlink() else None
        current = None if now is None else _hash(now)
        if current == edits[rel]["before"]:
            return False
        original = copy.read_bytes()
        if now is None or current != edits[rel]["after"]:
            raise CleanError(f"changed since the clean, the original is in {copy}")
        _overwrite(root, rel, now, original, unlock.lock_of(path), helper)
        return True

    def move_back(rel: str) -> bool:
        source = folder / FILES / rel.rstrip("/")
        if not os.path.lexists(source):
            return False  # it was never moved, or an earlier restore already put it back
        if os.path.lexists(locate(root, rel)):
            raise CleanError(f"there is a new one, the original is in {source}")
        _move(root, source.relative_to(root).as_posix(), rel.rstrip("/"), _lock_on_the_way_back(root, folder, rel), helper)
        return True

    sizes = {rel: size_of(folder / FILES, rel) for rel in (*edits, *manifest["moved"])}
    progress.begin("back", sizes)
    for rel in sizes:
        if progress.stopped():
            outcome.stopped = True
            break
        progress.at(rel)
        undo, back = (put_back, outcome.edited) if rel in edits else (move_back, outcome.moved)
        try:
            if undo(rel):
                back.append(rel)
        except (CleanError, shutil.Error, OSError) as e:
            outcome.kept.append((rel, str(e)))
            progress.leave(rel)
        else:
            progress.finish(rel)
    progress.end()

    if not outcome.kept and not outcome.stopped:
        _discard(folder)
    return outcome


def cleanable(result: ScanResult, sentences: bool = False, reported: bool = False) -> list[Finding]:
    """What clean takes care of on its own, and what it only does when asked to: credits inside sentences, and what is only reported."""
    actions = {MOVE, STRIP, *([SUGGEST] if sentences else []), *([REPORT] if reported else [])}
    return [f for f in result.findings if f.action in actions and can_change(f)]
