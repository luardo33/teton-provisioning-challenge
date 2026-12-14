import dataclasses
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

from qr_display import PairingInfo, _box, render_qr_terminal, wifi_join_qr_payload


def _pairing(ap_ssid="Teton-Setup-ab12cd34", ap_password="xK7mPz2QnR4t"):
    return PairingInfo(
        device_id="teton-ab12cd34",
        ap_ssid=ap_ssid,
        ap_password=ap_password,
        server_url="https://10.42.0.1:8443",
        pubkey_b64="deadbeef",
        pubkey_fingerprint="AB12-CD34-EF56-7890",
    )


def test_wifi_join_qr_payload_matches_the_standard_format():
    payload = wifi_join_qr_payload("Teton-Setup-ab12cd34", "xK7mPz2QnR4t")
    assert payload == "WIFI:T:WPA;S:Teton-Setup-ab12cd34;P:xK7mPz2QnR4t;;"


def test_wifi_join_qr_payload_escapes_special_characters():
    # A ssid/password containing a field separator must not be allowed to
    # break out of its own field and corrupt the QR payload.
    payload = wifi_join_qr_payload('We;ird,SSID:"name"', 'pa\\ss')
    assert payload == 'WIFI:T:WPA;S:We\\;ird\\,SSID\\:\\"name\\";P:pa\\\\ss;;'


def test_pairing_info_wifi_qr_payload_uses_the_setup_ap_credentials():
    # The QR must only ever carry the device's own temporary setup AP
    # credentials, never the facility's real target Wi-Fi password (that
    # one travels encrypted, over the app-layer crypto, not a QR code).
    pairing = _pairing(ap_ssid="Teton-Setup-ab12cd34", ap_password="xK7mPz2QnR4t")
    assert pairing.wifi_qr_payload() == wifi_join_qr_payload("Teton-Setup-ab12cd34", "xK7mPz2QnR4t")


def test_to_json_is_unchanged_for_reference_but_no_longer_what_the_qr_encodes():
    pairing = _pairing()
    assert pairing.ap_ssid in pairing.to_json()
    assert pairing.to_json() != pairing.wifi_qr_payload()


def test_pairing_info_has_no_pin_field():
    """Regression test for feature/button-instead-of-pin: PairingInfo
    used to carry a pin field (and this module's own _box'd pin_box in
    the banner), removed once the button's own physical-presence
    guarantee made it redundant (see device/provisioning_session.py).
    This guards against it quietly coming back."""
    pairing = _pairing()
    assert not hasattr(pairing, "pin")
    assert "pin" not in {f.name for f in dataclasses.fields(pairing)}


def test_render_qr_terminal_names_the_phones_own_browser_app_for_the_fallback():
    """Regression test: an earlier version just said 'open a browser',
    which is vague for a non-technical reader who may not know their
    phone has one, or which one. The fallback must name the actual app
    by platform, not just the generic word 'browser'."""
    banner = render_qr_terminal(_pairing())
    assert "Safari on iPhone" in banner
    assert "Chrome on Android" in banner


def test_render_qr_terminal_separates_the_setup_network_name_and_password_into_a_box():
    """These used to be buried mid-sentence ("join Wi-Fi network 'X' by
    hand (password: Y)"), easy to miss for someone reading this screen
    under pressure. They must now be pulled out onto their own clearly
    labeled lines."""
    pairing = _pairing(ap_ssid="Teton-Setup-ab12cd34", ap_password="xK7mPz2QnR4t")
    banner = render_qr_terminal(pairing)
    assert "NETWORK:  Teton-Setup-ab12cd34" in banner
    assert "PASSWORD: xK7mPz2QnR4t" in banner


def test_render_qr_terminal_separates_the_verification_key_into_a_box():
    pairing = _pairing()
    banner = render_qr_terminal(pairing)
    assert "KEY: AB12-CD34-EF56-7890" in banner


def test_box_sizes_itself_to_the_longest_line_and_centers_the_rest():
    box = _box(["short", "a much longer line"])
    lines = box.split("\n")
    assert len(lines) == 4  # top border, 2 content lines, bottom border
    assert lines[0] == lines[-1]  # matching top/bottom border
    assert all(len(line) == len(lines[0]) for line in lines)  # all rows the same width
