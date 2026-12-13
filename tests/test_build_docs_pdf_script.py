"""
scripts/build_docs_pdf.py actually builds docs/CONFIGURATION_GUIDE.pdf
from docs/CONFIGURATION_GUIDE.md, the same command a reviewer would
run, same pattern as tests/test_build_deb_script.py for the .deb: this
runs the real build into a throwaway path and checks the output is a
genuine, non-trivial PDF with its images actually embedded, not just
that the script exits 0.
"""

import os
import sys

SCRIPT_PATH = os.path.join(os.path.dirname(__file__), "..", "scripts", "build_docs_pdf.py")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import build_docs_pdf  # noqa: E402


def test_script_exists_and_is_executable():
    # Caught on real hardware: this file had a #!/usr/bin/env python3
    # shebang and was documented as "regenerate it with
    # scripts/build_docs_pdf.py", but was missing the executable bit,
    # same class of bug as scripts/demo.sh, a fresh clone could not run
    # it as written. Same check as test_setup_script.py and
    # test_build_deb_script.py use for their own scripts.
    assert os.path.isfile(SCRIPT_PATH)
    assert os.access(SCRIPT_PATH, os.X_OK)


def test_build_produces_a_real_pdf_with_images_embedded(tmp_path):
    output_path = tmp_path / "guide.pdf"

    build_docs_pdf.build(output_path=str(output_path))

    assert output_path.is_file()
    content = output_path.read_bytes()
    assert content.startswith(b"%PDF")
    # A text-only render (every image silently failing to embed, the
    # exact failure this test exists to catch, see build_docs_pdf.py's
    # own _resolve_relative_image docstring for why that is not just a
    # theoretical risk here) comes out under 50 KB for this guide; with
    # 13 real JPEG/PNG screenshots actually embedded it is several MB.
    assert len(content) > 500_000
