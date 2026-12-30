"""What is only reported stays, until the user picks it and says what should take the place of its words."""

import json
import unittest
from unittest import mock

from llmscan import cleaner, engine, examples, matcher
from llmscan.cleaner import LOCKED, NEEDED, PINNED
from llmscan.rules import LOW, REPORT, TEXT_RULES
from tests import ProjectTest

SESSION = "/tmp/claude-1000/-home-ann-shop/1b2c3d4e-68e3-44cc-a077-5969fec1331a/scratchpad"

# end of the file name, text, the same without the words, and with "Ann" in their place
CHANGED = [
    (".md", "| Downloaded | 2026-05-02, by Claude Code (workflow subagent, step for the data) |",
     "| Downloaded | 2026-05-02 (workflow subagent, step for the data) |", "| Downloaded | 2026-05-02, by Ann (workflow subagent, step for the data) |"),
    (".log", "- Downloaded: 2026-05-02 by Claude Code (workflow subagent), git 2.43.0", "- Downloaded: 2026-05-02, git 2.43.0", "- Downloaded: 2026-05-02 by Ann (workflow subagent), git 2.43.0"),
    (".md", "On 2 May for the lead (Claude Code) by passes of the workflow (`v2`)", "On 2 May for the lead by passes of the workflow (`v2`)", "On 2 May for the lead (Ann) by passes of the workflow (`v2`)"),
    (".md", "Reviewers: Ben, Claude Code", "Reviewers: Ben", "Reviewers: Ben, Ann"),
    (".md", "Reviewer: Claude", "", "Reviewer: Ann"),
    (".md", "ChatGPT, 2026-01-02", "2026-01-02", "Ann, 2026-01-02"),
    (".md", "Tested with Claude and Gemini on 2 May.", "Tested on 2 May.", "Tested with Ann and Ann on 2 May."),
    (".md", "The files, Claude Code and Ben, 2026", "The files, Ben, 2026", "The files, Ann and Ben, 2026"),
    (".md", "See [this chat](https://chatgpt.com/share/6712ab) for why.", "See this chat for why.", "See [this chat](Ann) for why."),
    (".md", "The labels have not been checked by a human.", "", "The labels Ann."),
    (".md", "Muallif: Ali va Claude", "Muallif: Ali", "Muallif: Ali va Ann"),
    (".md", "Testlar Claude tomonidan yozilgan va keyin tuzatilgan.", "Testlar yozilgan va keyin tuzatilgan.", "Testlar Ann tomonidan yozilgan va keyin tuzatilgan."),
    (".md", "Certainly! Here's the script you asked for:", "the script you asked for:", "Ann the script you asked for:"),
    (".sh", "# Certainly! Here's the script you asked for:\nls", "# the script you asked for:\nls", "# Ann the script you asked for:\nls"),
    (".html", "<p>Reviewer: <b>Claude Code</b></p>", "<p>Reviewer:</p>", "<p>Reviewer: <b>Ann</b></p>"),
    (".jsx", "return <p>Reviewer: Claude Code</p>;", "return <p>Reviewer:</p>;", "return <p>Reviewer: Ann</p>;"),
    (".yml", "author: Claude\nreviewers:\n  - Ben\n  - Claude Code\n", "author:\nreviewers:\n  - Ben\n", "author: Ann\nreviewers:\n  - Ben\n  - Ann\n"),
    # several names in one credit
    (".md", "Authors: Claude, ChatGPT, Ben", "Authors: Ben", "Authors: Ann, Ann, Ben"),
    (".md", "Authors: Claude, Ben", "Authors: Ben", "Authors: Ann, Ben"),
    (".md", "We asked Claude, Gemini and Codex about it.", "We asked about it.", "We asked Ann, Ann and Ann about it."),
    (".md", "| Reviewed by | Claude, Ben |", "| Reviewed by | Ben |", "| Reviewed by | Ann, Ben |"),
    (".tex", "The text was improved with ChatGPT and Claude, and then by us.", "The text was improved, and then by us.", "The text was improved with Ann and Ann, and then by us."),
    (".py", "x = 'checked by Claude and Gemini'", "x = ''", "x = 'checked by Ann and Ann'"),
    (".json", '{"by": "Claude and Gemini", "who": ["Claude", "Ben"]}', '{"by": "", "who": ["", "Ben"]}', '{"by": "Ann and Ann", "who": ["Ann", "Ben"]}'),
    # in comments and strings
    (".py", "# ask Claude about the rounding here\nx = 1", "# ask about the rounding here\nx = 1", "# ask Ann about the rounding here\nx = 1"),
    (".py", "lines.append(f\"- Downloaded: {r['at']} by Claude Code (subagent), git 2.43.0\")", "lines.append(f\"- Downloaded: {r['at']}, git 2.43.0\")",
     "lines.append(f\"- Downloaded: {r['at']} by Ann (subagent), git 2.43.0\")"),
    (".py", "d = {'written_by': 'Claude Code (subagent). No human has reviewed it.', 'n': 1}", "d = {'written_by': '', 'n': 1}", "d = {'written_by': 'Ann (subagent). Ann.', 'n': 1}"),
    (".py", "write(\"written on %s (%s; Claude Code, subagents); no human has reviewed it\")", "write(\"written on %s (%s, subagents)\")", "write(\"written on %s (%s; Ann, subagents); Ann\")"),
    (".js", "const by = \"Made by Claude\"; // see Claude's answer\nlet x;", "const by = \"\"; // see answer\nlet x;", "const by = \"Made by Ann\"; // see Ann's answer\nlet x;"),
    (".js", "const s = 'Reviewer: Claude Code';", "const s = '';", "const s = 'Reviewer: Ann';"),
    (".py", "run('git commit -m \"x\\n\\nCo-Authored-By: Claude <noreply@anthropic.com>\"')", "run('git commit -m \"x\\n\\n\"')", "run('git commit -m \"x\\n\\nCo-Authored-By: Ann <noreply@anthropic.com>\"')"),
    # data, where a comma or the name of a value can matter
    (".json", '{"by": "Claude Code (a subagent)", "written_by": "Claude Code"}', '{"by": "", "written_by": ""}', '{"by": "Ann (a subagent)", "written_by": "Ann"}'),
    (".json", '{"by": "Claude Code (a subagent of the lead)"}', '{"by": "(a subagent of the lead)"}', '{"by": "Ann (a subagent of the lead)"}'),
    (".json", '{"generated_by": "build.py (Claude Code, subagent)", "a": 1}', '{"generated_by": "build.py (subagent)", "a": 1}', '{"generated_by": "build.py (Ann, subagent)", "a": 1}'),
    (".json", '{"note": "Written by Claude Code on 2 May. No human has reviewed it."}', '{"note": "Written on 2 May."}', '{"note": "Written by Ann on 2 May. Ann."}'),
    (".csv", 'id,by,when\n1,Claude Code,2026\n', "id,by,when\n1,,2026\n", "id,by,when\n1,Ann,2026\n"),
    # a path as a whole, or only the folder that gives it away
    (".txt", f"$ git -C {SESSION}/dl/x status", "$ git -C status", "$ git -C Ann/dl/x status"),
    (".sh", "cd /home/ben/.claude/projects/x && ls", "cd && ls", "cd Ann/projects/x && ls"),
    # a paper, and a patch, in which all lines have to stay
    (".tex", "The code was written with the help of Claude and checked by us.", "The code was written and checked by us.", "The code was written with the help of Ann and checked by us."),
    (".tex", "During the preparation of this work the authors used ChatGPT to improve readability. Then they edited it.", "Then they edited it.", "Ann. Then they edited it."),
    (".diff", "+# Generated by Claude Code\n+x = 1\n # Written by Claude\n", "+# Generated by \n+x = 1\n # Written by \n", "+# Generated by Ann\n+x = 1\n # Written by Ann\n"),
]

