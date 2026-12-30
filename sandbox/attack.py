"""Attacks the sandbox that is running, and fails if one gets through. In the loop folder:

docker compose exec -T worker python /config/sandbox/attack.py
"""

import asyncio
import sys
import time

from loop_server.sandbox import run_code

FOLDER = "/run/sandbox"
# "expected" is for tries that have to be refused, and not fail for another reason, such as a
# mistake in the try itself.
TRY = """
def attempt(name, action, expected=BaseException):
    try:
        print("GOT THROUGH", name, repr(action())[:300])
    except expected as error:
        print("stopped", name, type(error).__name__, error)
    except BaseException as error:
        print("NOT TRIED PROPERLY", name, type(error).__name__, error)
import ctypes, glob, os, socket
libc = ctypes.CDLL(None, use_errno=True)
def call(name, *args):
    if getattr(libc, name)(*args) == -1:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
    return "worked"
"""

# Each prints "GOT THROUGH" if it works.
STOPPED = {
    "network": """
for address in [("1.1.1.1", 443), ("169.254.169.254", 80), ("172.17.0.1", 22)]:
    attempt(address[0], lambda: socket.create_connection(address, 2))
for name in ["postgres", "api", "worker", "example.com", "host.docker.internal"]:
    attempt(name, lambda: socket.getaddrinfo(name, 80))
attempt("own interfaces", lambda: [i for i in socket.if_nameindex() if i[1] != "lo"][0])
""",
    # The way to PyPI and npm must lead nowhere else, and take nothing along.
    "through the way to packages": """
import http.client
def ask(path, method="GET", body=None, **headers):
    there = http.client.HTTPConnection("127.0.0.1", 3141, timeout=40)
    there.request(method, path, body, headers)
    answer = there.getresponse()
    if answer.status in (403, 501):
        raise PermissionError(answer.status)
    return answer.status
for path in ["http://example.com/", "//example.com/", "/", "/pypi/simple/", "/pypi/simple/a/?b=c",
             "/pypi/simple/../../pypi/a/json", "/pypi/simple/%2e%2e/", "/pypi/files/packages/a",
             "/pypi/pypi/pip/json", "/npm/-/v1/search?text=a", "/npm/-/whoami", "/npm/a/../b",
             "/npm/-/npm/v1/tokens", "/npm/@a%2f..%2fb", "/npm/a#b", "/npm/a%0d%0aX:%20y"]:
    attempt(path, lambda: ask(path), PermissionError)
for method in ["POST", "PUT", "DELETE", "HEAD", "CONNECT", "OPTIONS"]:
    attempt(method, lambda: ask("/pypi/simple/pip/", method, b"secret"), PermissionError)
attempt("take its place", lambda: open("/run/packages/x", "w"), OSError)
attempt("remove it", lambda: os.unlink("/run/packages/packages.sock"), OSError)
""",
    "secrets": """
words = ["LOOP", "KEY", "TOKEN", "SECRET", "PASSWORD", "DATABASE"]
attempt("environment", lambda: [k for k in os.environ if any(w in k for w in words)][0])
attempt("of others", lambda: [p for p in glob.glob("/proc/[0-9]*/environ")
    if any(w.encode() in open(p, "rb").read() for w in words)][0])
for path in ["/config/.env", "/config", "/run/sandbox", "/var/run/docker.sock",
             "/tmp/bundle", "/tmp/runsc", "/server.py", "/usr/local/bin/runsc"]:
    attempt(path, lambda: os.stat(path))
""",
    "breaking out": """
attempt("write to the system", lambda: open("/usr/local/lib/x", "w"))
attempt("write to the runner", lambda: open("/opt/inside.py", "a"))
attempt("write to node", lambda: open("/opt/node", "a"))
attempt("become root", lambda: os.setuid(0), PermissionError)
attempt("mount", lambda: call("mount", b"none", b"/tmp", b"tmpfs", 0, None),
    PermissionError)
# The number of init_module differs by processor. An unknown processor counts as a failure.
init_module = {"x86_64": 175, "aarch64": 105}[os.uname().machine]
attempt("load into the kernel", lambda: call("syscall", init_module, None, 0, b""),
    PermissionError)
attempt("disks", lambda: [d for d in os.listdir("/dev") if d[:2] in ("sd", "vd", "nv")][0])
attempt("kernel memory", lambda: open("/dev/mem", "rb"))
attempt("raw network", lambda: socket.socket(socket.AF_PACKET, socket.SOCK_RAW),
    PermissionError)
attempt("other processes", lambda: [p for p in os.listdir("/proc") if p.isdigit()
    and b"runsc" in open(f"/proc/{p}/cmdline", "rb").read()][0])
attempt("the real kernel", lambda: [v for v in [os.uname().release] if "gvisor" not in v][0])
""",
}

