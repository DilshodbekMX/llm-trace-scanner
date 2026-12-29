"""Turn rules into exact text spans, and remove those spans without damaging what surrounds them."""

from __future__ import annotations

import codecs
import re
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache, wraps
from typing import Any, Callable, Iterable, Optional

from llmscan import credits
from llmscan.credits import EMOJI
from llmscan.rules import ASSISTANTS, LOW, MEDIUM, REPORT, STRIP, SUGGEST, TextRule, is_unmistakable

# LaTeX is not here on purpose: a paper has to say which AI helped to write it, so its text is only reported.
PROSE = frozenset({".md", ".markdown", ".mdx", ".txt", ".rst", ".adoc", ".org"})
_DATA = frozenset({".diff", ".patch", ".log", ".out", ".csv", ".tsv", ".json", ".jsonl"})  # what looks like a comment here is not one
_PYTHON = (".py", ".pyi", ".pyw")
_LATEX = (".tex", ".ltx", ".sty", ".cls", ".bib")
# Files where only a # starts a comment, so that "/*" is a path, and files with the comments of C, where "#define" is code.
# In all other files every marker counts.
_HASH = frozenset(
    ".py .pyi .pyw .sh .bash .zsh .fish .ksh .rb .rake .gemspec .pl .pm .pod .yml .yaml .toml .r .jl .ex .exs .cr .nim .ps1 .psm1 .psd1 "
    ".mk .cmake .awk .tcl .coffee .gd .graphql .gql .bzl .star .desktop .service .po .feature".split())
_SLASHES = frozenset(
    ".c .h .cc .cpp .cxx .hpp .hh .hxx .ino .mm .cs .java .js .jsx .mjs .cjs .ts .tsx .mts .cts .go .rs .swift .kt .kts .scala .dart "
    ".groovy .gradle .proto .css .scss .less".split())
_PATCHES = (".diff", ".patch")  # without one of its lines a patch does not apply any more
_MAX_LINE = 2000  # longer lines of code are data or minified
_NEAR = 400  # of such a line, only this much on both sides of a hint is looked at
_SHOWN = 160  # characters of a line that the user gets to see
_SHOWN_BEFORE = 40  # and at most this many in front of the match, so that it is in view on a narrow screen too

_DECOR = rf"\s*=~#!@|:>_`\"'\-\u2013\u2014\u2022{EMOJI}"
_MARKS = "\"'`*_~"
_BRACKETS = dict(zip("([{<\u201c\u2018\u00ab", ")]}>\u201d\u2019\u00bb"))

# Characters that start a comment here but are operators or quotes in most languages.
_OWN_MARKER = {suffix: marker for marker, suffixes in {
    "%": ".tex .ltx .sty .cls .bib .m .erl .hrl .ps", ";": ".asm .s .ini .lisp .el .clj .cljs .scm .rkt .ahk .nsi",
    "!": ".f .for .f90 .f95 .f03 .f08", "'": ".vb .vbs .bas"}.items() for suffix in suffixes.split()}
# Comments that have an end: how they start and end, and in which files. Nothing stands for all files that can have them.
_SLASH_STAR = r"(?<![^\s{}()\[\];,>=])/\*"
_BLOCKS = tuple((start, end, frozenset(suffixes.split())) for start, end, suffixes in (
    (_SLASH_STAR, r"\*/", ""), ("<!--", "-->", ""), (r"(?<![^\s;])\(\*", r"\*\)", ".ml .mli .fs .fsx .pas .sml .v"),
    (r"--\[=*\[", r"\]=*\]", ".lua"), (r"(?<!\S)\{-", r"-\}", ".hs .lhs .elm .purs .agda .idr"), ("<#", "#>", ".ps1 .psm1 .psd1"),
    (r"\{#", r"#\}", ".html .htm .twig .jinja .jinja2 .j2 .njk .tera"), ("<%#", "%>", ".erb .ejs .rhtml .eex .heex"),
    (r"\{\{!", r"\}\}", ".hbs .handlebars .mustache"), (r"(?<!\S)#=", "=#", ".jl"),
    (r"^=begin\b", r"^=end\b", ".rb"), (r"^=(?:pod|head\d|over|item)\b", r"^=cut\b", ".pl .pm .pod")))
_QUOTES = {'"""', "'''"}
_DOCSTRINGS = tuple((re.compile(rf"(?<!\S){quotes}"), re.compile(quotes)) for quotes in sorted(_QUOTES))
_PHP = frozenset({".php", ".phtml"})
_END_OF_PHP = re.compile(r"\?>")
_LOOSE_MARKER = re.compile(r"\s+(?:#+|//+|--)\s*$")
NESTED = frozenset(  # where a comment can contain another one, and each has its own end
    ".rs .swift .kt .kts .scala .dart .hs .lhs .elm .purs .agda .idr .ml .mli .fs .fsx .sml .jl".split())
_JSX = frozenset({".jsx", ".tsx", ".js", ".ts", ".mdx"})  # where {/* ... */} is a comment

