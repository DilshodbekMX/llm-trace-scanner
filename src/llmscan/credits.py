"""How people say that an AI tool made something, and how to take the tool out of a sentence that says more than that.

All functions work on one line. The caller has found the name of a tool in it and passes where the name starts and ends.
Where the line is a sentence and not code, plain() has taken bold and italics out of it.
The wording is the same for every tool, so a tool only has to bring its names.

In a pattern that repeats, a word must fit in one way only. If it fits in two, forty of them in a row take 2**40 steps.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from llmscan import uzbek

EMOJI = "\U0001f300-\U0001faff\u2600-\u27bf\ufe0f\u200d"
_FAR = 240  # how much of the text before a name can belong to the credit


def _any(words: str) -> str:
    """A pattern for any of the words, where "_" stands for a space or a hyphen, and "_?" for one that may be missing."""
    longest_first = sorted(words.split(), key=lambda word: "_" not in word)  # "test cases" before "test"
    return "(?:" + "|".join(word.replace("_?", r"[\s-]?").replace("_", r"[\s-]+") for word in longest_first) + ")"


# Words

THING = _any("""files? code scripts? modules? pages? documents? documentation docs? docstrings? projects? repo(?:sitory)?
    app(?:lication)?s? (?:web)?sites? components? functions? class(?:es)? methods? tests? unit_tests? test_cases? text content
    comments? readme reports? summary summaries articles? posts? commits? patch(?:es)? changelog versions? drafts? images?
    pictures? logos? icons? illustrations? templates? config(?:uration)?s? quer(?:y|ies) schemas? translations? snippets?
    regex(?:es|ps?)? examples? solutions? answers? ideas? algorithms? logic formulas? notes? implementations? designs? styles?
    stylesheet css sql html packages? plugins? extensions? tools? bots? games? workflows? pipelines? boilerplate prototypes?
    sections? chapters? paragraphs? lines? blocks? parts? portions? pieces? slides? diagrams? work program(?:me)?s? library
    fix(?:es)? bug_?fix(?:es)? reviews? edits? rewrites? refactor(?:ing|s)? clean_?ups? changes? improvements? suggestions?
    corrections? additions? updates? layouts? artwork art approach(?:es)? optimi[sz]ations? helpers? parsers? wrappers? utils?
    utilit(?:y|ies) features? scaffold(?:ing)? structure wording typings? types? dockerfiles? makefiles? api ui ux front_?end
    back_?end concepts? plans? specs? explanations? proofs? calculations? analysis""")

# What is left of "Most of the code in this file was written by NAME", says nothing about the project.
_SMALL_WORDS = _any(r"""this these those it its the an? all most some many much half large big major few several rest majority of
    entire whole following below above here in everything almost first initial original i we is are was were has have
    been also just things? 100% nb fyi btw disclaimer warning attention important caution status heads_up credit now what one here's as good chunks? bulk bits? lots? share \w+ly""")
# A noun or two that say what a comment stands next to, as in "this retry loop".
_NOUNS = (r"(?:(?!(?:to|for|from|with|without|because|since|so|but|and|or|which|that|who|when|while|if|unless|as|in|on|at|by|of|after|"
          r"before|until|is|was|are|were|has|have|had|do|does|did|can|could|should|must|will|would|may|instead|using|via|through|into|"
          r"than|not|no|only|just|\w+ing|\w+ed)\b)[\w'-]+)")
_SMALL_WORD = re.compile(rf"(?:{_SMALL_WORDS}|{THING})(?:\s*:)?\s+", re.I)
_THIS_WAS = re.compile(rf"(?:this|these|that)\s+(?:{_NOUNS}\s+){{1,3}}(?:was|were|(?:has|have)\s+been)\s+(?:\w+ly\s+)*", re.I)
_UZBEK_LEAD = re.compile(uzbek.LEAD, re.I)
# "Please note that ...", "As of today, ...", "However, ..."
_INTRO = re.compile(r"(?:(?:(?:please\s+)?(?:note|be\s+(?:aware|advised|warned)|keep\s+in\s+mind|remember)(?:\s+that|\s*[:,])|"
                    r"(?:so\s+far|to\s+date|until\s+now|as\s+of\s+(?:now|today|\d[\w./-]*)|at\s+(?:this|the)\s+(?:stage|time|point|moment)(?:\s+of\s+writing)?|"
                    r"however|also|and|but|so|yet)\s*,?)\s+)+", re.I)
_SUBJECT = re.compile(r"(?:the|these|those|its|our|my|all|any|some|most)\s+(?:(?!(?:that|which|who|whose|if|when|while|where|until|unless|because|since|as|so|for|to)\b)"
                      r"[\w'-]+\s+){1,4}", re.I)

# "Made with NAME" is as clear as "made by NAME".
_MADE = r"(?:(?:auto|co|re|vibe|pair)[\s-]?)?" + _any("""generated created written rewritten authored produced built made coded
    programmed implemented developed refactored drafted composed suggested assisted powered scaffolded bootstrapped prototyped
    translated debugged fixed edited reviewed polished improved optimi[sz]ed proofread reworked cleaned_up outlined sketched
    styled laid_out put_together thrown_together hacked_together cobbled_together whipped_up cooked_up one_?shotted ghostwritten
    gen gen'?d auto_?completed tab_?completed""")
# "Tested with NAME" can be about what the program works with, so these only count in front of "by".
_WORKED = r"(?:auto[\s-]?)?" + _any("""done performed conducted carried_out added changed modified updated revised corrected checked verified tested
    decided recorded documented designed prepared planned finished finali[sz]ed completed downloaded copied saved converted ported
    filled committed proposed summari[sz]ed analy[sz]ed formatted simplified restructured commented maintained bumped audited
    contributed automated migrated annotated found spotted caught discovered noticed diagnosed explained recommended advised
    approved extended expanded reorgani[sz]ed reordered split merged renamed replaced removed deleted moved extracted tuned
    tweaked adjusted adapted cleaned tidied shortened hardened validated confirmed double_?checked cross_?checked researched
    resolved solved patched thought_up vetted signed_off managed hallucinated""")
_WROTE = _any("""wrote gave_me gave_us (?:auto_?)?completed made built created generated coded developed did produced drafted translated refactored fixed designed
    implemented suggested""")
# What is said about somebody who works on what is already there.
_CHANGED = _any("""rewrote reworked restructured reorgani[sz]ed optimi[sz]ed simplified cleaned_up cleaned corrected debugged reviewed
    checked proofread added changed updated modified moved renamed split merged removed deleted replaced converted ported improved
    polished extended expanded documented commented tested verified validated confirmed found spotted caught noticed identified
    migrated discovered diagnosed solved resolved patched tweaked adjusted tuned shortened recommended proposed advised explained
    figured_out worked_out worked_on came_up_with put_together thought_of set_up one_?shotted hallucinated broke messed_up""")

# "Written on 2026-01-02 at about 10:30 (UTC+5), mostly by ..."
_WHEN = (r":?(?:[\s,|]+(?:\(?\d[\w:./+-]*%?\)?|\(?(?:utc|gmt)[\d+:.-]*\)?|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
         r"[a-z]*\.?|on|at|in|and|from|to(?!\s+(?-i:[A-Z]))|until|about|around|the|same|day|date|time|early|late|morning|afternoon|evening|night|"
         r"today|entirely|completely|fully|mostly|mainly|largely|partly|partially|part|initially|originally|automatically|"
         r"quickly|solely|jointly|together|collaboration|cooperation|partnership|"
         r"(?:in)?to\s+(?-i:[A-Z])\w+|with\s+(?:love|:heart:|[\u2764\u2665]\ufe0f?)))*,?")
