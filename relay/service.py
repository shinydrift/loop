"""Runs the relay in the background of a Mac: from login on, without a window, and again if it ends.

It is a launch agent of the person who installs it, not a service of the whole Mac. Only those
can use the login keychain, where Claude Code keeps the sign-in.
"""

import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

LABEL = "loop.claude-relay"
AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG = Path.home() / "Library" / "Logs" / "loop-claude-relay.log"
SCRIPT = Path(__file__).resolve().parent / "claude_relay.py"
# What launchd does not set by itself, as it is in the window where the service is installed.
KEPT = ("PATH", "LANG", "CLAUDE_CONFIG_DIR")
KEPT += ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS")
START_SECONDS = 30


def install(claude, env, port, key):
    program = shutil.which(claude)
    if not program:
        sys.exit("Claude Code is not here. Install it, or say where it is with --claude.")
    if len(key) < 16:
        sys.exit(f"Set LOOP_CLAUDE_RELAY_KEY in {env} first, to at least 16 characters.")
    _stop()
    if _answers(port):
        sys.exit(f"Something uses port {port}. If a relay runs in a window, end it there first.")
    # Not where its link leads, as an update of Claude Code changes that.
    command = [sys.executable, str(SCRIPT), "--claude", os.path.abspath(program)]
    settings = {
        "Label": LABEL,
        "ProgramArguments": [*command, "--env", str(env.resolve()), "--port", str(port)],
        "EnvironmentVariables": {name: os.environ[name] for name in KEPT if name in os.environ},
        "RunAtLoad": True,
        "KeepAlive": True,
        # Seconds between starts, if it keeps ending.
        "ThrottleInterval": 10,
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }
    for path in (AGENT, LOG):
        path.parent.mkdir(parents=True, exist_ok=True)
    AGENT.touch(mode=0o600)
    AGENT.write_bytes(plistlib.dumps(settings))
    # In case it was turned off by hand before.
    _launchctl("enable", _target())
    # launchd refuses for a moment after it ended an earlier one.
    for _ in range(10):
        done = _launchctl("bootstrap", _domain(), str(AGENT))
        if done.returncode == 0:
            break
        time.sleep(1)
    else:
        sys.exit(f"macOS did not start it: {done.stderr.strip()}")
    print("Installed. It starts by itself when you log in.")
    status(port, key)


def restart(port, key):
    done = _launchctl("kickstart", "-k", _target())
    if done.returncode:
        sys.exit("It is not installed, or macOS did not start it. Try install.")
    status(port, key)


def uninstall():
    _stop()
    if AGENT.exists():
        AGENT.unlink()
    print(f"Removed. Its log is still there: {LOG}")


def status(port, key):
    """Print how it does. Ends with 1 if loop cannot use it."""
    if _launchctl("print", _target()).returncode:
        sys.exit("The service is not installed.")
    waits_until = time.monotonic() + START_SECONDS
    while not _answers(port) and time.monotonic() < waits_until:
        time.sleep(0.5)
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {key}"}
    )
    # Without the proxy from the environment.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=40) as response:
            print(f"Running, with your Claude plan ({json.load(response)['plan']}). Log: {LOG}")
            return
    except urllib.error.HTTPError as error:
        problem = json.load(error).get("error")
    except (OSError, ValueError):
        problem = "It does not answer."
    sys.exit(f"Not working: {problem} Log: {LOG}")


def _stop():
    if _launchctl("print", _target()).returncode:
        return
    _launchctl("bootout", _target())
    for _ in range(30):
        if _launchctl("print", _target()).returncode:
            return
        time.sleep(1)
    sys.exit("macOS did not end the one that runs. Try again.")


def _answers(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


def _domain():
    return f"gui/{os.getuid()}"


def _target():
    return f"{_domain()}/{LABEL}"


def _launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=60)
