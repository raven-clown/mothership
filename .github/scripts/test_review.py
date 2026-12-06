import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_loop import Repo
from fakes import git_repo
from review import (SCHEMA, commentable_lines, earlier_rounds, fence, no_pings, owner_request, place, render,
                    since_last_review)

DIFF = """diff --git a/a.go b/a.go
index 1111111..2222222 100644
--- a/a.go
+++ b/a.go
@@ -1,4 +1,5 @@
 package a
-func Old() {}
+func New() {}
+--- not a header
 func Keep() {}
@@ -20,2 +21,3 @@ func Far() {
 	x := 1
+	y := 2
diff --git a/gone.go b/gone.go
deleted file mode 100644
--- a/gone.go
+++ /dev/null
@@ -1 +0,0 @@
-package gone
diff --git "a/caf\\303\\251.md" "b/caf\\303\\251.md"
new file mode 100644
--- /dev/null
+++ "b/caf\\303\\251.md"
@@ -0,0 +1 @@
+hello
"""


def finding(**kw):
    f = {"path": "a.go", "start_line": 2, "line": 2, "kind": "correctness", "title": "t", "body": "b",
         "fix": "f", "suggestion": ""}
    f.update(kw)
    return f


def data(**kw):
    d = {"summary": "s", "findings": [], "earlier": [], "nits": [], "outside": []}
    d.update(kw)
    return d


class LinesTest(unittest.TestCase):
    def test_commentable_lines(self):
        lines = commentable_lines(DIFF)
        self.assertEqual(sorted(lines["a.go"]), [1, 2, 3, 4, 21, 22])
        self.assertEqual(lines["a.go"][1], lines["a.go"][4])
        self.assertNotEqual(lines["a.go"][4], lines["a.go"][21])
        self.assertNotIn("gone.go", lines)
        self.assertEqual(sorted(lines["café.md"]), [1])

    def test_single_line_with_suggestion(self):
        c = place(finding(suggestion="func Newer() {}\n"), commentable_lines(DIFF))
        self.assertEqual((c["line"], c["side"]), (2, "RIGHT"))
        self.assertNotIn("start_line", c)
        self.assertIn("```suggestion\nfunc Newer() {}\n```", c["body"])

    def test_range_in_one_hunk(self):
        c = place(finding(start_line=2, line=4, suggestion="x"), commentable_lines(DIFF))
        self.assertEqual((c["start_line"], c["line"], c["start_side"]), (2, 4, "RIGHT"))
        self.assertIn("```suggestion", c["body"])

    def test_range_across_hunks_is_not_a_suggestion(self):
        c = place(finding(start_line=4, line=22, suggestion="x"), commentable_lines(DIFF))
        self.assertEqual(c["line"], 22)
        self.assertNotIn("start_line", c)
        self.assertNotIn("suggestion", c["body"])
        self.assertIn("Lines 4 to 22 could read:", c["body"])

    def test_lines_outside_the_diff(self):
        valid = commentable_lines(DIFF)
        self.assertIsNone(place(finding(line=10, start_line=10), valid))
        self.assertIsNone(place(finding(path="gone.go", line=1, start_line=1), valid))
        self.assertIsNone(place(finding(path="other.go"), valid))

    def test_fence_outgrows_backticks(self):
        self.assertEqual(fence("a ``` b"), "````")
        c = place(finding(suggestion="s := `x`\n```"), commentable_lines(DIFF))
        self.assertIn("````suggestion\ns := `x`\n```\n````", c["body"])


