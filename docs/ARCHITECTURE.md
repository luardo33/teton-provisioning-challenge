# Architecture

Three things the brief asks for directly: which channel credentials
travel over (section 2), how they're protected once they do (section
3), and what changes at 200 devices (section 6). Section 4 is the
state machine behind section 3, section 5 says what's actually been
run on real hardware versus simulated, and section 7 is a validation
gap found along the way. `docs/FUTURE_WORK.md` picks up everything
past the brief's three questions.

## At a glance

- **The pitch:** a phone and a button provision a screenless-adjacent
  device onto the real Wi-Fi network — no app to install, no PIN, and
  credentials are encrypted a second time independent of WPA2.
- **Channel (section 2):** a temporary SoftAP on the device itself,
  chosen over BLE/DPP/wired for build risk within the time available,
  and because joining Wi-Fi from a phone needs no install.
- **Protection (section 3):** WPA2 covers the radio link; a second,
  independent layer — X25519 + HKDF-SHA256 + AES-256-GCM, fresh per
  session — covers the credentials payload itself, so defeating WPA2
  alone still isn't enough to read them.
- **Presence, not a PIN (sections 3-4):** a 3-6s button hold proves
  someone is touching the device right now. A PIN shown on the same
  screen as the AP password would only be a second thing to read off
  that screen, not a different kind of proof.
- **Three gaps, honestly open, roughly in the order they come up:**
  1. the button proves presence, not that the specific sender of the
     credentials is that same person, once the AP is open (section 3);
  2. the AP window and the retry logic don't coordinate — confirmed on
     real hardware (section 4);
  3. scaling to 200 devices is analysis here, not a built system —
     what's real and what's still a sketch (section 6).
- **Not attempted, and said so rather than skipped quietly:**
  per-device factory identity, a secure element, EAP-TLS/RADIUS,
  secure boot — all in `docs/FUTURE_WORK.md`.

## 1. The problem, restated

A Teton Device ships with no Wi-Fi credentials. A technician who may
not be a developer has to get the facility's SSID and password onto
the device, which then joins the real network, without the two sides
ever sharing a network before and without sending credentials in the
clear over any wireless channel.

## 2. Channel choice

| Channel | Pros | Cons |
|---|---|---|
| **Temporary Wi-Fi AP (SoftAP) on the device** — chosen | No extra hardware (no BLE stack, no NFC reader); same radio later joins the real network; only a browser needed | Needs a Wi-Fi adapter whose driver supports AP (master) mode; briefly takes the radio out of station mode |
| **Bluetooth Low Energy (BLE) GATT** | Common in commercial IoT onboarding (ESP32, smart-home); doesn't touch the Wi-Fi radio | Needs a BLE peripheral stack and companion app; Linux BLE peripheral tooling is more fragile than hostapd/NetworkManager |
| **Wi-Fi Easy Connect / DPP** | Industry-standard, no app needed, strong formal security proof | Still needs AP-mode driver support plus hostapd/wpa_supplicant built with DPP; too many moving parts for the time available |
| **Wired (USB cable/drive) handoff** | Sidesteps "no plaintext over the air" by definition; simplest hardware story | Doesn't scale to a technician walking a hallway; slower and easier to mishandle than a phone tapping a QR code |

**Decision:** temporary SoftAP (`Teton-Setup-<id>`), app-layer
encryption on top of WPA2. The phone opens a web page served by the
device, which encrypts the SSID/password in the browser before
sending; the device decrypts and joins.

- Chosen over BLE/DPP for **build risk within the time available**:
  hostapd + NetworkManager (`nmcli`) are mature and already the
  standard way to manage Wi-Fi on Ubuntu — a thin, auditable wrapper,
  not a new protocol implementation.
- Chosen over wired because the brief frames the user as a facilities
  technician, and joining Wi-Fi from a phone is something that
  population already does daily, with zero install.
- **Trade-off accepted:** the device's Wi-Fi adapter must support **AP
  mode**, not just client mode. True of most built-in chipsets and
  `mac80211`/`nl80211` USB dongles, but it's the one piece of
  hardware-specific risk here — `README.md` shows how to check
  (`iw list` → `Supported interface modes` should include `AP`).

