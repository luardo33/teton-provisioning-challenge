# Teton Device Wi-Fi Provisioning

A working provisioning flow between a **configurator** (a phone or a
second laptop) and a **Teton Device** (the machine being set up), with no
internet required, no plaintext credentials over the air, and no
developer skills needed to operate it.

See `docs/ARCHITECTURE.md` for why this channel was chosen, how
credentials are protected, and how this would need to change for 200
devices in a hospital wing. This file covers setup and how to run it.

## How it works, in short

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

Full detail, including the two independent encryption layers behind
"encrypted in the browser," is in `docs/ARCHITECTURE.md` section 3.
In words:

1. A technician holds the device's setup button (a physical button, or
   `F12` on a keyboard for now, see `docs/ARCHITECTURE.md` section 6)
   for 3-6 seconds. The device generates a fresh keypair and a random
   one-time password, then starts a temporary Wi-Fi access point of its
   own (`Teton-Setup-<id>`). This hold is what proves a technician is
   physically at the device: nothing else can bring the setup AP up.
2. The technician scans the device's QR code. On a real phone this joins
   the access point directly (a standard `WIFI:` QR code, no app
   needed) and, best effort, pops up a "Sign in to network" page by
   itself, the same mechanism hotel/airport Wi-Fi portals use. If that
   pop-up does not appear, the printed network name/password and URL
   below the QR code still work by hand, exactly as before this existed.
   Either way, the technician confirms the fingerprint shown matches the
   one on the device's screen before going further. This fingerprint
   check is what defeats a rogue device impersonating the real one; see
   `docs/ARCHITECTURE.md` section 3.
3. The technician types the facility's Wi-Fi name and password into that
   page. Everything is encrypted in the browser (X25519 + AES-256-GCM)
   before being sent. There is no PIN: the button hold in step 1 already
   proved physical presence, so a second proof of it would be redundant
   (see `docs/ARCHITECTURE.md` section 6 for why an earlier version of
   this design had one).
4. The device decrypts it, tears down its temporary access point, and
   joins the real network with the credentials it just received.

## Repository layout

```
device/              Runs on the Teton Device. Flask/HTTPS server,
                      captive-portal HTTP listener, crypto, QR code, and
                      the nmcli/hostapd wrapper.
device/button_listener.py
                      The always-on watcher systemd runs: holding the
                      setup button 3-6s opens the AP, 6+ seconds does a
                      factory reset. See docs/BUTTON_TESTING.md.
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
docs/DESIGN_DISCUSSION.md
                      Further design discussion not asked for by the
                      brief: screenless-device identity keys, production
                      hardening, Wi-Fi password rotation, LED indication.
docs/BUTTON_TESTING.md
                      How to build, install, and exercise the button
                      flow (3-6s open, 6+s factory reset) yourself.
docs/CONFIGURATION_GUIDE.md
                      Step-by-step technician guide with real-hardware
                      screenshots. Also served live by the device
                      itself at GET /help (see device/guide_render.py),
                      and available as docs/CONFIGURATION_GUIDE.pdf for
                      anyone who would rather not clone the repo at all
                      (regenerate it with scripts/build_docs_pdf.py
                      after editing the guide).
evidence/             Saved transcripts from demo.sh runs, plus the
                      real-hardware session log referenced in "Evidence
                      of a successful run" below.
```

## Quick start: simulated demo (no Wi-Fi hardware needed)

This runs the entire protocol for real — real TLS, real X25519/AES-GCM
encryption and decryption, a real HTTP server and a real browser-side
crypto implementation driven from Node — on any Ubuntu machine, laptop,
or this kind of sandboxed environment. Only the two `nmcli` calls that
would create a Wi-Fi access point and join a real network are swapped
for log lines, because that needs an actual Wi-Fi radio.

```bash
./scripts/setup.sh   # installs python3, pip, nodejs, npm, network-manager, requirements.txt
./scripts/demo.sh
```

