"""The user's own phrases: what is found, what is put in its place, and what has to stay as it is."""

import json
import time
import unittest

from llmscan import cleaner, config, engine, report
from llmscan.matcher import Finder, remove
from llmscan.rules import LOW, REPORT, STRIP, SUGGEST, TEXT_RULES, phrase
from tests import ProjectTest

NOBODY = "No human has reviewed it"
GEMINI = ("written by gemini", "written by claude")

REPLACED = [
    (GEMINI, ".md", "Written by Gemini.\n", "Written by Claude.\n"),
    (GEMINI, ".md", "WRITTEN BY GEMINI\n", "WRITTEN BY CLAUDE\n"),
    (GEMINI, ".py", "x = 1  # written by gemini, see the log\n", "x = 1  # written by claude, see the log\n"),
    (GEMINI, ".py", 'print("Written by Gemini")\n', 'print("Written by Claude")\n'),
    (GEMINI, ".md", "It was written  by\u00a0Gemini on 2 May.\n", "It was written by Claude on 2 May.\n"),
    (GEMINI, ".md", "It was written by **Gemini**, then checked.\n", "It was written by Claude, then checked.\n"),
    (GEMINI, ".md", "**Written by** Gemini.\n", "Written by Claude.\n"),
    (GEMINI, ".md", "It was written by [Gemini](https://gemini.google.com).\n", "It was written by Claude.\n"),
    (GEMINI, ".md", "```\nwritten by gemini\n```\n", "```\nwritten by claude\n```\n"),
    (GEMINI, ".csv", "a,written by gemini,b\n", "a,written by claude,b\n"),
    (GEMINI, ".md", "The rows were written by\nGemini. They are sorted.\n", "The rows were written by Claude.\nThey are sorted.\n"),
    (GEMINI, ".md", "The rows were written by\r\nGemini. They are sorted.\r\n", "The rows were written by Claude.\r\nThey are sorted.\r\n"),
    (GEMINI, ".md", "> The rows were written by\n> Gemini and sorted.\n", "> The rows were written by Claude\n> and sorted.\n"),
    (GEMINI, ".py", "# The rows were written by\n# Gemini.\nx = 1\n", "# The rows were written by Claude.\nx = 1\n"),
    (("Written by Claude Code", "Written by Human"), ".md", "- It was written by Claude Code (v2).\n", "- It was written by Human (v2).\n"),
    (("written by gemini", 'written by "me"'), ".json", '{"a": "Written by Gemini"}\n', '{"a": "Written by \\"me\\""}\n'),
    (("ACME bot", "the team"), ".md", "Ask ACME bot, or ACME Bot.\n", "Ask the team, or the team.\n"),
    (("Claude", "Claude Code"), ".md", "Claude and Claude Code wrote it.\n", "Claude Code and Claude Code wrote it.\n"),
    (("C++ (new)", "C++"), ".md", "In C++ (new) and C++.\n", "In C++ and C++.\n"),
    (("ko'rib chiqdi", "tekshirdi"), ".md", "Ali ko\u02bbrib chiqdi.\n", "Ali tekshirdi.\n"),
]