## 3. How credentials are protected in transit

WPA2 on the setup AP protects the radio link; everything below is a
second, independent layer on top of it, so the credentials stay
unreadable even to someone who defeats WPA2 itself.

```mermaid
sequenceDiagram
    participant T as Technician
    participant C as Configurator (phone/laptop)
    participant D as Teton Device

    T->>D: Hold the setup button 3-6s
    D->>D: Open temporary AP, generate X25519 keypair + fingerprint
    D->>T: Show QR code + fingerprint on screen
    T->>C: Scan QR code
    C->>D: Join temporary AP (WPA2-PSK, one-time password)
    C->>D: GET /api/pair
    D-->>C: Device public key + fingerprint
    T->>T: Confirm fingerprint matches the device's own screen
    C->>C: Ephemeral X25519 keypair, ECDH, HKDF-SHA256 session key
    C->>C: Encrypt {SSID, password} with AES-256-GCM
    C->>D: POST /api/provision (encrypted payload)
    D->>D: Derive same session key, decrypt, verify auth tag
    D->>D: nmcli: join the real facility network
    D-->>C: Status: CONNECTED (or FAILED, retry allowed)
```

Two independent layers, each defeating a different attacker:

| Layer | Mechanism | Defeats | Doesn't defeat |
|---|---|---|---|
| **WPA2-PSK on the temporary AP** | Fresh 12-char password per session, shown only out of band (device screen/QR), never transmitted | Casual sniffing of the setup network | A rogue AP cloned from a photo of the screen |
| **App-layer encryption** (X25519 ECDH → HKDF-SHA256 → AES-256-GCM, fresh keypair per session) | Device advertises its public key + a short fingerprint (e.g. `AB12-CD34-EF56-7890`) in the QR; configurator does ECDH, encrypts in the browser | A rogue AP: it can clone the SSID/password but not the private key behind the fingerprint. Auth tag also catches tampering, not just eavesdropping (`tests/test_crypto.py::test_tampered_ciphertext_is_rejected`) | Someone who reads the AP password *and* can fake the fingerprint — not possible without the device's private key |

The fingerprint check (technician compares the phone's code to the
device's screen) is the actual trust anchor — one glance and one tap,
judged an acceptable cost for a device handled by a trusted technician
on-site, not deployed over an open network.

**Password handling on join:** `network_manager.py`'s
`connect_to_network()` writes a NetworkManager connection profile
directly to `/etc/NetworkManager/system-connections/` as a `0600`
keyfile (`_write_target_connection_profile`) and runs `nmcli
connection up`, which never puts the facility password on the command
line — unlike `nmcli device wifi connect ... password ...`, which
would expose it as a process argument, visible via `/proc/<pid>/cmdline`
to local root (not a remote attacker). The setup AP's own one-time
password still passes through nmcli as an argument: random,
single-session, expires in minutes — a materially smaller risk than a
standing facility password, so left as is.

### Captive portal: convenience, not a new trust anchor

The QR encodes a standard `WIFI:T:WPA;S:...;P:...;;` payload, so a
phone's camera app offers to join the setup AP directly. Once joined,
two pieces trigger the normal "sign in to network" pop-up (the same
mechanism hotel/airport Wi-Fi uses):

- **DNS hijack on the setup AP only**: `network_manager.py` drops an
  `address=/#/<ap-ip>` record into `dnsmasq-shared.d/`, resolving
  every lookup on the setup AP to the device. Torn down when the AP
  comes down.
- **A second plain-HTTP server** (`device/captive_portal.py`, port 80,
  separate from the real HTTPS server on 8443) answers each OS's
  connectivity-check probe (Apple `hotspot-detect.html`, Android
  `generate_204`, Windows `connecttest.txt`) and serves a landing page
  linking to the real HTTPS page. Needed because the self-signed cert
  is untrusted and the sandboxed captive-portal mini-browser typically
  has no "proceed anyway" option. The auto-opened page carries nothing
  sensitive — just the fingerprint already on the device, plus a link
  onward to the real fingerprint check and encrypted exchange.

**Confirmed on real hardware** (Ubuntu 26.04 LTS laptop, iPhone,
Samsung Galaxy S8):

- The DNS hijack and captive-portal probe responses work end to end:
  `prestage_captive_dns`/`enable_captive_dns` write the hijack record
  before dnsmasq starts, and `_restart_dnsmasq` only bounces the AP
  connection when the gateway IP differs from the one assumed —
  `dig @<ap-ip> captive.apple.com` resolves correctly. Port 80 and the
  per-OS probe responses are confirmed at the protocol level (`curl`,
  headless-browser screenshot).
- **iPhone**: pop-up fires, full provisioning completes end to end.
- **Galaxy S8**: pop-up doesn't trigger; the manual fallback (join the
  printed network, open the printed URL) completes provisioning
  instead. Apple's developer forums note the Camera-QR join path is
  less likely to trigger Captive Network Assistant than picking the
  SSID by hand, which is why the manual fallback is kept regardless.

