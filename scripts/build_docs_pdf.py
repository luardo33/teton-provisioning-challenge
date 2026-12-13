#!/usr/bin/env python3
"""
build_docs_pdf.py

Renders docs/CONFIGURATION_GUIDE.md to docs/CONFIGURATION_GUIDE.pdf.
This is a one-time, dev-time step, not something the device itself
does (see device/guide_render.py's own docstring for why the renderer
is shared instead of duplicated). Run this by hand after editing the
guide, and commit the resulting PDF, the same relationship
scripts/build_deb.sh has to the .deb it produces: the script is
tracked, this run's output is a deliberate, committed artifact.

Usage:
    python3 scripts/build_docs_pdf.py

Pure Python (markdown + xhtml2pdf, both in requirements.txt), no
system binaries like pandoc or wkhtmltopdf, so this runs the same way
on Windows, macOS, or Linux, matching this project's own dev machine
(Windows) and target hardware (Ubuntu) without asking for anything
beyond what pip already installs.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "device"))

from xhtml2pdf import pisa

import guide_render

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS_DIR = os.path.join(REPO_ROOT, "docs")
OUTPUT_PDF_PATH = os.path.join(DOCS_DIR, "CONFIGURATION_GUIDE.pdf")


def _resolve_relative_image(uri: str, _rel) -> str:
    """xhtml2pdf's own `path=` argument alone did not resolve the
    guide's relative "images/..." references in practice (confirmed by
    actually running this against the real guide, not assumed from
    the library's docs); every image silently failed to embed. A
    link_callback that returns an absolute filesystem path is the
    documented, reliable way to do this instead."""
    if uri.startswith("images/"):
        return os.path.join(DOCS_DIR, uri)
    return uri


def build(output_path: str = OUTPUT_PDF_PATH) -> None:
    # No image_url_prefix override here: a PDF has no web server or URL
    # space to route an image request through, only a filesystem, so
    # the guide's own "images/..." references are left as-is and
    # resolved by _resolve_relative_image above instead.
    html = guide_render.render_guide_html()
    with open(output_path, "wb") as out_file:
        result = pisa.CreatePDF(html, dest=out_file, link_callback=_resolve_relative_image)
    if result.err:
        raise RuntimeError(f"xhtml2pdf reported {result.err} error(s) building {output_path}")


if __name__ == "__main__":
    build()
    size_kb = os.path.getsize(OUTPUT_PDF_PATH) / 1024
    print(f"Wrote {OUTPUT_PDF_PATH} ({size_kb:.0f} KB)")
