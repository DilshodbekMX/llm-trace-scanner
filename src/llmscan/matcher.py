"""Turn rules into exact text spans, and remove those spans without damaging what surrounds them."""

from __future__ import annotations

import codecs
import json
import re
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache, wraps
from typing import Any, Callable, Iterable, Iterator, Optional

from llmscan import credits, uzbek
from llmscan.credits import EMOJI
from llmscan.rules import ASSISTANTS, LOW, MEDIUM, REPORT, STRIP, SUGGEST, Phrase, TextRule, is_unmistakable, more_of_a_name

# LaTeX is not here on purpose: a paper has to say which AI helped to write it, so its text is only reported.
PROSE = frozenset({".md", ".markdown", ".mdx", ".txt", ".rst", ".adoc", ".org"})
_TABLES = (".csv", ".tsv")
_DATA = frozenset({".diff", ".patch", ".log", ".out", ".csv", ".tsv", ".json", ".jsonl"})  # what looks like a comment here is not one
_PYTHON = (".py", ".pyi", ".pyw")
JSON = frozenset({".json", ".ipynb", ".webmanifest"})
LATEX = (".tex", ".ltx", ".sty", ".cls", ".bib")
# Files where only a # starts a comment, so that "/*" is a path, and files with the comments of C, where "#define" is code.
# In all other files every marker counts.
_HASH = frozenset(
    ".py .pyi .pyw .sh .bash .zsh .fish .ksh .rb .rake .gemspec .pl .pm .pod .yml .yaml .toml .r .jl .ex .exs .cr .nim .ps1 .psm1 .psd1 "
    ".mk .cmake .awk .tcl .coffee .gd .graphql .gql .bzl .star .desktop .service .po .feature".split())
_SLASHES = frozenset(
    ".c .h .cc .cpp .cxx .hpp .hh .hxx .ino .mm .cs .java .js .jsx .mjs .cjs .ts .tsx .mts .cts .go .rs .swift .kt .kts .scala .dart "
    ".groovy .gradle .proto .css .scss .less".split())
_CODE = _SLASHES | frozenset({".php", ".phtml", ".vue", ".svelte", ".lua", ".sql", ".bat", ".cmd"}) | (_HASH - frozenset(
    ".yml .yaml .toml .po .desktop .service .feature .pod".split()))
PATCHES = (".diff", ".patch")  # without one of its lines a patch does not apply any more
_ELEMENTS = frozenset({".xml", ".svg", ".plist", ".rss", ".xsd", ".xsl"})  # where a tag says what something is, and not how it looks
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
_ALERT = re.compile(r">\s*\[!\w+\]")  # > [!NOTE]
_FULL_WIDTH = 40  # a shorter line was not broken because it was full
# How the second half of a sentence starts, unlike a comment of its own such as "now fetch the length".
_SECOND_HALF = re.compile(
    r"\(|(?:on|at|in|into|by|of|from|for|under|as|with|without|to|during|after|before|via|using|while|when|where|because|since|"
    r"until|which|that|who|but|and|or|so|then|\w+(?:ing|ed)|written|made|built|run|sessions?|(?:sub-?)?agents?|pass(?:es)?|runs?|"
    r"workflows?|steps?|instances?|chats?|assistant|cli|bilan|va|uchun|keyin)\b")
_SENTENCE_BREAK = re.compile(r"[.!?;]\s+")
_SENTENCE_END = re.compile(r"[.!?](?=[\s\"'`*)_\]}<\u201d\u2019\u00bb]|$)|\s*(?:\*+/\}?|--+>|\"\"\"|'''|\*\)|-?#\}|-\}|#>|=#|--\}\}|\}\}|\]=*\]|[%?]>)|\s*$")
_FULL_STOP = re.compile(r"[.!?](?=\s|$)")
_ENTITY = re.compile(r"&#?\w+;$")  # &nbsp;
_LABEL = re.compile(r"(?:[\w'-]+\s+){0,2}[\w'-]+\s*:\s+")
# What joins a part of a sentence to what is in front of it, and what can come after it when the rest is still a sentence without it.
_AND = rf"(?:and|but|so|yet|though|although|also|still|{uzbek.words('va', 'hamda', 'lekin', 'ammo', 'biroq')})\s+"
_JOINED = re.compile(rf"(?:(?:\s*[,;:\u2013\u2014\u00b7\u2022]|\s+--?)\s+(?:{_AND})*|\s+(?:{_AND})+)$", re.I)
# In data and code a colon is a part of what the file says: "author: NAME". A line can be used there instead: 2026 | made by NAME
_JOINED_IN_DATA = re.compile(rf"(?:(?:\s*[,;\u2013\u2014\u00b7\u2022]|\s+(?:--?|\|))\s+(?:{_AND})*|\s+(?:{_AND})+)$", re.I)
_VERB = re.compile(r",(?=\s+(?:is|are|was|were|has|have|had|can|will|does|do|did|must|should|may)\b)")  # "The page, made by us, is long"
_CELL_START = re.compile(r"(?:(?:^|[|\t])\s*|,)[\"'*_`]*$")
_CELL_END = re.compile(r"[.!]?[\"'*_`]*(?:\s*(?:[|\t]|$)|,)")
_PART_ENDS = re.compile(rf"\s*[,;)\]|](?=[\s.,;:!?)|]|$)|\s*</?[a-z]|{_SENTENCE_END.pattern}")
_THAT = re.compile(r"\bis\s+(?:[\w-]+\s+){1,4}(?P<that>(?:that|which)\s+)$", re.I)  # "This is a draft that no human has reviewed"
_PUNCTUATION = re.compile(r"\s*[,;:\u2013\u2014\u00b7\u2022]\s+")
_CLOSING = re.compile(r"[.,;:!?)\]}]+")
_START_OF_ITALIC = re.compile(r"(?<!\w)_+(?=[^\W_])")
_INNER_MARK = re.compile(r"\*+|`+|(?<!\w)_+|_+(?!\w)|\[|\]\([^()\s]*\)")
_END_OF_LINK = re.compile(r"\]\([^()\s]*\)")
_LINK_TEXT = re.compile(r"\[([^\[\]]*)\]\(")
_A_TAG = re.compile(r"\s*</?[a-z]", re.I)
_F_STRING = re.compile(r"\b(?:f|fr|rf)(?:\"\"\"|'''|[\"'])$", re.I)
_BETWEEN_NAMES = re.compile(rf"[*_`~\"'\u201d\u2019]*\s*(?:[,;/]\s*)?(?:{credits.JOINS}\s+)?[*_`~\"'\u201c\u2018]*", re.I)
_AFTER_A_COMMA = re.compile(r"\s*(?:[.,;:)(|]|$)")  # "Checked[, by NAME] (twice)" needs no comma any more
_SEPARATOR = re.compile(r"\s*[,;]\s+(?=[^\s)\]|])")
_NEXT_LINE = re.compile(r"\s*\n[^\S\n]*(?:(?:#+|//+!?|\*|>+|--|%+|;+)(?=\s))?")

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
    by: str = ""  # what cleaning puts in its place
    covers: tuple[str, ...] = ()  # the user's phrases that are gone as well when it is
    yours: str = ""  # words that the user puts in the place of others and that are in it, so that cleaning leaves it alone
    name: Optional[tuple[int, int]] = None  # the words that give it away, which others can take the place of, or None for all of it
    names: tuple[tuple[int, int], ...] = ()  # more of them, when several tools are named: "Authors: NAME, NAME"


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
                 if suffix not in LATEX and (suffix in suffixes or not suffixes and (suffix not in _HASH or start != _SLASH_STAR)))


