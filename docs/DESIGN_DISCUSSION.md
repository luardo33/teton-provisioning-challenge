# Further design discussion: device identity, screenless hardware, and production hardening

This is not one of the three things the challenge brief asks the
architecture writeup to cover (channel choice, credential protection,
scaling to 200 devices); `docs/ARCHITECTURE.md` answers those three
directly and stays short enough to actually read. This file is where
the deeper, more speculative design work that question naturally leads
to lives instead, so it does not bury the brief's actual questions
under design history. Read `docs/ARCHITECTURE.md` section 6 first; its
items 1-5 answer "how would this scale to 200 devices" directly, and
its closing paragraph links here for the rest.

Nothing here is implemented in this repo. Every item below says so
explicitly and says why: no test hardware available to this exercise
has a secure element, addressable LEDs, or a second facility network to
validate any of it against. This is design reasoning, not working code.

1. **A fixed per-unit identity key for devices with no screen or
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

   **Mechanically, what "vouches for" would mean, and what the
   configurator does and does not hold.** The device still generates a
   fresh X25519 keypair every session exactly as today; nothing about
   the ECDH exchange changes. The identity key, separately, would be
   an Ed25519 signing keypair, generated once, that signs the fresh
   session public key (plus a nonce, to stop a captured signature being
   replayed in a later session) each time a session starts. The
   configurator receives three things over the setup channel: the
   session public key (as today), the identity public key, and that
   signature. It verifies the signature using the identity *public*
   key it was just handed, which is all signature verification ever
   needs; the configurator never holds, generates, or needs the
   matching private key, on either the identity side or, for that
   matter, the session side, verification and encryption are both
   one-directional uses of a public key, not a shared secret the two
   sides must each separately hold. The technician's one remaining job
   is comparing the identity public key's fingerprint, computed from
   whatever arrived over the wire this session, to the fixed value
   printed on the label, the same human step docs/ARCHITECTURE.md section 3 already
   describes, just against a label instead of a screen. A mismatched
   label check or a failed signature means either is sufficient on its
   own to stop the exchange; neither depends on the other.

   **Where the identity private key would actually live, and why that
   choice matters more than it looks.** "Ideally in a secure element,
   or at minimum ... persisted to disk" above is not two
   interchangeable options, it is a real security cliff. A key that
   only ever exists transiently in RAM during one session, as the
   current ephemeral design has, leaves nothing at rest for anyone to
   steal; a compromise only ever threatens the one session already in
   progress. A fixed identity key is the opposite by construction, it
   has to persist across reboots to be useful at all, so its storage
   is now the single thing standing between "this label is trustworthy
   forever" and "this label was trustworthy until someone with root or
   physical disk access copied the key off it," after which every
   future provisioning of that unit, not just one session, can be
   impersonated. A real secure element (a discrete part built for
   exactly this, such as a Microchip ATECC608A-class chip, a discrete
   TPM 2.0, or an SoC-integrated secure enclave with on-chip OTP-fused
   key storage and signing, such as several i.MX8-class parts already
   ship with) generates the key internally and never exposes the
   private half through any software-readable interface, signing
   happens inside the chip. "Persisted to disk" has none of that: it
   is a file, readable by anything with root or a desoldered flash
   chip, and should be treated as a stopgap for bring-up testing, not
   a posture this design should ship to a hospital with. Whether a
   discrete chip is new hardware depends entirely on the target board:
   a TPM is normally its own part needing its own bill-of-materials
   line and bus wiring (SPI or I2C) if the chosen SoC does not already
   include one, which is itself a real cost and lead-time decision at
   fleet scale, not a firmware-only addition; several SoCs already used
   in embedded Linux work (i.MX8-class parts among them) include
   on-chip secure storage, in which case nothing new needs adding to
   the bill of materials, only the manufacturing-time step of
   generating the key inside it and printing its fingerprint on the
   unit's label at that same moment.

   One more assumption this introduces that the live-screen design
   never needed: a trustworthy manufacturing and labeling process. The
   live fingerprint is trustworthy by construction, it is whatever the
   physical device in front of the technician actually generated,
   nothing else to verify. A label is only as trustworthy as whatever
   printed and attached it; docs/ARCHITECTURE.md section 3 already names the mitigation for
   this class of problem, a tamper-evident seal applied at
   manufacturing time, for the same reason a label alone is not
   enough: anyone who can peel one off and attach their own, pointing
   at a key they control, defeats the entire scheme regardless of how
   good the secure element is.

   The one-time setup PIN (docs/ARCHITECTURE.md section 3) has the identical live-I/O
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

