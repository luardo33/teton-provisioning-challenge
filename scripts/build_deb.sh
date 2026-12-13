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

# This becomes /etc/teton-provisioning.env on the target, the one file
# a real install is actually expected to edit (TETON_WIFI_INTERFACE).
cp systemd/teton-provisioning.env.example "$PKGROOT/etc/teton-provisioning.env"

cat > "$PKGROOT/DEBIAN/control" <<EOF
Package: $PKG_NAME
Version: $PKG_VERSION
Section: net
Priority: optional
Architecture: $PKG_ARCH
Depends: python3, python3-flask, python3-cryptography, python3-qrcode, python3-pil, python3-requests, python3-markdown, network-manager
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
if command -v systemctl >/dev/null 2>&1 && systemctl is-system-running >/dev/null 2>&1; then
    systemctl daemon-reload || true
fi
cat <<'MSG'
teton-provisioning installed.

Before starting it, edit /etc/teton-provisioning.env and set
TETON_WIFI_INTERFACE to this device's real Wi-Fi interface name
(see README.md's "Find your Wi-Fi interface name"). Then:

  sudo systemctl enable --now teton-provisioning.service

The service only activates it if this device is not already
provisioned; see README.md and docs/ARCHITECTURE.md.
MSG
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
