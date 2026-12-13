"""
captive_portal.py

A second, much smaller HTTP server that runs alongside the real HTTPS
provisioning server (app.py, port 8443) on the setup AP.

Its only job is to answer the connectivity checks that a phone's
operating system makes automatically right after joining a new Wi-Fi
network: Apple's hotspot-detect.html, Android's generate_204, Windows'
connecttest.txt, and similar. A real internet connection answers those
in a specific way (Apple expects an exact "Success" page, Android
expects an empty 204). Answering them differently is what makes the OS
itself decide a captive portal is present and pop up a "Sign in to
network" browser pointed at this server, no action needed from the
technician beyond tapping that notification. This is the exact
mechanism every hotel, airport, or train Wi-Fi portal uses, not a trick
specific to this project.

This is deliberately plain HTTP, not HTTPS, for a concrete reason: the
self-signed certificate used by the real provisioning server is not
trusted by anything, and the sandboxed mini-browser an OS opens for a
captive portal generally has no "proceed anyway" option the way Safari
or Chrome does for an untrusted certificate. So this server carries
nothing sensitive. It only ever shows the setup AP's own name/password
(useful as a fallback, not secret beyond this local, temporary network)
and the pairing fingerprint, plus a link across to the real HTTPS page,
where the fingerprint confirmation and the encrypted credential exchange
still happen exactly as before. Auto-joining the AP and auto-opening
this page is a convenience on top of that flow; it does not replace the
fingerprint check, which stays the actual trust anchor (see app.py).

Depends only on Flask and qr_display.PairingInfo; it is started from
app.py's run() in a background thread, bound to port 80 (the port every
OS's captive-portal probe expects, and, on Linux, one more reason this
whole device process needs to run as root, same as nmcli already does).
"""

from __future__ import annotations

import logging
from html import escape

from flask import Flask, redirect

import qr_display

logger = logging.getLogger("teton.captive_portal")

# Paths each OS's network stack requests, unprompted, right after
# joining a Wi-Fi network, to decide whether it has real internet access
# or is behind a captive portal. Exact hosts/paths vary by OS version;
# this list covers the common ones, and the catch-all route below means
# an unlisted probe still gets a coherent response rather than a 404.
ANDROID_PROBE_PATHS = ("/generate_204", "/gen_204")
APPLE_PROBE_PATHS = ("/hotspot-detect.html", "/library/test/success.html")
WINDOWS_PROBE_PATHS = ("/connecttest.txt", "/ncsi.txt", "/redirect")


def _render_landing_page(pairing: qr_display.PairingInfo, secure_url: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Teton Setup</title>
<style>
  body {{ font-family: -apple-system, system-ui, sans-serif; background: linear-gradient(160deg, #eef3ea, #dde8db);
         color: #2f3b33; margin: 0; padding: 32px 20px; text-align: center; }}
  .card {{ background: #fffdf9; border-radius: 20px; padding: 28px 24px; max-width: 420px; margin: 0 auto;
          box-shadow: 0 10px 30px rgba(47, 59, 51, 0.16); }}
  h1 {{ font-size: 1.3rem; margin: 0 0 6px; }}
  p {{ color: #6b7a70; font-size: 0.95rem; }}
  a.button {{ display: inline-block; margin-top: 18px; padding: 14px 28px; background: #4f7a63;
             color: #fffdf9; border-radius: 12px; text-decoration: none; font-weight: 600; }}
  .fp {{ font-family: monospace; background: #e4ede4; padding: 8px 10px; border-radius: 8px; display: inline-block; margin-top: 10px; }}
</style>
</head>
<body>
  <div class="card">
    <h1>You're connected to the device</h1>
    <p>Tap below to continue to the secure setup page.</p>
    <a class="button" href="{escape(secure_url)}">Continue to secure setup</a>
    <p>Before entering any Wi-Fi password there, confirm this code matches the device's own screen:</p>
    <div class="fp">{escape(pairing.pubkey_fingerprint)}</div>
    <p>If the link does not open, open Safari (iPhone) or Chrome (Android)
    by hand and go to {escape(secure_url)}</p>
  </div>
</body>
</html>
"""


def build_app(pairing: qr_display.PairingInfo, secure_url: str) -> Flask:
    """Build the plain-HTTP captive-portal Flask app. Not run directly;
    app.py starts it in a background thread alongside the real HTTPS app."""
    app = Flask("teton-captive-portal")
    landing_html = _render_landing_page(pairing, secure_url)

    @app.get("/")
    def root():
        return landing_html

    @app.get(ANDROID_PROBE_PATHS[0])
    @app.get(ANDROID_PROBE_PATHS[1])
    def android_probe():
        # A real network answers with an empty HTTP 204 here. Redirecting
        # instead is what tells Android's network stack a captive portal
        # is present, and which URL to open for it.
        logger.info("Android captive-portal probe received, redirecting to the landing page")
        return redirect("/", code=302)

    @app.get(APPLE_PROBE_PATHS[0])
    @app.get(APPLE_PROBE_PATHS[1])
    def apple_probe():
        # A real network answers with an exact "Success" body here.
        # Serving the landing page directly, rather than redirecting, is
        # the more broadly compatible choice for Apple's Captive Network
        # Assistant, whose embedded browser has in the past restricted
        # navigating away from the probed path.
        logger.info("Apple captive-portal probe received, serving the landing page directly")
        return landing_html

    @app.get(WINDOWS_PROBE_PATHS[0])
    @app.get(WINDOWS_PROBE_PATHS[1])
    @app.get(WINDOWS_PROBE_PATHS[2])
    def windows_probe():
        logger.info("Windows captive-portal probe received, serving the landing page")
        return landing_html

    @app.get("/<path:_unused>")
    def catch_all(_unused):
        # Catches both a genuinely unrecognized OS probe path (useful to
        # know about, since ANDROID/APPLE/WINDOWS_PROBE_PATHS above is a
        # list of the common ones, not an exhaustive one) and ordinary
        # manual navigation from a technician's own browser.
        logger.debug("Unmatched request on the captive-portal listener: /%s", _unused)
        return landing_html

    return app
