"""Ignore rules have to agree with git itself."""

import random
import shutil
import subprocess
import unittest

from llmscan import gitignore
from tests import ProjectTest

PATHS = [
    "a.py", "b.log", "keep.log", "README.md", "build/out.js", "build/keep.js", "src/a.py", "src/build/x.o",
    "src/deep/er/a.py", "src/deep/er/b.log", "docs/a.md", "docs/build", "docs/sub/a.md", "x y/z.txt", "[a].txt",
    "a/b/c/d.txt", "a/x/b/c.txt", "a/b.txt", "foo.txt", "foobar.txt", "dir.d/file", "#note", "!bang", "trail ",
    "src/.hidden", "back\\slash", "ab.c", "a-c.txt", "abc.txt", "a^c.txt",
]
PIECES = ["*.log", "!keep.log", "build", "build/", "/build", "/build/", "src/", "src/*", "!src/a.py", "**/build", "a/**/c",
          "a/**", "**/d.txt", "docs/*.md", "docs/**/*.md", "*", "!*/", "!*.py", "foo?bar.txt", "foo*", "/foo*.txt", "[ab].py",
          "[!a].log", "[^a].log", "\\#note", "\\!bang", "trail\\ ", "trail ", "x y/", "*.d/", "a/*/c.txt", "a/*/b", ".hidden",
          "# comment", "", "   ", "/*", "!/src", "src/deep", "er/", "deep/er", "*/a.md", "\\[a].txt", "[", "[a", "a[b-]c.txt",
          "**", "**/", "/**", "a**b", "***.py", "back\\\\slash", "[a-c].py", "a[^b]c.txt", "ab[.]c", "/", "//", "src//a.py",
          "a[]-]c.txt", "a[\\^]c.txt", "*.t[x]t", "?.py", "??.py", "src/?eep/", "!build/keep.js", "ab*c", "!", "a/b/"]


@unittest.skipUnless(shutil.which("git"), "needs git")
class AgainstGit(ProjectTest):
    def ignored_by_git(self):
        done = subprocess.run(
            ["git", "-c", "core.excludesFile=/dev/null", "check-ignore", "--no-index", "--stdin", "-z"],
            cwd=self.root, input="\0".join(PATHS).encode(), capture_output=True)
        self.assertIn(done.returncode, (0, 1), done.stderr)
        return {p for p in done.stdout.decode().split("\0") if p}

    def test_random_rule_files(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.write({p: "" for p in PATHS})
        pick = random.Random(7)
        for case in range(400):
            top = [pick.choice(PIECES) for _ in range(pick.randint(1, 5))]
            nested = [pick.choice(PIECES) for _ in range(pick.randint(0, 3))]
            newline = pick.choice(["\n", "\r\n"])
            self.write({".gitignore": newline.join(top) + newline, "src/.gitignore": "\n".join(nested)})
            root_rules = gitignore.load(self.root)
            src_rules = gitignore.load(self.root / "src", "src/", root_rules)
            ours = set()
            for path in PATHS:
                rules = src_rules if path.startswith("src/") else root_rules
                if rules.covers(path):
                    ours.add(path)
            self.assertEqual(ours, self.ignored_by_git(), (case, top, nested))


class IgnoreTests(ProjectTest):
    def test_folders_above_the_scanned_one_count(self):
        self.write({".git/HEAD": "", ".gitignore": "/app/web/secret\n*.tmp\n", "app/.gitignore": "!keep.tmp\nweb/gen/\n",
                    "app/web/a.txt": ""})
        rules = gitignore.load_above(self.root / "app/web")
        self.assertTrue(rules.matches("secret", False))
        self.assertTrue(rules.matches("x/y.tmp", False))
        self.assertTrue(rules.matches("gen", True))
        self.assertFalse(rules.matches("gen", False))
        self.assertFalse(rules.matches("keep.tmp", False))
        self.assertFalse(rules.matches("a.txt", False))

    def test_nothing_above_a_repository_root(self):
        self.write({".git/HEAD": ""})
        self.assertIsNone(gitignore.load_above(self.root))
        self.assertIsNone(gitignore.load(self.root))


if __name__ == "__main__":
    unittest.main()
