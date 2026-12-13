"""
guide_render.py

Renders docs/CONFIGURATION_GUIDE.md to HTML. docs/CONFIGURATION_GUIDE.md
is the single source of truth for the setup guide; nothing here, or
anywhere else, hand-maintains a second copy of its content.

Used by two different callers that must never drift into two separate
implementations of "how the guide becomes HTML":

  - device/app.py's GET /help route: renders fresh on every request (no
    caching), since this is a handful of technician page-loads per
    provisioning session, not a hot path worth optimizing.
  - scripts/build_docs_pdf.py: a one-time, dev-time build step that
    turns the same HTML into docs/CONFIGURATION_GUIDE.pdf, committed to
    the repo so it is available without running anything.

Both need the guide's own image references (always written as
"images/<file>", relative to the docs/ folder, see
docs/CONFIGURATION_GUIDE.md) rewritten differently: the live route
needs them served through Flask at /help/images/<file>, the PDF build
needs them resolved as real filesystem paths next to the markdown
file. image_url_prefix is how each caller picks.
"""

from __future__ import annotations

import os
import re

import markdown as _markdown

GUIDE_MD_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "CONFIGURATION_GUIDE.md")

# The exact prefix docs/CONFIGURATION_GUIDE.md's own image references use
# (see its "![...](images/...)" lines). Rewriting is only needed when a
# caller wants something other than this literal default.
_SOURCE_IMAGE_PREFIX = "images/"

_PAGE_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Teton Device Setup Guide</title>
<style>
  body {{
    font-family: -apple-system, system-ui, sans-serif;
    max-width: 760px;
    margin: 0 auto;
    padding: 24px 20px 60px;
    color: #2f3b33;
    line-height: 1.55;
  }}
  h1, h2, h3 {{ color: #2f3b33; }}
  h1 {{ border-bottom: 2px solid #4f7a63; padding-bottom: 8px; }}
  h2 {{ margin-top: 2.2em; border-bottom: 1px solid #e3ded2; padding-bottom: 6px; }}
  code {{ background: #e4ede4; padding: 2px 6px; border-radius: 4px; font-size: 0.9em; }}
  pre {{ background: #eef3ea; padding: 12px; border-radius: 8px; overflow-x: auto; }}
  img {{ max-width: 100%; border: 1px solid #e3ded2; border-radius: 8px; margin: 10px 0; }}
  blockquote {{
    border-left: 4px solid #8fb89a;
    margin: 1em 0;
    padding: 0.2em 1em;
    color: #6b7a70;
    background: #eef3ea;
  }}
  a {{ color: #3c6350; }}
  .back-link {{ font-size: 0.9rem; margin-bottom: 1.5em; display: inline-block; }}
</style>
</head>
<body>
{back_link}
{body}
</body>
</html>
"""


def render_guide_html(image_url_prefix: str = _SOURCE_IMAGE_PREFIX, back_link: str = "") -> str:
    """Renders docs/CONFIGURATION_GUIDE.md to a complete, standalone HTML
    page.

    image_url_prefix replaces the markdown file's own "images/" prefix
    with whatever the caller actually needs it to resolve against.
    back_link, if given, is raw HTML inserted above the rendered guide
    (app.py's /help route uses this for a link back to the setup page;
    the PDF build leaves it empty, there is nothing to link back to in
    a PDF).
    """
    with open(GUIDE_MD_PATH, "r", encoding="utf-8") as f:
        source = f.read()

    body_html = _markdown.markdown(source, extensions=["tables", "fenced_code"])
    if image_url_prefix != _SOURCE_IMAGE_PREFIX:
        body_html = re.sub(
            rf'src="{re.escape(_SOURCE_IMAGE_PREFIX)}',
            f'src="{image_url_prefix}',
            body_html,
        )

    return _PAGE_TEMPLATE.format(back_link=back_link, body=body_html)