_DECORATION = re.compile(rf"[{_DECOR}]*")
_TAG = re.compile(r"<([a-z][\w-]*)(?:\s[^<>]*)?>", re.I)
_END_TAG = re.compile(r"</[a-z][\w-]*>", re.I)
_OPENING = re.compile(rf"(?:{_TAG.pattern}|[{re.escape(''.join(_BRACKETS))}{_DECOR}])*", re.I)
_UNFINISHED = re.compile(r"(?:,|\b(?:the|an?|of|by|for|from|with|and|or|to|in|on|at|as|that|which|its|our|my))\s*$", re.I)
_WAITS = re.compile(_UNFINISHED.pattern + r"|(?:[:(]|\b(?:is|are|was|were|be|been|being|has|have|had|not|also|then|this|these|\w+ly))\s*$", re.I)
_NO_SPACE_BEFORE = re.compile(r"$|[.,;:!?)\]}]|</|[\"'`*_~\u201d\u2019\u00bb]+(?![\w/*])")
_UNDER_A_HEADER = re.compile(r"[\s|:]*-[\s|:-]*")  # |---|---|
_ITEM = re.compile(r"\s*(?:[-+\u2022]|\d{1,3}[.)])\s")
_FULL_WIDTH = 40  # a shorter line was not broken because it was full
# How the second half of a sentence starts, unlike a comment of its own such as "now fetch the length".
_SECOND_HALF = re.compile(
    r"\(|(?:on|at|in|into|by|of|from|for|under|as|with|without|to|during|after|before|via|using|while|when|where|because|since|"
    r"until|which|that|who|but|and|or|so|then|\w+(?:ing|ed)|written|made|built|run|sessions?|(?:sub-?)?agents?|pass(?:es)?|runs?|"
    r"workflows?|steps?|instances?|chats?|assistant|cli|bilan|va|uchun|keyin)\b")
_SENTENCE_BREAK = re.compile(r"[.!?;]\s+")
_SENTENCE_END = re.compile(r"[.!?](?=[\s\"'`*)_\]}<\u201d\u2019\u00bb]|$)|\s*(?:\*+/\}?|--+>|\"\"\"|'''|\*\)|-?#\}|-\}|#>|=#|--\}\}|\}\}|\]=*\]|[%?]>)|\s*$")

_CHROME = re.compile(
    rf"(?:[\s#*;%>=~|_\-+!@:.,\u2013\u2014\u2022{EMOJI}]|\{{?/\*|\*/\}}?|/{{2,}}(?!/)|<!--|\(\*|\*\)|\"\"\"|'''|<%?#|\{{\{{!|\{{[#-]|\}}\}}|[#-]\}}|"
    r"\[=*\[|\]=*\]|\?>|=(?:begin|end|pod|cut)\b|(?:rem|dnl)\b)*", re.I)
_OPENERS = {"/*", "/**", "/*!", "{/*", "<!--", "(*", "--[[", "{-", "<#", "{#", "{#-", "<%#", "{{!--", "#=", "=begin"}
_CLOSERS = {"*/", "**/", "*/}", "-->", "*)", "]]", "--]]", "-}", "#>", "#}", "-#}", "%>", "--}}", "=#", "=end"}
_LINE_MARKER = re.compile(r"\s*(\*|#+|//+[/!]?|--+|;+|%+|::|(?:rem|dnl)\b)(?=\s|$)", re.I)
_NOTEBOOK_LINE = re.compile(r'\s*"(.*?)(?:\\n)?",?\s*')
_PYTHON_TOKEN = re.compile(r'''#[^\n]*|"""|\'\'\'|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?''')


@dataclass(frozen=True)
class Match:
    rule: TextRule
    start: int
    end: int
    action: str
    confidence: str
    text: str
    highlight: Optional[tuple[int, int]] = None  # the part of the text that cleaning is about, or None for all of it


# A quote without a second one is an apostrophe.
_STRING = re.compile(r"""\\.|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`""")


class _Same:
    """Stands for a text in a cache. Comparing two long texts that are equal takes time, so only the very same one counts."""
    __slots__ = ("text",)

    def __init__(self, text: str):
        self.text = text

    def __hash__(self) -> int:
        return id(self.text)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Same) and self.text is other.text


def _remembered(size: int) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """For what is worked out from the text of a file once and then needed for every match in it."""
    def wrap(run: Callable[..., Any]) -> Callable[..., Any]:
        cached = lru_cache(maxsize=size)(lambda key, *rest: run(key.text, *rest))
        return wraps(run)(lambda text, *rest: cached(_Same(text), *rest))
    return wrap


@lru_cache(maxsize=None)
def _blocks(suffix: str) -> tuple[tuple["re.Pattern[str]", "re.Pattern[str]"], ...]:
    """How comments with an end start and end in such a file."""
    return tuple((re.compile(start, re.M), re.compile(end, re.M)) for start, end, suffixes in _BLOCKS
                 if suffix not in _LATEX and (suffix in suffixes or not suffixes and (suffix not in _HASH or start != _SLASH_STAR)))


@lru_cache(maxsize=None)
def _markers(suffix: str) -> tuple["re.Pattern[str]", "re.Pattern[str]"]:
    """What starts a comment at the beginning of a line and after code."""
    own = [_OWN_MARKER[suffix] + "+"] if suffix in _OWN_MARKER else []
    if suffix in _LATEX:
        return re.compile(rf"\s*{own[0]}"), re.compile(rf"(?<=\s){own[0]}")
    starts = [start for start, _, suffixes in _BLOCKS if suffix in suffixes and not start.startswith("^")]
    first, later = own + ["<!--+"] + starts, [rf"(?<=\s){marker}" for marker in own] + ["<!--+"] + starts
    if suffix not in _HASH:
        first += [r"\{/\*+", r"/\*+!?", r"\*+(?![/*\w])", "//+[/!]?"]
        later += [_SLASH_STAR + "+", r"(?<=[\s;,{})])//+" if suffix in _SLASHES else r"(?<=\s)//+"]
    if suffix not in _SLASHES:
        first += ["#+!?", '"""', "'''"]
        later += [r"(?<=\s)#+"]
    if suffix not in _HASH | _SLASHES:
        first += [r"--+(?=\s|$)", ";+", "%+", "::+", r"\(\*+", r"(?:rem|dnl)(?=\s)"]
        later += [r"(?<=\s)--(?=\s)"]
    if suffix in PROSE or not suffix:  # quotations and lists, which are code in other files: - "a string"
        first += [">+", r"[-+](?=\s)"]
    return re.compile(rf"\s*(?:{'|'.join(first)})", re.I), re.compile("|".join(later))