_A = r"(?:(?:an?|the|my|our)\s+)?"
_HELP = r"(?:(?:the|some|(?:a\s+)?lots?\s+of|a\s+(?:little|bit\s+of)|much)\s+)?(?:help|assistance|aid|support|use)\s+(?:of|from|by)\s+"
_TO = rf"(?:\s*:)?(?:\s*\|)?\s+(?:{_HELP})?{_A}"  # "by NAME", "by: NAME", or in two cells of a table
_WITH = r"(?:with|w/|using|via|through|by\s+means\s+of)"
_MARKUP = rf"(?:[{EMOJI}]+\s*)?(?:[\[`*\"'@]\s*)*"
_THIS = (rf"(?:(?:(?:most|all|some|half|parts?|the\s+(?:whole|entire|first|initial))\s+(?:of\s+)?)*"
         rf"(?:this|it|that|these|those|the(?=\s+{THING}\b))|everything)(?:\s+(?:whole|entire|{THING})\b)*")


_EMPHASIS = re.compile(r"(?<![/*])\*+(?![*/])|`+|~~+|(?<!\w)_+|_+(?!\w)")  # but not the end of a comment


def plain(line: str) -> str:
    """The line with spaces in place of bold, italics and the like, so that "**Author:** NAME" reads as "Author: NAME"."""
    return _EMPHASIS.sub(lambda m: " " * len(m.group()), line)


def _before(*patterns: str) -> "re.Pattern[str]":
    """The patterns, right in front of a name."""
    return re.compile(rf"(?<![\w-])(?:{'|'.join(patterns)}){_MARKUP}$", re.I)


# Credits wherever they are
_CREDITED = _before(
    rf"{_MADE}{_WHEN}\s+(?:by|{_WITH}){_TO}",
    rf"{_WORKED}{_WHEN}\s+by{_TO}",
    rf"(?:{_MADE}|{_WORKED})(?<!assisted)(?:\s+[\w'-]+){{1,5}}\s+with\s+{_HELP}{_A}",  # refactored the parser with help from
    rf"{_MADE}\s+from\s+(?:[\w'-]+\s+){{1,3}}?{_WITH}\s+",  # generated from prompt 17 with
    rf"{_WROTE}\s+{_THIS}(?:\s+(?:together|mostly|entirely|over|in|on|during|an?|the|one|two|three|\d+|(?:week(?:end)?|evening|night|day|"
    rf"month|hour|minute|afternoon|morning)s?))*\s+{_WITH}{_TO}",  # I wrote this script with
    rf"(?:got|took|stole|grabbed)\s+{_THIS}\s+from\s+", r"courtesy\s+of\s+",
    rf"(?:copied|(?:copy[\s/-]*)?paste[ds]?|copypasta|taken|adapted|borrowed|lifted|stolen|snatched|nicked|ripped)"
    rf"(?:\s+(?:straight|verbatim|\w+ly))*\s+(?:from|out\s+of)\s+{_A}(?:{THING}\s+(?:by|from|of)\s+)?",
    r"@?(?:authors?|(?:ai|llm|model)[\s-](?:assistants?|tools?|agents?|used)(?:\s+used)?|tools\s+used)\s*[:|]?\s+",
    rf"(?:{_MADE}|{_WORKED})[-_]by\s*:\s*|(?:generated|written|created|coded)\s*:\s*",
    r"@(?:generator|creator|credits?|contributor|maintainer|copyright|source)\s*:?\s+",
    r"authors?\s+(?:(?:has|have|also|only)\s+)*used\s+",
    uzbek.LABEL)
_THANKED = _before(
    r"(?:thanks|thank\s+you|thx|kudos|props|credits?|shout[\s-]?out|blame)(?:\s+(?:also|goes|go))*(?:\s*[,:]?\s+to|\s*[,:])?\s+")
_CLOSED = r"(?=\s*(?:$|[.!?;,)]|--+>|\*+/|\"\"\"|'''|-?#[}>]|-\}|=#|(?:--)?\}\}|\]=*\]|%>))"  # the end of a sentence or of a comment
_FOR_WHAT = re.compile(rf"\s+for(?:\s+[\w'-]+){{1,5}}{_CLOSED}", re.I)
_ASKED = _before(rf"(?:asked|used|prompted|had|got)\s+{_A}")
_FOR_THIS = re.compile(rf"\s+(?:for|(?:to\s+)?[\w-]+(?:\s+[\w-]+){{0,2}}?)\s+{_THIS}", re.I)  # asked NAME to write this
_TO_MAKE = re.compile(r"\s+to\s+(?:help\s+)?(?:write|generate|create|make|build|code|implement|improve|polish|edit|translate|refactor|"
                      r"debug|draft|document|fix|format|proofread|summari[sz]e|rewrite)\b", re.I)
_LIKEWISE = r"\s+(?:(?:has|have|had|also|just|then|later|already|kindly|automatically)\s+)*"
_HELPED_ME = r"helped(?:\s+(?:me|us|out|a\s+lot))*(?:\s+(?:to\s+)?[\w-]+(?:\s+up)?)?"
_IT_WROTE = re.compile(rf"{_LIKEWISE}(?:{_WROTE}|{_CHANGED}|written|{_HELPED_ME}(?:\s+the\s+[\w-]+\s+of)?)\s+{_THIS}"
                       rf"(?:(?:\s+{_NOUNS}){{1,3}}{_CLOSED})?", re.I)
_IT_WROTE_ALL = re.compile(rf"(?:\s+(?:sessions?|(?:sub-?)?agents?))?\s+(?:(?:has|have)\s+)?(?:{_WROTE}|written|reviewed|checked)"
                           r"(?:\s+and\s+[\w-]+)?\s+(?:every|all|most\s+of|both)\b", re.I)
# "NAME was used to write this module", but not what a program uses it for
_WAS_USED = re.compile(rf"\s+(?:(?:was|were)|(?:has|have)\s+been)\s+(?:\w+ly\s+|also\s+)?(?:used|asked|prompted|consulted)\b"
                       rf"(?:\s+(?:to|for|in|while|when)\s+[\w-]+(?:\s+up)?\s+{_THIS})?", re.I)
_SLOP = re.compile(r"\s+(?:slop|code|stuff)\b(?!\s+(?:review|gen|edit|complet|assist)\w*)", re.I)
_SHARE = _before(r"everything(?:\s+[\w'-]+){0,4}\s+(?:is|was)\s+", rf"\d+\s*%\s+of\s+{_THIS}\s+(?:is|was|are|were)\s+", rf"{_THIS}\s+(?:is|was|are|were)\s+(?:(?:\d+\s*%|all|pure|just|half|\w+ly)\s+)+")
_WHAT_IT_SAID = _before(r"what\s+")
_CAME_UP = re.compile(r"\s+(?:came\s+up\s+with|gave\s+(?:me|us)|told\s+(?:me|us)|suggested|wrote|made|produced|generated|said)\b", re.I)
_IN_GENERAL = re.compile(r"(?:llms?|(?:large\s+)?language\s+models?|chat\s?bots?)(?:\s+(?:agents?|tools?|models?))?", re.I)
_NOT = re.compile(r"(?:\b(?:not|never|no|without)|n['\u2019]t)\s+(?:\w+\s+){0,2}$", re.I)
# "All code in this repository is generated by NAME" is about the project all the same.
_ALL_OF_IT = re.compile(rf"\b(?:this|these|all(?:\s+(?:the|of\s+the))?)\s+{THING}(?:\s+(?:in|of)\s+this\s+{THING})?\s+(?:is|are)\s+(?:\w+ly\s+)?$", re.I)
_IS_DONE = re.compile(r"\b(?:is|are|be|being|gets?|can|will|should|to)\s+(?:\w+ly\s+)?$", re.I)  # what a program does

