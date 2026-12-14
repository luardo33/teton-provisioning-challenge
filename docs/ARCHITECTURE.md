# Architecture

## 1. The problem, restated

A Teton Device ships with no Wi-Fi credentials. A technician who may
not be a developer has to get the facility's SSID and password onto
the device, which then joins the real network, without the two sides
ever sharing a network before and without sending credentials in the
clear over any wireless channel.

## 2. Channel choice

### Options considered

| Channel | Pros | Cons |
|---|---|---|
| **Temporary Wi-Fi access point (SoftAP) on the device** | Works with hardware every laptop/phone already has (no BLE stack, no NFC reader); the same radio later joins the real network, proving in the demo that it can do both AP and station mode; only a browser needed | Needs a Wi-Fi adapter whose Linux driver supports AP (master) mode, not just station mode; briefly takes the device's only radio out of station mode |
| **Bluetooth Low Energy (BLE) GATT** | Common in commercial IoT onboarding (ESP32, most smart-home gadgets); doesn't touch the Wi-Fi radio | Needs a BLE peripheral stack and companion app, not just a browser; Linux BLE peripheral/GATT tooling (bluez, python-dbus) is more fragile across hardware than hostapd/NetworkManager |
| **Wi-Fi Easy Connect / DPP** (Wi-Fi Alliance standard) | Industry-standard, no app needed, strong formal security proof | Still needs AP-mode driver support plus hostapd/wpa_supplicant built with DPP; too many moving parts for the time available |
| **Wired (USB cable/drive) handoff** | Sidesteps "no plaintext over the air" by definition; simplest hardware story | Doesn't scale to a technician walking a hallway provisioning devices; slower and easier to mishandle than a phone tapping a QR code |

### Decision: temporary SoftAP, app-layer encryption on top of WPA2

The device brings up a short-lived AP (`Teton-Setup-<id>`) using the
same radio it will later use to join the real network. The
technician's phone opens a web page served by the device, which asks
for the facility's SSID and password, encrypts them in the browser,
and sends them to the device, which decrypts and immediately uses
them to join.

Chosen over BLE/DPP mainly for **build risk within the time
available**: hostapd + NetworkManager (`nmcli`) are mature and already
the standard way to manage Wi-Fi on Ubuntu, so the device-side
networking code is a thin, auditable wrapper, not a new protocol
implementation. Chosen over wired because the brief frames the user
as a facilities technician, and joining Wi-Fi from a phone is
something that population already does daily, with zero install.

Trade-off accepted: the device's Wi-Fi adapter must support **AP
mode**, not just client mode. True of most built-in chipsets and
`mac80211`/`nl80211` USB dongles, but it's the one piece of
hardware-specific risk here — `README.md` shows how to check
(`iw list` → `Supported interface modes` should include `AP`).

## 3. How credentials are protected in transit

**Update:** the sequence diagram and PIN description below are design
history. `master` no longer has a PIN; a held physical button now
proves "a human is at the device right now" instead, and
`/api/provision` does not check one. Everything else — the two-layer
encryption, fingerprint check, per-IP rate limit, nmcli-argv-password
fix — is current. See `docs/DESIGN_DISCUSSION.md` item 3.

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

1. **WPA2-PSK on the temporary AP.** Fresh password per session (12
   random characters, ambiguous glyphs excluded), shown only out of
   band (device screen/QR), never transmitted. Protects against
   casual sniffing of the setup network.
2. **Application-layer encryption, independent of Wi-Fi.** The device
   generates an X25519 keypair per session and advertises its public
   key and a short fingerprint (e.g. `AB12-CD34-EF56-7890`) in the QR.
   The configurator generates its own ephemeral keypair, does ECDH,
   derives a session key via HKDF-SHA256, and encrypts the
   SSID/password with AES-256-GCM before it leaves the browser. The
   device independently derives the same key and decrypts. AES-GCM's
   auth tag catches tampering, not just eavesdropping — see
   `tests/test_crypto.py::test_tampered_ciphertext_is_rejected`.

**Why a second layer if WPA2 already encrypts the link?** The AP
password is shown to anyone standing close enough to read the
screen, so WPA2 only protects against an attacker not on the network
— not one who read the password off a photo and cloned the AP. The
fingerprint check (phone code vs. device screen) is what defeats a
rogue AP: it can clone the SSID and password but not the private key.
One glance and one tap, judged an acceptable cost for a device
handled by a trusted technician on-site, not deployed over an open
network.

**A residual risk, found and fixed:** the final join step used to run
`nmcli device wifi connect ... password ...`, briefly exposing the
password as a process argument (visible via `/proc/<pid>/cmdline` to
local root, not a remote attacker). `network_manager.py`'s
`connect_to_network()` now writes a NetworkManager connection profile
directly to `/etc/NetworkManager/system-connections/` as a `0600`
keyfile (`_write_target_connection_profile`) and only runs `nmcli
connection up`, which never puts the password on the command line.
The setup AP's own one-time password still passes through nmcli as an
argument, left as is: random, single-session, expires in minutes — a
materially smaller risk than a standing facility password.