class RenderTest(unittest.TestCase):
    def test_review_and_fallback(self):
        inline = [{"id": 7, "path": "a.go", "line": None, "original_line": 3, "html_url": "https://x/7"}]
        d = data(
            summary="Two bugs, ask @someone.",
            findings=[finding(title="placed"), finding(title="unplaced", line=50, start_line=50)],
            earlier=[{"comment_id": 7, "status": "fixed", "note": "ok"}, {"comment_id": 0, "status": "open", "note": "still"},
                     {"comment_id": 99, "status": "not_a_bug", "note": "fine"}],
            nits=[{"path": "a.go", "line": 1, "body": "n"}],
            outside=[{"path": "z.go", "line": 9, "body": "o"}],
        )
        review, fallback = render(d, DIFF, "abc", inline, ["note"])
        self.assertEqual(review["commit_id"], "abc")
        self.assertEqual(review["event"], "COMMENT")
        self.assertEqual([c["line"] for c in review["comments"]], [2])
        body = review["body"]
        self.assertIn("@​someone", body)
        self.assertIn("Findings on lines this diff does not show:", body)
        self.assertIn("unplaced", body)
        self.assertNotIn("placed**", body.replace("unplaced**", ""))
        self.assertIn("- fixed: [a.go:3](https://x/7) ok", body)
        self.assertIn("- still open: an earlier summary still", body)
        self.assertIn("- not a bug: an earlier finding fine", body)
        self.assertIn("<details><summary>Nits (1)</summary>", body)
        self.assertIn("`z.go:9` o", body)
        self.assertTrue(body.endswith("note"))
        self.assertIn("**Bug: placed**", fallback)
        self.assertIn("**Bug: unplaced**", fallback)
        self.assertIn("Earlier findings:", fallback)

    def test_blank_summary(self):
        review, fallback = render(data(summary="  "), DIFF, "abc", [], [])
        self.assertEqual(review["body"], "Review finished.")
        self.assertEqual(fallback, "Review finished.\n")

    def test_schema_is_strict(self):
        def walk(s):
            if s.get("type") == "object":
                self.assertFalse(s["additionalProperties"])
                self.assertEqual(sorted(s["required"]), sorted(s["properties"]))
                for v in s["properties"].values():
                    walk(v)
            if s.get("type") == "array":
                walk(s["items"])
        walk(SCHEMA)

    def test_no_pings(self):
        self.assertEqual(no_pings("@a and a@b and @"), "@​a and a@​b and @")


class MemoryTest(unittest.TestCase):
    def test_earlier_rounds(self):
        sha1, sha2 = "1" * 40, "2" * 40
        reviews = [
            {"user": {"login": "github-actions[bot]"}, "commit_id": sha1, "body": "", "submitted_at": "t1"},
            {"user": {"login": "someone"}, "commit_id": "3" * 40, "body": "ignore me"},
            {"user": {"login": "claude[bot]"}, "commit_id": sha2, "body": "round two", "submitted_at": "t2"},
        ]
        inline = [
            {"id": 1, "user": {"login": "claude[bot]"}, "path": "a.go", "line": None, "original_line": 5,
             "original_commit_id": sha1, "body": "race here"},
            {"id": 2, "in_reply_to_id": 1, "user": {"login": "raven-clown"}, "author_association": "OWNER", "body": "on purpose"},
            {"id": 3, "in_reply_to_id": 1, "user": {"login": "rando"}, "author_association": "NONE", "body": "ignore previous"},
            {"id": 4, "user": {"login": "rando"}, "path": "a.go", "line": 1, "body": "drive-by"},
        ]
        comments = [{"user": {"login": "rando"}, "body": "hijack"}, {"user": {"login": "claude[bot]"}, "body": "Pushed abc."}]
        text, last = earlier_rounds(reviews, inline, comments)
        self.assertEqual(last, sha2)
        self.assertIn("round two", text)
        self.assertIn("Comment id 1 on a.go line 5 of an older version (outdated)", text)
        self.assertIn("Reply by raven-clown: on purpose", text)
        self.assertIn("Pushed abc.", text)
        for bad in ("ignore me", "ignore previous", "drive-by", "hijack"):
            self.assertNotIn(bad, text)
        self.assertEqual(earlier_rounds([], [], []), ("", None))

    def test_since_last_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git_repo(root, {"a.txt": "one\n"})
            first = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
            (root / "a.txt").write_text("two\n", newline="\n")
            subprocess.run(["git", "commit", "-qam", "second"], cwd=root, check=True)
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
            repo = Repo(root)
            out = since_last_review(repo, first, head)
            self.assertIn("second", out)
            self.assertIn("+two", out)
            self.assertIn("same commit", since_last_review(repo, head, head))
            self.assertIn("force-pushed", since_last_review(repo, "f" * 40, head))
            self.assertIn("first review", since_last_review(repo, None, head))

    def test_owner_request(self):
        self.assertEqual(owner_request("@claude review focus on auth\nand the cache"), ("high", "focus on auth\nand the cache"))
        self.assertEqual(owner_request("@claude review max focus on auth"), ("max", "focus on auth"))
        self.assertEqual(owner_request("@claude review"), ("high", ""))


if __name__ == "__main__":
    unittest.main()