REMOVED = [
    (NOBODY, ".md", "No human has reviewed it.\n", ""),
    (NOBODY, ".md", "Written on 2026-10-21; no human has reviewed it.\n", "Written on 2026-10-21.\n"),
    (NOBODY, ".py", "# No human has reviewed it\nx = 1\n", "x = 1\n"),
    (NOBODY, ".py", "note = 'Copied. No human has reviewed it.'\n", "note = 'Copied.'\n"),
    (NOBODY, ".json", '{"by": "Ann. No human has reviewed it.", "b": 1}\n', '{"by": "Ann.", "b": 1}\n'),
    (NOBODY, ".json", '{"note": "No human has reviewed it."}\n', '{"note": ""}\n'),
    ("made by us", ".md", "Loads the rows, made by us.\n", "Loads the rows.\n"),
    ("made by us", ".md", "Sorts the rows (made by us).\n", "Sorts the rows.\n"),
    ("made by us", ".md", "The page, made by us, is long.\n", "The page is long.\n"),
    ("made by us", ".md", "The page is long and made by us.\n", "The page is long.\n"),
    ("made by us", ".md", "The page made by us is long.\n", "The page is long.\n"),
    ("made by us", ".md", "Made by us, for the billing team.\n", "for the billing team.\n"),
    ("made by us", ".md", "**Made by us.** Text.\n", "Text.\n"),
    ("made by us", ".md", "| Made by us | yes |\n", "| | yes |\n"),
    ("made by us", ".md", "Rows\n\nMade by us.\n\nMore\n", "Rows\n\nMore\n"),
    ("made by us", ".js", "/* Made by us */\nlet a = 1;\n", "let a = 1;\n"),
    ("made by us", ".js", "let a = 'x'; // Loads rows, made by us\n", "let a = 'x'; // Loads rows\n"),
    ("made by us", ".html", "<footer>2026 | Made by us</footer>\n", "<footer>2026</footer>\n"),
    ("made by us", ".html", '<img alt="Made by us" src="a.png">\n', '<img alt="" src="a.png">\n'),
    ("made by us", ".yml", "author: made by us\ntags: [a, made by us, b]\n", "author:\ntags: [a, b]\n"),
    ("made by us", ".toml", 'author = "made by us"\n', 'author = ""\n'),
    ("made by us", ".csv", 'a,made by us,b\n"rows, made by us",b\n', 'a,,b\n"rows",b\n'),
    ("made by us", ".tsv", "a\tmade by us\tb\n", "a\t\tb\n"),
    ("made by us", ".ipynb", '{"cells": [\n "Rows, made by us.\\n",\n "Text"\n]}\n', '{"cells": [\n "Rows.\\n",\n "Text"\n]}\n'),
    ("ACME bot", ".md", "- Ann\n- ACME bot\n- Bob\n", "- Ann\n- Bob\n"),
    ("ACME bot", ".md", "By ACME bot, ACME bot.\n", "By.\n"),
    ("\U0001f916", ".md", "\U0001f916 Shop\n", "Shop\n"),
]


def found(text, suffix, *own, rules=()):
    return [m for m in Finder([*rules, *own]).find(text.encode(), suffix)[1] if m.confidence != LOW]


def cleaned(text, suffix, *own, rules=()):
    return remove(text, [m for m in found(text, suffix, *own, rules=rules) if m.action == STRIP], suffix)


