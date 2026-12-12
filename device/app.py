"""
app.py

HTTPS server the device runs on its temporary access point. Serves:

  GET  /                  -> the configurator web app (HTML/JS/CSS)
  GET  /api/pair          -> device's public key + fingerprint
  POST /api/provision     -> receive encrypted credentials, trigger connect
  GET  /api/status        -> poll connection status

Everything here is served over HTTPS with a self-signed certificate that
is generated fresh per device on first run (see gen_cert.py) and whose
fingerprint is embedded in the QR code, so the configurator can verify it
is talking to the real device and not a rogue AP impersonating it. The
browser will show a certificate warning on first connect (expected for a
self-signed cert with no CA); the pairing-code fingerprint check in the
web app is the actual trust anchor here, the TLS layer is defense in
depth on top of it.

run() also starts a second, plain-HTTP server (captive_portal.py, port
80) in a background thread. It exists only to answer the phone OS
connectivity checks that trigger an automatic "Sign in to network"
pop-up right after the QR-code Wi-Fi join, pointed at a landing page
that links across to this HTTPS server. See captive_portal.py for why
that landing page has to be plain HTTP, and why it does not weaken the
trust model above.
"""

from __future__ import annotations

import logging
import os
import ssl
import sys
import threading

from flask import Flask, jsonify, request, send_from_directory

from provisioning_session import ProvisioningSession

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class ColorLogFormatter(logging.Formatter):
    """Colors log lines by level in an interactive terminal, so a
    technician watching the console can spot a WARNING/ERROR at a
    glance instead of reading every line. Plain text (no color codes)
    when the output is not a terminal, such as when demo.sh pipes it
    through `tee` into evidence/: a log file full of escape codes is
    harder to read later, not easier."""

    _COLORS = {
        "DEBUG": "\033[90m",  # gray
        "INFO": "\033[32m",  # green
        "WARNING": "\033[33m",  # yellow
        "ERROR": "\033[31m",  # red
        "CRITICAL": "\033[97;41m",  # white on red
    }
    _RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        color = self._COLORS.get(record.levelname)
        return f"{color}{message}{self._RESET}" if color else message


def _configure_logging() -> None:
    handler = logging.StreamHandler()
    formatter = ColorLogFormatter(LOG_FORMAT) if sys.stderr.isatty() else logging.Formatter(LOG_FORMAT)
    handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[handler])


_configure_logging()
logger = logging.getLogger("teton.app")

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "configurator_web", "static")

app = Flask(__name__, static_folder=None)

# A single provisioning session per device process. A real fleet deployment
# would restart this service (or create a fresh session) each time a
# technician puts the device into setup mode, never reusing keys across
# devices or across provisioning attempts.
INTERFACE = os.environ.get("TETON_WIFI_INTERFACE", "wlan0")
SIMULATE = os.environ.get("TETON_SIMULATE", "1") != "0"
# Every OS's captive-portal probe expects plain HTTP on the standard
# port 80, so that is the real default. Settable to something else (or
# to 0 to disable the listener outright) for environments that cannot
# bind a privileged port, such as this project's own test suite and
# scripts/demo.sh.
CAPTIVE_PORT = int(os.environ.get("TETON_CAPTIVE_PORT", "80"))

session = ProvisioningSession(interface=INTERFACE, simulate=SIMULATE)


@app.get("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/<path:filename>")
def static_files(filename):
    return send_from_directory(STATIC_DIR, filename)


@app.get("/api/pair")
def api_pair():
    return jsonify(session.pairing_response())


@app.post("/api/provision")
def api_provision():
    body = request.get_json(force=True, silent=False)
    configurator_pubkey = body["configurator_pubkey"]
    envelope = body["envelope"]
    try:
        result = session.receive_credentials(configurator_pubkey, envelope)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Provisioning request failed")
        # Never forward str(exc) to the client: it can repeat internal
        # detail (a library's own exception text, an internal state
        # name) that has no business leaving the device over the setup
        # AP, to whoever is connected to it. session._error already
        # holds a safe, specific message for the cases that set it
        # (e.g. a decrypt failure); anything else gets a generic one.
        # The real detail is in the log line above either way.
        safe_message = session._error or "Could not process the request. Check the pairing code and try again."
        return jsonify({"status": "failed", "error": safe_message}), 400
    return jsonify(result)


@app.get("/api/status")
def api_status():
    return jsonify(session.status())


def _run_captive_app(captive_app, host: str, port: int) -> None:
    """Runs in its own background thread. A bind failure here (no root,
    something else already on the port) must never take down the real
    HTTPS provisioning server: it only means a phone never gets the
    automatic captive-portal pop-up and has to open a browser by hand,
    exactly as before this feature existed."""
    try:
        captive_app.run(host=host, port=port, debug=False, use_reloader=False)
    except OSError as exc:
        logger.warning("Could not start captive-portal HTTP listener on port %d: %s", port, exc)


def _start_captive_portal(host: str, pairing, secure_url: str) -> None:
    if CAPTIVE_PORT == 0:
        logger.info("Captive-portal HTTP listener disabled (TETON_CAPTIVE_PORT=0)")
        return
    import captive_portal

    captive_app = captive_portal.build_app(pairing, secure_url)
    thread = threading.Thread(
        target=_run_captive_app, args=(captive_app, host, CAPTIVE_PORT), daemon=True
    )
    thread.start()
    logger.info("Captive-portal HTTP listener starting on port %d", CAPTIVE_PORT)


def run(host: str = "0.0.0.0", port: int = 8443, cert_path: str = "device.crt", key_path: str = "device.key"):
    pairing = session.start()
    import qr_display

    print(qr_display.render_qr_terminal(pairing))
    try:
        qr_display.render_qr_png(pairing, "pairing_qr.png")
        print("QR code also saved to pairing_qr.png")
    except Exception as exc:  # noqa: BLE001 - PNG rendering is a nice-to-have
        logger.warning("Could not render QR PNG: %s", exc)

    # The AP's real gateway IP is only known now, after session.start()
    # brought the hotspot up (NetworkManager picks it, it is not always
    # 192.168.4.1). Generate the cert here, with that real IP in its SAN,
    # instead of relying on a cert made ahead of time with a guessed
    # address: otherwise the browser's certificate warning is for the
    # wrong address entirely, on top of being self-signed.
    from urllib.parse import urlparse

    import gen_cert

    ap_ip = urlparse(pairing.server_url).hostname
    gen_cert.generate_self_signed_cert(cert_path, key_path, ip_address=ap_ip)

    _start_captive_portal(host, pairing, secure_url=pairing.server_url)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
    app.run(host=host, port=port, ssl_context=ctx)


if __name__ == "__main__":
    run()
