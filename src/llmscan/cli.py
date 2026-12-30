"""The llm-scan command."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import signal
import sys
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from llmscan import __version__, cleaner, config, engine, git, report, unlock
from llmscan.cleaner import LOCKED, NEEDED, PINNED
from llmscan.rules import CONFIDENCE, FILENAME_RULES, PATH_RULES, SEVERITY, TEXT_RULES, TOOLS

OK, FOUND, ERROR, STOPPED = 0, 1, 2, 130

STEPS = {"lists": "Looking for recorded checksums", "check": "Working out the changes", "copy": "Saving the originals",
         "change": "Cleaning", "move": "Moving files", "back": "Putting files back"}


class _Progress:
    """One line on the terminal that shows how far it is. Silent when the output goes to a file."""

    WIDTH = 20

    def __init__(self) -> None:
        self.active = sys.stderr.isatty()
        try:
            self.full, self.empty = "\u2588\u2591".encode(sys.stderr.encoding or "ascii") and "\u2588\u2591"
        except (UnicodeEncodeError, LookupError):
            self.full, self.empty = "#."

    def __call__(self, p: dict) -> None:
        if not self.active:
            return
        parts = [STEPS[p["step"]]] if "step" in p else []
        if p["share"] is not None:
            done = int(p["share"] * self.WIDTH)
            parts += [self.full * done + self.empty * (self.WIDTH - done), f"{int(p['share'] * 100):3}%", f"{p['files_done']:,} of {p['files_listed']:,} files"]
        elif "step" not in p:
            parts.append(f"Listing {p['files_listed']:,} files")
        if "findings" in p:
            parts.append(report.plural(p["findings"], "trace"))
        line = "  ".join([*parts, report.printable(p["path"])])
        print("\r\033[K" + line[:shutil.get_terminal_size().columns - 1], end="", file=sys.stderr, flush=True)

    def done(self) -> None:
        if self.active:
            print("\r\033[K", end="", file=sys.stderr, flush=True)


@contextlib.contextmanager
def _watched(changes: bool = True) -> Iterator[dict[str, Any]]:
    """Show how far the work is. While files are changed, Ctrl+C ends it after the file that it is at."""
    progress, asked = _Progress(), []
    before = signal.signal(signal.SIGINT, lambda *_: asked.append(True)) if changes else None
    try:
        yield {"on_progress": progress, "cancelled": lambda: bool(asked)}
    finally:
        if changes:
            signal.signal(signal.SIGINT, before)
        progress.done()


def _permission(root: Path) -> unlock.Root:
    """Have the system ask for the password in this terminal, or in a window of its own if there is none."""
    print("Some of these files belong to somebody else, so the system asks for your password. This program does not get to see it.", flush=True)
    return unlock.Root.ask(root, first=unlock.TERMINAL)


def _target(path: str) -> tuple[Path, Optional[list[str]]]:
    """The folder to work in and, when the path is a file, the one file to look at."""
    target = Path(path).expanduser().resolve()
    if target.is_file():
        return target.parent, [target.name]
    if not target.is_dir():
        raise config.ConfigError(f"no such file or folder: {path}")
    return target, None


def _scan(args: argparse.Namespace, *, changed: bool = False,
          use_baseline: bool = True) -> tuple[engine.ScanResult, engine.Options]:
    root, files = _target(args.path)
    options = engine.options_for(
        root, tools=[t.strip() for value in args.llm for t in value.split(",") if t.strip()], exclude=args.exclude,
        gitignore=args.gitignore, use_config=not args.no_config, min_confidence=args.confidence,
        use_baseline=use_baseline and not args.no_baseline, phrases=[dict(zip(("find", "replace"), p.split("=>", 1))) for p in args.phrase])
    read = None
    if changed:
        only = files
        files = git.changed_files(root, staged=args.staged, base=args.base)
        if only:
            files = [f for f in files if f in only]
        if args.staged:
            def read(rel: str) -> bytes:
                return git.read_staged(root, rel)
    progress = _Progress()
    try:
        return engine.scan(root, options, files=files, read=read, on_progress=progress), options
    finally:
        progress.done()


def _exit_code(result: engine.ScanResult, fail_on: str) -> int:
    worst = report.worst(result)
    if fail_on == "never" or worst is None:
        return OK
    return FOUND if SEVERITY.index(worst) >= SEVERITY.index(fail_on) else OK


def _use_color(stream) -> bool:
    return stream.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"


def _show(args: argparse.Namespace, result: engine.ScanResult) -> int:
    if args.output:
        Path(args.output).expanduser().write_text(report.render(result, args.format), encoding="utf-8",
                                                  errors="backslashreplace")
        print(f"Wrote {report.plural(len(result.findings), 'trace')} to {args.output}")
    else:
        print(report.render(result, args.format, _use_color(sys.stdout)))
        if args.format == "text" and args.command == "scan" and cleaner.cleanable(result):
            print("To see what cleaning would change: llm-scan clean --dry-run " + shlex.quote(args.path))
    return _exit_code(result, args.fail_on)


def cmd_scan(args: argparse.Namespace) -> int:
    return _show(args, _scan(args)[0])


def cmd_diff(args: argparse.Namespace) -> int:
    return _show(args, _scan(args, changed=True)[0])


def _lock(change: "cleaner.Edit | cleaner.Move") -> list[str]:
    return [str(change.lock)] if change.lock else []


def _print_plan(plan: cleaner.Plan, diffs: bool) -> None:
    color = _use_color(sys.stdout)

    def paint(line: str) -> str:
        code = {"-": "31", "+": "32", "@": "36"}.get(line[:1])
        line = report.printable(line)
        return f"\033[{code}m{line}\033[0m" if color and code else line

    if plan.moves:
        print(f"Moved to the backup ({len(plan.moves):,})")
        for move in plan.moves:
            print("  " + "  ".join([report.printable(move.path), *([report.plural(move.files, "file")] if move.path.endswith("/") else []), *_lock(move)]))
        print()
    if plan.edits:
        print(f"Edited, originals go to the backup ({len(plan.edits):,})")
        for edit in plan.edits:
            names = [f"{report.plural(edit.names, 'name')} in code or links {'stays' if edit.names == 1 else 'stay'}"] if edit.names else []
            print("  " + "  ".join([report.printable(edit.path), report.plural(edit.count, "trace"), *names, *_lock(edit)]))
            if diffs:
                for line in edit.diff():
                    print("    " + paint(line))
        print()
    if plan.kept:
        print(f"Left alone ({len(plan.kept):,})")
        for path, reason in plan.kept:
            print(f"  {report.printable(path)}  {reason}")
        print()


def _confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        print()
        return False


def cmd_clean(args: argparse.Namespace) -> int:
    root, _ = _target(args.path)
    cleaner.check_root(root)
    result, options = _scan(args)
    with _watched(changes=False) as watch:
        plan = cleaner.plan(root, cleaner.cleanable(result, args.sentences, args.reported), options, checksums={} if args.pinned else None, **watch)
    plan = plan.insist({*([PINNED] if args.pinned else []), *([LOCKED] if args.unlock else []), *([NEEDED] if args.needed else [])})
    _print_plan(plan, diffs=args.dry_run)
    pinned, locked, needed = map(plan.count_held, (PINNED, LOCKED, NEEDED))
    if pinned:
        print(f"{report.plural(pinned, 'file')} left alone because changing them breaks a checksum that is written down. "
              "Add --pinned to clean them anyway.\n")
    if locked:
        password = " The system will ask for your password." if plan.insist({PINNED, LOCKED}).needs_password else ""
        print(f"{report.plural(locked, 'item')} left alone because you can only read them. Add --unlock to clean them anyway.{password}\n")
    if needed:
        print(f"{report.plural(needed, 'file')} left alone because a program, a paper or a patch may need the words. "
              "Add --needed to change them anyway, and --dry-run to look at the changes first.\n")
    if plan and not plan.all_lists:
        print("The project is too large to look for recorded checksums in all of it, so these changes may break one.\n")
    inside = 0 if args.sentences else len(cleaner.cleanable(result, True)) - len(cleaner.cleanable(result))
    if inside:
        print(f"{report.plural(inside, 'credit')} inside longer sentences left alone. Add --sentences to cut the tool out of them.\n")
    only = 0 if args.reported else len(cleaner.cleanable(result, reported=True)) - len(cleaner.cleanable(result))
    if only:
        print(f"{report.plural(only, 'result')} left alone because your program or your text may need the words. Add --reported to take them out as well.\n")
    if not plan:
        print("Nothing to clean.")
        return OK
    if args.dry_run:
        print("Nothing was changed. Run the same command without --dry-run to clean.")
        return OK
    if not args.yes:
        if not sys.stdin.isatty():
            raise config.ConfigError("add --yes to clean without being asked")
        if not _confirm("Clean?"):
            print("Nothing was changed.")
            return OK
    helper = None
    if plan.needs_password:
        try:
            helper = _permission(root)
        except unlock.NotAllowed as e:
            raise cleaner.CleanError(f"nothing was changed, because {e}") from None
    try:
        with _watched() as watch:
            outcome = cleaner.apply(plan, helper=helper, **watch)
    except cleaner.Stopped:
        print("Stopped. Nothing was changed.")
        return STOPPED
    finally:
        if helper:
            helper.close()
    failed = outcome.kept[len(plan.kept):]
    print(f"{'Stopped. Until then, it moved' if outcome.stopped else 'Moved'} {report.plural(len(outcome.moved), 'item')} "
          f"and edited {report.plural(len(outcome.edited), 'file')}.")
    for path, reason in failed:
        print(f"  {report.printable(path)} was left alone: {reason}")
    if outcome.backup:
        print(f"To undo this: llm-scan restore {shlex.quote(args.path)} {outcome.backup}")
    return STOPPED if outcome.stopped else FOUND if failed else OK


def cmd_restore(args: argparse.Namespace) -> int:
    root, _ = _target(args.path)
    found = cleaner.backups(root)
    if not found:
        print("There is no backup here.")
        return OK
    if args.list:
        for backup in found:
            print(f"{backup['id']}  {report.plural(backup['moved'], 'item')} moved, {report.plural(backup['edited'], 'file')} edited")
        return OK
    backup, helper = args.backup or found[0]["id"], None
    if cleaner.restoring_needs_password(root, backup):
        try:
            helper = _permission(root)
        except unlock.NotAllowed as e:
            print(f"These files stay as they are, because {e}.")
    try:
        with _watched() as watch:
            outcome = cleaner.restore(root, backup, helper=helper, **watch)
    finally:
        if helper:
            helper.close()
    print(f"{'Stopped. Until then, it put' if outcome.stopped else 'Put'} back {report.plural(len(outcome.moved), 'item')} "
          f"and {report.plural(len(outcome.edited), 'edited file')} from {backup}.")
    for path, reason in outcome.kept:
        print(f"  {report.printable(path)} was left alone: {reason}")
    if outcome.stopped:
        print("The rest is still in the backup. Run the same command again to go on.")
    return STOPPED if outcome.stopped else FOUND if outcome.kept else OK


def cmd_baseline(args: argparse.Namespace) -> int:
    root, _ = _target(args.path)
    result, _ = _scan(args, use_baseline=False)
    added = config.extend_baseline(root, ((f.path, f.id) for f in result.findings))
    print(f"Added {report.plural(len(added), 'line')} to {root / config.BASELINE_NAME}")
    return OK


def cmd_init(args: argparse.Namespace) -> int:
    root, _ = _target(args.path)
    defaults = {"exclude": [], "respect_gitignore": False, "custom_phrases": [], "custom_patterns": [], "severity_overrides": {}}
    for name, content in ((config.CONFIG_NAME, json.dumps(defaults, indent=2) + "\n"),
                          (config.BASELINE_NAME, config.BASELINE_HEADER)):
        path = root / name
        if path.exists():
            print(f"Kept {path}")
        else:
            path.write_text(content, encoding="utf-8")
            print(f"Created {path}")
    return OK


def cmd_list(args: argparse.Namespace) -> int:
    print(f"{'ID':14} {'NAME':18} {'FILES':>5} {'TEXT':>5}")
    for tool in TOOLS:
        files = sum(r.tool == tool.id for r in (*PATH_RULES, *FILENAME_RULES))
        print(f"{tool.id:14} {tool.label:18} {files:5} {sum(r.tool == tool.id for r in TEXT_RULES):5}")
    return OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llm-scan", description="Find and remove the traces AI coding tools leave in a project.",
        epilog="Exit code of scan and diff: 0 nothing to clean, 1 something to clean (see --fail-on), 2 the command could not run.")
    parser.add_argument("--version", action="version", version=f"llm-scan {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def command(name: str, run: Callable[[argparse.Namespace], int], text: str, scans: bool = True) -> argparse.ArgumentParser:
        p = commands.add_parser(name, help=text, description=text)
        p.set_defaults(run=run)
        if name != "list-llms":
            p.add_argument("path", nargs="?", default=".", help="folder or file (default: the current folder)")
        if scans:
            p.add_argument("--llm", action="append", default=[], metavar="ID", help="only look for this tool; repeat or separate with commas")
            p.add_argument("--exclude", action="append", default=[], metavar="PATTERN", help="skip matching paths, written as in .gitignore")
            p.add_argument("--phrase", action="append", default=[], metavar="WORDS[=>OTHERS]",
                           help="also look for these words, and put others in their place when cleaning, or remove them; can be repeated")
            p.add_argument("--confidence", choices=CONFIDENCE, default="medium",
                           help="how certain a finding has to be; low adds every mention of a tool or model (default: medium)")
            p.add_argument("--gitignore", action="store_true", help="also skip what .gitignore lists")
            p.add_argument("--no-config", action="store_true", help=f"do not read {config.CONFIG_NAME}")
            p.add_argument("--no-baseline", action="store_true", help=f"do not read {config.BASELINE_NAME}")
        return p

    def output(p: argparse.ArgumentParser) -> None:
        p.add_argument("--format", choices=("text", *report.EXPORTS), default="text", help="default: text")
        for kind in ("json", "sarif"):
            p.add_argument(f"--{kind}", dest="format", action="store_const", const=kind, help=f"short for --format {kind}")
        p.add_argument("-o", "--output", metavar="FILE", help="write to a file")
        p.add_argument("--fail-on", choices=(*SEVERITY, "never"), default="warn",
                       help="lowest severity that gives exit code 1 (default: warn)")

    output(command("scan", cmd_scan, "Show the traces in a project without changing anything."))
    diff = command("diff", cmd_diff, "Look only at files changed in git.")
    output(diff)
    which = diff.add_mutually_exclusive_group()
    which.add_argument("--staged", action="store_true", help="what is about to be committed")
    which.add_argument("--base", metavar="REF", help="everything since the branch left REF, for example main")

    clean = command("clean", cmd_clean, "Move AI files to a backup and remove AI text from the rest.")
    clean.add_argument("--dry-run", action="store_true", help="show every change without making it")
    clean.add_argument("--sentences", action="store_true", help="also cut the tool's name out of sentences that say other things too")
    clean.add_argument("--reported", action="store_true", help="also take out the words that are only reported; to put others in their place, use --phrase")
    clean.add_argument("--needed", action="store_true", help="with --reported, also change programs, papers and patches that may need the words")
    clean.add_argument("--pinned", action="store_true", help="also change files whose checksum is recorded in the project")
    clean.add_argument("--unlock", action="store_true", help="also change files that you can only read; if they belong to somebody else, the system asks for your password")
    clean.add_argument("-y", "--yes", action="store_true", help="do not ask first")

    restore = command("restore", cmd_restore, "Undo a clean.", scans=False)
    restore.add_argument("backup", nargs="?", help="which backup (default: the latest)")
    restore.add_argument("--list", action="store_true", help="show the backups")

    command("baseline", cmd_baseline, f"Accept everything found now by adding it to {config.BASELINE_NAME}.")
    command("init", cmd_init, f"Create {config.CONFIG_NAME} and {config.BASELINE_NAME}.", scans=False)
    command("list-llms", cmd_list, "List the tools this scanner knows.", scans=False)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except (config.ConfigError, cleaner.CleanError, git.GitError, OSError) as e:
        if isinstance(e, BrokenPipeError):  # the reader, for example "head", has seen enough
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            return OK
        print(f"llm-scan: {e}", file=sys.stderr)
        return ERROR
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return STOPPED


if __name__ == "__main__":
    sys.exit(main())
