# Teton Device: step-by-step configuration guide

**Update, 2026-12-14: this guide and all 13 screenshots below predate
a design change.** The one-time setup PIN shown throughout this guide
has been removed. A technician now holds a physical setup button (or
`F12` on a keyboard, for now) for 3-6 seconds to open the setup AP
instead, and the same hold for 6+ seconds does a factory reset; there
is no PIN step on the setup page anymore. See `README.md`'s "How it
works, in short" section and `docs/BUTTON_TESTING.md` for the current
flow, and `docs/ARCHITECTURE.md` section 6 for why the PIN was dropped.
The screenshots below (the setup page's PIN field included) cannot be
retaken without a phone and the physical hardware, so they, and the
step-by-step text under them, are left as they were and should be read
as a record of the earlier PIN-based flow, not the current one. This
also applies to this guide as served live by the device at `GET
/help`.

This is a technician-facing walkthrough of the provisioning flow,
captured on real hardware (an ASUS VivoBook running Ubuntu 26.04 LTS,
Wi-Fi interface `wlo1`) rather than the simulated demo. From Step 2
onward, screenshots are of the device's own local screen, not an SSH
session: the join itself reconfigures `wlo1` twice (down to host the
setup AP, then down again to join the facility network), which can
silently drop an SSH session riding on that same interface partway
through a run. Watching the device's own screen avoids that entirely,
see `CLAUDE.md` for the real session where this was found.

## Chapter 1: First-time setup and provisioning

### Step 0: Install dependencies

```bash
./scripts/setup.sh
```

![Setup complete](images/01-setup-complete.jpg)

This installs `python3`, `python3-pip`, `nodejs`, `npm`,
`network-manager`, and everything in `requirements.txt`. See
`README.md` if you are on a non-Ubuntu/Debian machine, this script
only supports `apt`-based systems.

### Step 1: Start the device

```bash
cd device
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=wlo1 python3 app.py
```

Replace `wlo1` with your own Wi-Fi interface name (`nmcli device
status`, look for `TYPE wifi`). This must run as root: `nmcli` needs
it for the access point, and so does binding port 80 for the
captive-portal listener.

The device brings up a temporary access point and prints a QR code,
a setup PIN, and a short verification key:

![Device started, QR code shown](images/02-startup-qr.jpg)

- Scanning the QR code (or joining the printed network by hand) should
  trigger the phone's own "Sign in to network" prompt.
- The verification key is read back to confirm the phone actually
  reached this device, not an impostor access point with the same
  name.
- The PIN is never sent over the air unencrypted, it authorizes the
  one person physically standing at the device.

### Step 2: Phone joins, confirms, and submits facility Wi-Fi

The values below (network name, password, key, PIN) are from one
real run and are one-time, generated fresh by the device every time
it starts in setup mode. Yours will be different; what matters is
that they match what your own device's screen shows you, not these
specific values.

![Setup instructions and values on the device's own screen](images/03-setup-info.jpg)

Scanning the QR code (or joining the printed network by hand)
triggers the phone's own join prompt:

![Phone prompted to join the device's setup network](images/04-phone-join-prompt.png)

Joining opens the device's own setup page automatically on most
phones. Before entering anything, it shows the same short
verification key the device's own screen showed in Step 1, this is
the actual security boundary of the whole flow: confirm the two
match before typing a real password anywhere.

![Setup page asking to confirm the key matches](images/05-fingerprint-confirm.png)

The device's certificate is self-signed (there is no CA to vouch for
a device nobody has met yet), so the phone's browser warns about it
once:

![Expected certificate warning on first connect](images/06-cert-warning.png)

This warning is expected and documented, the fingerprint check above
is the real trust anchor, TLS is defense in depth on top of it, not
instead of it. Accept it to continue.

From there, the setup page asks for:

1. The facility's Wi-Fi network name and password.
2. The one-time PIN shown only on the device's own screen (never
   share this over a call or message, only the person physically at
   the device needs it).
3. A checkbox confirming the verification key matched, which enables
   the submit button.

**If the join fails:** a wrong password, a wrong PIN, or a transient
real-hardware timing issue (see `CLAUDE.md` for one specific example,
an nmcli race around reloading the Wi-Fi secret) all land the
technician back on this same page with a clear error and the setup
network back up, ready to submit again. No factory reset or restart
is needed to retry:

![Device reporting a failed join and restarting the setup network so the technician can retry](images/12-retry-after-secret-race-1.jpg)
![The very next submission succeeding over the same setup session](images/13-retry-after-secret-race-2.jpg)

On success, the device's own log shows the full sequence: the setup
AP coming down, the target network join, and the provisioned marker
being written.

![Device's own log showing a clean, successful join](images/07-success-log.jpg)

The device is now on the facility network, confirmed here against
its own Wi-Fi indicator:

![Device connected to the facility Wi-Fi](images/08-wifi-connected.jpg)

A phone on the device's temporary setup network normally loses that
connection the moment the device switches away from it, this is
expected, not a bug: the setup page is written to treat a connection
that never comes back as a likely success, with an honest, ambiguous
message rather than a false confirmation it cannot actually make. The
device's own screen (or log, as above) is the reliable source of
truth for whether the join actually succeeded.

## Chapter 2: Factory reset and re-provisioning

A provisioned device will not offer setup mode again on its own,
this is intentional (see `CLAUDE.md` and `docs/ARCHITECTURE.md`), a
device already on the facility network has no reason to keep an open,
unauthenticated access point running. To re-provision it, for
example to move it to a different network, reset it first:

```bash
sudo ./scripts/factory_reset.sh
```

![Factory reset running, and the device's Wi-Fi indicator reverting off the facility network](images/09-factory-reset.jpg)

This clears the provisioned marker and deletes the saved facility-network
connection profile, plus the temporary setup-AP connection if one was
left over from a run that was stopped before anyone submitted
credentials. If the device is installed as the
`teton-provisioning.service` systemd unit, the script also restarts
that service so setup mode begins immediately rather than waiting for
the next boot; running `device/app.py` directly, as in this guide,
there is no running service to restart, you start it again by hand
(next step).

Every reset is also logged to the system journal, independent of
whatever `device/app.py` itself is doing at the time:

```bash
journalctl -t teton-factory-reset --no-pager
```

![Full reset history for this device, including today's resets](images/10-reset-journal.jpg)

This is a separate record from `app.py`'s own terminal output. A
reset does not, and cannot, reach into an already-running `app.py`
process (there is nothing wired between them when running the script
directly rather than through systemd), so seeing nothing printed in
`app.py`'s own window during a reset is expected, not a bug: the
journal entry above is the actual confirmation the reset happened.

If `device/app.py` is still running from before the reset, stop it
and start it again to pick up the reset:

```bash
# Ctrl+C in the device/app.py window, then:
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=wlo1 python3 app.py
```

The device comes back up in setup mode with a brand new one-time
network name, password, key, and PIN, ready for the next technician:

![Fresh QR code, key, and PIN after the reset](images/11-restart-after-reset.jpg)