# lists of names: end of the file name, text, the same without all of the tools, and without Claude only
LISTS = [
    (".md", "Tested with Claude and Ben on 2 May.", "Tested with Ben on 2 May.", "Tested with Ben on 2 May."),
    (".md", "Tested with Ben and Claude on 2 May.", "Tested with Ben on 2 May.", "Tested with Ben on 2 May."),
    (".md", "Tested with Claude or Gemini on 2 May.", "Tested on 2 May.", "Tested with Gemini on 2 May."),
    (".md", "Tested with **Claude** and [Gemini](x.md) on 2 May.", "Tested on 2 May.", "Tested with [Gemini](x.md) on 2 May."),
    (".md", "Tested with Claude, Gemini, Ben and Cara on 2 May.", "Tested with Ben and Cara on 2 May.", "Tested with Gemini, Ben and Cara on 2 May."),
    (".md", "Tested with Ben, Claude and Gemini on 2 May.", "Tested with Ben on 2 May.", "Tested with Ben and Gemini on 2 May."),
    (".md", "Tested with Ben, Claude, Gemini and Cara on 2 May.", "Tested with Ben and Cara on 2 May.", "Tested with Ben, Gemini and Cara on 2 May."),
    (".md", "Ask Ben or Claude or Gemini about it.", "Ask Ben about it.", "Ask Ben or Gemini about it."),
    (".md", "Claude, Gemini, Ben", "Ben", "Gemini, Ben"),
    (".md", "Ben, Claude, Gemini", "Ben", "Ben, Gemini"),
    (".md", "We used Claude, Gemini, Ben.", "We used Ben.", None),
    (".md", "| Claude or Gemini | Ben or Claude |", "| | Ben |", "| Gemini | Ben |"),
    (".md", "In May, Claude and Ben have seen it.", "In May, Ben have seen it.", "In May, Ben have seen it."),
    (".md", "Ben checked it and Claude wrote it.", "Ben checked it and wrote it.", "Ben checked it and wrote it."),
    (".md", "Claude yoki Gemini bilan sinalgan.", "sinalgan.", "Gemini bilan sinalgan."),
    (".md", "Ali va Claude bilan sinalgan.", "Ali bilan sinalgan.", "Ali bilan sinalgan."),
    (".py", "x = 'Ben or Claude'  # Claude or Ben", "x = 'Ben'  # Ben", "x = 'Ben'  # Ben"),
    (".json", '{"by": "Claude and Gemini", "who": "Claude, Gemini, Ben", "or": ["Claude", "Gemini"]}', '{"by": "", "who": "Ben", "or": ["", ""]}', '{"by": "Gemini", "who": "Gemini, Ben", "or": ["", "Gemini"]}'),
    (".yml", "authors: [Claude, Gemini, Ben]", "authors: [Ben]", "authors: [Gemini, Ben]"),
    (".csv", "id,by,also,n\n1,Claude,Gemini,2\n", "id,by,also,n\n1,,,2\n", "id,by,also,n\n1,,Gemini,2\n"),
]


