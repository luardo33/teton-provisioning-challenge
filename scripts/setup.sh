#!/usr/bin/env bash
#
# setup.sh — installs everything needed to run either demo path in this
# repo (the simulated demo in README.md's "Quick start", and the real
# Wi-Fi hardware run), so a reviewer does not have to cross-reference
# two different "Setup" sections and copy-paste apt/pip commands by
# hand. Safe to re-run: apt and pip both skip what is already
# installed or satisfied.
#
# This only installs dependencies. It does not run anything: see
# README.md for "./scripts/demo.sh" (simulated) or "python3 app.py"
# (real hardware).
#
# Usage: ./scripts/setup.sh

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

sudo apt update
sudo apt install -y python3 python3-pip nodejs npm network-manager

# Ubuntu's system Python is "externally managed" (PEP 668); without
# this flag pip refuses to install anything outside a venv. A venv is
# usually the right answer, but the device-side service actually runs
# as root, manually with sudo or under systemd (see
# systemd/teton-provisioning.service), where a per-user venv would not
# be on PATH anyway. Installing system-wide here matches how the real
# device image installs Python dependencies.
pip install --break-system-packages -r requirements.txt

echo
echo "Setup complete."
echo "  Simulated demo (no Wi-Fi hardware needed): ./scripts/demo.sh"
echo "  Real hardware: see README.md, 'Find your Wi-Fi interface name' onward."