def comment_at(line: str, column: int, suffix: str = "") -> Optional[tuple[int, int]]:
    """Start and end of the marker opening the comment that contains this column."""
    whole_line, after_code = _markers(suffix)
    found = None
    m = whole_line.match(line)
    if m and m.end() <= column:
        found = len(line) - len(line.lstrip()), m.end()
    markers = [m.span() for m in after_code.finditer(line, found[1] if found else 0, column)]
    strings = _Strings(line) if markers else None
    for marker in markers:
        if not strings.around(marker[0]):
            found = marker
    return found


class _Strings:
    """The quoted parts of a line."""

    def __init__(self, line: str):
        self.spans = [m.span() for m in _STRING.finditer(line)]
        self.starts = [start for start, _ in self.spans]

    def around(self, pos: int) -> bool:
        index = bisect_right(self.starts, pos) - 1
        return index >= 0 and pos < self.spans[index][1]


def _still_open(line: str, pos: int, suffix: str, inside: bool) -> bool:
    """Whether a comment that has an end is open at this position, so that a marker here is only text in it."""
    kinds, strings, at = _blocks(suffix) + (_DOCSTRINGS if suffix in _PYTHON else ()), _Strings(line), 0
    awaited = [end for _, end in kinds] if inside else []
    while True:
        if awaited:
            ends = [m.end() for m in (end.search(line, at, pos) for end in awaited) if m]
            if not ends:
                return True
            at = min(ends)
        starts = [(m.start(), m.end(), end) for start, end in kinds for m in start.finditer(line, at, pos)
                  if m.group() in _QUOTES or not strings.around(m.start())]
        if not starts:
            return False
        _, at, end = min(starts, key=lambda found: found[:2])
        awaited = [end]


@_remembered(64)
def _ends_of(text: str, what: "re.Pattern[str]") -> list[int]:
    return [m.end() for m in what.finditer(text)]


def _last(text: str, what: "re.Pattern[str]", pos: int) -> int:
    """Where the last one before a position ends, or 0. Searching backwards for every match would be slow in a big file."""
    ends = _ends_of(text, what)
    index = bisect_right(ends, pos)
    return ends[index - 1] if index else 0


def _in_block_comment(text: str, pos: int, suffix: str) -> bool:
    return any(_last(text, start, pos) > _last(text, end, pos) for start, end in _blocks(suffix))


def _is_chrome(text: str) -> bool:
    return _CHROME.fullmatch(text) is not None


@_remembered(8)
def _triple_quoted(text: str) -> tuple[list[int], list[int]]:
    """Where the triple-quoted strings in Python code start and where they end."""
    starts, ends = [], []
    m = _PYTHON_TOKEN.search(text)
    while m:
        at = m.end()
        if m.group() in _QUOTES:
            closing = text.find(m.group(), at)
            starts.append(at)
            ends.append(closing if closing >= 0 else len(text))
            at = ends[-1] + 3
        m = _PYTHON_TOKEN.search(text, at)
    return starts, ends


def _in_triple_quotes(text: str, pos: int) -> bool:
    starts, ends = _triple_quoted(text)
    index = bisect_right(starts, pos) - 1
    return index >= 0 and pos <= ends[index]


def decode(data: bytes) -> tuple[str, str]:
    """The text of a file and the encoding that gives the same bytes back."""
    encoding = "utf-8-sig" if data.startswith(codecs.BOM_UTF8) else "utf-8"
    try:
        return data.decode(encoding), encoding
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


@_remembered(8)
def _line_starts(text: str) -> list[int]:
    return [0] + [m.end() for m in re.finditer("\n", text)]


def _line_bounds(text: str, pos: int) -> tuple[int, int]:
    starts = _line_starts(text)
    index = bisect_right(starts, pos)
    start = starts[index - 1]
    end = starts[index] - 1 if index < len(starts) else len(text)
    if end > start and text[end - 1] == "\r":
        end -= 1
    return start, end


def _near(text: str, pos: int, longest: int = _MAX_LINE) -> tuple[int, int, bool]:
    """The bounds of the line, and whether that is all of it. Of a very long line it is only the part around the position."""
    start, end = _line_bounds(text, pos)
    if end - start <= longest:
        return start, end, True
    return max(start, pos - _NEAR), min(end, pos + _NEAR), False


def _around(line: str, start: int, end: int) -> tuple[str, tuple[int, int]]:
    """The line as it is shown to the user, shortened to the part around a match, and where the match is in it."""
    first, last = len(line) - len(line.lstrip()), len(line.rstrip())
    left = first
    if start - left > _SHOWN_BEFORE:
        left = start - _SHOWN_BEFORE
        left = line.find(" ", left, start) + 1 or left
    right = min(left + _SHOWN, last)
    before, after = "\u2026" * (left > first), "\u2026" * (right < last)
    shift = len(before) - left
    return before + line[left:right] + after, (max(start, left) + shift, min(end, right) + shift)


