#!/usr/bin/env python3
"""
configurator_cli.py

A command-line configurator, offered as an alternative to the browser-based
one in configurator_web/ for a technician who would rather run a script on
a second laptop than use a phone browser, and used here as the automated
test harness for the full protocol (see scripts/demo.sh).

It performs the exact same steps as the browser app:
  1. GET /api/pair, show the device's key fingerprint for manual confirmation.
  2. Derive a shared session key (X25519 + HKDF-SHA256) and encrypt the
     target Wi-Fi credentials with AES-256-GCM.
  3. POST /api/provision (with the one-time setup PIN shown on the
     device's own screen), then poll /api/status until the device
     reports connected or failed.

Usage:
    python3 configurator_cli.py --url https://192.168.4.1:8443 \\
        --ssid "HospitalWing-Main" --wifi-password "..." \\
        --pin 123456 [--insecure] [--yes]

--insecure skips TLS certificate verification (needed for the device's
self-signed cert unless you have installed it as trusted). --yes skips
the interactive "does this fingerprint match the device screen?" prompt,
for scripted/CI use only; a real technician run should never pass --yes.
--pin is the one-time setup PIN shown on the device's own screen, never
fetched from any API by this tool (omit it to be prompted interactively;
--yes with no --pin is an error, since there would be no one to prompt).
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import time

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))
import crypto_utils as crypto  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Teton configurator (CLI)")
    parser.add_argument("--url", required=True, help="Device base URL, e.g. https://192.168.4.1:8443")
    parser.add_argument("--ssid", required=True, help="Target Wi-Fi network name")
    parser.add_argument("--wifi-password", default=None, help="Target Wi-Fi password (omit to be prompted securely)")
    parser.add_argument("--insecure", action="store_true", help="Do not verify the device's TLS certificate")
    parser.add_argument("--yes", action="store_true", help="Skip the fingerprint confirmation prompt (scripted use only)")
    parser.add_argument(
        "--pin",
        default=None,
        help="One-time setup PIN shown on the device's own screen (omit to be prompted)",
    )
    args = parser.parse_args()

    if args.pin is None and args.yes:
        print(
            "[configurator] --yes given with no --pin: there is no one to prompt and this tool "
            "never fetches the PIN itself. Pass --pin with the value shown on the device screen."
        )
        return 2

    verify = not args.insecure
    if args.insecure:
        import urllib3

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    wifi_password = args.wifi_password or getpass.getpass("Target Wi-Fi password: ")

    print(f"[configurator] contacting device at {args.url} ...")
    pair_resp = requests.get(f"{args.url}/api/pair", verify=verify, timeout=10)
    pair_resp.raise_for_status()
    pair_data = pair_resp.json()

    print(f"[configurator] device fingerprint: {pair_data['pubkey_fp']}")
    if not args.yes:
        answer = input("Does this match the code shown on the device screen? [y/N] ").strip().lower()
        if answer != "y":
            print("[configurator] Aborting: fingerprint not confirmed. This protects against a rogue access point.")
            return 1

    # Unlike the fingerprint above, the PIN is never fetched from the
    # API: GET /api/pair hands out the fingerprint (and the key it is
    # derived from) to anyone who asks, so confirming it only guards
    # against a rogue device, not a rogue configurator. The PIN is only
    # ever shown on the device's own screen, so having it is what
    # actually proves this tool is being run by someone standing at the
    # device (see device/provisioning_session.py).
    pin = args.pin or input("Enter the one-time setup PIN shown on the device screen: ").strip()

    device_pub = crypto.public_key_from_b64(pair_data["pubkey"])
    configurator_keys = crypto.KeyPair.generate()
    session_key = crypto.derive_session_key(configurator_keys.private_key, device_pub)

    envelope = crypto.encrypt_payload(
        session_key,
        {"ssid": args.ssid, "password": wifi_password},
        associated_data=pair_data["device_id"].encode(),
    )

    print("[configurator] sending encrypted credentials ...")
    provision_resp = requests.post(
        f"{args.url}/api/provision",
        json={
            "configurator_pubkey": configurator_keys.public_bytes_b64(),
            "envelope": envelope,
            "pin": pin,
        },
        verify=verify,
        timeout=15,
    )

    if provision_resp.status_code != 200:
        print(f"[configurator] device rejected the request: {provision_resp.text}")
        return 1

    print("[configurator] waiting for the device to join the network ...")
    # The device tears down this setup network partway through, win or
    # lose (joining the facility Wi-Fi, or restarting this same AP after
    # a failed attempt), so a request here briefly failing is expected
    # mid-attempt, not a final answer: keep polling through it instead
    # of crashing on the first dropped connection (see app.js's
    # pollStatus(), which has the same logic for the browser configurator).
    lost_connection = False
    for _ in range(40):
        try:
            status_resp = requests.get(f"{args.url}/api/status", verify=verify, timeout=10)
            status = status_resp.json()
            lost_connection = False
        except requests.exceptions.RequestException:
            lost_connection = True
            time.sleep(1)
            continue

        state = status.get("state")
        if state == "connected":
            print(f"[configurator] SUCCESS. Device is on the network at {status.get('ip')}")
            return 0
        if state == "failed":
            print(f"[configurator] FAILED: {status.get('error')}")
            return 1
        time.sleep(1)

    if lost_connection:
        print(
            "[configurator] Lost connection to the device's setup network and it did not come "
            "back. That is expected if it joined your facility Wi-Fi; check the device itself, "
            "or look for it on your facility network, to confirm."
        )
    else:
        print("[configurator] Timed out waiting for the device.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
