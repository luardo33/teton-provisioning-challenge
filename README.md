# Teton Device Wi-Fi Provisioning

A provisioning flow between a **configurator** (phone or laptop) and a
**Teton Device** (the machine being set up): no internet required, no
plaintext credentials over the air, no developer skills needed to
operate it.

See `docs/ARCHITECTURE.md` for the design rationale, threat model, and
scaling notes. This file covers setup and how to run it.

## How it works

```mermaid
sequenceDiagram
    participant T as Technician
    participant C as Configurator (phone)
    participant D as Teton Device

    T->>D: Hold the setup button 3-6s
    D->>D: Start temporary Wi-Fi AP, show QR code + fingerprint
    T->>C: Scan QR code
    C->>D: Join temporary AP, open pairing page
    T->>C: Confirm fingerprint, enter facility Wi-Fi name and password
    C->>D: Send credentials (encrypted in the browser)
    D->>D: Join the real facility network
```

1. Holding the setup button 3-6s proves physical presence and starts a
   temporary AP (`Teton-Setup-<id>`).
2. The technician scans the QR code (or joins the printed network
   name/password by hand) and confirms the fingerprint shown matches
   the device's screen.
3. The technician enters the facility Wi-Fi name and password,
   encrypted in the browser (X25519 + AES-256-GCM) before sending. No
   PIN: the button hold already proved presence.
4. The device decrypts it, tears down the temporary AP, and joins the
   real network.

Channel choice, the two encryption layers, and what the fingerprint
check actually defeats: `docs/ARCHITECTURE.md` section 3.

## Repository layout

```
device/              Runs on the Teton Device: Flask/HTTPS server,
                      captive-portal listener, crypto, QR code, nmcli
                      wrapper.
device/button_listener.py
                      Always-on watcher systemd runs: 3-6s opens the
                      AP, 6+s factory-resets. See docs/BUTTON_TESTING.md.
configurator_web/    Browser-based configurator, served by the device
                      itself, no install needed on the phone.
configurator_cli/    CLI configurator, for a second laptop instead of a
                      phone; also the test harness.
scripts/demo.sh       Runs the whole flow in simulate mode, no Wi-Fi
                      hardware needed, saves a transcript to evidence/.
scripts/node_configurator_sim.js
                      Drives the real browser app.js from Node, to
                      prove it interoperates with the Python device code.
tests/                pytest suite: crypto roundtrip, tamper detection,
                      full session state machine.
docs/ARCHITECTURE.md  Design rationale, threat model, scaling notes.
docs/DESIGN_DISCUSSION.md
                      Further design discussion not asked for by the
                      brief: screenless-device identity keys, production
                      hardening, Wi-Fi password rotation, LED indication.
docs/BUTTON_TESTING.md
                      How to build, install, and exercise the button
                      flow yourself.
docs/CONFIGURATION_GUIDE.md
                      Step-by-step technician guide with screenshots.
                      Also served live at GET /help, and as
                      docs/CONFIGURATION_GUIDE.pdf.
evidence/             Saved transcripts from demo.sh runs, plus the
                      real-hardware logs in "Evidence of a successful
                      run" below.
```

## Quick start: simulated demo (no Wi-Fi hardware needed)

Runs the full protocol for real — TLS, X25519/AES-GCM, a real HTTP
server and a real browser-side crypto implementation driven from
Node — on any Ubuntu machine. Only the two `nmcli` calls that need an
actual Wi-Fi radio are swapped for log lines.

```bash
./scripts/setup.sh   # installs python3, pip, nodejs, npm, network-manager, requirements.txt
./scripts/demo.sh
```

Prints the transcript and saves it to `evidence/demo-run-<timestamp>.log`.
Runs the configurator twice (Node simulation of the browser app, then
the Python CLI), then the test suite.

## Running the real thing, on real Ubuntu hardware

### Hardware requirements

- **A screen or console** to show the QR code and fingerprint (the
  real test hardware, a laptop, satisfies this with its own display).
  A screenless, label-only device needs a different design: see
  `docs/DESIGN_DISCUSSION.md` item 1 (fixed identity key) and item 6
  (status LED).
- Ubuntu 22.04+ with `NetworkManager` (default on a standard install).
- A Wi-Fi adapter with **AP (master) mode** support:

  ```bash
  iw list | grep -A 10 "Supported interface modes"   # look for AP
  ```

  No AP mode? The simulated demo above still proves the protocol end
  to end; only the real-AP step needs this.
- If the device is a VM (e.g. VirtualBox), the Wi-Fi adapter must be
  passed through directly (USB passthrough) — a VM's default virtual
  adapter can't host its own AP or independently join a network.
- Root privileges (`nmcli`, and binding port 80 for the captive portal).
- No firewall blocking ports 80/8443. Ubuntu Desktop ships `ufw`
  disabled by default; a managed/corporate laptop might not:

  ```bash
  sudo ufw status
  sudo ufw allow 80/tcp
  sudo ufw allow 8443/tcp
  ```

### Setup

```bash
./scripts/setup.sh
```

Also installs `network-manager`. `app.py` generates its own
`device.crt`/`device.key` on every run, matched to the AP's real IP
(commonly `10.42.0.1`).

### Find your Wi-Fi interface name

```bash
nmcli device status   # TYPE "wifi" row, note the DEVICE column, e.g. wlan0
```

### Run the device (manual, demo/dev only)

```bash
cd device
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=<your-wifi-interface> python3 app.py
```

Starts the setup AP immediately, no button hold required — fine for
local testing, but skips the physical-presence check. **Use the
systemd/`.deb` path below for a real device.**

### Installing as a systemd service (the real-hardware path)

```bash
./scripts/build_deb.sh
sudo apt install ./teton-provisioning_1.0.0_all.deb
```