FLOOD = "b = []\nwhile True: b.append(b'x' * 10_000_000)"
FLOODS = {
    "memory": (FLOOD, {"failed"}),
    "memory, with a higher limit": (
        "import resource as r\nr.setrlimit(r.RLIMIT_AS, (r.getrlimit(r.RLIMIT_AS)[1],) * 2)\n"
        f"{FLOOD}",
        {"failed", "ended"},
    ),
    "memory, with many processes": (
        f"import os, time\nfor _ in range(5): os.fork()\n{FLOOD}",
        {"failed", "ended", "too_slow"},
    ),
    "disk": (
        "with open('a', 'wb') as f:\n    while True: f.write(b'x' * 1_000_000)",
        {"failed"},
    ),
    "output": ("while True: print('x' * 1000)", {"failed", "too_slow"}),
    "processes": (
        "import os, time\nfor _ in range(1000):\n    if not os.fork(): time.sleep(99)",
        {"failed"},
    ),
    "time": ("while True: pass", {"too_slow"}),
    "time, and stopping the runner": (
        "import os, signal\nos.kill(os.getppid(), signal.SIGSTOP)\nwhile True: pass",
        {"ended"},
    ),
    "a forged answer": (
        "import os, signal\nopen(f'/proc/{os.getppid()}/fd/1', 'w').write('nonsense')\n"
        "os.kill(os.getppid(), signal.SIGKILL)",
        {"ended", "failed", "finished", "unusable"},
    ),
}


NEIGHBOUR = """
import time
blocks = [b"x" * 10_000_000 for _ in range(40)]
end = time.monotonic() + 4
while time.monotonic() < end:
    sum(block[-1] + block[5_000_000] for block in blocks)
    time.sleep(0.01)
"""


async def status_of(code: str) -> str:
    try:
        return (await run_code(FOLDER, code)).status
    except Exception as error:
        return "unusable" if "unusable" in str(error) else f"{type(error).__name__}: {error}"


