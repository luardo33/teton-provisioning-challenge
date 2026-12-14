# Further design discussion: device identity, screenless hardware, and production hardening

Not one of the three things the brief asks the architecture writeup to
cover (channel choice, credential protection, scaling to 200 devices) —
`docs/ARCHITECTURE.md` answers those directly. This file is where the
deeper, more speculative design work that question leads to lives
instead, so it doesn't bury the required answers. Read
`docs/ARCHITECTURE.md` section 6 first; its items 1-5 answer "how
would this scale to 200 devices," and its closing paragraph links
here for the rest.

Nothing below is implemented. No test hardware available to this
exercise has a secure element, addressable LEDs, or a second facility
network to validate any of it against — this is design reasoning, not
working code.

1. **A fixed per-unit identity key for screenless devices.** Section
   3's fingerprint check assumes a human can read live text off the
   device (a screen, console, or SSH over some other already-up
   network path — a Wi-Fi-only device has no network to SSH into until
   it's provisioned, so that's not a general fallback). But
   `KeyPair.generate()` makes a fresh key, and fresh fingerprint, every
   session — deliberate for the ECDH key that encrypts credentials (a
   compromised key buys nothing next session), but it also means the
   fingerprint can't be printed on a factory label the way the README
   currently suggests for headless devices.

   The fix: a second, separate identity key pair, generated once
   (ideally in a secure element, or at minimum on first boot and
   persisted to disk), that proves "this is unit #137" and whose
   fingerprint is printed on the label. The session's ECDH key stays
   ephemeral; the identity key only vouches for it, never replaces it.
   Not implemented here — every available device has a live console.

   - **Mechanically:** the identity key is an Ed25519 signing keypair
     that signs the fresh session public key plus a nonce each
     session. The configurator gets the session public key, the
     identity public key, and that signature, and verifies the
     signature with the public key it was just handed — it never
     holds or needs any private key. The technician's job is comparing
     the identity key's fingerprint to the label (same human step as
     section 3, just against a label instead of a screen).
   - **Where the private key lives matters.** An ephemeral,
     RAM-only key leaves nothing at rest to steal. A fixed identity
     key has to persist, so its storage is the difference between "this
     label is trustworthy forever" and "trustworthy until someone with
     root or physical disk access copies the key off it." A real
     secure element (a Microchip ATECC608A-class chip, a discrete TPM
     2.0, or an SoC with on-chip OTP-fused key storage — several
     i.MX8-class parts already have this) never exposes the private
     key; signing happens inside the chip. A plain file on disk is a
     stopgap for bring-up testing, not a posture for a hospital. A
     discrete TPM is new BOM and bus wiring if the SoC doesn't already
     have on-chip storage; several embedded Linux SoCs do.
   - **New assumption this introduces:** a trustworthy manufacturing
     and labeling process. A live fingerprint is trustworthy by
     construction; a label is only as trustworthy as whoever printed
     and attached it. Section 3 already names the mitigation — a
     tamper-evident seal — for the same reason: anyone who can swap the
     label defeats the scheme regardless of the secure element.
   - **The PIN has the same live-I/O dependency but can't be fixed the
     same way.** The fingerprint proves a stable fact (device
     identity), so a fixed printed value works. The PIN proves someone
     is physically present *right now* — a printed PIN would destroy
     exactly that, since anyone who ever saw the label could reuse it
     forever. A screenless device needs a different proof of presence
     for the PIN specifically: a physical button pressed during the
     provisioning window, or an LED/beep pattern instead of a code to
     type.

