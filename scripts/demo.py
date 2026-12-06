#!/usr/bin/env python3
"""Build the static click-through demo in docs/demo/.

The same seeded instance the screenshots use, rendered as real pages instead of
pictures: inlined CSS, links rewritten to filenames, forms made inert, and a
banner that says what it is. No YNAB account, no token, no network, nothing to
break — GitHub Pages serves it as plain files.

    .venv/bin/python scripts/demo.py
"""
from __future__ import annotations

import pathlib
import re
import sys
import tempfile
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from ratefold_for_ynab import api  # noqa: E402
from ratefold_for_ynab.web import create_app  # noqa: E402
from screenshots import (ACCOUNTS, fake_call, render, seeded_store)  # noqa: E402

OUT = ROOT / "docs" / "demo"

# (filename, route) — in the order someone would click through
PAGES = [
    ("index.html", "/"),
    ("preview.html", "/accounts/acc_card"),
    ("budgets.html", "/budgets"),
    ("accounts-new.html", "/accounts/new"),
    ("runs.html", "/runs"),
    ("notices.html", "/notices"),
    ("settings.html", "/settings"),
    ("help.html", "/help"),
]

LINKS = {
    "/": "index.html",
    "/accounts/acc_card": "preview.html",
    "/accounts/new": "accounts-new.html",
    "/budgets": "budgets.html",
    "/runs": "runs.html",
    "/notices": "notices.html",
    "/settings": "settings.html",
    "/help": "help.html",
    "/static/app.css": "app.css",
    "/static/icon.svg": "icon.svg",
}

BANNER = (
    '<div class="demo-bar">'
    "<strong>Static demo</strong> &middot; seeded data, no YNAB connection, nothing is saved. "
    '<a href="https://github.com/danjustice2/ratefold-for-ynab">Source and install</a>'
    "</div>"
)

DEMO_CSS = """
.demo-bar{background:#2f6f4f;color:#fff;padding:.65rem 1rem;text-align:center;
  font-family:system-ui,-apple-system,Segoe UI,sans-serif;font-size:.9rem;line-height:1.4}
.demo-bar a{color:#fff;text-decoration:underline;text-underline-offset:2px}
.demo-bar strong{font-weight:700}
.demo-inert{display:contents}
"""


def link(match: re.Match) -> str:
    target = match.group(2)
    return f'{match.group(1)}="{LINKS.get(target, "#")}"'


def make_static(html: str) -> str:
    """Rewrite one rendered page into something that works from a file."""
    html = re.sub(r'(href|src)="([^"]*)"', link, html)
    # any form would post to github.io; keep the markup, drop the behaviour
    html = re.sub(r"<form\b[^>]*>", '<div class="demo-inert">', html)
    html = html.replace("</form>", "</div>")
    html = html.replace("<body>", "<body>" + BANNER, 1)
    html = html.replace("</head>", f"<style>{DEMO_CSS}</style>\n</head>", 1)
    return html


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as d, \
            patch.object(api.Ynab, "call", fake_call), \
            patch("ratefold_for_ynab.api.rate_for", return_value=(6.9189, "2026-12-04", "ECB")), \
            patch("ratefold_for_ynab.api.rate_series",
                  return_value=({"2026-11-27": 6.9051, "2026-11-30": 6.9118,
                                 "2026-12-01": 6.9237, "2026-12-02": 6.9154,
                                 "2026-12-03": 6.9086, "2026-12-04": 6.9189}, "ECB")), \
            patch("ratefold_for_ynab.api.currencies",
                  return_value={"USD": "US Dollar", "EUR": "Euro", "DKK": "Danish Krone",
                                "GBP": "British Pound", "NGN": "Nigerian Naira"}):
        app = create_app(seeded_store(pathlib.Path(d)), scheduler=False)
        for filename, route in PAGES:
            body = make_static(render(app, route))
            assert 'action="/' not in body, f"{filename} still posts somewhere"
            assert "demo-bar" in body
            (OUT / filename).write_text(body)
            print(f"docs/demo/{filename}  {len(body) // 1024} KB")

    for asset in ("app.css", "icon.svg"):
        src = ROOT / "ratefold_for_ynab" / "static" / asset
        (OUT / asset).write_text(src.read_text())
    (OUT / ".nojekyll").write_text("")          # serve files as-is, no Jekyll
    print(f"{len(PAGES) + 3} files in docs/demo")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
