# Future work: device identity, screenless hardware, and production hardening

Not one of the three things the brief asks the architecture writeup to
cover (channel choice, credential protection, scaling to 200 devices) —
`docs/ARCHITECTURE.md` answers those directly. This file holds the
deeper, more speculative design work that question leads to. Read
`docs/ARCHITECTURE.md` section 6 first; its items 1-5 answer "how
would this scale to 200 devices," and its closing paragraph links
here for the rest.

Nothing below is implemented. No test hardware available has a secure
element, addressable LEDs, or a second facility network to validate
against — this is design reasoning, not working code.

## 1. A fixed per-unit identity key for screenless devices

Section 3's fingerprint check assumes a human can read live text off
the device. But `KeyPair.generate()` makes a fresh key and fingerprint
every session (deliberate for the ECDH key that encrypts credentials),
so it can't be printed on a factory label for headless devices.

**The fix:** a second, separate identity key pair, generated once and
persisted, that proves "this is unit #137" and whose fingerprint is
printed on the label. The session's ECDH key stays ephemeral; the
identity key only vouches for it, never replaces it. Not implemented —
every available device has a live console.

- **Mechanically:** an Ed25519 signing keypair signs the fresh session
  public key plus a nonce each session. The configurator verifies that
  signature against the identity public key — it never holds any
  private key. The technician compares the identity key's fingerprint
  to the label, the same step as section 3 but against a label instead
  of a screen.
- **New assumption: a trustworthy manufacturing/labeling process.** A
  live fingerprint is trustworthy by construction; a label only as
  trustworthy as whoever printed and attached it — the same
  tamper-evident-seal mitigation section 3 names applies here.
- **The presence check doesn't need the same fix.** Proving someone is
  physically present right now doesn't depend on a screen — the button
  hold works the same on a screenless device. Only the fingerprint,
  which has to be read and compared by a human, needs a substitute for
  the missing screen, which is what the identity key above is for.
- **Has to survive a factory reset.** Item 2's reset wipes the Wi-Fi
  profile and app state, not this key — wiping the one thing that
  proves "this is unit #137" would make the device unable to identify
  itself again afterward, defeating the point.

**Key storage is the trust boundary:**

| Option | Trust level |
|---|---|
| Ephemeral, RAM-only (current session key) | Nothing at rest to steal — but can't be printed on a label |
| Plain file on disk | Bring-up stopgap only, not a posture for a hospital |
| Secure element, algorithm TBD by the part | Never exposes the private key — the real answer, not validated here. Needs picking the signature scheme to match the hardware, not the other way round: the commonly-cited ATECC608A is built around NIST P-256 ECDSA/ECDH, not Ed25519, so it would mean switching the scheme above to ECDSA/P-256, not just dropping it into a slot. A discrete TPM 2.0 or an SoC with on-chip OTP-fused key storage (several i.MX8-class parts have this) are the other candidates, each with its own supported-algorithm list to check first |

## 2. Factory reset: a fleet-authenticated alternative

`scripts/factory_reset.sh` and `device/button_listener.py`'s 6+s hold
(`docs/ARCHITECTURE.md` section 4) both need physical access to the
device, which is fine today: section 3's threat model already treats
physical access as a legitimate technician's access. Both wipe the
Wi-Fi profile and app state only — not item 1's identity key, once
that exists, which has to survive every reset or the device can never
re-identify itself afterward.

Once a fleet link to Smith's systems exists (section 6, item 3), a
remote reset authenticated by that API becomes the real answer for an
already-online device, with the button kept as an offline fallback —
not attempted here, since it depends on the fleet link existing first.
"Device #137 was factory reset at 14:32" is exactly the kind of event
that reporting path would carry back to Smith; locally,
`scripts/factory_reset.sh` already logs to the system journal
(`journalctl -t teton-factory-reset`).

## 3. Production-hardening gaps this exercise doesn't attempt

The ones a reviewer comparing this to balena/AWS IoT/Azure IoT Hub DPS
would reasonably ask about:

