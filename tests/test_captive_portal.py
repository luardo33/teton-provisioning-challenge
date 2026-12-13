import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

from captive_portal import ANDROID_PROBE_PATHS, APPLE_PROBE_PATHS, WINDOWS_PROBE_PATHS, build_app
from qr_display import PairingInfo


def _pairing():
    return PairingInfo(
        device_id="teton-ab12cd34",
        ap_ssid="Teton-Setup-ab12cd34",
        ap_password="xK7mPz2QnR4t",
        server_url="https://10.42.0.1:8443",
        pubkey_b64="deadbeef",
        pubkey_fingerprint="AB12-CD34-EF56-7890",
        pin="482917",
    )


def _client():
    app = build_app(_pairing(), secure_url="https://10.42.0.1:8443")
    return app.test_client()


def test_root_serves_the_landing_page_with_a_link_to_the_secure_url():
    resp = _client().get("/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "https://10.42.0.1:8443" in body
    assert "AB12-CD34-EF56-7890" in body


def test_android_probe_redirects_instead_of_answering_204():
    client = _client()
    for path in ANDROID_PROBE_PATHS:
        resp = client.get(path)
        # A real network answers 204 here; redirecting is what makes
        # Android itself decide a captive portal is present.
        assert resp.status_code == 302
        assert resp.headers["Location"] in ("/", "http://localhost/")


def test_apple_probe_does_not_return_the_exact_success_body():
    client = _client()
    for path in APPLE_PROBE_PATHS:
        resp = client.get(path)
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        # A real network's exact body here is the trigger for "no portal";
        # ours must differ, and must actually be our landing page.
        assert body != "<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>"
        assert "https://10.42.0.1:8443" in body


def test_windows_probe_does_not_return_the_expected_connect_test_body():
    client = _client()
    for path in WINDOWS_PROBE_PATHS:
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.get_data(as_text=True) != "Microsoft Connect Test"


def test_unknown_path_still_gets_the_landing_page_not_a_404():
    resp = _client().get("/some/random/probe/path")
    assert resp.status_code == 200
    assert "https://10.42.0.1:8443" in resp.get_data(as_text=True)


def test_each_os_probe_is_logged_distinctly(caplog):
    """This module had no logging at all before: a phone's probe never
    arriving and a probe arriving but not triggering the OS's own pop-up
    looked identical from the outside. These lines are what let the two
    be told apart on a real device."""
    client = _client()
    with caplog.at_level("INFO", logger="teton.captive_portal"):
        client.get(ANDROID_PROBE_PATHS[0])
        client.get(APPLE_PROBE_PATHS[0])
        client.get(WINDOWS_PROBE_PATHS[0])

    assert "Android" in caplog.text
    assert "Apple" in caplog.text
    assert "Windows" in caplog.text


def test_unmatched_path_is_logged_at_debug_not_info(caplog):
    client = _client()
    with caplog.at_level("DEBUG", logger="teton.captive_portal"):
        client.get("/some/random/probe/path")

    debug_records = [r for r in caplog.records if r.levelname == "DEBUG"]
    assert any("some/random/probe/path" in r.message for r in debug_records)


def test_landing_page_names_the_phones_own_browser_app_for_the_fallback_link():
    """Regression test: an earlier version just said 'open a browser by
    hand', which is vague for a non-technical reader. Must name the
    actual app by platform."""
    body = _client().get("/").get_data(as_text=True)
    assert "Safari" in body
    assert "Chrome" in body


def test_landing_page_never_contains_the_setup_ap_password():
    """The whole reason this server is plain HTTP, not HTTPS, is that it
    must never carry anything sensitive. The setup AP password itself is
    low-stakes (local, temporary, never a hospital credential) but still
    has no reason to be shown on an unencrypted page when the HTTPS page
    one tap away is right there; the fingerprint is what this page is for."""
    resp = _client().get("/")
    assert "xK7mPz2QnR4t" not in resp.get_data(as_text=True)
