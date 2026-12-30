import hashlib
import os
import random
import re
import unittest
from pathlib import Path

from llmscan import cleaner, config, editing, engine
from tests import ProjectTest

OPTIONS = engine.Options()


def edited(before: str, change) -> str:
    """What is saved after a browser has shown a text and it was changed there."""
    text = editing.opened(before.encode())["text"]
    return editing.encoded(before.encode(), change(text)).decode()


class LineEndTests(unittest.TestCase):
    def test_line_ends_of_the_file_stay(self):
        for end in ("\n", "\r\n", "\r"):
            before = end.join(["one", "two", "three", ""])
            self.assertEqual(edited(before, lambda text: text), before)
            self.assertEqual(edited(before, lambda text: text.replace("two", "2\n2b")), end.join(["one", "2", "2b", "three", ""]))
            self.assertEqual(edited(before, lambda text: text[:-1]), end.join(["one", "two", "three"]))
            self.assertEqual(edited(before, lambda text: text + "four"), end.join(["one", "two", "three", "four"]))
        self.assertEqual(edited("one", lambda text: text + "\ntwo"), "one\ntwo")
        self.assertEqual(edited("", lambda text: "one\n"), "one\n")

    def test_a_file_that_mixes_them(self):
        before = "10%\r20%\rdone\nnext\r\nlast"
        self.assertEqual(edited(before, lambda text: text), before)
        self.assertEqual(edited(before, lambda text: text.replace("done", "finished")), "10%\r20%\rfinished\rnext\r\nlast")
        self.assertEqual(edited(before, lambda text: text + "\nmore"), before + "\rmore")
        self.assertEqual(edited(before, lambda text: text.replace("10%\n", "").replace("\nlast", "")), "20%\rdone\nnext")

    def test_every_line_that_stays_keeps_its_own(self):
        choose = random.Random(4)
        for _ in range(300):
            lines = [f"line {i}" for i in range(choose.randrange(1, 30))]
            ends = [choose.choice(["\n", "\n", "\r\n", "\r"]) for _ in lines[:-1]] + [""]
            own = dict(zip(lines, ends))
            new = [line for line in lines if choose.random() > 0.2] or ["only"]
            for i in range(choose.randrange(4)):
                new.insert(choose.randrange(len(new) + 1), f"new {i}")
            saved = edited("".join(map("".join, zip(lines, ends))), lambda text: "\n".join(new))
            pieces = re.split("(\r\n|\n|\r)", saved)
            self.assertEqual(pieces[::2], new)
            for line, end in zip(new, pieces[1::2]):
                if own.get(line):
                    self.assertEqual(end, own[line], line)


