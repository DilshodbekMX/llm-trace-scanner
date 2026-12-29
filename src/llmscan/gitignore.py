"""gitignore pattern matching, used for .gitignore files and for the exclude list."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


@dataclass(frozen=True)
class Pattern:
    regex: "re.Pattern[str]"
    negated: bool
    folders_only: bool


def _translate(glob: str) -> str:
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i) and (i == 0 or glob[i - 1] == "/"):
            out.append("(?:.*/)?")
            i += 3
        elif glob[i:] == "**" and (i == 0 or glob[i - 1] == "/"):
            out.append(".+")
            i += 2
        elif glob[i] == "*":
            while glob.startswith("*", i):
                i += 1
            out.append("[^/]*")
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        elif glob[i] == "[":
            end = glob.find("]", i + (3 if glob[i + 1:i + 2] in ("!", "^") else 2))
            if end < 0:
                return "(?!)"  # git never matches an unclosed bracket
            body = glob[i + 1:end]
            negate = body[:1] in ("!", "^")
            body = body[1:] if negate else body
            body = re.sub(r"\\(.)", r"\1", body).replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
            out.append(f"(?!/)[{'^' if negate else ''}{body.replace('^', chr(92) + '^')}]")
            i = end + 1
        elif glob[i] == "\\" and i + 1 < len(glob):
            out.append(re.escape(glob[i + 1]))
            i += 2
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return "".join(out)


def parse(lines: Iterable[str]) -> tuple[Pattern, ...]:
    patterns = []
    for line in lines:
        line = line.rstrip("\r\n")
        line = re.sub(r"(?<!\\)((?:\\\\)*) +$", r"\1", line)
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        if negated:
            line = line[1:]
        folders_only = line.endswith("/")
        if folders_only:
            line = line[:-1]
        if not line:
            continue
        anchored = "/" in line
        try:
            regex = re.compile(("" if anchored else "(?:.*/)?") + _translate(line.lstrip("/") if anchored else line),
                               re.S)
        except re.error:
            continue
        patterns.append(Pattern(regex, negated, folders_only))
    return tuple(patterns)


class Ignore:
    """One folder's patterns, chained to those of the folders above it.

    Paths are relative to the scanned folder. For a folder below it, base is the part to cut off;
    for a folder above it, prefix is the part to put in front.
    """

    def __init__(self, patterns: tuple[Pattern, ...], base: str = "", parent: Optional["Ignore"] = None,
                 prefix: str = ""):
        self.patterns = patterns
        self.base = base
        self.parent = parent
        self.prefix = prefix

    def matches(self, rel: str, is_dir: bool) -> bool:
        level: Optional[Ignore] = self
        while level:
            sub = level.prefix + rel[len(level.base):]
            for pattern in reversed(level.patterns) if rel.startswith(level.base) else ():
                if (is_dir or not pattern.folders_only) and pattern.regex.fullmatch(sub):
                    return not pattern.negated
            level = level.parent
        return False

    def covers(self, rel: str) -> bool:
        """Whether a file is ignored itself or through any folder above it."""
        parts = rel.split("/")
        folders = ("/".join(parts[:n]) for n in range(1, len(parts)))
        return any(self.matches(folder, True) for folder in folders) or self.matches(rel, False)


def load(folder: Path, base: str = "", parent: Optional[Ignore] = None, prefix: str = "") -> Optional[Ignore]:
    """The rules that apply inside a folder: its own .gitignore on top of the parent's."""
    try:
        text = (folder / ".gitignore").read_text(encoding="utf-8-sig", errors="surrogateescape")
    except (OSError, ValueError):
        return parent
    return Ignore(parse(text.split("\n")), base, parent, prefix)


def load_above(root: Path) -> Optional[Ignore]:
    """The rules a scanned folder inherits from the folders between it and the repository root."""
    repo = next((p for p in (root, *root.parents) if (p / ".git").exists()), root)
    inside = root.relative_to(repo).parts
    rules = None
    for depth in range(len(inside)):
        rules = load(repo.joinpath(*inside[:depth]), parent=rules, prefix="/".join(inside[depth:]) + "/")
    return rules
