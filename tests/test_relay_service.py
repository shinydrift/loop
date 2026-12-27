"""Installing the relay on a Mac, with a stand-in for launchctl that really runs it."""

import importlib.util
import os
import plistlib
import signal
import socket
import subprocess
import sys

import pytest
from test_plan import KEY, SCRIPT, StandIn, script  # noqa: F401

# Keeps the process that a real launchd would. "print" and "bootout" fail if there is none.
LAUNCHCTL = """#!{python}
import json, os, plistlib, signal, subprocess, sys
from pathlib import Path
here = Path(__file__).parent
running, busy = here / "running.json", here / "busy"
command, *args = sys.argv[1:]

def start(path):
    plan = plistlib.loads(Path(path).read_bytes())
    log = open(plan["StandardOutPath"], "a")
    env = {{"HOME": os.environ["HOME"], **plan["EnvironmentVariables"]}}
    child = subprocess.Popen(
        plan["ProgramArguments"], env=env, stdout=log, stderr=log, start_new_session=True
    )
    running.write_text(json.dumps([child.pid, path]))

if command == "bootstrap":
    if busy.exists():
        busy.unlink()
        sys.exit("Bootstrap failed: 5: Input/output error")
    start(args[1])
elif command != "enable":
    if not running.exists():
        sys.exit(113)
    pid, path = json.loads(running.read_text())
    if command in ("bootout", "kickstart"):
        os.kill(pid, signal.SIGTERM)
        running.unlink()
    if command == "kickstart":
        import time
        time.sleep(1)
        start(path)
"""


@pytest.fixture
def mac(tmp_path, monkeypatch):
    claude = StandIn(tmp_path)
    launchctl = tmp_path / "launchctl"
    launchctl.write_text(LAUNCHCTL.format(python=sys.executable))
    launchctl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LOOP_SLACK_BOT_TOKEN", "a-secret")
    spec = importlib.util.spec_from_file_location("service", SCRIPT.with_name("service.py"))
    service = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(service)
    service.START_SECONDS = 10
    service.claude = claude
    service.env = tmp_path / ".env"
    service.env.write_text(f"LOOP_CLAUDE_RELAY_KEY={KEY}\n")
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        service.port = free.getsockname()[1]
    yield service
    service.uninstall()


def install(mac):
    mac.install("claude", mac.env, mac.port, KEY)


def test_it_is_installed_restarted_and_removed(mac, capsys, tmp_path):
    (tmp_path / "busy").touch()  # As after an earlier one ended.
    install(mac)
    assert "Running, with your Claude plan (max)" in capsys.readouterr().out
    assert mac.AGENT.stat().st_mode & 0o777 == 0o600
    settings = plistlib.loads(mac.AGENT.read_bytes())
    assert settings["KeepAlive"] and settings["RunAtLoad"]
    assert "a-secret" not in str(settings) and KEY not in str(settings)
    mac.restart(mac.port, KEY)
    install(mac)  # Again, over the one that runs.
    assert capsys.readouterr().out.count("Running") == 2
    mac.uninstall()
    assert not mac.AGENT.exists() and mac.LOG.exists()
    with pytest.raises(SystemExit, match="not installed"):
        mac.status(mac.port, KEY)
    with pytest.raises(SystemExit, match="install"):
        mac.restart(mac.port, KEY)


def test_a_new_sign_in_and_key_count_without_a_restart(mac, capsys):
    mac.claude.plan([], status={"loggedIn": False})
    with pytest.raises(SystemExit, match="signed out"):
        install(mac)
    mac.claude.plan([])
    mac.status(mac.port, KEY)
    mac.env.write_text("LOOP_CLAUDE_RELAY_KEY=another-key-for-the-tests\n")
    with pytest.raises(SystemExit, match="another LOOP_CLAUDE_RELAY_KEY"):
        mac.status(mac.port, KEY)
    mac.status(mac.port, "another-key-for-the-tests")
    mac.env.write_text("")
    with pytest.raises(SystemExit, match="finds no LOOP_CLAUDE_RELAY_KEY"):
        mac.status(mac.port, "")


def test_what_has_to_be_there_first(mac):
    with pytest.raises(SystemExit, match="LOOP_CLAUDE_RELAY_KEY"):
        mac.install("claude", mac.env, mac.port, "short")
    with pytest.raises(SystemExit, match="Claude Code is not here"):
        mac.install("no-such-program", mac.env, mac.port, KEY)
    with (
        socket.create_server(("127.0.0.1", mac.port)),
        pytest.raises(SystemExit, match="runs in a window"),
    ):
        install(mac)
    assert not mac.AGENT.exists()


def test_it_leaves_nothing_behind_when_macos_ends_it(mac, tmp_path):
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    relay = subprocess.Popen(
        [sys.executable, SCRIPT, "--env", mac.env, "--port", str(mac.port)],
        env={**os.environ, "TMPDIR": str(temporary)},
        stdout=subprocess.PIPE,
        text=True,
    )
    assert "Ready" in relay.stdout.readline() and list(temporary.iterdir())
    relay.send_signal(signal.SIGTERM)
    assert relay.wait(timeout=10) == 0 and not list(temporary.iterdir())


def test_temporary_folders_that_macos_cleared_away_come_back(script, tmp_path):  # noqa: F811
    claude = StandIn(tmp_path)
    relay = script.Claude(str(claude.program), tmp_path / "gone")
    assert relay.check_plan() == "max"
    question = {"model": "claude-opus-5-6", "system": "", "tools": [], "blocks": ["hi"]}
    assert relay.ask({**question, "max_tokens": 5})["content"][0]["text"] == "noon"