2. **Why a physical button is not a simple drop-in replacement for the
   PIN, and what it takes to make it one.** Item 1 above proposes a
   physical button in place of the PIN for a screenless device. Working
   through
   that honestly surfaces several problems that are easy to miss, each
   addressed below.

   *This only has to work rarely, not every day.*
   `docs/ARCHITECTURE.md` section 6, item 5's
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
   reasons item 1 already gives (the fingerprint needs a separate fixed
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
   session blocking the next AP's only slot. Both are implemented and
   covered by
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

3. **Factory reset has to be independent of `app.py`'s own lifecycle,
   and needs its own audit trail.** `scripts/factory_reset.sh` stands in
   for a physical reset button (docs/ARCHITECTURE.md section 6, item 5 above), but it cannot simply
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
   trip to a second process needed for any of it. A second process
   coordinated over `systemctl` turned out to be real, avoidable
   complexity, once the watcher is allowed to just host the
   provisioning attempt itself instead of merely starting and
   stopping a separate one.

   The 3-6s action starts a new attempt if none is running, or extends
   its bounded AP window if one already is (`device/app.py`'s
   `TETON_AP_WINDOW_S` and `_exit_after_ap_window_expires`), not just a
   read-only check as its first version was: this is what turns the
   button into an actual replacement for the PIN's "a human is at the
   device right now" property (item 2 above), rather than something
   sitting next to it. The 6+s factory-reset action stops any attempt
   that happens to be running, then calls the same
   `ProvisioningSession.factory_reset()` this document's item 3
   describes, and deliberately stops there: it does not bring the AP
   back up itself. An earlier version of this did restart straight
   into a fresh AP, which meant factory reset was the one way to get a
   live AP without ever holding the button for the 3-6s window every
   other case requires. Fixed: the device is now left exactly as a
   never-provisioned one, no AP, waiting for the next 3-6s press, same
   as any other case.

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
   Fixed, along with an unrelated test-isolation bug it surfaced
   along the way.

   This also settles a question worth asking explicitly: should
   `factory_reset()` itself require more than physical access to the
   button? Section 3's own threat model already answers this for the
   AP password and PIN: a person with physical access has exactly the
   same information a legitimate technician does, and no
   protocol-level check can tell them apart. The same holds for a
   local button press. The factory-provisioned-secret-over-mutual-TLS
   idea floated as future work in docs/ARCHITECTURE.md section 3 does not actually close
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
   override for one it still picks wrong on, found during a real-hardware
   session.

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
   it shuts the servers down.

   **The PIN removal itself.** Everything above fixed gaps in how the
   button behaves alongside the PIN. With the provisioned-gate fix
   landed and confirmed on real hardware, the PIN credential check in
   `provisioning_session.receive_credentials()` has now actually been
   removed, not just discussed as a future possibility
   the way items 1-3 above frame it: `/api/provision` no longer takes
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
   `receive_credentials()` for the full change, including the tests
   added to guard against the PIN quietly coming back.

   F12 on the actual Ubuntu laptop has since been validated
   end to end, including the four fixes above and the PIN removal
   itself, which joined a real facility network with no PIN anywhere
   in the request; see `docs/BUTTON_TESTING.md` for how to build,
   install, and exercise the flow yourself. A real GPIO button has still not
   been tried, only the keyboard stand-in described above.

   This flow (button instead of PIN) is what `master` now ships. It
   was developed on `feature/button-instead-of-pin` and merged once
   real-hardware validation above was confirmed; the PIN-based flow
   this section's items 1-3 describe is no longer what runs, kept here
   as the design history that led to this one, not as a description of
   current behavior.

   This also feeds directly into docs/ARCHITECTURE.md section 6 item 3's fleet audit trail: "device
   #137 was factory reset at 14:32 by a technician" is exactly the kind
   of event that reporting path would need to carry to Smith, alongside
   "device #137 was provisioned." Locally, `scripts/factory_reset.sh`
   now logs its own run to the system journal (`logger`, tagged
   `teton-factory-reset`), so a reset is at least recorded today
   (`journalctl -t teton-factory-reset`), even before the always-on
   watcher and the fleet-reporting side of this exist.

4. **Production-hardening gaps this exercise does not attempt, and what
   commercial fleet platforms add that this does not.** Three gaps worth
   naming explicitly, since a reviewer comparing this to a commercial
   IoT fleet product (balena, AWS IoT Device Management, Azure IoT
   Hub's Device Provisioning Service) would reasonably ask about all
   three:

   - **No fleet-level remote management.** No OTA delivery, no remote
     shell/VPN tunnel into a device, no central dashboard. Item 3 above
     already proposes the audit-trail hook this would attach to
     (status reported to Smith); building the actual remote-management
     plane on top of that hook is a deliberate scope boundary given the
     brief, not an oversight. Worth noting the core mechanism this
     repo does build, a temporary AP plus captive portal for
     first-contact credential handoff, is the same pattern balena's
     own open-source `wifi-connect` project uses for this exact
     problem. This repo's version adds a layer that one does not: an
     encrypted, fingerprint-authenticated handoff rather than a plain
     HTTP form with no device authentication at all.
   - **No OS/firmware integrity chain.** Nothing here verifies the
     device is running an unmodified, trusted OS image: no secure boot
     (a signed U-Boot/UEFI chain anchored in a hardware root of
     trust), no signed rootfs, no A/B rollback protection against
     reverting to an older, vulnerable image. This matters more here
     than in a typical IoT device, because this specific device
     handles facility Wi-Fi credentials, and docs/ARCHITECTURE.md section 6 item 5's persistent-data
     partition design for the provisioned marker and connection
     profile means that even a verified, signed rootfs would still
     leave those credentials on an unverified writable partition,
     reachable by anyone with physical access to a compromised unit.
     Out of scope for the same reason the rest of this section is:
     this needs a BSP/bootloader layer this repo does not have, not a
     quick addition.
   - **No stated regulatory posture.** A device handling Wi-Fi
     credentials in a hospital, reachable from whatever network
     segment that Wi-Fi reaches, sits squarely inside what FDA's
     premarket cybersecurity guidance and IEC 62443 (industrial and
     medical network security) both expect a documented posture for: a
     software bill of materials, a vulnerability-disclosure and
     patching process, and evidence of threat modeling like section
     3's own analysis. This repo has the threat modeling. It does not
     claim compliance with either framework, since that is a process
     and paperwork exercise as much as a technical one, well outside a
     take-home's scope.

   Item 1's fixed per-unit identity key already covers a fourth
   comparable gap, a factory-provisioned device identity equivalent to
   what AWS IoT's or Azure DPS's zero-touch provisioning both rely on,
   and the honest reason it stops at a design rather than an
   implementation is the same as here: it needs a secure element, or
   at minimum a persisted on-device key, and no hardware available to
   this exercise has one to validate against.

5. **What happens when the facility changes its Wi-Fi password after
    devices are already provisioned.** Two different failure shapes
    hide behind "the connection drops," and they need different
    answers.

    A short, transient drop (a flaky hospital access point, a few
    minutes of bad radio) needs no code change here at all.
    `_write_target_connection_profile` writes the target network as an
    ordinary NetworkManager keyfile connection with no explicit
    `autoconnect` setting, which means NetworkManager's own default,
    `autoconnect=true`, applies: NetworkManager itself retries and
    reconnects to a known-good profile on its own. This project's job
    ends the moment it successfully joins and writes the provisioned
    marker, exactly as `device/app.py`'s own "Provisioning succeeded,
    exiting in 5s" and the shutdown that follows it implies. Relying
    on an implicit default for something this specific is worth making
    literal in the keyfile rather than leaving it to NetworkManager's
    current defaults, a one-line, low-risk change not yet made here.

    A genuine password rotation is a different, harder problem,
    because the device loses its only network path the moment it
    happens. Once the stored PSK stops matching, NetworkManager cannot
    authenticate to the facility network at all. There is no partial
    connectivity to push a new credential over. Re-provisioning
    through the existing flow, factory reset plus the full
    QR/fingerprint exchange, works, but means a technician physically
    visiting every affected device, which for 200 devices on one
    rotation is the same five-hour, one-technician-per-device problem
    docs/ARCHITECTURE.md section 6 item 1 already describes for first commissioning,
    now triggered by routine IT policy instead of a one-time rollout.

    Three answers, in order of how much they change the current
    design:

    1. **Recommended for a real deployment, not attempted here.** Do
       not rely on a single shared facility PSK for 200 medical
       devices in the first place. WPA2/3-Enterprise with 802.1X
       against a RADIUS server gives each device its own credential
       (item 1's per-device identity key would fit naturally as that
       credential), so a password rotation for one compromised or
       decommissioned device never touches the other 199, and "rotate
       the facility password" as a fleet-wide event stops existing in
       the form this question assumes. This is a bigger architectural
       change than this project's current PSK-based design, and it is
       the honest answer if asked live: the right fix sits upstream of
       this code, in how the facility network itself is run, not in
       anything this repo could patch.
    2. **Within the current PSK model, a proactive push through Smith,
       before the cut, not after.** This needs the same fleet link
       docs/ARCHITECTURE.md section 6 item 3 already proposes. Facility IT provides the new password
       to Smith ahead of a planned rotation; Smith pushes it to each
       device over its still-working old connection, authenticated by
       the device's own identity key from item 1, and the device
       stores it as a pending credential rather than overwriting the
       live one; IT only cuts the old password once Smith's dashboard
       shows most or all devices have acknowledged the new one. This
       turns the one-by-one visit from "after everyone is already
       broken" into "before anyone is," leaving a shrinking exception
       list of stragglers (a device powered off during the window, for
       instance) instead of all 200 devices at once.
    3. **A narrower device-side fallback for the stragglers in (2), or
       for a deployment with no Smith link at all.** Rather than
       requiring a full factory reset, meant for "this device is being
       reassigned or decommissioned," a heavier action than "the
       password changed," a device could distinguish a sustained,
       repeated WPA authentication failure (the same
       `802-11-wireless-security.psk`/`psk mismatch` signal docs/ARCHITECTURE.md section 4
       already discusses, persisting past some threshold such as ten
       minutes, not a single blip) from an ordinary transient drop, and
       only then reopen a short, loudly-logged setup AP again asking
       for a fresh password, reusing the device's existing identity
       rather than treating this as first-time commissioning. Not
       implemented here: it needs a new state distinct from the simple
       `FAILED` this project already has, and real care not to have
       200 devices pop an unauthenticated AP across a hospital wing on
       every ordinary radio hiccup, which is exactly the risk
       docs/ARCHITECTURE.md section 6 item 5 already flags for the existing provisioned-gate
       design.

6. **Mode indication for a screenless device: what an LED would need to
    communicate, not implemented here.** This repo's test hardware
    always has a screen or console, so nothing here currently needs a
    status LED, and none is wired up. For hardware with neither, the
    states a technician would need signaled without reading any text
    are:

    - Idle, already provisioned (production mode): off, or a steady
      "on" color, matching the existing provisioned-gate design,
      nothing to see because nothing is expected to need seeing.
    - Setup AP open, waiting for a configurator: a distinct pattern the
      moment the AP comes up, the LED equivalent of today's QR and
      fingerprint banner, so a technician knows the device is now
      reachable.
    - Attempting to join the real network (`CONNECTING` in section
      4's state machine): a different pattern, distinct from "waiting
      for a technician."
    - A failed join, AP reopened for retry (`FAILED` in the same state
      machine): a clear failure pattern, so a technician knows to
      retry without reading a log.
    - Factory reset in progress: a distinct, intentionally
      hard-to-trigger-by-accident pattern, since this action is
      destructive and must not be ambiguous with the shorter
      open-AP hold.

    None of this replaces the identity key or button items 1-3 already
    cover. A status LED only ever indicates state, it is not itself a
    secret or a proof of presence, so it carries no part of section
    3's trust model. It also would not need to be unique per device
    the way the factory label is: a blink pattern, unlike a
    fingerprint, could legitimately be identical firmware behavior
    across all 200 units, since it reveals nothing an attacker could
    use. Not implemented here for the same reason item 1's identity
    key is not: there is no hardware available to this exercise with
    addressable LEDs to validate it against, and specifying an exact
    color/timing mapping without real hardware to test on would be
    guessing, not designing.