2. **Why a physical button isn't a simple drop-in replacement for the
   PIN.** Item 1 proposes a button for screenless devices. Working
   through that honestly surfaces several problems:

   - **This only has to work rarely.** `docs/ARCHITECTURE.md` section
     6, item 5's `ConditionPathExists=!/var/lib/teton-provisioning/provisioned`
     means the setup AP — and any screen/console/button access it
     needs — only comes up at first commissioning or a deliberate
     factory reset, never a normal boot. A one-time cost per unit, not
     a daily burden.
   - **Not everything needs the same protection.** `device_id`, the
     AP's SSID, and AP password can all be fixed and printed on a
     label like a consumer router's, since none need to prove presence
     *right now* — only uniqueness. Only the fingerprint and PIN can't
     be printed, for the two different reasons item 1 gives.
   - **A screenless device also loses its manual QR fallback.**
     `render_qr_terminal()`'s banner is the QR plus plain-text
     instructions, so a technician can proceed by hand if scanning
     fails. A screenless device can't print that fallback live — but
     the same physical label can carry it instead (QR plus spelled-out
     SSID/password/URL, same as a consumer router's label).
   - **WPS doesn't apply.** WPS solves the opposite problem (a client
     joining a network whose router already has credentials). This
     design needs a device to *learn* credentials from a human. Even
     as a different design, WPS is a poor fit for a hospital network
     (likely WPA2-Enterprise/RADIUS, which WPS doesn't support; IT
     commonly disables WPS for its PIN-mode brute-force weakness).
     Borrowing WPS's push-button *idea* is reasonable; using the WPS
     protocol is not.
   - **A bare button can't say which device it's confirming.** Two
     phones on the setup AP could both have a pending
     `/api/provision` request; the button press carries no information
     about which to approve. A naive "single global confirmed flag"
     makes this worse — an attacker's request just has to land in the
     same confirmation window as a legitimate press. The PIN avoids
     this because typing it binds the confirmation to one phone by
     construction.
   - **Fix: solve it at the network layer, not the button.**
     `NetworkManager.limit_ap_to_single_client()` writes a
     `dhcp-lease-max=1` dnsmasq snippet before the AP comes up, so a
     second phone can't get an IP at all. `clear_stale_dhcp_lease()` is
     also called from `start()` before a fresh AP, not just after a
     join, closing a gap where a killed process left a stale lease
     blocking the next AP. Both implemented, covered by
     `tests/test_network_manager.py` and `tests/test_session.py`. This
     narrows the race to one residual case: an attacker's phone
     connecting microseconds before the legitimate one. That bounded
     risk is acceptable and documented, not solved, for a one-
     technician-one-device flow. Restricting to one client also means
     an attacker in range could grab the single lease first — a
     denial-of-service risk, not credential theft, and the same
     symptom a stale lease produces with no attacker involved.
   - **Scanning the QR doesn't substitute for the PIN/button either,**
     even with single-client enforcement. Reading a QR needs arm's
     length; Wi-Fi range is commonly tens of meters, often through
     walls. Once the AP's credentials are known (a photo of the QR, a
     leaked label, or just grabbing the one lease), anyone in that much
     larger radius can act as the connected phone — a QR scan proves
     proximity once, not that whoever submits credentials is still
     that same, nearby phone.

   Taken together, single-client enforcement, the PIN/button, and the
   QR solve three different problems, not one three ways: which device
   a confirmation applies to; that a human is physically present now;
   and a convenient way to hand over connection details. None can be
   dropped on the strength of the others.

