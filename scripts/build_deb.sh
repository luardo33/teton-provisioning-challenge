#!/usr/bin/env bash
#
# build_deb.sh — builds a .deb package of the device-side provisioning
# service, using only what ships with every Ubuntu by default: dpkg-deb
# is part of the base dpkg package, present on any install, nothing
# extra to apt-get first. This is a plain dpkg-deb package, not a
# debhelper one (no debian/rules, no build dependency beyond dpkg
# itself), by design: this repo's primary, required way to run the
# demo is still the manual one in README.md ("Quick start" and
# "Running the real thing"); this package exists only for someone who
# wants a single reversible install/uninstall on a real device, never
# as a requirement to reproduce the submission.
#
# device/ is packaged (what actually runs ON the Teton Device). So is
# configurator_web/static/: device/app.py's STATIC_DIR
# (configurator_web/static, a sibling of device/) is what GET / and
# every other page actually serves to the technician's phone or
# laptop, over the device's own access point, not something that phone
# already has, so it has to ship with the device too, same relative
# layout as in this repo. (This was previously left out entirely,
# which would have 404'd the whole web UI, not just /help, on any
# real install from this package; caught while adding docs/ below, not
# something exercised by the install/remove/purge test, since that
# test never actually starts app.py and requests a page.)
#
# Also packaged: docs/CONFIGURATION_GUIDE.md and docs/images/, which
# device/app.py's GET /help route renders live, for a technician stuck
# on the setup page with no laptop or repo clone handy (see
# device/guide_render.py). docs/ARCHITECTURE.md and the committed
# CONFIGURATION_GUIDE.pdf are reference material for a reviewer of
# this repo, not something the device itself ever reads, so neither is
# packaged.
#
# configurator_cli/ is what a technician could instead run from a
# second laptop; it is never installed on the device itself.
#
# Usage: ./scripts/build_deb.sh
# Output: teton-provisioning_<version>_all.deb in the repo root.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PKG_NAME="teton-provisioning"
PKG_VERSION="1.0.0"
PKG_ARCH="all"

# Must match the WorkingDirectory/ExecStart already hardcoded in
# systemd/teton-provisioning.service as the "edit this" placeholder.
# Installing the package files at that exact path means the unit file
# ships completely unchanged, the same file the manual-install
# instructions in README.md point at.
INSTALL_PATH="/opt/teton-provisioning-challenge"

BUILD_DIR="$(mktemp -d)"
trap 'rm -rf "$BUILD_DIR"' EXIT
PKGROOT="$BUILD_DIR/pkgroot"

mkdir -p "$PKGROOT/DEBIAN"
mkdir -p "$PKGROOT$INSTALL_PATH"
mkdir -p "$PKGROOT/lib/systemd/system"
mkdir -p "$PKGROOT/etc"

cp -r device "$PKGROOT$INSTALL_PATH/device"

mkdir -p "$PKGROOT$INSTALL_PATH/configurator_web/static"
cp -r configurator_web/static/. "$PKGROOT$INSTALL_PATH/configurator_web/static/"

mkdir -p "$PKGROOT$INSTALL_PATH/docs/images"
cp docs/CONFIGURATION_GUIDE.md "$PKGROOT$INSTALL_PATH/docs/"
cp -r docs/images/. "$PKGROOT$INSTALL_PATH/docs/images/"

find "$PKGROOT$INSTALL_PATH" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
find "$PKGROOT$INSTALL_PATH" -name "*.pyc" -delete 2>/dev/null || true

# Ships the exact same file the manual "Installing as a systemd
# service" README section tells someone to hand-edit; here it needs no
# editing, because INSTALL_PATH above matches its baked-in placeholder.
cp systemd/teton-provisioning.service "$PKGROOT/lib/systemd/system/"

# feature/button-instead-of-pin branch only, not part of the PIN-based
# submission on master: the always-on watcher for
# device/button_listener.py (see that unit's own comments for why it
# has to be a separate unit from teton-provisioning.service). Packaged
# unconditionally rather than behind a branch check in this script,
# since this script itself only exists on this branch right now.
if [ -f systemd/teton-button-watcher.service ]; then
    cp systemd/teton-button-watcher.service "$PKGROOT/lib/systemd/system/"
fi

# This becomes /etc/teton-provisioning.env on the target, the one file
# a real install is actually expected to edit (TETON_WIFI_INTERFACE).
cp systemd/teton-provisioning.env.example "$PKGROOT/etc/teton-provisioning.env"