`scripts/setup.sh` is just the `apt`/`pip` commands below, run once so you
do not have to retype them. It covers both this simulated demo and the
real-hardware path further down, and it is safe to re-run. Ubuntu/Debian
only, it calls `apt` directly, same as the rest of this repo.

```bash
sudo apt update
sudo apt install -y python3 python3-pip nodejs npm
pip install --break-system-packages -r requirements.txt
```

This prints the full transcript to the terminal and also saves it to
`evidence/demo-run-<timestamp>.log`. It runs the configurator twice
(once as the Node.js simulation of the real browser app, once as the
Python CLI), then runs the automated test suite. `evidence/` also has a
sample QR code (`sample_pairing_qr.png`) from one of these runs, the
same one a technician would scan with their phone.

## Running the real thing, on real Ubuntu hardware

### Hardware requirements

- **A screen or console to display the QR code and fingerprint.** This
  repo assumes the Teton Device can show live text at the moment of
  provisioning, a screen, or a connected serial/HDMI console (the real
  test hardware, a laptop, satisfies this with its own display). A
  screenless, label-only device is a different hardware profile this
  repo does not implement: the fingerprint is generated fresh every
  session specifically so a compromised one buys nothing next time,
  which also means it cannot be printed on a fixed factory label the
  way a serial number can. See `docs/DESIGN_DISCUSSION.md` item 1 for
  the separate, fixed identity key a screenless device would need
  instead, and item 6 for what a status LED would need to signal in
  place of readable text.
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
- Root privileges (`nmcli` needs them for most operations here, and so
  does binding port 80 for the captive-portal listener below).
- No restrictive host firewall blocking ports 80 and 8443. Ubuntu
  Desktop ships `ufw` disabled by default, so this is usually a
  non-issue, but a machine with it enabled by IT policy (a
  company-managed laptop, for instance) will silently drop the
  configurator's connections to both the captive portal and the
  HTTPS setup page, with no error on the device side to point at why.
  Check before relying on this for a demo:

  ```bash
  sudo ufw status
  ```

  If it shows `Status: active`, open both ports:

  ```bash
  sudo ufw allow 80/tcp
  sudo ufw allow 8443/tcp
  ```

### Setup

```bash
./scripts/setup.sh
```

Same script as the simulated demo above, it installs `network-manager`
too, which the real hardware path needs and the simulated one does not.
Equivalent to running by hand:

```bash
sudo apt update
sudo apt install -y python3 python3-pip network-manager
pip install --break-system-packages -r requirements.txt
```

There is no separate certificate-generation step: `app.py` generates
`device.crt`/`device.key` itself on every run, using the access point's
real IP address (NetworkManager assigns it, commonly `10.42.0.1`, not
always `192.168.4.1`) so the certificate actually matches the address
the configurator connects to.

### Find your Wi-Fi interface name

```bash
nmcli device status
# look for a line with TYPE "wifi", note the DEVICE column, e.g. wlan0
```

### Run the device (manual, demo/dev only)

```bash
cd device
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=<your-wifi-interface> python3 app.py
```

This starts the setup AP immediately, with no button hold required.
That is fine for local testing, but it skips the one check that proves
a technician is physically at the device, so **this is not how a real
device should run**; use the systemd/`.deb` path below for that. The
terminal prints a QR code and the same information as text: the
temporary network name, its one-time password, the URL to open, and
the fingerprint to check. On a headless device without a screen, this
same text output is what a technician would read from a connected
serial or HDMI console. SSH only works here if the device already has
some other network path up, independent of the Wi-Fi being
provisioned, such as a wired management port, since a Wi-Fi-only
device has no network to SSH into until this same process finishes, so
it is not a general fallback the way a physically connected console
is. A printed label is **not** a substitute for the fingerprint today:
it is generated fresh every session, so it cannot be fixed on a label
the way a device's serial number can. Making a label-only,
console-free device work would need a design change, not just a
workflow change; see `docs/DESIGN_DISCUSSION.md` item 1 for what
that would actually take.

