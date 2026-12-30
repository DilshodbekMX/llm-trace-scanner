"""Scan results as text, JSON, CSV, HTML and SARIF."""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import unicodedata
from typing import Callable, Optional
from urllib.parse import quote

from llmscan import __version__
from llmscan.engine import MOST, Finding, ScanResult, tool_name
from llmscan.rules import FILENAME_RULES, MOVE, PATH_RULES, REPORT, STRIP, SUGGEST, TEXT_RULES

ACTION_LABELS = {MOVE: "moved to the backup", STRIP: "text removed", SUGGEST: "name cut out if you ask", REPORT: "reported only"}
_COLUMNS = ("path", "line", "column", "llm", "id", "description", "match", "replacement", "count", "confidence", "severity", "action")
_LEVELS = {"block": "error", "warn": "warning", "info": "note"}
_UNSEEN = {"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"}  # Unicode categories of control characters and the like


def printable(text: str) -> str:
    """Text from a project, without broken characters and without those that a terminal would obey."""
    text = os.fsencode(text).decode("utf-8", "replace")
    return "".join("\ufffd" if c != "\t" and unicodedata.category(c) in _UNSEEN else c for c in text)


def plural(count: int, noun: str) -> str:
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


def location(f: Finding) -> str:
    return f"{printable(f.path)}:{f.line}:{f.column}" if f.line else printable(f.path)


def description(f: Finding) -> str:
    if f.path.endswith("/"):
        return f"{f.description}, {plural(f.count, 'file')}"
    what = f"{f.description}, to be replaced with \u201c{f.replacement}\u201d" if f.replacement else f.description
    what = f"{what}, {f.count:,} times" if f.count > 1 else what
    return f"{what}, left alone because you put in \u201c{f.yours}\u201d" if f.yours else what


def summary(result: ScanResult) -> str:
    parts = [f"Scanned {plural(result.files_scanned, 'file')} in {result.elapsed:.1f} s"]
    skipped = [f"{n:,} {why}" for why, n in sorted(result.skipped.items())]
    if result.skipped_dirs:
        skipped.append("folders named " + ", ".join(sorted(result.skipped_dirs)))
    if skipped:
        parts.append("skipped " + ", ".join(skipped))
    if result.suppressed:
        parts.append(f"{result.suppressed:,} accepted in .llmscanignore")
    return ", ".join(parts) + "."


def text(result: ScanResult, color: bool = False) -> str:
    def style(code: str, value: str) -> str:
        return f"\033[{code}m{value}\033[0m" if color else value

    out = []
    groups = [(title, [f for f in result.findings if f.action in actions]) for title, actions in (
        ("Can be cleaned", (MOVE, STRIP)), ("Inside a sentence, clean --sentences cuts the name out", (SUGGEST,)),
        ("Reported only", (REPORT,)))]
    width = min(max((len(location(f)) for f in result.findings), default=0), 48)
    for title, findings in groups:
        if not findings:
            continue
        out.append(style("1", f"{title} ({len(findings):,})"))
        for f in findings:
            out.append(f"  {style('36', location(f).ljust(width))}  {description(f)}  {style('2', f.id)}")
            if f.match and f.category == "content":
                out.append(f"  {' ' * width}  {style('2', printable(f.match)[:100])}")
        out.append("")
    if result.stopped:
        out.append("Stopped early, so this list is not complete.")
    if not result.findings:
        out.append("No AI traces found.")
    for what in result.too_many:
        out.append(f"{what} is in more than {MOST:,} places, and the others are not in this list.")
    if result.below:
        out.append(f"{plural(result.below, 'less certain finding')} left out, mostly names of tools and models. "
                   "Add --confidence low to see them.")
    out.append(summary(result))
    return "\n".join(out)


def as_json(result: ScanResult) -> str:
    return json.dumps(result.to_dict(), indent=2, ensure_ascii=False)


def as_csv(result: ScanResult) -> str:
    def cell(value: object) -> object:
        # A spreadsheet would run a cell that starts like this as a formula.
        return "'" + value if isinstance(value, str) and value[:1] in tuple("=+-@\t\r") else value

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(_COLUMNS)
    for f in result.findings:
        row = f.to_dict()
        writer.writerow([cell("" if row[c] is None else row[c]) for c in _COLUMNS])
    return out.getvalue()


