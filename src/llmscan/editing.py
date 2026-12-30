"""Changing files by hand: the text of one and the traces in it, or the same words in many. Saving makes a backup like cleaning."""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import os
import re
import warnings
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Optional

from llmscan import cleaner, config, engine, unlock
from llmscan.cleaner import CleanError
from llmscan.matcher import LATEX, PATCHES, Finder, Match, decode, remove

MAX_SIZE = config.MAX_FILE_SIZE  # with more text, typing gets slow
MAX_MARKS = 2_000
_MAX_COMPARED = 5_000_000  # pairs of equal lines

_LINE_END = re.compile("\r\n|\n|\r")
_WIDE = re.compile("[\U00010000-\U0010ffff]")
_NAMES = {"utf-8": "UTF-8", "utf-8-sig": "UTF-8 with BOM", "latin-1": "not UTF-8"}
_ENDS = {"\n": "LF", "\r\n": "CRLF", "\r": "CR"}


def unfit(path: Path) -> Optional[str]:
    """Why a file cannot be edited here. One that is only read-only can be, once the user has allowed it."""
    if path.is_dir():
        return "it is a folder"
    if path.is_symlink() or not path.is_file():
        return "it is no longer there"
    if path.stat().st_size > MAX_SIZE:
        return f"it is larger than {MAX_SIZE >> 20} MB"
    try:
        unlock.lock_of(path)
    except OSError as e:
        return str(e)
    return None


def _in_words(lock: unlock.Lock) -> str:
    return "is read-only" if lock.own else f"is read-only and belongs to {lock.owner}, so the system will ask for your password"


def version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read(root: Path, rel: str, expected: Optional[str] = None) -> bytes:
    """A file that can be edited, which has to be in the expected version."""
    path = cleaner.locate(root, rel)
    reason = unfit(path)
    data = b"" if reason else path.read_bytes()
    if reason or engine.is_binary(data):
        raise CleanError(f"{rel} cannot be edited here, because {reason or 'it is not a text file'}")
    if expected not in (None, version(data)):
        raise CleanError("another program has changed this file since you opened it, so your changes cannot be saved. "
                         "Copy what you need, then close the file and open it again")
    return data


def opened(data: bytes) -> dict:
    """A file as a text field of a browser has it, where all lines end in the same way."""
    text, encoding = decode(data)
    ends = [_ENDS[end] for end, _ in Counter(_LINE_END.findall(text)).most_common()]
    return {"text": _LINE_END.sub("\n", text), "version": version(data), "encoding": _NAMES[encoding], "line_ends": " and ".join(ends)}


def _with_line_ends(before: str, text: str) -> str:
    """An edited text with the line ends of the file. In a file that mixes them, every line that was there keeps its own."""
    ends = _LINE_END.findall(before)
    kinds = Counter(ends).most_common()
    usual = kinds[0][0] if kinds else "\n"
    if len(kinds) < 2:
        return text.replace("\n", usual)
    old, new = _LINE_END.split(before), text.split("\n")
    start, end = cleaner.common_ends(old, new)
    left, right = old[start:len(old) - end], new[start:len(new) - end]
    count = Counter(right)
    if sum(count[line] for line in left) > _MAX_COMPARED:
        raise CleanError("the file mixes different line ends, and with so many changes they cannot be kept")
    same = [(0, 0, start), (len(old) - end, len(new) - end, end)]
    same += [(start + a, start + b, size) for a, b, size in difflib.SequenceMatcher(None, left, right, autojunk=False).get_matching_blocks()]
    kept = {b + i: ends[a + i] for a, b, size in same for i in range(size) if a + i < len(ends)}
    return "".join(line + kept.get(number, usual) for number, line in enumerate(new[:-1])) + new[-1]


def encoded(data: bytes, text: str) -> bytes:
    """What to save for an edited text. All that was not edited stays the same, byte for byte."""
    before, encoding = decode(data)
    return cleaner.encode(_with_line_ends(before, _LINE_END.sub("\n", text)), encoding)