@dataclass
class _Line:
    """The line of a match and what surrounds it."""
    text: str
    offset: int
    mark: Optional[tuple[int, int]]  # the marker of the comment that the match is in
    prose: bool  # a comment, a docstring or a document, so removing a sentence is safe
    notebook: bool
    preceding: str = ""  # the line above in the same comment or paragraph
    following: str = ""  # the line below

    @classmethod
    def at(cls, text: str, pos: int, suffix: str) -> "_Line":
        start, end, whole = _near(text, pos, _MAX_LINE * (10 if suffix in PROSE else 1))  # a paragraph can be one long line
        if not whole:
            return cls(text[start:end], start, None, False, suffix == ".ipynb")
        cell = _NOTEBOOK_LINE.fullmatch(text, start, end) if suffix == ".ipynb" else None
        if cell:
            start, end = cell.span(1)
        line, column = text[start:end], pos - start
        mark = comment_at(line, column, suffix)
        if mark is None and _in_block_comment(text, start, suffix):
            mark = (len(line) - len(line.lstrip()),) * 2
        prose = mark is not None or suffix in PROSE or (suffix in _PYTHON and _in_triple_quotes(text, pos))
        if not prose or cell:
            return cls(line, start, mark, prose, bool(cell))

        def neighbour(first: int, last: int) -> str:
            other = text[first:last]
            its_mark = comment_at(other, len(other), suffix) if mark else None
            if its_mark and not other[:its_mark[0]].strip() and not line[:mark[0]].strip():
                return other[its_mark[1]:].strip()
            if mark and mark[0] < mark[1] and not _block_at(line, mark, suffix):
                return ""  # the comment is only on this line
            return other.strip()

        after = end + 1 + text.startswith("\r", end)
        return cls(line, start, mark, prose, False,
                   neighbour(*_line_bounds(text, start - 1)) if start else "",
                   neighbour(*_line_bounds(text, after)) if after < len(text) else "")

    @cached_property
    def plain(self) -> str:
        """The text for the rules about wording, which know nothing of bold and italics."""
        return credits.plain(self.text) if self.prose else self.text

    def shown(self, start: int, end: int) -> tuple[str, tuple[int, int]]:
        comment = self.mark[0] if self.mark and self.mark[0] <= start else 0
        return _around(self.text[comment:], start - comment, end - comment)

    def goes_on_from_above(self, pos: int, name: bool) -> bool:
        """Whether the sentence that starts at this position in the line really started in the line above."""
        above = self.preceding
        if not above or _is_chrome(above) or above[-1:] in ".!?;":
            return False
        if _WAITS.search(above):
            return self.text[pos:pos + 1].islower() or name
        if _is_chrome(above[-1:]) or any(_ITEM.match(self.text, start) for start in (self.mark or (0,))):
            return False  # each item of a list is a sentence of its own
        # A small letter tells nothing when the line starts with a name such as "gpt-4o".
        return self.text[pos:pos + 1].islower() and not name and len(above) >= _FULL_WIDTH

    @property
    def continues(self) -> bool:
        """Whether the last sentence of the line goes on in the next one."""
        if not self.following or credits.is_trivial(self.following):
            return False
        return _UNFINISHED.search(self.text) is not None or (
            len(self.text) >= _FULL_WIDTH and _SECOND_HALF.match(self.following) is not None)


def _opening_mark(text: str, floor: int, at: int) -> tuple[int, str, str]:
    """The quote, bracket, emphasis or HTML tag right before a position: where it starts, what it is and what closes it."""
    first = at - 1
    if first < floor:
        return at, "", ""
    if text[first] in _BRACKETS:
        return first, text[first], _BRACKETS[text[first]]
    if text[first] in _MARKS:
        while first > floor and text[first - 1] == text[first]:
            first -= 1
        return first, text[first:at], text[first:at]
    left = text.rfind("<", floor, at) if text[first] == ">" else -1
    tag = _TAG.fullmatch(text, left, at) if left >= 0 else None
    return (left, "<" + tag[1], f"</{tag[1]}>") if tag else (at, "", "")


def _closing_mark(text: str, floor: int, at: int) -> tuple[int, str, str]:
    """The same for what closes such a pair at the end of a sentence, before or after its full stop."""
    while at > floor and text[at - 1] in ".!? \t":
        at -= 1
    first = at - 1
    if first < floor:
        return at, "", ""
    if text[first] in _MARKS:
        while first > floor and text[first - 1] == text[first]:
            first -= 1
        return first, text[first:at], text[first:at]
    left = text.rfind("<", floor, at) if text[first] == ">" else -1
    if left >= 0 and _END_TAG.fullmatch(text, left, at):
        return left, "<" + text[left + 2:first], text[left:at]
    opening = next((o for o, closing in _BRACKETS.items() if closing == text[first]), "")
    return (first, opening, text[first]) if opening else (at, "", "")


def _unpaired(text: str, opening: str, closing: str) -> int:
    """How many marks in a text are not closed in it. Less than 0: how many are not opened in it."""
    if opening != closing:
        return text.count(opening) - text.count(closing)
    return len(re.findall(rf"(?<!\w){re.escape(opening)}|{re.escape(opening)}(?!\w)", text)) % 2


def _with_marks(text: str, start: int, end: int, floor: int) -> tuple[int, int]:
    """A sentence with the marks around it, but without one at its end that belongs to what is before it: no half of a pair stays."""
    while True:
        first, opening, closing = _opening_mark(text, floor, start)
        if not opening:
            break
        if _unpaired(text[start:end], opening, closing) in ((1,) if opening == closing else (-1,)):
            start = first  # closed within the sentence, as in "Generated by NAME"
        elif text.startswith(closing, end):
            start, end = first, end + len(closing)
        else:
            break
    alone, whole = not text[floor:start].strip(), end
    while True:
        first, opening, closing = _closing_mark(text, start, end)
        if not opening or _unpaired(text[start:first], opening, closing) > 0 or (alone and not closing.startswith("</")):
            break
        end = first
    while end < whole and not alone and start > floor and text[start - 1] in " \t":
        start -= 1
    return start, end