@lru_cache(maxsize=None)
def _markers(suffix: str) -> tuple["re.Pattern[str]", "re.Pattern[str]"]:
    """What starts a comment at the beginning of a line and after code."""
    own = [_OWN_MARKER[suffix] + "+"] if suffix in _OWN_MARKER else []
    if suffix in LATEX:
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
    first = found[1] if found else 0
    for marker in reversed(_later_markers(line, first, suffix)):
        if marker[1] < column:
            return marker
        if marker[0] < column:  # the marker is only there in part
            strings = _Strings(line)
            return next((m.span() for m in reversed(list(after_code.finditer(line, first, column))) if not strings.around(m.start())), found)
    return found


@lru_cache(maxsize=64)
def _later_markers(line: str, first: int, suffix: str) -> list[tuple[int, int]]:
    """The markers in a line that start a comment after code. A line can have many matches, so they are only looked for once."""
    markers = [m.span() for m in _markers(suffix)[1].finditer(line, first)]
    strings = _Strings(line) if markers else None
    return [marker for marker in markers if not strings.around(marker[0])]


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


@_remembered(64)
def _spans(text: str, what: "re.Pattern[str]", start: int, end: int) -> list[tuple[int, int]]:
    return [m.span() for m in what.finditer(text, start, end)]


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


def _longest(suffix: str) -> int:
    """How long a line can be that is read as text and comments. In a document, a whole paragraph can be one line."""
    return _MAX_LINE * (10 if suffix in PROSE else 1)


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
    joins: tuple[tuple[int, int], ...] = ()  # when it is put together from several lines, where the later ones start: here and in the file

    @classmethod
    def at(cls, text: str, pos: int, suffix: str) -> "_Line":
        start, end, whole = _near(text, pos, _longest(suffix))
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

    @classmethod
    def over(cls, text: str, start: int, end: int, suffix: str) -> Optional["_Line"]:
        """The line of a match. When it goes over several lines of a comment or a paragraph, they are put together into one."""
        line = last = cls.at(text, start, suffix)
        at = text.find("\n", start, end) + 1
        whole, joins = line.text.rstrip(), []
        while at:
            first, stop = _line_bounds(text, at)
            column = _content(text[first:stop], suffix)
            last = cls.at(text, first + column, suffix)
            sign = last.text[slice(*last.mark)].strip() if last.mark else ""
            in_comment = line.mark is not None and line.text[slice(*line.mark)].strip() not in _QUOTES
            if not (line.prose and last.prose) or in_comment != (last.mark is not None) or (suffix in PROSE and sign[:1] not in ("", ">")):
                return None  # a comment and code, or two items of a list
            joins.append((len(whole) + 1, first + column))
            whole = f"{whole} {text[first + column:stop].rstrip()}"
            at = text.find("\n", at, end) + 1
        return replace(line, text=whole, following=last.following, joins=tuple(joins)) if joins else line

    def place(self, pos: int) -> int:
        """Where something in this text is in the file."""
        at, offset = next((join for join in reversed(self.joins) if join[0] <= pos), (0, self.offset))
        return offset + pos - at

    def find(self, place: int) -> int:
        """Where something in the file is in this text."""
        at, offset = next((join for join in reversed(self.joins) if join[1] <= place), (0, self.offset))
        return at + place - offset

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


