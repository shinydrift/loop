import pytest
from markdown_it import MarkdownIt

from loop_server.formats import for_email, from_slack, pieces


@pytest.mark.parametrize(
    ("slack", "markdown"),
    [
        ("*Yes*, _now_ and ~not later~", "**Yes**, _now_ and ~~not later~~"),
        ("2 * 3 * 4 and a*b*c", "2 * 3 * 4 and a*b*c"),
        (
            "See <https://a.example/x_(y)|the [plan]>",
            r"See [the \[plan\]](https://a.example/x_%28y%29)",
        ),
        ("<https://a.example/?a=1&b=2>", "https://a.example/?a=1&b=2"),
        ("<mailto:ann@a.example|ann@a.example>", "ann@a.example"),
        ("<javascript:alert(1)|click>", "<javascript:alert(1)|click>"),
        ("In <#C1|general>, <!here>", "In #general, @here"),
        ("• one\n    ◦ two", "- one\n    - two"),
        ("# not a heading\nTotal\n---", "\\# not a heading\nTotal\n\\---"),
        ("Try `*this*`: ```a *b*\nc```done", "Try `*this*`: \n```\na *b*\nc\n```\ndone"),
        ("```x```", "```\nx\n```"),
    ],
)
def test_what_people_write_in_slack_becomes_markdown(slack, markdown):
    assert from_slack(slack) == markdown


def test_long_answers_are_cut_between_paragraphs_and_code_stays_code():
    assert pieces("", 100) == [""] and pieces("short", 100) == ["short"]
    paragraphs = [f"Paragraph {i}. " + "word " * 10 for i in range(20)]
    cut = pieces("\n\n".join(paragraphs), 300)
    assert all(len(piece) <= 300 and piece.startswith("Paragraph") for piece in cut)
    assert "\n\n".join(cut) == "\n\n".join(paragraphs)

    code = "\n".join(f"line {i}" for i in range(200))
    cut = pieces(f"Look:\n\n```python\n{code}\n```\n\nThat is it.", 300)
    assert all(len(piece) <= 300 for piece in cut)
    blocks = [t for piece in cut for t in MarkdownIt().parse(piece) if t.type == "fence"]
    assert {block.info for block in blocks} == {"python"}
    assert "".join(block.content for block in blocks).splitlines() == code.splitlines()
    assert cut[-1].endswith("```\n\nThat is it.")


@pytest.mark.parametrize(
    "text",
    [
        "Hi Ann,\n\nyes, it is.\n\nBest\n--\nPradeep",
        "We need [the delivery date]: soon. 2 * 3, a_b_c <b>",
        "[Check this: it goes to a@x, but came from b@x.]\n\n    Hello",
    ],
)
def test_an_ordinary_email_stays_plain(text):
    assert for_email(text) == (text, None)


def test_a_formatted_email_has_both_forms():
    text, html = for_email(
        "## Prices\nHi,\n**two** options:\n\n1. Small\n2. Large\n   - _blue_\n\n"
        "See [our list](https://a.example/p) or https://b.example.\n\n<script>x</script>"
    )
    assert text == (
        "*Prices*\n\nHi,\n*two* options:\n\n   1. Small\n   2. Large\n      - _blue_\n\n"
        "See our list (https://a.example/p) or https://b.example.\n\n<script>x</script>"
    )
    assert "<p><strong>Prices</strong></p>" in html and "<strong>two</strong> options" in html
    assert '<a href="https://a.example/p">our list</a> (https://a.example/p)' in html
    assert "<script" not in html
    # Nothing is fetched when it is opened, and no address runs a program.
    _, html = for_email("**a** ![x](https://a.example/p.png) [y](javascript:z)")
    assert "<img" not in html and 'href="javascript' not in html
