"""The project settings file (.llmscanrc.json) and the list of accepted findings (.llmscanignore)."""

from __future__ import annotations

import fnmatch
import json
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Optional

from llmscan.rules import CONFIDENCE, MEDIUM, REPORT, RULE_IDS, SEVERITY, STRIP, TOOL_LABELS, Phrase, TextRule, phrase

CONFIG_NAME = ".llmscanrc.json"
BASELINE_NAME = ".llmscanignore"
MAX_FILE_SIZE = 2 * 1024 * 1024
MAX_PHRASE = 400  # characters
BASELINE_HEADER = "# Findings accepted for this project, one path:rule per line. Globs work in both parts.\n"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    exclude: tuple[str, ...] = ()
    llms: Optional[frozenset[str]] = None
    respect_gitignore: bool = False
    max_file_size: int = MAX_FILE_SIZE
    custom_rules: tuple[TextRule, ...] = ()
    severity: dict[str, str] = field(default_factory=dict)


def _expect(value: Any, kind: type, name: str, wanted: str) -> Any:
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ConfigError(f"{name} must be {wanted}")
    return value


def _strings(value: Any, name: str) -> list[str]:
    _expect(value, list, name, "a list of strings")
    return [_expect(item, str, name, "a list of strings") for item in value]


def _choice(value: Any, allowed: Iterable[str], name: str) -> str:
    if value not in allowed:
        raise ConfigError(f"{name} must be one of: {', '.join(allowed)}")
    return value


def check_tools(names: Iterable[str]) -> frozenset[str]:
    names = frozenset(names)
    unknown = sorted(names - TOOL_LABELS.keys())
    if unknown:
        raise ConfigError(f"unknown tool: {', '.join(unknown)} (see: llm-scan list-llms)")
    return names


def _custom_rule(raw: Any, name: str) -> TextRule:
    _expect(raw, dict, name, "an object")
    unknown = sorted(raw.keys() - {"llm", "id", "regex", "description", "severity", "confidence", "action"})
    if unknown:
        raise ConfigError(f"{name} has an unknown key: {', '.join(unknown)}")
    for key in ("id", "regex"):
        if not raw.get(key):
            raise ConfigError(f"{name} needs {key!r}")
    for key in raw:
        _expect(raw[key], str, f"{name}.{key}", "a string")
    if not re.fullmatch(r"[\w.-]+", raw["id"]):
        raise ConfigError(f"{name}.id may only contain letters, digits, '.', '_' and '-'")
    try:
        regex = re.compile(raw["regex"], re.M)
    except re.error as e:
        raise ConfigError(f"{name}.regex is not a valid regular expression: {e}") from None
    if regex.match(""):
        raise ConfigError(f"{name}.regex also matches empty text")
    return TextRule(
        raw["id"], raw.get("llm") or "custom", raw.get("description") or "Custom pattern", regex,
        confidence=_choice(raw.get("confidence", MEDIUM), CONFIDENCE, f"{name}.confidence"),
        action=_choice(raw.get("action", REPORT), (REPORT, STRIP), f"{name}.action"),
    )


def phrases(value: Any) -> list[Phrase]:
    """The phrases of the user. Each gets a name from its words, for .llmscanignore and the severities."""
    found: dict[str, Phrase] = {}
    for i, raw in enumerate(_expect(value, list, "custom_phrases", "a list")):
        name = f"custom_phrases[{i}]"
        unknown = sorted(_expect(raw, dict, name, "an object").keys() - {"find", "replace", "match_case"})
        if unknown:
            raise ConfigError(f"{name} has an unknown key: {', '.join(unknown)}")
        words, by = (_expect(raw.get(key, ""), str, f"{name}.{key}", "a string").strip() for key in ("find", "replace"))
        exact = _expect(raw.get("match_case", False), bool, f"{name}.match_case", "true or false")
        if not words:
            raise ConfigError("a phrase needs the words to look for")
        if re.fullmatch(r"\w", words):
            raise ConfigError(f"\u201c{words}\u201d is only one letter, and that is in every file")
        if len(words) > MAX_PHRASE or len(by) > MAX_PHRASE:
            raise ConfigError(f"a phrase can have at most {MAX_PHRASE} characters")
        if not by.isprintable():
            raise ConfigError("the words to put in must be on one line")
        rule = phrase(words, by, exact, "-".join(["phrase", *re.findall(r"\w+", words.lower())])[:60])
        for other in found.values():
            if other.words == rule.words or other.words.lower() == rule.words.lower() and not (exact and other.exact):
                raise ConfigError(f"\u201c{rule.words}\u201d is in the list of phrases twice")
        while rule.id in found:
            rule = replace(rule, id=rule.id + "-")
        found[rule.id] = rule
    return list(found.values())