# Credits only when the sentence says nothing else
_BARE = _before(
    rf"(?:by|from|via){_TO}",
    r"(?:sources?|origin|generator|maintainer|contributors?|creator|code|script|tests?|docstrings?|comments?|docs|"
    r"translations?|designs?|logo|icons?|images?|pictures?|photos?|graphics|illustrations?|artwork|refactor(?:ing)?|implementation|review)\s*:\s*",
    rf"(?:with|using)\s+{_HELP}{_A}",
    r"in\s+(?:collaboration|cooperation|partnership)\s+with\s+",
    r"pair[\s-]programm(?:ed|ing)\s+with\s+",
    rf"(?:(?:comes?|came)\s+)?(?:straight\s+)?(?:from|out\s+of)\s+{_A}",
    rf"(?:(?:got|had|some|with|a\s+(?:little|bit\s+of|lot\s+of))\s+)*help\s+(?:from|by|of)\s+{_A}",
    rf"based\s+on\s+{_A}(?:(?:{THING}|output|advice|feedback|hints?)\s+(?:(?:of|from|by)\s+)?)?",
    r"(?:made\s+possible\s+by|brought\s+to\s+(?:you|life)\s+by)\s+",
    rf"(?:(?:result|outcome|product|output)\s+of\s+)?{_A}(?:long\s+)?(?:conversation|chat|session|discussion|brainstorm(?:ing)?|"
    rf"work(?:ed|ing)?|pair(?:ed|ing)(?:\s+session)?)\s+with\s+",
    rf"(?:{_MADE}|exported|downloaded)\s+(?:in|inside|during|from)\s+{_A}",
    uzbek.SOURCE)
_WITH_ITS = _before(rf"with\s+{_A}")
_MADE_BY_IT = re.compile(rf"(?:[\s-]+(?:generated|assisted|written|authored|made|created|coded|built|produced|suggested|translated)"
                         rf"(?:\s+{THING}\b){{0,3}})(?=\s*(?:$|[^\w\s-]|--+>|-\s|(?:by|with|using|via|and|please|do\s+not|that|which)\b))", re.I)
_ITS_ANSWER = re.compile(
    r"(?:['\u2019]s)?\s+(?:answers?|solutions?|ideas?|snippets?|suggestions?|fix(?:es)?|rewrite|refactor(?:ing)?)\b|"
    r"['\u2019]s\s+(?:code|version|implementation|work|attempt|take|approach|draft|refactor(?:ing)?|edits?|advice|recommendations?)\b"
    rf"(?:\s+(?:of|on|at|for)\s+[\w-]+{_CLOSED})?", re.I)

_FROM_ITS = _before(r"(?:based\s+on|(?:taken|adapted|copied|borrowed)\s+from|from|(?:as\s+)?per|after|following)\s+")
_PART = _before(r"(?:begin(?:ning)?|start|end)\s+of\s+")
_CODE = r"\s+(?:generated\s+)?(?:code|section|part|block|snippet|stuff)"
_CODE_ENDS = re.compile(rf"{_CODE}\b(?=\s*(?:$|[^\w\s]))", re.I)
_STARTS_HERE = re.compile(rf"(?:{_CODE})?\s+(?:starts?|begins?|ends?|stops?|from|until)\s+(?:from\s+|until\s+)?here\b", re.I)

# The same for a name that is also an everyday word or a company
_GENERATED = _before(rf"(?:auto[\s-]?)?(?:generated|suggested|vibe[\s-]?coded){_WHEN}\s+(?:by|{_WITH}){_TO}")
_MADE_WITH = _before(rf"{_MADE}{_WHEN}\s+{_WITH}{_TO}")
_BUILT_WITH = _before(rf"(?:built|made|coded|written|developed){_WHEN}\s+{_WITH}\s+")  # "created using cursor" is about a query

_ITS_HELP = re.compile(r"(?:['\u2019]s\s+(?:help|assistance|aid|support)|\s+(?:help|assistance))\b", re.I)
_OWNER = re.compile(r"['\u2019]s\b(?!\s+(?:\w+\s+)?(?:sessions?|(?:sub-?)?agents?|passe?s?|runs?|reviews?|answers?|suggestions?)\b)", re.I)
# "Saved by the NAME client" is about a part of a program, and "written with NAME in mind" about its reader.
_NOT_ITSELF = re.compile(
    r"\s+in\s+mind\b|[\s-]+(?:\w+[\s-]+)?(?:handlers?|clients?|servers?|mcp|adapters?|providers?|parsers?|wrappers?|sdk|backends?|"
    r"services?|integrations?|exporters?|importers?|loaders?|runners?|proxy|endpoints?|callbacks?|converters?|connectors?|"
    r"detectors?|formatters?|requests?|responses?)\b", re.I)

# What tells the AI tool from a person or a thing with the same name.
_IS_A_TOOL = re.compile(r"generat|suggest|assist|anthropic|code|opus|sonnet|haiku|fable|\bai\b|agent|vibe|prompt|past|\u0433\u0435\u043d\u0435\u0440\u0430\u0446", re.I)
_TOOL_FOLLOWS = re.compile(r"\s*\((?:an?\s+)?(?:ai|llm|workflow|sub-?agent|anthropic)\b|\s+(?:sessions?|(?:sub-?)?agents?|passe?s?|runs?|"
                           r"reviews?|reviewers?|chats?)\b", re.I)

_SURNAME = re.compile(r"\b(?-i:[A-Z])[\w-]+,\s+$", re.I)
_ONLY_COMPARED = re.compile(rf"\b(?:not|no|without|except|excluding|instead\s+of|(?:un)?like|than|from|to|e\.?\s?g\.?|i\.?\s?e\.?|such\s+as|versus|vs\.?|"
                            rf"compatible\s+with|(?:not|instead\s+of)\s+(?:by|with|from|using))[\s,:(]+{_MARKUP}$", re.I)
_AND = re.compile(rf"(?:[&+]|\b(?:and|with|va|hamda)|\b(?:i|me|myself),)\s+{_MARKUP}$", re.I)
_ADDRESS = re.compile(r"\s*<[^<>@\s]+@(?!anthropic\.com)", re.I)

# "No human has reviewed it", which the tools add to what they have made. "Nobody has reviewed it" is what people say as well.
_HUMAN = r"(?:human(?:s|\s+(?:beings?|eyes|(?:reviewer|expert|editor|reader|developer|engineer|translator|maintainer|programmer)s?))?|persons?|people)"
_A_HUMAN = rf"(?:(?:an?|any|the|another|one|actual|real|living|single|other|qualified)\s+){{0,3}}{_HUMAN}"
_CHECKED = _any("""reviewed checked verified validated proofread read(?!\\s+(?:access|permissions?|rights?)) edited corrected approved audited inspected
    examined vetted tested confirmed seen touched written double_?checked cross_?checked looked_(?:at|over|through|into) gone_(?:over|through)
    signed_off(?:_on)?""")
_SO_FAR = r"(?:(?:yet|ever|even|also|still|so\s+far|\w+ly)\s+){0,2}"
_CHECKS = rf"{_CHECKED}(?:(?:\s*,\s*(?:(?:and|or|nor)\s+)?|\s+(?:and|or|nor)\s+|/){_SO_FAR}{_CHECKED}){{0,3}}"
_ALL_THIS = (rf"(?:(?:any(?:thing)?|a\s+(?:single\s+)?(?:line|word|part|bit))\s+(?:of|in)\s+)?(?:them|{_THIS})"
             rf"(?:\s+(?:in|of|on)\s+(?:this|the|these)\s+{THING}\b)?")
