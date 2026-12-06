"""The Messages API tool loop and the read-only repository tools that review.py and
change.py share.

The tools reach only files inside one checkout, through plain file reads and a fixed set of
git subcommands with checked arguments. They hold no GitHub token and make no network calls.
"""

import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

MODEL = "claude-opus-5-5"
# Adaptive thinking already decides how much to think on each turn; effort sets how far it
# may go. The owner can ask for another level per run, see split_effort.
EFFORT = "high"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MAX_READ_LINES = 2000
MAX_TOOL_OUTPUT = 30_000
MAX_MATCHES = 300
MAX_FILES = 1000
# A revision or a range such as HEAD~3, origin/main, MERGE_HEAD or abc123..HEAD. It never
# starts with "-", so git cannot read it as an option.
REV = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/~^-]*(\.\.\.?[A-Za-z0-9_][A-Za-z0-9._/~^-]*)?$")


CUT_OFF = "Your last response hit the output limit before it was complete. Give it again, more briefly."


def split_effort(text: str) -> tuple[str, str]:
    """Take an effort level off the front of the owner's text: "max look at auth" gives ("max", "look at auth")."""
    parts = text.strip().split(maxsplit=1)
    if parts and parts[0].lower() in EFFORTS:
        return parts[0].lower(), parts[1].strip() if len(parts) > 1 else ""
    return EFFORT, text.strip()


def clip(text: str, limit: int = MAX_TOOL_OUTPUT) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n[cut: {len(text) - limit} more characters]"