def parse(data: Any) -> Config:
    _expect(data, dict, "the file", "a JSON object")
    known = {"exclude", "llms", "respect_gitignore", "max_file_size", "custom_phrases", "custom_patterns", "severity_overrides"}
    unknown = sorted(data.keys() - known)
    if unknown:
        raise ConfigError(f"unknown key: {', '.join(unknown)}")

    patterns = _expect(data.get("custom_patterns", []), list, "custom_patterns", "a list")
    rules = (*phrases(data.get("custom_phrases", [])), *(_custom_rule(raw, f"custom_patterns[{i}]") for i, raw in enumerate(patterns)))
    ids = RULE_IDS | {r.id for r in rules}

    severity = {}
    overrides = _expect(data.get("severity_overrides", {}), dict, "severity_overrides", "an object")
    for rule_id, level in overrides.items():
        if not any(fnmatch.fnmatchcase(i, rule_id) for i in ids):
            raise ConfigError(f"severity_overrides: no rule is called {rule_id!r}")
        severity[rule_id] = _choice(level, SEVERITY, f"severity_overrides[{rule_id!r}]")
    for i, raw in enumerate(patterns):
        if "severity" in raw:
            severity.setdefault(raw["id"], _choice(raw["severity"], SEVERITY, f"custom_patterns[{i}].severity"))

    llms = data.get("llms")
    size = _expect(data.get("max_file_size", MAX_FILE_SIZE), int, "max_file_size", "a number of bytes")
    if size <= 0:
        raise ConfigError("max_file_size must be greater than 0")
    return Config(
        exclude=tuple(_strings(data.get("exclude", []), "exclude")),
        llms=check_tools(_strings(llms, "llms")) if llms else None,
        respect_gitignore=_expect(data.get("respect_gitignore", False), bool, "respect_gitignore", "true or false"),
        max_file_size=size,
        custom_rules=rules,
        severity=severity,
    )


def written(rules: Iterable[TextRule]) -> dict:
    """The user's phrases and patterns in the words of the settings file, which parse turns into the same rules again."""
    words, patterns = [], []
    for rule in rules:
        if isinstance(rule, Phrase):
            words.append({"find": rule.words, "replace": rule.by, "match_case": rule.exact})
        else:
            patterns.append({"id": rule.id, "llm": rule.tool, "regex": rule.regex.pattern, "description": rule.description,
                             "confidence": rule.confidence, "action": rule.action})
    return {"custom_phrases": words, "custom_patterns": patterns}


def read_raw(root: Path) -> Optional[dict]:
    """The settings file as written, or None when the project has none."""
    path = root / CONFIG_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as e:
        raise ConfigError(f"{CONFIG_NAME} is not valid JSON: {e.msg} (line {e.lineno})") from None
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read {CONFIG_NAME}: {e}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{CONFIG_NAME}: the file must be a JSON object")
    return data


def load(root: Path) -> Config:
    data = read_raw(root)
    if data is None:
        return Config()
    try:
        return parse(data)
    except ConfigError as e:
        raise ConfigError(f"{CONFIG_NAME}: {e}") from None


def to_json(data: Any) -> str:
    """JSON that people can read. Names of files that are not valid text are only possible with escapes."""
    text = json.dumps(data, indent=2, ensure_ascii=False)
    return (json.dumps(data, indent=2) if re.search("[\ud800-\udfff]", text) else text) + "\n"


def write_atomic(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save(root: Path, changes: dict) -> Path:
    """Update the given keys and keep everything else that is already in the file."""
    data = {**(read_raw(root) or {}), **changes}
    parse(data)
    path = root / CONFIG_NAME
    write_atomic(path, to_json(data))
    return path


class Baseline:
    def __init__(self, lines: Iterable[str] = ()):
        self.exact: set[tuple[str, str]] = set()
        self.globs: list[tuple[re.Pattern[str], re.Pattern[str]]] = []
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            path, _, rule = line.rpartition(":")
            if not path:
                path, rule = line, "*"
            self.exact.add((path, rule))
            if re.search(r"[*?\[]", line) or rule == "*":
                self.globs.append((re.compile(fnmatch.translate(path)), re.compile(fnmatch.translate(rule))))

    @classmethod
    def load(cls, root: Path) -> "Baseline":
        return cls((_read_baseline(root) or "").splitlines())

    def covers(self, path: str, rule: str) -> bool:
        return (path, rule) in self.exact or any(p.match(path) and r.match(rule) for p, r in self.globs)


def _read_baseline(root: Path) -> Optional[str]:
    try:
        return (root / BASELINE_NAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read {BASELINE_NAME}: {e}") from None


def baseline_lines(root: Path) -> list[str]:
    lines = [line.strip() for line in (_read_baseline(root) or "").splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


# What the name of a file can have, but not a line of the baseline: line breaks, bytes that are no text, and a first character that means something else.
_NOT_IN_A_LINE = re.compile("^[\\s#]|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029\ud800-\udfff]")


def extend_baseline(root: Path, findings: Iterable[tuple[str, str]]) -> list[str]:
    """Add findings to the baseline without touching the lines already there. Returns the new lines."""
    current = _read_baseline(root)
    if current is None:
        current = BASELINE_HEADER
    known = Baseline(current.splitlines())
    new = sorted({f"{_NOT_IN_A_LINE.sub('?', p)}:{rule}" for p, rule in findings if not known.covers(p, rule)})
    if current and not current.endswith("\n"):
        current += "\n"
    write_atomic(root / BASELINE_NAME, current + "".join(line + "\n" for line in new))
    return new


def shrink_baseline(root: Path, lines: Iterable[str]) -> int:
    """Take lines out of the baseline again. A file with nothing left in it is deleted."""
    path = root / BASELINE_NAME
    gone = set(lines)
    current = (_read_baseline(root) or "").splitlines(keepends=True)
    kept = [line for line in current if line.strip() not in gone]
    if len(kept) < len(current):
        if "".join(kept).strip() in ("", BASELINE_HEADER.strip()):
            path.unlink()
        else:
            write_atomic(path, "".join(kept))
    return len(current) - len(kept)