_HAS_NOT = r"(?:has|have|had|is|are|was|were)(?:n['\u2019]t|\s+not|\s+never)"
_REVIEW = r"human\s+(?:review|oversight|check(?:ing|s)?|verification|validation|proofreading|editing|approval|sign[\s-]?off)"
NO_HUMAN = "(?:(?:" + "|".join((
    rf"(?:no|zero|not\s+(?:a|one)(?:\s+single)?)\s+(?:(?:actual|real|living|single|other)\s+)?{_HUMAN}\s+(?:(?:has|have|had)\s+)?{_SO_FAR}"
    rf"(?:{_CHECKS}|wrote)(?:\s+{_ALL_THIS})?",
    rf"(?:(?:(?:it|this|they|these|which)\s+)?{_HAS_NOT}|not|never)\s+{_SO_FAR}(?:been\s+)?{_SO_FAR}(?:{_CHECKS}\s+by\s+{_A_HUMAN}|human[\s-]+{_CHECKED})",
    rf"(?:(?:has|have|is|are)\s+)?(?:yet|still)\s+to\s+be\s+{_SO_FAR}{_CHECKS}\s+by\s+{_A_HUMAN}",
    rf"(?:un(?:reviewed|checked|verified|edited|validated|tested)\s+by\s+{_A_HUMAN}|{_CHECKS}\s+by\s+no\s+{_HUMAN})",
    rf"(?:an?\s+|any\s+)?humans?\s+(?:has|have|had)(?:n['\u2019]t|\s+not|\s+never)\s+{_SO_FAR}{_CHECKS}(?:\s+{_ALL_THIS})?",
    rf"no\s+{_REVIEW}\s+(?:(?:has|have|was|were)\s+(?:\w+ly\s+)?(?:been\s+)?(?:done|performed|carried\s+out|conducted|made)|(?:took|has\s+taken)\s+place)",
    rf"without\s+(?:any\s+)?{_REVIEW}")) + (
    r")(?:\s+(?:yet|so\s+far|at\s+all|for\s+(?:accuracy|errors?|correctness|quality|mistakes|bugs|completeness)|"
    r"before\s+(?:publication|publishing|release|merging|submission|use)|at\s+(?:this|the)\s+(?:stage|time|point|moment)(?:\s+of\s+writing)?))*|") + (
    uzbek.NO_HUMAN + ")")
# Next to a credit, words that do not say who has not looked at it are about the same thing.
_NOBODY = (rf"(?:(?:nobody|no[\s-]one)\s+(?:has\s+)?{_SO_FAR}{_CHECKS}(?:\s+{_ALL_THIS})?|un(?:reviewed|checked|verified|edited)|"
           rf"(?:(?:(?:it|this)\s+)?{_HAS_NOT}|not)\s+{_SO_FAR}(?:been\s+)?(?:reviewed|checked|verified|edited)(?!\s+(?:by|for|against|with|in|on)\b))(?:\s+yet)?")

# Words that may follow the tool's name without carrying information of their own.
_AI = (r"(?:claude|chatgpt|gpt|gemini|grok|sonnet|opus|haiku|codex|cursor|copilot|deepseek|qwen|llama|mistral)[\w.-]*|an?|the|ai|"
       r"llm|cli|code|assistant|model|tool|agent|sub-?agent|coding|workflow|anthropic|openai|google|xai|microsoft|github|jetbrains")
_TRIVIAL = re.compile(
    rf"https?://[^\s)]+|<[^>\n]*>|v?\d[\w:./+-]*|(?:(?:and|but|so|yet|though|although)\s+)?(?:{NO_HUMAN}|{_NOBODY})(?!\w)|"
    rf"(?:{_AI}|by|from|on|at|in|as|of|and|about|around|version|ver|edited|"
    r"do\s+not\s+edit|don't\s+edit|manually|content|file|text|document|summary|sessions?|passe?s?|prompts?|chats?|minutes?|hours?|days?|"
    r"outputs?|answers?|suggestions?|here|below|above|this|that|one|it|for\s+(?:me|us)|itself|alone|again|too|lol|\w+ly|"
    r"jan\w*|feb\w*|mar(?:ch)?|apr\w*|may|june?|july?|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*|utc|gmt|am|pm|"
    rf"{uzbek.TRIVIAL})\b|[\s\[\](){{}}>`*\"'_,:;=~|#@+\-\u2013\u2014\u2018\u2019\u201c\u201d\u00ab\u00bb{EMOJI}]+", re.I)
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_ONLY_WHO = re.compile(  # a month without a day can be somebody's name
    rf"(?:{NO_HUMAN}|{_NOBODY})(?!\w)|\d+\.?\s+{_MONTH}(?!\w)|{_MONTH}\s+\d+|<[^>\n]*>|v?\d[\w:./+-]*|"
    rf"(?:{_AI}|{_MADE}|{_WORKED}|{_WROTE}|{_WITH}|(?:co-?)?(?:author|drafter|reviewer|checker|creator|editor|writer|translator|maintainer|contributor|"
    r"generator|developer|tester|verifier|annotator)s?|credits?|thanks|by|from|of|and|or|to|on|at|in|as|about|then|also|both|help|assistance|aid|support|"
    rf"used|asked|we|i|utc|gmt|am|pm|{uzbek.WHO})(?![\w-])|[\W_]+", re.I)
_ABOUT_AI = re.compile(rf"(?:(?:{_AI}|v?\d[\w.-]*)\b|[\s,;:/])+", re.I)


@dataclass(frozen=True)
class Phrase:
    """The words that credit a tool, with its name."""
    start: int
    end: int
    anywhere: bool = True  # False when it is only a credit if the sentence says nothing else
    adjective: bool = False  # "NAME-generated", which can also be what a text is about
    sure: bool = True


def is_topic(name: str) -> bool:
    """Whether a name stands for such tools in general, as in "embeddings generated by LLMs"."""
    return _IN_GENERAL.fullmatch(name) is not None


def is_denied(line: str, start: int) -> bool:
    """Whether the words in front of a credit turn it around: "not written by NAME"."""
    return _NOT.search(line, max(start - 40, 0), start) is not None


def in_brackets(line: str, phrase: Phrase) -> Optional[tuple[int, int]]:
    """The brackets around a credit, when there is nothing else in them: "Sorts the rows (by NAME)"."""
    opening, closing = line.rfind("(", 0, phrase.start), line.find(")", phrase.end)
    if opening < 0 or closing < 0 or not leads(line, opening + 1, phrase.start) or not is_trivial(line[phrase.end:closing]):
        return None
    while opening and line[opening - 1] in " \t":
        opening -= 1
    return opening, closing + 1


def leads(line: str, start: int, end: int) -> bool:
    """Whether the words in front of a credit say nothing worth keeping, as in "Most of this file was written by"."""
    while start < end and line[start] in " \t":
        start += 1
    intro = _INTRO.match(line, start, end)
    start = intro.end() if intro else start
    if _UZBEK_LEAD.fullmatch(line, start, end):
        return True
    while start < end:
        if _THIS_WAS.fullmatch(line, start, end):
            return True
        word = _SMALL_WORD.match(line, start, end)
        if not word:
            return False
        start = word.end()
    return True


def has_subject(line: str, start: int, end: int) -> bool:
    """Whether the words in front of a statement are what it is about, as in "The labels have not been checked by a human"."""
    return _SUBJECT.fullmatch(line, start, end) is not None


_LAST_WORD = re.compile(r"[\s-]+\w+\s*(?:$|[.!)\]])")
_ALL_OF_THEM = re.compile(r"\b(?:is|are|was|were)\s+(?:all\s+|\w+ly\s+)*$|!\[$", re.I)


def says_so(line: str, start: int, end: int) -> bool:
    """Whether "AI-generated" is what a sentence says, and not what it is about: "The images are AI generated."."""
    return _ALL_OF_THEM.search(line, 0, start) is not None and _LAST_WORD.match(line, end) is not None


def is_trivial(text: str) -> bool:
    """Whether the rest of a credit says nothing worth keeping."""
    pos = 0
    while pos < len(text):
        m = _TRIVIAL.match(text, pos)
        if not m:
            return False
        pos = m.end()
    return True


