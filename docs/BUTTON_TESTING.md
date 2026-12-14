# Testing the F12 button flow

This is now the flow `master` ships, replacing the earlier PIN-based
flow. `README.md` covers the same ground at a higher level; this file
adds what's specific to the button: build/install, the duration table,
and troubleshooting.

## 1. Build and install

On the device (or wherever you build the `.deb`):

```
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
  "freshly provisioned" test start, factory-reset (section 3) instead.

The systemd unit runs `device/button_listener.py`, not `device/app.py`,
as the one always-on process; it calls into the same provisioning
logic once the button is held. See `docs/DESIGN_DISCUSSION.md` items 2
and 3 for why it's one service instead of two.

Confirm it's up, and leave this running in its own terminal for every
test below:

```
systemctl status teton-provisioning.service
journalctl -u teton-provisioning.service -f
```

## 2. What the button does

The button is F12. Plain F12 often sends a media key instead of
`KEY_F12` unless Fn-lock is on (`KEY_PAGEDOWN` on one test laptop) — if
holding it produces nothing in the journal, check Fn-lock first.

Duration determines the action (key-down to key-up):

| Hold duration | Action |
|---|---|
| under 3s | ignored |
| 3s to 6s | open (or extend) the setup AP, unless already provisioned |
| 6s or more | factory reset |

Expected journal line for each case (assumes the button device was
found correctly, section 4):

**3-6s, not provisioned, no attempt running:**
```
Setup AP was not up, starting a new provisioning attempt
```
followed by the pairing banner (SSID, AP password, fingerprint). No
PIN: the button hold already proves physical presence
(`docs/DESIGN_DISCUSSION.md` item 3).

**3-6s, an attempt is already running:**
```
Setup AP already up, extended its open window instead of starting a new one
```

**3-6s, already provisioned:**
```
Device is already provisioned, ignoring open-AP press. Factory reset (6+s) first to reconfigure.
```
No AP opens — the re-provisioning gate. Before this fix, the same
press reopened the AP with no reset needed.

**6+s, any state:**
```
Button held 6+s: factory-reset action triggered
...
removed saved connection profiles, device is back in setup mode
Factory reset done.
```
Clears the provisioned marker and both saved NetworkManager connection
profiles. Does **not** reopen the AP — the next 3-6s press (or a
reboot) does that.

**AP window timeout (default 300s, `TETON_AP_WINDOW_S`), nobody joins:**
```
No successful join within 300s, closing the setup AP
Provisioning attempt stopped
```
This also tears down the actual AP connection
(`teton-provisioning-ap`), not just the HTTP/HTTPS servers. Confirm:

```
nmcli connection show --active
```

`teton-provisioning-ap` should be gone once the timeout line appears.

## 3. A full manual test cycle

1. Factory reset (6+s). Confirm the marker and both connection
   profiles are gone, and no AP reopens.
2. Hold 3-6s. Confirm the pairing banner, and `teton-provisioning-ap`
   in `nmcli connection show --active`.
3. Pair and join the target network. Confirm the provisioned marker
   exists (`/var/lib/teton-provisioning/provisioned`) and the AP
   connection is gone.
4. Hold 3-6s again. Confirm "already provisioned, ignoring" and no AP.
5. Hold 6+s. Confirm it's back to unprovisioned (same checks as 1).
6. Hold 3-6s, then wait past `TETON_AP_WINDOW_S` (300s) without
   pairing. Confirm the timeout line and that
   `teton-provisioning-ap` disappears from `nmcli connection show
   --active`.

## 4. The button device, and when to touch it by hand

`_find_button_device()` auto-detects which input device reports F12.
On one test laptop, two devices claimed `KEY_F12`: the real keyboard
and an ELAN touchpad/trackpoint controller that declares it but never
sends it. `_pick_preferred_device()` now prefers the real keyboard by
name, so this is normally automatic.

If auto-detection picks the wrong device, override it:

```
sudo tee -a /etc/teton-provisioning.env <<'EOF'
TETON_BUTTON_DEVICE=/dev/input/eventN
EOF
sudo systemctl restart teton-provisioning.service
```

Find the right `eventN` with `sudo evtest` (press F12, confirm
`KEY_F12` events) or `cat /proc/bus/input/devices`.

This file is a dpkg conffile: `apt purge` wipes the override. Check
whether auto-detection still needs it before re-adding it.

## 5. Known caveats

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