def as_html(result: ScanResult) -> str:
    esc = html.escape
    rows = "".join(
        f"<tr><td><code>{esc(location(f))}</code></td><td>{esc(tool_name(f.llm))}</td><td>{esc(description(f))}"
        f"{f'<br><code>{esc(f.match)}</code>' if f.match else ''}</td><td>{f.confidence}</td>"
        f"<td>{'text replaced' if f.replacement else ACTION_LABELS[f.action]}</td></tr>\n" for f in result.findings)
    tools = "".join(f"<tr><td>{esc(tool_name(t))}</td><td>{n:,}</td></tr>\n" for t, n in result.summary.items())
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>AI traces in {esc(printable(result.root))}</title>
<style>
:root {{ color-scheme: light dark; --line: #8884; }}
body {{ font: 15px/1.5 system-ui, sans-serif; max-width: 72rem; margin: 2rem auto; padding: 0 1rem; }}
h1 {{ font-size: 1.4rem; overflow-wrap: anywhere; }}
h2 {{ font-size: 1.1rem; margin-top: 2rem; }}
table {{ border-collapse: collapse; }}
th, td {{ text-align: left; vertical-align: top; padding: .4rem 1rem .4rem 0; border-bottom: 1px solid var(--line); }}
code {{ font: .9em ui-monospace, monospace; overflow-wrap: anywhere; }}
</style>
<h1>AI traces in {esc(printable(result.root))}</h1>
<p>{plural(len(result.findings), 'trace')}. {esc(summary(result))}</p>
<h2>By tool</h2>
<table><tr><th>Tool</th><th>Traces</th></tr>
{tools}</table>
<h2>All traces</h2>
<table><tr><th>Where</th><th>Tool</th><th>What</th><th>Confidence</th><th>Cleaning</th></tr>
{rows}</table>
</html>
"""


def as_sarif(result: ScanResult) -> str:
    known = {r.id: r.description for r in (*TEXT_RULES, *PATH_RULES, *FILENAME_RULES)}
    rule_ids = sorted({f.id for f in result.findings})
    index = {rule_id: i for i, rule_id in enumerate(rule_ids)}
    descriptions = {f.id: known.get(f.id, f.description) for f in result.findings}
    seen: dict[str, int] = {}
    results = []
    for f in result.findings:
        path = (f.first_file or f.path).rstrip("/")
        place: dict = {"artifactLocation": {"uri": quote(os.fsencode(path))}}
        if f.line:
            place["region"] = {"startLine": f.line, "startColumn": f.column}
        key = f"{f.id}\0{f.path}\0{f.match}"
        seen[key] = seen.get(key, 0) + 1  # the same text can occur twice in a file
        fingerprint = hashlib.sha256(f"{key}\0{seen[key]}".encode("utf-8", "surrogateescape")).hexdigest()[:32]
        results.append({
            "ruleId": f.id, "ruleIndex": index[f.id], "level": _LEVELS[f.severity],
            "message": {"text": f"{description(f)}: {f.match}" if f.match else f"{description(f)}: {printable(f.path)}"},
            "locations": [{"physicalLocation": place}],
            "partialFingerprints": {"llmTrace/v1": fingerprint},
            "properties": {"tool": f.llm, "confidence": f.confidence, "action": f.action},
        })
    return json.dumps({
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {
                "name": "llm-trace-scanner", "version": __version__,
                "rules": [{"id": i, "shortDescription": {"text": descriptions[i]}} for i in rule_ids],
            }},
            "columnKind": "unicodeCodePoints",
            "results": results,
        }],
    }, indent=2, ensure_ascii=False)


# name -> (file extension, media type, function)
EXPORTS: dict[str, tuple[str, str, Callable[[ScanResult], str]]] = {
    "json": ("json", "application/json", as_json),
    "csv": ("csv", "text/csv", as_csv),
    "html": ("html", "text/html", as_html),
    "sarif": ("sarif", "application/sarif+json", as_sarif),
}


def render(result: ScanResult, kind: str, color: bool = False) -> str:
    return text(result, color) if kind == "text" else EXPORTS[kind][2](result)


def worst(result: ScanResult) -> Optional[str]:
    levels = {f.severity for f in result.findings}
    return next((level for level in ("block", "warn", "info") if level in levels), None)
