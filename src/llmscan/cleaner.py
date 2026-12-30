"""Remove traces from a project, always with a way back.

Files and folders are moved to a backup folder and edited files are copied there first, so restore() can undo a
clean completely. Only files that still look the way they did during the scan are touched, and files whose checksum
is written down somewhere in the project only when the caller insists.
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import itertools
import json
import os
import re
import shutil
import time
import warnings
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping, Optional, Sequence

from llmscan import config
from llmscan.engine import BACKUP_DIR, Finding, Options, PathMatcher, ScanResult, is_skipped_dir, text_rules
from llmscan.matcher import JSON, NESTED, Finder, Lines, Match, decode, remove
from llmscan.rules import MOVE, STRIP, SUGGEST

MANIFEST = "manifest.json"
PYTHON = frozenset({".py", ".pyi"})

_CHECKSUM_LIST = re.compile(r"(?:.*[^a-z])?(?:sha-?\d*|md5|b2|check)[_-]?sums?(?:[^a-z].*)?|.*\.(?:sha(?:1|256|512)|md5)", re.I)
_CHECKSUM = re.compile(rb"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{128}|[0-9a-fA-F]{64}|[0-9a-fA-F]{40}|[0-9a-fA-F]{32})(?![0-9a-fA-F])")
_MAX_ENTRIES = 5000  # a folder with more files than this holds data
_MAX_LIST = 20_000_000  # bytes


class CleanError(RuntimeError):
    pass


class _Pinned(CleanError):
    pass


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


@dataclass
class Plan:
    root: Path
    moves: list[Move] = field(default_factory=list)
    edits: list[Edit] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)  # path and the reason it stays as it is
    pinned: int = 0  # how many of those stay because of their checksum
    all_lists: bool = True  # False when a list of checksums may have been missed

    def __bool__(self) -> bool:
        return bool(self.moves or self.edits)


@dataclass
class Outcome:
    backup: Optional[str] = None  # id to pass to restore()
    moved: list[str] = field(default_factory=list)
    edited: list[str] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)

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


def recorded_checksums(root: Path, seconds: float = 20.0) -> Checksums:
    """Find the checksums in lists such as SHA256SUMS, also in folders that a scan leaves out.

    Nothing outside of the root is read. The folders closest to it come first, in case the time is not enough for all.
    """
    found = Checksums()
    root = Path(root).resolve()
    folders, until = deque([str(root)]), time.monotonic() + seconds
    while folders:
        if time.monotonic() > until:
            found.complete = False
            break
        folders += _read_lists(folders.popleft(), root, found)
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


def _check_not_pinned(data: bytes, checksums: Mapping[str, str]) -> None:
    where = recorded_in(data, checksums)
    if where:
        raise _Pinned(f"its checksum is recorded in {where}")


def _code(source: bytes, strings: bool = True) -> Optional[str]:
    """What a Python file does, leaving out docstrings and comments, and all other strings if asked to. None when it cannot be parsed."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list):  # a string on its own does nothing, wherever it stands
            body[:] = [n for n in body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str))]
        if not strings and isinstance(node, ast.JoinedStr):
            node.values[:] = [value for value in node.values if not isinstance(value, ast.Constant)]
        elif not strings and isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            node.value = ""
    return ast.dump(tree)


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


def _breaks_code(suffix: str, text: str, phrases: Sequence[Match]) -> bool:
    """Whether the phrases of the user are in more than the texts and comments of a program."""
    if suffix in _MARKUP:
        before, after = (re.sub(_QUOTED, "", "".join(re.findall(r"<[^<>]*>", part))) for part in (text, remove(text, phrases, suffix)))
        return before != after
    words = [m for m in phrases if " " not in m.rule.words]  # more than one word in code is a text between tags
    return bool(words) and _without_comments(text, suffix, False) != _without_comments(remove(text, words, suffix), suffix, False)


def objection(suffix: str, before: bytes, after: bytes, text: str, chosen: Sequence[Match]) -> Optional[str]:
    """Why an edit must not be made, if it would break the file. The phrases of the user may also be in the strings of a program."""
    phrases = [m for m in chosen if m.rule.kind == "phrase"]
    if suffix in PYTHON:
        code = _code(before)
        if code is not None and phrases and _code(before, strings=False) == _code(after, strings=False):
            code = _code(remove(text, phrases, suffix).encode("utf-8", "replace"))
        if code is not None and _code(after) != code:
            return "the text is part of the code"
    elif suffix in JSON and _is_json(before) and not _is_json(after):
        return "the file would no longer be valid JSON"
    elif suffix in _COMMENTS:
        # Tracking parameters and invisible characters are taken out of strings as well, but credits only out of comments.
        expected = remove(text, [m for m in chosen if m.rule.kind not in ("credit", "attribution", "trailer", "statement")], suffix)
        if _without_comments(expected, suffix) != _without_comments(decode(after)[0], suffix) or phrases and _breaks_code(suffix, text, phrases):
            return "the text is part of the code"
    return None


def _plan_edit(root: Path, rel: str, wanted: list[Finding], finder: Finder, checksums: Mapping[str, str]) -> Edit:
    path = locate(root, rel)
    if path.is_symlink() or not path.is_file():
        raise CleanError("no longer there")
    before = path.read_bytes()
    suffix = path.suffix.lower()
    text, matches = finder.find(before, suffix)
    lines = Lines(text)
    here = {(m.rule.id, *lines.locate(m.start)): m for m in matches if m.action in (STRIP, SUGGEST)}
    chosen = []
    for finding in wanted:
        match = here.get((finding.id, (finding.line or 0) - 1, (finding.column or 0) - 1))
        if match is None or match.text[:200] != finding.match:
            raise CleanError("changed since the scan, scan again")
        chosen.append(match)
    after = encode(remove(text, chosen, suffix), decode(before)[1])
    problem = objection(suffix, before, after, text, chosen)
    if problem:
        raise CleanError(problem)
    if not os.access(path, os.W_OK):
        raise CleanError("read-only")
    _check_not_pinned(before, checksums)
    return Edit(rel, before, after, len(chosen))


