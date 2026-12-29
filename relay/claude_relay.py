"""Lets loop ask the Claude Code that one person signed in to, in this container.

For each question it starts Claude Code as Anthropic publishes it, with their own sign-in, and
passes on what it answers. It never reads that sign-in. It serves only loop's worker, and only
while that person is the one who uses loop: see "Your own Claude plan" in the README.

Claude Code gets none of its own tools, settings, hooks or memory. It is told which tools loop has,
and can ask for one, but nothing runs here: loop decides about it with its own rules, and runs it.
"""

import argparse
import hmac
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8787
KEY = "LOOP_CLAUDE_RELAY_KEY"
# Shorter than loop waits, so that loop hears what went wrong.
CALL_SECONDS = 280
MAX_BYTES = 20_000_000
SIGN_IN = "Sign in with: docker compose run --rm relay claude auth login --claudeai"
# How Claude Code names the tools of the server that this script plays.
SERVER = "loop"
PREFIX = f"mcp__{SERVER}__"
# An answer in pieces: a line of JSON for each, and a last one with the status and the whole.
LINES = "application/x-ndjson"

# All that Claude Code sees of the environment. Above all no ANTHROPIC_API_KEY, which it
# would use before the plan, and which costs credits.
PASSED_ON = (
    *("PATH", "HOME", "TMPDIR", "LANG", "TZ"),
    *("CLAUDE_CONFIG_DIR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS"),
)
FIXED = {
    # All of loop's tools at once, instead of a tool to search for them.
    "ENABLE_TOOL_SEARCH": "false",
    # Not the connectors of your Claude account.
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    # loop tries again by itself, so that its log shows it.
    "CLAUDE_CODE_MAX_RETRIES": "0",
}
# No file adds anything: no settings, hooks, permissions or CLAUDE.md.
NO_SETTINGS = "--setting-sources="


class Problem(Exception):
    """Why there is no answer. The status tells loop whether to try again, and until says when."""

    def __init__(self, status, text, until=None):
        super().__init__(text)
        self.status = status
        self.until = until


REFUSED, LIMIT, PASSING, TOO_LONG = 422, 429, 503, 504


