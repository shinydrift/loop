"""Downloads gVisor for one kind of processor, and checks that it is the expected file."""

import hashlib
import io
import os
import sys
import tarfile
import urllib.request

FOLDERS = {"amd64": "x86_64", "arm64": "aarch64"}
URL = "https://storage.googleapis.com/gvisor/releases/release/{}/{}/gvisor.tar.bz2"

processor, target = sys.argv[1:]
url = URL.format(os.environ["RELEASE"], FOLDERS[processor])
with urllib.request.urlopen(url, timeout=120) as response:
    data = response.read()
if hashlib.sha512(data).hexdigest() != os.environ[f"SHA512_{processor}"]:
    sys.exit(f"{url} is not the expected file.")
with tarfile.open(fileobj=io.BytesIO(data)) as archive:
    archive.extractall(target, filter="data")