def _whole_sentence(rule: TextRule, line: _Line, start: int, end: int, confidence: str, name: Optional[int] = None) -> Optional[Match]:
    """A match if the sentence does nothing but credit a tool, given where its "generated by ..." and the tool's name are."""
    text, plain, mark = line.text, line.plain, line.mark
    if not line.prose:
        return None
    first = _sentence_start(line, start)
    opened = _OPENING.match(text, first, start).end()
    stop = _SENTENCE_END.search(text, end)
    if not credits.leads(plain, opened, start) or not credits.is_trivial(plain[end:stop.start()]):
        return None
    if _is_chrome(text[mark[1] if mark else 0:first]) and line.goes_on_from_above(first, first == name):
        return None
    finished = stop.group().strip() in (".", "!", "?")
    end = stop.end() if finished else stop.start()
    if not finished and end == len(text.rstrip()) and line.continues:
        return None
    start, end = _with_marks(text, opened, end, mark[1] if mark else 0)
    if start > first or text.endswith("!", 0, start) and text.startswith("[", start):
        return None  # a bracket that is closed elsewhere, or a picture
    while end < len(text) and text[end] == " " and text[end + 1:end + 2].isalnum():
        end += 1
    if "|" in text[start:end] and (text[start:end].rstrip("| \t").count("|") > 1 or not _is_chrome(text[:start] + text[end:])
                                   or _UNDER_A_HEADER.fullmatch(line.following)):
        return None  # a row of a table, which may only go as a whole and when it says one thing: | Written by | NAME |
    shown = line.shown(start, end)
    if line.notebook and mark and _is_chrome(text[mark[0]:start]) and _is_chrome(text[end:]):
        start, end = len(text[:mark[0]].rstrip()), len(text)  # an empty comment in a cell cannot be dropped later
    return Match(rule, line.offset + start, line.offset + end, STRIP, confidence, *shown)


def _sentence_start(line: _Line, pos: int) -> int:
    """Where the sentence around a position starts, after bullets, quotes and the like."""
    start = line.mark[1] if line.mark else 0
    for b in _SENTENCE_BREAK.finditer(line.plain, start, pos):
        start = b.end()
    return _DECORATION.match(line.text, start, pos).end()


def _attribution(rule: TextRule, text: str, m: "re.Match[str]", suffix: str) -> Match:
    line = _Line.at(text, m.start(), suffix)
    start, end = m.start() - line.offset, m.end() - line.offset
    whole = _whole_sentence(rule, line, start, end, rule.confidence)
    return whole or Match(rule, m.start(), m.end(), REPORT, rule.confidence, *line.shown(start, end))


def _credit(rule: TextRule, text: str, m: "re.Match[str]", suffix: str) -> Optional[Match]:
    line = _Line.at(text, m.start(), suffix)
    start, end = m.start() - line.offset, m.end() - line.offset
    plain = line.plain
    shared = "everyday" in rule.regex.groupindex
    everyday = shared and m.group("everyday") is not None
    clear = not everyday and is_unmistakable(rule.tool, m.group())

    def certain(first: int) -> bool:
        return clear or credits.is_tool(plain[first:end], plain[end:end + 40])

    def match(first: int, last: int, action: str, confidence: str) -> Match:
        return Match(rule, line.offset + first, line.offset + last, action, confidence, *line.shown(first, last))

    if not certain(start) and credits.is_person(plain[end:]):
        return None
    phrase = credits.phrase(plain, start, end, everyday)
    if phrase and line.mark and phrase.start < line.mark[1] <= start:
        phrase = replace(phrase, start=line.mark[1])  # the quotes of a docstring are not part of the credit
    if phrase and credits.is_denied(plain, phrase.start):
        return None
    if phrase:
        sure = phrase.sure and certain(phrase.start) and (phrase.anywhere or phrase.adjective)
        whole = _whole_sentence(rule, line, phrase.start, phrase.end, rule.confidence if sure else MEDIUM, start)
        if whole:
            return whole
        around = credits.in_brackets(plain, phrase) if not line.notebook else None
        if around and suffix in _LATEX and not line.prose:
            return match(phrase.start, phrase.end, REPORT, MEDIUM)
        if around and line.prose:
            alone = _is_chrome(line.text[line.mark[1] if line.mark else 0:around[0]]) and _is_chrome(line.text[around[1]:])
            return match(*around, STRIP if alone else SUGGEST, rule.confidence if sure else MEDIUM)
        if phrase.adjective:  # "LLM-generated samples" can be what the text is about
            leads = line.prose and (credits.leads(plain, _sentence_start(line, start), start) or credits.says_so(plain, start, end))
            if leads or rule.tool == "generic":
                return match(phrase.start, phrase.end, REPORT, MEDIUM if leads else LOW)
    if everyday:
        return None
    first = _sentence_start(line, start)
    remark = (credits.in_comment(line.text, first, start, end)
              if line.mark and not line.goes_on_from_above(first, first == start) else None)
    credit, sure = remark or credits.in_sentence(line.text, start, end, line.following), line.prose and not remark
    if credit is None and phrase and phrase.anywhere:
        credit, end, sure = credits.Credit(phrase.start), phrase.end, sure and phrase.sure
    if credit is None and rule.tool != "generic" and credits.did_the_work(plain, start, end, certain(start), line.prose):
        return match(start, end, REPORT, MEDIUM)
    if credit is None or (not remark and credits.is_denied(line.text, credit.start)):
        return None
    if rule.tool == "generic":
        if credit.among_others or credits.is_topic(m.group()):
            return None
        return match(credit.start, end, REPORT, MEDIUM)
    if not certain(credit.start):
        if shared:
            return None
        if credit.among_others:  # "Ann and Claude", but "Shannon, Claude" is a person
            return match(credit.start, end, REPORT, MEDIUM) if credits.comes_last(line.text, start) else None
    confidence = rule.confidence if sure and certain(credit.start) else MEDIUM
    if credit.cut and line.prose and not line.notebook:
        return match(*credit.cut, SUGGEST, confidence)
    return match(credit.start, end, REPORT, confidence)


