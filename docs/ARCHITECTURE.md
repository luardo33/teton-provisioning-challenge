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

**Update, see section 6 item 8:** the sequence diagram and the "Authenticating
the configurator" subsection below show the PIN as originally
designed. `master` no longer has a PIN anywhere; a held physical
button (or, pre-button, the technician's own terminal session) now
proves the same "a human is at the device right now" fact the PIN
existed for, and `/api/provision` does not take or check one. Nothing
else here changed: the two-layer encryption, the fingerprint check,
the per-IP rate limit, and the nmcli-argv-password fix below are all
exactly as current as described. Read the PIN mentions below as the
design history that led to today's flow, not as current behavior; see
section 6 item 8 for the removal itself and the reasoning.

The full exchange, before the two layers below are explained in detail:

```mermaid
sequenceDiagram
    participant T as Technician
    participant C as Configurator (phone/laptop)
    participant D as Teton Device

    D->>D: Generate X25519 keypair + fingerprint for this session
    D->>T: Show QR code, fingerprint, and one-time PIN on screen
    T->>C: Scan QR code
    C->>D: Join temporary AP (WPA2-PSK, one-time password)
    C->>D: GET /api/pair
    D-->>C: Device public key + fingerprint
    T->>T: Confirm fingerprint matches the device's own screen
    C->>C: Ephemeral X25519 keypair, ECDH, HKDF-SHA256 session key
    C->>C: Encrypt {SSID, password, PIN} with AES-256-GCM
    C->>D: POST /api/provision (encrypted payload)
    D->>D: Derive same session key, decrypt, verify PIN + auth tag
    D->>D: nmcli: join the real facility network
    D-->>C: Status: CONNECTED (or FAILED, retry allowed)
```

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

**A residual risk that was found and then fixed, not just documented:**
the final step used to run `nmcli device wifi connect ... password
...`, passing the target password as a process argument. On a standard
Linux system this was briefly visible to anything reading
`/proc/<pid>/cmdline` on that host (a local root-level attacker, not a
remote or wireless one), and could be captured by the system's own
process-accounting or audit logs depending on local configuration.
`network_manager.py`'s `connect_to_network()` now writes a
NetworkManager connection profile directly to
`/etc/NetworkManager/system-connections/` as a `0600` keyfile
(`_write_target_connection_profile`), with the mode set at the moment
the file is created rather than applied afterward, and only runs
`nmcli connection up` to bring it online. The password never appears on
that command line at all now; only the non-secret SSID and interface
name do. The setup AP's own one-time password (`start_access_point`)
still passes through nmcli as a command argument the same way as
before, left as is deliberately: it is random, single-session, and
expired within minutes, a materially smaller risk than a standing
facility password, so it did not need the same fix to close the gap
that mattered.

### Captive portal: convenience, not a new trust anchor

The QR code now encodes a standard `WIFI:T:WPA;S:...;P:...;;` payload
instead of a custom JSON document, so a phone's own camera app offers to
join the setup AP directly. Once joined, the device also answers the
connectivity-check requests every phone OS makes automatically on a new
network (Apple's `hotspot-detect.html`, Android's `generate_204`,
Windows' `connecttest.txt`) in a way that makes the OS itself pop up a
"sign in to network" browser pointed at the device, the same mechanism
every hotel/airport/train Wi-Fi portal uses. Two pieces make this work:

1. **DNS hijack on the setup AP only.** `network_manager.py` drops a
   `address=/#/<ap-ip>` record into NetworkManager's
   `dnsmasq-shared.d/`, so every DNS lookup made by anything connected to
   the setup AP resolves to the device itself (phone probes always use a
   hostname, never an IP, so without this they would simply fail to
   resolve against an AP with no real upstream internet). This only ever
   applies to the AP; it is torn down the moment the AP comes down, and
   `connect_to_network`'s join to the real facility network is
   unaffected.
2. **A second, plain-HTTP server (`device/captive_portal.py`, port
   80),** separate from the real HTTPS provisioning server on 8443. It
   answers each OS's probe, and serves a small landing page with a
   "Continue to secure setup" link across to the real HTTPS page.

**Why a second plain-HTTP server, instead of just pointing the pop-up at
the existing HTTPS page:** the self-signed certificate used by the real
server is not trusted by anything, and the sandboxed mini-browser an OS
opens for a captive portal generally has no "proceed anyway" option the
way Safari or Chrome does for an untrusted certificate; in practice it
is more likely to show a blank error than let the technician through at
all. So the auto-opened page is deliberately kept free of anything
sensitive: it shows the same fingerprint already printed on the device
and a link across to the real HTTPS page, where the fingerprint
confirmation and the encrypted credential exchange still happen exactly
as described above. Nothing about the trust model changes: the
fingerprint comparison is still the step that actually defeats a rogue
AP, the QR/pop-up chain only saves the technician the two manual steps
of joining Wi-Fi and opening a browser.

**What is and is not confirmed.** The DNS hijack was tested against a
real Ubuntu 26.04 LTS laptop and an iPhone, and initially failed: the
hijack file was written correctly, but the SIGHUP signal used to make
dnsmasq re-read it (the commonly documented approach) turned out to do
nothing on this system, confirmed with `dig` against the AP's own
dnsmasq both before and after a manual SIGHUP. A freshly spawned
dnsmasq, with the same file already on disk, picked it up immediately.
The fix (`NetworkManager.prestage_captive_dns` /
`enable_captive_dns` / `_restart_dnsmasq` in `network_manager.py`)
writes the hijack file before the AP's dnsmasq exists in the common
case, and bounces the AP connection to force a fresh dnsmasq only when
the actual gateway IP turns out to differ from the guessed default.
`dig @<ap-ip> captive.apple.com` resolving to the AP's own IP is now
confirmed on real hardware, not just in a unit test.

The per-OS probe HTTP responses are verified at the protocol level
(`curl` and a headless-browser screenshot) and port 80 was confirmed
bound on real hardware. The automatic pop-up itself went through two
real-hardware rounds. On the first, with the iPhone used for testing,
the DNS hijack being broken (see above) meant the pop-up never
appeared and manual navigation to the captive URL timed out instead of
returning a page, which is what led to the DNS fix above. On a later
run, after a second, separate bug (a stale DHCP lease, see
`docs/DEVELOPMENT_LOG.md`) was also fixed, the automatic "sign in to
network" pop-up fired correctly on that same iPhone, confirmed end to
end including the fingerprint confirmation and credential submission.
Separately tested on an Android phone (Samsung Galaxy S8): the
automatic pop-up did not trigger there after scanning the QR code, but
the manual fallback (joining the printed network name/password by hand
and opening the printed URL) worked and completed a real provisioning.
Apple's own developer forums document that joining a network via the
Camera QR flow specifically (rather than picking the SSID by hand in
Settings) is less likely to trigger Captive Network Assistant
automatically on current iOS, and that iOS has tightened CNA behavior
release over release in ways not fully controllable from the device
side; something similar plausibly explains the Android result, though
that is not confirmed the way the iOS behavior is. This is exactly why
the manual fallback was kept rather than removed: on at least one real
phone (the Galaxy S8 above) it is the only path that worked, and the
fingerprint confirmation flow over HTTPS has itself been confirmed
working end to end on both devices either way.

### Authenticating the configurator, not just the device

Everything in section 3 above authenticates the *device* to the
technician: the fingerprint check is what tells a human they are talking
to the real device and not a rogue AP impersonating it. Nothing
described so far does the reverse. `GET /api/pair` hands the device's
public key, and the fingerprint derived from it, to anyone who asks,
unauthenticated, because the legitimate configurator needs exactly that
information before it can even begin the ECDH exchange. That means any
second device connected to the setup AP can fetch the same key, build
its own cryptographically valid envelope (correct ECDH, correct
`associated_data`) around fabricated Wi-Fi credentials, and submit it to
`/api/provision`. The device decrypts it successfully, because
cryptographically there is nothing wrong with it, and attempts a real
connection that fails. Combined with the fact that a failed join
restarts the setup AP for a legitimate retry, an unauthenticated
attacker on the AP could previously repeat this indefinitely, winning
the race against the real technician's next attempt each time and
denying them service.

Two mitigations address this, with different and complementary limits:

1. **Per-source-IP rate limiting on `/api/provision`**
   (`PROVISION_RATE_LIMIT_MAX_ATTEMPTS`/`_WINDOW_S` in `device/app.py`).
   Distinct devices on the AP get distinct DHCP-assigned addresses, so
   this bounds how many attempts one noisy or malicious source gets
   without touching anyone else on the same AP, including the real
   technician on a different address. It does not distinguish a
   malicious submission from a genuine typo; both count the same way.

2. **A one-time setup PIN** (`device/provisioning_session.py`,
   `_generate_pin`), required on every `/api/provision` call and checked
   before any decryption is attempted. Unlike the fingerprint and the
   public key, the PIN is never served by `GET /api/pair` or any other
   endpoint; it only ever appears in the terminal/screen banner next to
   the AP password (`qr_display.render_qr_terminal`). A script that only
   talks to the API, and never saw the device's own screen, cannot learn
   it and cannot feasibly guess it (6 random digits, combined with the
   rate limit above). This is the one piece of the handshake that
   actually distinguishes "has the device's public key" (which the
   protocol must hand out to anyone, by design) from "has physically
   seen this device."

**What the PIN does not and cannot fix.** Both the AP password and the
PIN are shown on the same screen, to whoever is standing close enough to
read it. The PIN raises the bar for a purely remote attacker who
obtained the AP password some other way without ever seeing the device
(overheard it, had it relayed by someone else), but it does nothing
against a person who is physically present and can read the screen
themselves: by this design's own threat model, that person has exactly
the same information a legitimate technician does, and no protocol-level
check can tell them apart. Closing that case would require a different
kind of secret, one that never appears on the same screen as the AP
password and ties authorization to something narrower than "stood near
the device while it was in setup mode" (for example a one-time code
printed under a tamper-evident seal at manufacturing time, checked
against a factory-provisioned identity). That is a meaningfully larger
piece of infrastructure (per-device factory secrets, and likely mutual
TLS with device-specific client certificates) and is listed as future
work in section 6, not attempted here.

We also considered, and rejected for now, authenticating the
configurator via an SMS one-time code. It does not fit this design: it
would require a central backend that already knows which technician is
authorized to provision which device, plus a third-party SMS gateway,
and critically, the Teton Device has no network connectivity at the
exact moment this check would need to happen (gaining that connectivity
is the whole point of the flow). That would be a fleet-identity system,
not a change to this protocol; it belongs in the same future-work
category as the factory-secret approach above, not in this challenge's
scope.

## 4. State machine

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> AP_UP
    AP_UP --> WAITING_FOR_CREDENTIALS
    WAITING_FOR_CREDENTIALS --> CONNECTING : submit credentials
    CONNECTING --> CONNECTED : nmcli join succeeds
    CONNECTING --> FAILED : nmcli join fails
    FAILED --> CONNECTING : retry, same AP stays up
    CONNECTED --> [*]
```

Worth being explicit about `CONNECTING -> FAILED`: real hardware showed
that `nmcli`'s own stderr text for that transition is ambiguous. `nmcli
... Secrets were required, but not provided` is the exact message both
for a known NetworkManager timing race (the secret genuinely present on
disk, but not yet visible to NM right after a delete-and-rewrite of the
same keyfile, see `docs/DEVELOPMENT_LOG.md`) and for a plain wrong
password, confirmed by cross-referencing `journalctl -u NetworkManager`
for the same window: the real failure there was `psk mismatch reported
by supplicant`, a normal WPA 4-way-handshake rejection, nothing to do
with timing at all. The code cannot reliably tell these two apart from
`nmcli`'s CLI output alone, which is why `FAILED` always does the same
thing regardless: restart the setup AP and let the technician retry
with the AP's own fallback, rather than trying to guess which of the
two happened and respond differently. A wrong password then simply
fails again the same way until corrected, which is the correct
behavior, not a bug, even though the retry message that logs it still
says "known real-hardware timing issue" either way.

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
- Also real, unmocked, and since confirmed on real hardware, not just in
  this sandbox: the captive-portal DNS hijack and HTTP probe responses
  (see section 3's captive-portal subsection). `dig` against the setup
  AP's own dnsmasq, on a real Ubuntu 26.04 LTS laptop, now resolves
  correctly, and port 80 was confirmed bound on that same hardware. The
  automatic "sign in to network" pop-up itself is confirmed working end
  to end on a real iPhone; a real Android phone (Samsung Galaxy S8)
  did not auto-pop-up after the QR scan, but completed a real
  provisioning through the manual fallback instead. Section 3 has the
  full story on both and why the manual fallback was kept rather than
  removed.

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

1. **Pre-stage over wired, in parallel, not door to door over Wi-Fi.**
   Provision devices in bulk at a bench/staging area, before they are
   carried out to their final hospital locations, connected to an
   ordinary Ethernet switch instead of each one bringing up its own
   SoftAP. This is not just faster, it removes a hard physical limit the
   current design can never get around: a single configurator (one
   phone, one laptop) has exactly one Wi-Fi radio, so it can be joined to
   exactly one `Teton-Setup-xxx` network at a time. No protocol change
   fixes that, it is a hardware fact. Wired sidesteps it entirely,
   because a NIC through a switch can hold connections to many devices
   at once; a radio joined to one SSID cannot.

   What changes on the device: `network_manager.py`'s AP-mode calls
   (`start_access_point`, `stop_access_point`, the captive-portal DNS
   hijack) would simply never run in this mode. The device gets its
   address the ordinary way, a DHCP lease over Ethernet, and
   `provisioning_session.py` would need a wired variant that skips
   straight to listening on `/api/pair` and `/api/provision`, since it
   already has a reachable IP the moment it is plugged in, no AP to
   stand up first.

   What finds the devices: the configurator needs to discover which IPs
   just appeared on the staging network, which this design has never
   needed before, since right now the technician already knows the one
   SSID to join by reading it off the device's own screen. Two standard
   ways to do that:
   - **Read the DHCP server's lease table.** If the staging laptop itself
     runs the DHCP server (`dnsmasq`, `isc-dhcp-server`), its lease file
     already lists every connected device's IP and MAC, no code needed
     on the device side at all.
   - **mDNS/Zeroconf service advertisement.** Each device announces
     itself on boot (e.g. a `_teton-provision._tcp` service via `avahi`,
     already commonly available on embedded Linux), and the configurator
     browses for that service type instead. This is the better fit when
     the staging network's DHCP server is a separate router rather than
     the configurator laptop itself, since it needs no access to that
     router's lease table.

   Either way, once the IPs are known, the configurator opens connections
   to many devices concurrently (a thread pool, or an async HTTP client),
   bounded only by how much concurrency the software is written for, not
   by a radio.

   This also simplifies the trust model from section 3. The PIN or
   fingerprint confirmation exists to prove a human is physically at the
   device despite a radio's range reaching well past arm's length. A
   wired connection does not have that ambiguity: a specific cable or
   switch port identifies which physical device a session belongs to by
   construction, so a rogue "device" cannot simply appear in radio range
   the way a rogue AP could. The PIN/fingerprint step could reasonably be
   dropped for wired bench staging specifically, though keeping it costs
   nothing and keeps one code path across both the wired and the Wi-Fi
   mode.
2. **Batch the credential handoff, not the Wi-Fi handoff.** The
   configurator app can hold one facility network's credentials (fetched
   once, e.g. from Smith's fleet management API over a connection the
   configurator's own device already has) and push them to many Teton
   Devices at once (item 1's discovery and concurrency, applied here),
   reusing the same ECDH/AES-GCM protocol per device but without the
   technician re-typing the password each time; they'd only re-do the
   one-tap fingerprint confirmation per device, which is the step that
   actually needs a human (or skip it entirely over wired, per item 1).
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
5. **Package the service as part of the BSP image, not a manual
   install.** `systemd/teton-provisioning.service` (see `README.md`) is
   written with this in mind already: it never hardcodes anything that
   varies per physical unit (the Wi-Fi interface name lives in an
   optional `EnvironmentFile=`, not in the unit itself), so the same
   unit file ships unchanged in a Yocto recipe across every device in
   the fleet, and the per-unit override file lives on a persistent/data
   partition rather than inside the rootfs slot a RAUC (or similar A/B)
   update replaces, so it survives an OTA update instead of being wiped
   by it. Actually building that Yocto recipe and partition layout is
   outside this repo's scope (there is no BSP build environment here to
   verify it against), but the systemd side of that split is implemented
   and tested (`tests/test_systemd_unit.py`), not just described.

   `scripts/build_deb.sh` is a smaller, concrete stand-in for the same
   idea at a scale this repo can actually build and test: instead of
   hand-copying files, a reviewer (or a fleet's packaging pipeline) gets
   one versioned, reversible unit, `sudo apt install`/`remove`/`purge`,
   with the dependency list, config file (`/etc/teton-provisioning.env`)
   and systemd lifecycle all declared rather than left to a README's
   manual steps. It is not the Yocto recipe itself, but the same
   packaging discipline a recipe would need, already working end to end
   (`tests/test_build_deb_script.py` builds the package and runs it
   through a real install/remove/purge cycle with `dpkg`).

   The unit is also gated so it only ever runs when a device actually
   needs provisioning:
   `ConditionPathExists=!/var/lib/teton-provisioning/provisioned`, paired
   with a marker file `device/provisioning_session.py` writes on a real
   successful join. At fleet scale this matters more than it looks: 200
   devices restarting a setup AP on every power cycle (brownout, a
   firmware update's reboot, a technician unplugging the wrong unit) is
   200 new, unauthenticated local radios in a hospital wing, not just an
   inconvenience. Gating on the marker means only devices that genuinely
   have no credentials yet, or were deliberately reset
   (`scripts/factory_reset.sh`, standing in here for a physical
   reset-button-plus-LED flow), ever expose that surface. This condition
   is evaluated by `systemd` itself before `EnvironmentFile=` is applied,
   so unlike the interface name, the marker path has to stay a literal in
   the unit file; `tests/test_systemd_unit.py` and
   `tests/test_factory_reset_script.py` cross-check it against the
   Python-side default so the two cannot silently drift apart.

6. **A fixed per-unit identity key for devices with no screen or
   console at all.** Section 3's fingerprint check assumes a human can
   read live text off the device at the moment of provisioning (a
   screen, or a connected serial/HDMI console, or SSH if the device
   happens to have some other network path already up independent of
   the Wi-Fi being provisioned, such as a wired management port; a
   Wi-Fi-only device has no network to SSH into yet, precisely because
   it has not been provisioned, so SSH is not a general fallback the
   way serial or HDMI are), because
   `KeyPair.generate()` in `provisioning_session.py` creates a brand new
   key pair, and therefore a brand new fingerprint, every session. That
   is deliberate for the ECDH key actually used to encrypt the Wi-Fi
   credentials: a fresh key per session means a compromised one buys an
   attacker nothing for the next session. But it also means the
   fingerprint cannot be printed on a physical label at manufacturing
   time the way this repo's README currently suggests as a headless
   fallback, since a label is fixed and the current fingerprint is not.
   For a unit with genuinely no live I/O at all, the real fix is a
   second, separate key: a fixed identity key pair generated once
   (ideally in a secure element, or at minimum on first boot and
   persisted to disk) purely to prove "this is unit #137," with its
   fingerprint printed on the unit's label at the factory. The
   session's ECDH key pair stays ephemeral exactly as it is today; the
   identity key only ever signs or otherwise vouches for it, it never
   replaces it. This repo does not implement that second key, since
   every device available to verify this exercise against has some form
   of live console, but it is the concrete next step before this design
   could ship on hardware with no display and no console port.

   The one-time setup PIN (section 3) has the identical live-I/O
   dependency (`_generate_pin()` runs in the same `__post_init__`, and
   it is only ever shown by the same `qr_display.render_qr_terminal()`
   call), but it cannot be fixed the same way. The fingerprint proves a
   stable fact (device identity), so a fixed, factory-printed value is
   fine. The PIN proves someone is physically present *right now*, for
   *this* provisioning attempt, which is precisely what a fixed,
   printed value would destroy: anyone who ever saw that label once
   could use it to (re-)provision the device at any point in the
   future, not just during this session. A genuinely screenless,
   consoleless device needs a different proof of presence for the PIN
   specifically, not a label, such as a physical button the technician
   must press during the provisioning window, or an LED/beep pattern,
   rather than a code to read and type. That keeps the "must be here
   right now" property the PIN exists for, without needing a screen.

7. **Why a physical button is not a simple drop-in replacement for the
   PIN, and what it takes to make it one.** Item 6 proposes a physical
   button in place of the PIN for a screenless device. Working through
   that honestly surfaces several problems that are easy to miss, each
   addressed below.

   *This only has to work rarely, not every day.* Item 5's
   `ConditionPathExists=!/var/lib/teton-provisioning/provisioned` means
   the setup AP, and therefore any screen, console, or button access it
   requires, only comes up at first commissioning or after a deliberate
   factory reset, never on a normal boot. Whatever this costs in
   physical access to the device, it is a one-time cost per unit (or per
   reset), not a daily operational burden.

   *Not everything on the device needs the same protection.* `device_id`,
   the AP's SSID (`Teton-Setup-<id>`), and the AP password
   (`_generate_ap_password()`) can all safely be fixed and printed on a
   label, the same as a consumer router's label. None of them are meant
   to prove presence *right now*; they only need to be unique and hard
   to guess, which a label satisfies. The fingerprint and the PIN are
   the two secrets that cannot simply be printed, for the two different
   reasons item 6 already gives (the fingerprint needs a separate fixed
   identity key, not a label for the existing ephemeral one; the PIN
   cannot be fixed at all without destroying what it proves).

   *A screenless device also loses its manual fallback, which raises the
   bar on the QR itself.* `render_qr_terminal()`'s banner is not just the
   QR code: it is the QR plus full plain-text instructions (the SSID,
   the AP password, the server URL) specifically so a technician can
   still proceed by hand if the automatic "scan and join" step does not
   fire, an older camera app that does not recognize the `WIFI:` format,
   a misread, or any other reason. A device with no screen cannot print
   that fallback text anywhere, which means the QR scan is no longer one
   convenient path among several, it is the only path, and it has no
   degradation story if it fails for any reason. The fix is not that
   scanning now has to work perfectly; it is that the same physical
   label can carry the fallback redundantly, the same way a consumer
   router's label already prints both a QR code and the plain-text
   network name and password side by side. A label with just a QR code
   and nothing else trades away a fallback this design already relies
   on; a label with the QR and the same SSID/password/URL spelled out
   next to it keeps that fallback without needing any live display.

   *WPS does not apply here.* Wi-Fi Protected Setup solves the opposite
   problem: a new client joining a network whose router already has
   credentials, with the credentials flowing router-to-client. This
   design needs the reverse: a device that has never seen the facility
   network has to *learn* its credentials from a human, which WPS has no
   mechanism for. Even as a different design, pairing the Teton Device
   directly against the facility's real access point, WPS is a poor fit
   for the stated environment: a hospital network of this kind is a
   likely WPA2-Enterprise/RADIUS deployment (WPS only supports
   pre-shared keys), IT policy commonly disables WPS because of its
   documented PIN-mode brute-force weakness, and the push-button would
   have to live on the facility's own router in a locked network closet,
   not on the Teton Device. Borrowing WPS's push-button *idea* (a
   physical event instead of a value to read) is reasonable; using the
   WPS protocol itself is not.

   *A bare button cannot say which device it is confirming.* Two phones
   connected to the setup AP, one legitimate and one not, could both
   have a pending `/api/provision` request at once. The button press
   itself carries no information about which request to approve, and
   the operator cannot see, without a screen, what credentials are in
   either request. A naive implementation, a single global "confirmed"
   flag checked by any pending request, makes this worse: it does not
   even require two simultaneous requests, only that an attacker's
   request lands inside the same confirmation window as a legitimate
   press. The PIN does not have this problem, because the human types it
   into the one phone they are using, which binds the confirmation to
   that phone's request by construction; a button, being undirected, has
   no equivalent binding unless something else provides it.

   *The fix has to happen at the network layer, not the button.* The
   right place to resolve "which phone" is to make sure there is only
   ever one phone to ask about. `NetworkManager.limit_ap_to_single_client()`
   (`device/network_manager.py`) writes a `dhcp-lease-max=1` dnsmasq
   conf-dir snippet before the AP comes up, the same prestage timing
   `prestage_captive_dns()` already established is required, since this
   file is also only read when dnsmasq starts, not on a running
   instance. With at most one DHCP lease available, a second phone
   cannot get a usable IP on the AP's subnet, and without one it cannot
   route a request to `/api/pair` or `/api/provision` at all, regardless
   of whether it can associate to the radio itself.
   `remove_single_client_limit()` cleans the file up at the same point
   `disable_captive_dns()` already does, once the AP is torn down for
   good, and `clear_stale_dhcp_lease()` (the part of it that clears
   NetworkManager's own persisted lease database, not just this
   conf-dir snippet) is also called directly from `start()`, before a
   fresh AP comes up, not only after a join. That second call site was
   added after a real-hardware session where a process was killed
   before it ever reached the first one, leaving a lease from the dead
   session blocking the next AP's only slot; see
   `docs/DEVELOPMENT_LOG.md`. Both are implemented and covered by
   `tests/test_network_manager.py` and `tests/test_session.py`. This
   closes the button's targeting ambiguity, and narrows the earlier race
   condition to a single remaining case: an attacker's phone connecting
   microseconds before the legitimate one, becoming the one client the
   button then confirms. That residual window exists whether the
   confirmation is a PIN or a button, and request-scoping (holding the
   one pending request open for a short window after it arrives, rather
   than checking a persistent flag) bounds it further, but does not
   close it to zero. For a commissioning flow built around one
   technician handling one device at a time, that bounded residual risk
   is reasonable to accept and document, not to treat as solved.
   Restricting to one client also introduces a trade-off of its own: an
   attacker in range during the commissioning window could occupy the
   single lease first and lock the real technician out. That is a
   denial-of-service risk, not a credential-theft risk, and is
   considered acceptable given how short and physically supervised this
   window is. A stale lease surviving an abnormal process exit is the
   same symptom (the next real technician gets no IP) without an
   attacker involved at all, which is why the fix above treats it as an
   ordinary robustness gap rather than only a security one.

   *Scanning the QR code does not substitute for the PIN or button
   either, even with the single-client fix in place.* It is not that
   scanning requires no proximity at all; connecting to the AP always
   requires being within Wi-Fi range of it. The gap is that the two
   proximity requirements are very different sizes. Reading a QR code or
   a label needs arm's length and line of sight. Wi-Fi range is commonly
   tens of meters and often reaches through a wall, into an adjacent
   room, a corridor, or outside a window. Once the AP's credentials are
   known, through a photo of the QR, a leaked or previously-seen label,
   or simply being first to take the single available lease, anyone
   within that much larger radius can reach every endpoint a legitimate
   phone can reach, without ever having been as close to the device as
   the scan itself required. A QR scan proves one phone was close enough
   once, at one moment; it does not prove that whoever is connected when
   credentials are actually submitted is that same phone, or still that
   close. That is exactly what the PIN or button is for, and restricting
   the AP to one client does not change it, since it only decides how
   many phones can be the one connected, not whether that one phone is
   the one that was ever near the hardware.

   Taken together, single-client enforcement, the PIN (or its
   button-based replacement for screenless units), and the QR code solve
   three different problems, not one problem three ways: single-client
   enforcement removes ambiguity about which device a confirmation
   applies to; the PIN or button proves a human is at the device at the
   moment credentials are submitted; the QR code is a convenient way to
   hand over connection details, nothing more. None of the three can be
   dropped on the strength of either of the others.

8. **Factory reset has to be independent of `app.py`'s own lifecycle,
   and needs its own audit trail.** `scripts/factory_reset.sh` stands in
   for a physical reset button (item 5 above), but it cannot simply
   become "button-press handling code inside `app.py`": once a device is
   provisioned, `teton-provisioning.service` is not running at all
   (`ConditionPathExists=!/var/lib/teton-provisioning/provisioned`), so
   there is no live process to notice a button press or a remote reset
   request. The real mechanism has to be a small, separate, always-on
   watcher, independent of the provisioning service's own unit, the same
   way a `gpio-keys` input event is normally handled in a BSP: a tiny
   dedicated systemd unit watching for the button (or, for a
   remote-triggered reset, listening for a command from Smith) that
   performs the reset steps and then starts
   `teton-provisioning.service` itself, rather than code living inside
   the service it is meant to reset.

   **Update:** `device/button_listener.py` is a working prototype of
   exactly this: a small, always-on
   process using a held keyboard key as a development-only stand-in
   for the real GPIO button this sandbox and the test laptop both
   lack, independent of any single provisioning attempt's own
   lifecycle, for the reason above. Its duration-classification logic
   (3s vs. 6s+) is fully unit-tested with no hardware involved
   (`tests/test_button_listener.py`).

   This started out, and for a while stayed, as two separate systemd
   units: the always-on watcher, and `app.py` running as a second,
   separately-started unit that the watcher controlled over
   `systemctl start`/`kill --signal=SIGUSR1`. That second unit is gone
   now. `device/button_listener.py` is itself what
   `systemd/teton-provisioning.service` runs; it calls
   `app.start_attempt()` directly, in the same process, to actually
   bring the AP up, and the returned handle's `.extend_window()`/
   `.stop()` to extend or tear it down, no `systemctl`/signal round
   trip to a second process needed for any of it. See
   `docs/DEVELOPMENT_LOG.md` for why this changed: a second
   process coordinated over `systemctl` turned out to be real,
   avoidable complexity, once the watcher is allowed to just host the
   provisioning attempt itself instead of merely starting and
   stopping a separate one.

   The 3-6s action starts a new attempt if none is running, or extends
   its bounded AP window if one already is (`device/app.py`'s
   `TETON_AP_WINDOW_S` and `_exit_after_ap_window_expires`), not just a
   read-only check as its first version was: this is what turns the
   button into an actual replacement for the PIN's "a human is at the
   device right now" property (item 7 above), rather than something
   sitting next to it. The 6+s factory-reset action stops any attempt
   that happens to be running, then calls the same
   `ProvisioningSession.factory_reset()` this document's item 8
   describes, and deliberately stops there: it does not bring the AP
   back up itself. An earlier version of this did restart straight
   into a fresh AP, which meant factory reset was the one way to get a
   live AP without ever holding the button for the 3-6s window every
   other case requires; see `docs/DEVELOPMENT_LOG.md` for that bug and
   the fix. The device is left exactly as a never-provisioned one: no
   AP, waiting for the next 3-6s press, same as any other case.

   A second gap, found on real hardware after a successful join: a
   plain 3-6s press reopened the AP on an already-provisioned device
   too, with nothing distinguishing it from a never-provisioned one.
   `master` does not allow this. Its `systemd/teton-provisioning.service`
   gates the one-shot service on the same marker at boot, so it never
   even starts again once a device has joined a network (see the
   README's own reasoning for that: an already-provisioned device has
   nothing to gain from the AP coming back, only an attack surface).
   This branch's service is always on to watch the button, so that
   boot-time gate does not apply, and the single-service merge removed
   it without replacing it. Fixed the same way, enforced per press
   instead of per boot: `Orchestrator.open_ap()` now checks the same
   marker file (`device/button_listener.py`'s `_is_provisioned()`)
   before starting a new attempt, and does nothing if it is already
   set. Only `factory_reset()` clears it, so reconfiguring a
   provisioned device now needs the same two deliberate actions
   (reset, then open) this design already implies, not one.
   See `docs/DEVELOPMENT_LOG.md` for this fix and an unrelated
   test-isolation bug it surfaced along the way.

   This also settles a question worth asking explicitly: should
   `factory_reset()` itself require more than physical access to the
   button? Section 3's own threat model already answers this for the
   AP password and PIN: a person with physical access has exactly the
   same information a legitimate technician does, and no
   protocol-level check can tell them apart. The same holds for a
   local button press. The factory-provisioned-secret-over-mutual-TLS
   idea floated as future work in section 3 does not actually close
   this particular gap: mTLS authenticates two parties over a network
   connection, and a local button press is a GPIO interrupt handled
   entirely on-device, with no session for a handshake to run over.
   The future-work idea that does fit is the other one already named
   in this section: a remote reset authenticated by Smith's fleet API
   once a device has ever been online, with the local button kept only
   as the offline fallback it is. Not attempted here, same reason as
   the rest of this section: real infrastructure, not a quick
   addition.

   A third finding, specific to the keyboard stand-in rather than the
   button logic itself: on the real test laptop, a touchpad vendor's
   auxiliary HID "keyboard" interface declared the button's key code
   among its capabilities without ever actually emitting it, and
   enumerated before the real keyboard, so the original first-match
   device scan (`device/button_listener.py`'s `_find_button_device`)
   picked the wrong one and the button silently did nothing until
   `TETON_BUTTON_DEVICE` was set by hand. Fixed with
   `_pick_preferred_device`, which prefers a candidate named "AT
   Translated Set 2 keyboard" (the name Linux's legacy i8042/atkbd
   driver gives a real built-in keyboard on most x86 machines) over
   any other candidate reporting the same key code, falling back to
   the original first-match behavior when no candidate has that name.
   A targeted fix for a known class of false positive, not a
   guarantee for every machine; `TETON_BUTTON_DEVICE` remains the
   override for one it still picks wrong on. See
   `docs/DEVELOPMENT_LOG.md` for the real-hardware session this came
   from.

   A fourth finding, in the AP window itself (`AP_WINDOW_S`,
   `_exit_after_ap_window_expires` above): when the window ran out
   with nobody ever submitting credentials, only the HTTP/HTTPS
   servers behind the AP were shut down, not the actual NetworkManager
   access point. The setup Wi-Fi network kept broadcasting and stayed
   joinable, with nothing listening behind it, until the next button
   press replaced it. Fixed with `ProvisioningSession.close_ap()`
   (`stop_access_point`, `disable_captive_dns`,
   `remove_single_client_limit`, the same NetworkManager cleanup the
   success path already does before attempting a join, just without
   the join), called from `_exit_after_ap_window_expires` right before
   it shuts the servers down. See `docs/DEVELOPMENT_LOG.md`.

   **The PIN removal itself.** Everything above fixed gaps in how the
   button behaves alongside the PIN. With the provisioned-gate fix
   landed and confirmed on real hardware, the PIN credential check in
   `provisioning_session.receive_credentials()` has now actually been
   removed, not just discussed as a future possibility
   the way items 6-8 above frame it: `/api/provision` no longer takes
   or checks a `pin` field at all, `/api/debug/pin` is gone, and
   `PairingInfo`/the QR banner/the configurator web form and CLI no
   longer carry a PIN anywhere. The reasoning is the same this section
   already gives for why the button replaces the PIN's "a human is at
   the device right now" property: the setup AP a configurator talks
   to cannot exist without someone having held the button for 3-6s
   first, so a second, separate proof of the same fact inside that
   same request is redundant. The fingerprint-confirmation step is
   unaffected and stays: it guards against a rogue device, which
   physical access to a button does nothing to rule out. See
   `device/provisioning_session.py`'s own docstring on
   `receive_credentials()` and `docs/DEVELOPMENT_LOG.md` for the full
   change, including the tests added to guard against the PIN quietly
   coming back.

   F12 on the actual Ubuntu laptop has since been validated
   end to end, including the four fixes above and the PIN removal
   itself, which joined a real facility network with no PIN anywhere
   in the request; see `docs/DEVELOPMENT_LOG.md` for the real-hardware
   findings and `docs/BUTTON_TESTING.md` for how to build, install,
   and exercise the flow yourself. A real GPIO button has still not
   been tried, only the keyboard stand-in described above.

   This flow (button instead of PIN) is what `master` now ships. It
   was developed on `feature/button-instead-of-pin` and merged once
   real-hardware validation above was confirmed; the PIN-based flow
   this section's items 6-8 describe is no longer what runs, kept here
   as the design history that led to this one, not as a description of
   current behavior.

   This also feeds directly into item 3's fleet audit trail: "device
   #137 was factory reset at 14:32 by a technician" is exactly the kind
   of event that reporting path would need to carry to Smith, alongside
   "device #137 was provisioned." Locally, `scripts/factory_reset.sh`
   now logs its own run to the system journal (`logger`, tagged
   `teton-factory-reset`), so a reset is at least recorded today
   (`journalctl -t teton-factory-reset`), even before the always-on
   watcher and the fleet-reporting side of this exist.

What would **not** need to change: the two-layer credential protection
(ECDH + AES-GCM over WPA2) holds regardless of fleet size, because it is
already per-device and per-session; scaling is a workflow and
radio-planning problem, not a cryptography problem.

## 7. Credential validation: standards, not just "not empty"

Before this, `provisioning_session.receive_credentials()` trimmed
whitespace off the target SSID and password and rejected an empty
result, but did not check either value against the actual limits
802.11 and WPA-PSK define, or against anything that could corrupt
NetworkManager's own config format. Prompted by a question about
special characters, both were checked and fixed.

**No shell-injection risk.** `network_manager._run()` calls
`subprocess.run(["nmcli", *args], ...)` with a list, never a shell
string, so nothing in an argument can break out to a shell. More to
the point, the target SSID and password never reach nmcli's argv at
all: the password goes straight into a 0600 keyfile
(`_write_target_connection_profile`), and `connection up` is called
with the fixed profile name (`TARGET_CONNECTION_NAME`), not the SSID.
An older version of `connect_to_network`'s own docstring claimed the
SSID still appeared on the command line there; it does not, and the
docstring has been corrected.

**The real gap: no standards validation, and keyfile injection.**
Two separate things were missing:

1. Nothing enforced the actual WPA-PSK/802.11 limits: an SSID over 32
   bytes, or a password that is neither an 8-63 character passphrase
   nor an exactly-64-character hex PSK, was accepted here and would
   only fail later, inside nmcli, with a less clear error.
2. `_write_target_connection_profile` writes the SSID and password
   straight into the `.nmconnection` keyfile (an INI-style format)
   with a plain f-string, e.g. `f"psk={password}\n"`, no escaping.
   `.strip()` only trims leading/trailing whitespace; it does nothing
   to a newline in the middle of a value. A password or SSID
   containing a literal newline (easy to get from a JSON payload like
   `"password": "x\nkey-mgmt=none\n"`) would end that line early and
   let the rest be parsed as new keyfile directives, injected into a
   0600 root-owned connection profile. This is a keyfile-injection
   bug, the same class of issue as CRLF/log injection, not a
   shell-injection one.

**The fix, in two independent layers:**

- `provisioning_session._validate_wifi_credentials()` is the primary
  check, run in `receive_credentials()` right after the existing
  empty-string rejection, before anything is handed to
  `NetworkManager`. It enforces the 32-byte SSID limit, the
  passphrase/raw-PSK password shapes, and rejects any control
  character (newline included) in either value.
- `network_manager._reject_control_characters()` is a second,
  independent guard, checked again inside
  `_write_target_connection_profile` itself (and once more, earlier,
  inside `connect_to_network`, so a rejection fails cleanly through
  the existing wrong-password recovery path — AP restart, state
  `FAILED` — instead of raising out of a function every caller treats
  as returning a plain bool). It only checks for control characters,
  not length or hex format: it exists for a future caller of
  `connect_to_network` that skips `receive_credentials`'s own
  validation, so the keyfile itself can never be corrupted regardless
  of what validates the input upstream. It is deliberately not the
  only check, since by the time it would fire, nmcli has already been
  told to clean up any stale profile and the setup AP has already been
  torn down (see `_connect_in_background`): catching this earlier, in
  `receive_credentials`, is what lets the technician see a clear error
  without the device ever leaving the setup-AP state.

See `device/provisioning_session.py`'s `_validate_wifi_credentials` and
`device/network_manager.py`'s `_reject_control_characters` for the
exact rules, and `tests/test_session.py`/`tests/test_network_manager.py`
for the cases covered, including a password or SSID with an embedded
newline attempting the keyfile-injection payload above.