class PhraseTests(unittest.TestCase):
    def test_what_is_replaced(self):
        for (words, by), suffix, text, left in REPLACED:
            with self.subTest(text=text):
                own = phrase(words, by)
                self.assertEqual(cleaned(text, suffix, own), left)
                self.assertEqual(cleaned(left, suffix, own), left, "what was put in is not found again")

    def test_what_is_removed(self):
        for words, suffix, text, left in REMOVED:
            with self.subTest(text=text):
                self.assertEqual(cleaned(text, suffix, phrase(words)), left)

    def test_only_whole_words(self):
        for words, text in (("written by gemini", "rewritten by gemini, written by geminis, written-by-gemini, written_by_gemini"), ("data", "data_ my_data database"),
                            ("made by us", "- made by\n- us\n"), ("made by us", "made by\n\nus\n"), ("made by us", "made. by us"), ("C", "C++ is not here, nor is Cc")):
            with self.subTest(text=text):
                self.assertEqual([m.text for m in found(text, ".md", phrase(words))], [] if words != "C" else [text])
        self.assertEqual(found("a\tb", ".tsv", phrase("a b")), [])  # two cells

    def test_capital_letters(self):
        text = "Ask acme, Acme or ACME.\n"
        self.assertEqual(cleaned(text, ".md", phrase("acme", "we")), "Ask we, We or WE.\n")
        self.assertEqual(cleaned(text, ".md", phrase("ACME", "we")), "Ask we, we or we.\n")
        self.assertEqual(cleaned(text, ".md", phrase("Acme", "we", True)), "Ask acme, we or ACME.\n")
        self.assertEqual(cleaned("Made by us. Made By Us. MADE BY US.\n", ".md", phrase("made by us", "made by Ann")), "Made by Ann. Made By Ann. MADE BY ANN.\n")

    def test_program_code_stays_as_it_is(self):
        for text, suffix, left in (
                ("import gemini\n\nx = gemini.load()  # gemini\n", ".py", "import gemini\n\nx = gemini.load()  # claude\n"),
                ("const gemini = '/api/gemini';\n", ".js", "const gemini = '/api/claude';\n"),
                ("function Gemini() { return <p>Gemini</p>; }\n", ".jsx", "function Gemini() { return <p>Gemini</p>; }\n")):
            with self.subTest(text=text):
                self.assertEqual(cleaned(text, suffix, phrase("gemini", "claude")), left)
                self.assertIn(REPORT, [m.action for m in found(text, suffix, phrase("gemini", "claude"))])
        self.assertEqual([m.action for m in found("+Written by Gemini\n", ".patch", phrase(*GEMINI))], [REPORT])
        self.assertEqual([m.action for m in found("Text. Written by Gemini.\n", ".tex", phrase(*GEMINI))], [SUGGEST])

    def test_a_phrase_and_a_credit(self):
        own = phrase(*GEMINI, id="phrase-1")
        [match] = found("# Written by Gemini\n", ".py", own, rules=TEXT_RULES)
        self.assertEqual((match.rule.id, match.by), ("phrase-1", "Written by Claude"))  # the user has said what is to happen
        # When the phrase is only to be removed, all of the credit goes, and the phrase is told to be in it.
        [match] = found("Written by Claude Code on 2026-10-21; no human has reviewed it.\n", ".md", phrase(NOBODY, id="phrase-2"), rules=TEXT_RULES)
        self.assertEqual((match.rule.id, match.action, match.covers), ("claude-generated-comment", STRIP, ("phrase-2",)))
        text = "Written by Gemini; no human has reviewed it.\n"
        self.assertEqual(cleaned(text, ".md", own, rules=TEXT_RULES), "Written by Claude.\n")

    def test_words_that_are_put_in_are_meant_to_be_there(self):
        own = phrase(*GEMINI)
        [match] = found("# Written by Claude\n", ".py", own, rules=TEXT_RULES)
        self.assertEqual((match.rule.id, match.action, match.yours), ("claude-generated-comment", REPORT, "written by claude"))
        for text in ("# Written by Claude Code\n", "# Written by Claude Opus 4.5\n", "# Generated by Claude\n"):
            self.assertEqual([(m.action, m.yours) for m in found(text, ".py", own, rules=TEXT_RULES)], [(STRIP, "")], text)
        [match] = found("# Written by Claude in 2026\n", ".py", phrase("gemini", "claude"), own, rules=TEXT_RULES)
        self.assertEqual(match.yours, "written by claude", "the longest words say most about it")

    def test_long_files(self):
        """A phrase that is in every line, and one that is in a line again and again."""
        words = "written by gemini "
        for text, suffix, count in (("# " + words + "\n") * 4000, ".py", 4000), ('{"a": "' + words * 4000 + '"}', ".json", 4000), (words * 1500, ".md", 1500):
            for by in ("written by claude", ""):
                start = time.perf_counter()
                matches = found(text, suffix, phrase("written by gemini", by))
                self.assertEqual(len(matches), count)
                self.assertNotIn("gemini", remove(text, matches, suffix))
                self.assertLess(time.perf_counter() - start, 10)

    def test_any_characters_can_be_looked_for(self):
        for words in ("(a+)+$", "[x](y)", "\\d", "**bold**", "a|b", "^.*$", "50% off!", "\u00bfqu\u00e9?", "\u65e5\u672c\u8a9e", "`code`", "--", "_"):
            with self.subTest(words=words):
                self.assertEqual(cleaned(f"See {words} here\n", ".md", phrase(words, "it", True)), "See it here\n")
                self.assertEqual(found("Nothing of that\n", ".md", phrase(words)), [])


