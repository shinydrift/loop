"""Runs code that an agent wrote, each piece in a sandbox of its own that is thrown away after it.

The sandbox is gVisor: a kernel written in Go that stands between the code and the real kernel.
The code sees no network, no secrets, nothing of other runs, and only the files sent with it.
Its one way out is a socket through which it can ask for packages. See packages/server.py.
This part holds none of loop's code or settings either, so there is little to find for code that
breaks out. It needs nothing but Python itself.

It runs one piece of code at a time. To run more at once, start more of these containers: then each
has a memory limit of its own, which the kernel keeps. In one container, code that takes too much
could get another's ended, because the kernel cannot tell which sandbox the memory belongs to.

One connection is one piece of code. The caller sends JSON, closes its side, and gets JSON back.
What that JSON may hold is up to inside.py. As the code can forge it, the caller has to check it.
"""

import asyncio
import json
import logging
import os
import signal
import socket
import sys
import uuid
from pathlib import Path

FOLDER = Path("/run/sandbox")
# The host name is different in each container.
SOCKET = FOLDER / f"{socket.gethostname()}.sock"
BUNDLE = Path("/tmp/bundle")
STATE = Path("/tmp/runsc")
# Empty if the part that fetches packages does not run.
PACKAGES = "/run/packages"
# inside.py listens there.
REGISTRY = "http://127.0.0.1:3141"

# inside.py ends the code after 120 seconds. This is for when the code stops inside.py from that.
RUN_SECONDS = 140
READ_SECONDS = 10
REQUEST_BYTES = 40_000_000
RESPONSE_BYTES = 16_000_000

MB = 1024 * 1024
LIMITS = {
    # Python and all else stop here, with an error that the agent can read. Node reserves much more
    # than it uses, so node.sh raises the limit for it. Above that, only the container's counts.
    "RLIMIT_AS": (1536 * MB, 8192 * MB),
    "RLIMIT_NPROC": (64, 64),
    "RLIMIT_NOFILE": (256, 256),
    "RLIMIT_CORE": (0, 0),
}
CONFIG = {
    "ociVersion": "1.0.0",
    "process": {
        "user": {"uid": 65534, "gid": 65534},
        "args": ["python3", "-I", "/opt/inside.py"],
        # Exactly these. Nothing is passed on from this server's own environment.
        "env": [
            # First what the code installed.
            "PATH=/tmp/.local/bin:/usr/local/bin:/usr/bin:/bin",
            "HOME=/tmp",
            "PYTHONPATH=/work",
            "PYTHONDONTWRITEBYTECODE=1",
            "PYTHONUNBUFFERED=1",
            "OPENBLAS_NUM_THREADS=1",
            "MPLCONFIGDIR=/tmp/matplotlib",
            "LANG=C.UTF-8",
            f"PIP_INDEX_URL={REGISTRY}/pypi/simple/",
            "PIP_DISABLE_PIP_VERSION_CHECK=1",
            "PIP_NO_CACHE_DIR=1",
            "PIP_RETRIES=1",
            f"UV_DEFAULT_INDEX={REGISTRY}/pypi/simple/",
            "UV_PYTHON_DOWNLOADS=never",
            "UV_CONCURRENT_DOWNLOADS=8",
            f"NPM_CONFIG_REGISTRY={REGISTRY}/npm/",
            # So that "npm install -g" works, and what it installs is found.
            "NPM_CONFIG_PREFIX=/tmp/.local",
            "NODE_PATH=/tmp/.local/lib/node_modules",
            "NPM_CONFIG_AUDIT=false",
            "NPM_CONFIG_FUND=false",
            "NPM_CONFIG_UPDATE_NOTIFIER=false",
            "NPM_CONFIG_FETCH_RETRIES=1",
            "NPM_CONFIG_MAXSOCKETS=8",
        ],
        "cwd": "/work",
        "capabilities": {},
        "noNewPrivileges": True,
        "rlimits": [
            {"type": kind, "soft": soft, "hard": hard} for kind, (soft, hard) in LIMITS.items()
        ],
    },
    "root": {"path": "/rootfs", "readonly": True},
    "hostname": "sandbox",
    "mounts": [
        {"destination": "/proc", "type": "proc", "source": "proc"},
        *(
            {
                "destination": path,
                "type": "tmpfs",
                "source": "tmpfs",
                "options": ["nosuid", "nodev", "mode=1777", f"size={size}m"],
            }
            # Packages go to the first, or with npm to the second.
            for path, size in (("/tmp", 400), ("/work", 256), ("/skills", 64))
        ),
        {
            "destination": PACKAGES,
            "type": "bind",
            "source": PACKAGES,
            "options": ["bind", "ro", "nosuid", "nodev", "noexec"],
        },
    ],
    "linux": {"namespaces": [{"type": t} for t in ("pid", "mount", "ipc", "network", "uts")]},
}
RUNSC = [
    "runsc",
    f"--root={STATE}",
    "--rootless",
    "--network=none",
    # The limits of this container are those of the one sandbox in it.
    "--ignore-cgroups",
    # Files are opened by a separate process, so gVisor's kernel itself has no access to any.
    "--directfs=false",
    # Lets the code connect to the socket for packages, the only one that it can see.
    "--host-uds=open",
]