class EditingTests(ProjectTest):
    def test_encodings_stay(self):
        for data, name, change, after in (
            ("café\n".encode(), "UTF-8", ("café", "ўзбек 🙂"), "ўзбек 🙂\n".encode()),
            (b"\xef\xbb\xbfone\r\n", "UTF-8 with BOM", ("one", "two"), b"\xef\xbb\xbftwo\r\n"),
            (b"caf\xe9 \x93x\x94\n", "not UTF-8", ("caf", "Caf"), b"Caf\xe9 \x93x\x94\n"),
        ):
            file = editing.opened(data)
            self.assertEqual(file["encoding"], name)
            self.assertEqual(editing.encoded(data, file["text"]), data)
            self.assertEqual(editing.encoded(data, file["text"].replace(*change)), after)
        with self.assertRaisesRegex(cleaner.CleanError, "“ў” cannot be saved, because this file is not in UTF-8"):
            editing.encoded(b"caf\xe9\n", "ў\n")
        with self.assertRaisesRegex(cleaner.CleanError, "a character that cannot be saved"):
            editing.encoded(b"one\n", "\ud800\n")

    def test_what_cannot_be_edited(self):
        self.write({"a.py": "x = 1\n", "binary.txt": b"a\0b", "large.txt": "x" * (editing.MAX_SIZE + 1), "locked.txt": "x"})
        (self.root / "link.py").symlink_to("a.py")
        (self.root / "locked.txt").chmod(0o444)
        self.assertEqual(editing.read(self.root, "a.py"), b"x = 1\n")
        for name, reason in (("binary.txt", "not a text file"), ("large.txt", "larger than 2 MB"), ("link.py", "no longer there"),
                             ("gone.py", "no longer there"), ("../a.py", "not a path inside the project")):
            with self.assertRaisesRegex(cleaner.CleanError, reason):
                editing.read(self.root, name)
        if os.geteuid():
            self.assertEqual(editing.locked(self.root / "locked.txt"), "it is read-only")

    def test_an_edit_that_breaks_a_file(self):
        for name, before, after, line in (
            ("a.json", b'{"a": 1,\n "b": 2}', b'{"a": 1,\n "b": }', 2), ("a.py", b"x = 1\ny = 2\n", b"x = 1\ny = (2\n", 2),
            ("a.json", b"{ // a comment\n}", b"{ // changed\n}", None), ("a.py", b"print 1\n", b"print 2\n", None),
            ("a.json", b'{"a": 1}', b'{"a": 2}', None), ("a.txt", b"(", b"((", None),
        ):
            problem = editing.broken(name, before, after)
            self.assertEqual(problem and problem["line"], line, (name, after))
        self.assertIn("no longer valid JSON", editing.broken("a.json", b"{}", b"{")["text"])

    def test_marks_are_where_a_browser_counts_them(self):
        text = "# 🙂🙂 Generated by Claude\nmodel = 'gpt-4o'  # 🙂 ask Claude\n"
        found = editing.marks("a.py", text, OPTIONS)
        self.assertEqual(found["more"], 0)
        units = text.encode("utf-16-le")
        shown = [(units[2 * m["start"]:2 * m["end"]].decode("utf-16-le"), m["what"], m["confidence"]) for m in found["marks"]]
        self.assertEqual(shown, [("Generated by Claude", "Credits Claude", "high"), ("gpt-4o", "ChatGPT model name", "low"), ("Claude", "Mentions Claude", "low")])
        hidden = engine.Options(baseline=config.Baseline(["a.py:claude-*"]))
        self.assertEqual([m["what"] for m in editing.marks("a.py", text, hidden)["marks"]], ["ChatGPT model name"])
        # A place that is marked for the name of the file as well is marked once.
        named = editing.marks("qwen.py", "qwen = load('qwen')\nload_qwen()\n", OPTIONS, [(0, 4), (13, 17), (25, 29)])["marks"]
        self.assertEqual([(m["start"], m["end"], m["what"]) for m in named], [(0, 4, "Mentions Qwen"), (13, 17, "Mentions Qwen"), (25, 29, "")])
        self.assertEqual([m["cut"] for m in editing.marks("a.py", text, OPTIONS)["marks"]], [True, False, False])
        many = editing.marks("a.md", "Claude\n" * (editing.MAX_MARKS + 5), OPTIONS)
        self.assertEqual((len(many["marks"]), many["more"]), (editing.MAX_MARKS, 5))

    def test_take_out_one_trace(self):
        for name, before, trace, after in (
            ("a.py", "import os\n\n# Generated by Claude\nx = 1\n", "Generated by Claude", "import os\n\nx = 1\n"),
            ("a.py", "s = '🙂'  # Generated by Grok\nx = 1  # Generated by Claude\n", "Generated by Claude", "s = '🙂'  # Generated by Grok\nx = 1\n"),
            ("a.md", "🙂 Written by ChatGPT on Monday.\n", " by ChatGPT", "🙂 Written on Monday.\n"),
        ):
            mark = next(m for m in editing.marks(name, before, OPTIONS)["marks"]
                        if before.encode("utf-16-le")[2 * m["start"]:2 * m["end"]].decode("utf-16-le") == trace)
            part = editing.cut(name, before, OPTIONS, mark["start"])
            units = before.encode("utf-16-le")
            self.assertEqual((units[:2 * part["start"]] + part["text"].encode("utf-16-le") + units[2 * part["end"]:]).decode("utf-16-le"), after)
        with self.assertRaisesRegex(cleaner.CleanError, "nothing here"):
            editing.cut("a.py", "model = 'gpt-4o'\n", OPTIONS, 9)
        text = 'print("Generated by Claude")\n'
        for mark in editing.marks("a.py", text, OPTIONS)["marks"]:
            with self.assertRaisesRegex(cleaner.CleanError, "nothing here|part of the code"):
                editing.cut("a.py", text, OPTIONS, mark["start"])

    def test_save(self):
        self.write({"src/a.py": b"# Generated by Claude\r\nx = 1\r\n"})
        path = self.root / "src/a.py"
        path.chmod(0o755)
        start = editing.version(path.read_bytes())
        self.assertEqual(editing.save(self.root, "src/a.py", "# Generated by Claude\nx = 1\n", start), {"backup": None, "version": start})
        self.assertFalse((self.root / cleaner.BACKUP_DIR).exists())
        saved = editing.save(self.root, "src/a.py", "x = 1\n", start)
        self.assertEqual((path.read_bytes(), path.stat().st_mode & 0o777), (b"x = 1\r\n", 0o755))
        self.assertEqual(saved["version"], editing.version(b"x = 1\r\n"))
        # Somebody else has changed the file in the meantime.
        with self.assertRaisesRegex(cleaner.CleanError, "another program has changed this file"):
            editing.save(self.root, "src/a.py", "x = 2\n", start)
        self.assertEqual(path.read_bytes(), b"x = 1\r\n")
        again = editing.save(self.root, "src/a.py", "x = 3\n", saved["version"])
        # Every save can be undone, the last one first.
        for backup in (again["backup"], saved["backup"]):
            self.assertEqual(cleaner.restore(self.root, backup).edited, ["src/a.py"])
        self.assertEqual(path.read_bytes(), b"# Generated by Claude\r\nx = 1\r\n")

    def test_what_speaks_against_saving(self):
        data, other = b'{"by": "Claude"}\n', b'{"by": "Grok"}\n'
        checksum = editing.version(data)
        self.write({"data/a.json": data, "SHA256SUMS": f"{checksum}  data/a.json\n",
                    "data/b.json": other, "data/deep/SHA256SUMS": f"{editing.version(other)}  ../b.json\n"})
        broken, pinned = editing.save(self.root, "data/a.json", '{"by": }\n', checksum)["problems"]
        self.assertEqual((broken["line"], pinned["line"]), (1, None))
        self.assertIn("recorded in SHA256SUMS", pinned["text"])
        self.assertEqual(len(editing.save(self.root, "data/a.json", '{"by": 1}\n', checksum)["problems"]), 1)
        self.assertEqual((self.root / "data/a.json").read_bytes(), data)
        self.assertTrue(editing.save(self.root, "data/a.json", '{"by": 1}\n', checksum, anyway=True)["backup"])
        self.assertEqual((self.root / "data/a.json").read_bytes(), b'{"by": 1}\n')
        # A list further down is taken to be about the files there.
        self.assertTrue(editing.save(self.root, "data/b.json", '{"by": 1}\n', editing.version(other))["backup"])

    def test_replace_the_same_words_in_many_files(self):
        files = {"a.md": b"By Grok, by Grok.\r\nby grok\r\n", "bom.txt": b"\xef\xbb\xbfby Grok\n", "old.txt": b"caf\xe9 by Grok\n", "none.txt": b"nothing\n", "code.bin": b"\x00by Grok"}
        for name, data in files.items():
            (self.root / name).write_bytes(data)
        os.symlink("a.md", self.root / "link.md")
        paths = [*files, "link.md", "gone.md"]
        outcome, count = editing.Replacement("by Grok", "by Ann").apply(self.root, paths)
        self.assertEqual((outcome.edited, count, outcome.kept), (["a.md", "bom.txt", "old.txt"], 3, []))
        self.assertEqual([(self.root / name).read_bytes() for name in files], [b"By Grok, by Ann.\r\nby grok\r\n", b"\xef\xbb\xbfby Ann\n", b"caf\xe9 by Ann\n", files["none.txt"], files["code.bin"]])
        cleaner.restore(self.root, outcome.backup)
        self.assertEqual({name: (self.root / name).read_bytes() for name in files}, files)

        outcome, count = editing.Replacement("BY GROK", "\u045e\\1", exact=False).apply(self.root, paths)  # not a pattern, and not in every encoding
        self.assertEqual((outcome.edited, count), (["a.md", "bom.txt"], 4))
        self.assertEqual((self.root / "a.md").read_text(encoding="utf-8"), "\u045e\\1, \u045e\\1.\n\u045e\\1\n")
        self.assertEqual([(rel, "not in UTF-8" in reason) for rel, reason in outcome.kept], [("old.txt", True)])
        self.assertEqual(editing.Replacement("nothing", "nothing").apply(self.root, ["none.txt"])[0].edited, [])
        (self.root / "none.txt").chmod(0o444)
        if not os.access(self.root / "none.txt", os.W_OK):  # it is for the superuser
            self.assertIn("none.txt", [rel for rel, _ in editing.Replacement("nothing", "x").apply(self.root, ["none.txt"])[0].kept])

    def test_where_replacing_needs_a_look(self):
        fixed = "by Grok\n"
        self.write({"a.py": "# by Grok\nx = 1\n", "b.py": "x = 'by Grok'\n", "a.json": '{"a": "by Grok"}', "a.js": "// by Grok\nx = 1\n", "b.js": "x = 'by Grok'\n", "c.tex": "by Grok\n", "d.patch": " by Grok\n",
                    "sub/fixed.txt": fixed, "SHA256SUMS": hashlib.sha256(fixed.encode()).hexdigest() + "  sub/fixed.txt\n"})
        def caution(rel, by):
            words = editing.Replacement("by Grok", by)
            return words.caution(self.root, words.edit(self.root, rel))
        self.assertEqual([caution(rel, "by Ann") for rel in ("a.py", "a.json", "a.js")], [None] * 3)
        for rel, by, reason in (("a.py", "\nby Ann", "part of the code"), ("b.py", "by Ann", "part of the code"), ("b.js", "by Ann", "part of the code"), ("a.json", 'by "Ann"', "no longer be valid JSON"),
                                ("c.tex", "by Ann", "this is a paper"), ("d.patch", "by Ann", "this is a patch"), ("sub/fixed.txt", "by Ann", "recorded in SHA256SUMS")):
            with self.subTest(rel=rel):
                self.assertIn(reason, caution(rel, by) or "")

    def test_not_in_a_home_folder(self):
        with self.assertRaisesRegex(cleaner.CleanError, "not a project folder"):
            editing.save(Path.home(), "a.py", "x\n", "")


if __name__ == "__main__":
    unittest.main()