### Captive portal: convenience, not a new trust anchor

The QR encodes a standard `WIFI:T:WPA;S:...;P:...;;` payload, so a
phone's camera app offers to join the setup AP directly. Once joined,
the device answers each OS's connectivity-check probe (Apple
`hotspot-detect.html`, Android `generate_204`, Windows
`connecttest.txt`), triggering the normal "sign in to network"
pop-up — the same mechanism hotel/airport Wi-Fi uses. Two pieces:

1. **DNS hijack on the setup AP only**: `network_manager.py` drops an
   `address=/#/<ap-ip>` record into `dnsmasq-shared.d/`, resolving
   every lookup on the setup AP to the device. Torn down when the AP
   comes down.
2. **A second plain-HTTP server** (`device/captive_portal.py`, port
   80), separate from the real HTTPS server on 8443, answers the
   probes and serves a landing page linking to the real HTTPS page.

A second HTTP server exists because the self-signed cert is
untrusted and the sandboxed captive-portal mini-browser typically has
no "proceed anyway" option. The auto-opened page carries nothing
sensitive — just the same fingerprint already on the device plus a
link onward, where the real fingerprint check and encrypted exchange
happen.

**Confirmed on real hardware** (Ubuntu 26.04 LTS laptop, iPhone,
Samsung Galaxy S8):
- DNS hijack initially failed: the hijack file was correct, but the
  SIGHUP used to make dnsmasq reread it did nothing. Fix
  (`prestage_captive_dns`/`enable_captive_dns`/`_restart_dnsmasq`):
  write the file before dnsmasq exists in the common case, and bounce
  the AP connection for a fresh dnsmasq only when the gateway IP
  differs from the guess. `dig @<ap-ip> captive.apple.com` resolving
  to the AP's own IP is now confirmed.
- Port 80 and the per-OS probe responses confirmed at the protocol
  level (`curl`, headless-browser screenshot).
- iPhone: after the DNS fix (plus a separate stale-DHCP-lease fix),
  the pop-up fired and a full provisioning completed, fingerprint
  confirmation included.
- Galaxy S8: pop-up never triggered; the manual fallback (join the
  printed network by hand, open the printed URL) completed
  provisioning instead. Apple's own developer forums note the
  Camera-QR join path is less likely to trigger Captive Network
  Assistant than picking the SSID by hand, which plausibly explains
  part of the gap, though that's not confirmed the way the iOS
  behavior is — which is why the manual fallback is kept.

### Authenticating the configurator, not just the device

The fingerprint check authenticates the *device* to the technician.
Nothing authenticates the reverse: `GET /api/pair` hands out the
device's public key and fingerprint unauthenticated, because a
legitimate configurator needs exactly that to begin ECDH. So any
second device on the setup AP could fetch the same key, build a valid
envelope around fabricated credentials, and submit it to
`/api/provision`. It decrypts fine, the join fails, and because a
failed join restarts the AP for retry, an attacker could previously
repeat this indefinitely, racing the real technician.

Two mitigations, different and complementary:

1. **Per-source-IP rate limiting** on `/api/provision`
   (`PROVISION_RATE_LIMIT_MAX_ATTEMPTS`/`_WINDOW_S` in
   `device/app.py`). Distinct DHCP addresses per device bound how many
   attempts one bad source gets, without penalizing the real
   technician on another address. Doesn't distinguish malice from a
   typo.
2. **A one-time setup PIN** (`device/provisioning_session.py`,
   `_generate_pin`), checked before decryption on every
   `/api/provision` call. Unlike the fingerprint/public key, the PIN
   is never served by any endpoint — only shown in the
   terminal/screen banner (`qr_display.render_qr_terminal`). A script
   that only talks to the API can't learn or feasibly guess it (6
   digits, plus the rate limit). It's the one proof of "physically
   seen this device," versus "has the device's public key," which is
   handed to anyone by design.

**What the PIN can't fix:** both the AP password and PIN are on the
same screen, readable by anyone standing close enough — a legitimate
technician and an attacker standing in the same spot have the same
information. Closing that needs a different secret that never shares
a screen with the AP password (e.g. a code under a tamper-evident
seal, checked against a factory identity) — larger infrastructure
(per-device factory secrets, likely mTLS), listed as future work in
section 6, not attempted here.

Also considered and rejected: SMS one-time codes — needs a central
backend that already knows which technician is authorized for which
device, plus an SMS gateway, and the device has no connectivity at
the moment this check would need to run. A fleet-identity system, not
a protocol change; same future-work category as the factory-secret
approach.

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