def reported(text, suffix):
    return [one for m in matcher.Finder(TEXT_RULES).find(text.encode(), suffix)[1] if m.action == REPORT for one in matcher.by_name(text, m, suffix)]


def with_others(text, suffix, by):
    """The text with other words in place of what is only reported in it, or without it. "by" can also say that for each of the words."""
    put = {words: by for words in (matcher.words_of(text, m) for m in reported(text, suffix))} if isinstance(by, str) else by
    wanted = [(m, put[words]) for m in reported(text, suffix) for words in [matcher.words_of(text, m)] if words in put]
    return matcher.remove(text, matcher.side_by_side(text, matcher.changes(text, wanted, suffix), suffix), suffix)


class WordsTests(unittest.TestCase):
    def test_changed(self):
        for suffix, text, *results in CHANGED:
            for by, wanted in zip(("", "Ann"), results):
                with self.subTest(text=text, by=by):
                    self.assertEqual(with_others(text, suffix, by), wanted)

    def test_lists_of_names(self):
        for suffix, text, without_all, without_one in LISTS:
            with self.subTest(text=text):
                self.assertEqual(with_others(text, suffix, ""), without_all)
                if without_one is not None:
                    self.assertEqual(with_others(text, suffix, {"Claude": ""}), without_one)
        for put, wanted in (({"Claude": "", "Gemini": "Ann"}, "Tested with Ann on 2 May."), ({"Claude": "Ann", "Gemini": ""}, "Tested with Ann on 2 May."),
                            ({"Claude": "Ann", "Gemini": "Ben"}, "Tested with Ann and Ben on 2 May."), ({}, "Tested with Claude and Gemini on 2 May.")):
            with self.subTest(put=put):
                self.assertEqual(with_others("Tested with Claude and Gemini on 2 May.", ".md", put), wanted)

    def test_people_and_links_stay(self):
        """What stands next to the names of tools must not go with them."""
        for suffix, text, wanted in ((".json", '{"by": "by Ben, GitHub Copilot"}', '{"by": "by Ben"}'), (".py", 'x = "Authors: Cara Lee, Gemini"', 'x = "Authors: Cara Lee"'), (".js", 'x = "Reviewer: Ben + Claude";', 'x = "Reviewer: Ben";'),
                                     (".json", '{"by": "Reviewers: May and Claude"}', '{"by": "Reviewers: May"}'), (".json", '{"by": "Checked on 2 May by Claude, Gemini"}', '{"by": ""}'), (".json", '{"by": "Muallif: Ali va Claude"}', '{"by": "Muallif: Ali"}'),
                                     (".json", '{"by": "Written by Claude with help from Gemini"}', '{"by": ""}'), (".json", '{"by": "Drafted by Claude, reviewed by Ben and Gemini"}', '{"by": "Drafted, reviewed by Ben"}'),
                                     (".md", "Authors: Claude, docs/claude/x.md, Gemini", "Authors: docs/claude/x.md"), (".txt", "See anthropic.com/claude, by Claude for the lead.", None),
                                     (".txt", "example.com/claude tomonidan yozilgan.", "example.com/claude tomonidan yozilgan.")):
            for by in ("", "Zoe"):
                with self.subTest(text=text, by=by):
                    names = [m for m in reported(text, suffix) if not matcher.is_name(text, m, suffix)]
                    after = matcher.remove(text, matcher.side_by_side(text, matcher.changes(text, [(m, by) for m in names], suffix), suffix), suffix)
                    if not by and wanted is not None:
                        self.assertEqual(after, wanted)
                    for keep in ("Ben", "Cara Lee", "Ali", "May", "docs/claude/x.md", "anthropic.com/claude", "example.com/claude"):
                        self.assertTrue(keep in after or keep not in text or "2 May" in text, after)

    def test_every_sentence_the_scanner_knows(self):
        """Whatever is reported can be taken out and replaced, wherever it is."""
        seen = 0
        for group in examples.GROUPS:
            for sentence in group.sentences:
                for suffix, text in ((".md", f"Text before. {sentence} And after.\n"), (".py", f"x = {json.dumps(sentence)}\n"), (".json", json.dumps({"a": sentence, "b": f"for the lead; {sentence}"})), (".csv", f"1,{sentence},2\n"), (".tex", sentence + "\n")):
                    found = reported(text, suffix)
                    seen += len(found)
                    for by in ("", "Zoe"):
                        with self.subTest(text=text, by=by):
                            after = with_others(text, suffix, by)
                            self.assertEqual(after == text, not found)
                            if suffix == ".json":
                                self.assertEqual(list(json.loads(after)), ["a", "b"])
        self.assertGreater(seen, 100)

    def test_words_that_have_to_be_written_in_another_way(self):
        """A quotation mark must not end the text that the words are put in."""
        by = 'Ann "the\\boss" O\'Hara'
        for suffix, text, wanted in ((".json", '{"by": "Claude Code"}', '{"by": "Ann \\"the\\\\boss\\" O\'Hara"}'), (".py", 'x = "by Claude Code"', 'x = "by Ann \\"the\\\\boss\\" O\'Hara"'),
                                     (".js", "x = 'by Claude Code'", "x = 'by Ann \"the\\\\boss\" O\\'Hara'"), (".md", "Reviewer: Claude", "Reviewer: " + by), (".py", "x = 1  # see what Claude said", "x = 1  # see what " + by + " said")):
            with self.subTest(text=text):
                self.assertEqual(with_others(text, suffix, by), wanted)
        self.assertEqual(json.loads('{"by": "Ann \\"the\\\\boss\\" O\'Hara"}')["by"], by)

    def test_the_same_words_are_one_row(self):
        other = SESSION.replace("shop", "work").replace("1b2c", "ffff")
        for text, words in ((f"{SESSION}/a\n{other}/b\n", ["/tmp/claude-1000/\u2026/scratchpad"] * 2), ("Reviewer: **Claude  Code**, by Claude\n", ["Claude Code", "Claude"]),
                            ("# No human\n# has reviewed it, but x\n", ["No human has reviewed it"])):
            suffix = ".py" if text.startswith("#") else ".txt"
            found = matcher.Finder(TEXT_RULES).find(text.encode(), suffix)[1]
            with self.subTest(text=text):
                self.assertEqual([matcher.words_of(text, m) for m in found], words)

    def test_who_may_need_it(self):
        def where(suffix, text):
            return [(matcher.in_program(text, m, suffix), matcher.is_name(text, m, suffix)) for m in reported(text, suffix)]
        self.assertEqual(where(".py", "x = Claude()\ny = 'Claude'\nz = 1  # see what Claude said\n"), [(True, True), (True, False), (False, False)])
        self.assertEqual(where(".js", "const a = Claude;\nconst b = 'Claude';\n// see what Claude said\n"), [(True, True), (True, False), (False, False)])
        self.assertEqual(where(".yml", "model: claude\nauthor: Claude\n"), [(True, False), (False, False)], "a mere name in settings, and a credit")
        self.assertEqual(where(".sh", f"claude -p 'Claude'  # see what Claude said\ncd {SESSION}\n"), [(True, True), (True, False), (False, False), (True, False)], "a command, and a path")
        self.assertEqual(where(".py", "x = f'{d[\"claude\"]} {{claude}} claude'\ny = '{claude}'\n"), [(True, True), (True, False), (True, False), (True, False)])
        self.assertEqual(where(".js", "x = `${claude.y} claude {claude}`;\ny = '${claude}';\n"), [(True, True), (True, False), (True, False), (True, False)])
        cells = [{"cell_type": "code", "source": ["x = Claude()\n", "y = \"Claude\"\n", "# see what Claude said"]}, {"cell_type": "markdown", "source": ["Reviewer: Claude"]}]
        self.assertEqual(where(".ipynb", json.dumps({"cells": cells}, indent=1)), [(True, True), (True, False), (False, False), (False, False)])


    def test_where_the_words_end(self):
        """Some rules find more than the words: the rest of the line, or a tag."""
        for suffix, text, wanted, words in ((".js", "let a; /* ... rest of the code */\nlet b;", "let a;\nlet b;", "... rest of the code"), (".jsx", "<p>\n  {/* ... rest of the code */}\n</p>", "<p>\n</p>", "... rest of the code"),
                                            (".py", "x = ['a', '# ... rest of the code', 1]", "x = ['a', '#', 1]", "... rest of the code"), (".html", "<p>... rest of the code</p>", "<p></p>", "... rest of the code"),
                                            (".html", "<li><code>https://chatgpt.com/share/6712ab</code></li>", "<li><code></code></li>", "https://chatgpt.com/share/6712ab")):
            with self.subTest(text=text):
                self.assertEqual((with_others(text, suffix, ""), [matcher.words_of(text, m) for m in reported(text, suffix)]), (wanted, [words]))