def _content(line: str, suffix: str) -> int:
    """Where the text of a line starts, after the sign of its comment."""
    mark = comment_at(line, len(line), suffix)
    at = mark[1] if mark and not line[:mark[0]].strip() else 0
    return at + len(line[at:]) - len(line[at:].lstrip())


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


def _with_marks(text: str, start: int, end: int, floor: int, fixed: str = "") -> tuple[int, int]:
    """A sentence with the marks around it, but without one at its end that belongs to what is before it: no half of a pair stays.

    The "fixed" ones stay, because they are not there for the reader.
    """
    while True:
        first, opening, closing = _opening_mark(text, floor, start)
        if not opening or opening[0] in fixed:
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
        if not opening or opening[0] in fixed or _unpaired(text[start:first], opening, closing) > 0 or (alone and not closing.startswith("</")):
            break
        end = first
    while end < whole and not alone and start > floor and text[start - 1] in " \t":
        start -= 1
    return start, end


def _whole_sentence(rule: TextRule, line: _Line, start: int, end: int, confidence: str, name: Optional[int] = None,
                    only: bool = False) -> Optional[Match]:
    """A match if the sentence does nothing but credit a tool, given where its "generated by ..." and the tool's name are.

    With "only", no other words may be in it, not even those that say nothing worth keeping. Only a label may lead to them.
    """
    text, plain, mark = line.text, line.plain, line.mark
    if not line.prose:
        return None
    first = _sentence_start(line, start)
    opened = _OPENING.match(text, first, start).end()
    stop = _SENTENCE_END.search(text, end)
    if only:
        label = _LABEL.fullmatch(plain, opened, start) and (rule.kind == "credit" or credits.leads(plain, opened, start))  # not "Step 2: WORDS"
        if opened < start and not label or _DECORATION.match(plain, end).end() < stop.start():
            return None
    elif not credits.leads(plain, opened, start) or not credits.is_trivial(plain[end:stop.start()]):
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
    before = text[mark[1] if mark else 0:start].rstrip()
    if before[-1:] == ";" and before[:-1].strip() and not _ENTITY.search(before):  # the full stop closes what is in front of the semicolon
        start = (mark[1] if mark else 0) + len(before) - 1
        end = stop.start() if finished and stop.group() == "." and end == stop.end() else end
    while end < len(text) and text[end] == " " and text[end + 1:end + 2].isalnum() and text[start] != ";":
        end += 1
    if "|" in text[start:end] and (text[start:end].rstrip("| \t").count("|") > 1 or not _is_chrome(text[:start] + text[end:])
                                   or _UNDER_A_HEADER.fullmatch(line.following)):
        return None  # a row of a table, which may only go as a whole and when it says one thing: | Written by | NAME |
    shown = line.shown(start, end)
    if line.notebook and mark and _is_chrome(text[mark[0]:start]) and _is_chrome(text[end:]):
        start, end = len(text[:mark[0]].rstrip()), len(text)  # an empty comment in a cell cannot be dropped later
    return Match(rule, line.place(start), line.place(end), STRIP, confidence, *shown)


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

    def match(first: int, last: int, action: str, confidence: str, name: Optional[tuple[int, int]] = m.span()) -> Match:
        return Match(rule, line.offset + first, line.offset + last, action, confidence, *line.shown(first, last), name=name)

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
            return replace(whole, name=m.span())
        around = credits.in_brackets(plain, phrase) if not line.notebook else None
        if around and suffix in LATEX and not line.prose:
            return match(phrase.start, phrase.end, REPORT, MEDIUM)
        if around and line.prose:
            alone = _is_chrome(line.text[line.mark[1] if line.mark else 0:around[0]]) and _is_chrome(line.text[around[1]:])
            return match(*around, STRIP if alone else SUGGEST, rule.confidence if sure else MEDIUM)
        if phrase.adjective:  # "LLM-generated samples" can be what the text is about
            leads = line.prose and (credits.leads(plain, _sentence_start(line, start), start) or credits.says_so(plain, start, end))
            if leads or rule.tool == "generic":
                return match(phrase.start, phrase.end, REPORT, MEDIUM if leads else LOW, name=None)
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


def _part(line: _Line, start: int, end: int, suffix: str) -> Optional[tuple[int, int]]:
    """Some words with what joins them to a sentence, when the rest is still a sentence without them: "[, and nobody knows why]."."""
    text, (floor, ceiling) = line.text, _bounds(line, start)
    if suffix in _TABLES and floor == 0:
        return None  # a comma ends a cell here
    if text[start - 1:start] == "(" and text[end:end + 1] == ")" and start - 1 > floor:
        start, end = start - 1, end + 1
        return floor + len(text[floor:start].rstrip()), end
    joined = (_JOINED if line.prose else _JOINED_IN_DATA).search(text, max(floor, start - 40), start)
    if not joined or not _PART_ENDS.match(text, end, ceiling) or _is_chrome(text[floor:joined.start()]):
        return None
    return joined.start(), end + (joined.group().strip() == "," and _VERB.match(text, end, ceiling) is not None)


def _bounds(line: _Line, pos: int) -> tuple[int, int]:
    """The part of a line in which a sentence can be: a comment, or a string in the code."""
    if line.prose:
        return line.mark[1] if line.mark else 0, len(line.text)
    strings = _Strings(line.text)
    start, end = strings.spans[bisect_right(strings.starts, pos) - 1] if strings.around(pos) else (-1, len(line.text) + 1)
    return start + 1, end - 1