class ProjectPhraseTests(ProjectTest):
    def settings(self, *phrases, **more):
        self.write({config.CONFIG_NAME: json.dumps({"custom_phrases": phrases, **more})})

    def scan(self, **options):
        return engine.scan(self.root, engine.options_for(self.root, **options))

    def clean(self):
        options = engine.options_for(self.root)
        findings = engine.scan(self.root, options).findings
        return cleaner.apply(cleaner.plan(self.root, findings, options))

    def test_cleaning(self):
        files = {"a.md": "Written by Gemini.\n\nNo human has reviewed it.\n", "b.py": '"""Written by Gemini."""\nimport gemini\nNAME = "gemini"\n'}
        self.write(files)
        self.settings({"find": "written by gemini", "replace": "written by claude"}, {"find": NOBODY}, {"find": "gemini", "replace": "claude"})
        done = self.clean()
        self.assertEqual((self.root / "a.md").read_text(), "Written by Claude.\n")
        self.assertEqual((self.root / "b.py").read_text(), '"""Written by Claude."""\nimport gemini\nNAME = "claude"\n')
        self.assertEqual([f.action for f in self.scan().findings if f.confidence != LOW], [REPORT] * 3)  # nothing is left to clean
        self.assertEqual(self.clean().edited, [])
        cleaner.restore(self.root, done.backup)
        self.assertEqual({path: (self.root / path).read_text() for path in files}, files)

    def test_names_of_the_results(self):
        self.settings({"find": "Made by us"}, {"find": "made, by us!"}, {"find": "ACME", "match_case": True}, {"find": "acme", "match_case": True},
                      {"find": "\U0001f916"}, severity_overrides={"phrase-made-by-us": "block"})
        rules = config.load(self.root).custom_rules
        self.assertEqual([rule.id for rule in rules], ["phrase-made-by-us", "phrase-made-by-us-", "phrase-acme", "phrase-acme-", "phrase"])
        self.write({"a.md": "Rows\n\nMade by us.\n\nACME\n"})
        self.assertEqual([(f.id, f.llm, f.severity, f.description) for f in self.scan().findings],
                         [("phrase-made-by-us", "custom", "block", "Your phrase \u201cMade by us\u201d"), ("phrase-acme", "custom", "warn", "Your phrase \u201cACME\u201d")])
        config.extend_baseline(self.root, [("a.md", "phrase-acme")])
        self.assertEqual([f.id for f in self.scan().findings], ["phrase-made-by-us"])

    def test_only_files_with_a_phrase_are_looked_at(self):
        self.write({"a.md": "Made by us. Generated by Claude Code.\n", "b.md": "Generated by Claude Code.\n", "c.md": "x\n", "CLAUDE.md": ""})
        result = engine.scan(self.root, engine.options_for(self.root), only_with=[phrase("made by us")])
        self.assertEqual((result.read, result.files_scanned), ({"a.md"}, 3))
        self.assertEqual([f.path for f in result.findings if f.category == "content"], ["a.md"])

    def test_a_phrase_that_is_everywhere(self):
        self.write({"a.txt": "the " * 9000, "b.txt": "the " * 9000, "c.txt": "Generated by ChatGPT\n"})
        self.settings({"find": "the", "replace": "a"})
        result = self.scan()
        self.assertEqual((len(result.findings), result.too_many), (engine.MOST + 1, ["Your phrase \u201cthe\u201d"]))
        self.assertIn("in more than 10,000 places", report.text(result))

    def test_reports_say_what_is_put_in(self):
        self.write({"a.md": "Written by Gemini.\n\nWritten by Claude.\n"})
        self.settings({"find": "written by gemini", "replace": "written by claude"})
        result = self.scan()
        self.assertEqual([f["replacement"] for f in result.to_dict()["findings"]], ["Written by Claude", ""])
        self.assertIn("to be replaced with \u201cWritten by Claude\u201d", report.text(result))
        self.assertIn("left alone because you put in \u201cwritten by claude\u201d", report.text(result))
        for kind, (_, _, render) in report.EXPORTS.items():
            self.assertIn("Written by Claude", render(result), kind)


if __name__ == "__main__":
    unittest.main()