class Claude:
    def __init__(self, program, folder):
        self.program = program
        self.folder = Path(folder)
        # Always the same and always empty, as Claude Code looks at where it is started.
        self.empty = self.folder / "empty"
        self.empty.mkdir()
        # Set once the plan is used up and a call was paid for as extra usage.
        self.paused_until = 0.0

    def _environment(self, **more):
        kept = {name: os.environ[name] for name in PASSED_ON if name in os.environ}
        return {**kept, **FIXED, **more}

    def check_plan(self):
        """Refuse unless Claude Code is signed in with a Claude plan, and not with an API key."""
        try:
            done = subprocess.run(
                [self.program, NO_SETTINGS, "auth", "status", "--json"],
                env=self._environment(),
                cwd=self.empty,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
            )
            status = json.loads(done.stdout)
        except OSError:
            raise Problem(REFUSED, "Claude Code is not installed where the relay runs.") from None
        except (ValueError, subprocess.TimeoutExpired):
            raise Problem(PASSING, "Claude Code did not say who is signed in.") from None
        if not status.get("loggedIn"):
            raise Problem(REFUSED, f"Claude Code is signed out. {SIGN_IN}")
        if status.get("authMethod") != "claude.ai" or not status.get("subscriptionType"):
            raise Problem(REFUSED, f"Claude Code is not signed in with a Claude plan. {SIGN_IN}")
        return status["subscriptionType"]

    def ask(self, question, say=None):
        """One answer: text, or tools that loop should run. say: gets each piece of the text at
        once, while Claude Code writes it."""
        if time.time() < self.paused_until:
            when = time.strftime("%H:%M UTC", time.gmtime(self.paused_until))
            raise Problem(LIMIT, f"The Claude plan is used up until {when}.", self.paused_until)
        self.check_plan()
        with tempfile.TemporaryDirectory(dir=self.folder) as folder:
            return self._read(self._run(question, Path(folder), say))

    def _run(self, question, folder, say):
        tools, config, system = folder / "tools.json", folder / "mcp.json", folder / "system.txt"
        tools.write_text(json.dumps(question["tools"]))
        system.write_text(question["system"])
        stand_in = {"command": sys.executable, "args": [os.path.abspath(__file__), "--tools"]}
        stand_in["args"].append(str(tools))
        servers = {SERVER: stand_in} if question["tools"] else {}
        config.write_text(json.dumps({"mcpServers": servers}))
        blocks = [{"type": "text", "text": text} for text in question["blocks"]]
        message = {"type": "user", "message": {"role": "user", "content": blocks}}
        command = [
            *(self.program, "-p", "--verbose"),
            *("--input-format", "stream-json", "--output-format", "stream-json"),
            *("--model", question["model"], "--system-prompt-file", str(system)),
            # None of its own tools, and no servers but the stand-in.
            *("--tools", "", "--strict-mcp-config", "--mcp-config", str(config)),
            *(NO_SETTINGS, "--disable-slash-commands", "--no-session-persistence"),
            # Refuses each call, and ends after one answer. So asking for a tool is all it can do.
            *("--permission-mode", "dontAsk", "--max-turns", "1"),
            *(("--include-partial-messages",) if say else ()),
        ]
        # As files, since neither side then has to wait for the other to read.
        asked, wrong = folder / "question.json", folder / "errors.txt"
        asked.write_text(json.dumps(message) + "\n")
        with asked.open() as given, wrong.open("w") as errors:
            running = subprocess.Popen(
                command,
                stdin=given,
                env=self._environment(CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(question["max_tokens"])),
                cwd=self.empty,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
            )
        late = threading.Event()

        def give_up():
            late.set()
            running.kill()

        timer = threading.Timer(CALL_SECONDS, give_up)
        timer.start()
        events = []
        try:
            for line in running.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("type") == "stream_event":
                    if say and (piece := _piece(event)):
                        say(piece)
                    continue
                if event.get("type") == "system" and event.get("subtype") == "init":
                    # Before anything is passed on.
                    self._check_start(event)
                events.append(event)
            running.wait()
        finally:
            timer.cancel()
            running.kill()
            running.wait()
            running.stdout.close()
        if late.is_set():
            raise Problem(TOO_LONG, "Claude Code took too long to answer.")
        if not events:
            print(wrong.read_text()[-2000:], file=sys.stderr, flush=True)
            raise Problem(REFUSED, "Claude Code did not start. The relay's log shows why.")
        return events

    def _read(self, events):
        content, result, limit = [], None, {}
        for event in events:
            kind = event.get("type")
            if kind == "assistant" and event["message"].get("model") != "<synthetic>":
                content += [part for block in event["message"]["content"] if (part := _part(block))]
            elif kind == "rate_limit_event":
                limit = event.get("rate_limit_info") or {}
            elif kind == "result":
                result = event
        if limit.get("isUsingOverage"):
            # This answer was paid for already. The next one is not going to be.
            self.paused_until = limit.get("resetsAt") or time.time() + 3600
        if result is None:
            raise Problem(PASSING, "Claude Code stopped in the middle of an answer.")
        # Running out of turns is how each answer that asks for a tool ends.
        if result.get("is_error") and result.get("subtype") != "error_max_turns":
            text = result.get("result") or "Claude Code could not answer."
            if limit.get("status") == "rejected" and limit.get("resetsAt"):
                raise Problem(LIMIT, text, limit["resetsAt"])
            status = result.get("api_error_status")
            passing = status in (408, 429) or (status or 0) >= 500
            raise Problem(PASSING if passing else REFUSED, text)
        if not content:
            raise Problem(PASSING, "Claude Code gave an empty answer.")
        return {
            "content": content,
            "usage": result["usage"],
            "stop_reason": result.get("stop_reason"),
        }

    def _check_start(self, event):
        """It could have changed with an update, so look at what it says it started with."""
        if others := [name for name in event.get("tools", []) if not name.startswith(PREFIX)]:
            raise Problem(REFUSED, f"Claude Code has tools it must not have: {', '.join(others)}.")
        if event.get("apiKeySource") != "none":
            raise Problem(REFUSED, "Claude Code used an API key, which costs credits.")


def _piece(event):
    """The text that this event adds to the answer, if any. Not its private reasoning."""
    inner = event.get("event") or {}
    delta = inner.get("delta") or {}
    is_text = inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta"
    return delta.get("text") if is_text else None


def _part(block):
    if block["type"] == "text":
        return {"type": "text", "text": block["text"]}
    if block["type"] == "tool_use":
        name = block["name"]
        name = name[len(PREFIX) :] if name.startswith(PREFIX) else name
        return {"type": "tool_use", "id": block["id"], "name": name, "input": block["input"]}
    return None  # Its private reasoning.


