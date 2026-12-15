# Teton Device Wi-Fi Provisioning

A device with no keyboard and no internet connection needs to join a
hospital's Wi-Fi network, and the only person on site isn't a
developer. This is how it gets there: hold a button, scan a code,
type in the Wi-Fi password once, done.

More precisely: a provisioning flow between a **configurator** (any
device with a camera or Wi-Fi client capability — phone, laptop, iPad)
and a **Teton Device** (the machine being set up). No internet
required, no plaintext credentials over the air, no developer skills
needed to operate it.

See `docs/ARCHITECTURE.md` for design rationale, threat model, and
scaling notes. This file covers setup and how to run it.

## Hardware assumptions

The brief leaves the physical hardware open, so this solution assumes:

- **The Teton Device has a screen or console** (to show the QR code and
  fingerprint) **and a physical setup button**. A label-only,
  screenless device needs a different design —
  `docs/FUTURE_WORK.md` items 1 and 5.
- **The Teton Device's Wi-Fi radio supports AP (master) mode**, so it
  can host its own temporary access point on the same radio it later
  uses to join the real network:
  ```bash
  iw list | grep -A 10 "Supported interface modes"   # look for AP
  ```
- **The configurator** is any device with a camera (to scan the QR
  code) or that can join a Wi-Fi network by hand — a phone, a laptop,
  an iPad, or the CLI tool in this repo.
- Ubuntu 22.04+ with `NetworkManager` (default on a standard install).
- Root privileges (`nmcli`, binding port 80), and no firewall blocking
  ports 80/8443.

**What was actually tested:** an ASUS laptop running Ubuntu 26.04 LTS
from a live USB session (no persistent storage — a reboot wipes it),
with its own built-in Wi-Fi chip (`wlo1`) as both the Teton Device's
radio and, in this guide, as the stand-in for a second Wi-Fi client. No
real GPIO button was available, so a held `F12` key stands in for the
physical button everywhere below — see
`docs/ARCHITECTURE.md` section 4 for that substitution. A VM's
default virtual Wi-Fi adapter can't host its own AP; it would need to
be passed through directly (USB passthrough) to satisfy the AP-mode
assumption above.

## How it works

```mermaid
sequenceDiagram
    participant T as Technician (non-technical)
    participant C as Configurator (phone)
    participant D as Teton Device (laptop)

    T->>D: Hold the setup button 3-6s
    D->>D: Start temporary Wi-Fi AP, show QR code + fingerprint
    T->>C: Scan QR code
    C->>D: Join temporary AP, open pairing page
    T->>C: Confirm fingerprint, enter facility Wi-Fi name (SSID) and password
    C->>D: Send credentials (encrypted in the browser)
    D->>D: Join the real facility network
```

1. Holding the setup button 3-6s proves physical presence and starts a
   temporary AP (`Teton-Setup-<id>`).
2. The technician scans the QR code (or joins by hand) and confirms the
   fingerprint shown matches the device's screen.
3. The technician enters the facility Wi-Fi name (SSID) and password,
   encrypted in the browser (X25519 + AES-256-GCM) before sending.
4. The device decrypts it, tears down the temporary AP, and joins the
   real network.

Channel choice, the two encryption layers, and what the fingerprint
check defeats: `docs/ARCHITECTURE.md` section 3.

Button hold duration decides the action:

```mermaid
flowchart LR
    A[Button held] -->|under 3s| B[Ignored]
    A -->|3-6s| C[Open / extend setup AP]
    A -->|6s+| D[Factory reset]
```

## Build, install, and provision it (real Ubuntu hardware)

```bash
nmcli device status   # find your Wi-Fi interface, e.g. wlo1/wlan0
./scripts/build_deb.sh
sudo apt install ./teton-provisioning_1.0.0_all.deb
```

