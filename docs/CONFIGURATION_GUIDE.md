# Teton Device: step-by-step configuration guide

**Update, 2026-12-14: this guide predates a design change.** The
one-time setup PIN shown below has been removed. A technician now
holds the setup button (or `F12` on a keyboard, for now) 3-6 seconds
to open the setup AP, and 6+ seconds to factory-reset — no PIN step.
See `README.md`'s "How it works" and `docs/BUTTON_TESTING.md` for the
current flow. The screenshots below can't be retaken without the
physical hardware, so this guide (PIN field included) is kept as a
record of the earlier flow, not the current one — including as served
live at `GET /help`.

This walkthrough was captured on real hardware (ASUS VivoBook, Ubuntu
26.04 LTS, Wi-Fi interface `wlo1`), not the simulated demo. From Step 2
on, screenshots are of the device's own screen, not SSH: joining
reconfigures `wlo1` twice and can silently drop an SSH session on the
same interface.

## Chapter 1: First-time setup and provisioning

### Step 0: Install dependencies

```bash
./scripts/setup.sh
```

![Setup complete](images/01-setup-complete.jpg)

Installs `python3`, `pip`, `nodejs`, `npm`, `network-manager`, and
`requirements.txt`. Ubuntu/Debian only (`apt`-based).

### Step 1: Start the device

```bash
cd device
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=wlo1 python3 app.py
```

Replace `wlo1` with your Wi-Fi interface (`nmcli device status`, look
for `TYPE wifi`). Must run as root: `nmcli` and binding port 80 both
need it.

The device starts a temporary AP and shows a QR code, a setup PIN,
and a verification key:

![Device started, QR code shown](images/02-startup-qr.jpg)

- Scanning the QR code (or joining the printed network by hand)
  triggers the phone's "Sign in to network" prompt.
- The verification key confirms the phone reached this device, not an
  impostor AP with the same name.
- The PIN is never sent unencrypted; it authorizes the person
  physically at the device.

### Step 2: Phone joins, confirms, and submits facility Wi-Fi

Values below (network name, password, key, PIN) are from one real run
and are generated fresh each time. Yours will differ — only that they
match your own device's screen matters.

![Setup instructions and values on the device's own screen](images/03-setup-info.jpg)

Scanning the QR code (or joining by hand) triggers the phone's join
prompt:

![Phone prompted to join the device's setup network](images/04-phone-join-prompt.png)

This opens the device's setup page on most phones. Before entering
anything, it shows the same verification key from Step 1 — the actual
security boundary of the flow. Confirm the two match before typing a
real password:

![Setup page asking to confirm the key matches](images/05-fingerprint-confirm.png)

The device's certificate is self-signed, so the browser warns once:

![Expected certificate warning on first connect](images/06-cert-warning.png)

Expected and documented — the fingerprint check above is the real
trust anchor, TLS is defense in depth on top of it. Accept it to
continue.

The setup page then asks for:

1. The facility's Wi-Fi network name and password.
2. The one-time PIN shown only on the device's screen (never share it
   remotely — only the person physically at the device needs it).
3. A checkbox confirming the verification key matched, enabling
   submit.

**If the join fails** (wrong password, wrong PIN, or a transient
real-hardware timing issue — see `CLAUDE.md`), the technician lands
back on this same page with a clear error and the setup network still
up. No factory reset or restart needed to retry:

![Device reporting a failed join and restarting the setup network so the technician can retry](images/12-retry-after-secret-race-1.jpg)
![The very next submission succeeding over the same setup session](images/13-retry-after-secret-race-2.jpg)

On success, the device's own log shows the full sequence: AP coming
down, target network join, provisioned marker written.

![Device's own log showing a clean, successful join](images/07-success-log.jpg)

The device is now on the facility network:

![Device connected to the facility Wi-Fi](images/08-wifi-connected.jpg)

A phone on the device's temporary network normally loses that
connection once the device switches away — expected, not a bug. The
setup page treats a connection that never returns as a likely success,
with an honest, ambiguous message rather than a false confirmation.
The device's own screen or log is the reliable source of truth.

## Chapter 2: Factory reset and re-provisioning

A provisioned device won't offer setup mode again on its own —
intentional (`CLAUDE.md`, `docs/ARCHITECTURE.md`): an already-connected
device has no reason to keep an open, unauthenticated AP running. To
re-provision (e.g. move it to a different network), reset first:

```bash
sudo ./scripts/factory_reset.sh
```

![Factory reset running, and the device's Wi-Fi indicator reverting off the facility network](images/09-factory-reset.jpg)

Clears the provisioned marker and the facility-network connection
profile, plus any leftover setup-AP connection. If installed as the
`teton-provisioning.service` systemd unit, the script also restarts
it, so setup mode starts immediately. Running `device/app.py` directly
(as in this guide), there's no service to restart — start it again by
hand (next step).

Every reset is also logged to the system journal, independent of
`device/app.py`'s own output:

```bash
journalctl -t teton-factory-reset --no-pager
```

![Full reset history for this device, including today's resets](images/10-reset-journal.jpg)

A reset can't reach into an already-running `app.py` process when run
directly (no wiring between them outside systemd), so nothing printing
in `app.py`'s window during a reset is expected — the journal entry is
the actual confirmation.

If `device/app.py` is still running from before the reset, restart it:

```bash
# Ctrl+C in the device/app.py window, then:
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=wlo1 python3 app.py
```

The device comes back up in setup mode with a brand new network name,
password, key, and PIN:

![Fresh QR code, key, and PIN after the reset](images/11-restart-after-reset.jpg)
