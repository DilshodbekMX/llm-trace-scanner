"""A small program that runs as root, after the system has asked the user for the password.

unlock.py starts it for one folder and tells it on its input what to do. There are only three things that it can do: overwrite
a file that still has the expected content, move a file or folder, and make the folder for the backups. It follows no links,
so that nothing outside of that folder can be reached. It runs with the Python of the system, which may be an older one.
"""

import hashlib
import json
import os
import select
import signal
import stat
import sys

WAIT = 300  # seconds without anything to do, after which it ends
BACKUPS = ".llmscan-backup"


def put(file, before, after):
    """Overwrite an open file in place, so that its owner, permissions and links stay. When that fails, it gets back what it had."""
    try:
        _write(file, after)
    except BaseException:
        try:
            _write(file, before)
        except OSError:
            pass
        raise


def _write(file, data):
    os.lseek(file, 0, os.SEEK_SET)
    left = memoryview(data)
    while left:
        left = left[os.write(file, left):]
    os.ftruncate(file, len(data))


def _read(file):
    parts = []
    while not parts or parts[-1]:
        parts.append(os.read(file, 1 << 20))
    return b"".join(parts)


def _folder_of(root, path):
    """Open the folder that something is in, one folder after the other, so that no link can lead out of the project."""
    parts = path.rstrip("/").split("/")
    if not all(parts) or "." in parts or ".." in parts:
        raise ValueError("not a path inside the project")
    folder = os.dup(root)
    for part in parts[:-1]:
        try:
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
        finally:
            os.close(folder)
        folder = below
    return folder, parts[-1]


def overwrite(root, path, expected, after):
    """Change a file, if the SHA-256 of what is in it is the expected one."""
    folder, name = _folder_of(root, path)
    try:
        file = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    finally:
        os.close(folder)
    try:
        if not stat.S_ISREG(os.fstat(file).st_mode):
            raise ValueError("no longer a file")
        before = _read(file)
        if hashlib.sha256(before).hexdigest() != expected:
            raise ValueError("changed in the meantime")
        put(file, before, after)
    finally:
        os.close(file)


def move(root, path, to):
    source, name = _folder_of(root, path)
    try:
        target, new = _folder_of(root, to)
        try:
            if new in os.listdir(target):
                raise ValueError("there is something in its new place already")
            os.rename(name, new, src_dir_fd=source, dst_dir_fd=target)
        finally:
            os.close(target)
    finally:
        os.close(source)


def make_backups(root, user):
    """The backups belong to the user, also in the folder of somebody else."""
    os.mkdir(BACKUPS, 0o755, dir_fd=root)
    os.chown(BACKUPS, user, -1, dir_fd=root, follow_symlinks=False)


def main():
    def say(answer):
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()

    # Ctrl+C in the terminal, or closing it, is for the scanner. It finishes the file that it is at, and this program ends after it.
    for number in (signal.SIGINT, signal.SIGHUP):
        signal.signal(number, signal.SIG_IGN)
    root, jobs = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW), sys.stdin.buffer
    say({"ready": True})
    while select.select([jobs], [], [], WAIT)[0]:
        line = jobs.readline()
        if not line:
            break  # the scanner has ended
        job = json.loads(line.decode("utf-8"))
        try:
            if "backups" in job:
                make_backups(root, job["backups"])
            elif "to" in job:
                move(root, job["path"], job["to"])
            else:
                overwrite(root, job["path"], job["before"], jobs.read(job["size"]))
            say({})
        except (OSError, ValueError) as e:
            say({"error": getattr(e, "strerror", None) or str(e)})


if __name__ == "__main__":
    main()