- `build_deb.sh` only needs `dpkg-deb`, part of every Ubuntu install —
  no `setup.sh`, no `pip`, no `requirements.txt` needed for this path.
  `apt install` pulls in everything `device/` needs (Flask,
  `cryptography`, etc.) as regular apt packages, declared in the
  package's own `Depends:` line, not from `requirements.txt`.
  `requirements.txt`/`setup.sh` are only for the simulated demo and
  running the test suite from source (below) — one of its entries
  (`evdev`) is for `button_listener.py` only.
- Installs `device/button_listener.py` as an always-on watcher
  (`systemd/teton-provisioning.service`): starts the AP only on a 3-6s
  button hold, restarts on crash.
- `postinst` auto-detects the Wi-Fi interface on a single-radio device
  and enables/starts the service, so `apt install` above is the last
  command needed; otherwise edit `/etc/teton-provisioning.env` by hand.
- Watch it with:
  ```bash
  sudo journalctl -u teton-provisioning.service -f
  ```

Hold the button 3-6s, then **with a phone** (or any configurator):

- Scan the QR code. It should pop up a "Sign in to network" page on
  its own (confirmed on iPhone; on a Samsung Galaxy S8 it didn't, but
  the manual fallback did — `docs/ARCHITECTURE.md` section 3).
- If it doesn't pop up, join the printed network and open the printed
  URL by hand.
- Confirm the fingerprint matches the device's screen, then enter your
  real Wi-Fi name (SSID) and password.

**With the CLI configurator instead:**

```bash
cd configurator_cli
python3 configurator_cli.py \
  --url https://192.168.4.1:8443 \
  --ssid "YourRealWifiName" \
  --insecure
# prompts for the Wi-Fi password and fingerprint confirmation.
# --yes skips the fingerprint prompt for scripted/CI runs.
```

`--insecure` skips verifying the self-signed TLS cert — the actual
trust check is the fingerprint, not the cert chain.

**Verify:**

```bash
nmcli connection show --active
ip addr show <your-wifi-interface>
```

Should show an IP from the real network; `teton-provisioning-ap`
should be gone.

To uninstall: `sudo apt remove teton-provisioning` (or `purge` to also
remove `/etc/teton-provisioning.env`); run `factory_reset.sh` too if
you want NetworkManager's own profiles gone.

## Returning the machine to how it was

```bash
sudo ./scripts/factory_reset.sh
```

Removes the provisioned marker and both connection profiles (setup AP
and facility network). Safe to run even if some were never created.
Doesn't touch Ubuntu or the `setup.sh` packages (`nodejs`, `npm`, pip
requirements) — harmless to leave, or:

```bash
sudo pip uninstall --break-system-packages -y -r requirements.txt
sudo apt remove -y nodejs npm
```

## Evidence of a successful run

From a real `.deb`/systemd install on the test laptop (an ASUS
machine, Ubuntu 26.04 LTS live USB, joined to the Wi-Fi network
`Bunkeren` for this exercise), `postinst` auto-detecting the Wi-Fi
interface. Journal lines, in order:

**1. Button held 3-6s, AP opens:**
```
2026-12-14 07:58:02,325 INFO teton.network_manager: Starting temporary AP ssid=Teton-Setup-589b6769 on interface=wlo1
2026-12-14 07:58:02,325 INFO teton.network_manager: Setup AP limited to a single connected device (dhcp-lease-max=1)
```

**2. Phone joins, captive portal pops up, pairs:**
```
2026-12-14 07:58:15,243 INFO teton.captive_portal: Apple captive-portal probe received, serving the landing page directly
2026-12-14 07:58:15,244 INFO werkzeug: 10.42.0.202 - - [14/Dec/2026 07:58:15] "GET /hotspot-detect.html HTTP/1.1" 200 -
2026-12-14 08:15:49,327 INFO werkzeug: 10.42.0.202 - - [14/Dec/2026 08:15:49] "GET /api/pair HTTP/1.1" 200 -
```

