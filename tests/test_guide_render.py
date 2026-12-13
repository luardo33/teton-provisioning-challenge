import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import guide_render


def test_renders_the_guides_own_title():
    html = guide_render.render_guide_html()
    assert "Teton Device: step-by-step configuration guide" in html


def test_default_image_prefix_is_left_untouched():
    """With no prefix override, the guide's own "images/..." references
    must survive unchanged: this is the path a PDF build resolves
    directly against the filesystem (see scripts/build_docs_pdf.py),
    there is no URL space to rewrite into."""
    html = guide_render.render_guide_html()
    assert 'src="images/01-setup-complete.jpg"' in html


def test_image_prefix_override_rewrites_every_reference():
    """This is the path app.py's GET /help route depends on: every
    image reference must come out pointing at the live route that
    actually serves docs/images/, not the bare relative path a browser
    would otherwise resolve against /help itself and get wrong."""
    html = guide_render.render_guide_html(image_url_prefix="/help/images/")
    assert 'src="images/' not in html
    assert 'src="/help/images/01-setup-complete.jpg"' in html
    # Every image in the guide must have been rewritten, not just the
    # first one: a partial rewrite would be a worse, more confusing
    # bug than no rewrite at all (some images work, some silently
    # don't).
    with open(guide_render.GUIDE_MD_PATH, encoding="utf-8") as f:
        source_image_count = f.read().count("](images/")
    assert html.count('src="/help/images/') == source_image_count


def test_back_link_is_inserted_when_given():
    html = guide_render.render_guide_html(back_link='<p class="back-link"><a href="/">&larr; Back to setup</a></p>')
    assert 'href="/"' in html
    assert "Back to setup" in html


def test_back_link_is_absent_by_default():
    """The PDF build never passes a back_link: a PDF has no page to
    link back to, and a stray '/' link in print output would be
    actively wrong, not just unused."""
    html = guide_render.render_guide_html()
    assert "Back to setup" not in html