log = logging.getLogger("sandbox")


async def run(request: bytes) -> bytes | None:
    """What inside.py wrote, or None if it was ended before it could answer."""
    name = f"run-{uuid.uuid4().hex}"
    process = await asyncio.create_subprocess_exec(
        # When memory runs out, the kernel ends a sandbox and not this server.
        *("choom", "-n", "1000", "--", *RUNSC, "run", f"--bundle={BUNDLE}", name),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": os.environ["PATH"]},
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(RUN_SECONDS):
            _, answer = await asyncio.gather(_send(process.stdin, request), _read(process.stdout))
            await process.wait()
        return answer if process.returncode == 0 else None
    except (TimeoutError, ValueError):
        return None
    finally:
        await _end(process, name)


async def _send(stdin: asyncio.StreamWriter, request: bytes) -> None:
    try:
        stdin.write(request)
        await stdin.drain()
        stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        pass  # It ended early. What it wrote tells more.


async def _read(stream: asyncio.StreamReader, limit: int = RESPONSE_BYTES) -> bytes:
    data = bytearray()
    while chunk := await stream.read(65536):
        data += chunk
        if len(data) > limit:
            raise ValueError("too long")
    return bytes(data)


async def _end(process: asyncio.subprocess.Process, name: str) -> None:
    if process.returncode is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()
    # gVisor's own processes leave the group. Each has the name of its sandbox in its command.
    for folder in Path("/proc").glob("[0-9]*"):
        try:
            if name.encode() in (folder / "cmdline").read_bytes():
                os.kill(int(folder.name), signal.SIGKILL)
        except OSError:
            pass
    for path in STATE.glob(f"*{name}*"):
        path.unlink(missing_ok=True)


async def main() -> None:
    BUNDLE.mkdir(exist_ok=True)
    (BUNDLE / "config.json").write_text(json.dumps(CONFIG))
    running = asyncio.Lock()

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(READ_SECONDS):
                request = await _read(reader, REQUEST_BYTES)
            if not request:
                return  # Another sandbox, looking whether this one is still there.
            if running.locked():
                writer.write(b'{"status": "busy"}')
                await writer.drain()
                return
            async with running:
                result = await run(request)
            log.info("ran %s bytes, %s", len(request), "ended early" if result is None else "done")
            writer.write(b'{"status": "ended"}' if result is None else result)
            await writer.drain()
        except (TimeoutError, ValueError, ConnectionError):
            log.warning("dropped a request that was too long, too slow or cut off")
        finally:
            writer.close()

    # A sandbox that works is the condition for taking work.
    if await run(b'{"code": "", "files": {}}') is None:
        sys.exit('gVisor does not start here. See "Running code" in the README.')
    await remove_old_sockets()
    # Under its final name only once it answers, so that no other sandbox takes it for an old one.
    new = SOCKET.with_suffix(".new")
    new.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(answer, new)
    # The worker is another user. Only containers that share this folder get here at all.
    new.chmod(0o666)
    new.rename(SOCKET)
    log.info("ready")
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    async with server:
        await stop.wait()
        SOCKET.unlink(missing_ok=True)


async def remove_old_sockets() -> None:
    """Those of containers that ended without cleaning up."""
    for path in FOLDER.glob("*.sock"):
        try:
            _, writer = await asyncio.open_unix_connection(path)
            writer.close()
        except ConnectionRefusedError:
            path.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    asyncio.run(main())