def _statement(rule: TextRule, text: str, m: "re.Match[str]", suffix: str) -> Optional[Match]:
    """A sentence such as "No human has reviewed it", which can also be a part of a longer one."""
    line = _Line.over(text, *m.span(), suffix)
    if line is None:
        return None
    start, end = line.find(m.start()), line.find(m.end())
    that = _THAT.search(line.plain, 0, start)
    for first in (start, that.start("that")) if that else (start,):
        whole = _whole_sentence(rule, line, first, end, rule.confidence, start)
        if whole:
            return whole
    part = _part(line, start, end, suffix)
    if part and line.prose and not line.notebook:
        action = STRIP if line.text[part[0]] == ";" else SUGGEST
        return Match(rule, line.place(part[0]), line.place(part[1]), action, rule.confidence, *line.shown(*part))
    floor, ceiling = _bounds(line, start)
    first = _OPENING.match(line.text, max(_sentence_start(line, start), floor), start).end()
    if (part or credits.leads(line.plain, first, start) or _CELL_START.search(line.text, 0, start) and _CELL_END.match(line.text, end)
            or credits.has_subject(line.plain, first, start) and _PART_ENDS.match(line.text, end, ceiling)):
        return Match(rule, line.place(start), line.place(end), REPORT, MEDIUM, *line.shown(start, end))
    return None  # what a program does with things that no human has reviewed


def _balanced(text: str, start: int, end: int) -> Optional[tuple[int, int]]:
    """A match with the other half of the marks in it: "**Written by** NAME", "by [NAME](https://...)". None if that is not next to it."""
    waiting: list[str] = []
    for mark in _INNER_MARK.findall(text, start, end):
        if mark[0] == "]" and "[" not in waiting:
            if text[start - 1:start] != "[":
                return None
            start -= 1
        elif mark[0] == "]" or mark in waiting:
            waiting.remove("[" if mark[0] == "]" else mark)
        else:
            waiting.append(mark)
    for mark in reversed(waiting):
        closing = _END_OF_LINK.match(text, end) if mark == "[" else None
        if closing or (mark != "[" and text.startswith(mark, end)):
            end = closing.end() if closing else end + len(mark)
        elif mark != "[" and start and text.endswith(mark, 0, start):
            start -= len(mark)
        else:
            return None
    return start, end


def _in_the_same_case(by: str, typed: str, found: str) -> str:
    """The words to put in, with capital letters where the found ones have them and the phrase as it was typed has not."""
    new, old, there, at = by.split(" "), typed.split(), [], 0
    for word in old:
        place = found.lower().find(word.lower(), at)
        at = max(place, at)
        there.append(found[at:at + len(word)] if place >= 0 else word)

    def like(word: str, was: str, now: str) -> str:
        if now == was or not word:
            return word
        if now.isupper() and sum(map(str.isalpha, now)) > 1:
            return word.upper()
        if now[0].isupper() != was[0].isupper() and (now[0].isupper() or word[1:].islower()):
            return (word[0].upper() if now[0].isupper() else word[0].lower()) + word[1:]
        return word

    if len(there) > 1 and all(now.isupper() for now in there) and there != old:
        return by.upper()
    if len(new) == len(old) and (len(new) == 1 or any(a.lower() == b.lower() for a, b in zip(new, old))):  # word for word
        return " ".join(map(like, new, old, there))
    return " ".join([like(new[0], old[0], there[0]), *new[1:]])


def _in_code(line: _Line, pos: int, suffix: str) -> bool:
    """Whether something is a name or a number that a program works with, and not in a comment or a string."""
    if line.notebook:
        return line.mark is None
    return suffix in _CODE and not line.prose and not _Strings(line.text).around(pos)


def _phrase(rule: Phrase, text: str, m: "re.Match[str]", suffix: str) -> Optional[Match]:
    """Words that the user has entered, which make way for others, or are taken out with all that only served them."""
    if text.startswith("_", m.end()) and not _START_OF_ITALIC.search(text, _line_bounds(text, m.start())[0], m.start() + 1):
        return None  # the start of a name such as "data_"
    if suffix in _TABLES and "\t" in m.group():
        return None  # the end of one cell and the start of the next
    span = m.span() if set(rule.words) & set("*`_[") else _balanced(text, *m.span())
    line = _Line.over(text, *span, suffix) if span else None
    if line is None:
        return None
    start, end = line.find(span[0]), line.find(span[1])
    if _in_code(line, start, suffix) and (" " not in rule.words or suffix in _PYTHON):  # two words can be text between tags
        return Match(rule, *span, REPORT, rule.confidence, *line.shown(start, end))
    action = SUGGEST if suffix in LATEX and line.mark is None else STRIP  # publishers want to know which AI has helped

    if rule.by:
        by = _written(_in_the_same_case(rule.by, rule.words, line.text[start:end]), line, start, suffix)
        return Match(rule, *span, action, rule.confidence, *line.shown(start, end), by=by) if by != line.text[start:end] else None
    return replace(_taken_out(rule, line, start, end, suffix), action=action)


def _written(by: str, line: _Line, start: int, suffix: str) -> str:
    """Words the way they have to be written at a place, where a quotation mark could end the text that they are in."""
    if suffix in JSON:
        return json.dumps(by, ensure_ascii=False)[1:-1]
    quote = line.text[_bounds(line, start)[0] - 1:][:1] if suffix in _CODE and not line.prose else ""
    return re.sub(rf"[\\{quote}]", r"\\\g<0>", by) if quote and _Strings(line.text).around(start) else by


