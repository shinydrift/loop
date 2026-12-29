"""The formats in which people read and write: Markdown, Slack's own and email.

Agents write Markdown. The web application shows it, Slack takes it as it is but only in pieces,
and an email needs HTML with a plain text next to it. What people write in Slack comes in a format
that only looks like Markdown: there, *one star* is bold.
"""

import re

from markdown_it import MarkdownIt
from markdown_it.token import Token

CODE = re.compile(r"(```.*?```|`[^`\n]+`)", re.S)
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")

# Without what turns ordinary lines of an email into something else, such as the "--" above a
# signature, and without pictures, which would tell their server who opened the email.
_MARKDOWN = (
    MarkdownIt("commonmark", {"breaks": True, "html": False})
    .enable(["table", "strikethrough"])
    .disable(["lheading", "code", "reference", "html_block", "html_inline", "autolink", "image"])
)
_ORDINARY = {"paragraph_open", "paragraph_close", "inline", "text", "softbreak"}


def from_slack(text: str) -> str:
    """What somebody wrote in Slack, as Markdown."""
    parts = CODE.split(text)
    for i, part in enumerate(parts):
        if i % 2 == 0:
            parts[i] = _words_from_slack(part)
        elif part.startswith("```"):
            before = "" if i == 1 and not parts[0] or parts[i - 1].endswith("\n") else "\n"
            after = "" if not parts[i + 1] or parts[i + 1].startswith("\n") else "\n"
            parts[i] = f"{before}```\n{part[3:-3].strip(chr(10))}\n```{after}"
    return "".join(parts)


def _words_from_slack(text: str) -> str:
    # These mean nothing in Slack, but a heading or a line across in Markdown.
    text = re.sub(r"^( {0,3})(?=#{1,6}\s|(?:-+|=+)[ \t]*$)", r"\1\\", text, flags=re.M)
    text = re.sub(r"^([ \t]*)[•◦▪]\ufe0e?[ \t]+", r"\1- ", text, flags=re.M)
    text = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+)(?<=\S)\*(?![\w*])", r"**\1**", text)
    text = re.sub(r"(?<![\w~])~(?=\S)([^~\n]+)(?<=\S)~(?![\w~])", r"~~\1~~", text)
    text = re.sub(r"<((?:https?://|mailto:)[^|<>\s]+)\|([^<>\n]+)>", _link, text)
    text = re.sub(r"<((?:https?://|mailto:)[^|<>\s]+)>", r"\1", text)
    text = re.sub(r"<#\w+\|([^<>\n]+)>", r"#\1", text)
    return re.sub(r"<!(here|channel|everyone)(?:\|[^<>]*)?>", r"@\1", text)


def _link(found: re.Match) -> str:
    address, name = found[1], found[2]
    if name in (address, address.removeprefix("mailto:")):
        return name
    name = re.sub(r"([\[\]\\])", r"\\\1", name)
    return f"[{name}]({address.replace('(', '%28').replace(')', '%29')})"


def pieces(text: str, size: int) -> list[str]:
    """Markdown in pieces of at most this many characters, each of which can be shown alone.

    They end between paragraphs if possible, or else between lines. Code that goes on in the next
    piece is closed in one and opened again in the other.
    """
    found: list[str] = []
    while len(text) > size:
        # Leaves room to close code.
        room = size - 10
        cut = next(
            (at for mark in ("\n\n", "\n", " ") if (at := text.rfind(mark, room // 2, room)) > 0),
            room,
        )
        piece, rest = text[:cut], text[cut:]
        if opened := _open_code(piece):
            mark = FENCE.match(opened)[1]
            # Only whole lines, and the way it was opened only if that is short.
            again = opened if len(opened) < 100 else mark
            if len(mark) < 9:
                piece, rest = f"{piece}\n{mark}", f"{again}\n{rest.removeprefix(chr(10))}"
        else:
            rest = rest.lstrip("\n")
        found.append(piece)
        text = rest
    return [*found, text] if text or not found else found


def _open_code(text: str) -> str | None:
    """The line that began a block of code which this text does not end."""
    opened = None
    for line in text.splitlines():
        if not (fence := FENCE.match(line)):
            continue
        if opened is None:
            opened = line
        else:
            mark = FENCE.match(opened)[1]
            if fence[1].startswith(mark) and not fence[2].strip():
                opened = None
    return opened


def for_email(text: str) -> tuple[str, str | None]:
    """The plain text of an email, and its HTML if it has anything that plain text cannot show.

    A link shows where it leads, as whoever sends the email answers for it.
    """
    tokens = _MARKDOWN.parse(text)
    every = [one for token in tokens for one in (token, *(token.children or ()))]
    if all(token.type in _ORDINARY for token in every):
        return text, None
    for token in tokens:
        if token.type in ("heading_open", "heading_close"):
            token.tag = "p"
        if token.type == "inline":
            token.children = _with_addresses(token.children or [])
    for before, token in zip(tokens, tokens[1:], strict=False):
        if before.type == "heading_open":
            token.children = [_mark("strong", 1), *token.children, _mark("strong", -1)]
    return _plain(tokens), _MARKDOWN.renderer.render(tokens, _MARKDOWN.options, {})


def _mark(kind: str, nesting: int) -> Token:
    return Token(f"{kind}_{'open' if nesting > 0 else 'close'}", kind, nesting)


def _with_addresses(tokens: list[Token]) -> list[Token]:
    shown: list[Token] = []
    begin, address = 0, ""
    for token in tokens:
        shown.append(token)
        if token.type == "link_open":
            begin, address = len(shown), str(token.attrs.get("href", ""))
        elif token.type == "link_close":
            name = "".join(one.content for one in shown[begin:-1])
            if name not in (address, address.removeprefix("mailto:")):
                shown.append(Token("text", "", 0, content=f" ({address})"))
    return shown


_MARKS = {"strong": "*", "em": "_", "s": "~"}


def _plain(tokens: list[Token]) -> str:
    """As Gmail writes the plain text of a formatted email, so that both can be compared."""
    out: list[str] = []
    # The number of the next item of each list that is open, or None without numbers.
    lists: list[int | None] = []
    for token in tokens:
        kind = token.type
        if kind == "inline":
            out.append("".join(_plain_word(one) for one in token.children or ()))
        elif kind in ("bullet_list_open", "ordered_list_open"):
            is_numbered = kind.startswith("ordered")
            lists.append(int(token.attrs.get("start", 1)) if is_numbered else None)
        elif kind in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
            if not lists:
                out.append("\n")
        elif kind == "list_item_open":
            number = lists[-1]
            out.append("   " * len(lists) + ("- " if number is None else f"{number}. "))
            if number is not None:
                lists[-1] = number + 1
        elif kind == "paragraph_close":
            out.append("\n" if lists else "\n\n")
        elif kind == "heading_close":
            out.append("\n\n")
        elif kind == "fence":
            out.append(f"{token.content}\n")
        elif kind == "hr":
            out.append("---\n\n")
        elif kind in ("th_close", "td_close"):
            out.append("  ")
        elif kind == "tr_close":
            out.append("\n")
        elif kind == "table_close":
            out.append("\n")
    return "\n".join(line.rstrip() for line in "".join(out).strip().splitlines())


def _plain_word(token: Token) -> str:
    if token.type in ("softbreak", "hardbreak"):
        return "\n"
    return _MARKS.get(token.tag, "") if token.nesting else token.content