def plan(root: Path, findings: Iterable[Finding], options: Options, *, checksums: Optional[Mapping[str, str]] = None) -> Plan:
    """Work out what cleaning these findings would do, without changing anything.

    Files with one of the checksums stay as they are. By default these are the ones recorded in the project; pass an
    empty mapping to clean such files as well.
    """
    root = Path(root).resolve()
    check_root(root)
    if checksums is None:
        checksums = recorded_checksums(root)
    result = Plan(root, all_lists=getattr(checksums, "complete", True))
    paths = PathMatcher()
    finder = Finder(text_rules(options))
    edits: dict[str, list[Finding]] = {}
    seen = set()
    for finding in findings:
        if finding.action in (STRIP, SUGGEST):
            edits.setdefault(finding.path, []).append(finding)
        elif finding.action == MOVE and finding.path not in seen:
            seen.add(finding.path)
            try:
                path = locate(root, finding.path)
                rel = finding.path.rstrip("/")
                rule = paths.match(rel, path.is_dir())
                if not os.path.lexists(path):
                    raise CleanError("no longer there")
                if rule is None or rule.action != MOVE:
                    raise CleanError("not something an AI tool creates")
                if checksums and path.is_file() and not path.is_symlink():
                    _check_not_pinned(path.read_bytes(), checksums)
                result.moves.append(Move(finding.path, finding.count))
            except (CleanError, OSError) as e:
                result.kept.append((finding.path, str(e)))
                result.pinned += isinstance(e, _Pinned)
    for rel, wanted in edits.items():
        try:
            result.edits.append(_plan_edit(root, rel, wanted, finder, checksums))
        except (CleanError, OSError) as e:
            result.kept.append((rel, str(e)))
            result.pinned += isinstance(e, _Pinned)
    return result


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _new_backup(root: Path) -> Path:
    home = root / BACKUP_DIR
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


def apply(plan: Plan) -> Outcome:
    """Carry out a plan. The backup is complete before the first file changes."""
    outcome = Outcome(kept=list(plan.kept))
    if not plan:
        return outcome
    try:
        backup = _new_backup(plan.root)
        files = backup / "files"
        for edit in plan.edits:
            copy = files / edit.path
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(edit.before)
        manifest = {
            "created": datetime.now().astimezone().isoformat(timespec="seconds"),
            "moved": [m.path for m in plan.moves],
            "edited": [{"path": e.path, "before": _hash(e.before), "after": _hash(e.after)} for e in plan.edits],
        }
        config.write_atomic(backup / MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    except OSError as e:
        raise CleanError(f"nothing was changed, the backup could not be written: {e}") from None

    outcome.backup = backup.name
    for edit in plan.edits:
        path = plan.root / edit.path
        try:
            if path.is_symlink() or path.read_bytes() != edit.before:
                raise CleanError("changed while cleaning")
            path.write_bytes(edit.after)  # in place, so owner, permissions and links stay
            outcome.edited.append(edit.path)
        except (CleanError, OSError) as e:
            outcome.kept.append((edit.path, str(e)))
    for move in plan.moves:
        target = files / move.path.rstrip("/")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(plan.root / move.path.rstrip("/"), target)
            outcome.moved.append(move.path)
        except (shutil.Error, OSError) as e:
            outcome.kept.append((move.path, str(e)))
    if not outcome.edited and not outcome.moved:
        _discard(backup)
        outcome.backup = None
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


def restore(root: Path, backup: str) -> Outcome:
    """Put everything from a backup back. Files that changed since the clean are left alone and stay in the backup."""
    root = Path(root).resolve()
    if backup not in {b["id"] for b in backups(root)}:
        raise CleanError(f"there is no backup called {backup}")
    folder = root / BACKUP_DIR / backup
    manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    outcome = Outcome(backup=backup)

    for item in manifest["edited"]:
        rel = item["path"]
        try:
            path, copy = locate(root, rel), folder / "files" / rel
            current = _hash(path.read_bytes()) if path.is_file() and not path.is_symlink() else None
            if current == item["before"]:
                continue
            original = copy.read_bytes()
            if current != item["after"]:
                raise CleanError(f"changed since the clean, the original is in {copy}")
            path.write_bytes(original)
            outcome.edited.append(rel)
        except (CleanError, OSError) as e:
            outcome.kept.append((rel, str(e)))

    for rel in manifest["moved"]:
        source = folder / "files" / rel.rstrip("/")
        if not os.path.lexists(source):
            continue  # it was never moved, or an earlier restore already put it back
        try:
            path = locate(root, rel)
            if os.path.lexists(path):
                raise CleanError(f"there is a new one, the original is in {source}")
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(source, path)
            outcome.moved.append(rel)
        except (CleanError, shutil.Error, OSError) as e:
            outcome.kept.append((rel, str(e)))

    if not outcome.kept:
        _discard(folder)
    return outcome


def cleanable(result: ScanResult, sentences: bool = False) -> list[Finding]:
    """What clean takes care of on its own, and with sentences also what it only does when asked to."""
    return [f for f in result.findings if f.action in ((MOVE, STRIP, SUGGEST) if sentences else (MOVE, STRIP))]
