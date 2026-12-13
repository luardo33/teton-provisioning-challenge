"""
qr_display.py

Renders the QR code a technician scans to join the device's temporary
access point.

The QR payload is now the standard `WIFI:` format that iOS and Android
recognize natively from the camera app:

    WIFI:T:WPA;S:Teton-Setup-ab12cd34;P:<random, generated at boot>;;

Scanning it offers the phone's own "Join Network" action, no app and no
typing needed. An earlier version of this QR instead carried a small
JSON document (device_id, pubkey, pubkey_fp, server_url) for a human to
read off a generic QR scanner, but nothing in this project ever parsed
that JSON back out of an image: the real pairing handshake always goes
over GET /api/pair once the browser (or configurator_cli.py) is already
talking to the device, after joining the Wi-Fi network some other way.
Since the AP credentials are the one piece of information that actually
benefits from being camera-readable in a way the phone's OS acts on, the
QR now carries only those, in the one format phones recognize for it.
PairingInfo still carries the rest (device_id, pubkey, fingerprint,
server_url) for the text shown alongside the QR and for the fallback
instructions below it.

The ap_password here only protects the local setup Wi-Fi network, it is
not a hospital network credential. It is generated fresh every time the
device starts a provisioning session, is random, and is never reused.

If no screen is attached (headless device), falls back to printing the
same information as text plus an ASCII-art QR code to the terminal, so a
technician with only a printed card or a terminal view can still copy the
AP password and URL by hand if needed.
"""

from __future__ import annotations

import io
import json
from dataclasses import dataclass

import qrcode

# Characters the WIFI: QR format requires to be backslash-escaped inside
# the SSID and password fields, since they are the format's own field
# and record separators. The device's own generated AP passwords never
# contain any of these (see provisioning_session._generate_ap_password),
# but the SSID or a hand-edited password could in principle, so this is
# applied unconditionally rather than assumed unnecessary.
_WIFI_QR_SPECIAL_CHARS = "\\;,:\""


def _escape_wifi_qr_value(value: str) -> str:
    return "".join(f"\\{ch}" if ch in _WIFI_QR_SPECIAL_CHARS else ch for ch in value)


def wifi_join_qr_payload(ssid: str, password: str) -> str:
    """Build the standard WIFI: QR payload for joining a WPA/WPA2 network.

    This is the exact text format both iOS's Camera app and Android's
    camera/Lens recognize and offer a one-tap "Join Network" action for,
    with no app install and no manual SSID/password entry.
    """
    return f"WIFI:T:WPA;S:{_escape_wifi_qr_value(ssid)};P:{_escape_wifi_qr_value(password)};;"


@dataclass
class PairingInfo:
    device_id: str
    ap_ssid: str
    ap_password: str
    server_url: str
    pubkey_b64: str
    pubkey_fingerprint: str
    # The one-time setup PIN (see provisioning_session._generate_pin).
    # Deliberately left out of to_json() below and out of
    # provisioning_session.pairing_response() (what GET /api/pair
    # serves): this field exists on PairingInfo only so the
    # terminal/screen banner below can show it. If to_json() or any
    # other serialization of this object is ever extended, this field
    # must stay out of it, the same way ap_password must never reach a
    # log or response meant for anyone but the person standing at the
    # device.
    pin: str

    def to_json(self) -> str:
        """Kept for reference/debug logging; no longer what the QR encodes
        (see module docstring) and not read back by any code in this
        project. Deliberately does not include pin, see the field's own
        comment above."""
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

    def wifi_qr_payload(self) -> str:
        return wifi_join_qr_payload(self.ap_ssid, self.ap_password)


def _center(text: str, width: int) -> str:
    return text.center(width)


def _indented(text: str, prefix: str = "   ") -> str:
    """Indents every line of a multi-line block to match the numbered
    steps' own indentation, so a box sits visually inside its step
    instead of snapping back to the left margin."""
    return "\n".join(f"{prefix}{line}" for line in text.split("\n"))


def _box(lines: list[str]) -> str:
    """Draws a bordered box around the given lines, sized to the longest
    one, with every line centered inside it.

    Used so a value that actually matters to the person standing at the
    device (the setup network name and password, the verification key,
    the PIN) visually stands apart from the surrounding paragraph of
    instructions, instead of being just another word in a sentence,
    which was hard to pick out at a glance for a non-technical reader.
    """
    width = max((len(line) for line in lines), default=0)
    top = "+" + "-" * (width + 2) + "+"
    body = "\n".join(f"| {line.center(width)} |" for line in lines)
    return f"{top}\n{body}\n{top}"


def render_qr_png(pairing_info: PairingInfo, out_path: str) -> None:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(pairing_info.wifi_qr_payload())
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    img.save(out_path)


def render_qr_terminal(pairing_info: PairingInfo) -> str:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(pairing_info.wifi_qr_payload())
    qr.make(fit=True)

    buf = io.StringIO()
    qr.print_ascii(out=buf, tty=False)
    ascii_qr = buf.getvalue()

    banner_width = 40
    wifi_box = _box(
        [
            f"NETWORK:  {pairing_info.ap_ssid}",
            f"PASSWORD: {pairing_info.ap_password}",
        ]
    )
    key_box = _box([f"KEY: {pairing_info.pubkey_fingerprint}"])
    pin_box = _box([f"PIN: {pairing_info.pin}"])

    summary = (
        f"\n{'=' * banner_width}\n"
        f"{_center('Teton Device Setup', banner_width)}\n"
        f"{'=' * banner_width}\n\n"
        f"1. Scan the QR code below with your phone's camera and tap\n"
        f"   'Join Network' when it appears. Your phone should then show\n"
        f"   a 'Sign in to network' prompt that opens the setup page for\n"
        f"   you; tap it.\n"
        f"   If nothing pops up within about 10 seconds, do this by hand:\n"
        f"   join this Wi-Fi network from your phone's Wi-Fi settings,\n\n"
        f"{_indented(wifi_box)}\n\n"
        f"   then open your phone's own browser app (Safari on iPhone,\n"
        f"   Chrome on Android) and type this address into it:\n"
        f"   {pairing_info.server_url}\n"
        f"   The browser will warn the connection is not private. This is\n"
        f"   expected (see step 2 below). Accept it.\n"
        f"   If the page stays blank after that, reload it once, some\n"
        f"   browsers need a second try with a self-signed certificate.\n\n"
        f"2. Confirm this key matches what the setup page shows you:\n\n"
        f"{_indented(key_box)}\n\n"
        f"3. When asked, enter this one-time setup PIN:\n\n"
        f"{_indented(pin_box)}\n\n"
        f"   (shown only here, never share it over a call or message, only\n"
        f"   someone standing at this device needs it)\n"
        f"4. Enter your facility's Wi-Fi name and password when asked.\n\n"
        f"{ascii_qr}\n"
        f"(If nothing pops up on the phone, that's normal on some phones,\n"
        f"just follow step 1 by hand. Keep the PIN private: it's how the\n"
        f"device knows you're the one standing here, not someone else on\n"
        f"the network.)\n"
    )
    return summary