def _taken_out(rule: TextRule, line: _Line, start: int, end: int, suffix: str) -> Match:
    """Some words with all that only served them."""
    whole = _whole_sentence(rule, line, start, end, rule.confidence, only=True)
    if whole:
        return whole
    part = _part(line, start, end, suffix)
    if part is None:
        floor, ceiling = _bounds(line, start)
        if max(_sentence_start(line, start), floor) >= start:
            stop = _FULL_STOP.match(line.text, end, ceiling) or _PUNCTUATION.match(line.text, end, ceiling)
            end = stop.end() if stop else end
        part = _after_a_label(line, start, end)
    return Match(rule, line.place(part[0]), line.place(part[1]), STRIP, rule.confidence, *line.shown(*part))


def _after_a_label(line: _Line, start: int, end: int) -> tuple[int, int]:
    """A part of a sentence with the comma after it, but without the colon in front of it, when more is listed there: "Authors: [NAME, ]Ann"."""
    floor, ceiling = _bounds(line, start)
    first = start + 2 if line.text.startswith(": ", start) else start
    separator = _SEPARATOR.match(line.text, end, ceiling) if line.text[floor:first].rstrip()[-1:] in tuple("([|:") else None
    return (first, separator.end()) if separator else (start, end)


def by_name(text: str, match: Match, suffix: str) -> list[Match]:
    """A match for each of the names in it. One without a name ends where the comment, the string or the tag ends that it is in."""
    if match.name and match.rule.kind != "span":
        names = match.name, *match.names
        return [replace(match, name=name, names=tuple(other for other in names if other != name)) for name in names]
    line, end = _Line.at(text, match.start, suffix), match.end
    if not line.prose:
        end = min(end, line.offset + _bounds(line, match.start - line.offset)[1])
    ending = line.mark and _block_at(line.text, line.mark, suffix)
    for close in (ending and ending.search(text, match.start, end), _A_TAG.search(text, match.start, end)):
        end = min(end, close.start()) if close else end
    return [replace(match, end=end, name=match.name and (match.name[0], min(match.name[1], end)))]


def words_of(text: str, match: Match) -> str:
    """The words of a match for which others can be put in, in a form that is the same wherever they are."""
    start, end = match.name or (match.start, match.end)
    path = match.rule.regex.match(text, start) if "inner" in match.rule.regex.groupindex else None
    words = f"{text[start:path.start('inner')]}\u2026{text[path.end('inner'):end]}" if path and path["inner"] else text[start:end]
    words = " ".join(_NEXT_LINE.sub(" ", words).split())
    return words if words and words.isprintable() else match.text


def changes(text: str, wanted: Iterable[tuple[Match, str]], suffix: str) -> list[Match]:
    """What is only reported, after the user has decided what should take the place of the words of each match, or that they should go."""
    wanted = list(wanted)
    gone = _in_lists(text, [match for match, by in wanted if not by], suffix)
    return [_changed(text, match, by, suffix) for match, by in [*((match, "") for match in gone), *((match, by) for match, by in wanted if by)]]


def _in_lists(text: str, matches: list[Match], suffix: str) -> list[Match]:
    """Names that follow each other in a list as one match, so that what joins them goes as well: "with [NAME, NAME or NAME]"."""
    found: list[Match] = []
    for match in sorted(matches, key=lambda m: m.name or (m.start, m.end)):
        before = found[-1] if found else match
        first, last = before.name or (before.start, before.end), match.name or (match.start, match.end)
        if found and {before.rule.kind, match.rule.kind} <= {"credit", "mention"} and _are_joined(text, first, last, suffix):
            credit = before if before.rule.kind == "credit" else match
            others = tuple(name for name in {*before.names, *match.names} if not first[0] <= name[0] < last[1])
            found[-1] = replace(credit, start=min(before.start, match.start), end=max(before.end, match.end), name=(first[0], last[1]), names=others)
        else:
            found.append(match)
    gone = {match.name for match in matches}

    def says_more(match: Match) -> bool:
        """Whether something is left of a credit without these names: another name, or what else it says."""
        ends = [match.start, *(place for name in sorted((match.name, *match.names)) for place in name), match.end]
        return not gone.issuperset(match.names) or not credits.only_says_who(" ".join(text[a:b] for a, b in zip(ends[::2], ends[1::2])))
    return [replace(m, start=m.name[0], end=m.name[1]) if m.rule.kind == "credit" and m.name and says_more(m) else m for m in found]


def _are_joined(text: str, first: tuple[int, int], last: tuple[int, int], suffix: str) -> bool:
    between = text[first[1]:last[0]]
    if suffix in PATCHES + _TABLES or len(between) > 20 or "\n" in between or not _BETWEEN_NAMES.fullmatch(between):
        return False
    if last[1] - first[0] > _NEAR // 2 and not _near(text, first[0], _longest(suffix))[2]:
        return False  # only a part of such a long line is looked at
    line = _Line.at(text, first[0], suffix)
    return line.prose or _bounds(line, first[0] - line.offset) == _bounds(line, last[0] - line.offset)