### Authenticating the configurator, not just the device

The fingerprint check authenticates the *device* to the technician.
Nothing authenticates the reverse: `GET /api/pair` hands out the
device's public key unauthenticated (a legitimate configurator needs
it to begin ECDH), so a second device on the setup AP could build a
valid encrypted envelope around fabricated credentials. It decrypts
fine, the join fails, and a failed join restarts the AP for retry —
without a limit, an attacker could repeat this indefinitely, racing
the technician.

Two mitigations, different and complementary:

1. **Per-source-IP rate limiting** on `/api/provision`
   (`PROVISION_RATE_LIMIT_MAX_ATTEMPTS`/`_WINDOW_S` in
   `device/app.py`). Distinct DHCP addresses per device bound how many
   attempts one bad source gets. Doesn't distinguish malice from a typo.
2. **The button hold itself** (`device/button_listener.py`): the setup
   AP doesn't exist until someone holds the device's physical button
   3-6s, which requires touching the device, not just standing near
   it. It's a one-time gate, not a per-request check, though: once the
   AP is open, anyone who joins within the window (default 300s,
   `AP_WINDOW_S` in `device/app.py`) can call `/api/provision`, same as
   the legitimate technician.

**What the button can't fix:** the AP password and fingerprint are
still shown on an unlocked screen, readable by anyone standing close
enough while the window is open — a legitimate technician and a
bystander who walks up a moment later have the same information for
that window. Closing that needs a secret that never appears on a
shared screen (e.g. a code under a tamper-evident seal, checked
against a factory identity) — larger infrastructure (per-device
factory secrets, likely mTLS), listed as future work in section 6, not
attempted here.

Also considered and rejected: SMS one-time codes — needs a central
backend that already knows which technician is authorized for which
device, plus an SMS gateway, and the device has no connectivity at the
moment this check would need to run. A fleet-identity system, not a
protocol change; same future-work category as the factory-secret
approach.

## 4. State machine

`provisioning_session.py` runs the session itself through these
states, independent of Flask or NetworkManager:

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

- `CONNECTING -> FAILED` is ambiguous on real hardware: `nmcli`'s
  `Secrets were required, but not provided` is the exact stderr text
  both for a known NetworkManager timing race (the secret present on
  disk but not yet visible to NM right after a delete-and-rewrite of
  the same keyfile) and for a plain wrong password — confirmed by
  cross-referencing `journalctl -u NetworkManager`, where the real
  failure in one such window was `psk mismatch reported by
  supplicant`, unrelated to timing. The code can't tell these apart
  from `nmcli`'s CLI output alone, so `FAILED` always does the same
  thing: restart the AP and let the technician retry. A wrong password
  just fails again until corrected.
- `device/provisioning_session.py` is the single place this logic
  lives; both `device/app.py` and `tests/test_session.py` drive it the
  same way, so the protocol has no dependency on Flask, hostapd, or
  any I/O detail beyond `network_manager.py`'s `--simulate` switch.
