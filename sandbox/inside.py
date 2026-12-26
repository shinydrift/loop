"""Runs in the sandbox, next to the code: puts the files in place, runs it, and collects the rest.

The code runs as the same user and could tamper with this, so the limits here are for tidy answers.
The ones that protect loop are in server.py and in the worker.
"""

import base64
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

WORK = Path(os.environ.get("SANDBOX_WORK", "/work"))
SCRATCH = Path(os.environ.get("SANDBOX_SCRATCH", "/tmp"))
CODE_SECONDS = float(os.environ.get("SANDBOX_SECONDS", 30))
# Of the output, this much from the start and as much from the end.
OUTPUT_BYTES = 10_000
MAX_FILES = 20
MAX_FILE_BYTES = 1_000_000


def main() -> None:
    request = json.load(sys.stdin)
    given = {path: base64.b64decode(data) for path, data in request["files"].items()}
    for path, data in given.items():
        target = WORK / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    script = SCRATCH / "code.py"
    script.write_text(request["code"])
    # To a file and not a pipe, so that endless output fills this small disk and nothing else.
    with (SCRATCH / "output").open("w+b") as output:
        process = subprocess.Popen(
            [sys.executable, script],
            cwd=WORK,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            status = "finished" if process.wait(CODE_SECONDS) == 0 else "failed"
        except subprocess.TimeoutExpired:
            status = "too_slow"
        try:
            os.killpg(process.pid, signal.SIGKILL)  # Also what it left running.
        except ProcessLookupError:
            pass
        text = shorten(output)
    files, left_out = collect(given)
    json.dump({"status": status, "output": text, "files": files, "left_out": left_out}, sys.stdout)


def shorten(output) -> str:
    size = output.seek(0, os.SEEK_END)
    output.seek(0)
    if size <= 2 * OUTPUT_BYTES:
        return output.read().decode(errors="replace")
    start = output.read(OUTPUT_BYTES).decode(errors="replace")
    output.seek(size - OUTPUT_BYTES)
    end = output.read().decode(errors="replace")
    return f"{start}\n[... {size - 2 * OUTPUT_BYTES} bytes left out ...]\n{end}"


def collect(given: dict[str, bytes]) -> tuple[dict[str, str], list[str]]:
    """The text files that the code made or changed, and the names of what does not fit."""
    files, left_out, room = {}, [], MAX_FILE_BYTES
    for folder, folders, names in os.walk(WORK):
        folders[:] = sorted(name for name in folders if name != "__pycache__")
        for name in sorted(names):
            path = Path(folder, name)
            relative = str(path.relative_to(WORK))
            if path.is_symlink() or not path.is_file():
                continue
            if path.stat().st_size <= room and len(files) < MAX_FILES:
                data = path.read_bytes()
                if given.get(relative) == data:
                    continue
                try:
                    files[relative] = data.decode()
                    room -= len(data)
                    continue
                except UnicodeDecodeError:
                    pass
            if len(left_out) < MAX_FILES:
                left_out.append(relative)
    return files, left_out


if __name__ == "__main__":
    main()