def _changed(text: str, match: Match, by: str, suffix: str) -> Match:
    start, end = match.name or (match.start, match.end)
    if by:
        line = _Line.at(text, start, suffix)
        return replace(match, start=start, end=end, by=_written(by, line, start - line.offset, suffix))
    line = _Line.over(text, start, end, suffix) if suffix not in PATCHES else None
    if line is None:
        return replace(match, start=start, end=end)
    kind = match.rule.kind
    span = line.find(start), line.find(max(end, match.end) if kind == "span" else end)  # of a path, the rest goes as well
    if suffix in _TABLES:
        return replace(match, start=line.place(span[0]), end=line.place(span[1]))  # a comma ends a cell here
    label = _LINK_TEXT.fullmatch(line.text, max(line.text.rfind("[", 0, span[0]), 0), span[0])
    if label and line.text.startswith(")", span[1]) and not line.text.endswith("!", 0, label.start()):
        return replace(match, start=line.place(label.start()), end=line.place(span[1] + 1), by=label[1])  # "See [this chat](ADDRESS)"
    if kind in ("credit", "mention"):
        span = _with_its_part(line, *span, line.find(match.start), line.find(match.end), suffix)
    elif kind == "statement" and line.prose:
        first = _OPENING.match(line.text, _sentence_start(line, span[0]), span[0]).end()
        if credits.has_subject(line.plain, first, span[0]) and _SENTENCE_END.match(line.text, span[1]):
            span = first, span[1]  # nobody needs to know what has not been checked: "[The labels have not been checked by a human.]"
    cut = _taken_out(match.rule, line, *span, suffix)
    first, last = _after_a_label(line, line.find(cut.start), line.find(cut.end))
    floor, ceiling = _bounds(line, span[0])
    if not line.prose and first == floor:  # nothing is in front of it in this text, so no space is needed
        last += len(line.text[last:ceiling]) - len(line.text[last:ceiling].lstrip())
    return replace(match, start=line.place(first), end=line.place(last))


def side_by_side(text: str, matches: Iterable[Match], suffix: str) -> list[Match]:
    """The same without overlaps: what is taken out with one can reach into the next. After the last name in "by NAME and NAME", the "by" goes too."""
    clear: list[Match] = []
    first = 0  # of those that follow each other directly
    for match in sorted(matches, key=lambda m: (m.start, m.end)):
        before = clear[-1] if clear else None
        if before and match.start < before.end:
            match = replace(match, start=before.end, end=max(before.end, match.end))
        if before is None or match.start > before.end:
            first = len(clear)
        clear.append(match)
        run = clear[first:]
        if len(run) > 1 and match.action == REPORT and not any(m.by for m in run) and suffix not in PATCHES + _TABLES:
            line = _Line.over(text, run[0].start, match.end, suffix)
            if line:
                start = line.find(run[0].start)
                start, end = _after_a_label(line, credits.with_lead(line.text, start, _bounds(line, start)[0]), line.find(match.end))
                clear[first] = replace(run[0], start=line.place(start))
                clear[-1] = replace(clear[-1], end=line.place(end))
    return [m for m in clear if m.start < m.end]


def _with_its_part(line: _Line, start: int, end: int, first: int, last: int, suffix: str) -> tuple[int, int]:
    """The name in a credit with all that is about it: "[ by NAME (AI assistant)], after a week", "the build step[ (NAME)]"."""
    text, (floor, ceiling) = line.text, _bounds(line, start)
    fixed = "[{" + "<" * (suffix in _ELEMENTS) if suffix in LATEX or not line.prose and not floor else ""  # \textbf{NAME}, authors: [NAME]
    if not line.prose and floor and _is_chrome(text[floor:first]) and _is_chrome(text[last:ceiling]):
        return floor, ceiling  # the text says nothing else: "Made by NAME"
    credit = credits.in_sentence(text, start, end, line.following)
    if credit and credit.cut and floor <= credit.cut[0] and credit.cut[1] <= ceiling:
        return credit.cut
    if text[start - 1:start] == "[" and text.startswith("](", end):
        start -= 1
    else:
        start, end = _with_marks(text, start, end, floor, fixed)
    name = start, end
    start, end = credits.with_its_part(text, start, end, floor)
    start, end = _with_marks(text, start, end, floor, fixed)
    others = credits.among_others(text, *name, end, floor)
    if others:
        return others
    if text[floor:start].rstrip().endswith(",") and _AFTER_A_COMMA.match(text, end, ceiling):
        start = text.rindex(",", floor, start)
    return start, end


_CODE_CELL, _TEXT_CELL = re.compile(r'"cell_type":\s*"code"'), re.compile(r'"cell_type":\s*"(?:markdown|raw)"')


def _in_code_cell(text: str, line: _Line) -> bool:
    return line.mark is None and _last(text, _CODE_CELL, line.offset) > _last(text, _TEXT_CELL, line.offset)


def in_program(text: str, match: Match, suffix: str) -> bool:
    """Whether something is in what a program works with or prints, and not in a comment. In data and settings, a mere name can be that."""
    line = _Line.at(text, match.start, suffix)
    if line.notebook:
        return _in_code_cell(text, line)
    return not line.prose and (suffix in _CODE or match.confidence == LOW)


