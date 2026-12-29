"""Which files count as changed."""

import shutil
import subprocess
import unittest

from llmscan import git
from tests import ProjectTest


@unittest.skipUnless(shutil.which("git"), "needs git")
class GitTests(ProjectTest):
    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=self.root,
                       check=True, capture_output=True)

    def test_before_the_first_commit(self):
        self.git("init", "-q")
        self.write({"a.py": "", "b.py": "", ".gitignore": "secret\n", "secret": ""})
        self.git("add", "a.py")
        self.assertEqual(git.changed_files(self.root), [".gitignore", "a.py", "b.py"])
        self.assertEqual(git.changed_files(self.root, staged=True), ["a.py"])

    def test_changes(self):
        self.git("init", "-q", "-b", "main")
        self.write({"a.py": "1", "gone.py": "1", "sub/c.py": "1", "same.py": "1"})
        self.git("add", ".")
        self.git("commit", "-qm", "one")
        self.git("checkout", "-qb", "topic")
        self.write({"a.py": "staged", "sub/caf\u00e9 \u4f60.py": "new"})
        self.git("add", ".")
        self.git("commit", "-qm", "two")
        self.write({"a.py": "staged again"})
        self.git("add", "a.py")
        self.write({"a.py": "on disk", "sub/c.py": "2", "new.py": ""})
        (self.root / "gone.py").unlink()

        self.assertEqual(git.changed_files(self.root), ["a.py", "new.py", "sub/c.py"])
        self.assertEqual(git.changed_files(self.root, staged=True), ["a.py"])
        self.assertEqual(git.changed_files(self.root, base="main"), ["a.py", "sub/caf\u00e9 \u4f60.py"])
        self.assertEqual(git.changed_files(self.root / "sub"), ["c.py"])
        self.assertEqual(git.changed_files(self.root / "sub", base="main"), ["caf\u00e9 \u4f60.py"])
        self.assertEqual(git.read_staged(self.root, "a.py"), b"staged again")
        self.assertEqual(git.read_staged(self.root / "sub", "c.py"), b"1")

    def test_errors(self):
        with self.assertRaisesRegex(git.GitError, "not a git repository"):
            git.changed_files(self.root)
        self.git("init", "-q")
        with self.assertRaises(git.GitError):
            git.changed_files(self.root, base="nowhere")
        with self.assertRaisesRegex(git.GitError, "not a revision"):
            git.changed_files(self.root, base="--output=x")


if __name__ == "__main__":
    unittest.main()
