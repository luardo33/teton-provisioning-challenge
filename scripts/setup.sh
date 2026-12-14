#!/usr/bin/env bash
#
# setup.sh — installs everything needed to run either demo path in this
# repo (the simulated demo in README.md's "Quick start", and the real
# Wi-Fi hardware run), so a reviewer does not have to cross-reference
# two different "Setup" sections and copy-paste apt/pip commands by
# hand. Safe to re-run: apt and pip both skip what is already
# installed or satisfied.
#
# Ubuntu/Debian only: this calls apt directly, matching the rest of the
# repo (NetworkManager via nmcli, the systemd unit, the .deb package).
# There is no other supported target OS.
#
# This only installs dependencies. It does not run anything: see
# README.md for "./scripts/demo.sh" (simulated) or "python3 app.py"
# (real hardware).
#
# Usage: ./scripts/setup.sh

set -euo pipefail

if ! command -v apt >/dev/null 2>&1; then
    echo "error: apt not found. This script, and this repo's device/ code," >&2
    echo "targets Ubuntu/Debian only (see scripts/setup.sh's own header)." >&2
    exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

sudo apt update
sudo apt install -y python3 python3-pip python3-dev build-essential nodejs npm network-manager curl

# curl is used by scripts/demo.sh to read the simulate-mode debug PIN
# endpoint (see device/app.py's /api/debug/pin). It ships on most
# desktop Ubuntu images but is not guaranteed, a minimal/server or live
# image can be missing it, so it is installed explicitly rather than
# assumed.
#
# python3-dev and build-essential are for evdev (requirements.txt),
# used only by device/button_listener.py's prototype, not app.py
# itself. evdev has no prebuilt wheel for most platforms, so pip
# compiles a small C extension against Python's own headers; without
# these two packages that compile step fails on a fresh machine.

# Ubuntu's system Python is "externally managed" (PEP 668); without
# --break-system-packages pip refuses to install anything outside a
# venv. A venv is usually the right answer, but device/app.py itself
# runs as root (manually with sudo, or under systemd, see
# systemd/teton-provisioning.service), because nmcli and binding port
# 80 both need root. A plain "pip install" here, run as the regular
# user, installs into that user's own ~/.local, which root's own
# Python does not see, so app.py would fail with ModuleNotFoundError
# the moment it is actually run with sudo. Installing with sudo here
# puts the packages somewhere root's Python can see, matching what
# actually runs the app.
sudo pip install --break-system-packages -r requirements.txt

echo
echo "Setup complete."
echo "  Simulated demo (no Wi-Fi hardware needed): ./scripts/demo.sh"
echo "  Real hardware: see README.md, 'Find your Wi-Fi interface name' onward."
