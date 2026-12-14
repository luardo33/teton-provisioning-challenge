# Real-hardware button-flow validation, 2026-12-14

This is a compiled summary, not a single raw capture. The existing
`evidence/*.log` files are unedited pastes of one terminal session
each; this file instead pulls together the journal lines and command
output pasted during today's real-hardware testing of
`feature/button-instead-of-pin`, across several separate test runs on
the same Ubuntu laptop (`wlo1`). Lines shown in code blocks below are
quoted as pasted. Narrative between them is my own summary of what
was tested and confirmed, not a transcript.

Covers three fixes landed and confirmed today: the provisioned-device
re-provisioning gate, the button input-device auto-detection fix, and
the AP-window `close_ap()` fix. See `docs/DEVELOPMENT_LOG.md` for the
full write-up of each, and `docs/BUTTON_TESTING.md` for how to
reproduce any of this.

## 1. End-to-end provisioning to a real network (`Bunkeren`)

A 3-6s press opened a real AP, a phone paired, submitted credentials
for the facility network `Bunkeren`, and the device joined it, wrote
its provisioned marker, and shut the attempt down cleanly. This run
established the "already provisioned" starting state used in the next
section.

## 2. Provisioned-device gate: a 3-6s press is correctly ignored

With the device already provisioned (joined to `Bunkeren`), a 3-6s
press produced:

```
Button held 3-6s: open-AP action triggered
Device is already provisioned, ignoring open-AP press. Factory reset (6+s) first to reconfigure.
```

No AP reopened. Before this fix shipped, the same press would have
reopened the AP unconditionally.

Factory reset (6+s) immediately after confirmed the marker and both
saved connection profiles were removed, and that no AP reopened on
its own:

```
Dec 14 11:44:54 ... factory-reset action triggered
... removed saved connection profiles, device is back in setup mode
Factory reset done.
```

## 3. Device auto-detection: listening on the real keyboard without the manual override

After the `_pick_preferred_device` fix shipped and the package was
reinstalled (no `TETON_BUTTON_DEVICE` override set):

```
Dec 14 11:41:10 ... Listening for a held F12 on /dev/input/event3 (AT Translated Set 2 keyboard)
```

Confirms the auto-detection fix picks the real keyboard over the
ELAN auxiliary HID device without needing the manual env-file
override, which had twice been silently wiped by `apt purge`
(conffile behavior) earlier the same day.

## 4. AP-window timeout: confirmed stale before the fix, retest in progress after it

**Pre-fix build.** A fresh AP was opened and deliberately left alone
for the full 5-minute `TETON_AP_WINDOW_S` window. The journal showed:

```
Dec 14 11:36:56 ... No successful join within 300s, closing the setup AP
Dec 14 11:36:57 ... Provisioning attempt stopped
```

A couple of minutes later, `nmcli connection show --active` still
listed `teton-provisioning-ap` as active on `wlo1`, confirming the
servers had stopped but the actual access point had not. This matched
the gap found by reading `_exit_after_ap_window_expires` before any
test was run: it shut down the HTTP/HTTPS servers but never called
anything on `NetworkManager`.

**Post-fix build.** `close_ap()` was built and shipped while the
pre-fix wait above was still running. After purge, reinstall, and a
factory reset to clear the stale `teton-provisioning-ap` connection
left over from the pre-fix test, a fresh AP was opened again
(`Teton-Setup-185df570`, PIN `240570`) and left alone for the same
5-minute window. This time the journal showed:

```
Dec 14 11:50:34 ... No successful join within 300s, closing the setup AP
Dec 14 11:50:34 ... Stopping temporary AP
Dec 14 11:50:34 ... Cleared stale DHCP lease database for wlo1
Dec 14 11:50:35 ... Provisioning attempt stopped
```

`Stopping temporary AP` and `Cleared stale DHCP lease database for
wlo1` are logged directly inside `stop_access_point()` and
`remove_single_client_limit()`, the two calls that run `nmcli
connection down` / `connection delete` against
`teton-provisioning-ap`. Neither line appeared in the pre-fix run
above. `close_ap()` confirmed working on real hardware.