def is_name(text: str, match: Match, suffix: str) -> bool:
    """Whether a tool is named where that is a part of something else, which would not work without it.

    That is one word in the code, such as the name of a module, and not in a comment or a string. In any text it is a part of
    an address or a path.
    """
    start, end = match.name or (match.start, match.end)
    if match.rule.kind not in ("credit", "mention") or " " in text[start:end].strip():
        return False
    line = _Line.at(text, start, suffix)
    at = start - line.offset
    if match.rule.kind == "mention" and (_IN_AN_ADDRESS.search(line.text, 0, at) or _GOES_ON.match(line.text, end - line.offset)):
        return True
    word = _WORD_AROUND.match(line.text[max(at - 200, 0):at][::-1])[0][::-1] + _WORD_AROUND.match(line.text, at)[0]
    if _A_PATH.search(word):
        return True  # "by example.com/NAME", but not "by NAME/NAME"
    if line.notebook:
        if not _in_code_cell(text, line):
            return False
        line = replace(line, text=line.text.replace('\\"', ' "'))
    elif line.prose or suffix not in _CODE:
        return False
    floor = _bounds(line, at)[0]
    if not floor:
        return True
    before = line.text[floor:at].replace("{{", "  ")  # in the braces of f"{NAME}" and `${NAME}` is code as well
    opening = before.rfind("{") if _F_STRING.search(line.text, 0, floor) else before.rfind("${") if line.text[floor - 1] == "`" else -1
    return opening > before.rfind("}")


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
    return Match(rule, m.start(), m.end(), rule.action, rule.confidence, shown, name=m.span("name") if "name" in rule.regex.groupindex else None)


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
    if rule.kind == "statement":
        return _statement(rule, text, m, suffix)
    if isinstance(rule, Phrase):
        return _phrase(rule, text, m, suffix)
    return _span(rule, m)


_ORDER = (REPORT, SUGGEST, STRIP)


def _without_overlaps(matches: Iterable[Match]) -> list[Match]:
    """In order of appearance. Where matches overlap, the one stays that cleaning acts on, that names the tool, that is longer.

    A phrase of the user comes before all others, unless it is only to be removed and goes together with more around it.
    """
    def weight(match: Match) -> tuple[int, bool, bool, int]:
        return (_ORDER.index(match.action), match.rule.id not in ("ai-generated-banner", "no-human-review"), match.rule.kind == "trailer",
                match.end - match.start)

    def goes_with(match: Match, other: Match) -> bool:
        return not match.by and other.action == STRIP and other.start <= match.start and match.end <= other.end and (
            other.end - other.start > match.end - match.start)

    kept: list[Match] = []
    for match in sorted(matches, key=lambda m: (m.start, -_ORDER.index(m.action), -m.end)):
        before = kept[-1] if kept and match.start < kept[-1].end else None
        if before is None:
            kept.append(match)
            continue
        own, own_before = match.rule.kind == "phrase", before.rule.kind == "phrase"
        if own and own_before and not match.by and not before.by and match.end > before.end:  # "NAME, NAME": both take the comma along
            kept.append(replace(match, start=before.end))
            continue
        if own != own_before:
            better = own if not goes_with(*((match, before) if own else (before, match))) else own_before
        else:
            better = weight(match) > weight(before)
        winner, loser = (match, before) if better else (before, match)
        if loser.rule.kind == "phrase" and winner.rule.kind != "phrase":
            winner = replace(winner, covers=(*winner.covers, loser.rule.id))
        elif winner.name:
            names = [winner.name, *winner.names]
            for name in (*loser.names, loser.name or loser.rule.kind == "mention" and (loser.start, loser.end)):
                if name and not any(name[0] < last and first < name[1] for first, last in names):
                    names.append(name)
            winner = replace(winner, names=tuple(names[1:])) if len(names) > 1 + len(winner.names) else winner
        kept[-1] = replace(winner, covers=(*winner.covers, *loser.covers)) if loser.covers else winner
    return kept


# Words that show, outside of comments, that the program itself works with such tools.
_AI_PROGRAM = re.compile(
    r"claude|anthropic|openai|gemini|gemma|genai|copilot|codex|deepseek|qwen|mistral|mixtral|llama|langchain|huggingface|perplexity|"
    r"windsurf|aider|opencode|(?<![a-z])(?:chatgpt|gpt|llm|xai|grok|cohere|glm|ernie|mcp)(?![a-z])", re.I)
_IN_AN_ADDRESS = re.compile(r"(?:https?://|www\.|[\w-]\.)\S*$|/$")
_GOES_ON = re.compile(r"[./@-]\w|/")  # NAME.ai, NAME/x
_WORD_AROUND = re.compile(r"[^\s\"'`<>()\[\]{},;|]*")
_A_PATH = re.compile(r"https?://|^www\.|^(?:~|\.{1,2})?/|\w\.[a-z]{2,}/|/[\w.-]*\.[a-z]\w{0,4}$", re.I)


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


def _runs(text: str, lines: Iterable[tuple[int, int]]) -> Iterator[tuple[int, int]]:
    """Lines that follow each other as one part of the text."""
    first = last = -1
    for start, end in sorted(lines):
        if last < 0 or text[last:start] not in ("\n", "\r\n"):
            if last >= 0:
                yield first, last
            first = start
        last = end
    if last >= 0:
        yield first, last


def _wider(text: str, start: int, end: int, lines: int) -> tuple[int, int]:
    """A part of the text with some of the lines around it."""
    for _ in range(lines):
        if start and text[start - 1] == "\n":
            start = max(_line_bounds(text, start - 1)[0], start - _NEAR)
        after = end + 1 + text.startswith("\r", end)
        if text.startswith(("\n", "\r\n"), end) and after < len(text):
            end = min(_line_bounds(text, after)[1], after + _NEAR)
    return start, end


_FEW = 20  # hints that are looked for one by one
_WORDS = bytes(b | 0x20 if 65 <= b & 0xDF <= 90 else 0x20 for b in range(256))  # letters in lower case, spaces for the rest


