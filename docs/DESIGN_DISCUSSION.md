# Further design discussion: device identity, screenless hardware, and production hardening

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

1. **A fixed per-unit identity key for screenless devices.** Section
   3's fingerprint check assumes a human can read live text off the
   device. But `KeyPair.generate()` makes a fresh key and fingerprint
   every session — deliberate for the ECDH key that encrypts
   credentials — which means it can't be printed on a factory label
   for headless devices.

   The fix: a second, separate identity key pair, generated once
   (ideally in a secure element, or at minimum on first boot and
   persisted to disk), that proves "this is unit #137" and whose
   fingerprint is printed on the label. The session's ECDH key stays
   ephemeral; the identity key only vouches for it, never replaces it.
   Not implemented — every available device has a live console.

   - **Mechanically:** the identity key is an Ed25519 signing keypair
     that signs the fresh session public key plus a nonce each
     session. The configurator verifies that signature against the
     identity public key it's handed — it never holds any private
     key. The technician compares the identity key's fingerprint to
     the label, the same step as section 3 but against a label
     instead of a screen.
   - **Key storage is the trust boundary.** An ephemeral, RAM-only key
     leaves nothing at rest to steal; a fixed identity key has to
     persist. A real secure element (Microchip ATECC608A-class, a
     discrete TPM 2.0, or an SoC with on-chip OTP-fused storage —
     several i.MX8-class parts have this) never exposes the private
     key. A plain file on disk is a bring-up stopgap, not a posture
     for a hospital.
   - **New assumption: a trustworthy manufacturing/labeling process.**
     A live fingerprint is trustworthy by construction; a label only as
     trustworthy as whoever printed and attached it — the same
     tamper-evident-seal mitigation section 3 names applies here.
   - **The PIN can't be fixed the same way.** The fingerprint proves a
     stable fact (identity), so a printed value works. The PIN proves
     someone is physically present *right now* — printing it would
     destroy that. A screenless device needs a different proof of
     presence for the PIN specifically: a physical button, or an
     LED/beep pattern.