def _syntax_error(suffix: str, data: bytes) -> Optional[dict]:
    try:
        if suffix in cleaner.JSON:
            json.loads(data)
        elif suffix in cleaner.PYTHON:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                ast.parse(data)
    except json.JSONDecodeError as e:
        return {"text": f"This is no longer valid JSON: {e.msg}", "line": e.lineno, "column": e.colno}
    except SyntaxError as e:
        return {"text": f"Python can no longer read this: {e.msg}", "line": e.lineno or 1, "column": e.offset or 1}
    except (ValueError, RecursionError, MemoryError):
        return {"text": "This can no longer be read", "line": 1, "column": 1}
    return None


def broken(rel: str, before: bytes, after: bytes) -> Optional[dict]:
    """The mistake that an edit puts into a JSON or Python file that had none."""
    suffix = os.path.splitext(rel)[1].lower()
    mistake = _syntax_error(suffix, after)
    return mistake if mistake and not _syntax_error(suffix, before) else None


def _traces(rel: str, text: str, options: engine.Options) -> list[Match]:
    found = Finder(engine.text_rules(options)).find(text.encode("utf-8", "replace"), os.path.splitext(rel)[1].lower())[1]
    return [match for match in found if not options.baseline.covers(rel, match.rule.id)]


def _in_browser(text: str) -> Callable[[int], int]:
    """Turns a place in a text into the one that a browser has for it, which counts some characters twice."""
    wide = [m.start() for m in _WIDE.finditer(text)]
    return lambda place: place + bisect_left(wide, place)


def marks(rel: str, text: str, options: engine.Options, named: Iterable[tuple[int, int]] = ()) -> dict:
    """The traces in a text and other places that have a name in them, in order. Cleaning can take out those with "cut"."""
    places = [(m.start, m.end, m.rule.description, m.confidence, m.action != engine.REPORT) for m in _traces(rel, text, options)]
    places += [(start, end, "", "", False) for start, end in named]
    at = _in_browser(text)
    result: list[dict] = []
    last = 0
    for start, end, what, confidence, cut in sorted(places, key=lambda place: (place[0], not place[2])):
        if start < last:
            continue
        last = end
        result.append({"start": at(start), "end": at(end), "what": what, "confidence": confidence, "cut": cut})
    return {"marks": result[:MAX_MARKS], "more": max(len(result) - MAX_MARKS, 0)}


def cut(rel: str, text: str, options: engine.Options, start: int) -> dict:
    """How cleaning would take out the trace that starts at a place: which part of the text to replace, and with what."""
    at, suffix = _in_browser(text), os.path.splitext(rel)[1].lower()
    trace = next((m for m in _traces(rel, text, options) if at(m.start) == start and m.action != engine.REPORT), None)
    if trace is None:
        raise CleanError("there is nothing here that cleaning would remove")
    after = remove(text, [trace], suffix)
    problem = cleaner.objection(suffix, text.encode("utf-8", "replace"), after.encode("utf-8", "replace"), text, [trace])
    if problem:
        raise CleanError(f"cleaning leaves this alone, because {problem}. You can still change it by hand")
    first, last = cleaner.common_ends(text, after)
    return {"start": at(first), "end": at(len(text) - last), "text": after[first:len(after) - last]}