def only_says_who(text: str) -> bool:
    """Whether a credit without its names says nothing else: "written by ... with help from ...", but not "reviewers: Ann and"."""
    pos = 0
    while pos < len(text):
        m = _ONLY_WHO.match(text, pos)
        if not m:
            return False
        pos = m.end()
    return True


def is_tool(phrase: str, after: str = "") -> bool:
    """Whether the words around a name that is also a person's name show that the tool is meant."""
    return bool(_IS_A_TOOL.search(phrase) or _TOOL_FOLLOWS.match(after))


def is_person(after: str) -> bool:
    """Whether a first name is followed by the address of somebody who is not a tool."""
    return _ADDRESS.match(after) is not None


def is_beside_the_point(line: str, start: int, end: int) -> bool:
    """Whether a comment only compares something with a tool, says that it was not used, or names a person: "Smith, Claude"."""
    credit = phrase(line, start, end)
    if credit:
        return is_denied(line, credit.start)
    return _SURNAME.search(line, 0, start) is not None or _ONLY_COMPARED.search(line, max(start - 40, 0), start) is not None


def comes_last(line: str, start: int) -> bool:
    """Whether a name ends a list of names, as in "Ann and NAME"."""
    return _AND.search(line, max(start - 20, 0), start) is not None


def phrase(line: str, start: int, end: int, everyday_word: bool = False) -> Optional[Phrase]:
    """The words around a name that say who made something: "generated by NAME", "NAME wrote this", "NAME yaratgan".

    A name that is also an everyday word needs clearer wording: "generated by", or "built with" and a capital letter.
    """
    far = max(start - _FAR, 0)
    its_help = _ITS_HELP.match(line, end)
    if its_help:  # written with NAME's help
        end = its_help.end()
    elif _NOT_ITSELF.match(line, end):
        return None
    if everyday_word:
        capital = line[start:start + 1].isupper() or not line[start:end].isalpha()  # "v0" has no capital form
        m = _GENERATED.search(line, far, start) or (capital and _MADE_WITH.search(line, far, start))
        if m:
            return Phrase(m.start(), end)
        m = _BUILT_WITH.search(line, far, start)
        if m:
            return Phrase(m.start(), end, anywhere=False, sure=False)
        return _uzbek(line, start, end, uzbek.GENERATED) or (_uzbek(line, start, end, uzbek.HELPED) if capital else None)

    if _OWNER.match(line, end):  # "created by NAME's exporter" is about the exporter
        m, before = _ITS_ANSWER.match(line, end), _FROM_ITS.search(line, far, start)
        return Phrase(before.start() if before else start, m.end(), anywhere=False) if m else None
    m = _THANKED.search(line, far, start)
    if m:
        what = _FOR_WHAT.match(line, end)
        return Phrase(m.start(), what.end() if what else end)
    m = _ASKED.search(line, far, start)
    this = m and _FOR_THIS.match(line, end)
    if this:
        return Phrase(m.start(), this.end())
    make = m and _TO_MAKE.match(line, end)
    if make:
        return Phrase(m.start(), make.end(), sure=False)  # or it is what a study did
    m = _CREDITED.search(line, far, start)
    if m:
        if _IS_DONE.search(line, far, m.start()):
            return Phrase(m.start(), end, anywhere=_ALL_OF_IT.search(line, far, m.start()) is not None, sure=False)
        return Phrase(m.start(), end)
    m = _IT_WROTE.match(line, end)
    if m:
        return Phrase(start, m.end(), anywhere=not m.group().lower().endswith(" it"))
    m = _IT_WROTE_ALL.match(line, end) or _WAS_USED.match(line, end)
    if m:
        return Phrase(start, m.end(), sure=False)
    m, slop = _SHARE.search(line, far, start), _SLOP.match(line, end)
    if m:
        return Phrase(m.start(), slop.end() if slop else end, sure=False)
    if slop:
        return Phrase(start, slop.end(), anywhere=False)  # AI slop
    m = _WHAT_IT_SAID.search(line, far, start)
    said = m and _CAME_UP.match(line, end)
    if said:
        return Phrase(m.start(), said.end(), anywhere=False)
    found = _uzbek(line, start, end, uzbek.MADE)
    if found:
        return found
    m = _BARE.search(line, far, start) or (its_help and _WITH_ITS.search(line, far, start))
    if m:
        its = _ITS_ANSWER.match(line, end)
        return Phrase(m.start(), its.end() if its else end, anywhere=False)
    m = _MADE_BY_IT.match(line, end)
    if m:
        return Phrase(start, m.end(), anywhere=False, adjective=True)
    m = _STARTS_HERE.match(line, end)
    if m:
        return Phrase(start, m.end(), anywhere=False)
    m = _PART.search(line, far, start)
    its_code = m and _CODE_ENDS.match(line, end - 5 if line[start:end].lower().endswith(" code") else end)
    if its_code:
        return Phrase(m.start(), its_code.end(), anywhere=False)
    m, before = _ITS_ANSWER.match(line, end) or uzbek.ALONE.match(line, end), _FROM_ITS.search(line, far, start)
    return Phrase(before.start() if before else start, m.end(), anywhere=False) if m else None


def _uzbek(line: str, start: int, end: int, tail: "re.Pattern[str]") -> Optional[Phrase]:
    m = tail.match(line, end)
    if not m:
        return None
    while start and line[start - 1] in "[`*\"'@":
        start -= 1
    return Phrase(start, m.end())


# Taking the tool out of a sentence

# "The summary is generated by ..." tells what a program does, not who made it.
_PAST = r"(?<![\w-])(?<!\bis )(?<!\bare )(?<!\bbe )(?<!\bbeing )"
_BY = (rf"(?:{_PAST}(?:{_MADE}|{_WORKED}){_WHEN}[\s*_,|]+|\d{{4}}-\d\d-\d\d[^;|]{{0,60}}?[\s,)]+|^[\W_]*)"
       r"(?P<by>by)\b(?P<gap>[\s*_`\"'|:]+)")
_FILLER = (r"(?:(?:an?|the|one|long|short|single|big|quick|two|three|four|five|several|separate|independent|different|blind|new|fresh|first|second|third|"
           r"fourth|fifth|another|other|same|single|main|later|earlier|parallel|our|my|their)\s+){1,4}")
_SOMEONE = r"[^.;|()]{1,120}\((?:[^.;()]{0,60}[\s,])?"  # "the lead (", "a second pass (a session of the assistant, "
_OTHERS = r"(?P<others>[^.;:|()]{1,80}?)(?P<and>\s*,?\s+(?:and|&)\s+|\s*,\s+)"  # "Ann, Bob and "

_DIRECT = re.compile(rf"{_BY}(?P<filler>{_FILLER})?{_MARKUP}$", re.I)
_INSIDE = re.compile(rf"{_BY}{_SOMEONE}{_MARKUP}$", re.I)
_AMONG = re.compile(rf"{_BY}{_OTHERS}{_MARKUP}$", re.I)
_HELPED = re.compile(rf"{_PAST}{_MADE}{_WHEN}[\s,]+{_WITH}\s+(?:{_FILLER}|{_SOMEONE})?{_MARKUP}$", re.I)
_WITH_SEVERAL = re.compile(rf"{_PAST}{_MADE}{_WHEN}[\s,]+{_WITH}\s+{_OTHERS}{_MARKUP}$", re.I)
_FIELD = re.compile(
    r"(?:(?:(?<![a-z])by|(?<![a-z])(?:created|generated|made|written)by|(?<![a-z])generator)[\"'*_`]*\s*(?:content\s*=|[:=|])"
    r"|(?<![a-z])(?:who(?:,?\s+(?:and\s+)?when)?|(?:co-?)?(?:authors?|drafters?|reviewers?|checkers?))\W{0,3}(?:[:|]\**|\.\*+)"
    r"|(?<![a-z-])writers?(?![a-z])[^.;:|]{0,40}[:=]"
    rf"|(?<![a-z-])(?:(?:co-?)?(?:authors?|drafters?|reviewers?|contributors?|maintainers?)|credits?|__credits__|{uzbek.PEOPLE}\w*)(?![a-z])[^.;:|]{{0,40}}[:=|({{\[])"
    rf"[\s\"'*_`|{{\[]*(?:(?:name|content)[\"']?\s*[:=]\s*[\"']?)?(?P<others>[^.;|]{{0,80}}?(?:[(,&+]|\b(?:and|with|va)\b)\s*)?(?:{_FILLER})?{_MARKUP}$", re.I)

