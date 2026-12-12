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
"""

from __future__ import annotations

import logging
import os
import ssl

from flask import Flask, jsonify, request, send_from_directory

from provisioning_session import ProvisioningSession

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("teton.app")

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "configurator_web", "static")

app = Flask(__name__, static_folder=None)

# A single provisioning session per device process. A real fleet deployment
# would restart this service (or create a fresh session) each time a
# technician puts the device into setup mode, never reusing keys across
# devices or across provisioning attempts.
INTERFACE = os.environ.get("TETON_WIFI_INTERFACE", "wlan0")
SIMULATE = os.environ.get("TETON_SIMULATE", "1") != "0"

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
        logger.exception("Provisioning failed")
        return jsonify({"status": "failed", "error": str(exc)}), 400
    return jsonify(result)


@app.get("/api/status")
def api_status():
    return jsonify(session.status())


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

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
    app.run(host=host, port=port, ssl_context=ctx)


if __name__ == "__main__":
    run()