# python3-evdev (feature/button-instead-of-pin branch's button-watcher
# unit) lives in Ubuntu's Universe component, not Main; most desktop
# images have Universe enabled by default, but a minimal/server image
# might not, in which case `apt install ./this.deb` would fail to
# resolve it with a clear "unable to locate package" rather than
# something confusing, and `sudo add-apt-repository universe` fixes it.
cat > "$PKGROOT/DEBIAN/control" <<EOF
Package: $PKG_NAME
Version: $PKG_VERSION
Section: net
Priority: optional
Architecture: $PKG_ARCH
Depends: python3, python3-flask, python3-cryptography, python3-qrcode, python3-pil, python3-requests, python3-markdown, python3-evdev, network-manager
Maintainer: Eduardo Otero <eduardootero86@gmail.com>
Description: Teton Device Wi-Fi provisioning service
 Runs the local-network-only provisioning flow that lets a facilities
 technician hand a Teton Device its Wi-Fi credentials over a temporary
 access point, with no internet connection or cloud relay involved.
 .
 This package is entirely optional. The repository it was built from
 also runs with a single "python3 app.py" and no installation at all;
 see its README.md.
EOF

cat > "$PKGROOT/DEBIAN/postinst" <<'EOF'
#!/bin/sh
# Reload unit files if this system is actually running under systemd
# as PID 1. A build/test environment (this script's own CI, a plain
# chroot, most containers) usually is not, and a hard failure here
# would abort the whole package install over something cosmetic.
set -e

# TETON_ENV_FILE lets a test point this at a throwaway file instead of
# the real /etc path, the same seam provisioning_session.py already
# uses (TETON_PROVISIONED_MARKER) for the same reason: a test must
# never write to real system paths. A real install never sets this, so
# it defaults to the actual file this package ships.
ENV_FILE="${TETON_ENV_FILE:-/etc/teton-provisioning.env}"

# Tracked separately from the command -v/is-system-running check itself
# so the rest of this script can ask "are we for real here" once,
# instead of repeating that same compound check (and its two possible
# silent-skip reasons) at every later point that needs to know it.
UNDER_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && systemctl is-system-running >/dev/null 2>&1; then
    UNDER_SYSTEMD=1
    systemctl daemon-reload || true
fi

# Best-effort auto-detection of the real Wi-Fi interface name, so a
# facilities technician installing this on a device with exactly one
# Wi-Fi radio, the common case, does not have to run `nmcli device
# status` and hand-edit the env file, something the PDF's own "usable
# by a non-developer" constraint says cannot be assumed of them.
#
# Deliberately conservative on both sides:
#   - only touches the file if TETON_WIFI_INTERFACE still has this
#     package's own untouched "wlan0" placeholder, so a value someone
#     already customized, or a second postinst run on upgrade, is
#     never silently overwritten;
#   - only acts if nmcli reports exactly one Wi-Fi device. Zero means
#     no Wi-Fi hardware was found, nothing to pick; two or more is
#     genuinely ambiguous. A production BSP image would instead bake
#     the right name in at build time rather than guess, see
#     docs/ARCHITECTURE.md section 6.
# Either of those falls through to the manual instructions below,
# exactly like before this existed.
DETECTED_IFACE=""
if [ -f "$ENV_FILE" ] && grep -q '^TETON_WIFI_INTERFACE=wlan0$' "$ENV_FILE" && command -v nmcli >/dev/null 2>&1; then
    WIFI_IFACES="$(nmcli -t -f DEVICE,TYPE device status 2>/dev/null | awk -F: '$2 == "wifi" { print $1 }')"
    WIFI_IFACE_COUNT="$(printf '%s\n' "$WIFI_IFACES" | grep -c . || true)"
    if [ "$WIFI_IFACE_COUNT" -eq 1 ]; then
        DETECTED_IFACE="$WIFI_IFACES"
        sed -i "s/^TETON_WIFI_INTERFACE=wlan0\$/TETON_WIFI_INTERFACE=$DETECTED_IFACE/" "$ENV_FILE"
    fi
fi

