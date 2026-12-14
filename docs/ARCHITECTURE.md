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
| **Bluetooth Low Energy (BLE) GATT** | Very common in commercial IoT onboarding (ESP32 provisioning, most smart-home gadgets); doesn't touch the Wi-Fi radio at all | Needs a BLE peripheral stack and a companion mobile app, not just a browser; Linux BLE peripheral/GATT-server tooling (bluez, python-dbus) is more fragile across different hardware than hostapd/NetworkManager |
| **Wi-Fi Easy Connect / DPP** (the Wi-Fi Alliance's own standard for this) | Industry-standard, no app needed, strong formal security proof | Still needs AP-mode-equivalent driver support plus hostapd/wpa_supplicant built with DPP; much more moving parts to get right in the time available |
| **Wired (USB cable / USB drive) handoff** | Sidesteps "no plaintext over the air" almost by definition; simplest hardware story | Doesn't scale to a technician walking a hallway provisioning devices; a cable or drive changing hands is slower and easier to mishandle than a phone tapping a QR code |

### Decision: temporary SoftAP, credential transfer over a local HTTPS web page, encrypted a second time at the application layer

The device brings up a short-lived Wi-Fi access point of its own
(`Teton-Setup-<id>`) using the same radio it will later use to join the
real network. The technician's phone or laptop joins that temporary
network and opens a web page served directly by the device. That page
asks for the facility's SSID and password, encrypts them in the browser,
and sends them to the device, which decrypts them and immediately uses
them to join the real network.

Chosen over BLE and DPP mainly for **build risk within the time
available**: hostapd + NetworkManager (`nmcli`) are mature, well
documented, and already the standard way to manage Wi-Fi on Ubuntu, so
the device-side networking code is a thin, auditable wrapper rather than
a new protocol implementation. Chosen over a wired handoff because the
brief frames the user as a facilities technician in a hospital hallway,
and joining a Wi-Fi network from a phone is something that population
already does every day, with zero install.

The trade-off accepted: this design needs the device's Wi-Fi adapter to
support **AP mode**, not just client mode. True of most built-in
chipsets and most `mac80211`/`nl80211` USB dongles, but it is the one
piece of hardware-specific risk here; the README shows how to check for
it (`iw list` → `Supported interface modes` should include `AP`).

## 3. How credentials are protected in transit

**Update, see `docs/DESIGN_DISCUSSION.md` item 3:** the sequence diagram
and "Authenticating the configurator" below show the PIN as originally
designed. `master` no longer has a PIN; a held physical button now
proves the same "a human is at the device right now" fact the PIN
existed for, and `/api/provision` does not check one. Everything else —
the two-layer encryption, the fingerprint check, the per-IP rate limit,
the nmcli-argv-password fix below — is current as described. Read the
PIN mentions below as design history, not current behavior.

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

Two independent layers protect the credentials:

1. **WPA2-PSK on the temporary AP itself.** The AP's password is fresh
   per session (12 random characters, ambiguous glyphs excluded) and
   shown only out of band: on the device's own screen or printed QR
   code, never transmitted anywhere. A screenless device would print
   this to a local console/serial log instead. Protects against casual
   Wi-Fi sniffing of the setup network.

2. **Application-layer encryption, independent of the Wi-Fi layer.**
   - The device generates an X25519 keypair at the start of every
     session and advertises its public key and a short fingerprint
     (e.g. `AB12-CD34-EF56-7890`) in the pairing QR code.
   - The configurator generates its own ephemeral X25519 keypair,
     performs an ECDH exchange with the device's public key, and
     derives a session key via HKDF-SHA256.
   - The SSID/password payload is encrypted with AES-256-GCM under that
     session key before it leaves the browser.
   - The device independently derives the same session key and
     decrypts.

   AES-GCM's auth tag means tampering with the ciphertext, not just
   eavesdropping, is detected and rejected; see
   `tests/test_crypto.py::test_tampered_ciphertext_is_rejected`.

**Why a second layer if WPA2 already encrypts the link?** The AP
password is, by design, shown to anyone standing close enough to read
the device's screen. WPA2 protects against an attacker merely *on the
network*, not one who legitimately joined it, or is impersonating the
device's AP with a cloned SSID and a password captured from a photo of
the screen. The fingerprint check — the technician confirms the code on
their phone matches the device's — is what actually defeats a rogue AP:
an attacker can clone the SSID and password, but cannot produce the
same private key, so the fingerprint won't match.

This is a deliberate human-in-the-loop step: one glance and one tap, in
exchange for the only real defense against a man-in-the-middle on the
local channel. Judged acceptable for a device physically handled by a
trusted technician in a facility, not deployed over an open network.

**A residual risk, found and fixed:** the final join step used to run
`nmcli device wifi connect ... password ...`, passing the target
password as a process argument — briefly visible to anything reading
`/proc/<pid>/cmdline` on that host (a local root-level attacker, not a
remote one), and possibly captured by process-accounting/audit logs.
`network_manager.py`'s `connect_to_network()` now writes a
NetworkManager connection profile directly to
`/etc/NetworkManager/system-connections/` as a `0600` keyfile
(`_write_target_connection_profile`), mode set at creation, and only
runs `nmcli connection up` to bring it online — the password never
appears on that command line now, only the non-secret SSID and
interface name. The setup AP's own one-time password
(`start_access_point`) still passes through nmcli as an argument,
deliberately left as is: it's random, single-session, and expires
within minutes, a materially smaller risk than a standing facility
password.

### Captive portal: convenience, not a new trust anchor

The QR code encodes a standard `WIFI:T:WPA;S:...;P:...;;` payload, so a
phone's camera app offers to join the setup AP directly. Once joined,
the device answers the connectivity-check requests every phone OS makes
automatically (Apple's `hotspot-detect.html`, Android's `generate_204`,
Windows' `connecttest.txt`), making the OS pop up a "sign in to network"
browser — the same mechanism every hotel/airport Wi-Fi portal uses. Two
pieces make this work:

1. **DNS hijack on the setup AP only.** `network_manager.py` drops a
   `address=/#/<ap-ip>` record into NetworkManager's
   `dnsmasq-shared.d/`, so every DNS lookup on the setup AP resolves to
   the device itself. Torn down the moment the AP comes down;
   `connect_to_network`'s join to the real network is unaffected.
2. **A second, plain-HTTP server (`device/captive_portal.py`, port
   80),** separate from the real HTTPS server on 8443. It answers each
   OS's probe and serves a small landing page with a "Continue to
   secure setup" link to the real HTTPS page.

**Why a second plain-HTTP server, instead of pointing the pop-up at the
HTTPS page directly:** the self-signed certificate is untrusted, and
the sandboxed mini-browser an OS opens for a captive portal generally
has no "proceed anyway" option — in practice it would more likely show
a blank error than let the technician through. The auto-opened page is
kept free of anything sensitive: it shows the same fingerprint already
printed on the device plus a link to the real HTTPS page, where the
fingerprint confirmation and encrypted exchange happen as above.
Nothing about the trust model changes — the QR/pop-up chain only saves
the technician two manual steps.

**What is and is not confirmed.** The DNS hijack was tested on a real
Ubuntu 26.04 LTS laptop and an iPhone, and initially failed: the hijack
file was written correctly, but the SIGHUP signal used to make dnsmasq
re-read it did nothing on this system (confirmed with `dig` before and
after a manual SIGHUP). A freshly spawned dnsmasq picked it up
immediately. The fix (`NetworkManager.prestage_captive_dns` /
`enable_captive_dns` / `_restart_dnsmasq`) writes the hijack file before
the AP's dnsmasq exists in the common case, and bounces the AP
connection to force a fresh dnsmasq only when the actual gateway IP
differs from the guessed default. `dig @<ap-ip> captive.apple.com`
resolving to the AP's own IP is confirmed on real hardware.

The per-OS probe HTTP responses are verified at the protocol level
(`curl`, a headless-browser screenshot), and port 80 was confirmed
bound on real hardware. The automatic pop-up went through two
real-hardware rounds. First, with the DNS hijack still broken, the
pop-up never appeared and manual navigation to the captive URL timed
out — which led to the DNS fix above. After that fix (and a separate
stale-DHCP-lease fix), the pop-up fired correctly on the same iPhone,
confirmed end to end including fingerprint confirmation and credential
submission. On an Android phone (Samsung Galaxy S8), the pop-up did not
trigger, but the manual fallback (join the printed network by hand,
open the printed URL) completed a real provisioning. Apple's own
developer forums note that joining via the Camera QR flow specifically
is less likely to trigger Captive Network Assistant than picking the
SSID by hand, and that iOS has tightened CNA behavior release over
release; something similar plausibly explains the Android result,
though that's not confirmed the way the iOS behavior is. This is why
the manual fallback was kept: on the Galaxy S8 it's the only path that
worked, and the fingerprint-confirmation flow over HTTPS is confirmed
working end to end on both devices either way.

### Authenticating the configurator, not just the device

Everything above authenticates the *device* to the technician — the
fingerprint check tells a human they're talking to the real device, not
a rogue AP. Nothing described so far does the reverse. `GET /api/pair`
hands the device's public key and fingerprint to anyone who asks,
unauthenticated, because the legitimate configurator needs exactly that
before it can begin the ECDH exchange. So any second device on the
setup AP can fetch the same key, build its own cryptographically valid
envelope around fabricated credentials, and submit it to
`/api/provision`. The device decrypts it successfully (nothing is
cryptographically wrong with it) and attempts a real connection that
fails. Since a failed join restarts the setup AP for a legitimate
retry, an unauthenticated attacker could previously repeat this
indefinitely, winning the race against the real technician each time.

Two mitigations, with different and complementary limits:

1. **Per-source-IP rate limiting on `/api/provision`**
   (`PROVISION_RATE_LIMIT_MAX_ATTEMPTS`/`_WINDOW_S` in `device/app.py`).
   Distinct devices on the AP get distinct DHCP addresses, so this
   bounds how many attempts one bad source gets without touching the
   real technician on a different address. Does not distinguish a
   malicious submission from a genuine typo; both count the same.

2. **A one-time setup PIN** (`device/provisioning_session.py`,
   `_generate_pin`), required on every `/api/provision` call and
   checked before decryption. Unlike the fingerprint and public key,
   the PIN is never served by any endpoint — it only appears in the
   terminal/screen banner next to the AP password
   (`qr_display.render_qr_terminal`). A script that only talks to the
   API cannot learn it and cannot feasibly guess it (6 random digits,
   plus the rate limit above). This is the one piece of the handshake
   that distinguishes "has the device's public key" (handed out to
   anyone, by design) from "has physically seen this device."

**What the PIN does not and cannot fix.** Both the AP password and the
PIN are shown on the same screen, to whoever is standing close enough
to read it. The PIN raises the bar for a purely remote attacker who
obtained the AP password some other way, but does nothing against
someone physically present who can read the screen themselves: by this
threat model, that person has exactly the same information a
legitimate technician does. Closing that case needs a different kind
of secret — one that never appears on the same screen as the AP
password (e.g. a code under a tamper-evident seal, checked against a
factory-provisioned identity). That's meaningfully larger
infrastructure (per-device factory secrets, likely mutual TLS), listed
as future work in section 6, not attempted here.

Also considered and rejected: authenticating the configurator via an
SMS one-time code. Doesn't fit — it needs a central backend that
already knows which technician is authorized for which device, plus a
third-party SMS gateway, and the Teton Device has no network
connectivity at the exact moment this check would need to happen
(gaining that connectivity is the whole point). That's a fleet-identity
system, not a protocol change; same future-work category as the
factory-secret approach, not this challenge's scope.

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

`CONNECTING -> FAILED` is worth being explicit about: real hardware
showed `nmcli`'s stderr text for that transition is ambiguous. `nmcli
... Secrets were required, but not provided` is the exact message both
for a known NetworkManager timing race (the secret genuinely present on
disk, not yet visible to NM right after a delete-and-rewrite of the
same keyfile) and for a plain wrong password — confirmed by
cross-referencing `journalctl -u NetworkManager` for the same window:
the real failure there was `psk mismatch reported by supplicant`, a
normal WPA rejection, nothing to do with timing. The code cannot
reliably tell these apart from `nmcli`'s CLI output alone, so `FAILED`
always does the same thing: restart the setup AP and let the
technician retry, rather than guessing which happened. A wrong password
then simply fails again until corrected — correct behavior, not a bug.

`device/provisioning_session.py` is the single place this logic lives;
both the Flask server (`device/app.py`) and the automated tests
(`tests/test_session.py`) drive it the same way, so the protocol logic
has no dependency on Flask, hostapd, or any I/O detail beyond
`network_manager.py`'s `--simulate` switch.

One gap this diagram doesn't show: `FAILED -> CONNECTING` restarts the
setup AP, but does not extend the separate 300-second AP window `app.py`
enforces independently. That window only starts counting at the
original button press, and is only pushed out by a second button press
while the AP is already up, never by a retry. A retry late enough in
that window can still be torn down by its unrelated expiry, confirmed
on real hardware. See `CLAUDE.md`'s "Known gaps" for the fix this needs.

## 5. What was simulated vs what needs real hardware

Everything in `scripts/demo.sh` and `tests/` runs for real **except**
the two `nmcli` operations (`device wifi hotspot`, `device wifi
connect`), swapped for logging statements when `TETON_SIMULATE=1` (the
default):

- **Real, unmocked:** X25519 key generation, ECDH, HKDF, AES-GCM
  encrypt/decrypt, the Flask HTTP/TLS server, QR code and fingerprint
  generation, the full request/response cycle, and the state machine's
  transitions including failure paths (tampered ciphertext, wrong key,
  garbled request).
- **Simulated:** actually radiating a Wi-Fi AP and actually joining the
  hospital network — this sandbox has no Wi-Fi radio.
- **Also real, confirmed on real hardware, not just in this sandbox:**
  the captive-portal DNS hijack and HTTP probe responses (section 3).
  `dig` against the setup AP's own dnsmasq, on a real Ubuntu 26.04 LTS
  laptop, resolves correctly; port 80 was confirmed bound. The
  automatic pop-up is confirmed end to end on a real iPhone; a real
  Android phone (Samsung Galaxy S8) did not auto-pop-up but completed
  provisioning through the manual fallback. Section 3 has the full
  story on both.

On real Ubuntu hardware with `TETON_SIMULATE=0`, the exact same code
path runs, calling real `nmcli` commands. See `README.md` for the
hardware checklist and how to verify AP-mode support.

## 6. Scaling to 200 devices, non-technical staff, one hospital wing

The current design provisions one device at a time, with one
technician watching one phone screen per device. At 200 devices that
doesn't scale, for a few concrete reasons:

- **Sequential, manual pairing doesn't scale in time.** Even at a
  confident 90 seconds per device (join AP, scan QR, type one
  password, confirm fingerprint, wait for the join), 200 devices is
  five hours of one person's undivided attention, every mistake adding
  a full retry cycle.
- **200 simultaneous SoftAPs in one wing is a radio-planning problem,
  not just a software one.** 2.4GHz has 3 non-overlapping channels;
  that many APs in close proximity, even brought up one at a time,
  risks co-channel interference with the facility's own Wi-Fi and with
  each other.
- **A single shared "master" configurator password or QR template
  breaks the per-device trust model** this design relies on: one
  printed sheet of AP passwords covering all 200 devices means losing
  or photographing it compromises all of them, not just one.

Changes that would be needed:

1. **Pre-stage over wired, in parallel, not door to door over Wi-Fi.**
   Provision devices in bulk at a bench/staging area, connected to an
   ordinary Ethernet switch, before carrying them to their final
   locations. This removes a hard physical limit the current design
   can never get around: one configurator has exactly one Wi-Fi radio,
   so it can join exactly one `Teton-Setup-xxx` network at a time. No
   protocol change fixes that — wired sidesteps it, because a NIC
   through a switch can hold connections to many devices at once.

   What changes on the device: `network_manager.py`'s AP-mode calls
   (`start_access_point`, `stop_access_point`, the captive-portal DNS
   hijack) simply never run. The device gets a DHCP lease over
   Ethernet, and `provisioning_session.py` needs a wired variant that
   skips straight to listening on `/api/pair` and `/api/provision`.

   What finds the devices: the configurator needs to discover which IPs
   just appeared, since right now the technician reads the one SSID to
   join off the device's own screen. Two standard ways:
   - **Read the DHCP server's lease table**, if the staging laptop
     itself runs it (`dnsmasq`, `isc-dhcp-server`) — no device-side
     code needed.
   - **mDNS/Zeroconf service advertisement**: each device announces
     itself on boot (e.g. `_teton-provision._tcp` via `avahi`), and the
     configurator browses for that service type. Better when the
     staging network's DHCP server is a separate router.

   Either way, the configurator then opens connections to many devices
   concurrently (a thread pool, or an async HTTP client), bounded by
   the software, not a radio.

   This also simplifies the trust model from section 3: the PIN/
   fingerprint step exists to prove a human is physically at the
   device despite a radio's range reaching past arm's length. A wired
   connection doesn't have that ambiguity — a specific cable or switch
   port identifies the physical device by construction. The step could
   reasonably be dropped for wired bench staging specifically, though
   keeping it costs nothing and keeps one code path across both modes.
2. **Batch the credential handoff, not the Wi-Fi handoff.** The
   configurator app can hold one facility network's credentials
   (fetched once, e.g. from Smith's fleet management API) and push
   them to many Teton Devices at once (item 1's discovery and
   concurrency), reusing the same ECDH/AES-GCM protocol per device
   without re-typing the password each time — only the one-tap
   fingerprint confirmation repeats per device (or is skipped
   entirely over wired, per item 1).
3. **A fleet-level audit trail.** At 200 devices, "did device #137 ever
   get provisioned, and with what result" needs a log, not memory. The
   device's `/api/status` and structured logging (already present)
   would need to report back to Smith once on the real network, so the
   technician's job becomes "work the exception list."
4. **Fail fast and loud, in a UI built for a punch list, not a single
   device.** A running tally (done / failed / pending), not a
   per-device page, so a handful of bad devices don't get lost among
   190 good ones.
5. **Package the service as part of the BSP image, not a manual
   install.** `systemd/teton-provisioning.service` already never
   hardcodes anything that varies per unit (the Wi-Fi interface name
   lives in an optional `EnvironmentFile=`), so the same unit file
   ships unchanged in a Yocto recipe, with the per-unit override file
   on a persistent/data partition so it survives an OTA update instead
   of being wiped by it. Building that Yocto recipe and partition
   layout is outside this repo's scope, but the systemd side is
   implemented and tested (`tests/test_systemd_unit.py`).

   `scripts/build_deb.sh` is a smaller, concrete stand-in for the same
   idea: one versioned, reversible unit, `sudo apt
   install`/`remove`/`purge`, with the dependency list, config file,
   and systemd lifecycle all declared rather than left to manual
   README steps. Not the Yocto recipe itself, but the same packaging
   discipline, already working end to end (`tests/test_build_deb_script.py`
   runs a real install/remove/purge cycle with `dpkg`).

   The unit is also gated so it only runs when a device actually needs
   provisioning:
   `ConditionPathExists=!/var/lib/teton-provisioning/provisioned`,
   paired with a marker file `device/provisioning_session.py` writes on
   a real successful join. At fleet scale this matters: 200 devices
   restarting a setup AP on every power cycle is 200 new,
   unauthenticated local radios in a hospital wing, not just an
   inconvenience. Gating on the marker means only devices that
   genuinely have no credentials yet, or were deliberately reset
   (`scripts/factory_reset.sh`), ever expose that surface. This
   condition is evaluated by `systemd` before `EnvironmentFile=` is
   applied, so the marker path has to stay a literal in the unit file;
   `tests/test_systemd_unit.py` and `tests/test_factory_reset_script.py`
   cross-check it against the Python-side default so the two cannot
   silently drift apart.

Items 6-11 originally sat here: a fixed per-unit identity key for
screenless devices, why a physical button isn't a simple drop-in
replacement for the PIN, factory reset's own lifecycle, production
hardening gaps, Wi-Fi password rotation, and LED mode indication. None
of that is one of the three things the brief asks this writeup to
cover, so it now lives in `docs/DESIGN_DISCUSSION.md`.

What would **not** need to change: the two-layer credential protection
(ECDH + AES-GCM over WPA2) holds regardless of fleet size, since it's
already per-device and per-session. Scaling is a workflow and
radio-planning problem, not a cryptography problem.

## 7. Credential validation: standards, not just "not empty"

Before this, `provisioning_session.receive_credentials()` trimmed
whitespace off the target SSID and password and rejected an empty
result, but didn't check either value against the actual limits 802.11
and WPA-PSK define, or against anything that could corrupt
NetworkManager's own config format. Prompted by a question about
special characters, both were checked and fixed.

**No shell-injection risk.** `network_manager._run()` calls
`subprocess.run(["nmcli", *args], ...)` with a list, never a shell
string, so nothing in an argument can break out to a shell. The target
SSID and password never reach nmcli's argv at all: the password goes
straight into a 0600 keyfile (`_write_target_connection_profile`), and
`connection up` is called with the fixed profile name
(`TARGET_CONNECTION_NAME`), not the SSID. An older docstring claimed
the SSID still appeared on the command line; it does not, and the
docstring is corrected.

**The real gap: no standards validation, and keyfile injection.** Two
things were missing:

1. Nothing enforced the actual WPA-PSK/802.11 limits: an SSID over 32
   bytes, or a password that is neither an 8-63 character passphrase
   nor an exactly-64-character hex PSK, was accepted and would only
   fail later, inside nmcli, with a less clear error.
2. `_write_target_connection_profile` writes the SSID and password
   straight into the `.nmconnection` keyfile with a plain f-string,
   e.g. `f"psk={password}\n"`, no escaping. `.strip()` only trims
   leading/trailing whitespace, not a newline mid-value. A password or
   SSID containing a literal newline (easy to get from a JSON payload
   like `"password": "x\nkey-mgmt=none\n"`) would end that line early
   and let the rest be parsed as new keyfile directives, injected into
   a 0600 root-owned connection profile. Keyfile injection, the same
   class of issue as CRLF/log injection, not shell injection.

**The fix, in two independent layers:**

- `provisioning_session._validate_wifi_credentials()` is the primary
  check, run in `receive_credentials()` right after the existing
  empty-string rejection, before anything reaches `NetworkManager`. It
  enforces the 32-byte SSID limit, the passphrase/raw-PSK password
  shapes, and rejects any control character (newline included) in
  either value.
- `network_manager._reject_control_characters()` is a second,
  independent guard inside `_write_target_connection_profile` (and
  again inside `connect_to_network`, so a rejection fails cleanly
  through the existing wrong-password recovery path — AP restart,
  state `FAILED` — instead of raising out of a function every caller
  treats as returning a plain bool). It only checks control
  characters, not length or hex format: it exists for a future caller
  of `connect_to_network` that skips `receive_credentials`'s own
  validation, so the keyfile can never be corrupted regardless of
  what validates the input upstream. Catching this earlier, in
  `receive_credentials`, is what lets the technician see a clear error
  without the device ever leaving the setup-AP state.

See `device/provisioning_session.py`'s `_validate_wifi_credentials` and
`device/network_manager.py`'s `_reject_control_characters` for the
exact rules, and `tests/test_session.py`/`tests/test_network_manager.py`
for the cases covered, including a password or SSID with an embedded
newline attempting the keyfile-injection payload above.
