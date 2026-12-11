# Architecture

## 1. The problem, restated

A Teton Device ships with no Wi-Fi credentials and no network connection.
A technician standing next to it, who may not be a developer, has to get
the facility's Wi-Fi SSID and password onto the device, and the device has
to use them to join the real network, without the two sides ever having
shared a network before and without sending the credentials in the clear
over any wireless channel.

## 2. Channel choice

### Options considered

| Channel | Pros | Cons |
|---|---|---|
| **Temporary Wi-Fi access point (SoftAP) on the device** | Works with hardware every laptop/phone already has (no BLE stack, no NFC reader needed); the same radio that will later join the real network proves, in the demo, that it can actually do both AP and station mode; a browser is the only client needed, so nothing to install | Needs a Wi-Fi adapter whose Linux driver supports AP (master) mode, not just station mode; momentarily takes the device's only radio out of station mode |
| **Bluetooth Low Energy (BLE) GATT** | Very common in commercial IoT onboarding (ESP32 provisioning, most smart-home gadgets); doesn't touch the Wi-Fi radio at all, so Wi-Fi driver AP-mode support is irrelevant | Needs a BLE peripheral stack and a companion mobile app (not just a browser) on the configurator side, which is a heavier build for this scope; Linux BLE peripheral/GATT-server tooling (bluez, python-dbus) is more fragile to get running reliably across different hardware than hostapd/NetworkManager |
| **Wi-Fi Easy Connect / DPP** (the Wi-Fi Alliance's own standard for exactly this problem) | Industry-standard, no app needed beyond the OS's own "scan to join" flow, strong formal security proof | Still needs AP-mode-equivalent radio support in the driver plus hostapd/wpa_supplicant built with DPP support; much more moving parts to get right in the time available; harder to debug when something doesn't line up with a specific chipset |
| **Wired (USB cable / USB drive) handoff** | Sidesteps "no plaintext over the air" almost by definition (there is no air); simplest hardware story | Doesn't scale to "a technician walks down a hallway provisioning devices"; needs either a physical port-to-port cable or a drive changing hands, which is slower and easier to mishandle in a hospital setting than a phone tapping a QR code |

### Decision: temporary SoftAP, credential transfer over a local HTTPS web page, encrypted a second time at the application layer

The device brings up a short-lived Wi-Fi access point of its own
(`Teton-Setup-<id>`) using the same radio it will later use to join the
real network. The technician's phone or laptop joins that temporary
network and opens a web page served directly by the device. That page
asks for the facility's SSID and password, encrypts them in the browser,
and sends them to the device, which decrypts them and immediately uses
them to join the real network.

This was chosen over BLE and DPP mainly for **build risk within the time
available**: hostapd + NetworkManager (`nmcli`) are mature, well
documented, and already the standard way to manage Wi-Fi on Ubuntu, so
the device-side networking code is a thin, auditable wrapper rather than
a new protocol implementation. It was chosen over a wired handoff because
the brief explicitly frames the user as "a facilities technician in a
hospital hallway," and joining a Wi-Fi network from a phone is something
that population already does every day, with zero install.

The trade-off being accepted: this design needs the device's Wi-Fi
adapter to support **AP mode**, not just client mode, in Linux. That's
true of most built-in chipsets and most "driver works out of the box"
USB dongles (anything using `mac80211`/`nl80211` generally does), but it
is the one piece of hardware-specific risk in this design, and the
README calls out how to check for it (`iw list` → `Supported interface
modes` should include `AP`).

## 3. How credentials are protected in transit

Two independent layers protect the credentials, not just one:

1. **WPA2-PSK on the temporary AP itself.** The AP's own password is
   generated fresh per session (12 random characters, ambiguous-glyphs
   excluded) and is shown only out of band: on the device's own screen or
   printed QR code, never transmitted anywhere. A device without a screen
   would print this to a local console/serial log instead. This protects
   casual Wi-Fi sniffing of the setup network.

2. **Application-layer encryption, independent of the Wi-Fi layer.**
   Even though the AP link is already encrypted, the actual SSID/password
   payload gets a second, independent layer:
   - The device generates an X25519 keypair at the start of every
     provisioning session and advertises its public key and a short
     fingerprint (e.g. `AB12-CD34-EF56-7890`) in the pairing QR code.
   - The configurator generates its own ephemeral X25519 keypair,
     performs an ECDH exchange with the device's public key, and derives
     a session key via HKDF-SHA256.
   - The SSID/password payload is encrypted with AES-256-GCM under that
     session key before it ever leaves the browser.
   - The device independently derives the same session key from its own
     private key and the configurator's public key, and decrypts.

   AES-GCM's authentication tag means any tampering with the ciphertext
   (not just eavesdropping) is detected and rejected; see
   `tests/test_crypto.py::test_tampered_ciphertext_is_rejected`.

Why bother with the second layer if WPA2 already encrypts the link? Because
the AP password is, by design, shown to anyone standing close enough to
read the device's screen. WPA2 protects against an attacker who is merely
*on the network*, not against one who legitimately joined it (or is
impersonating the device's AP with a cloned SSID and a password they
captured from a photo of the screen). The ECDH fingerprint check — the
technician confirms the code on their phone matches the one on the device
— is what actually defeats a rogue access point: an attacker can clone
the SSID and password, but cannot produce the same private key, so the
fingerprint will not match.

This fingerprint check is a deliberate human-in-the-loop step, not an
automatic one. It costs the technician one glance and one tap, in
exchange for the only real defense this design has against a
man-in-the-middle on the local channel. We judged that trade-off
acceptable for a device that is physically being handled by a trusted
technician in a facility, not deployed over an open public network.

**Known residual risk, called out rather than hidden:** the final step
(`nmcli device wifi connect ... password ...`) passes the target
password as a process argument. On a standard Linux system this is
briefly visible to anything reading `/proc/<pid>/cmdline` on that host
(a local root-level attacker, not a remote or wireless one), and may be
captured by the system's own process-accounting or audit logs depending
on local configuration. The alternative, writing a NetworkManager
connection profile file with `0600` permissions and loading it instead
of passing the password on the command line, removes this specific
exposure and would be the right hardening step before a production
fleet rollout; it was left out of this demo to keep the amount of
device-local file and permission handling in scope for the time
available.

## 4. State machine

```
IDLE → AP_UP → WAITING_FOR_CREDENTIALS → CONNECTING → CONNECTED
                                                      ↘ FAILED
```

`device/provisioning_session.py` is the single place this logic lives;
both the Flask HTTP server (`device/app.py`) and the automated tests
(`tests/test_session.py`) drive it the same way, so the protocol logic
itself has no dependency on Flask, hostapd, or any other I/O detail
beyond `network_manager.py`'s `--simulate` switch.

## 5. What was simulated vs what needs real hardware

Everything in `scripts/demo.sh` and `tests/` runs for real **except** the
two `nmcli` operations (`device wifi hotspot`, `device wifi connect`),
which are swapped for logging statements when `TETON_SIMULATE=1` (the
default). Concretely, this means:

- Real, unmocked: X25519 key generation, ECDH, HKDF, AES-GCM encrypt and
  decrypt, the Flask HTTP/TLS server, the QR code and fingerprint
  generation, the full request/response cycle between a configurator and
  the device, and the state machine's transitions including failure
  paths (tampered ciphertext, wrong key, garbled request).
- Simulated: actually radiating a Wi-Fi access point and actually
  joining the hospital network, because this sandbox has no Wi-Fi radio.

On real Ubuntu hardware with `TETON_SIMULATE=0`, the exact same code path
runs, calling real `nmcli` commands. See `README.md` for the hardware
checklist and how to verify AP-mode support before relying on this in
the field.

## 6. Scaling to 200 devices, non-technical staff, one hospital wing

The current design provisions one device at a time, with one technician
watching one phone screen per device. At 200 devices that approach does
not scale in either time or failure-handling, for a few concrete reasons:

- **Sequential, manual pairing does not scale in time.** Even at a
  confident 90 seconds per device (join AP, scan QR, type one password,
  confirm fingerprint, wait for the join), 200 devices is five hours of
  one person's undivided attention, with every mistake (wrong password,
  misread fingerprint) adding a full retry cycle.
