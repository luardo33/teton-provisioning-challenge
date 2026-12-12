#!/usr/bin/env bash
#
# demo.sh — runs the full provisioning flow end to end in simulate mode,
# with no real Wi-Fi hardware required, and saves the transcript as
# evidence under evidence/.
#
# This exercises the real device server (device/app.py), the real crypto
# code used by both sides, and both configurator implementations (the
# Node.js simulation of the actual browser app.js, and the Python CLI).
# The only thing simulated is the nmcli/hostapd calls themselves
# (device/network_manager.py --simulate), because this sandbox has no
# Wi-Fi radio. On real Ubuntu hardware, run with TETON_SIMULATE=0 instead
# (see README.md).
#
# Usage: ./scripts/demo.sh

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

EVIDENCE_DIR="$ROOT_DIR/evidence"
mkdir -p "$EVIDENCE_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TRANSCRIPT="$EVIDENCE_DIR/demo-run-$STAMP.log"

exec > >(tee "$TRANSCRIPT") 2>&1

echo "=== Teton provisioning demo (simulate mode) ==="
echo "Started: $(date -u --iso-8601=seconds)"
echo

echo "--- Starting device server (simulate mode, no real nmcli/hostapd calls) ---"
echo "(app.py generates its own TLS cert on startup, no separate step needed)"
export TETON_SIMULATE=1
export TETON_WIFI_INTERFACE=wlan0
# The captive-portal HTTP listener binds port 80 and needs root on real
# hardware. This sandbox run has no real phone to trigger it anyway (the
# whole point of the captive portal is an OS-level connectivity probe,
# which does not exist here), so it is disabled rather than left to fail
# with a permission error on every run.
export TETON_CAPTIVE_PORT=0
# A successful join writes a "this device is provisioned" marker (see
# device/provisioning_session.py and systemd/teton-provisioning.service's
# ConditionPathExists=). This demo has nothing to do with that real
# system path and may run as root (inside the Docker image, say), so
# point it at a throwaway file under evidence/ instead of ever touching
# /var/lib on whatever machine runs this script.
export TETON_PROVISIONED_MARKER="$EVIDENCE_DIR/demo-provisioned-marker"
(cd device && python3 app.py) &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT

sleep 2
echo "Device server pid=$SERVER_PID"
echo

# The real technician reads this PIN off the device's own screen; this
# demo has no human and no screen, so it falls back to the
# simulate-mode-only GET /api/debug/pin endpoint, which does not exist
# outside TETON_SIMULATE=1 (see device/app.py). A real device would
# print it as part of qr_display.render_qr_terminal()'s banner.
PIN=$(curl -sk https://127.0.0.1:8443/api/debug/pin | python3 -c "import sys,json;print(json.load(sys.stdin)['pin'])")
echo "Session PIN (debug endpoint, simulate mode only, never used this way on real hardware): $PIN"
echo

echo "--- Run 1: configurator = Node.js running the real browser app.js logic ---"
NODE_TLS_REJECT_UNAUTHORIZED=0 node scripts/node_configurator_sim.js \
    https://127.0.0.1:8443 "HospitalWing-Main" "S3cur3-Demo-Pass!" "$PIN"
echo

echo "--- Restarting device for a second clean run ---"
kill $SERVER_PID
wait $SERVER_PID 2>/dev/null || true
(cd device && python3 app.py) &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT
sleep 2

PIN=$(curl -sk https://127.0.0.1:8443/api/debug/pin | python3 -c "import sys,json;print(json.load(sys.stdin)['pin'])")
echo "Session PIN (debug endpoint, simulate mode only): $PIN"
echo

echo "--- Run 2: configurator = Python CLI (configurator_cli.py) ---"
python3 configurator_cli/configurator_cli.py \
    --url https://127.0.0.1:8443 \
    --ssid "HospitalWing-Main" \
    --wifi-password "S3cur3-Demo-Pass!" \
    --pin "$PIN" \
    --insecure --yes
echo

echo "--- Running the automated test suite (crypto + session state machine) ---"
python3 -m pytest tests/ -v
echo

kill $SERVER_PID 2>/dev/null || true
trap - EXIT

echo "=== Demo complete ==="
echo "Finished: $(date -u --iso-8601=seconds)"
echo "Transcript saved to: $TRANSCRIPT"
