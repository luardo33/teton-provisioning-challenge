#!/usr/bin/env bash
#
# factory_reset.sh — puts a provisioned Teton Device back into setup
# mode, for a real device installed as the teton-provisioning.service
# systemd unit (see README.md and systemd/teton-provisioning.service).
#
# A provisioned device's service is intentionally not running (see the
# unit's ConditionPathExists=): once device/provisioning_session.py
# records a successful join, systemd skips starting it again on every
# later boot. Reversing that is exactly these three steps:
#
#   1. Remove the marker file that condition checks for.
#   2. Remove the saved facility-network connection profile, so the
#      device does not simply rejoin the same network on its own the
#      next time NetworkManager comes up.
#   3. Start the service now, rather than requiring a reboot, so a
#      technician doing this in the field sees the setup AP come back
#      immediately.
#
# This is a deliberately small, scriptable stand-in for the physical
# button + LED reset flow described in docs/ARCHITECTURE.md as future
# work: pressing a real factory-reset button on the device would run
# the same three steps.
#
# A reset run this way (or by a future button/remote-trigger watcher,
# see docs/ARCHITECTURE.md section 6, item 8) is otherwise invisible
# the moment the terminal it ran in closes. It is logged to the system
# journal below (logger -t teton-factory-reset) precisely so "was this
# device ever factory reset, and when" can be answered from
# `journalctl -t teton-factory-reset` instead of nobody's memory.
#
# Usage: sudo ./scripts/factory_reset.sh

set -euo pipefail

LOG_TAG="teton-factory-reset"

if [ "$(id -u)" -ne 0 ]; then
    echo "This needs root (it removes a system-owned file, deletes an nmcli" >&2
    echo "connection profile, and restarts a systemd service). Re-run with sudo." >&2
    exit 1
fi

# Must match provisioning_session.PROVISIONED_MARKER_PATH's default and
# the literal path in systemd/teton-provisioning.service's
# ConditionPathExists=; TETON_PROVISIONED_MARKER lets a test environment
# override it the same way the Python side does, without touching the
# real path on a dev machine.
MARKER="${TETON_PROVISIONED_MARKER:-/var/lib/teton-provisioning/provisioned}"

# Must match the connection name device/provisioning_session.py's
# _connect_in_background() asks network_manager.py to create when it
# joins the facility network.
TARGET_CONNECTION_NAME="teton-target-network"

echo "--- Factory reset: $(date -u --iso-8601=seconds) ---"
logger -t "$LOG_TAG" "Factory reset started${SUDO_USER:+ (invoked by $SUDO_USER)}"

if [ -f "$MARKER" ]; then
    echo "Removing provisioned marker: $MARKER"
    rm -f "$MARKER"
    MARKER_WAS_PRESENT="yes"
else
    echo "No provisioned marker at $MARKER (already reset, or never provisioned)"
    MARKER_WAS_PRESENT="no"
fi

echo "Removing the saved facility-network connection, if any: $TARGET_CONNECTION_NAME"
nmcli connection delete "$TARGET_CONNECTION_NAME" 2>/dev/null || echo "  (none found, nothing to remove)"

if systemctl list-unit-files teton-provisioning.service >/dev/null 2>&1; then
    echo "Restarting teton-provisioning.service so setup mode starts now, not on next boot"
    systemctl restart teton-provisioning.service
    sleep 1
    systemctl status teton-provisioning.service --no-pager || true
else
    echo "teton-provisioning.service is not installed; run device/app.py directly to re-provision"
fi

echo "--- Done. The device is back in setup mode. ---"
logger -t "$LOG_TAG" "Factory reset completed (provisioned marker was present: $MARKER_WAS_PRESENT)"
