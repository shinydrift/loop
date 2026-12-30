"""Whether a model can look at a picture or PDF.

A provider refuses the whole conversation if it holds one that is broken or too large. It stays in
there, so every later message would fail too. So this is checked before the model gets one.
"""

import re
import struct
from pathlib import PurePosixPath

# As text in a message, a file is a third longer. The lowest limit of a provider is 5 MB.
MAX_PICTURE = 3_700_000
MAX_SIDE = 8_000
MAX_PDF = 10_000_000
MAX_PAGES = 100

BEGINS = {
    ".png": rb"\x89PNG\r\n\x1a\n",
    ".jpg": rb"\xff\xd8\xff",
    ".jpeg": rb"\xff\xd8\xff",
    ".gif": rb"GIF8[79]a",
    ".webp": rb"RIFF....WEBP",
}
PDF_PAGE = re.compile(rb"/Type\s*/Page(?![a-zA-Z])")


def unfit(path: str, data: bytes) -> str | None:
    """Why a model cannot be shown it, or None. Other types are left to the harness."""
    kind = PurePosixPath(path).suffix.lower()
    if kind in (".heic", ".heif"):
        return "is a type of picture that you cannot look at. Turn it into a JPEG with code first."
    if kind == ".pdf":
        if not data[:1024].lstrip().startswith(b"%PDF-"):
            return "is not a PDF, whatever its name says."
        if b"/Encrypt" in data:
            return "is locked with a password, so you cannot look at it."
        if len(data) > MAX_PDF or len(PDF_PAGE.findall(data)) > MAX_PAGES:
            return "is too long to look at. Take out its text, or a few of its pages, with code."
        return None
    if begins := BEGINS.get(kind):
        if not re.match(begins, data, re.S):
            return "is not a picture of the type that its name says. Look into it with code."
        if len(data) > MAX_PICTURE or max(size_of(data)) > MAX_SIDE:
            return "is too large to look at. Make it smaller with code first."
    return None


def size_of(data: bytes) -> tuple[int, int]:
    """Width and height of a PNG or JPEG, or zero if they are not found."""
    if data.startswith(b"\x89PNG") and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if not data.startswith(b"\xff\xd8"):
        return 0, 0
    at = 2
    while at + 9 <= len(data) and data[at] == 0xFF:
        kind = data[at + 1]
        if kind == 0xFF:  # Only fills the space.
            at += 1
            continue
        if 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[at + 5 : at + 9])
            return width, height
        at += 2 + struct.unpack(">H", data[at + 2 : at + 4])[0]
    return 0, 0
