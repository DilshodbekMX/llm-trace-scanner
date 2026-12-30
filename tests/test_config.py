"""Settings are checked, and saving keeps what the user wrote."""

import json
import unittest

from llmscan import config
from tests import ProjectTest

BAD = [
    ("[]", "must be a JSON object"),
    ("{,}", "not valid JSON"),
    ('{"excludes": []}', "unknown key: excludes"),
    ('{"exclude": "lib"}', "exclude must be a list"),
    ('{"exclude": [1]}', "exclude must be a list"),
    ('{"llms": ["gork"]}', "unknown tool: gork"),
    ('{"respect_gitignore": "yes"}', "respect_gitignore must be true or false"),
    ('{"max_file_size": true}', "max_file_size must be a number"),
    ('{"max_file_size": 0}', "greater than 0"),
    ('{"severity_overrides": {"claude-dir": "error"}}', "must be one of: info, warn, block"),
    ('{"severity_overrides": {"claud-dir": "warn"}}', "no rule is called 'claud-dir'"),
    ('{"custom_patterns": [{"regex": "x"}]}', r"custom_patterns\[0\] needs 'id'"),
    ('{"custom_patterns": [{"id": "x"}]}', r"custom_patterns\[0\] needs 'regex'"),
    ('{"custom_patterns": [{"id": "x", "regex": "("}]}', "not a valid regular expression"),
    ('{"custom_patterns": [{"id": "x", "regex": "a*"}]}', "matches empty text"),
    ('{"custom_patterns": [{"id": "x y", "regex": "a"}]}', "may only contain"),
    ('{"custom_patterns": [{"id": "x", "regex": "a", "action": "move"}]}', "action must be one of: report, strip"),
    ('{"custom_patterns": [{"id": "x", "regex": "a", "confidence": "sure"}]}', "confidence must be one of"),
    ('{"custom_patterns": [{"id": "x", "regex": "a", "colour": "red"}]}', "unknown key: colour"),
    ('{"custom_phrases": {}}', "custom_phrases must be a list"),
    ('{"custom_phrases": ["a b"]}', r"custom_phrases\[0\] must be an object"),
    ('{"custom_phrases": [{"find": "a b", "by": "c"}]}', r"custom_phrases\[0\] has an unknown key: by"),
    ('{"custom_phrases": [{"find": 1}]}', r"custom_phrases\[0\].find must be a string"),
    ('{"custom_phrases": [{"find": "a b", "match_case": 1}]}', r"custom_phrases\[0\].match_case must be true or false"),
    ('{"custom_phrases": [{"replace": "a b"}]}', "a phrase needs the words to look for"),
    ('{"custom_phrases": [{"find": " "}]}', "a phrase needs the words to look for"),
    ('{"custom_phrases": [{"find": "a"}]}', "only one letter"),
    ('{"custom_phrases": [{"find": "%s"}]}' % ("a b " * 101), "at most 400 characters"),
    ('{"custom_phrases": [{"find": "a b", "replace": "c\\nd"}]}', "must be on one line"),
    ('{"custom_phrases": [{"find": "a b"}, {"find": "A  B"}]}', "is in the list of phrases twice"),
    ('{"custom_phrases": [{"find": "a b", "match_case": true}, {"find": "A B"}]}', "is in the list of phrases twice"),
]


class ConfigTests(ProjectTest):
    def test_no_file(self):
        self.assertEqual(config.load(self.root), config.Config())
        self.assertFalse(config.Config().respect_gitignore)

    def test_mistakes_are_reported(self):
        for text, message in BAD:
            with self.subTest(text=text):
                self.write({".llmscanrc.json": text})
                with self.assertRaisesRegex(config.ConfigError, message):
                    config.load(self.root)

    def test_save_keeps_other_keys(self):
        rule = {"id": "x", "regex": "a", "confidence": "high", "severity": "block"}
        self.write({".llmscanrc.json": json.dumps({"llms": ["grok"], "max_file_size": 5, "custom_patterns": [rule], "exclude": ["a"]})})
        config.save(self.root, {"exclude": ["b"], "respect_gitignore": True})
        self.assertEqual(json.loads((self.root / ".llmscanrc.json").read_text()), {
            "llms": ["grok"], "max_file_size": 5, "custom_patterns": [rule], "exclude": ["b"], "respect_gitignore": True})
        self.assertEqual([p.name for p in self.root.iterdir()], [".llmscanrc.json"])

    def test_save_refuses_bad_settings(self):
        self.write({".llmscanrc.json": "{}"})
        with self.assertRaises(config.ConfigError):
            config.save(self.root, {"custom_patterns": [{"id": "x", "regex": "("}]})
        self.assertEqual((self.root / ".llmscanrc.json").read_text(), "{}")


if __name__ == "__main__":
    unittest.main()
