"""Stand-ins for the Messages API client and its response objects, for the tests."""

import copy
import subprocess
from pathlib import Path
from types import SimpleNamespace


def text(t: str):
    return SimpleNamespace(type="text", text=t)


def thinking():
    return SimpleNamespace(type="thinking", thinking="", signature="sig")


def tool_use(id: str, name: str, input):
    return SimpleNamespace(type="tool_use", id=id, name=name, input=input)


def fallback():
    return SimpleNamespace(type="fallback", **{"from": {"model": "a"}}, to={"model": "b"})


def message(content: list, stop: str = "end_turn", input_tokens: int = 100, output_tokens: int = 10, cache_read: int = 0):
    usage = SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens,
                            cache_read_input_tokens=cache_read, cache_creation_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=stop, usage=usage, model="claude-opus-5-5")


class _Stream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.msg


class FakeClient:
    """Returns the scripted responses in order and keeps a copy of every request."""

    def __init__(self, responses: list):
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **params):
        self.requests.append(copy.deepcopy(params))
        if not self.responses:
            raise AssertionError("more requests than scripted responses")
        return _Stream(self.responses.pop(0))


def git_repo(root: Path, files: dict[str, str]) -> None:
    """Make a git repository in root with one commit holding files."""
    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("config", "core.autocrlf", "false")
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, newline="\n")
    git("add", "-A")
    git("commit", "-q", "-m", "first")