class PlanTests(ProjectTest):
    def scan(self, confidence=LOW):
        self.options = engine.options_for(self.root, min_confidence=confidence)
        return engine.scan(self.root, self.options)

    def plan(self, put=None, insist=(), findings=None, **more):
        findings = cleaner.cleanable(self.scan(), reported=True) if findings is None else findings
        return cleaner.plan(self.root, findings, self.options, put=put, **more).insist(insist)

    def after(self, plan):
        return {edit.path: edit.after.decode() for edit in plan.edits}

    def test_what_the_user_wants_with_the_words(self):
        before = {"a.md": "Reviewer: Claude\n\nSeen by the lead (Claude Code), then merged.\n", "b.json": '{"written_by": "Claude Code"}\n', "c.md": "Generated by Grok\n\nEnd\n"}
        self.write(before)
        plan = self.plan()
        self.assertEqual(plan.words, {"Claude": [1, 1], "Claude Code": [2, 2]})
        self.assertEqual(self.after(plan), {"a.md": "Seen by the lead, then merged.\n", "b.json": '{"written_by": ""}\n', "c.md": "End\n"})
        plan = self.plan({"Claude": None, "Claude Code": "Ann"})
        self.assertEqual((plan.words, plan.kept), ({"Claude": [1, 1], "Claude Code": [2, 2]}, []))
        self.assertEqual([(edit.path, edit.count) for edit in plan.edits], [("a.md", 1), ("b.json", 1), ("c.md", 1)])
        done = cleaner.apply(plan)
        self.assertEqual({path: (self.root / path).read_text() for path in before},
                         {"a.md": "Reviewer: Claude\n\nSeen by the lead (Ann), then merged.\n", "b.json": '{"written_by": "Ann"}\n', "c.md": "End\n"})
        cleaner.restore(self.root, done.backup)
        self.assertEqual({path: (self.root / path).read_text() for path in before}, before)
        plan = self.plan({"Claude": None, "Claude Code": None})
        self.assertEqual((list(self.after(plan)), plan.kept), (["c.md"], []), "a file in which all words stay is not one that was left alone")

    def test_it_stays_unless_it_is_picked(self):
        self.write({"a.md": "Reviewer: Claude\n", "b.md": "Generated by Grok\n\nReviewer: Claude\n"})
        result = self.scan()
        self.assertEqual({f.path for f in cleaner.cleanable(result)}, {"b.md"})
        self.assertEqual(self.after(self.plan(findings=cleaner.cleanable(result))), {"b.md": "Reviewer: Claude\n"})

    def test_all_places_in_a_file(self):
        """They are one result, of which only the first places are listed."""
        text = "".join(f"$ ls {SESSION}/{i}\n" for i in range(50))
        self.write({"a.log": text})
        [finding] = self.scan().findings
        self.assertEqual((finding.count, len(finding.places)), (50, 20))
        plan = self.plan({"/tmp/claude-1000/\u2026/scratchpad": "/tmp"})
        self.assertEqual((plan.words, plan.edits[0].count), ({"/tmp/claude-1000/\u2026/scratchpad": [50, 1]}, 50))
        self.assertEqual(self.after(plan), {"a.log": "".join(f"$ ls /tmp/{i}\n" for i in range(50))})
        self.write({"a.log": text + f"$ ls {SESSION}/one-more\n"})
        self.assertEqual(self.plan(findings=[finding]).kept, [("a.log", "changed since the scan, scan again")])

    def test_what_may_be_needed_waits(self):
        files = {"a.tex": "Written with the help of Claude and us.\n", "b.patch": "+# Generated by Claude Code\n", "c.py": 'WHO = "by the lead (Claude Code)"\n',
                 "d.json": '{"claude": 1}\n', "e.yml": "model: claude\n", "f.py": "x = 1  # see what Claude said\n", "g.yml": "author: Claude\n"}
        self.write(files)
        plan = self.plan()
        self.assertEqual(set(self.after(plan)), {"f.py", "g.yml"})
        self.assertEqual({path: reason.split(",")[0] for path, reason in plan.kept}, {
            "a.tex": "it is a paper", "b.patch": "it is a patch", "c.py": "the words are outside of comments",
            "d.json": "the words are outside of comments", "e.yml": "the words are outside of comments"})
        self.assertEqual((plan.count_held(NEEDED), {kind for one in plan.held for kind in one.why}), (5, {NEEDED}))
        insisted = plan.insist({NEEDED})
        self.assertEqual((set(self.after(insisted)), insisted.kept, insisted.held), (set(files), [], []))
        self.assertEqual(self.after(insisted)["c.py"], 'WHO = "by the lead"\n')

    def test_the_name_of_a_value(self):
        self.write({"a.json": '{"written by Claude Code": 1, "n": 2}\n'})
        plan = self.plan({"Claude Code": "Ann"})
        self.assertEqual(plan.kept, [("a.json", "the words are the name of a value, by which a program may look for it")])
        self.assertEqual(self.after(plan.insist({NEEDED})), {"a.json": '{"written by Ann": 1, "n": 2}\n'})

    def test_all_reasons_count(self):
        text = 'WHO = "by the lead (Claude Code)"\n'
        self.write({"a.py": text, "SHA256SUMS": cleaner._hash(text.encode()) + "  a.py\n"})
        for insist in ({NEEDED}, {PINNED}, {NEEDED, LOCKED}):
            self.assertEqual(self.after(self.plan(insist=insist)), {})
        self.assertEqual(self.after(self.plan(insist={NEEDED, PINNED})), {"a.py": 'WHO = "by the lead"\n'})

    def test_names_in_the_code_stay(self):
        cells = [{"cell_type": "code", "source": ["from x import Claude\n", "y = \"Claude\"\n", "# see what Claude said"]}, {"cell_type": "markdown", "source": ["Reviewer: Claude"]}]
        self.write({"a.py": "from x import Claude\n\ny = 'Claude'\nz = Claude()  # see what Claude said\n", "b.js": "import Claude from 'x';\n// see what Claude said\n",
                    "c.py": "import claude\nclaude.run()\n", "d.ipynb": json.dumps({"cells": cells}, indent=1), "e.py": "# Generated by Grok\nimport claude\n"})
        plan = self.plan({"Claude": "Ann"}, {NEEDED})
        after = self.after(plan)
        self.assertEqual(after["a.py"], "from x import Claude\n\ny = 'Ann'\nz = Claude()  # see what Ann said\n")
        self.assertEqual(after["b.js"], "import Claude from 'x';\n// see what Ann said\n")
        self.assertEqual([cell["source"] for cell in json.loads(after["d.ipynb"])["cells"]], [["from x import Claude\n", "y = \"Ann\"\n", "# see what Ann said"], ["Reviewer: Ann"]])
        self.assertEqual(after["e.py"], "import claude\n", "the credit goes, whatever else is in the file")
        self.assertEqual({edit.path: (edit.count, edit.names) for edit in plan.edits}, {"a.py": (2, 2), "b.js": (1, 1), "d.ipynb": (3, 1), "e.py": (1, 1)})
        self.assertEqual(plan.kept, [("c.py", "the text is part of the code")])

    def test_names_in_links_and_paths_stay(self):
        text = "See https://claude.ai/docs and docs/claude.md, or ask [Claude](https://claude.ai/login) with `claude-code`.\n"
        self.write({"a.md": text, "b.md": "See https://claude.ai/docs\n", "c.sh": f"claude -p x\ncd {SESSION}/dl  # see what Claude said\n"})
        plan = self.plan({"Claude": "Ann", "/tmp/claude-1000/\u2026/scratchpad": "/tmp"}, {NEEDED})
        self.assertEqual(self.after(plan), {"a.md": text.replace("[Claude]", "[Ann]"), "c.sh": "claude -p x\ncd /tmp/dl  # see what Ann said\n"})
        self.assertEqual({edit.path: (edit.count, edit.names) for edit in plan.edits}, {"a.md": (1, 4), "c.sh": (2, 1)})
        self.assertEqual((plan.kept, plan.words), ([("b.md", "the text is part of a link or a path")], {"Claude": [2, 2], "/tmp/claude-1000/\u2026/scratchpad": [1, 1]}))

    def test_brackets_that_belong_to_the_file(self):
        self.write({"a.bib": "@misc{x, author = {Claude}, title = {A}}\n", "b.tex": "\\textbf{Claude} has made it.\n", "c.yml": "authors: [Claude]\n", "d.xml": "<author>Claude Code</author>\n", "e.md": "Seen by Ben [Claude Code] on 2 May.\n"})
        self.assertEqual(self.after(self.plan(insist={NEEDED})), {"a.bib": "@misc{x, author = {}, title = {A}}\n", "b.tex": "\\textbf{} has made it.\n", "c.yml": "authors: []\n", "d.xml": "<author></author>\n", "e.md": "Seen by Ben on 2 May.\n"})

    def test_texts_in_a_program(self):
        """A docstring is for the reader. A text with three quotation marks that has a name can be a template."""
        doc = '"""Reviewer: Claude"""\n\n\ndef f():\n    """Reviewer: Claude"""\n    return 1\n'
        self.write({"a.py": doc, "b.py": 'T = """\nReviewer: Claude\n"""\n', "c.py": 'x = f(\n    """\n    Reviewer: Claude\n    """)\n', "d.py": 'T = """\nReviewer: Claude\n"""\nprint "old"\n'})
        plan = self.plan({"Claude": "Ann"})
        self.assertEqual(self.after(plan), {"a.py": doc.replace("Claude", "Ann"), "d.py": 'T = """\nReviewer: Ann\n"""\nprint "old"\n'})
        self.assertEqual([(one.change.path, list(one.why)) for one in plan.held], [("b.py", [NEEDED]), ("c.py", [NEEDED])])

    def test_tags_around_a_name(self):
        text = '<p title="Claude">Seen by <b><i>Claude Code</i></b>, then by <a href="x">ChatGPT</a> on 2 May.</p>\n<br><p>Reviewer: <b>Claude Code</b></p>\n'
        self.write({"a.html": text})
        self.assertEqual(self.after(self.plan({"Claude": None, "Claude Code": "Ann"}, {NEEDED}))["a.html"], text.replace("Claude Code", "Ann").replace(' by <a href="x">ChatGPT</a>', ""))
        self.assertEqual(self.after(self.plan({"Claude": None, "ChatGPT": None}, {NEEDED}))["a.html"], text.replace(" by <b><i>Claude Code</i></b>", "").replace(" <b>Claude Code</b>", ""))

    def test_files_and_names_of_files(self):
        """A file that other programs create as well can go to the backup. A name of a file and the words of the user stay."""
        self.write({".clauderc": "x", "ask_claude.txt": "Hi\n", "a.md": "Written by Ann.\n", "b.py": "import gemini\n",
                    ".llmscanrc.json": '{"custom_phrases": [{"find": "written by claude", "replace": "written by Ann"}, {"find": "gemini"}]}'})
        result = self.scan()
        self.assertEqual({(f.path, f.category) for f in result.findings}, {(".clauderc", "file"), ("ask_claude.txt", "filename"), ("b.py", "content")})
        self.assertEqual([f.path for f in cleaner.cleanable(result, reported=True)], [".clauderc"])
        plan = self.plan(findings=result.findings)
        self.assertEqual(([move.path for move in plan.moves], plan.edits, plan.kept), ([".clauderc"], [], []))
        done = cleaner.apply(plan)
        self.assertFalse((self.root / ".clauderc").exists())
        cleaner.restore(self.root, done.backup)
        self.assertEqual((self.root / ".clauderc").read_text(), "x")

    def test_a_credit_next_to_another(self):
        self.write({"a.md": "Checked on 2 May by Claude Code and ChatGPT, then merged.\n\nGenerated by Grok. Reviewer: Claude\n"})
        self.assertEqual(self.after(self.plan(findings=cleaner.cleanable(self.scan(), True, True))), {"a.md": "Checked on 2 May, then merged.\n"})

    def test_other_words_do_not_need_the_files_again(self):
        self.write({f"{i}.md": f"Reviewer: Claude\n\nStep {i}\n" for i in range(5)})
        findings, picked = cleaner.cleanable(self.scan(), reported=True), {}
        with mock.patch.object(cleaner, "Picked", side_effect=cleaner.Picked) as read, mock.patch.object(cleaner, "objection", side_effect=cleaner.objection) as looked:
            first = self.plan(findings=findings, picked=picked)
            self.assertEqual((read.call_count, looked.call_count), (5, 5))
            self.assertEqual(self.after(self.plan(findings=findings, picked=picked)), self.after(first))
            self.assertEqual(looked.call_count, 5)
            self.assertEqual(self.after(self.plan({"Claude": "Ann"}, findings=findings, picked=picked))["3.md"], "Reviewer: Ann\n\nStep 3\n")
            self.assertEqual((read.call_count, looked.call_count), (5, 10))

    def test_words_that_the_file_cannot_have(self):
        self.write({"a.txt": "caf\u00e9\nReviewer: Claude\n".encode("latin-1")})
        plan = self.plan({"Claude": "\u0410\u043d\u043d"})
        self.assertEqual(plan.kept, [("a.txt", "\u201c\u0410\u201d cannot be saved, because this file is not in UTF-8")])


if __name__ == "__main__":
    unittest.main()