`CONNECTING -> FAILED` is ambiguous on real hardware: `nmcli ...
Secrets were required, but not provided` is the exact stderr text both
for a known NetworkManager timing race (the secret present on disk
but not yet visible to NM right after a delete-and-rewrite of the same
keyfile) and for a plain wrong password — confirmed by
cross-referencing `journalctl -u NetworkManager`, where the real
failure in one such window was `psk mismatch reported by supplicant`,
a normal WPA rejection unrelated to timing. The code can't reliably
tell these apart from `nmcli`'s CLI output alone, so `FAILED` always
does the same thing: restart the AP and let the technician retry,
rather than guess. A wrong password just fails again until corrected.

`device/provisioning_session.py` is the single place this logic
lives; both `device/app.py` and `tests/test_session.py` drive it the
same way, so the protocol has no dependency on Flask, hostapd, or any
I/O detail beyond `network_manager.py`'s `--simulate` switch.

One gap: `FAILED -> CONNECTING` restarts the setup AP but does not
extend the separate 300-second AP window `app.py` enforces
independently — that window only resets on a second button press, not
a retry. A retry late in the window can still be cut off by its
unrelated expiry, confirmed on real hardware. See `CLAUDE.md`'s
"Known gaps."

## 5. What was simulated vs what needs real hardware

Everything in `scripts/demo.sh` and `tests/` runs for real **except**
the two `nmcli` operations (`device wifi hotspot`, `device wifi
connect`), swapped for logging when `TETON_SIMULATE=1` (default):

- **Real, unmocked:** X25519/ECDH/HKDF/AES-GCM, the Flask HTTP/TLS
  server, QR and fingerprint generation, the full request/response
  cycle, and all state-machine transitions including failure paths
  (tampered ciphertext, wrong key, garbled request).
- **Simulated:** actually radiating a Wi-Fi AP and joining the
  facility network — this sandbox has no Wi-Fi radio.
- **Confirmed on real hardware** (not just here): the captive-portal
  DNS hijack and HTTP probe responses (section 3); `dig` against the
  setup AP's dnsmasq resolves correctly; port 80 confirmed bound; the
  pop-up confirmed end to end on a real iPhone; a real Android phone
  (Galaxy S8) completed provisioning through the manual fallback
  instead.

On real Ubuntu hardware with `TETON_SIMULATE=0`, the exact same code
path runs real `nmcli` commands. See `README.md` for the hardware
checklist.

## 6. Scaling to 200 devices, non-technical staff, one hospital wing

The current design provisions one device at a time, one technician
per phone screen. At 200 devices that breaks down:

- **Manual pairing doesn't scale in time**: even a confident 90
  seconds/device is five hours of undivided attention, every mistake
  adding a full retry.
- **200 simultaneous SoftAPs is a radio-planning problem**: 2.4GHz has
  3 non-overlapping channels; that many APs risks co-channel
  interference with the facility's own Wi-Fi and each other.
- **A shared master password/QR template breaks the per-device trust
  model**: one printed sheet covering 200 devices means losing or
  photographing it compromises all of them, not just one.

Changes needed:

1. **Pre-stage over wired, in parallel, not door to door over
   Wi-Fi.** Provision in bulk at a bench, over Ethernet, before
   carrying devices to their locations. Removes a hard limit: one
   configurator has one Wi-Fi radio, so it can join exactly one
   `Teton-Setup-xxx` at a time; no protocol change fixes that, wired
   sidesteps it. On the device, `network_manager.py`'s AP-mode calls
   (`start_access_point`, `stop_access_point`, captive-portal DNS
   hijack) simply never run; it gets a DHCP lease over Ethernet, and
   `provisioning_session.py` needs a wired variant that skips straight
   to `/api/pair`/`/api/provision`. Discovery: either the staging
   laptop reads its own DHCP lease table (`dnsmasq`,
   `isc-dhcp-server`), or devices advertise themselves via
   mDNS/Zeroconf (`_teton-provision._tcp` via `avahi`) for a separate
   router's DHCP. The configurator then opens many concurrent
   connections (thread pool or async HTTP client), bounded by
   software, not a radio. This also simplifies section 3's trust
   model: the PIN/fingerprint step exists because a radio's range
   reaches past arm's length; a specific cable/switch port identifies
   the device by construction, so the step could reasonably be
   dropped for wired bench staging, though keeping it costs nothing.