| Gap | Why it's out of scope here |
|---|---|
| **No fleet-level remote management** — no OTA, no remote shell/VPN tunnel, no central dashboard | Item 2's audit-trail hook is the attachment point; deliberate scope boundary. The core mechanism (temporary AP + captive portal) matches balena's open-source `wifi-connect`, but adds encrypted, fingerprint-authenticated handoff where that project has a plain, unauthenticated HTTP form |
| **No OS/firmware integrity chain** — no secure boot, signed rootfs, or A/B rollback protection | Matters more here since the device handles Wi-Fi credentials, and section 6 item 5's persistent-data partition means even a signed rootfs would leave credentials on an unverified writable partition. Needs a BSP/bootloader layer this repo doesn't have |
| **No stated regulatory posture** | FDA premarket cybersecurity guidance and IEC 62443 expect a documented posture (SBOM, vulnerability-disclosure process, threat modeling) for a hospital Wi-Fi-credential device. This repo has the threat modeling (section 3) but claims no compliance — a paperwork exercise outside a take-home's scope |

Item 1's fixed identity key already covers a fourth comparable gap —
factory-provisioned device identity (AWS IoT's/Azure DPS's zero-touch
provisioning) — for the same reason: needs a secure element or
persisted key, with no hardware available to validate against.

## 4. What happens when the facility changes its Wi-Fi password after devices are provisioned

Two failure shapes:

- **A short, transient drop** needs no code change: NetworkManager's
  `autoconnect=true` default already retries and reconnects.
- **A genuine password rotation** is harder: the device loses its only
  network path instantly, so nothing can push a new credential to it.
  Re-provisioning works but means a technician visiting every device —
  the same five-hour problem section 6 describes for first
  commissioning, now triggered by routine IT policy.

Three answers, ranked by how much they change the current design:

| # | Answer | Trade-off |
|---|---|---|
| 1 | **Recommended for real deployment, not attempted here:** WPA2/3-Enterprise with 802.1X/RADIUS, each device its own credential (item 1's identity key fits naturally) | One device's rotation never touches the others — but a bigger architectural change than this project's current design |
| 2 | **Within the current PSK model:** proactive push through Smith before the cut, using the fleet link section 6 item 3 proposes — IT gives Smith the new password ahead of time, Smith pushes it to each device over its still-working old connection (authenticated by the identity key), stored pending until IT cuts the old one | Turns "after everyone is broken" into "before anyone is" — but needs the fleet link to exist first |
| 3 | **A narrower device-side fallback** for stragglers or no-Smith deployments: distinguish a sustained WPA auth failure (the same `psk mismatch` signal section 4 discusses, past a threshold) from a transient drop, and reopen a short, loudly-logged setup AP reusing the device's existing identity | Not implemented: needs a new state beyond `FAILED`, and care not to have 200 devices pop an AP on every radio hiccup (the same risk section 6 flags) |

## 5. Mode indication for a screenless device, not implemented

No test hardware here has addressable LEDs. States a technician would
need signaled without reading text:

| State | Signal |
|---|---|
| Idle/provisioned (production) | Off, or steady on |
| Setup AP open, waiting for configurator | A distinct pattern |
| Connecting (`CONNECTING`) | A different pattern |
| Failed join, AP reopened for retry (`FAILED`) | A clear failure pattern |
| Factory reset in progress | A distinct, hard-to-trigger-by-accident pattern (destructive action) |

An LED only indicates state — not a secret or proof of presence, so it
carries none of section 3's trust model and needn't be unique per
device. Not implemented for the same reason as item 1: no
addressable-LED hardware to validate a design against.

## 6. A real 802.11-layer single-client limit, not just DHCP

`docs/ARCHITECTURE.md` section 4 is explicit that
`limit_ap_to_single_client()` only caps DHCP leases at 1
(`dhcp-lease-max=1`). A second phone can still associate to the setup
AP's radio itself; it just can't get an IP or reach `/api/pair` or
`/api/provision` without one. That's because the AP is brought up with
`nmcli device wifi hotspot`, which drives `wpa_supplicant`'s own AP
mode under the hood, not `hostapd` — and `wpa_supplicant`'s AP mode
has no equivalent of hostapd's `max_num_sta`. NetworkManager's own
connection schema has no station-limit property either; confirmed
against Red Hat's own `nmcli` hotspot documentation and a
NetworkManager-maintainer mailing-list thread, neither of which show
one.

**The real fix:** stop using `nmcli device wifi hotspot` for the setup
AP and run `hostapd` directly instead, with `max_num_sta=1` in its
config. Concretely:

1. Generate a `hostapd.conf` per session (`interface`, `ssid`,
   `wpa_passphrase`, `max_num_sta=1`) in place of the `nmcli device
   wifi hotspot` call in `start_access_point()`.
2. Bring the interface up and give it a static address by hand (`ip
   link set <iface> up`, `ip addr add 192.168.4.1/24 dev <iface>`) —
   `nmcli`'s shared-mode addressing goes away along with the `nmcli`
   call that provided it.
3. Run `dnsmasq` directly against that interface for DHCP/DNS, instead
   of relying on NM's own shared-mode dnsmasq instance.
   `dhcp-lease-max=1` stays — worth keeping even with a real station
   limit, as defense in depth, not a replacement for it.
4. Reverse all of it cleanly in `stop_access_point()`: stop `hostapd`
   and `dnsmasq`, flush the address, and hand the interface back to
   NetworkManager so `connect_to_network()`'s later join still works.

**Why not done now:** this replaces the one mechanism that's actually
been proven on real hardware this project, through several
hardware-only bugs already found and fixed in it (the DNS-hijack
timing issue, the `nmcli` "Secrets were required, but not provided"
race, a stale-DHCP-lease bug — `docs/ARCHITECTURE.md` section 4 and
`CLAUDE.md`'s "Known gaps"). A `hostapd` integration, written without
access to the target Wi-Fi chipset to validate against, risks trading
a known, narrow, already-mitigated gap (DHCP-level enforcement already
blocks the practical attack) for a new and untested one, right before
this needs to be presented. `hostapd` is the architecturally correct
tool for this — NetworkManager's hotspot mode is a convenience wrapper
meant for sharing a laptop's own internet connection, not a
security-sensitive provisioning AP — so this is a sequencing decision,
not a disagreement about the right design.

## 7. A stolen or lost device: local self-wipe on missed check-in

`network_manager.py` writes the facility's Wi-Fi password into a
0600 NetworkManager keyfile (`establish_connection_profile()`), in
plaintext inside that file. Root-only, but anyone with physical
possession of the device and enough access to read the storage
(pull the disk, boot it from a USB live image) can read it, the same
way they could read any secret stored unencrypted at rest. The
app-layer encryption in `device/crypto_utils.py` protects the
credential in transit, during provisioning; it does nothing for a
device holding that same credential at rest afterward.

Item 2's fleet-authenticated reset doesn't cover this case, for the
same reason it only works for an already-online device: Smith can
only push a wipe command to a device that can still receive it. A
stolen device is, by definition, usually one that has gone dark —
pushing it anything is the one thing that doesn't work here.

**The fix is the reverse of a push: a local, self-enforced timeout.**
This is the same pattern most laptop and phone MDM products use for a
lost or stolen device ("remote wipe" on a missed check-in is common
industry practice, not a push command that depends on the thief's
cooperation to go online):

1. The device records the time of its last successful check-in with
   Smith (needs section 6 item 3's fleet link to exist first, same
   dependency item 2 has).
2. If that check-in is overdue past a configured threshold, the
   device erases its own stored Wi-Fi profile and app state on its
   own initiative, with no command from Smith required, and falls
   back to setup mode.
3. To keep planned downtime (a facility's own maintenance window,
   a device moved between rooms) from triggering this, a technician
   flags the device as "maintenance, offline expected" from Smith
   *before* it goes offline, while it can still receive that flag.
   An offline device can't receive anything new, so this has to be
   set in advance, not during the outage.

**What this does not solve:** the device is still exposed for the
whole threshold window between being stolen and the timeout firing —
shortening that window to close the exposure faster means a flakier
network connection anywhere in the fleet can trigger an unwanted
self-wipe and an unnecessary re-provisioning visit. It also assumes
the device's own clock can be trusted; a sufficiently capable
attacker with physical access could try to tamper with it to stall
the countdown, which would need to be checked against whatever RTC
and secure-boot setup the real hardware ends up with. Not
implemented, and not validated against real hardware, for the same
reason as item 2.
