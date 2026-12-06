import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from agent_loop import Repo
from change import Change, Sandbox, clean_merge, conflict_markers, remove_new_files, settle, unresolved
from fakes import git_repo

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


    def test_no_time_left_runs_nothing(self):
        sandbox = Sandbox("nobody", self.root)
        sandbox.deadline = time.monotonic()
        self.assertTrue(sandbox.run(["true"]).startswith("error: no time is left"))


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        git_repo(self.root, {"a.go": "package a\n"})
        self.repo = Repo(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def merging(self):
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True, text=True).stdout
        (self.root / ".git" / "MERGE_HEAD").write_text(head)

    def test_clean_merge_with_passing_tests(self):
        self.merging()
        c = Change(self.repo, FakeSandbox(), "make test")
        self.assertEqual(clean_merge(c, "chore: merge main into b"), "")
        self.assertEqual(c.result["commit_message"], "chore: merge main into b")
        self.assertIn("test command passed", c.result["summary"])
        self.assertEqual(c.sandbox.calls, [["bash", "-c", "make test"]])

    def test_clean_merge_with_failing_tests_goes_to_the_loop(self):
        self.merging()
        c = Change(self.repo, FakeSandbox("exit code 2\nFAIL TestX"), "make test")
        failure = clean_merge(c, "chore: merge main into b")
        self.assertIn("FAIL TestX", failure)
        self.assertEqual(c.result, {})

    def test_nothing_merged(self):
        c = Change(self.repo, FakeSandbox(), "make test")
        self.assertEqual(clean_merge(c, "chore: merge main into b"), "")
        self.assertEqual(c.result["commit_message"], "")
        self.assertEqual(c.sandbox.calls, [])

    def test_files_the_commands_left_are_removed(self):
        (self.root / "old.txt").write_text("x")
        keep = {"old.txt"}
        c = Change(self.repo, FakeSandbox(), "")
        c.write_file({"path": "b_test.go", "content": "package a\n"})
        (self.root / "cover.out").write_text("mode: atomic\n")
        (self.root / "bin").mkdir()
        (self.root / "bin" / "app").write_text("ELF")
        self.assertEqual(remove_new_files(self.repo, keep | c.written), ["bin/app", "cover.out"])
        self.assertTrue((self.root / "old.txt").exists())
        self.assertTrue((self.root / "b_test.go").exists())


if __name__ == "__main__":
    unittest.main()
