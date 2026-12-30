"""The results of the last scans, kept on this computer so that the page can show them again without a new scan.

They have lines from the scanned files in them, so no other user can read them. Nothing goes into the project itself,
because a scan does not change it.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
import tempfile
import zlib
from dataclasses import fields
from pathlib import Path
from typing import Iterable, Optional

from llmscan.engine import Finding

FORMAT = 1  # of these files; one that is written in another way is not opened
KEEP = 8  # folders, as many as the page lists
_COLUMNS = [f.name for f in fields(Finding)]
_UNREADABLE = (OSError, EOFError, ValueError, KeyError, TypeError, zlib.error)


def folder() -> Path:
    """Where this system wants files that a program can do without."""
    try:
        if sys.platform == "darwin":
            place = Path.home() / "Library" / "Caches"
        elif os.name == "nt":
            place = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        else:
            place = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    except RuntimeError as e:
        raise FileNotFoundError("this user has no home folder") from e
    return place / "llm-trace-scanner"


def _file(root: Path) -> Path:
    return folder() / (hashlib.sha256(os.fsencode(root)).hexdigest()[:32] + ".json.gz")


def where() -> str:
    """For the user, who may want to look at these files or delete them."""
    try:
        return str(folder())
    except OSError:
        return ""


def _files() -> list[tuple[float, Path]]:
    """When each of them was used, the last one first."""
    found = []
    for path in folder().glob("*.json.gz"):
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:  # it has just been deleted
            continue
    return sorted(found, reverse=True)


def _head(line: str) -> dict:
    head = json.loads(line)
    if (head.pop("format"), head.pop("columns")) != (FORMAT, _COLUMNS):
        raise ValueError("written by another version")
    return head


def save(root: Path, head: dict, rest: dict, findings: Iterable[Finding]) -> None:
    """One JSON value per line: what a list of folders has to know, everything else about the scan, and then each finding."""
    folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(".tmp", dir=folder())  # only this user can read it
    try:
        with os.fdopen(handle, "wb") as raw, gzip.open(raw, "wt", compresslevel=1, encoding="ascii") as f:
            for line in ({"format": FORMAT, "columns": _COLUMNS, "path": str(root), **head}, rest):
                f.write(json.dumps(line) + "\n")
            for finding in findings:
                f.write(json.dumps([getattr(finding, name) for name in _COLUMNS]) + "\n")
        os.replace(temporary, _file(root))
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    for _, path in _files()[KEEP:]:
        path.unlink(missing_ok=True)


def _read_head(path: Path) -> Optional[dict]:
    try:
        with gzip.open(path, "rt", encoding="ascii") as f:
            return _head(f.readline())
    except _UNREADABLE:
        return None


def head_of(root: Path) -> Optional[dict]:
    """The first line of what is kept for a folder, or None."""
    try:
        return _read_head(_file(root))
    except OSError:
        return None


def recent() -> list[dict]:
    """The first lines for all folders whose results are kept, the one used last first."""
    try:
        return [head for _, path in _files() if (head := _read_head(path))][:KEEP]
    except OSError:
        return []


def load(root: Path) -> Optional[tuple[dict, dict, list[Finding]]]:
    """What was saved for a folder. None when there is nothing, or when it cannot be read any more."""
    try:
        with gzip.open(_file(root), "rt", encoding="ascii") as f:
            head, rest = _head(f.readline()), json.loads(f.readline())
            findings = [Finding(*json.loads(line)) for line in f]
        for finding in findings:  # JSON has no tuples
            finding.highlight = finding.highlight and tuple(finding.highlight)
            finding.places = [tuple(place) for place in finding.places]
            finding.covers = tuple(finding.covers)
    except _UNREADABLE:
        return None
    return head, rest, findings


def touch(root: Path) -> None:
    """It has just been used."""
    try:
        os.utime(_file(root))
    except OSError:
        pass  # then it is only not the first one in the list


def forget(root: Path) -> None:
    _file(root).unlink(missing_ok=True)