- **200 simultaneous SoftAPs in one wing is a radio-planning problem, not
  just a software one.** 2.4GHz has 3 non-overlapping channels; that many
  APs in close physical proximity, even brought up one at a time rather
  than simultaneously, risks co-channel interference with the facility's
  own existing Wi-Fi and with each other during the brief setup window.
- **A single shared "master" configurator password or QR template breaks
  the per-device trust model** this design relies on: if one printed
  sheet of AP passwords covers all 200 devices, losing or photographing
  that sheet compromises all of them, not just one.

Changes that would be needed:

1. **Pre-stage instead of provisioning door to door.** Provision devices
   in bulk at a bench/staging area, one at a time but with a tighter,
   purpose-built jig (e.g. a USB-C or Ethernet cable instead of a SoftAP,
   since at a bench there's no "no shared network" constraint to honor and
   wired is faster and immune to RF planning issues), *before* they are
   carried out to their final hospital locations. This turns the
   wireless, no-shared-network constraint on-site into a non-issue,
   because the constraint only exists for devices configured in place.
2. **Batch the credential handoff, not the Wi-Fi handoff.** The
   configurator app can hold one facility network's credentials (fetched
   once, e.g. from Smith's fleet management API over a connection the
   configurator's own device already has) and push them to many Teton
   Devices in a row, reusing the same ECDH/AES-GCM protocol per device
   but without the technician re-typing the password each time; they'd
   only re-do the one-tap fingerprint confirmation per device, which is
   the step that actually needs a human.
3. **A fleet-level audit trail.** At 200 devices, "did device #137 ever
   get provisioned, and with what result" needs to be answered from a
   log, not from memory. The device's `/api/status` and its structured
   logging (already present in this demo) would need to be reported back
   to Smith once the device is on the real network, so the technician's
   job becomes "work the exception list," not "watch all 200 succeed."
4. **Fail fast and loud, in a UI built for a punch list, not a single
   device.** A non-technical team at scale needs a running tally (done /
   failed / pending) rather than a per-device page, so a handful of bad
   devices don't get lost among 190 good ones.

What would **not** need to change: the two-layer credential protection
(ECDH + AES-GCM over WPA2) holds regardless of fleet size, because it is
already per-device and per-session; scaling is a workflow and
radio-planning problem, not a cryptography problem.