def save(root: Path, rel: str, text: str, expected: str, anyway: bool = False, unlocked: bool = False,
         helper: Optional[unlock.Root] = None) -> dict:
    """Save an edited text and make a backup of the file. If something speaks against it, return that and only save when told to.

    When the user has allowed to change a read-only file once, it is "unlocked" from then on. The files of somebody else need a helper.
    """
    cleaner.check_root(root)
    data = read(root, rel, expected)
    after = encoded(data, text)
    if after == data:
        return {"backup": None, "version": expected}
    where, lock = cleaner.recorded_beside(root, rel, data), unlock.lock_of(root / rel)
    pinned = where and {"text": f"Its checksum is recorded in {where}, and a check against it will fail after this", "line": None}
    locked = lock and not unlocked and {"text": f"This file {_in_words(lock)}", "line": None, "lock": True}
    problems = [problem for problem in (broken(rel, data, after), pinned, locked) if problem]
    if problems and not anyway:
        return {"problems": problems}
    outcome = cleaner.apply(cleaner.Plan(root, edits=[cleaner.Edit(rel, data, after, 0, lock)]), helper=helper)
    if not outcome.edited:
        raise CleanError(f"the file was not saved: {outcome.kept[0][1]}")
    return {"backup": outcome.backup, "version": version(after)}


@dataclass(frozen=True)
class Replacement:
    """The same words in many files, to be replaced letter for letter."""
    words: str
    by: str
    exact: bool = True  # small and capital letters count
    lists: dict = field(default_factory=dict)  # of checksums, for the folders seen so far

    def edit(self, root: Path, rel: str) -> Optional[cleaner.Edit]:
        """What this makes of a file. None if the words are not in it."""
        path = cleaner.locate(root, rel)
        if path.is_symlink() or not path.is_file():
            return None
        data = path.read_bytes()
        if engine.is_binary(data):
            return None
        text, encoding = decode(data)
        after, count = re.subn(re.escape(self.words), lambda _: self.by, text, flags=0 if self.exact else re.IGNORECASE)
        if not count:
            return None
        if after == text:
            return cleaner.Edit(rel, data, data, count)
        reason = unfit(path)
        if reason:
            raise CleanError(reason)
        return cleaner.Edit(rel, data, cleaner.encode(after, encoding), count, unlock.lock_of(path))

    def caution(self, root: Path, edit: cleaner.Edit) -> Optional[str]:
        """Why someone should look at a change before it is made."""
        what = self._danger(root, edit)
        if not edit.lock:
            return what
        return f"{what}. The file {_in_words(edit.lock)}" if what else f"it {_in_words(edit.lock)}"

    def _danger(self, root: Path, edit: cleaner.Edit) -> Optional[str]:
        suffix = os.path.splitext(edit.path)[1].lower()
        problem = cleaner.objection(suffix, edit.before, edit.after, decode(edit.before)[0], [])
        if problem:
            return problem
        if suffix in LATEX:
            return "this is a paper, and publishers ask authors to say which AI they used"
        if suffix in PATCHES:
            return "this is a patch, and may not apply any more"
        where = cleaner.recorded_beside(root, edit.path, edit.before, self.lists)
        return where and f"its checksum is recorded in {where}, and a check against it will fail after this"

    def apply(self, root: Path, files: Iterable[str], insist: Collection[str] = (), *, helper: Optional[unlock.Root] = None,
              then: Optional[Callable[[list[str]], None]] = None, **watch: Any) -> tuple[cleaner.Outcome, int]:
        """Replace the words in these files after making a backup. Also returns how many times. It can be watched like any cleaning.

        Files that are read-only stay as they are, unless the user insists.
        """
        cleaner.check_root(root)
        plan, progress = cleaner.Plan(root), cleaner.Progress(**watch)
        sizes = {rel: cleaner.size_of(root, rel) for rel in files}
        progress.begin("find", sizes)
        for rel in sizes:
            progress.go_on()
            progress.at(rel)
            try:
                edit = self.edit(root, rel)
                if edit and edit.lock and cleaner.LOCKED not in insist:
                    raise CleanError(str(edit.lock))
                if edit and edit.after != edit.before:
                    plan.edits.append(edit)
            except (CleanError, OSError) as e:
                plan.kept.append((rel, str(e)))
                progress.leave(rel)
            else:
                progress.finish(rel)
        progress.end()
        outcome = cleaner.apply(plan, helper=helper, then=then, **watch)
        done = set(outcome.edited)
        return outcome, sum(edit.count for edit in plan.edits if edit.path in done)