- **One gap:** `FAILED -> CONNECTING` restarts the setup AP but does
  not extend the separate 300-second AP window `app.py` enforces
  independently — that window only resets on a second button press,
  not a retry. A retry late in the window can still be cut off by its
  unrelated expiry, confirmed on real hardware. See `CLAUDE.md`'s
  "Known gaps."
- **Entering `AP_UP`, and leaving it again on factory reset:** this
  diagram starts once the setup AP is already open. Getting there (and
  tearing a provisioned device back down to unprovisioned) is handled
  by `device/button_listener.py`, an always-on watcher that runs
  separately from `app.py`. `teton-provisioning.service` itself runs
  `button_listener.py`, deliberately with no `ConditionPathExists`
  gating it to unprovisioned devices only — an earlier version of the
  unit had that gate, but then an already-provisioned device would
  have no live process left to notice a 6+s factory-reset hold, the
  only way back into setup mode (`tests/test_systemd_unit.py` asserts
  the gate stays off). It calls into `app.py`'s own functions
  in-process rather than shelling out to `systemctl`, so there's only
  one running service, not two coordinating over a signal. A 3-6s hold enters `AP_UP` (or
  extends the window if one is already open), but only when the device
  isn't yet provisioned (`Orchestrator.open_ap()` checks
  `_is_provisioned()` first); a 6+s hold factory-resets and returns to
  unprovisioned, tearing down the actual access point via
  `ProvisioningSession.close_ap()`, not just the HTTP/HTTPS servers
  behind it. `_pick_preferred_device` selects the real keyboard by
  name, since a touchpad's auxiliary HID interface can falsely claim
  the same key code; `TETON_BUTTON_DEVICE` remains a manual override.
- **Only one configurator can reach the device at a time:**
  `NetworkManager.limit_ap_to_single_client()` writes a
  `dhcp-lease-max=1` dnsmasq snippet before the AP comes up, so at most
  one device can hold a usable IP on the setup AP at once. This is DHCP-
  layer enforcement, not Wi-Fi-layer: a second phone can still associate
  to the radio itself (`wpa_supplicant`'s AP mode, which is what
  `nmcli device wifi hotspot` actually drives here, not `hostapd` —
  neither it nor NetworkManager's own connection schema exposes a
  station-limit setting), but without a lease it has no route to
  `/api/pair` or `/api/provision` either way. `clear_stale_dhcp_lease()`
  runs before every fresh AP to close a gap where a killed process
  left a stale lease blocking the next one. Residual, accepted risk: a
  second phone associating and winning the DHCP race microseconds
  before the legitimate one — denial-of-service, not credential theft.
  Closing it at the Wi-Fi layer itself needs `hostapd` in place of
  `nmcli`'s hotspot, scoped in `docs/FUTURE_WORK.md` item 6; not done
  here since it would replace the one mechanism proven on real
  hardware, untested against the target Wi-Fi chipset.
  This, the button hold, and the QR code each solve a different
  problem (which device a request belongs to, that a human is present
  right now, and a convenient handover), so none of the three
  substitutes for another.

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
  DNS hijack and HTTP probe responses (section 3); port 80 confirmed
  bound; the pop-up confirmed end to end on a real iPhone; a real
  Android phone (Galaxy S8) completed provisioning through the manual
  fallback instead.

On real Ubuntu hardware with `TETON_SIMULATE=0`, the exact same code
path runs real `nmcli` commands. See `README.md` for the hardware
checklist.

## 6. Scaling to 200 devices, non-technical staff, one hospital wing

The current design provisions one device at a time, one technician per
phone screen. At 200 devices that breaks down:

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