3. **Factory reset has to be independent of `app.py`'s own lifecycle,
   with its own audit trail.** `scripts/factory_reset.sh` stands in for
   a physical reset button (`docs/ARCHITECTURE.md` section 6, item 5),
   but can't just be button-handling code inside `app.py`: once
   provisioned, `teton-provisioning.service` isn't running at all
   (`ConditionPathExists=!...provisioned`), so there's no live process
   to notice a button press. The real mechanism has to be a small,
   separate, always-on watcher — the same way `gpio-keys` is normally
   handled in a BSP.

   **`device/button_listener.py` is a working prototype of exactly
   this** (a held keyboard key stands in for the real GPIO button no
   available hardware has). It's what `systemd/teton-provisioning.service`
   runs directly — no second `app.py` process, no `systemctl`/SIGUSR1
   round trip to coordinate one (an earlier version did this; the
   round trip turned out to be avoidable complexity). A 3-6s press
   starts a new attempt or extends the current AP window
   (`TETON_AP_WINDOW_S`); this is what makes the button an actual
   replacement for the PIN's "a human is here now" property (item 2). A
   6+s press factory-resets and deliberately does not reopen the AP —
   the device is left exactly as never-provisioned, waiting for the
   next 3-6s press like any other case.

   Four real-hardware bugs found and fixed along the way:
   - A plain 3-6s press used to reopen the AP even on an already-
     provisioned device. `Orchestrator.open_ap()` now checks the same
     provisioned marker (`_is_provisioned()`) before starting a new
     attempt; only `factory_reset()` clears it.
   - A touchpad's auxiliary HID "keyboard" interface falsely claimed
     the button's key code and was picked first. Fixed with
     `_pick_preferred_device`, which prefers the real keyboard's known
     device name, falling back to first-match otherwise;
     `TETON_BUTTON_DEVICE` remains the override for machines where it
     still guesses wrong.
   - When the AP window expired with nobody provisioned, only the
     HTTP/HTTPS servers shut down, not the actual access point, which
     kept broadcasting and joinable. Fixed with
     `ProvisioningSession.close_ap()`.
   - Should factory reset itself require more than physical button
     access? No — section 3's threat model already says physical
     access equals a legitimate technician's access, and no
     protocol-level check can tell them apart; mTLS doesn't help since
     a button press is a local GPIO interrupt, not a network session. A
     remote reset authenticated by Smith's fleet API, once a device has
     been online, is the real future-work answer, with the button as
     offline fallback. Not attempted here.

   **The PIN has been removed**, not just discussed as a future
   possibility: `/api/provision` no longer takes a `pin` field,
   `/api/debug/pin` is gone, and nothing in the QR banner, web form, or
   CLI carries a PIN. Same reasoning as above — the AP can't exist
   without the button hold, so a second proof of presence in the same
   request is redundant. The fingerprint check is unaffected: it guards
   against a rogue device, which physical button access does nothing
   to rule out. See `device/provisioning_session.py`'s
   `receive_credentials()` docstring for the full change and its
   regression tests.

   This flow (button instead of PIN) is what `master` now ships,
   validated end to end on real hardware including a real facility
   join with no PIN anywhere in the request — see
   `docs/CONFIGURATION_GUIDE.md`. A real GPIO button has not been
   tried, only the keyboard stand-in.

   This also feeds directly into `docs/ARCHITECTURE.md` section 6,
   item 3's fleet audit trail: "device #137 was factory reset at
   14:32" is exactly the kind of event that reporting path would carry
   to Smith. Locally, `scripts/factory_reset.sh` already logs its own
   run to the system journal (`journalctl -t teton-factory-reset`),
   even before the fleet-reporting side exists.

4. **Production-hardening gaps this exercise doesn't attempt.** Three
   gaps a reviewer comparing this to a commercial IoT fleet product
   (balena, AWS IoT Device Management, Azure IoT Hub DPS) would
   reasonably ask about:

   - **No fleet-level remote management**: no OTA, no remote
     shell/VPN tunnel, no central dashboard. Item 3's audit-trail hook
     is the attachment point; building the management plane on top is
     a deliberate scope boundary. Worth noting: the core mechanism here
     (temporary AP plus captive portal) is the same pattern balena's
     open-source `wifi-connect` uses, but this adds encrypted,
     fingerprint-authenticated handoff where that project has a plain,
     unauthenticated HTTP form.
   - **No OS/firmware integrity chain**: no secure boot, no signed
     rootfs, no A/B rollback protection. Matters more here since the
     device handles Wi-Fi credentials, and `docs/ARCHITECTURE.md`
     section 6, item 5's persistent-data partition means even a signed
     rootfs would leave those credentials on an unverified writable
     partition. Needs a BSP/bootloader layer this repo doesn't have.
   - **No stated regulatory posture**: a hospital Wi-Fi-credential
     device sits inside what FDA premarket cybersecurity guidance and
     IEC 62443 expect a documented posture for (SBOM, a
     vulnerability-disclosure process, threat modeling). This repo has
     the threat modeling (section 3); it claims no compliance with
     either framework, which is a process/paperwork exercise outside a
     take-home's scope.

   Item 1's fixed identity key already covers a fourth comparable gap —
   factory-provisioned device identity, the equivalent of AWS IoT's or
   Azure DPS's zero-touch provisioning — for the same honest reason: it
   needs a secure element or persisted key, and no available hardware
   has one to validate against.