_LEFT_OUT = re.compile(r"\b(?:not|no|never|without|except|excludes?|excluding|unlike|instead)\b", re.I)  # "(not NAME)"
_THE_AI = re.compile(rf"(?:\]\([^()\s]*\))?(?:\s*\({_ABOUT_AI.pattern}\))?", re.I)
_ALSO_AI = re.compile(r"(?:\s*,\s+(?:an?\s+|the\s+)?ai(?:\s+coding)?\s+(?:assistant|agent|tool))?", re.I)
_NOUN = re.compile(r"\s+(?=(?:sessions?|(?:sub-?)?agents?|pass(?:es)?|runs?|workflows?|steps?|instances?|chats?)\b)", re.I)
_WHO_IT_WAS = re.compile(r"\s*,\s+(?=(?:the|an?|its|our|my)\b)", re.I)
_SOMEBODY = r"(?-i:[A-Z@][\w.-]*(?:\s+[A-Z][\w.-]*)*|(?:the|an?|my|our|two|three|some|other)\s+[\w-]+|me|myself|others)\b"
_AND_SOMEBODY = re.compile(rf"\s*,?\s+(?:and|&)\s+(?={_SOMEBODY})|\s*,\s+(?={_SOMEBODY}(?:\s*,\s+{_SOMEBODY})*\s*,?\s+(?:and|&)\s+{_SOMEBODY})", re.I)
_SEPARATOR = re.compile(r"\s*[,;]\s+(?=[^\s)])")
JOINS = rf"(?:and|or|nor|&|\+|{uzbek.words('va', 'yoki', 'hamda')})"  # the last name of a list to the others
_ANYBODY = rf"(?:[*_`~\"'\[]+\w[\w.-]*|(?-i:The|An?|My|Our)\s+[\w-]+|{_SOMEBODY})(?:[*_`~\"'\]]+(?:\([^()\s]*\))?)?"  # also **Ann** and [Ann](ADDRESS)
_LAST_ONE = re.compile(rf"\s*,?\s+{JOINS}\s+(?={_ANYBODY})", re.I)
_MORE_OF_THEM = re.compile(rf"\s*,\s+(?={_ANYBODY}(?:\s*,\s+{_ANYBODY})*\s*,?\s+{JOINS}\s+{_ANYBODY})", re.I)
_ONE_MORE = re.compile(rf"\s*,\s+(?={_ANYBODY})", re.I)
_AFTER_A_NAME = re.compile(r"(?<![\w.-])(?-i:[A-Z@][\w.-]*|[*_`~\"'\[]+\w[\w.-]*(?:\s+[A-Z][\w.-]*)*)[*_`~\"'\]]*(?:\([^()\s]*\))?(?P<comma>\s*,\s+)$", re.I)  # not "The files, "
_BEFORE_THE_COMMA = re.compile(r"(?:^|[.!?;:|]|[-*#>]\s)\s*(?:in|on|at|after|before|since|until|during|then|when|once|if|as|while|because|although)\b[^,]*$", re.I)
_JOINED_TO_A_NAME = re.compile(rf"(?<![\w.-]){_ANYBODY}(?:(?P<joined>\s+{JOINS}\s+)|\s*,\s+{_ANYBODY}(?P<last>\s*,\s+{JOINS}\s+))$", re.I)
_GOES_ON = re.compile(
    r"\s*(?:$|[.,;:)|\]*]|--+>|\"\"\"|''')|\s+(?:on|at|in|from|for|under|as|with|to|during|after|before|via|using|while|"
    r"when|because|since|which|that|but|and\s+(?:then|later|also|now|not|never|\w+ed|(?:re)?written|(?:re)?built|made|run|sent|put|"
    r"cut|kept)|(?:about|around)\s+\d|\((?!an?\s+ai\b|ai\b|workflow\b))", re.I)


@dataclass(frozen=True)
class Credit:
    """A credit inside a sentence. The cut takes the tool out of it; without one only a person can reword it."""
    start: int
    cut: Optional[tuple[int, int]] = None
    among_others: bool = False  # so a first name is more likely to be that of a person


def in_sentence(line: str, start: int, end: int, following: str = "") -> Optional[Credit]:
    """The credit that a name belongs to, such as "Reviewed on 2026-01-02 by the lead (NAME), after ..."."""
    far = max(start - _FAR, 0)
    if _OWNER.match(line, end) or _NOT_ITSELF.match(line, end):
        return None
    m = _DIRECT.search(line, far, start)
    if m:
        return Credit(m.start(), _cut_direct(line, m, start, end, following))
    m = _INSIDE.search(line, far, start)
    if m and not _LEFT_OUT.search(line, line.rfind("(", 0, start), start):
        return Credit(m.start(), _cut_inside(line, start, end))
    m = _AMONG.search(line, far, start)
    if m and not re.search(r"\b(?:by|with|using|from|which|that|who|when|if)\b", m.group("others"), re.I):
        after = _THE_AI.match(line, end).end()
        if _GOES_ON.match(line, after) or _AND_SOMEBODY.match(line, after):
            return Credit(m.start(), (m.start("and"), after), among_others=True)  # by Ann[, Claude Code] and Bob
    m = _HELPED.search(line, far, start)
    if m:
        return Credit(m.start())
    m = _WITH_SEVERAL.search(line, far, start)
    if m and _GOES_ON.match(line, _THE_AI.match(line, end).end()):
        return Credit(m.start(), among_others=True)
    m = uzbek.AND_BEFORE.search(line, far, start)
    if m and uzbek.MADE.match(line, end):
        return Credit(start, (m.start(), end), among_others=True)  # Ali[ va Claude Code] yaratgan
    m = uzbek.AND_AFTER.match(line, end)
    if m:
        return Credit(start, (start, m.end()), among_others=True)  # [Claude Code va ]Ali yaratgan
    m = _FIELD.search(line, far, start)
    return Credit(m.start(), among_others=m.group("others") is not None) if m else None