| # | Change | Why / how |
|---|---|---|
| 1 | **Pre-stage over wired, in parallel**, not door to door over Wi-Fi | One configurator has one Wi-Fi radio, so only one `Teton-Setup-xxx` at a time; wired removes that limit. Device-side: `network_manager.py`'s AP-mode calls never run, gets a DHCP lease over Ethernet instead; discovery via the staging laptop's own DHCP lease table or mDNS/Zeroconf (`_teton-provision._tcp` via `avahi`). Doesn't simplify section 3's trust model: a switch port only proves you're plugged into *some* device, not which cryptographic identity is on the other end, so the fingerprint check (or `docs/FUTURE_WORK.md` item 1's identity key, once it exists) still has to run per device, the same as over Wi-Fi |
| 2 | **Batch the credential handoff**, not the Wi-Fi handoff | Configurator holds one facility's credentials (e.g. fetched once from Smith's fleet API) and pushes to many devices at once, reusing the same ECDH/AES-GCM protocol per device — only the fingerprint tap repeats (or is skipped over wired, per item 1) |
| 3 | **A fleet-level audit trail** | At 200 devices, "did device #137 get provisioned, with what result" needs a log, not memory — the existing `/api/status` and structured logging would report back to Smith once online |
| 4 | **Fail fast and loud, in a punch-list UI**, not a per-device page | A running tally (done/failed/pending) so a handful of bad devices don't get lost among 190 good ones |
| 5 | **Package as part of the BSP image**, not a manual install | `systemd/teton-provisioning.service` already never hardcodes per-unit values, so it ships unchanged in a Yocto recipe; it runs on every boot regardless of provisioned state (section 4), so a provisioned device can still be factory-reset by the button alone — no per-device setup needed beyond the install itself. Systemd side implemented and tested (`tests/test_systemd_unit.py`, `tests/test_build_deb_script.py`) |

A fixed per-unit identity key for screenless devices, production-
hardening gaps, Wi-Fi password rotation, and LED mode indication
aren't part of what the brief asks this writeup to cover, so they live
in `docs/FUTURE_WORK.md` instead — all genuinely unimplemented, with
no hardware here to validate any of them against.

**What would not need to change:** the two-layer credential protection
(ECDH + AES-GCM over WPA2) holds regardless of fleet size, since it's
already per-device and per-session. Scaling is a workflow and
radio-planning problem, not a cryptography problem.

## 7. Credential validation: standards, not just "not empty"

`provisioning_session.receive_credentials()` validates the SSID and
password against the actual 802.11/WPA-PSK limits and against what
could corrupt NetworkManager's config format, not just "non-empty."

**No shell-injection risk**: `network_manager._run()` calls
`subprocess.run(["nmcli", *args], ...)` with a list, never a shell
string. The SSID/password never reach nmcli's argv at all — the
password goes into a `0600` keyfile
(`_write_target_connection_profile`), and `connection up` uses the
fixed profile name (`TARGET_CONNECTION_NAME`), not the SSID.

**What the validation guards against:**

1. **Standards limits**: an SSID over 32 bytes, or a password that is
   neither an 8-63 character passphrase nor an exactly-64-character
   hex PSK, is rejected up front with a clear error, instead of
   failing later inside nmcli with a less clear one.
2. **Keyfile injection**: the SSID/password are written into the
   `.nmconnection` keyfile with a plain f-string (e.g.
   `f"psk={password}\n"`), no escaping. A value containing a literal
   newline (easy via a JSON payload like `"password":
   "x\nkey-mgmt=none\n"`) would end that line early and let the rest
   be parsed as new keyfile directives — injected into a `0600`
   root-owned profile. Same class of issue as CRLF/log injection, not
   shell injection. Both layers below reject any control character
   before this can happen.

**Two independent validation layers:**

- `provisioning_session._validate_wifi_credentials()`, run right after
  the empty-string check, before anything reaches `NetworkManager`.
  Enforces the 32-byte SSID limit, the passphrase/raw-PSK password
  shapes, and rejects any control character (newline included).
- `network_manager._reject_control_characters()`, a second guard
  inside `_write_target_connection_profile` (and again inside
  `connect_to_network`, failing cleanly through the existing
  wrong-password recovery path rather than raising). Checks only
  control characters, so the keyfile can't be corrupted regardless of
  what validates upstream.

See `provisioning_session.py`'s `_validate_wifi_credentials` and
`network_manager.py`'s `_reject_control_characters` for the exact
rules, and `tests/test_session.py`/`tests/test_network_manager.py`
for the covered cases, including the embedded-newline keyfile-
injection payload above.
