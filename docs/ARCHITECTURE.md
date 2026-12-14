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

**Update, see `docs/DESIGN_DISCUSSION.md` item 3:** the sequence diagram and the "Authenticating
the configurator" subsection below show the PIN as originally
designed. `master` no longer has a PIN anywhere; a held physical
button (or, pre-button, the technician's own terminal session) now
proves the same "a human is at the device right now" fact the PIN
existed for, and `/api/provision` does not take or check one. Nothing
else here changed: the two-layer encryption, the fingerprint check,
the per-IP rate limit, and the nmcli-argv-password fix below are all
exactly as current as described. Read the PIN mentions below as the
design history that led to today's flow, not as current behavior; see
`docs/DESIGN_DISCUSSION.md` item 3 for the removal itself and the reasoning.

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
run, after a second, separate bug (a stale DHCP lease) was also
fixed, the automatic "sign in to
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
same keyfile) and for a plain wrong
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

One gap this diagram does not show: `FAILED -> CONNECTING` restarts the
setup AP itself, but does not extend the separate 300-second AP window
that `app.py` enforces independently of this state machine. That
window only ever started counting at the original button press, and
is only ever pushed out by a second button press while the AP is
already up, never by a retry. A retry late enough in that window can
still be torn down by its unrelated expiry, confirmed on real
hardware. See `CLAUDE.md`'s "Known gaps" for the fix this would need.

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

Items 6-11 originally sat here: a fixed per-unit identity key for
screenless devices, why a physical button is not a simple drop-in
replacement for the PIN, factory reset's own lifecycle, production
hardening gaps (fleet management, OS/firmware integrity, regulatory
posture), what happens when the facility rotates its Wi-Fi password
after devices are already provisioned, and LED mode indication for
screenless hardware. None of that is one of the three things the
challenge brief asks this writeup to cover, so it now lives in
`docs/DESIGN_DISCUSSION.md`, kept rather than cut, since none of it was
wrong, it just did not belong in a document meant to stay brief.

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