5. **What happens when the facility changes its Wi-Fi password after
   devices are provisioned.** Two different failure shapes hide behind
   "the connection drops":

   - **A short, transient drop** needs no code change: NetworkManager's
     own `autoconnect=true` default already retries and reconnects.
     This project's job ends at a successful join; relying on the
     implicit default rather than writing it explicitly is a one-line,
     low-risk change not yet made.
   - **A genuine password rotation** is harder: the device loses its
     only network path the instant it happens, so nothing can push a
     new credential to it. Re-provisioning through the existing flow
     (factory reset plus QR/fingerprint) works, but means a technician
     visiting every device — the same five-hour, one-technician-
     per-device problem `docs/ARCHITECTURE.md` section 6, item 1
     describes for first commissioning, now triggered by routine IT
     policy.

   Three answers, in order of how much they change the current design:

   1. **Recommended for real deployment, not attempted here.** Don't
      rely on one shared PSK for 200 medical devices — WPA2/3-
      Enterprise with 802.1X/RADIUS gives each device its own
      credential (item 1's identity key fits naturally), so one
      device's rotation never touches the other 199. Bigger
      architectural change than this project's current design; the
      honest answer if asked live.
   2. **Within the current PSK model: a proactive push through Smith,
      before the cut.** Needs the fleet link `docs/ARCHITECTURE.md`
      section 6, item 3 already proposes. IT gives Smith the new
      password ahead of a planned rotation; Smith pushes it to each
      device over its still-working old connection (authenticated by
      the device's identity key), stored as pending, not live; IT cuts
      the old password once most devices acknowledge. Turns "after
      everyone is broken" into "before anyone is," leaving only a
      shrinking list of stragglers.
   3. **A narrower device-side fallback for stragglers, or no-Smith
      deployments.** Instead of a full factory reset, distinguish a
      sustained WPA auth failure (the same `psk mismatch` signal
      `docs/ARCHITECTURE.md` section 4 discusses, past some threshold)
      from a transient drop, and reopen a short, loudly-logged setup AP
      reusing the device's existing identity. Not implemented: needs a
      new state beyond the simple `FAILED` this project has, and care
      not to have 200 devices pop an AP across a hospital wing on every
      radio hiccup — the risk `docs/ARCHITECTURE.md` section 6, item 5
      already flags for the provisioned-gate design.

6. **Mode indication for a screenless device, not implemented.** No
   test hardware here has addressable LEDs. States a technician would
   need signaled without reading text:

   - Idle/provisioned (production mode): off, or steady "on."
   - Setup AP open, waiting for a configurator: a distinct pattern.
   - Attempting to join the real network (`CONNECTING`): a different
     pattern.
   - Failed join, AP reopened for retry (`FAILED`): a clear failure
     pattern.
   - Factory reset in progress: a distinct, hard-to-trigger-by-accident
     pattern (destructive action, must not be confused with the
     shorter open-AP hold).

   An LED only indicates state — it's not a secret or proof of
   presence, so it carries none of section 3's trust model, and
   doesn't need to be unique per device (identical firmware behavior
   across all 200 units is fine, since it reveals nothing useful to an
   attacker). Not implemented for the same reason as item 1: no
   addressable-LED hardware to validate a design against, and
   specifying an exact color/timing mapping without real hardware would
   be guessing.