# Who did it, without a verb that says so: "the review step (NAME)", "NAME (AI assistant)", "Checked: 2026-01-02, NAME"
_DATE = r"\d{4}-\d\d-\d\d"
_ROLE = r"\b(?:lead|authors?|reviewers?|editors?|drafters?|checkers?|verifiers?|steps?|pass|session|review|workflow)[*_`]*"
_WORK = r"\s+(?:[\w-]+\s+)?(?:sessions?|(?:sub-?)?agents?|pass(?:es)?|runs?|workflows?|instances?|chats?|reviews?|reviewers?)"
# The same for text and comments only, because settings and data look like this too
_NOT_A_CONDITION = r"(?<!\bif )(?<!\bwhen )(?<!\bafter )(?<!\bonce )(?<!\bwhether )(?<!\bthat )(?<!\buntil )"
_IN_PROSE = tuple((re.compile(before + "$", re.I), re.compile(after, re.I)) for before, after in (
    (_NOT_A_CONDITION, rf"{_LIKEWISE}(?:{_WROTE}|{_CHANGED})\s+(?:the|an?|all|most|half|every|both|my|our)\b"),
    (r"\b(?:i|me|myself)\s+(?:and|&|\+)\s+", ""), ("", r"\s+(?:and|&|\+)\s+(?:i|me|myself)\b"),
    (r"\b(?:is|are|was|were)\s+", r"['\u2019]s\s*(?:$|[,.;)])"),
    ("", r"\s+(?:was|is)\s+(?:an?|the|my|our)\s+(?:co-?)?(?:authors?|reviewers?|contributors?)\b"),
    (r"\((?:with|using|w/|and|plus|\+|&)\s+", r"\s*\)"),
    (r"\b(?:comments?|suggestions?|feedback|changes|edits|fix(?:es)?|patch(?:es)?|advice)\s+(?:from|by)\s+", ""),
    ("", r"['\u2019]s\s+(?:changes|edits|fix(?:es)?|refactor(?:ing)?|rewrite|role|part|job|mistakes?|suggestions?|review)\b"),
    ("", r"\s+review\s+(?:comments?|suggestions?|notes?)\b"),
    (r"(?<![\w-])(?:agent|assistant|co-?author|pair|provenance|origin)\s*:\s*", r"\s*(?:$|[,.;)(])"),
    (r"\b(?:my|our)\s+(?:[\w-]+\s+){0,2}(?:project|app|game|site|website|tool|repo|program|script|experiment)\s+(?:with|using|by)\s+", ""),
    (r"\|\s*(?:tests?|code|docs|authors?|reviewers?|reviewed\s+by|written\s+by|review|design)\s*\|\s*", r"\s*\|"),
    (r"(?:generated|written|translated|assisted)\s+(?:[\w-]+\s+){0,3}\(", r"\s*\)"),
))
_ENDS_IN_NOUN = re.compile(r"\s+(?:chat|agent)$", re.I)
_AN_AGENT = r"(?:an?\s+)?(?:[\w-]+\s+)?sub-?agents?\b"
_SIGNED = tuple((re.compile(before + "$", re.I), re.compile(after, re.I)) for before, after in (
    (rf"{_ROLE}\s+\(", r"\s*[),;]"),
    (r"\ban?\s+ai(?:\s+\w+)?\s+assistant\s+\(", r"\s*\)"),
    (rf"{_ROLE},\s+", r"\s*[);.]"),
    (rf"{_DATE}\s*[,;|\u2013\u2014-]\s*", r"\s*(?:$|[(){}\[\]<>;.|])"),
    ("", rf"(?:\s+(?:session|(?:sub-?)?agent))?\s*[,;|\u2013\u2014-]\s*{_DATE}\b(?!\s+\w)"),
    (r"[,(|]\s*(?:an?|the)\s+(?:\w+\s+)?",
     r"\s+(?:[\w-]+\s+)?sub-?agents?(?=\s*(?:$|[,.;:)(|])|\s+(?:of|that|who|which|from|in|on|with|for)\b)"),
))
# The same in words that nobody uses about a person who happens to have the name of a tool
_DID_THE_WORK = tuple((re.compile(before + "$", re.I), re.compile(after, re.I)) for before, after in (
    (r"(?<!\bam )(?<!\bare )(?<!'m )(?<!\bis )", rf"\s*(?:\(|,\s+)(?:(?:an?\s+)?ai(?:\s+coding)?\s+(?:assistant|agent)\b|{_AN_AGENT})"),
    ("", r"\s+\((?:anthropic|openai|anysphere|google|github|microsoft|xai)\s*;"),
    (r"\b(?:with|by|using)\s+(?:an?\s+|the\s+)?ai(?:\s+coding)?\s+assistants?\s*[,:(]\s*", ""),
    (rf"\b(?:\w+ed\s+by|was|were)\s+(?:{_FILLER})?", rf"{_WORK}\b"),  # hashed by a third NAME pass
    (rf"\b{_FILLER}", r"\s+(?:[\w-]+\s+)?(?:pass(?:es)?|reviews?|reviewers?|verifiers?)\b"),
    (r"\b(?:owner|lead|author|editor|user)['\u2019]s\s+", rf"{_WORK}\b"),
    (r"\b(?:delegated|assigned|entrusted)\s+to\s+", ""),
    (r"\(\s*", r"\s+(?:code\s+)?reviews?\s*\)"),
))


def did_the_work(line: str, start: int, end: int, is_a_tool: bool, prose: bool) -> bool:
    """Whether a name is given as that of the one who did the work. Some wordings only count when it cannot be a person's."""
    far = max(start - _FAR, 0)
    noun = _ENDS_IN_NOUN.search(line, start, end)  # "Claude Code chat" is taken for a name as a whole
    ends = (end, noun.start()) if noun else (end,)
    rows = _DID_THE_WORK + (_SIGNED if is_a_tool else ()) + (_IN_PROSE if prose else ())
    return any(before.search(line, far, start) and any(after.match(line, stop) for stop in ends) for before, after in rows)


# Comments about the tool's work, or written for the tool

_ADVICE = r"(?:['\u2019]s\s+(?:suggestions?|advice|recommendations?|answers?|reviews?|feedback|ideas?|hints?|comments?|proposals?))"
_AS = re.compile(r"\s*,?\s+as\s+$", re.I)
_AS_IT_SAID = re.compile(rf"(?:according\s+to|(?:as\s+)?per|following|as\s+(?:{_MADE}|{_WORKED}|pointed\s+out|said)\s+by)\s+{_MARKUP}$", re.I)
_SO = re.compile(rf"{_ADVICE}?[`*\"']*(?:\s*[,:]\s*|\s+)(?=\w)", re.I)
_DID = re.compile(rf"{_LIKEWISE}(?=(?:(?:{_WROTE}|{_CHANGED}|{_HELPED_ME})\s+(?:the|an?|all|some|every|both|two|three|\d+|my|our|your|its|"
                  rf"{_THIS})|(?:suggest|recommend|propos|advis)ed\s+\w+ing)\b)", re.I)
_REMARK = re.compile(rf"\s*:\s+(?=(?:{_MADE}|{_WORKED}|please|do\s+not|don['\u2019]t|never|always|keep)\b)"
                     r"|(?:['\u2019]s)?\s+(?=(?:reviews?|notes?|comments?|suggestions?|explanation|feedback|fix|edit|warning)\s*:)", re.I)
_TAG = re.compile(rf"[\])]\s*:?\s+(?=(?:{_WROTE}|{_CHANGED}|{_MADE}|{_WORKED})\b)", re.I)
_TASK = re.compile(r"\b(?:TODO|FIXME|NOTE|XXX|HACK|BUG|REVIEW|IDEA|WARNING|OPTIMI[SZ]E)\s*(?P<open>[(\[])\s*@?$", re.I)
_WORK_BY = re.compile(rf"(?:{_NOUNS}\s+){{1,4}}(?<!en )(?<!wn )(?<!sent )(?<!read )(?<!use )(?<!access )(?P<by>by)\s+{_MARKUP}$", re.I)
_EDIT = r"(?:edit|chang|touch|modif|remov|delet|rewrit|regenerat|overwrit|refactor|reformat|writ|add|fix|commit|push)\w*"
_ADDRESSED = re.compile(rf"\s*,\s+(?:please|(?:do\s+not|don['\u2019]t|never|always)\s+(?:{_EDIT}|use|run|read|keep)|you|keep|make|leave|use|read)\b", re.I)
_NOTES = tuple((re.compile(before + "$", re.I), re.compile(after, re.I)) for before, after in (
    (r"\b(?:instructions?|notes?|guidance|guidelines?|rules?|hints?|reminders?|message)\s+(?:for|to)\s+", r"\s*(?:$|[:.,(])"),
    (r"\b(?:let|make|have|stop|prevent|allow)\s+", rf"\s+(?:from\s+)?{_EDIT}\b"),
    ("", r"\s+(?:sa(?:ys|id)|thinks|claim(?:s|ed)|insist(?:s|ed)|swears|warn(?:s|ed)|mentioned|agree(?:s|d)|told\s+(?:me|us)|pointed\s+out)\b"),
    ("", rf"\s+(?:should|must|may|can|will|do|does)\s+(?:not|never)\s+{_EDIT}\b"),
    (r"\b(?:begin|start|end)(?:\s+of)?\s+", r"\s*(?:$|[^\w\s])"),
    (r"\b(?:discussed|decided|agreed|talked|spoke|checked|verified|brainstormed)\s+(?:(?:this|it)\s+)?(?:over\s+)?with\s+", ""),
    (r"\b(?:i|me|we)\s+(?:and|&|\+)\s+", ""), ("", r"\s+(?:and|&|\+)\s+(?:i|me|myself)\b"),
    (r"\bprompts?\s+(?:that\s+)?(?:i\s+|we\s+)?(?:given|gave|sent|fed|used|pasted|typed)\s+(?:to|into|in|with|for|on)\s+", ""),
))