2. **Batch the credential handoff, not the Wi-Fi handoff.** The
   configurator holds one facility's credentials (e.g. fetched once
   from Smith's fleet API) and pushes them to many devices at once
   (item 1's discovery/concurrency), reusing the same ECDH/AES-GCM
   protocol per device — only the one-tap fingerprint confirmation
   repeats per device (or is skipped over wired, per item 1).
3. **A fleet-level audit trail.** At 200 devices, "did device #137
   get provisioned, with what result" needs a log, not memory. The
   existing `/api/status` and structured logging would report back to
   Smith once online, turning the technician's job into "work the
   exception list."
4. **Fail fast and loud, in a punch-list UI,** not a per-device page —
   a running tally (done/failed/pending) so a handful of bad devices
   don't get lost among 190 good ones.
5. **Package the service as part of the BSP image, not a manual
   install.** `systemd/teton-provisioning.service` already never
   hardcodes anything that varies per unit (the Wi-Fi interface name
   lives in an optional `EnvironmentFile=`), so it ships unchanged in
   a Yocto recipe, with the per-unit override file on a
   persistent/data partition so it survives an OTA update. Building
   that recipe/partition layout is out of scope, but the systemd side
   is implemented and tested (`tests/test_systemd_unit.py`).
   `scripts/build_deb.sh` is a smaller stand-in for the same idea —
   one versioned, reversible unit via `apt install`/`remove`/`purge`,
   already working end to end (`tests/test_build_deb_script.py` runs a
   real install/remove/purge cycle with `dpkg`). The unit is also
   gated to only run when provisioning is actually needed:
   `ConditionPathExists=!/var/lib/teton-provisioning/provisioned`,
   paired with a marker file `provisioning_session.py` writes on
   success — at fleet scale, 200 devices reopening a setup AP on every
   power cycle is 200 new unauthenticated radios in a hospital wing,
   not just an inconvenience. This condition is evaluated before
   `EnvironmentFile=` is applied, so the marker path stays a literal
   in the unit file; `tests/test_systemd_unit.py` and
   `tests/test_factory_reset_script.py` cross-check it against the
   Python-side default so the two can't silently drift apart.

Items 6-11 (a fixed per-unit identity key for screenless devices, why
a button isn't a simple PIN drop-in, factory reset's own lifecycle,
production-hardening gaps, Wi-Fi password rotation, LED mode
indication) aren't part of what the brief asks this writeup to cover,
so they now live in `docs/DESIGN_DISCUSSION.md`.

What would **not** need to change: the two-layer credential
protection (ECDH + AES-GCM over WPA2) holds regardless of fleet size,
since it's already per-device and per-session. Scaling is a workflow
and radio-planning problem, not a cryptography problem.

## 7. Credential validation: standards, not just "not empty"

`provisioning_session.receive_credentials()` trimmed whitespace off
the SSID/password and rejected empty results, but didn't check either
against actual 802.11/WPA-PSK limits or anything that could corrupt
NetworkManager's config format. Prompted by a question about special
characters, both were checked and fixed.

**No shell-injection risk**: `network_manager._run()` calls
`subprocess.run(["nmcli", *args], ...)` with a list, never a shell
string. The SSID/password never reach nmcli's argv at all — the
password goes straight into a `0600` keyfile
(`_write_target_connection_profile`), and `connection up` uses the
fixed profile name (`TARGET_CONNECTION_NAME`), not the SSID.

**The real gaps:**

1. No standards validation: an SSID over 32 bytes, or a password that
   is neither an 8-63 character passphrase nor an exactly-64-character
   hex PSK, was accepted and only failed later inside nmcli, with a
   less clear error.
2. Keyfile injection: `_write_target_connection_profile` wrote the
   SSID/password into the `.nmconnection` keyfile with a plain
   f-string (e.g. `f"psk={password}\n"`), no escaping. A password or
   SSID containing a literal newline (easy via a JSON payload like
   `"password": "x\nkey-mgmt=none\n"`) would end that line early and
   let the rest be parsed as new keyfile directives — injected into a
   `0600` root-owned connection profile. Same class of issue as
   CRLF/log injection, not shell injection.

**The fix, two independent layers:**

- `provisioning_session._validate_wifi_credentials()`, run in
  `receive_credentials()` right after the empty-string check, before
  anything reaches `NetworkManager`. Enforces the 32-byte SSID limit,
  the passphrase/raw-PSK password shapes, and rejects any control
  character (newline included) in either value.
- `network_manager._reject_control_characters()`, a second guard
  inside `_write_target_connection_profile` (and again inside
  `connect_to_network`, so a rejection fails cleanly through the
  existing wrong-password recovery path — AP restart, state
  `FAILED` — instead of raising out of a function every caller treats
  as returning a plain bool). Checks only control characters, not
  length or hex format, so the keyfile can't be corrupted regardless
  of what validates upstream.

See `provisioning_session.py`'s `_validate_wifi_credentials` and
`network_manager.py`'s `_reject_control_characters` for the exact
rules, and `tests/test_session.py`/`tests/test_network_manager.py`
for the covered cases, including the embedded-newline keyfile-
injection payload above.