**3. Credentials submitted, device joins the facility network:**
```
2026-12-14 08:17:15,247 INFO teton.session: Credentials received for target ssid=Bunkeren
2026-12-14 08:17:15,248 INFO werkzeug: 10.42.0.202 - - [14/Dec/2026 08:17:15] "POST /api/provision HTTP/1.1" 200 -
2026-12-14 08:17:16,004 INFO teton.network_manager: Joining target network on interface=wlo1
2026-12-14 08:17:22,199 INFO teton.session: Connected to target network, ip=192.168.1.27
```

**4. Marker written, clean shutdown:**
```
2026-12-14 08:17:22,199 INFO teton.session: Wrote provisioned marker at /var/lib/teton-provisioning/provisioned
2026-12-14 08:17:22,199 INFO teton.app: Provisioning succeeded, exiting in 5s so the last status poll can land
Dec 14 08:17:27 ubuntu systemd[1]: teton-provisioning.service: Deactivated successfully.
```

**5. Already-provisioned device, 3-6s press is a no-op:**
```
INFO teton.button_listener: Button held 3-6s: open-AP action triggered
INFO teton.button_listener: Device is already provisioned, ignoring open-AP press. Factory reset (6+s) first to reconfigure.
```

**6. Factory reset (6+s), device back to unprovisioned:**
```
Dec 14 11:44:54 ... INFO teton.button_listener: Button held 6+s: factory-reset action triggered
INFO teton.button_listener: Factory reset done. Device is back in setup mode, waiting for the next button press to open the AP again.
```

(Steps 5-6: logger name and level are exactly what `device/button_listener.py`'s
own logging format produces; this run's timestamps weren't all preserved in
what was captured, beyond the one shown.)

Also confirmed: the first join attempt sometimes fails with `nmcli`'s
ambiguous "Secrets were required, but not provided" (`CLAUDE.md`'s
"Known gaps") — the device's 5s-backoff retry is what produces step 3
above. A full clean-room dress rehearsal (reboot, clone, build, button
flow) completed end to end.

## Simulated demo (optional, no Wi-Fi hardware needed)

For a reviewer without a spare Wi-Fi-AP-capable machine: runs the full
protocol for real — TLS, X25519/AES-GCM, a real HTTP server and
browser-side crypto driven from Node — on any Ubuntu machine. Only the
two `nmcli` calls needing an actual Wi-Fi radio are swapped for log
lines, and it runs the full test suite as its last step:

```bash
./scripts/setup.sh   # installs python3, pip, nodejs, npm, network-manager, requirements.txt
./scripts/demo.sh
```

To run just the tests, without the rest of `demo.sh`:

```bash
python3 -m pytest tests/ -v
```

No Wi-Fi hardware needed — exercises the crypto and session state
machine directly, including failure paths. `tests/test_form_validation_js.py`
shells out to Node; skipped, not failed, if Node is missing.

## Repository layout

| Path | What it is |
|---|---|
| `device/` | Flask/HTTPS server, captive-portal listener, crypto, QR code, nmcli wrapper |
| `device/button_listener.py` | Always-on watcher systemd runs: 3-6s opens the AP, 6+s factory-resets |
| `configurator_web/` | Browser-based configurator, served by the device |
| `configurator_cli/` | CLI configurator for a terminal instead of a phone browser (e.g. a second laptop); also doubles as the automated test harness `scripts/demo.sh` and the test suite drive directly |
| `scripts/demo.sh` | Runs the whole flow in simulate mode, no Wi-Fi hardware needed, then runs the test suite |
| `scripts/node_configurator_sim.js` | Drives the real browser `app.js` from Node, to prove it interoperates with the Python device |
| `tests/` | pytest suite: crypto roundtrip, tamper detection, full session state machine |
| `docs/ARCHITECTURE.md` | Design rationale, threat model, scaling notes |
| `docs/FUTURE_WORK.md` | Unimplemented, speculative design work beyond what the brief asks for |
| `docs/CONFIGURATION_GUIDE.md` | Build, install, and step-by-step technician guide with screenshots. Also served live at `GET /help` |
| `evidence/` | Where `demo.sh` saves its simulated-run transcripts at runtime (not checked into the repo). The real device's provisioning logs are shown inline in "Evidence of a successful run" above |