def glob_regex(pattern: str) -> re.Pattern:
    """A glob as a regular expression: ** crosses directories, * and ? stay inside one."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out)


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    run: Callable[[dict], str]

    def param(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.schema}


def schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


class Repo:
    """A checkout the tools may read. Paths are relative to root and never leave it."""

    def __init__(self, root: Path):
        self.root = root.resolve()

    def rel(self, path: str) -> str:
        """Check a path lexically, without touching the disk, and return it relative to root."""
        p = PurePosixPath(path.replace("\\", "/"))
        if p.is_absolute() or ".." in p.parts or (p.parts and p.parts[0].endswith(":")):
            raise ValueError(f"{path} is outside the repository")
        if ".git" in p.parts:
            raise ValueError(".git is off limits")
        return p.as_posix()

    def inside(self, path: str, writing: bool = False) -> Path:
        """Resolve a path on disk, following symlinks, and refuse anything outside root."""
        p = (self.root / self.rel(path)).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError(f"{path} is outside the repository")
        rel = p.relative_to(self.root).as_posix()
        if rel == ".git" or rel.startswith(".git/") or "/.git/" in f"/{rel}/":
            raise ValueError(".git is off limits")
        if writing and (rel == ".github/workflows" or rel.startswith(".github/workflows/")):
            raise ValueError("workflow files cannot be changed here")
        return p

    def git(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
        env = {**os.environ, "GIT_PAGER": "cat", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
        return subprocess.run(
            ["git", "--no-pager", *args], cwd=self.root, capture_output=True, text=True,
            errors="replace", timeout=timeout, env=env,
        )

    # Tools. Each takes the model's input dict and returns text; errors come back as text
    # starting with "error:" so the model can correct itself.

    def read_file(self, args: dict) -> str:
        path = str(args["path"])
        start = max(int(args.get("start_line") or 1), 1)
        end_arg = int(args.get("end_line") or 0)
        ref = str(args.get("ref") or "")
        if ref:
            if not REV.match(ref) or ".." in ref:
                return "error: ref must be a single revision such as HEAD, origin/main or a commit hash"
            done = self.git("show", "--no-textconv", "--end-of-options", f"{ref}:{self.rel(path)}")
            if done.returncode != 0:
                return f"error: {done.stderr.strip()[:500]}"
            text = done.stdout
        else:
            p = self.inside(path)
            if not p.is_file():
                return f"error: {path} is not a file"
            text = p.read_text(errors="replace")
        if "\0" in text[:8000]:
            return f"error: {path} is a binary file"
        lines = text.splitlines()
        if not lines:
            return f"{path} is empty"
        end = end_arg if end_arg > 0 else start + MAX_READ_LINES - 1
        end = min(end, start + MAX_READ_LINES - 1, len(lines))
        if start > len(lines):
            return f"error: {path} has {len(lines)} lines"
        body = "\n".join(f"{i}\t{lines[i - 1]}" for i in range(start, end + 1))
        return clip(body + (f"\n[{len(lines)} lines in total]" if end < len(lines) or start > 1 else ""))

    def list_files(self, args: dict) -> str:
        pattern = str(args.get("pattern") or "**/*")
        self.rel(pattern)
        match = glob_regex(pattern)
        out = []
        # os.walk without following symlinks, so a link to / or a loop cannot make the walk endless.
        for top, dirs, files in os.walk(self.root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d != ".git")
            for name in sorted(files):
                rel = (Path(top) / name).relative_to(self.root).as_posix()
                if not match.fullmatch(rel):
                    continue
                try:
                    if not self.inside(rel).is_file():
                        continue
                except ValueError:
                    continue
                out.append(rel)
                if len(out) >= MAX_FILES:
                    return "\n".join(out + ["[more files not shown]"])
        return "\n".join(out) or "no files match"

    def search(self, args: dict) -> str:
        pattern = str(args["pattern"])
        glob = str(args.get("glob") or "")
        cmd = ["grep", "-n", "-I", "-E", "--untracked", "--no-color", "--full-name"]
        if args.get("ignore_case"):
            cmd.append("-i")
        cmd += ["-e", pattern, "--"]
        if glob:
            self.rel(glob)
            cmd.append(f":(glob){glob}")
        done = self.git(*cmd)
        if done.returncode == 1 and not done.stderr:
            return "no matches"
        if done.returncode != 0:
            return f"error: {done.stderr.strip()[:500]}"
        hits = [line[:300] for line in done.stdout.splitlines()]
        more = len(hits) - MAX_MATCHES
        return clip("\n".join(hits[:MAX_MATCHES]) + (f"\n[{more} more matches not shown]" if more > 0 else ""))

    def git_log(self, args: dict) -> str:
        path = str(args.get("path") or "")
        ref = str(args.get("ref") or "HEAD")
        count = min(max(int(args.get("max_count") or 20), 1), 100)
        if not REV.match(ref):
            return "error: ref must be a revision or a range such as HEAD or origin/main..HEAD"
        cmd = ["log", "--no-color", "--no-ext-diff", "--date=short", "--format=%h %ad %an%n    %s", "-n", str(count)]
        if args.get("patch"):
            cmd += ["-p", "--no-textconv"]
        cmd += ["--end-of-options", ref, "--"]
        if path:
            cmd.append(self.rel(path))
        done = self.git(*cmd)
        if done.returncode != 0:
            return f"error: {done.stderr.strip()[:500]}"
        return clip(done.stdout) or "no commits"

    def git_show(self, args: dict) -> str:
        ref = str(args["commit"])
        if not REV.match(ref) or ".." in ref:
            return "error: commit must be a single revision"
        done = self.git("show", "--no-color", "--no-ext-diff", "--no-textconv", "--stat", "--patch", "--end-of-options", ref)
        if done.returncode != 0:
            return f"error: {done.stderr.strip()[:500]}"
        return clip(done.stdout)

    def git_blame(self, args: dict) -> str:
        path = self.rel(str(args["path"]))
        start = max(int(args.get("start_line") or 1), 1)
        end = int(args.get("end_line") or 0)
        end = end if end >= start else start + 99
        done = self.git("blame", "--date=short", "-L", f"{start},{min(end, start + 499)}", "--", path)
        if done.returncode != 0:
            return f"error: {done.stderr.strip()[:500]}"
        return clip(done.stdout)

    def read_tools(self) -> list[Tool]:
        return [
            Tool("read_file", "Read a text file with line numbers. With ref, read it at that revision instead of the working tree.", schema({
                "path": {"type": "string", "description": "Path relative to the repository root."},
                "start_line": {"type": "integer", "description": "First line, counted from 1."},
                "end_line": {"type": "integer", "description": f"Last line; 0 means {MAX_READ_LINES} lines from start_line."},
                "ref": {"type": "string", "description": "A revision such as a commit hash, origin/main or MERGE_HEAD. Empty for the working tree."},
            }, ["path"]), self.read_file),
            Tool("list_files", "List files matching a glob pattern, such as internal/**/*.go.", schema({
                "pattern": {"type": "string", "description": "Glob relative to the repository root. Default **/*."},
            }, []), self.list_files),
            Tool("search", "Search file contents with git grep and return path:line: text for each match.", schema({
                "pattern": {"type": "string", "description": "POSIX extended regular expression, as in grep -E."},
                "glob": {"type": "string", "description": "Only files matching this glob, such as **/*.go."},
                "ignore_case": {"type": "boolean"},
            }, ["pattern"]), self.search),
            Tool("git_log", "List commits, newest first, optionally only those touching one path, optionally with their patches.", schema({
                "path": {"type": "string"},
                "ref": {"type": "string", "description": "A revision or range, such as HEAD or origin/main..HEAD. Default HEAD."},
                "max_count": {"type": "integer", "description": "At most 100. Default 20."},
                "patch": {"type": "boolean", "description": "Include each commit's diff."},
            }, []), self.git_log),
            Tool("git_show", "Show one commit's message and diff.", schema({
                "commit": {"type": "string"},
            }, ["commit"]), self.git_show),
            Tool("git_blame", "Show which commit last changed each line in a range of a file.", schema({
                "path": {"type": "string"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer", "description": "At most 500 lines after start_line."},
            }, ["path"]), self.git_blame),
        ]


@dataclass
class Limits:
    max_turns: int = 80
    # Input tokens of one request, cached or not: how full the context is.
    max_context: int = 600_000
    # Output tokens over the whole loop, thinking included.
    max_output: int = 400_000
    # Wall-clock time, kept under the job's timeout so a long run still answers.
    max_seconds: int = 45 * 60
    # Characters of tool output added in one turn, so many calls at once cannot overflow the context.
    max_turn_output: int = 150_000


@dataclass
class LoopResult:
    stop: str  # done, refusal, limit, or the API's stop reason
    message: object = None
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    calls: list[str] = field(default_factory=list)
    # True when a cap was reached and the answer was asked for with tools turned off.
    limited: bool = False

    def final_text(self) -> str:
        texts = [b.text for b in (self.message.content if self.message else []) if b.type == "text"]
        return texts[-1] if texts else ""


def echo_content(content: list) -> list:
    """The blocks of a response to send back next turn.

    After a refusal part-way through a response, the API switches to a fallback model and
    marks the switch with a fallback block. Thinking and tool calls from before the last
    switch belong to the declined attempt: they are not sent back and the tools are not run.
    """
    last = max((i for i, b in enumerate(content) if b.type == "fallback"), default=-1)
    dropped = {"thinking", "redacted_thinking", "tool_use", "server_tool_use"}
    return [b for i, b in enumerate(content) if i >= last or b.type not in dropped]


def context_size(usage) -> int:
    return (usage.input_tokens or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0) + (
        getattr(usage, "cache_creation_input_tokens", 0) or 0)


def call_tool(tools: dict[str, Tool], block) -> dict:
    tool = tools.get(block.name)
    try:
        if tool is None:
            raise ValueError(f"no tool named {block.name}")
        if not isinstance(block.input, dict):
            raise ValueError("the input must be an object")
        out = tool.run(block.input)
        error = out.startswith("error:")
    except (KeyError, TypeError) as e:
        out, error = f"error: missing or wrong argument: {e}", True
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        out, error = f"error: {e}", True
    result = {"type": "tool_result", "tool_use_id": block.id, "content": clip(out)}
    if error:
        result["is_error"] = True
    return result


def run_loop(
    client,
    *,
    system: str,
    user: str,
    tools: list[Tool],
    limits: Limits,
    output_format: dict | None = None,
    final_prompt: str | None = None,
    done: Callable[[], bool] = lambda: False,
    max_tokens: int = 128_000,
    log: Callable[[str], None] = print,
    clock: Callable[[], float] = time.monotonic,
    effort: str = EFFORT,
) -> LoopResult:
    """Run the model with tools until it answers without calling one.

    When a cap is reached, final_prompt (if given) asks for the answer with tools turned
    off; otherwise the loop stops with stop "limit". done() lets a tool end the loop.
    """
    by_name = {t.name: t for t in tools}
    messages: list[dict] = [{"role": "user", "content": user}]
    result = LoopResult(stop="")
    output_config: dict = {"effort": effort}
    if output_format:
        output_config["format"] = output_format
    closing = retried = False
    started = clock()

    def capped(context: int) -> bool:
        return (result.turns >= limits.max_turns or context >= limits.max_context
                or result.output_tokens >= limits.max_output or clock() - started >= limits.max_seconds)

    while True:
        params = dict(
            model=MODEL,
            max_tokens=max_tokens,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            # Caches the conversation so far; each turn reads the last turn's prefix.
            cache_control={"type": "ephemeral"},
            output_config=output_config,
            system=system,
            tools=[t.param() for t in tools],
            messages=messages,
        )
        if closing:
            params["tool_choice"] = {"type": "none"}
        with client.beta.messages.stream(**params) as stream:
            message = stream.get_final_message()
        result.message = message
        result.turns += 1
        result.input_tokens += context_size(message.usage)
        result.output_tokens += message.usage.output_tokens or 0

        if message.stop_reason == "refusal":
            result.stop = "refusal"
            return result
        content = echo_content(message.content)
        if message.stop_reason == "pause_turn":
            if capped(context_size(message.usage) + (message.usage.output_tokens or 0)):
                result.stop = "limit"
                return result
            messages.append({"role": "assistant", "content": content})
            continue
        calls = [b for b in content if b.type == "tool_use"]
        if not calls and message.stop_reason == "max_tokens" and not retried:
            # The answer was cut off; ask once for it again rather than lose the whole run.
            retried = True
            messages.append({"role": "assistant", "content": content})
            messages.append({"role": "user", "content": CUT_OFF})
            continue
        if not calls:
            result.stop = "done" if message.stop_reason == "end_turn" else message.stop_reason
            return result
        if closing:
            result.stop = "limit"
            return result

        messages.append({"role": "assistant", "content": content})
        results = []
        spent = 0
        for block in calls:
            if message.stop_reason == "max_tokens":
                # The last call may be cut off, so none of this turn's calls run.
                results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                                "content": "error: the response hit max_tokens before the call was complete; make it again"})
                continue
            result.calls.append(block.name)
            log(f"turn {result.turns}: {block.name} {str(block.input)[:200]}")
            out = call_tool(by_name, block)
            if spent + len(out["content"]) > limits.max_turn_output:
                out = {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                       "content": "error: too much tool output in one turn; ask again for less, such as a line range"}
            spent += len(out["content"])
            results.append(out)
        if done():
            result.stop = "done"
            return result

        # The next request holds this one, its output and the new tool results (about 3 characters a token).
        next_context = context_size(message.usage) + (message.usage.output_tokens or 0) + spent // 3
        if capped(next_context):
            if final_prompt is None:
                result.stop = "limit"
                return result
            log(f"limit reached after {result.turns} turns, asking for the answer")
            results.append({"type": "text", "text": final_prompt})
            closing = result.limited = True
        messages.append({"role": "user", "content": results})
