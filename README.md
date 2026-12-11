# Teton Device Wi-Fi Provisioning

A working provisioning flow between a **configurator** (a phone or a
second laptop) and a **Teton Device** (the machine being set up), with no
internet required, no plaintext credentials over the air, and no
developer skills needed to operate it.

See `docs/ARCHITECTURE.md` for why this channel was chosen, how
credentials are protected, and how this would need to change for 200
devices in a hospital wing. This file covers setup and how to run it.

## How it works, in short

1. The device generates a fresh keypair and a random one-time password,
   then starts a temporary Wi-Fi access point of its own
   (`Teton-Setup-<id>`).
2. The technician joins that access point with their phone or laptop and
   opens a page the device serves locally. The page shows a short code;
   the technician confirms it matches the one on the device's screen.
3. The technician types the facility's Wi-Fi name and password into that
   page. It is encrypted in the browser (X25519 + AES-256-GCM) before
   being sent.
4. The device decrypts it, tears down its temporary access point, and
   joins the real network with the credentials it just received.

## Repository layout

```
device/              Runs on the Teton Device. Flask/HTTPS server,
                      crypto, QR code, and the nmcli/hostapd wrapper.
configurator_web/    The browser-based configurator (served by the
                      device itself, no install needed on the phone).
configurator_cli/    A command-line configurator, for a second laptop
                      instead of a phone, and used as the test harness.
scripts/demo.sh       Runs the whole flow in simulate mode, no Wi-Fi
                      hardware needed, and saves a transcript under
                      evidence/.
scripts/node_configurator_sim.js
                      Drives the *actual* browser app.js code from
                      Node, to prove the browser-side crypto really
                      interoperates with the Python device code.
tests/                pytest suite: crypto roundtrip, tamper detection,
                      and the full session state machine.
docs/ARCHITECTURE.md  Design rationale, threat model, scaling notes.
evidence/             Saved transcripts from real runs of demo.sh.
```

## Quick start: simulated demo (no Wi-Fi hardware needed)

This runs the entire protocol for real — real TLS, real X25519/AES-GCM
encryption and decryption, a real HTTP server and a real browser-side
crypto implementation driven from Node — on any Ubuntu machine, laptop,
or this kind of sandboxed environment. Only the two `nmcli` calls that
would create a Wi-Fi access point and join a real network are swapped
for log lines, because that needs an actual Wi-Fi radio.

```bash
sudo apt update
sudo apt install -y python3 python3-pip nodejs npm
pip install --break-system-packages -r requirements.txt

./scripts/demo.sh
```

This prints the full transcript to the terminal and also saves it to
`evidence/demo-run-<timestamp>.log`. It runs the configurator twice
(once as the Node.js simulation of the real browser app, once as the
Python CLI), then runs the automated test suite. `evidence/` also has a
sample QR code (`sample_pairing_qr.png`) from one of these runs, the
same one a technician would scan with their phone.

## Running the real thing, on real Ubuntu hardware

### Hardware requirements

- A machine running Ubuntu (22.04 or newer), with `NetworkManager`
  installed and active (it is, by default, on a standard Ubuntu
  install).
- A Wi-Fi adapter whose driver supports **AP (master) mode**, not just
  client mode. Check with:

  ```bash
  iw list | grep -A 10 "Supported interface modes"
  ```

  Look for `AP` in the list. Most built-in laptop Wi-Fi chipsets support
  this; most Linux-friendly USB Wi-Fi dongles using the `mac80211` stack
  do too, but a few cheap ones only support client mode. If you're not
  sure your adapter supports it, the simulated demo above still proves
  the protocol logic end to end; only the final "real AP / real join"
  step needs this specific hardware capability.
- If the Teton Device is a VM (e.g. VirtualBox on a Windows host), the
  Wi-Fi adapter must be passed through to the VM directly (USB
  passthrough of a USB Wi-Fi dongle). A VM's default virtual network
  adapter shares the host's existing connection and cannot bring up its
  own access point or independently join a network — using it would not
  actually exercise the "device connects to a real network" requirement.
- Root privileges (`nmcli` needs them for most operations here).

### Setup

```bash
sudo apt update
sudo apt install -y python3 python3-pip network-manager
pip install --break-system-packages -r requirements.txt

cd device
python3 gen_cert.py          # generates device.crt / device.key, once
```

### Find your Wi-Fi interface name

```bash
nmcli device status
# look for a line with TYPE "wifi", note the DEVICE column, e.g. wlan0
```

### Run the device

```bash
cd device
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=<your-wifi-interface> python3 app.py
```

The terminal prints a QR code and the same information as text: the
temporary network name, its one-time password, the URL to open, and the
fingerprint to check. On a headless device without a screen, this same
text output is what a technician would read from a connected console or
a printed label workflow.

### Provision it

**With a phone:** scan the QR code (or manually join the printed network
name/password and open the printed URL). Confirm the fingerprint shown
in the browser matches the one printed on the device. Enter your real
Wi-Fi name and password and submit.

**With the CLI configurator instead of a phone:**

```bash
cd configurator_cli
python3 configurator_cli.py \
  --url https://192.168.4.1:8443 \
  --ssid "YourRealWifiName" \
  --insecure
# it will prompt for the Wi-Fi password without echoing it
```

(`--insecure` skips verifying the device's self-signed TLS certificate,
the same way clicking through the browser's certificate warning does;
the actual trust check in this design is the fingerprint comparison, not
the certificate chain — see `docs/ARCHITECTURE.md`.)

### Verify

```bash
nmcli connection show --active
ip addr show <your-wifi-interface>
```

The device should now show an IP address from the real network, and the
temporary `teton-provisioning-ap` connection should be gone.

## Running the tests

```bash
python3 -m pytest tests/ -v
```

These do not need any Wi-Fi hardware; they exercise the crypto and the
session state machine directly, including failure paths (tampered
ciphertext, wrong key, malformed request).

## Troubleshooting

- **"nmcli: command not found"**: install `network-manager`
  (`sudo apt install network-manager`) and make sure the `NetworkManager`
  service is running (`systemctl status NetworkManager`).
- **AP does not appear on the configurator's device**: confirm your
  adapter supports AP mode (`iw list`, see above); some drivers silently
  fail `nmcli device wifi hotspot` if it doesn't.
- **Browser shows a certificate warning**: expected, the certificate is
  self-signed and freshly generated per device (see
  `docs/ARCHITECTURE.md` section 3 for why trust comes from the
  fingerprint check instead). Proceed past the warning, then check the
  fingerprint shown on the page against the one printed on the device.
- **"Could not join '...'"** after submitting: double-check the facility
  Wi-Fi password; `nmcli`'s error is surfaced back to the configurator
  page/CLI as-is.
