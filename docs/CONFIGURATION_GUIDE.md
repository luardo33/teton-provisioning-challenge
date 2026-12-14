# Teton Device: configuration guide

Captured on real hardware (ASUS VivoBook, Ubuntu 26.04 LTS, Wi-Fi
interface `wlo1`), button-based flow (current, replaces the earlier
PIN-based one). Also served live at `GET /help`.

## 1. Build and install

On the device (or wherever you build the `.deb`):

```bash
git pull
./scripts/build_deb.sh
sudo apt purge -y teton-provisioning
sudo apt install -y ./teton-provisioning_1.0.0_all.deb
```

Purge before reinstalling, not just `install`:

- `/etc/teton-provisioning.env` is a dpkg conffile. Purge removes it
  completely; a plain reinstall keeps a hand-edited copy (e.g.
  `TETON_BUTTON_DEVICE`, section 4).
- The provisioned marker survives a purge+reinstall. For a clean
  "freshly provisioned" start, factory-reset (section 3) instead.

The systemd unit runs `device/button_listener.py`, not `device/app.py`,
as the one always-on process; it calls into the same provisioning
logic once the button is held. See `docs/DESIGN_DISCUSSION.md` items 2
and 3 for why it's one service instead of two.

Confirm it's up, and leave this running in its own terminal for every
step below:

```bash
systemctl status teton-provisioning.service
journalctl -u teton-provisioning.service -f
```

## 2. The button

The button is `F12` (a real GPIO button hasn't been tried yet; see
`docs/ARCHITECTURE.md` section 5). Plain `F12` often sends a media key
instead of `KEY_F12` unless Fn-lock is on (`KEY_PAGEDOWN` on one test
laptop) — if holding it produces nothing in the journal, check Fn-lock
first.

Duration determines the action (key-down to key-up):

| Hold duration | Action |
|---|---|
| under 3s | ignored |
| 3s to 6s | open (or extend) the setup AP, unless already provisioned |
| 6s or more | factory reset |

No PIN: the button hold itself proves physical presence
(`docs/DESIGN_DISCUSSION.md` item 3).

## 3. Provisioning, step by step

Hold the button 3-6s. The device starts a temporary AP and shows a QR
code and a verification fingerprint on its own screen.

Scan the QR code with a phone:

![Scanning the device's QR code](images/01-qr-scan.png)

This triggers the phone's join prompt:

![Phone prompted to join the device's setup network](images/02-join-prompt.png)

Safari (or Chrome on Android) opens the captive portal automatically:

![Captive portal, continue to secure setup](images/03-captive-portal.png)

The device's certificate is self-signed, so the browser warns once —
expected, the fingerprint check is the real trust anchor, TLS is
defense in depth on top of it:

![Expected certificate warning on first connect](images/04-cert-warning.png)

The setup page asks to confirm the fingerprint matches the device's
own screen, then for the facility Wi-Fi name and password:

![Setup page, empty fields](images/05-setup-form-empty.png)

![Setup page filled in, ready to connect](images/06-setup-form-filled.png)

On success, the device joins the facility network:

![Device connected to the facility Wi-Fi](images/07-wifi-connected.jpg)

A phone on the device's temporary network normally loses that
connection once the device switches away — expected, not a bug. The
device's own log or screen is the reliable source of truth, not the
phone.

**If the join fails** (wrong password, or a transient real-hardware
timing issue — see `CLAUDE.md`'s "Known gaps"), the setup page shows a
clear error and the AP stays up. No reset needed to retry.

## 4. A full manual test cycle

1. Factory reset (6+s). Confirm the marker and both connection
   profiles are gone, and no AP reopens.
2. Hold 3-6s. Confirm the pairing banner, and `teton-provisioning-ap`
   in `nmcli connection show --active`.
3. Pair and join the target network (section 3). Confirm the
   provisioned marker exists
   (`/var/lib/teton-provisioning/provisioned`) and the AP connection
   is gone.
4. Hold 3-6s again. Confirm "already provisioned, ignoring" and no AP.
5. Hold 6+s. Confirm it's back to unprovisioned (same checks as 1).
6. Hold 3-6s, then wait past `TETON_AP_WINDOW_S` (default 300s)
   without pairing. Confirm the timeout line and that
   `teton-provisioning-ap` disappears from `nmcli connection show
   --active`.

## 5. Factory reset

A provisioned device won't offer setup mode again on its own —
intentional (`CLAUDE.md`, `docs/ARCHITECTURE.md`): an already-connected
device has no reason to keep an open, unauthenticated AP running.
Hold the button 6+ seconds to reset:

```
Button held 6+s: factory-reset action triggered
...
removed saved connection profiles, device is back in setup mode
Factory reset done.
```

Clears the provisioned marker and both saved NetworkManager connection
profiles. Does **not** reopen the AP — the next 3-6s press (or a
reboot) does that. Every reset is also logged to the system journal,
independent of `button_listener.py`'s own output:

```bash
journalctl -t teton-factory-reset --no-pager
```

## 6. The button device, and when to touch it by hand

`_find_button_device()` auto-detects which input device reports F12.
On one test laptop, two devices claimed `KEY_F12`: the real keyboard
and an ELAN touchpad/trackpoint controller that declares it but never
sends it. `_pick_preferred_device()` now prefers the real keyboard by
name, so this is normally automatic.

If auto-detection picks the wrong device, override it:

```bash
sudo tee -a /etc/teton-provisioning.env <<'EOF'
TETON_BUTTON_DEVICE=/dev/input/eventN
EOF
sudo systemctl restart teton-provisioning.service
```

Find the right `eventN` with `sudo evtest` (press F12, confirm
`KEY_F12` events) or `cat /proc/bus/input/devices`.

This file is a dpkg conffile: `apt purge` wipes the override. Check
whether auto-detection still needs it before re-adding it.

## 7. Known caveats

- No GPIO button tested yet, only the keyboard F12 key. See
  `docs/ARCHITECTURE.md` section 5 for what's simulated vs. confirmed
  live.
- The test laptop runs a non-persistent live session: a reboot wipes
  the git clone and installed package. Re-clone and rebuild after any
  reboot.
- Factory reset needs nothing beyond physical access (hold 6+s). See
  `docs/ARCHITECTURE.md` section 3 for why that's intentional, and
  `docs/DESIGN_DISCUSSION.md` for the future-work alternative for an
  already-online device.