This installs `device/button_listener.py` as an always-on watcher
(`systemd/teton-provisioning.service`): starts the AP only on a 3-6s
button hold, restarts on crash. If the device has exactly one Wi-Fi
radio, `postinst` auto-detects it and writes `TETON_WIFI_INTERFACE` to
`/etc/teton-provisioning.env`; otherwise edit that file by hand.
`postinst` also enables and starts the service, so the `apt install`
above is the last command needed:

```bash
sudo journalctl -u teton-provisioning.service -f
```

Hold the button 3-6s to see the QR code and fingerprint. Holding it on
an already-provisioned device is a silent no-op (`journalctl` shows
"Device is already provisioned, ignoring open-AP press"); a 6+ second
hold always factory-resets.

To uninstall:

```bash
sudo apt remove teton-provisioning    # keeps /etc/teton-provisioning.env
sudo apt purge teton-provisioning     # removes it too
```

This doesn't touch NetworkManager's own connection profiles — run
`sudo ./scripts/factory_reset.sh` as well if you want those gone.

To install without building a package: copy
`systemd/teton-provisioning.service` and
`systemd/teton-provisioning.env.example` to `/etc/systemd/system/` and
`/etc/teton-provisioning.env`, edit the paths/interface, then
`sudo systemctl daemon-reload && sudo systemctl enable --now teton-provisioning.service`.
`scripts/build_deb.sh`'s `postinst` does exactly this.

### Provision it

**With a phone:** scan the QR code. It should join the network and,
best effort, pop up a "Sign in to network" page on its own (confirmed
on iPhone; on a Samsung Galaxy S8 it didn't fire, but the manual
fallback did — see `docs/ARCHITECTURE.md`'s captive-portal section). If
it doesn't pop up, join the printed network name/password and open the
printed URL by hand instead. Either way, confirm the fingerprint shown
matches the device's screen before going further (`docs/ARCHITECTURE.md`
section 3), then enter your real Wi-Fi name and password. No PIN
needed — the button hold already proved physical presence.

Set `TETON_CAPTIVE_PORT=0` to disable the pop-up entirely, or
`TETON_CAPTIVE_PORT=<other port>` to test the landing page locally on a
non-standard port.

**With the CLI configurator instead of a phone:**

```bash
cd configurator_cli
python3 configurator_cli.py \
  --url https://192.168.4.1:8443 \
  --ssid "YourRealWifiName" \
  --insecure
# prompts for the Wi-Fi password and fingerprint confirmation.
# --yes skips the fingerprint prompt for scripted/CI runs.
```

`--insecure` skips verifying the device's self-signed TLS cert — the
actual trust check here is the fingerprint, not the cert chain
(`docs/ARCHITECTURE.md`).

### Verify

```bash
nmcli connection show --active
ip addr show <your-wifi-interface>
```

Should show an IP from the real network; the temporary
`teton-provisioning-ap` connection should be gone.

## Returning the machine to how it was

Only applies to the real-hardware path above; `demo.sh` never touches
real networking.

```bash
sudo ./scripts/factory_reset.sh
```

Removes the provisioned marker, the facility-network connection
profile, and the setup-AP connection profile (covers a run killed
before anyone submitted credentials). Safe to run even if some of
those were never created.

If you also installed the service (`.deb` or by hand), run its own
removal steps too (`apt remove`/`purge`, or `systemctl disable` and
delete the unit files) — that alone doesn't touch NetworkManager
state. Order between the two doesn't matter.

`setup.sh`'s packages (`nodejs`, `npm`, the pip requirements) are
standard and harmless to leave, but to remove them too:

```bash
sudo pip uninstall --break-system-packages -y -r requirements.txt
sudo apt remove -y nodejs npm
```

## Evidence of a successful run

Clearest full run: the `.deb`/`systemd` install
(`evidence/real-hardware-deb-systemd-join-20261214-0817.log`),
`postinst` auto-detecting the Wi-Fi interface with no `systemctl
enable --now` typed by hand. In order:

```
Starting temporary AP ssid=Teton-Setup-589b6769 on interface=wlo1
Credentials received for target ssid=Bunkeren
Joining target network on interface=wlo1
Connected to target network, ip=192.168.1.27
Wrote provisioned marker at /var/lib/teton-provisioning/provisioned
Provisioning succeeded, exiting in 5s so the last status poll can land
teton-provisioning.service: Deactivated successfully.
```

The first join attempt in that same log failed with `nmcli`'s
"Secrets were required, but not provided" (see `CLAUDE.md`'s "Known
gaps"); the device's automatic retry is what produced the sequence
above. Left in rather than trimmed out: a real example of the failure
path working as designed, not just the happy path.

Other real-hardware evidence:

- `evidence/real-hardware-join-20261213-1057.log` — the first real
  join, from before the PIN was replaced by the button.
- `evidence/real-hardware-button-flow-20261214.md` — the button/
  fingerprint-based flow confirmed on real hardware: the
  physical-presence gate, device auto-detection, and the AP-window
  timing fix.
- A full clean-room dress rehearsal (fresh reboot, `git clone`,
  `build_deb.sh`, button flow) completed end to end; it's also where
  the AP-window gap above was found (root cause: `docs/ARCHITECTURE.md`
  section 4).
- `evidence/demo-run-*.log` — the simulated-demo runs, same protocol
  end to end, no real Wi-Fi hardware needed.

## Running the tests

```bash
python3 -m pytest tests/ -v
```

No Wi-Fi hardware needed — exercises the crypto and session state
machine directly, including failure paths (tampered ciphertext, wrong
key, malformed request). `tests/test_form_validation_js.py` shells out
to Node to check the configurator page's client-side form validation;
skipped, not failed, if Node is missing.