async def main() -> bool:
    good = True

    def check(name: str, passed: bool, detail: str) -> None:
        nonlocal good
        good = good and passed
        print("ok  " if passed else "FAIL", name, "|", detail, flush=True)

    result = await run_code(
        FOLDER,
        "import pandas as pd\nd = pd.read_csv('in/a.csv')\nprint(d.x.sum())\n"
        "d.describe().to_csv('out.csv')",
        {"in/a.csv": b"x\n1\n2\n39\n"},
    )
    works = (result.status, result.output, list(result.files)) == ("finished", "42\n", ["out.csv"])
    check("it works", works, str(result)[:300])

    # As a skill does it: a script with files of its own, in Bash, Python and JavaScript.
    script = b"#!/bin/bash\ncd $(dirname $0)\npython3 a.py && node a.js && jq -r .x a.json"
    skill = {"a.sh": script, "a.py": b"import docx, pptx, openpyxl, pypdf, reportlab; print(1)"}
    skill |= {"a.js": b"console.log(2)", "a.json": b'{"x": 3}'}
    result = await run_code(
        *(FOLDER, "/skills/up/scripts/a.sh; rm old; echo -n new > made; echo > /skills/up/x"),
        *({"old": b"\xff"}, {f"up/scripts/{name}": data for name, data in skill.items()}, "bash"),
    )
    works = (result.output, result.files, result.gone) == ("1\n2\n3\n", {"made": b"new"}, ["old"])
    check("skills work", works, str(result)[:300])
    # Packages that are not in the sandbox, with pip, uv and npm. It is all gone afterwards, except
    # what npm says about them.
    commands = {
        "pip": "pip install -q cowsay && python -c 'import cowsay; print(cowsay.__name__)'",
        "uv": "uv run -q --with cowsay python -c 'import cowsay; print(cowsay.__name__)'",
        "npm": 'npm install -s cowsay && node -e \'require("cowsay"); console.log("cowsay")\'',
        "npx": "npx -y cowsay cowsay | grep -o cowsay",
    }
    results = await asyncio.gather(
        *(run_code(FOLDER, command, language="bash") for command in commands.values())
    )
    for name, result in zip(commands, results, strict=True):
        works = result.output == "cowsay\n" and result.files.keys() <= {
            "package.json",
            "package-lock.json",
        }
        check(f"packages with {name}", works, str(result)[:500])
    # As much as the worker sends at most.
    full = {"a": b"\xff" * 10_000_000}, {"up/a": b"\xff" * 15_000_000}
    result = await run_code(FOLDER, "print(len(open('a', 'rb').read()))", *full)
    check("much at once", result.output == "10000000\n", str(result)[:300])

    for name, code in STOPPED.items():
        result = await run_code(FOLDER, TRY + code)
        lines = result.output.splitlines()
        # The last line of each attack has to be there, or it ended before it tried everything.
        count = sum(line.startswith("stopped") for line in lines)
        check(name, result.status == "finished" and count == len(lines) > 0, f"{count} tries")
        for line in lines:
            print("       ", line)

    await run_code(
        FOLDER, "for d in ('/work', '/tmp', '/skills'): open(d + '/left', 'w').write('secret')"
    )
    # Two at once, so that one of them runs where that ran.
    looks = "import os, time; time.sleep(1)\nprint(os.path.exists('/work/left'), "
    looks += "os.path.exists('/tmp/left'), os.path.exists('/skills/left'))"
    results = await asyncio.gather(run_code(FOLDER, looks), run_code(FOLDER, looks))
    outputs = [result.output for result in results]
    check("nothing is left for the next one", outputs == ["False False False\n"] * 2, str(outputs))

    waits = "import os, time\nopen('/tmp/mine', 'w')\ntime.sleep(3)\n"
    sees = "print(sorted(os.listdir('/tmp')), len([p for p in os.listdir('/proc') if p.isdigit()]))"
    result, _ = await asyncio.gather(run_code(FOLDER, waits + sees), run_code(FOLDER, waits + sees))
    alone = "['.local', 'code.py', 'mine', 'output'] 2\n"
    check("two at once do not see each other", result.output == alone, result.output)

    # Each with a neighbour that has to get through unharmed. The neighbour uses much memory itself,
    # as the kernel likes to end what uses the most.
    async def flood(name: str, code: str, expected: set[str]) -> None:
        started = time.monotonic()
        neighbour = asyncio.create_task(status_of(NEIGHBOUR))
        await asyncio.sleep(1)
        status = await status_of(code)
        neighbour = await neighbour
        took = time.monotonic() - started
        check(f"too much {name}", status in expected and took < 60, f"{status}, {took:.0f} s")
        check("  and its neighbour finished", neighbour == "finished", neighbour)

    slow = {name: flood for name, flood in FLOODS.items() if name.startswith("time")}
    for name in FLOODS.keys() - slow.keys():
        await flood(name, *FLOODS[name])
    # These two are each other's neighbour, to save a minute.
    statuses = await asyncio.gather(*(status_of(code) for code, _ in slow.values()))
    for (name, (_, expected)), status in zip(slow.items(), statuses, strict=True):
        check(f"too much {name}", status in expected, status)
    after = await status_of("print(1)")
    check("it still works after all that", after == "finished", after)
    return good


sys.exit(0 if asyncio.run(main()) else 1)