2. **Why a physical button isn't a simple drop-in replacement for the
   PIN.** Item 1 proposes a button for screenless devices; working
   through it surfaces several problems:

   - It only has to work rarely:
     `docs/ARCHITECTURE.md` section 6, item 5's
     `ConditionPathExists=!/var/lib/teton-provisioning/provisioned`
     means the setup AP only comes up at first commissioning or a
     deliberate factory reset, never a normal boot.
   - Not everything needs the same protection: `device_id`, AP SSID,
     and AP password can all be fixed and printed on a label like a
     consumer router's, since they only need to prove uniqueness, not
     presence-right-now. Only the fingerprint and PIN can't be
     printed (item 1's two reasons).
   - A screenless device loses its manual QR fallback
     (`render_qr_terminal()`'s banner) — but the same label can carry
     a printed QR plus spelled-out SSID/password/URL instead.
   - WPS doesn't apply: it solves the opposite problem (a client
     joining a network that already has credentials), and is a poor
     fit for a hospital network (likely 802.1X/RADIUS, which WPS
     doesn't support; IT commonly disables it for brute-force
     weaknesses). Borrowing the push-button *idea* is fine; the WPS
     protocol is not.
   - A bare button can't say which device/request it's confirming:
     two phones could both have a pending `/api/provision` request,
     and a naive "single global confirmed flag" lets an attacker's
     request land in the same window as a legitimate press. The PIN
     avoids this by binding the confirmation to one phone.
   - **Fix: solve it at the network layer, not the button.**
     `NetworkManager.limit_ap_to_single_client()` writes a
     `dhcp-lease-max=1` dnsmasq snippet before the AP comes up, so a
     second phone can't get an IP. `clear_stale_dhcp_lease()` is also
     called from `start()` before a fresh AP, closing a gap where a
     killed process left a stale lease blocking the next one. Both
     implemented and covered by `tests/test_network_manager.py` and
     `tests/test_session.py`. Residual, accepted risk: an attacker's
     phone connecting microseconds before the legitimate one — a
     denial-of-service risk, not credential theft.
   - Scanning the QR doesn't substitute for the PIN/button either:
     reading a QR needs arm's length, but Wi-Fi range is tens of
     meters, often through walls — once the AP's credentials are known
     (a photo, a leaked label, or the one lease), anyone in that
     larger radius can act as the connected phone.

   Single-client enforcement, the PIN/button, and the QR each solve a
   different problem — which device a confirmation applies to, that a
   human is present now, and a convenient handover — so none can be
   dropped on the strength of the others.

3. **Factory reset has to be independent of `app.py`'s own lifecycle,
   with its own audit trail.** `scripts/factory_reset.sh` stands in
   for a physical reset button (`docs/ARCHITECTURE.md` section 6, item
   5), but can't be button-handling code inside `app.py`: once
   provisioned, `teton-provisioning.service` isn't running at all
   (`ConditionPathExists=!...provisioned`), so there's no live process
   to notice a press. It needs a small, separate, always-on watcher —
   the same way `gpio-keys` is normally handled in a BSP.

   `device/button_listener.py` is a working prototype of exactly this
   (a held keyboard key stands in for the real GPIO button no
   available hardware has), run directly by
   `systemd/teton-provisioning.service` with no second process and no
   `systemctl`/SIGUSR1 round trip. A 3-6s press starts a new attempt or
   extends the AP window (`TETON_AP_WINDOW_S`) — the button's
   replacement for the PIN's "a human is here now" property (item 2).
   A 6+s press factory-resets and does not reopen the AP.

   Four real-hardware bugs found and fixed:
   - A plain 3-6s press used to reopen the AP even when already
     provisioned. Fixed: `Orchestrator.open_ap()` checks
     `_is_provisioned()` first; only `factory_reset()` clears it.
   - A touchpad's auxiliary HID "keyboard" interface falsely claimed
     the button's key code. Fixed with `_pick_preferred_device`
     (prefers the real keyboard by name); `TETON_BUTTON_DEVICE`
     remains the override.
   - AP-window expiry shut down only the HTTP/HTTPS servers, not the
     actual access point. Fixed with `ProvisioningSession.close_ap()`.
   - Should reset itself require more than physical button access? No
     — section 3's threat model already treats physical access as a
     legitimate technician's access. A remote reset authenticated by
     Smith's fleet API, once online, is the real future-work answer,
     button as offline fallback.

   **The PIN has been removed**, not just discussed: `/api/provision`
   no longer takes a `pin` field, `/api/debug/pin` is gone, and
   nothing in the QR banner, web form, or CLI carries one — the AP
   can't exist without the button hold, so a second presence proof is
   redundant. The fingerprint check is unaffected (it guards against a
   rogue device, not presence). See
   `device/provisioning_session.py`'s `receive_credentials()` docstring
   for the change and its regression tests.

   This flow is what `master` now ships, validated end to end on real
   hardware including a real facility join with no PIN anywhere in the
   request — see `docs/CONFIGURATION_GUIDE.md`. A real GPIO button has
   not been tried, only the keyboard stand-in.

   Feeds directly into `docs/ARCHITECTURE.md` section 6, item 3's
   fleet audit trail: "device #137 was factory reset at 14:32" is
   exactly the event that reporting path would carry to Smith.
   Locally, `scripts/factory_reset.sh` already logs to the system
   journal (`journalctl -t teton-factory-reset`).

4. **Production-hardening gaps this exercise doesn't attempt**, the
   ones a reviewer comparing this to balena/AWS IoT/Azure IoT Hub DPS
   would reasonably ask about:

   - **No fleet-level remote management**: no OTA, no remote
     shell/VPN tunnel, no central dashboard. Item 3's audit-trail hook
     is the attachment point for building one; deliberate scope
     boundary. (The core mechanism here — temporary AP plus captive
     portal — matches balena's open-source `wifi-connect`, but adds
     encrypted, fingerprint-authenticated handoff where that project
     has a plain, unauthenticated HTTP form.)
   - **No OS/firmware integrity chain**: no secure boot, signed
     rootfs, or A/B rollback protection. Matters more here since the
     device handles Wi-Fi credentials, and section 6 item 5's
     persistent-data partition means even a signed rootfs would leave
     those credentials on an unverified writable partition. Needs a
     BSP/bootloader layer this repo doesn't have.
   - **No stated regulatory posture**: FDA premarket cybersecurity
     guidance and IEC 62443 expect a documented posture (SBOM,
     vulnerability-disclosure process, threat modeling) for a hospital
     Wi-Fi-credential device. This repo has the threat modeling
     (section 3) but claims no compliance — a paperwork exercise
     outside a take-home's scope.

   Item 1's fixed identity key already covers a fourth comparable gap
   — factory-provisioned device identity (AWS IoT's/Azure DPS's
   zero-touch provisioning) — for the same reason: needs a secure
   element or persisted key, with no hardware available to validate
   against.

5. **What happens when the facility changes its Wi-Fi password after
   devices are provisioned.** Two failure shapes:

   - A short, transient drop needs no code change: NetworkManager's
     `autoconnect=true` default already retries and reconnects.
   - A genuine password rotation is harder: the device loses its only
     network path instantly, so nothing can push a new credential to
     it. Re-provisioning works but means a technician visiting every
     device — the same five-hour problem section 6 item 1 describes
     for first commissioning, now triggered by routine IT policy.

   Three answers, ranked by how much they change the current design:

   1. **Recommended for real deployment, not attempted here:** don't
      rely on one shared PSK for 200 medical devices — WPA2/3-
      Enterprise with 802.1X/RADIUS gives each device its own
      credential (item 1's identity key fits naturally), so one
      device's rotation never touches the others.
   2. **Within the current PSK model:** a proactive push through
      Smith before the cut, using the fleet link section 6 item 3
      proposes — IT gives Smith the new password ahead of time, Smith
      pushes it to each device over its still-working old connection
      (authenticated by the identity key), stored pending until IT
      cuts the old one. Turns "after everyone is broken" into "before
      anyone is."
   3. **A narrower device-side fallback** for stragglers or no-Smith
      deployments: distinguish a sustained WPA auth failure (the same
      `psk mismatch` signal section 4 discusses, past a threshold)
      from a transient drop, and reopen a short, loudly-logged setup
      AP reusing the device's existing identity. Not implemented:
      needs a new state beyond `FAILED`, and care not to have 200
      devices pop an AP on every radio hiccup (the same risk section 6
      item 5 flags for the provisioned-gate design).

6. **Mode indication for a screenless device, not implemented.** No
   test hardware here has addressable LEDs. States a technician would
   need signaled without reading text: idle/provisioned (off or
   steady on), setup AP open (a distinct pattern), connecting
   (a different pattern), failed join/retry (a clear failure pattern),
   and factory reset in progress (a distinct, hard-to-trigger-by-
   accident pattern, since it's destructive).

   An LED only indicates state — not a secret or proof of presence, so
   it carries none of section 3's trust model and needn't be unique
   per device. Not implemented for the same reason as item 1: no
   addressable-LED hardware to validate a design against.