# teton-provisioning.service itself is NOT enabled or started here
# anymore (feature/button-instead-of-pin branch; see
# docs/DEVELOPMENT_LOG.md for why this postinst used to do that, and
# docs/ARCHITECTURE.md section 6/7 for the design this replaces it
# with). It is only ever started on demand, by teton-button-watcher.service
# below, when the button is actually held 3-6 seconds. What this script
# enables and starts unconditionally is that watcher instead: unlike
# the provisioning service, it has no ConditionPathExists= of its own
# and does not depend on TETON_WIFI_INTERFACE being right (see that
# unit's own comments), so there is nothing ambiguous to fall back on
# here the way there was for the provisioning service's own messages
# below.
if [ "$UNDER_SYSTEMD" -eq 1 ]; then
    systemctl enable --now teton-button-watcher.service || true
fi

if [ -n "$DETECTED_IFACE" ]; then
    IFACE_NOTE="Detected a single Wi-Fi interface ($DETECTED_IFACE) and set
TETON_WIFI_INTERFACE to it automatically in $ENV_FILE."
else
    IFACE_NOTE="Could not auto-detect a single Wi-Fi interface (found zero, or
more than one). Edit $ENV_FILE and set TETON_WIFI_INTERFACE to this
device's real Wi-Fi interface name (see README.md's \"Find your Wi-Fi
interface name\") before using the button below, or provisioning will
keep failing once the AP opens."
fi

if [ "$UNDER_SYSTEMD" -eq 1 ]; then
    cat <<MSG
teton-provisioning installed. The button watcher is enabled and
running (teton-button-watcher.service).

$IFACE_NOTE

Hold the button (F12 is this development prototype's keyboard
stand-in, see device/button_listener.py) for 3-6 seconds to open the
setup AP, or 6+ seconds to factory reset. Watch for the pairing QR
code and PIN with:

  sudo journalctl -u teton-provisioning.service -f

teton-provisioning.service only starts, and only stays up for a few
minutes, while this device is not already provisioned; see README.md
and docs/ARCHITECTURE.md.
MSG
else
    cat <<MSG
teton-provisioning installed. This system does not appear to be
running under systemd right now, so start the button watcher yourself:

  sudo systemctl enable --now teton-button-watcher.service

$IFACE_NOTE

Hold the button (F12 is this development prototype's keyboard
stand-in) for 3-6 seconds to open the setup AP, or 6+ seconds to
factory reset. See README.md and docs/ARCHITECTURE.md.
MSG
fi
EOF
chmod 755 "$PKGROOT/DEBIAN/postinst"

cat > "$PKGROOT/DEBIAN/postrm" <<'EOF'
#!/bin/sh
# $1 is the action dpkg invokes this with: remove, purge, upgrade, ...
# (see Debian policy 6.5). Stop/disable on a plain remove; only purge
# also deletes the per-machine config and the provisioned marker.
set -e
if command -v systemctl >/dev/null 2>&1 && systemctl is-system-running >/dev/null 2>&1; then
    systemctl disable --now teton-provisioning.service >/dev/null 2>&1 || true
    # feature/button-instead-of-pin branch only: the always-on watcher
    # this postinst enables. Stopped here the same as the provisioning
    # service itself, so removing the package leaves nothing running.
    systemctl disable --now teton-button-watcher.service >/dev/null 2>&1 || true
    systemctl daemon-reload || true
fi
if [ "$1" = "purge" ]; then
    rm -f /etc/teton-provisioning.env
    rm -rf /var/lib/teton-provisioning
fi
EOF
chmod 755 "$PKGROOT/DEBIAN/postrm"

# /etc/teton-provisioning.env is meant to be hand-edited after install
# and survive a plain upgrade/reinstall; mark it so dpkg treats it like
# any other config file instead of silently overwriting local edits.
echo "/etc/teton-provisioning.env" > "$PKGROOT/DEBIAN/conffiles"

find "$PKGROOT" -type f -exec chmod 644 {} \;
find "$PKGROOT" -type d -exec chmod 755 {} \;
chmod 755 "$PKGROOT/DEBIAN/postinst" "$PKGROOT/DEBIAN/postrm"

OUT="$ROOT_DIR/${PKG_NAME}_${PKG_VERSION}_${PKG_ARCH}.deb"
dpkg-deb --build --root-owner-group "$PKGROOT" "$OUT"

echo
echo "Built: $OUT"
echo "Install with:   sudo apt install $OUT   (pulls in missing dependencies)"
echo "Remove with:    sudo apt remove $PKG_NAME"
echo "Purge with:     sudo apt purge $PKG_NAME   (also deletes the env file and the provisioned marker)"