class Finder:
    """Applies rules to files. A rule only sees the lines that contain one of its hints."""

    def __init__(self, rules: Iterable[TextRule]):
        self.everywhere: list[TextRule] = []
        self.by_hint: dict[str, list[TextRule]] = defaultdict(list)
        rules = list(rules)
        # Phrases that have other words put in their place. The longest words come first, because they say most about a place.
        self.goals = sorted((rule for rule in rules if isinstance(rule, Phrase) and rule.by), key=lambda rule: -len(rule.by))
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
        lowered = data.lower()
        if len(self.by_hint) < _FEW:
            return list(dict.fromkeys(hint for hints in (*self.by_word.values(), *self.by_start.values()) for hint, form in hints if form in lowered))
        vocabulary = b" ".join(set(data.translate(_WORDS).split()))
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
                lines.setdefault(id(rule), (rule, set()))[1].update(on if rule.lines == 1 else (_wider(text, *run, rule.lines - 1) for run in _runs(text, on)))

        found = [_match(rule, text, m, suffix) for rule, windows in lines.values() for start, end in _merged(windows)
                 for m in rule.regex.finditer(text, start, end)
                 if m.end() < end or text[end:end + 1] in ("", "\r", "\n")]  # not cut off in the middle of a line
        found += [_match(rule, text, m, suffix) for rule in self.everywhere for m in rule.regex.finditer(text)
                  if m.start() < m.end()]
        if self.goals:
            found = [m and self._with_goals(text, m) for m in found]
        matches = _about_the_work(text, _without_overlaps(filter(None, found)), suffix)
        return text, [replace(m, action=REPORT, by="") for m in matches] if suffix in PATCHES else matches

    def _with_goals(self, text: str, match: Match) -> Optional[Match]:
        """Leave alone what has words in it that the user puts in the place of others, because they are meant to be there."""
        start, end, whole = _near(text, match.start)
        if not whole:  # the same part of the line for matches that are close to each other
            start, end = start - start % _NEAR, end + _NEAR - end % _NEAR
        for rule in self.goals:
            if match.rule.kind == "phrase" and match.rule is not rule:
                continue
            for first, last in _spans(text, rule.goal, start, max(end, match.end)):
                if match.rule is rule and first <= match.start and match.end <= last:
                    return None  # "NAME" in "NAME Code", which has been put in already
                if match.rule is not rule and match.action != REPORT and first < match.end and match.start < last and not more_of_a_name(text, last):
                    return replace(match, action=REPORT, yours=rule.by)
        return match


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
    if suffix in _TABLES:
        return left + right or None  # white space can be what stands between two cells
    if not left.strip() or (left[-1:].isspace() and right[:1].isspace()):
        right = right.lstrip()
    elif left[-1:].isspace() and _NO_SPACE_BEFORE.match(right):
        left = left.rstrip()
    out = left + right
    if len(line) > _longest(suffix):
        return out  # data, and it can have thousands of matches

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


def _edit_line(raw: str, spans: list[tuple[int, int, str]], suffix: str, inside: bool = False, jsx: bool = False) -> Optional[str]:
    """The line with other words in place of the spans, or without them. None when nothing worth keeping is left."""
    eol = "\r" if raw.endswith("\r") else ""
    line: Optional[str] = raw[:len(raw) - len(eol)]
    for start, end, by in sorted(spans, reverse=True):
        end = min(end, len(line))
        line = line[:start] + by + line[end:] if by else _cut(line, start, end, suffix, inside, jsx)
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
    if _ALERT.fullmatch(content(above)) and not content(below).startswith(">"):
        gone.add(above)
        above = step(above, -1)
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


def _joined(matches: Iterable[Match]) -> list[tuple[int, int, str]]:
    """The places to edit and what to put there. Matches that follow each other directly are one place."""
    places: list[tuple[int, int, str]] = []
    for m in sorted(matches, key=lambda m: m.start):
        start, before = places.pop()[::2] if places and places[-1][1] == m.start else (m.start, "")
        places.append((start, m.end, before + m.by))
    return places


def _with_full_stop(text: str, start: int, line_end: int, end: int, by: str) -> tuple[str, int]:
    """Move the full stop after a place that goes over several lines up to its first line, so that no line starts with one."""
    closing = _CLOSING.match(text, end)
    if not closing or not by and not text[text.rfind("\n", 0, start) + 1:start].strip():
        return text, end
    return text[:line_end] + closing.group() + text[line_end:end] + text[closing.end():], closing.end()


def remove(text: str, matches: Iterable[Match], suffix: str = "") -> str:
    """The text without the matches, and without comments and blank lines that only served them. Some have other words put in their place."""
    if suffix in PATCHES:  # all of its lines have to stay
        for start, end, by in reversed(_joined(matches)):
            text = text[:start] + by + text[end:]
        return text
    chosen = []
    for start, end, by in _joined(matches):
        line_end = text.find("\n", start, end)
        if line_end >= 0:
            line_end -= text.endswith("\r", 0, line_end)
            text, end = _with_full_stop(text, start, line_end, end, by)
        chosen.append((start, end, line_end, by))
    lines = text.split("\n")
    index = Lines(text)
    spans: dict[int, list[tuple[int, int, str]]] = defaultdict(list)
    for start, end, line_end, by in chosen:
        (first, at), (final, stop) = index.locate(start), index.locate(end)
        for number in range(first, final + 1):
            left = at if number == first else _content(lines[number], suffix)
            right = stop if number == final else at + line_end - start if number == first else len(lines[number])
            if left < right or first < number < final:
                spans[number].append((left, right, by if number == first else ""))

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