### Installing as a systemd service (the real-hardware path)

Running `python3 app.py` by hand in a terminal, as above, has no button
gate and stops the moment that terminal closes or the process crashes,
with nobody necessarily around to notice or restart it.
`systemd/teton-provisioning.service` instead runs `device/button_listener.py`,
an always-on watcher that starts the AP only once a technician holds
the setup button, and restarts itself on a crash. This is the one you
want on a real device; the rest of this section is about how to get it
installed.

**Recommended: build and install the `.deb`.** `scripts/build_deb.sh`
builds a `.deb` with `dpkg-deb`, which ships with every Ubuntu install
by default, no extra build tooling to install first:

```bash
./scripts/build_deb.sh
sudo apt install ./teton-provisioning_1.0.0_all.deb
```

The package's `postinst` tries to set `TETON_WIFI_INTERFACE` for you:
if the device has exactly one Wi-Fi radio, it detects it with `nmcli`
and writes it into `/etc/teton-provisioning.env` automatically, so a
facilities technician (the PDF's own "non-developer" persona) never
has to run `nmcli device status` and edit a config file by hand. If
the device has zero or more than one Wi-Fi radio, it leaves the file
alone and prints manual instructions instead (see "Installing by hand"
below for what to put in it).

`postinst` also enables and starts the service itself, right after
installing, so `sudo apt install ./teton-provisioning_1.0.0_all.deb` is
the last command a technician has to type. The service itself starts
immediately and just watches for the button; hold it for 3-6 seconds
to see the pairing QR code and fingerprint appear:

```bash
sudo journalctl -u teton-provisioning.service -f
```

This is safe to do on every install, including a reinstall of an
already-provisioned device: holding the button for 3-6s is a silent
no-op in that case (see "The setup AP only opens when the device
actually needs provisioning" below). If the Wi-Fi interface could not
be auto-detected, the service still gets enabled, it just fails to
open the AP until you edit the env file yourself, visible in `sudo
journalctl -u teton-provisioning.service`.

Removing it is a single command, and a plain `remove` keeps your
edited `/etc/teton-provisioning.env`; only `purge` deletes it along
with the provisioned marker:

```bash
sudo apt remove teton-provisioning    # keeps /etc/teton-provisioning.env
sudo apt purge teton-provisioning     # removes everything, including the env file
```

This removes the package's own files, but not the NetworkManager
connection profiles the running service created, run
`sudo ./scripts/factory_reset.sh` as well (order does not matter) if you
also want those gone, see "Returning the machine to how it was" below.

**The setup AP only opens when the device actually needs provisioning.**
This service itself always runs, on every boot, provisioned or not: it
is the button watcher, and it has to stay up to see a factory-reset
button press on an already-provisioned device. The gate instead sits
in `device/button_listener.py`'s `_is_provisioned()` check: a 3-6s
button hold is ignored on a device that already joined a network
(`journalctl` shows "Device is already provisioned, ignoring open-AP
press"), while a 6+ second hold always factory-resets regardless.
`device/provisioning_session.py` writes the provisioned marker the
moment a join actually succeeds, so a freshly-flashed device (no
marker yet) opens the setup AP on its first button hold, and a
previously provisioned one needs a factory reset first.

To put a device back into setup mode (a factory reset, or a technician
reusing a demo unit):

```bash
sudo ./scripts/factory_reset.sh
```

This removes the marker, deletes the saved facility-network connection
profile and the setup-AP connection profile (in case a previous run was
killed before anyone submitted credentials), and restarts the service
immediately rather than waiting for the next reboot. This script needs
no `.deb`/systemd install to be useful, see "Returning the machine to
how it was" below.

If the service is installed and running, holding the setup button for
6+ seconds does the same thing on real hardware: no script needed, see
`docs/BUTTON_TESTING.md`.

To actually confirm the restart-on-crash behavior rather than just
trusting the config, works the same way whichever install method you
used:

```bash
sudo systemctl kill -s SIGKILL teton-provisioning.service
sleep 4
sudo systemctl status teton-provisioning.service   # should show "active (running)" again, a new PID
```

**Installing by hand, without building a package.** This is what the
`.deb`'s `postinst` actually does under the hood, useful if you cannot
or would rather not build a package, or want to see each piece:

```bash
sudo cp systemd/teton-provisioning.service /etc/systemd/system/
sudo nano /etc/systemd/system/teton-provisioning.service
# edit WorkingDirectory/ExecStart to wherever you actually cloned this repo

sudo cp systemd/teton-provisioning.env.example /etc/teton-provisioning.env
sudo nano /etc/teton-provisioning.env
# set TETON_WIFI_INTERFACE to your real interface (see above)

sudo systemctl daemon-reload
sudo systemctl enable --now teton-provisioning.service
sudo systemctl status teton-provisioning.service
journalctl -u teton-provisioning.service -f   # live logs
```

The Wi-Fi interface name lives in `/etc/teton-provisioning.env`, not in
the `.service` file itself: `systemd` does not inherit a shell's
`export`ed variables, and the unit file is meant to stay identical
across every machine it is installed on, so the one thing that actually
varies per machine (the interface name) goes in a separate file instead
of requiring a hand-edited copy of the unit on each one. This is also
what a real BSP build would do: a Yocto recipe ships the `.service` file
unchanged as part of the image, and `/etc/teton-provisioning.env` lives
on a persistent/data partition so a per-unit override survives an OTA
update instead of being overwritten by it (see
`docs/ARCHITECTURE.md` section 6).

Removing it by hand is the reverse of the three `cp` steps above:

```bash
sudo systemctl disable --now teton-provisioning.service
sudo rm /etc/systemd/system/teton-provisioning.service
sudo rm /etc/teton-provisioning.env
sudo rm -rf /var/lib/teton-provisioning   # the provisioned marker, if one was written
sudo systemctl daemon-reload
```

As above, this does not touch the NetworkManager connection profiles
the running service created, run `sudo ./scripts/factory_reset.sh` as
well if you also want those gone.

Whichever way you installed it, both run the exact same
`systemd/teton-provisioning.service` and the exact same code. Nothing
else in this repo assumes the service is installed: `python3 app.py`
(see above) still works standalone for local testing, but it skips the
button gate entirely, so it is not a substitute for the service on a
real device.

### Provision it

**With a phone:** scan the QR code. It should join the network and, best
effort, open a "Sign in to network" page on its own within a few
seconds; confirmed working end to end on iPhone, and tested on a
Samsung Galaxy S8 where it did not fire but the manual fallback below
did, see `docs/ARCHITECTURE.md`'s captive-portal section for the
per-OS caveats. If the pop-up does not appear, manually join the
printed network name/password and open the printed URL instead. Either
way, confirm
the fingerprint shown matches the one printed on the device before
going further: this is the check that defeats a rogue device
impersonating the real one, see `docs/ARCHITECTURE.md` section 3. Then
enter your real Wi-Fi name and password. There is no PIN: holding the
button to open the setup AP already proved you are physically at the
device.

Set `TETON_CAPTIVE_PORT=0` to disable the automatic pop-up entirely and
always fall back to the manual steps (for example on a machine that
cannot bind port 80), or `TETON_CAPTIVE_PORT=<other port>` to run it on
a non-standard port for testing (a phone's OS will not treat a
non-standard port as a captive portal, so this is for local testing of
the landing page only, with a browser, not for real devices).

**With the CLI configurator instead of a phone:**

```bash
cd configurator_cli
python3 configurator_cli.py \
  --url https://192.168.4.1:8443 \
  --ssid "YourRealWifiName" \
  --insecure
# it will prompt for the Wi-Fi password (without echoing it) and the
# fingerprint confirmation. --yes skips the fingerprint prompt for
# scripted/CI runs where there is no technician to confirm it.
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

## Returning the machine to how it was

Applies only if you ran the real-hardware path above. The simulated
demo (`demo.sh`) never touches real networking and leaves nothing
behind beyond files inside this repo's own `evidence/` folder.

Whether you ran `python3 app.py` directly or installed the `.deb`, the
same command undoes the networking side of it:

```bash
sudo ./scripts/factory_reset.sh
```

This removes the provisioned marker, the facility-network connection
profile, and the setup-AP connection profile, the last one covers a run
that was killed (Ctrl+C, closed terminal) before anyone ever submitted
credentials, since `app.py` has no signal handler to tear the AP down
itself in that case. Safe to run even when some of those were never
created, each step just reports nothing to remove.

If you also installed the service (`.deb` or by hand), also run its
own removal steps above (`apt remove`/`purge`, or the manual
`systemctl disable`/`rm` steps), that alone does not touch
NetworkManager state. Order between the two does not matter, just run
both.

What neither of those undoes: the packages `setup.sh` installed
(`nodejs`, `npm`, the pip packages in `requirements.txt`). These are
standard and harmless to leave on a test machine, not worth separate
uninstall instructions, but if you want them gone too:

```bash
sudo pip uninstall --break-system-packages -y -r requirements.txt
sudo apt remove -y nodejs npm
```

`python3` and `network-manager` are left alone either way, both are
normally already part of a standard Ubuntu install, not something this
project added.

## Evidence of a successful run

A real end-to-end run on actual hardware, not the simulated demo above:
a laptop running Ubuntu 26.04 LTS as the Teton Device, an iPhone as the
configurator, joining a real home Wi-Fi network.

`evidence/real-hardware-join-20261213-1057.log` is the device's own
terminal output from that run, from before the PIN was removed (see
"How it works, in short" above for that change). The relevant lines:

```
...PIN accepted, decrypting submitted credentials
...Credentials received for target ssid=Bunkeren
...POST /api/provision HTTP/1.1" 200
...Joining target network on interface=wlo1
...Connected to target network, ip=192.168.1.27
...Wrote provisioned marker at /var/lib/teton-provisioning/provisioned
```

`evidence/real-hardware-button-flow-20261214.md` covers the current,
button-based flow on the same hardware, including the fingerprint
display and the physical-presence gate replacing the PIN above.

That same log also shows a real nmcli timing failure on the first
attempt (`Secrets were required, but not provided`, see
`docs/ARCHITECTURE.md` and `CLAUDE.md`'s "Known gaps"), and the
device's own designed fallback recovering from it: the setup AP
restarted automatically, the technician rejoined and resubmitted, and
the second attempt succeeded. Left in rather than trimmed out, since
it is a real example of the failure path working as designed, not
just the happy path.

`evidence/real-hardware-deb-systemd-join-20261214-0817.log` is the same
kind of real run, this time through the `.deb`/`systemd` path end to
end rather than a manual `python3 app.py`: `scripts/build_deb.sh`'s
`postinst` auto-detected `wlo1` and started the service itself, with no
`systemctl enable --now` typed by hand. It also shows the exact same
`Secrets were required, but not provided` message on the first attempt,
this time confirmed (by also reading `journalctl -u NetworkManager` for
the same window) to be a genuinely wrong Wi-Fi password, not the known
timing race. The device's fallback handled it identically either way:
AP back up, technician retried with the password typed carefully, and
the second attempt joined, wrote the provisioned marker, and the
service exited with `systemd[1]: teton-provisioning.service: Deactivated
successfully.` and `status=0/SUCCESS`. See `docs/ARCHITECTURE.md`
section 4 for why the two failure causes look identical from `nmcli`'s
own CLI output and why that is fine for how `FAILED` is handled.

Separately, a full dress rehearsal was run from a completely clean
Ubuntu boot (this laptop's live session keeps nothing across a reboot):
a fresh `git clone`, `./scripts/build_deb.sh`, `sudo apt install`, and
the button flow, following only what this file documents, with nothing
assumed from an earlier session. It completed end to end, fingerprint
confirmed on the phone, facility network joined, provisioned marker
written. That same session is also where the AP-window gap in
`CLAUDE.md`'s "Known gaps" was found; see `docs/ARCHITECTURE.md`
section 4 for the root cause.

The simulated-demo runs (`evidence/demo-run-*.log`) exercise the same
protocol end to end, encryption included, with no real Wi-Fi hardware
needed, see "Quick start" above.

## Running the tests

```bash
python3 -m pytest tests/ -v
```

These do not need any Wi-Fi hardware; they exercise the crypto and the
session state machine directly, including failure paths (tampered
ciphertext, wrong key, malformed request).

One test (`tests/test_form_validation_js.py`) shells out to a small,
framework-free Node script to check the configurator page's client-side
form validation (`configurator_web/static/form_validation.js`). Node is
already installed by `scripts/setup.sh` for `scripts/node_configurator_sim.js`
(see above), so this does not add a new dependency; if Node happens to
be missing anyway, that one test is skipped rather than failing the
rest of the suite.

## Troubleshooting

- **"nmcli: command not found"**: install `network-manager`
  (`sudo apt install network-manager`) and make sure the `NetworkManager`
  service is running (`systemctl status NetworkManager`).
- **AP does not appear on the configurator's device**: confirm your
  adapter supports AP mode (`iw list`, see above); some drivers silently
  fail `nmcli device wifi hotspot` if it doesn't.
- **Phone joins the AP but the setup page never loads, nothing in the
  journal either**: check `sudo ufw status` on the Teton Device. An
  active host firewall drops the inbound connection before it ever
  reaches this project's code, so there is nothing here to log. See
  "Hardware requirements" above.
- **Browser shows a certificate warning**: expected, the certificate is
  self-signed and freshly generated per device (see
  `docs/ARCHITECTURE.md` section 3 for why trust comes from the
  fingerprint check instead). Proceed past the warning, then check the
  fingerprint shown on the page against the one printed on the device.
- **"Could not connect with the details provided"** after submitting:
  double-check the facility Wi-Fi name and password. The message is
  deliberately generic and does not say which of the two was wrong,
  since `GET /api/status` has no gating of its own and naming the real
  network there would hand it out to anyone who can reach the device's
  setup AP, not just the technician who submitted the form. The
  device's own terminal/log output (`journalctl -u
  teton-provisioning.service -f`) has the specific `nmcli` failure
  reason if you need to narrow it down.
- **Setup AP disappears while retrying a failed join**: a known,
  documented gap, not a new bug. The setup AP has an overall 5-minute
  window from the original button press, and a failed join's retry
  restarts the AP but does not extend that window, so a retry late in
  the 5 minutes can still be cut off by it. See `CLAUDE.md`'s "Known
  gaps" and `docs/ARCHITECTURE.md` section 4. Hold the button again
  for a fresh 5-minute window.
- **QR code joins Wi-Fi but no pop-up appears**: this is expected on some
  phones/OS versions, not a bug to chase; the captive-portal pop-up is
  best effort by design (see `docs/ARCHITECTURE.md`). Open a browser and
  go to the printed URL by hand instead.
- **Captive-portal listener warns "Permission denied" on startup**: it
  needs root to bind port 80, same as `nmcli`. Either run the whole
  process with `sudo` (as shown above) or set `TETON_CAPTIVE_PORT=0` to
  disable it and rely on the manual fallback only.
- **"Too many attempts from this address. Wait a few minutes and try
  again."**: `/api/provision` rate-limits by source IP
  (`TETON_PROVISION_RATE_LIMIT_MAX`, default 5 attempts per
  `TETON_PROVISION_RATE_LIMIT_WINDOW_S`, default 300 seconds). This is
  expected after a handful of mistyped passwords while testing, not a
  bug; wait for the window to pass, or restart the device's service to
  reset it.