def _mention(rule: TextRule, text: str, m: "re.Match[str]") -> Match:
    start, end, _ = _near(text, m.start())
    shown = _around(text[start:end], m.start() - start, m.end() - start)
    return Match(rule, m.start(), m.end(), rule.action, rule.confidence, *shown)


def _trailer(rule: TextRule, text: str, m: "re.Match[str]", suffix: str) -> Match:
    line_start, line_end = _line_bounds(text, m.start())
    mark = comment_at(text[line_start:line_end], m.start() - line_start, suffix) if line_end - line_start <= _MAX_LINE else None
    ending = mark and _block_at(text[line_start:line_end], mark, suffix)
    closing = ending and ending.search(text, m.end(), line_end)
    alone = (_is_chrome(text[line_start + (mark[1] if mark else 0):m.start()])
             and _is_chrome(text[m.end():closing.end() if closing else line_end]))
    return Match(rule, m.start(), m.end(), STRIP if alone else REPORT, rule.confidence, m.group().strip())


def _url_parameter(rule: TextRule, text: str, m: "re.Match[str]") -> Match:
    start, end = m.span()
    following = "&amp;" if text.startswith("&amp;", end) else "&" if text.startswith("&", end) else ""
    if text[start] == "?" and following:
        start, end = start + 1, end + len(following)
    return Match(rule, start, end, rule.action, rule.confidence, m.group().lstrip("?&"))


def _span(rule: TextRule, m: "re.Match[str]") -> Match:
    shown = m.group().strip()
    if rule.id == "hidden-unicode-tags":
        shown = "hidden text: " + "".join(chr(ord(c) - 0xE0000) for c in shown if 0xE0020 <= ord(c) < 0xE007F)
    elif rule.id == "zero-width":
        shown = " ".join(f"U+{ord(c):04X}" for c in shown)
    return Match(rule, m.start(), m.end(), rule.action, rule.confidence, shown)


def _match(rule: TextRule, text: str, m: "re.Match[str]", suffix: str) -> Optional[Match]:
    if rule.kind == "credit":
        return _credit(rule, text, m, suffix)
    if rule.kind == "mention":
        return _mention(rule, text, m)
    if rule.kind == "attribution":
        return _attribution(rule, text, m, suffix)
    if rule.kind == "trailer":
        return _trailer(rule, text, m, suffix)
    if rule.kind == "url-parameter":
        return _url_parameter(rule, text, m)
    return _span(rule, m)


_ORDER = (REPORT, SUGGEST, STRIP)


def _without_overlaps(matches: Iterable[Match]) -> list[Match]:
    """In order of appearance. Where matches overlap, the one stays that cleaning acts on, that names the tool, that is longer."""
    def weight(match: Match) -> tuple[int, bool, bool, int]:
        return (_ORDER.index(match.action), match.rule.id != "ai-generated-banner", match.rule.kind == "trailer",
                match.end - match.start)

    kept: list[Match] = []
    for match in sorted(matches, key=lambda m: (m.start, -_ORDER.index(m.action), -m.end)):
        if kept and match.start < kept[-1].end:
            if weight(match) > weight(kept[-1]):
                kept[-1] = match
        else:
            kept.append(match)
    return kept


# Words that show, outside of comments, that the program itself works with such tools.
_AI_PROGRAM = re.compile(
    r"claude|anthropic|openai|gemini|gemma|genai|copilot|codex|deepseek|qwen|mistral|mixtral|llama|langchain|huggingface|perplexity|"
    r"windsurf|aider|opencode|(?<![a-z])(?:chatgpt|gpt|llm|xai|grok|cohere|glm|ernie|mcp)(?![a-z])", re.I)
_IN_AN_ADDRESS = re.compile(r"(?:https?://|www\.|[\w-]\.)\S*$|/$")


def _about_the_work(text: str, matches: list[Match], suffix: str) -> list[Match]:
    """A comment that mentions an assistant is about how the file was made, unless the code has to do with such tools too."""
    def is_remark(match: Match) -> bool:
        if match.rule.kind != "mention" or match.rule.tool not in ASSISTANTS or not match.rule.id.endswith("-mention"):
            return False
        line = _Line.at(text, match.start, suffix)
        start, end = match.start - line.offset, match.end - line.offset
        if line.mark is None or _IN_AN_ADDRESS.search(line.text[:start]) or credits.is_beside_the_point(line.text, start, end):
            return False
        mark = line.text[slice(*line.mark)].strip()
        if mark[:1] in ("-", "+", ">") and not mark.startswith("--"):
            return False  # a list, a quotation or a diff
        return not (suffix in _PYTHON and _in_triple_quotes(text, match.start))

    remarks = {id(m) for m in matches if is_remark(m)} if suffix not in PROSE | _DATA else None
    if not remarks or not all(_Line.at(text, m.start(), suffix).prose for m in _AI_PROGRAM.finditer(text)):
        return matches
    return [replace(m, confidence=MEDIUM) if id(m) in remarks else m for m in matches]


