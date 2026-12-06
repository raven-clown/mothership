import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_loop import Limits, Repo, Tool, echo_content, run_loop, schema, split_effort
from fakes import FakeClient, fallback, git_repo, message, text, thinking, tool_use


def echo_tool(seen: list) -> Tool:
    def run(args):
        seen.append(args["word"])
        return f"echo {args['word']}"
    return Tool("echo", "Echo a word.", schema({"word": {"type": "string"}}, ["word"]), run)


def run(client, tools, **kw):
    return run_loop(client, system="s", user="u", tools=tools, log=lambda _: None, **kw)


class LoopTest(unittest.TestCase):
    def test_runs_tools_and_returns_the_answer(self):
        seen = []
        client = FakeClient([
            message([thinking(), tool_use("1", "echo", {"word": "a"}), tool_use("2", "echo", {"word": "b"})], "tool_use"),
            message([text('{"ok": true}')]),
        ])
        result = run(client, [echo_tool(seen)], limits=Limits())
        self.assertEqual(result.stop, "done")
        self.assertEqual(result.final_text(), '{"ok": true}')
        self.assertEqual(seen, ["a", "b"])
        second = client.requests[1]["messages"]
        self.assertEqual(second[1]["role"], "assistant")
        self.assertEqual(len(second[1]["content"]), 3, "thinking blocks go back unchanged")
        results = second[2]["content"]
        self.assertEqual([r["tool_use_id"] for r in results], ["1", "2"], "all results in one message, in order")
        self.assertEqual(results[0]["content"], "echo a")
        self.assertNotIn("tool_choice", client.requests[0])
        self.assertEqual(client.requests[0]["output_config"]["effort"], "high")
        self.assertEqual(result.turns, 2)

    def test_effort(self):
        client = FakeClient([message([text("x")])])
        run(client, [], limits=Limits(), effort="max")
        self.assertEqual(client.requests[0]["output_config"]["effort"], "max")
        self.assertEqual(split_effort("max look at auth"), ("max", "look at auth"))
        self.assertEqual(split_effort("XHIGH\nfix the race"), ("xhigh", "fix the race"))
        self.assertEqual(split_effort("maximum care please"), ("high", "maximum care please"))
        self.assertEqual(split_effort(""), ("high", ""))

    def test_tool_errors_come_back_as_errors(self):
        client = FakeClient([
            message([tool_use("1", "nope", {}), tool_use("2", "echo", {}), tool_use("3", "echo", "x")], "tool_use"),
            message([text("done")]),
        ])
        run(client, [echo_tool([])], limits=Limits())
        results = client.requests[1]["messages"][2]["content"]
        self.assertTrue(all(r.get("is_error") for r in results))
        self.assertIn("no tool named nope", results[0]["content"])

    def test_turn_cap_asks_for_the_answer_without_tools(self):
        client = FakeClient([
            message([tool_use("1", "echo", {"word": "a"})], "tool_use"),
            message([tool_use("2", "echo", {"word": "b"})], "tool_use"),
            message([text("final")]),
        ])
        result = run(client, [echo_tool([])], limits=Limits(max_turns=2), final_prompt="answer now")
        self.assertEqual(result.stop, "done")
        self.assertTrue(result.limited)
        last = client.requests[2]
        self.assertEqual(last["tool_choice"], {"type": "none"})
        self.assertEqual(last["messages"][-1]["content"][-1], {"type": "text", "text": "answer now"})
        self.assertEqual(last["messages"][-1]["content"][0]["tool_use_id"], "2", "the pending call still gets its result")

    def test_turn_cap_without_a_final_prompt_stops(self):
        client = FakeClient([message([tool_use("1", "echo", {"word": "a"})], "tool_use")])
        result = run(client, [echo_tool([])], limits=Limits(max_turns=1))
        self.assertEqual(result.stop, "limit")
        self.assertEqual(len(client.requests), 1)

    def test_context_and_output_caps(self):
        client = FakeClient([message([tool_use("1", "echo", {"word": "a"})], "tool_use", cache_read=900), message([text("x")])])
        result = run(client, [echo_tool([])], limits=Limits(max_context=1000), final_prompt="now")
        self.assertTrue(result.limited)
        client = FakeClient([message([tool_use("1", "echo", {"word": "a"})], "tool_use", output_tokens=50)])
        self.assertEqual(run(client, [echo_tool([])], limits=Limits(max_output=50)).stop, "limit")

    def test_time_cap(self):
        now = iter([0, 10_000])
        client = FakeClient([message([tool_use("1", "echo", {"word": "a"})], "tool_use"), message([text("x")])])
        result = run(client, [echo_tool([])], limits=Limits(max_seconds=60), final_prompt="now", clock=lambda: next(now))
        self.assertTrue(result.limited)

    def test_tool_output_per_turn_is_capped(self):
        big = Tool("big", "Big output.", schema({}, []), lambda _: "x" * 80)
        client = FakeClient([
            message([tool_use(str(i), "big", {}) for i in range(3)], "tool_use"),
            message([text("ok")]),
        ])
        run(client, [big], limits=Limits(max_turn_output=200))
        results = client.requests[1]["messages"][2]["content"]
        self.assertEqual([r.get("is_error", False) for r in results], [False, False, True])

    def test_pending_tool_output_counts_toward_the_context_cap(self):
        big = Tool("big", "Big output.", schema({}, []), lambda _: "x" * 3000)
        client = FakeClient([message([tool_use("1", "big", {})], "tool_use"), message([text("x")])])
        result = run(client, [big], limits=Limits(max_context=1000), final_prompt="now")
        self.assertTrue(result.limited)

    def test_a_cut_off_answer_is_asked_for_again_once(self):
        client = FakeClient([message([text('{"a": ')], "max_tokens"), message([text('{"a": 1}')])])
        result = run(client, [], limits=Limits())
        self.assertEqual(result.final_text(), '{"a": 1}')
        self.assertEqual(client.requests[1]["messages"][-1]["role"], "user")
        client = FakeClient([message([text("x")], "max_tokens"), message([text("y")], "max_tokens")])
        self.assertEqual(run(client, [], limits=Limits()).stop, "max_tokens")

    def test_refusal_stops_without_running_tools(self):
        seen = []
        client = FakeClient([message([tool_use("1", "echo", {"word": "a"})], "refusal")])
        result = run(client, [echo_tool(seen)], limits=Limits())
        self.assertEqual(result.stop, "refusal")
        self.assertEqual(seen, [])

    def test_fallback_drops_the_declined_attempt(self):
        seen = []
        content = [thinking(), tool_use("1", "echo", {"word": "declined"}), fallback(), thinking(), tool_use("2", "echo", {"word": "kept"})]
        client = FakeClient([message(content, "tool_use"), message([text("ok")])])
        run(client, [echo_tool(seen)], limits=Limits())
        self.assertEqual(seen, ["kept"])
        echoed = client.requests[1]["messages"][1]["content"]
        self.assertEqual([b.type for b in echoed], ["fallback", "thinking", "tool_use"])

    def test_echo_content_without_fallback_keeps_everything(self):
        content = [thinking(), text("a"), tool_use("1", "x", {})]
        self.assertEqual(echo_content(content), content)

    def test_cut_off_calls_are_not_run(self):
        seen = []
        client = FakeClient([message([tool_use("1", "echo", {"word": "a"})], "max_tokens"), message([text("ok")])])
        run(client, [echo_tool(seen)], limits=Limits())
        self.assertEqual(seen, [])
        self.assertTrue(client.requests[1]["messages"][2]["content"][0]["is_error"])

    def test_done_ends_the_loop(self):
        seen = []
        client = FakeClient([message([tool_use("1", "echo", {"word": "a"})], "tool_use")])
        result = run(client, [echo_tool(seen)], limits=Limits(), done=lambda: bool(seen))
        self.assertEqual(result.stop, "done")
        self.assertEqual(len(client.requests), 1)

    def test_pause_turn_continues(self):
        client = FakeClient([message([text("part")], "pause_turn"), message([text("whole")])])
        result = run(client, [], limits=Limits())
        self.assertEqual(result.final_text(), "whole")
        self.assertEqual(client.requests[1]["messages"][-1]["role"], "assistant")

    def test_pause_turn_stops_at_a_cap(self):
        client = FakeClient([message([text("part")], "pause_turn"), message([text("more")], "pause_turn")])
        result = run(client, [], limits=Limits(max_turns=2))
        self.assertEqual(result.stop, "limit")
        self.assertEqual(len(client.requests), 2)


class RepoToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        git_repo(self.root, {
            "a.go": "package a\n\nfunc A() int {\n\treturn 1\n}\n",
            "docs/b.md": "-dash line\nHello\n",
            "empty.txt": "",
        })
        (self.root / "a.go").write_text("package a\n\nfunc A() int {\n\treturn 2\n}\n", newline="\n")
        (Path(self.tmp.name) / "outside.txt").write_text("token")
        self.repo = Repo(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_file(self):
        out = self.repo.read_file({"path": "a.go", "start_line": 4, "end_line": 4})
        self.assertEqual(out, "4\t\treturn 2\n[5 lines in total]")
        self.assertIn("1\tpackage a", self.repo.read_file({"path": "a.go"}))
        self.assertIn("empty", self.repo.read_file({"path": "empty.txt"}))
        self.assertTrue(self.repo.read_file({"path": "a.go", "start_line": 99}).startswith("error:"))

    def test_read_file_at_a_revision(self):
        self.assertIn("return 1", self.repo.read_file({"path": "a.go", "ref": "HEAD"}))
        self.assertTrue(self.repo.read_file({"path": "a.go", "ref": "--output=x"}).startswith("error:"))
        self.assertTrue(self.repo.read_file({"path": "a.go", "ref": "HEAD..HEAD"}).startswith("error:"))

    def test_paths_stay_inside(self):
        for bad in ("../outside.txt", "/etc/passwd", "C:/Windows/win.ini", ".git/config", "docs/../../outside.txt"):
            with self.assertRaises(ValueError, msg=bad):
                self.repo.read_file({"path": bad})
        with self.assertRaises(ValueError):
            self.repo.inside(".github/workflows/ci.yml", writing=True)

    def test_symlinks_out_are_refused(self):
        try:
            os.symlink(Path(self.tmp.name) / "outside.txt", self.root / "link.txt")
        except OSError:
            self.skipTest("symlinks are not available here")
        with self.assertRaises(ValueError):
            self.repo.read_file({"path": "link.txt"})
        self.assertNotIn("link.txt", self.repo.list_files({}))

    def test_list_files(self):
        out = self.repo.list_files({"pattern": "**/*.md"}).splitlines()
        self.assertEqual(out, ["docs/b.md"])
        self.assertEqual(self.repo.list_files({"pattern": "**/*.go"}), "a.go", "**/ also matches the root")
        self.assertEqual(self.repo.list_files({"pattern": "*.md"}), "no files match", "* stays in one directory")
        self.assertEqual(self.repo.list_files({"pattern": "docs/**"}), "docs/b.md")
        self.assertNotIn(".git/", self.repo.list_files({}))
        with self.assertRaises(ValueError):
            self.repo.list_files({"pattern": "../*"})

    def test_search(self):
        self.assertEqual(self.repo.search({"pattern": "return [0-9]"}), "a.go:4:\treturn 2")
        self.assertEqual(self.repo.search({"pattern": "-dash"}), "docs/b.md:1:-dash line", "a leading dash is a pattern, not an option")
        self.assertEqual(self.repo.search({"pattern": "hello", "ignore_case": True, "glob": "docs/*"}), "docs/b.md:2:Hello")
        self.assertEqual(self.repo.search({"pattern": "return", "glob": "**/*.md"}), "no matches")
        (self.root / "new.txt").write_text("untracked needle\n")
        self.assertIn("new.txt:1", self.repo.search({"pattern": "needle"}))

    def test_git_tools(self):
        self.assertIn("first", self.repo.git_log({"path": "a.go"}))
        self.assertTrue(self.repo.git_log({"ref": "--output=/tmp/x"}).startswith("error:"))
        self.assertIn("return 1", self.repo.git_log({"patch": True}))
        self.assertIn("first", self.repo.git_show({"commit": "HEAD"}))
        self.assertTrue(self.repo.git_show({"commit": "-p"}).startswith("error:"))
        self.assertIn("package a", self.repo.git_blame({"path": "a.go", "start_line": 1, "end_line": 1}))

    def test_tool_definitions_are_valid(self):
        for t in self.repo.read_tools():
            p = t.param()
            self.assertEqual(p["input_schema"]["type"], "object")
            for name in p["input_schema"]["required"]:
                self.assertIn(name, p["input_schema"]["properties"])


if __name__ == "__main__":
    unittest.main()