def checked(question):
    """The question, if it has the form that loop sends."""
    good = (
        isinstance(question, dict)
        and re.fullmatch(r"claude-[a-z0-9.-]+", str(question.get("model")))
        and isinstance(question.get("system"), str)
        and isinstance(question.get("tools"), list)
        and isinstance(question.get("blocks"), list)
        and question["blocks"]
        and all(isinstance(text, str) and text for text in question["blocks"])
        and type(question.get("max_tokens")) is int
        and question["max_tokens"] > 0
    )
    if not good:
        raise Problem(400, "The relay does not understand this question.")
    return question


def make_server(claude, key, host, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._answer(lambda: {"plan": claude.check_plan()})

        def do_POST(self):
            self._answer(self._ask)

        def _ask(self):
            question = self._question()
            return claude.ask(question, self._say if question.get("stream") is True else None)

        def _say(self, text):
            """Send a piece of the text, each on a line of its own. The whole answer follows."""
            if not self.has_begun:
                self.has_begun = True
                self.send_response(200)
                self.send_header("Content-Type", LINES)
                self.end_headers()
            self.wfile.write(json.dumps({"text": text}).encode() + b"\n")
            self.wfile.flush()

        def _question(self):
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= MAX_BYTES:
                raise Problem(400, "The question is empty or too long.")
            try:
                return checked(json.loads(self.rfile.read(size)))
            except ValueError:
                raise Problem(400, "The relay does not understand this question.") from None

        def _answer(self, work):
            self.has_begun = False
            began, status, wrong = time.monotonic(), 200, ""
            try:
                given = self.headers.get("Authorization") or ""
                if not hmac.compare_digest(given.encode(), f"Bearer {key}".encode()):
                    raise Problem(401, f"The relay has another {KEY}.")
                body = work()
            except Problem as problem:
                status, wrong = problem.status, str(problem)
                body = {"error": wrong, "until": problem.until}
            except ConnectionError:
                # loop stopped waiting, so Claude Code was ended too.
                status, wrong, body = 499, "loop left.", {}
            except Exception as error:
                status, wrong = 500, f"{type(error).__name__}: {error}"
                body = {"error": "The relay failed. Its log shows why."}
            # What was asked and answered is loop's, and private. So only how it went is shown.
            seconds = time.monotonic() - began
            print(time.strftime("%Y-%m-%d %H:%M:%S"), status, f"{seconds:.1f}s", wrong, flush=True)
            data = json.dumps(body).encode()
            try:
                if self.has_begun:
                    # The status was sent before anyone could know it, so it comes with the answer.
                    self.wfile.write(json.dumps({"status": status, "body": body}).encode() + b"\n")
                    return
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except ConnectionError:
                pass  # loop stopped waiting.

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((host, port), Handler)


def play_server(tools):
    """The other half: tells Claude Code which tools there are. It never runs one."""
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        answer = {"jsonrpc": "2.0", "id": request["id"]}
        if request["method"] == "initialize":
            answer["result"] = {
                "protocolVersion": request["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER, "version": "1"},
            }
        elif request["method"] == "tools/list":
            answer["result"] = {"tools": tools}
        else:
            answer["error"] = {"code": -32601, "message": "Not here."}
        print(json.dumps(answer), flush=True)


def main():
    parser = argparse.ArgumentParser(description="Lets loop use the Claude Code in this container.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--claude", default="claude", help="where Claude Code is")
    parser.add_argument("--tools", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.tools:
        play_server(json.loads(args.tools.read_text()))
        return
    key = os.environ.get(KEY, "")
    if len(key) < 16:
        sys.exit(f"Set {KEY} in .env first, to at least 16 characters.")
    # How Docker ends it. An answer under way is lost, and loop asks again.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with tempfile.TemporaryDirectory(prefix="loop-claude-") as folder:
        claude = Claude(args.claude, folder)
        with make_server(claude, key, args.host, args.port) as server:
            try:
                state = f"with the Claude plan ({claude.check_plan()})."
            except Problem as problem:
                # It looks again for each answer, so signing in is enough.
                state = f"but it cannot answer yet. {problem}"
            print(f"Ready, {state}", flush=True)
            server.serve_forever()


if __name__ == "__main__":
    main()