def _merged(windows: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """The same parts of a text without overlaps, so that nothing in them is looked at twice."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(windows):
        if merged and start < merged[-1][1]:
            merged[-1] = merged[-1][0], max(end, merged[-1][1])
        else:
            merged.append((start, end))
    return merged


_WORDS = bytes(b | 0x20 if 65 <= b & 0xDF <= 90 else 0x20 for b in range(256))  # letters in lower case, spaces for the rest


class Finder:
    """Applies rules to files. A rule only sees the lines that contain one of its hints."""

    def __init__(self, rules: Iterable[TextRule]):
        self.everywhere: list[TextRule] = []
        self.by_hint: dict[str, list[TextRule]] = defaultdict(list)
        for rule in rules:
            for hint in rule.hints:
                self.by_hint[hint].append(rule)
            if not rule.hints:
                self.everywhere.append(rule)
        # Testing every hint against every file is slow, so first look for a word from it in the file's vocabulary,
        # or for its first bytes when it has no words.
        self.by_word: dict[bytes, list[tuple[str, bytes]]] = defaultdict(list)
        self.by_start: dict[bytes, list[tuple[str, bytes]]] = defaultdict(list)
        for hint in self.by_hint:
            word = max(re.findall("[a-z]{2,}", hint), key=len, default="").encode()
            # The bytes of a file are only put into lower case where they are ASCII.
            for form in {hint} if hint.isascii() else {hint, hint.capitalize(), hint.upper()}:
                encoded = form.encode()
                group = self.by_word[word] if word else self.by_start[encoded[:3]]
                group.append((hint, encoded))

    def _hints_in(self, data: bytes) -> list[str]:
        vocabulary = b" ".join(set(data.translate(_WORDS).split()))
        lowered = data.lower()
        likely = [hint for word, hints in self.by_word.items() if word in vocabulary for hint in hints]
        likely += [hint for start, hints in self.by_start.items() if start in lowered for hint in hints]
        return list(dict.fromkeys(hint for hint, encoded in likely if encoded in lowered))

    def find(self, data: bytes, suffix: str = "") -> tuple[str, list[Match]]:
        """The text of a file and its matches, in order of appearance and without overlaps."""
        hints = self._hints_in(data)
        if not hints and not self.everywhere:
            return "", []
        text, _ = decode(data)
        lowered = text.replace("\u0130", "I").lower()  # the one character that lower() makes longer
        lines: dict[int, tuple[TextRule, set[tuple[int, int]]]] = {}
        for hint in hints:
            on = set()
            at = lowered.find(hint)
            while at >= 0:
                start, end = _line_bounds(text, at)
                after = end
                if end - start > _MAX_LINE:
                    start, end = max(start, at - _NEAR), min(end, at + _NEAR)
                    after = end - _NEAR // 2  # so that a name on the edge is seen in full the next time
                on.add((start, end))
                at = lowered.find(hint, max(after, at + 1))
            for rule in self.by_hint[hint]:
                lines.setdefault(id(rule), (rule, set()))[1].update(on)

        found = [_match(rule, text, m, suffix) for rule, windows in lines.values() for start, end in _merged(windows)
                 for m in rule.regex.finditer(text, start, end)
                 if m.end() < end or text[end:end + 1] in ("", "\r", "\n")]  # not cut off in the middle of a line
        found += [_match(rule, text, m, suffix) for rule in self.everywhere for m in rule.regex.finditer(text)
                  if m.start() < m.end()]
        matches = _about_the_work(text, _without_overlaps(m for m in found if m), suffix)
        return text, [replace(m, action=REPORT) for m in matches] if suffix in _PATCHES else matches


class Lines:
    """Maps offsets in a text to line and column numbers."""

    def __init__(self, text: str):
        self.starts = _line_starts(text)

    def locate(self, offset: int) -> tuple[int, int]:
        index = bisect_right(self.starts, offset) - 1
        return index, offset - self.starts[index]


def _block_at(line: str, mark: tuple[int, int], suffix: str) -> Optional["re.Pattern[str]"]:
    """How the comment that starts with this marker ends, if it is one that has an end."""
    start = mark[0] + line.startswith("{/", mark[0])
    return next((end for opener, end in _blocks(suffix) + (_DOCSTRINGS if suffix in _PYTHON else ()) if opener.match(line, start)), None)


def _cut(line: str, start: int, end: int, suffix: str, inside: bool, jsx: bool) -> Optional[str]:
    """The line without a part of one of its comments, and without the comment when nothing else is in it.

    None when nothing is left at all. A line that starts "inside" belongs to a comment from the lines above.
    """
    left, right = line[:start], line[end:]
    if not left.strip() or (left[-1:].isspace() and right[:1].isspace()):
        right = right.lstrip()
    elif left[-1:].isspace() and _NO_SPACE_BEFORE.match(right):
        left = left.rstrip()
    out = left + right

    mark = comment_at(line, start, suffix)
    first = mark[0] if mark else len(line) - len(line.lstrip())
    in_other = _still_open(line, first, suffix, inside)
    ending = _block_at(line, mark, suffix) if mark and (not in_other or suffix in NESTED) else None
    if ending:
        closing = ending.search(out, max(len(left), mark[1]))
    elif in_other:
        found = [m for m in (end.search(out, len(left)) for _, end in _blocks(suffix) + (_DOCSTRINGS if suffix in _PYTHON else ())) if m]
        closing = min(found, key=lambda m: m.start(), default=None)
    else:
        closing = _END_OF_PHP.search(out, len(left)) if suffix in _PHP else None
    last = len(out) if closing is None else closing.end() if ending else closing.start()
    if out.startswith("{/*", first):
        if jsx and closing and out.startswith("}", last):
            last += 1
        else:
            first += 1  # the bracket belongs to the code
    rest = out[first:last].replace(_OWN_MARKER.get(suffix, " "), " ")
    if not _is_chrome(rest) and not _ITEM.fullmatch(rest + " "):
        loose = _LOOSE_MARKER.search(out, first + 1, len(left)) if mark and out[len(left):last].strip() == "" else None
        out = out[:loose.start()] + " " + out[last:] if loose else out
    else:
        before, after = out[:first], out[last:]
        if ending and closing is None:  # the comment goes on in the next line
            after = out[first:mark[1]].rstrip() + after
        elif not before.strip() or (before[-1:].isspace() and after[:1].isspace()):
            after = after.lstrip()
        out = before + after
    if not out.strip():
        return None
    return out.rstrip() if line == line.rstrip() else out


def _edit_line(raw: str, spans: list[tuple[int, int]], suffix: str, inside: bool = False, jsx: bool = False) -> Optional[str]:
    """The line without the spans, or None when nothing worth keeping is left."""
    eol = "\r" if raw.endswith("\r") else ""
    line: Optional[str] = raw[:len(raw) - len(eol)]
    for start, end in sorted(spans, reverse=True):
        line = _cut(line, start, min(end, len(line)), suffix, inside, jsx)
        if line is None:
            return None
    return line + eol


def _continues(line: str, marker: str) -> bool:
    """Whether a line belongs to the same comment as a neighbour that started with this marker."""
    if line in _OPENERS or line in _CLOSERS:
        return False
    return line.startswith(marker) or (marker == "*" and ("/*" in line or "*/" in line))


def _close_gap(lines: list[str], gone: set[int], number: int, marker: str, inside: bool) -> None:
    """Drop what only served a dropped line: separators, an emptied comment, one of two groups of blank lines.

    Only next to a line from "inside" a comment does "*)" end one. In a shell script it is code.
    """
    last = len(lines) - 1
    openers, closers = (_OPENERS, _CLOSERS) if inside else (set(), set())

    def step(at: int, by: int) -> int:
        at += by
        while at in gone:
            at += by
        return at

    def content(at: int) -> str:
        return lines[at].strip() if 0 <= at <= last else ""

    def run(by: int, wanted: str) -> tuple[list[int], int]:
        """The lines next to the gap that hold only the wanted text, and the first line after them."""
        found, at = [], step(number, by)
        while 0 <= at <= last and content(at) == wanted:
            found.append(at)
            at = step(at, by)
        return found, at

    if marker:
        before, above = run(-1, marker)
        after, below = run(1, marker)
        more_above, more_below = _continues(content(above), marker), _continues(content(below), marker)
        if not more_above:
            gone.update(after)
        if not more_below:
            gone.update(before)
        if more_above and more_below:
            gone.update(after[:len(before)])
        if more_above or more_below:
            return

    above, below = step(number, -1), step(number, 1)
    opener, closer = content(above), content(below)
    if (opener in openers and closer in closers) or (not marker and opener in _QUOTES and opener == closer):
        gone.update((above, below))

    before, above = run(-1, "")
    after, below = run(1, "")
    quotes = _QUOTES if not marker else set()
    if above < 0 or content(above) in openers | quotes:
        gone.update(after)
    elif below > last or content(below) in closers | quotes:
        gone.update(before + after)
    else:
        gone.update(after[:len(before)])
    if not lines[last]:
        gone.discard(last)  # not a line, but the newline at the end of the text


def remove(text: str, matches: Iterable[Match], suffix: str = "") -> str:
    """The text without the matches, and without comments and blank lines that only served them."""
    lines = text.split("\n")
    index = Lines(text)
    spans: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for m in matches:
        (first, start), (final, stop) = index.locate(m.start), index.locate(m.end)
        for number in range(first, final + 1):
            span = (start if number == first else 0, stop if number == final else len(lines[number]))
            if span[0] < span[1] or first < number < final:
                spans[number].append(span)

    def is_jsx(number: int) -> bool:
        """Whether a line stands between tags, so that {/* ... */} is a comment and not a function without a body."""
        around = [next((lines[i].strip() for i in span if lines[i].strip()), "")
                  for span in (range(number - 1, -1, -1), range(number + 1, len(lines)))]
        return (around[0].endswith(">") and not around[0].endswith("=>")) or around[1].startswith("<")

    dropped: dict[int, tuple[str, bool]] = {}
    for number, on_line in spans.items():
        above = index.starts[number]
        inside = _in_block_comment(text, above, suffix) or (suffix in _PYTHON and _in_triple_quotes(text, above))
        edited = _edit_line(lines[number], on_line, suffix, inside, suffix in _JSX and is_jsx(number))
        if edited is None:
            marker = _LINE_MARKER.match(lines[number])
            dropped[number] = marker.group(1) if marker else "", inside
        else:
            lines[number] = edited
    gone = set(dropped)
    for number in sorted(dropped):
        if number - 1 not in dropped:
            _close_gap(lines, gone, number, *dropped[number])
    return "\n".join(line for number, line in enumerate(lines) if number not in gone)
