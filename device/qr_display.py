"""
qr_display.py

Renders the pairing QR code that the technician scans with the
configurator (phone or laptop camera) to join the device's temporary
access point and establish trust in its public key.

The QR payload is a small JSON document, never the target Wi-Fi
credentials, only information about the *temporary* provisioning channel:

    {
        "v": 1,
        "device_id": "teton-ab12cd34",
        "ap_ssid": "Teton-Setup-ab12cd34",
        "ap_password": "<random, generated at boot>",
        "server_url": "https://192.168.4.1:8443",
        "pubkey": "<base64 X25519 public key>",
        "pubkey_fp": "AB12-CD34-EF56-7890"
    }

The ap_password here only protects the local setup Wi-Fi network, it is
not a hospital network credential. It is generated fresh every time the
device starts a provisioning session, is random, and is never reused.

If no screen is attached (headless device), falls back to printing the
same information as text plus an ASCII-art QR code to the terminal, so a
technician with only a printed card or a terminal view can still copy the
AP password and URL by hand if needed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import qrcode


@dataclass
class PairingInfo:
    device_id: str
    ap_ssid: str
    ap_password: str
    server_url: str
    pubkey_b64: str
    pubkey_fingerprint: str

    def to_json(self) -> str:
        return json.dumps(
            {
                "v": 1,
                "device_id": self.device_id,
                "ap_ssid": self.ap_ssid,
                "ap_password": self.ap_password,
                "server_url": self.server_url,
                "pubkey": self.pubkey_b64,
                "pubkey_fp": self.pubkey_fingerprint,
            }
        )


def render_qr_png(pairing_info: PairingInfo, out_path: str) -> None:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(pairing_info.to_json())
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    img.save(out_path)


def render_qr_terminal(pairing_info: PairingInfo) -> str:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(pairing_info.to_json())
    qr.make(fit=True)

    import io

    buf = io.StringIO()
    qr.print_ascii(out=buf, tty=False)
    ascii_qr = buf.getvalue()

    summary = (
        f"\nTeton Device setup\n"
        f"-------------------\n"
        f"1. On your phone or laptop, join Wi-Fi network: {pairing_info.ap_ssid}\n"
        f"   Password: {pairing_info.ap_password}\n"
        f"2. Open a browser and go to: {pairing_info.server_url}\n"
        f"3. Confirm the key shown in the browser matches: {pairing_info.pubkey_fingerprint}\n"
        f"4. Enter your facility's Wi-Fi name and password when asked.\n\n"
        f"{ascii_qr}\n"
        f"(Scanning the QR code does steps 1-3 automatically on most phones.)\n"
    )
    return summary
