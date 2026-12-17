"""The page Safari opens to install the certificate.

iOS installs a configuration profile from Safari and from nowhere
else: not from an app's web view, not from an in-app browser. So the
panel sends Safari here instead of fetching the profile itself, and
this page does three things the panel cannot do from inside the app —
start the download, spell out the two confirmations Apple insists on,
and offer the way back to Home Assistant.

Everything here is assembled from fixed text and one URL this server
just signed. Nothing a user typed reaches the page, and the one value
that varies is escaped anyway.
"""

from __future__ import annotations

import json
from functools import lru_cache
from html import escape
from pathlib import Path

STRINGS_FILE = Path(__file__).parent / "page_strings.json"

# Opening this scheme hands the phone back to Home Assistant, on the
# panel the user came from.
RETURN_URL = "homeassistant://navigate/ios-shortcuts"

# A second is enough to read the first line before iOS takes over with
# its own sheet, and short enough that nobody wonders whether the page
# is doing anything.
REFRESH_DELAY = 1

STYLE = """
  :root { color-scheme: light dark; }
  body { margin: 0; padding: 32px 20px; font: 17px/1.5 -apple-system,
         BlinkMacSystemFont, "Segoe UI", sans-serif;
         background: #f5f5f7; color: #1d1d1f; }
  main { max-width: 32rem; margin: 0 auto; }
  h1 { font-size: 1.5rem; line-height: 1.25; margin: 0 0 16px; }
  ol { padding-left: 1.2em; }
  li { margin: 10px 0; }
  a.button { display: block; text-align: center; text-decoration: none;
             padding: 14px 20px; border-radius: 12px; margin: 20px 0;
             background: #0a84ff; color: #fff; font-weight: 600; }
  a.back { background: transparent; color: #0a84ff;
           border: 1px solid #0a84ff; }
  .muted { color: #6e6e73; font-size: .9rem; }
  @media (prefers-color-scheme: dark) {
    body { background: #000; color: #f5f5f7; }
    .muted { color: #98989d; }
  }
"""


@lru_cache(maxsize=1)
def _table() -> dict[str, dict[str, str]]:
    return json.loads(STRINGS_FILE.read_text(encoding="utf-8"))


def words(language: str) -> dict[str, str]:
    """The page's wording, falling back to English rather than blank.

    Home Assistant hands out things like "fr" or "zh-Hans"; a regional
    variant we do not carry still gets the base language.
    """
    language = language or "en"
    short = language.split("-")[0]
    return {
        key: by_language.get(language)
        or by_language.get(short)
        or by_language["en"]
        for key, by_language in _table().items()
    }


def build(profile_url: str, language: str = "en") -> bytes:
    """The whole page, ready to send."""
    text = words(language)
    url = escape(profile_url, quote=True)
    lang = escape((language or "en").split("-")[0] or "en", quote=True)

    def line(key: str) -> str:
        return escape(text[key])

    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{lang}">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, '
        'initial-scale=1">\n'
        # The download starts on its own: one tap on the panel's button
        # is the whole job, as far as anything here can decide.
        f'<meta http-equiv="refresh" content="{REFRESH_DELAY}; url={url}">\n'
        f"<title>{line('title')}</title>\n"
        f"<style>{STYLE}</style>\n"
        "</head>\n"
        "<body>\n"
        "<main>\n"
        f"<h1>{line('title')}</h1>\n"
        f"<p>{line('lead')}</p>\n"
        f'<p><a class="button" href="{url}">{line("button")}</a></p>\n'
        "<ol>\n"
        f"<li>{line('steps')}</li>\n"
        f"<li>{line('trust')}</li>\n"
        "</ol>\n"
        f'<p><a class="button back" href="{RETURN_URL}">'
        f"{line('back')}</a></p>\n"
        f'<p class="muted">{line("safari_only")}</p>\n'
        "</main>\n"
        "</body>\n"
        "</html>\n"
    ).encode("utf-8")
