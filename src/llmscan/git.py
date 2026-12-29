"""Which files changed, according to git."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional


class GitError(RuntimeError):
    pass


def _git(root: Path, *args: str) -> bytes:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=60)
    except FileNotFoundError:
        raise GitError("git is not installed") from None
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} took too long") from None
    if done.returncode:
        message = done.stderr.decode(errors="replace").strip()
        raise GitError(message.splitlines()[0] if message else f"git {args[0]} failed")
    return done.stdout


def _paths(output: bytes) -> list[str]:
    return [p.decode("utf-8", "surrogateescape") for p in output.split(b"\0") if p]


def changed_files(root: Path, staged: bool = False, base: Optional[str] = None) -> list[str]:
    """Changed files below root, relative to it. Deleted files are left out."""
    _git(root, "rev-parse", "--is-inside-work-tree")
    diff = ("diff", "--name-only", "-z", "--relative", "--diff-filter=d")
    if staged:
        return _paths(_git(root, *diff, "--cached"))
    if base:
        if base.startswith("-"):
            raise GitError(f"not a revision: {base}")
        return _paths(_git(root, *diff, f"{base}...HEAD", "--"))
    try:
        _git(root, "rev-parse", "--verify", "--quiet", "HEAD")
        tracked = _paths(_git(root, *diff, "HEAD"))
    except GitError:
        tracked = _paths(_git(root, *diff, "--cached"))
    return sorted({*tracked, *_paths(_git(root, "ls-files", "--others", "--exclude-standard", "-z"))})


def read_staged(root: Path, path: str) -> bytes:
    """The content about to be committed, which can differ from the file on disk."""
    return _git(root, "show", f":./{path}")
