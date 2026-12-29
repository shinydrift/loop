"""Reads the pages of the web application as the program in the browser does."""

import json
import re


def payload(page):
    """The data that came inside the page. Nothing in it can end the element that holds it."""
    [held] = re.findall(r'<script type="application/json" id="page">([^<]*)</script>', page.text)
    return json.loads(held)


def data(page):
    return payload(page)["data"]


def key(page):
    return payload(page)["visitor"]["key"]


def words(page):
    """All that somebody could find in the page, one value on each line."""

    def leaves(value):
        if isinstance(value, dict | list):
            for one in value.values() if isinstance(value, dict) else value:
                yield from leaves(one)
        elif value is not None:
            yield str(value)

    return "\n".join(leaves(payload(page)))