def in_comment(line: str, first: int, start: int, end: int) -> Optional[Credit]:
    """What a comment says about the tool's work, given where its sentence starts: "NAME added the retry logic"."""
    said = _AS_IT_SAID.match(line, first, start)
    rest = said and _SO.match(line, end)
    if rest:
        return Credit(first, (first, rest.end()))  # [According to NAME, ]this is faster
    if not line[first:start].strip("[`*\"'@"):
        did = _DID.match(line, end) or _REMARK.match(line, end)
        if did:
            return Credit(first, (first, did.end()) if first == start else None)  # [NAME ]added the retry logic
        if _ADDRESSED.match(line, end):
            return Credit(first)  # NAME, please keep this function
    tag = line[first:start] in ("[", "(") and _TAG.match(line, end)
    if tag:
        return Credit(first, (first, tag.end()))  # [[NAME] ]simplified the loop
    task = _TASK.search(line, first, start)
    closing = task and re.compile(r"\s*[)\]]").match(line, end)
    if closing:
        return Credit(task.start(), (task.start("open"), closing.end()))  # TODO[(NAME)]: handle empty input
    work = _WORK_BY.match(line, first, start)
    if work and re.compile(r"\s*(?:$|[.;)]|--+>|\*/)").match(line, end):
        return Credit(first, (len(line[:work.start("by")].rstrip()), end))  # Binary search[ by NAME]
    if any(after.match(line, end) and before.search(line, first, start) for before, after in _NOTES):
        return Credit(start)
    return None


def _cut_direct(line: str, m: "re.Match[str]", start: int, end: int, following: str) -> Optional[tuple[int, int]]:
    before = line[m.end("by"):start]
    linked = before.endswith("[") and line.startswith("](", end)
    if (before[:-1] if linked else before).strip() != (m.group("filler") or "").strip():
        return None  # bold or quoted, so a cut would leave half of the marks behind
    noun = _NOUN.match(line, end)
    if noun:
        return start, noun.end()  # by a separate [Claude Code] pass
    if m.group("filler"):
        return None
    after = _THE_AI.match(line, end).end()
    name = start - linked
    who = _AND_SOMEBODY.match(line, after) or _WHO_IT_WAS.match(line, after)
    if who:
        return name, who.end()  # by [Claude Code (AI assistant),] the build step
    rest = line[after:].strip()
    if rest == "," and re.match(r"(?:the|an?)\b", following, re.I):
        return m.end("by"), len(line.rstrip())  # the same, continued on the next line
    if not line[m.start():m.start("by")].strip(" \t*_#>|-") or not _GOES_ON.match(line, after):
        return None
    if not rest and following and not _GOES_ON.match(" " + following):
        return None
    by = m.start("by")
    while by and line[by - 1] in " \t":
        by -= 1
    said = _AS.search(line, 0, m.start())
    if said:
        return said.start(), after  # use a set here[, as suggested by NAME].
    if line[by - 1:by] == "," and re.match(r"\s*(?:[.,;:)(|]|$)", line[after:]):
        by -= 1
    return by, after  # Downloaded 2026-01-02[ by Claude Code (AI assistant)], git 2.43


_LEADS_TO_IT = re.compile(rf"(?:(?<![\w\\-])|(?<=\\[nrt]))(?:(?:\w+-)*by|from|of|{_WITH}|thanks\s+to|courtesy\s+of|in\s+(?:collaboration|cooperation|partnership)\s+with)"
                          rf"(?:\s*:)?\s+(?:{_HELP})?{_A}$", re.I)
_UZBEK_PART = re.compile(uzbek.PART, re.I)
_ITS_PART = re.compile(rf"['\u2019]s\b(?:\s+(?:help|assistance|aid|support)\b)?|\s+(?:help|assistance)\b|\s*<[^<>@\s]+@[^<>\s]+>|{uzbek.PART}", re.I)


def with_its_part(line: str, start: int, end: int, floor: int = 0) -> tuple[int, int]:
    """A name with what only says how it took part: "by NAME", "with the help of NAME (AI assistant)", "NAME tomonidan".

    When it only says whose something is, as in "the NAME session", that stays.
    """
    noun = _NOUN.match(line, end)
    if noun:
        return start, noun.end()
    part = _ITS_PART.match(line, end)
    return with_lead(line, start, floor), _THE_AI.match(line, part.end() if part else end).end()


def with_lead(line: str, start: int, floor: int = 0) -> int:
    """Where the words start that lead to a name: "by", "with the help of"."""
    lead = _LEADS_TO_IT.search(line, floor, start)
    return lead.start() if lead else start


def among_others(line: str, start: int, end: int, part: int, floor: int = 0) -> Optional[tuple[int, int]]:
    """One name or more in a list, with what joins them to the others there: "by [NAME and ]Ann", "Ann[ or NAME]", "Ann[, NAME] and Ben".

    What says how they took part ends at "part". In Uzbek that comes after the last name and counts for the others too.
    """
    near = max(floor, start - 80)
    comma, last = _AFTER_A_NAME.search(line, near, start), _LAST_ONE.match(line, part)
    if comma and _BEFORE_THE_COMMA.search(line[near:comma.start("comma")]):
        comma = None  # "In May, NAME and Ann"
    before = end if _UZBEK_PART.match(line, end) else part
    if comma and last:
        return comma.start("comma"), part
    more = last or _MORE_OF_THEM.match(line, part) or "," in line[start:end] and _ONE_MORE.match(line, part)
    if more:
        return start, more.end()
    joined = _JOINED_TO_A_NAME.search(line, near, start)
    if joined:
        return joined.start(joined.lastgroup), before
    if comma and re.search(rf"\s{JOINS}\s", line[start:end], re.I):
        return comma.start("comma"), before  # with Ann[, NAME and NAME] on 2 May
    return None


def _cut_inside(line: str, start: int, end: int) -> Optional[tuple[int, int]]:
    opening, closing = line.rfind("(", 0, start), line.find(")", end)
    if closing < 0:
        return None
    if _ABOUT_AI.fullmatch(line, opening + 1, closing):
        while opening and line[opening - 1] in " \t":
            opening -= 1
        return opening, closing + 1  # by the lead[ (Claude Code)].
    if line[opening + 1:start].strip():
        return None
    after = _ALSO_AI.match(line, end).end()
    separator, noun = _SEPARATOR.match(line, after), _NOUN.match(line, end)
    if separator:
        return opening + 1, separator.end()  # by the lead ([Claude Code, ]2026-01-02)
    return (start, noun.end()) if noun else None  # by the lead ([Claude Code ]session of the workflow)
