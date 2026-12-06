import tempfile
import unittest
from pathlib import Path

from agent_loop import Repo
from change import Change, conflict_markers, settle, unresolved

CONFLICT = """package a

<<<<<<< HEAD
func A() int { return 1 }
||||||| merged common ancestors
func A() int { return 0 }
=======
func A() int { return 2 }
>>>>>>> origin/main
"""

HEADING = """Title
=======

Some text with a >>>>>>> in it.
"""


class FakeSandbox:
    def __init__(self, output="exit code 0\nok"):
        self.output, self.calls = output, []

    def run(self, argv, timeout=900):
        self.calls.append(argv)
        return self.output


class MarkersTest(unittest.TestCase):
    def test_finds_a_zdiff3_conflict(self):
        self.assertEqual(conflict_markers(CONFLICT), [3, 5, 7, 9])

    def test_a_heading_underline_is_not_a_marker(self):
        self.assertEqual(conflict_markers(HEADING), [])

    def test_stray_markers(self):
        self.assertEqual(conflict_markers("a\n>>>>>>> origin/main\n"), [2])
        self.assertEqual(conflict_markers("<<<<<<<\nx\n"), [1])
        self.assertEqual(conflict_markers("||||||| base\n"), [1])


class ChangeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "a.go").write_text(CONFLICT)
        (self.root / "CHANGELOG.md").write_text("- one\n- two\n")
        self.repo = Repo(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def change(self, test_command="", output="exit code 0\nok"):
        return Change(self.repo, FakeSandbox(output), test_command)

    def test_unresolved(self):
        self.assertEqual(unresolved(self.repo, ["a.go", "CHANGELOG.md", "missing.go", "../x"]), ["a.go"])

    def test_resolve_with_markers_left_is_not_committed(self):
        c = self.change()
        c.result = {"commit_message": "fix: x", "summary": "done"}
        r = settle(c, "resolve", ["a.go", "CHANGELOG.md"], "chore: merge main into b")
        self.assertEqual(r["commit_message"], "")
        self.assertIn("`a.go`", r["summary"])

    def test_resolved_merge_gets_the_merge_message_and_runs_the_tests(self):
        (self.root / "a.go").write_text("package a\n")
        c = self.change("make test")
        c.result = {"commit_message": "fix: x", "summary": "done"}
        r = settle(c, "resolve", ["a.go"], "chore: merge main into b")
        self.assertEqual(r["commit_message"], "chore: merge main into b")
        self.assertEqual(c.sandbox.calls, [["bash", "-c", "make test"]])

    def test_failing_tests_stop_the_push(self):
        c = self.change("make test", "exit code 2\nFAIL ```x```")
        c.result = {"commit_message": "fix: x", "summary": "done"}
        r = settle(c, "fix", [], "unused")
        self.assertEqual(r["commit_message"], "")
        self.assertIn("````\nexit code 2\nFAIL ```x```\n````", r["summary"])

    def test_giving_up_runs_nothing(self):
        c = self.change("make test")
        c.result = {"commit_message": "", "summary": "cannot"}
        settle(c, "fix", [], "unused")
        self.assertEqual(c.sandbox.calls, [])

    def test_tools(self):
        c = self.change()
        self.assertTrue(c.run({"command": "check"}).startswith("error:"))
        self.assertTrue(c.run({"command": "test"}).startswith("error: this repository has no go.mod"))
        (self.root / "go.mod").write_text("module a\n")
        self.assertTrue(c.run({"command": "test", "packages": "./...; rm -rf /"}).startswith("error:"))
        self.assertTrue(c.run({"command": "test", "run_filter": "a; b"}).startswith("error:"))
        self.assertTrue(c.run({"command": "rm"}).startswith("error:"))
        c.run({"command": "test", "packages": "./a ./b", "run_filter": "TestX"})
        self.assertEqual(c.sandbox.calls[-1], ["go", "test", "-race", "-run", "TestX", "-count=1", "./a", "./b"])
        c2 = self.change("go build ./...")
        c2.run({"command": "check"})
        self.assertEqual(c2.sandbox.calls, [["bash", "-c", "go build ./..."]])
        with self.assertRaises(ValueError):
            c.write_file({"path": ".github/workflows/ci.yml", "content": "x"})
        with self.assertRaises(ValueError):
            c.write_file({"path": ".git/hooks/pre-commit", "content": "x"})
        self.assertEqual(c.write_file({"path": "new/b.go", "content": "package b\n"}), "wrote new/b.go")
        self.assertIn("appears 0 times", c.replace_in_file({"path": "CHANGELOG.md", "old": "three", "new": "x"}))
        self.assertIn("appears 0 times", c.replace_in_file({"path": "CHANGELOG.md", "old": "", "new": "x"}))
        self.assertEqual(c.replace_in_file({"path": "CHANGELOG.md", "old": "- two", "new": "- 2"}), "updated CHANGELOG.md")
        self.assertEqual(c.finish({"commit_message": "m", "summary": "s"}), "recorded; stop now")
        self.assertEqual(c.result, {"commit_message": "m", "summary": "s"})


if __name__ == "__main__":
    unittest.main()
