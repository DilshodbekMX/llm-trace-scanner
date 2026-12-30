"""Changing files that the user may only read.

The owner of a file can always make it writable, so that needs no password. For the files of somebody else the system asks
for one, in a window of its own or in the terminal. The scanner never gets to see it: all that it does is to start a small
program (as_root.py) that runs as root and can change files in one folder.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import select
import shutil
import stat
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

try:
    import pwd
except ImportError:  # Windows
    pwd = None  # type: ignore[assignment]

WINDOW, TERMINAL = "window", "terminal"  # where the system can ask for the password
PROGRAM = Path(__file__).with_name("as_root.py")
SHOWN = 37  # that much of the end of a command is shown in the window for the password
NO_WAY = "there is no way to ask for the password here. Start the scanner in a terminal, so that the system can ask there"


class NotAllowed(PermissionError):
    """A file stays as it is, because nobody gave the permission to change it."""


@dataclass(frozen=True)
class Lock:
    """Why a file or folder cannot be changed right away."""
    owner: str
    own: bool  # the user is the owner, so that no password is needed

    def __str__(self) -> str:
        return "read-only" if self.own else f"read-only, and it belongs to {self.owner}"


def lock_of(path: Path) -> Optional[Lock]:
    """None for a file that can be changed. One that nobody can change raises an error."""
    if os.access(path, os.W_OK):
        return None
    got = os.stat(path)
    if hasattr(os, "statvfs") and os.statvfs(path).f_flag & os.ST_RDONLY:
        raise NotAllowed("the whole disk is read-only")
    try:
        owner = pwd.getpwuid(got.st_uid).pw_name if pwd else ""
    except KeyError:
        owner = f"user {got.st_uid}"
    return Lock(owner, not hasattr(os, "geteuid") or got.st_uid == os.geteuid())


def _touched(path: Path) -> list[Path]:
    """What has to be writable to move a file or folder somewhere else."""
    return [path.parent, *([path] if path.is_dir() and not path.is_symlink() else [])]


def lock_of_move(path: Path) -> Optional[Lock]:
    """The same for moving a file or folder away, for which it is its folder that counts."""
    locks = [lock for lock in map(lock_of, _touched(path)) if lock]
    return next((lock for lock in locks if not lock.own), locks[0] if locks else None)


@contextlib.contextmanager
def writable(path: Path) -> Iterator[None]:
    """Let the owner write to a file or folder for a moment."""
    mode = stat.S_IMODE(os.stat(path).st_mode)
    os.chmod(path, mode | stat.S_IWUSR)
    try:
        yield
    finally:
        os.chmod(path, mode)


def move(source: Path, target: Path) -> None:
    """Move a file or folder of the user, also out of a folder that is read-only and into one."""
    with contextlib.ExitStack() as after:
        for folder in (source.parent, target.parent):
            if not os.access(folder, os.W_OK):
                after.enter_context(writable(folder))
        if source.is_dir() and not source.is_symlink() and not os.access(source, os.W_OK):
            mode = stat.S_IMODE(os.stat(source).st_mode)
            os.chmod(source, mode | stat.S_IWUSR)
            after.callback(lambda: os.chmod(target if os.path.lexists(target) else source, mode))
        try:
            os.rename(source, target)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            shutil.move(source, target)  # to another disk


def way(first: str = WINDOW) -> Optional[str]:
    """Where the system can ask for the password: in a window, in the terminal, or nowhere."""
    ways = []
    if sys.platform.startswith("linux") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("pkexec"):
        ways.append(WINDOW)
    if shutil.which("sudo"):
        with contextlib.suppress(OSError):
            os.close(os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY))
            ways.append(TERMINAL)
    return first if first in ways else next(iter(ways), None)


def _python() -> str:
    """The Python of the system, which only root can change, or else the one that is running."""
    with contextlib.suppress(OSError):
        got = os.stat("/usr/bin/python3")
        if sys.platform.startswith("linux") and got.st_uid == 0 and not got.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return "/usr/bin/python3"
    return os.path.realpath(sys.executable)


def command(folder: Path) -> list[str]:
    """What runs as root. The code goes along as text, so that nobody can change it between the password and the start.

    The window for the password shows the first 38 and the last 37 bytes of all this, so both ends say what it is for.
    """
    said = f"to change files in {folder}"
    if len(os.fsencode(said)) > SHOWN:
        said = f"to change files in {folder.name}"
    said = " ".join(said.split()).encode("utf-8", "replace")[:SHOWN].decode("utf-8", "ignore")
    return [_python(), "-ISBc", f"# LLM scanner: for the files of others\n{PROGRAM.read_text(encoding='utf-8')}", str(folder), said.rjust(SHOWN)]


class Root:
    """The program that runs as root for one folder. It ends with the scanner, or when there was nothing to do for a while."""

    def __init__(self, folder: Path, where: str):
        prompt = f"Password of %p, to change files in {folder}: ".replace("%", "%%").replace("%%p", "%p", 1)
        ask = {WINDOW: ["pkexec", "--disable-internal-agent"], TERMINAL: ["sudo", "-p", prompt, "--"]}[where]
        self.folder, self.where, self.using = folder, where, threading.Lock()
        self.process = subprocess.Popen([shutil.which(ask[0]) or ask[0], *ask[1:], *command(folder)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd="/",
                                        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", **{key: os.environ[key] for key in ("LANG", "TERM") if key in os.environ}})

    @classmethod
    def ask(cls, folder: Path, cancelled: Optional[Callable[[], bool]] = None, first: str = WINDOW) -> "Root":
        """Have the system ask for the password, and wait until the user has entered it or has closed the window."""
        where = way(first)
        if where is None:
            raise NotAllowed(NO_WAY)
        root = cls(folder, where)
        try:
            while not select.select([root.process.stdout], [], [], 0.1)[0]:
                if cancelled and cancelled():
                    raise NotAllowed("nobody waited for the password")
            if root.process.stdout.readline():
                return root
            code, said = root.process.wait(), root.process.stderr.read().decode(errors="replace").strip()
        except BaseException:
            root.close()
            raise
        root.close()
        if where == WINDOW and "No authentication agent" in said:  # for example over ssh -X
            if first == WINDOW and way(TERMINAL) == TERMINAL:
                return cls.ask(folder, cancelled, TERMINAL)
            raise NotAllowed(NO_WAY)
        raise NotAllowed({126: "the window for the password was closed", 127: "the system did not accept the password"}.get(code) if where == WINDOW and code in (126, 127)
                         else f"the system did not allow it{': ' + said.splitlines()[-1] if said else ''}")

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    def overwrite(self, rel: str, before: bytes, after: bytes) -> None:
        self._do({"path": rel, "before": hashlib.sha256(before).hexdigest(), "size": len(after)}, after)

    def move(self, rel: str, to: str) -> None:
        self._do({"path": rel, "to": to})

    def make_backups(self) -> None:
        self._do({"backups": os.getuid()})

    def _do(self, job: dict[str, Any], data: bytes = b"") -> None:
        with self.using:
            try:
                self.process.stdin.write(json.dumps(job).encode() + b"\n" + data)
                self.process.stdin.flush()
                answer = self.process.stdout.readline()
            except (OSError, ValueError):  # it has ended, or was closed here
                answer = b""
        problem = json.loads(answer).get("error") if answer else "the permission has ended"
        if problem:
            raise NotAllowed(problem)

    def close(self) -> None:
        for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
            with contextlib.suppress(OSError):
                pipe.close()  # at the end of its input, the program ends
        with contextlib.suppress(OSError):  # it is not ours any more when it runs as root
            self.process.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(1)
