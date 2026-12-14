# Testing the F12 button flow (feature/button-instead-of-pin)

This branch is not part of the submission on `master`. `master` ships
the PIN-based flow described in `README.md`. This file only covers
building, installing, and exercising the button-driven alternative on
real hardware, for whoever is validating that branch.

If you are reviewing the submission itself, read `README.md` instead.
This file assumes you already know the project from there and only
adds what is specific to the button.

## 1. Build and install

On the device (or wherever you build the `.deb`):

```
git pull
./scripts/build_deb.sh
```

This produces `teton-provisioning_1.0.0_all.deb` in the repo root.
Install it with:

```
sudo apt purge -y teton-provisioning
sudo apt install -y ./teton-provisioning_1.0.0_all.deb
```

Purging first matters for two reasons, both of which have bitten us on
real hardware:

- `/etc/teton-provisioning.env` is a dpkg conffile. Purge removes it
  completely; a plain reinstall does not. If you hand-edited that file
  (for example to set `TETON_BUTTON_DEVICE`, see section 4), purge
  discards the edit and the next install restores the template
  unmodified.
- `/var/lib/teton-provisioning/provisioned` (the provisioned marker)
  is left in place by a purge+reinstall unless something clears it.
  If you want a clean "freshly provisioned" starting point for a test,
  factory-reset the device (section 3) rather than relying on the
  package operations to do it for you.

The systemd unit (`teton-provisioning.service`) starts
`device/button_listener.py`, not `device/app.py`, as the one
always-running process. It calls into the same provisioning logic
in-process once the button is actually held; see
`docs/ARCHITECTURE.md` sections 6-8 for why it was folded into a
single service instead of two.

Confirm the service is up:

```
systemctl status teton-provisioning.service
journalctl -u teton-provisioning.service -f
```

Leave the second command running in its own terminal for every test
below. Everything that matters is logged through it.

## 2. What the button does

The button is F12. On most laptops this sends `KEY_F12` only when
Fn-lock is engaged; otherwise plain F12 sends a media key
(`KEY_PAGEDOWN` on at least one real test laptop used on this branch).
If holding F12 produces nothing at all in the journal, check your
Fn-lock state first before assuming the software is broken.

Duration determines the action, measured from key-down to key-up:

| Hold duration | Action |
|---|---|
| under 3s | ignored |
| 3s to 6s | open (or extend) the setup AP, unless the device is already provisioned |
| 6s or more | factory reset |

Expected journal line for each case, assuming the button device was
found correctly (section 4):

**3-6s, device not provisioned, no attempt running:**
```
Setup AP was not up, starting a new provisioning attempt
```
followed by the normal pairing banner (SSID, AP password, fingerprint).
No PIN: this branch's `/api/provision` no longer requires one, since
the button's own 3-6s hold already proves the same physical-presence
fact a PIN would (see `docs/ARCHITECTURE.md` section 8).

**3-6s, an attempt is already running:**
```
Setup AP already up, extended its open window instead of starting a new one
```

**3-6s, device already provisioned:**
```
Device is already provisioned, ignoring open-AP press. Factory reset (6+s) first to reconfigure.
```
No AP is opened. This is the fix for the re-provisioning gate: before
it existed, a 3-6s press on an already-provisioned device would
happily reopen the AP with no need to factory-reset first.

**6+s, any state:**
```
Button held 6+s: factory-reset action triggered
...
removed saved connection profiles, device is back in setup mode
Factory reset done.
```
This clears the provisioned marker and deletes both saved NetworkManager
connection profiles (the setup AP's and the target network's). It does
**not** reopen the AP by itself. The device is simply back to its
unprovisioned state; the next 3-6s press (or a reboot, depending on
your startup path) is what opens a fresh AP.

**AP window timeout (default 300s, `TETON_AP_WINDOW_S`), nobody ever
submits credentials:**
```
No successful join within 300s, closing the setup AP
Provisioning attempt stopped
```
As of the `close_ap()` fix, this also tears down the actual
NetworkManager AP connection (`teton-provisioning-ap`), not just the
HTTP/HTTPS servers behind it. Confirm with:

```
nmcli connection show --active
```

`teton-provisioning-ap` should be gone from that list once the timeout
line appears in the journal. Before the fix, it stayed active and
joinable indefinitely with nothing listening behind it.

## 3. A full manual test cycle

A sequence that exercises all of the above on one device:

1. Factory reset (hold 6+s) to get a known clean state. Confirm the
   journal shows the marker and both connection profiles removed, and
   no AP reopened.
2. Hold 3-6s. Confirm the pairing banner appears and `nmcli connection
   show --active` lists `teton-provisioning-ap`.
3. Pair from the configurator and let it join the target network.
   Confirm the provisioned marker appears
   (`/var/lib/teton-provisioning/provisioned`) and the AP connection
   is gone.
4. Hold 3-6s again. Confirm the "already provisioned, ignoring"
   line and that no AP reopens.
5. Hold 6+s. Confirm the device is back to unprovisioned (same checks
   as step 1).
6. Hold 3-6s and then just wait, without pairing, past
   `TETON_AP_WINDOW_S` (300s by default). Confirm the timeout line
   appears and `teton-provisioning-ap` disappears from `nmcli
   connection show --active` afterward.

## 4. The button device, and when you still need to touch it by hand

`_find_button_device()` auto-detects the input device to read F12 from.
On at least one real test laptop, more than one `/dev/input/eventN`
device reports `KEY_F12` in its capabilities: a genuine built-in
keyboard (name `AT Translated Set 2 keyboard`) and an auxiliary HID
device (an ELAN touchpad/trackpoint controller) that falsely declares
the same key in its capability list but never actually sends it.
`_pick_preferred_device()` now prefers the real keyboard by name when
more than one candidate matches, so this is normally handled for you.

If your hardware's real keyboard reports a different `evdev` name, or
auto-detection still picks the wrong device, override it explicitly:

```
sudo tee -a /etc/teton-provisioning.env <<'EOF'
TETON_BUTTON_DEVICE=/dev/input/eventN
EOF
sudo systemctl restart teton-provisioning.service
```

Find the right `eventN` with `sudo evtest` (pick the device, press
F12, confirm `KEY_F12` events appear) or `cat /proc/bus/input/devices`.

Remember that this file is a dpkg conffile: `apt purge` removes it,
and a subsequent install restores the template without the override.
If you purge between tests, re-check whether you still need the
override at all before re-adding it; auto-detection may now be enough.

## 5. Known caveats

- No GPIO button has been tested on this branch yet; only the keyboard
  F12 key has been exercised on real hardware. See
  `docs/ARCHITECTURE.md` section 5 for what else is simulated vs. what
  has been confirmed live.
- The live Ubuntu test laptop used for this branch's validation runs
  as a non-persistent live session: a reboot wipes the git clone and
  any installed package. Re-clone and rebuild after any reboot.
- Factory reset does not require anything beyond physical access to
  the device (holding the button for 6+s). See
  `docs/ARCHITECTURE.md` section 3 for why this is intentional rather
  than an oversight, and what the documented future-work alternative
  is for a device that is already online.
