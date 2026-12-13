# CLAUDE.md

Context for any Claude Code session working in this repository. Keep this
file short: every line here should change how an agent acts, otherwise it
belongs in `docs/ARCHITECTURE.md` or `README.md` instead.

## What this is

A Wi-Fi provisioning flow for a Teton Device: a temporary Wi-Fi access
point + a browser/CLI configurator, with X25519 + AES-256-GCM
application-layer encryption on top of WPA2. Full design rationale is in
`docs/ARCHITECTURE.md`, do not duplicate it here.

## Current status

- Protocol logic, crypto, HTTP server, browser app, and CLI configurator:
  built and tested (`TETON_SIMULATE=1`, the default). Full `pytest`
  suite passing, no skips.
- Real hardware (actually creating a Wi-Fi AP and joining a real network
  with `nmcli`): **verified**, on a native Ubuntu install with a real
  Wi-Fi adapter, `TETON_SIMULATE=0`, confirmed with
  `nmcli connection show --active`. That run surfaced several real bugs
  (hardcoded `192.168.4.1` vs NetworkManager's actual hotspot IP, a
  stale nmcli scan cache right after leaving AP mode, the configurator
  page freezing after a successful join, `start_access_point()` failing
  with "IP configuration could not be reserved" when the interface was
  already holding a lease from an unrelated connection), all fixed and
  covered by tests. See `docs/ARCHITECTURE.md` and the project notes doc
  for detail.
- Captive portal (QR auto-joins the AP, device answers OS connectivity
  probes to pop up the setup page automatically): tested on a real
  Ubuntu 26.04 LTS laptop and an iPhone, which surfaced a real bug: the
  SIGHUP used to make dnsmasq re-read the DNS hijack file did nothing
  on this system, confirmed with `dig` against the AP's own dnsmasq.
  Fixed by writing the hijack file before the AP's dnsmasq exists
  (`NetworkManager.prestage_captive_dns`) and only bouncing the AP
  connection (`_restart_dnsmasq`) when the real gateway IP differs from
  the guessed default, verified with `dig` resolving correctly on real
  hardware afterward. Covered by tests in `tests/test_network_manager.py`.
  The automatic phone pop-up itself is still not fully confirmed: on
  the test iPhone it never appeared, which is documented on Apple's own
  developer forums as more likely when joining via QR code specifically
  and on current iOS generally. See `docs/ARCHITECTURE.md` section 3
  for exactly what is and is not confirmed, and the manual fallback
  that is kept for this reason.
- `/api/provision` hardening (known DoS finding, see project notes doc):
  per-source-IP rate limiting (`PROVISION_RATE_LIMIT_MAX_ATTEMPTS` in
  `device/app.py`) plus a one-time setup PIN, shown only on the device's
  own screen and never served by any API endpoint (`device/
  provisioning_session.py`, `device/qr_display.py`), required on every
  `/api/provision` call. Built and tested. This closes the gap for an
  attacker who never had physical access to the device; it does not,
  and architecturally cannot, defend against someone who can see the
  device's own screen, since they read the same PIN a real technician
  would — see `docs/ARCHITECTURE.md`'s trust-model section for why.
  Not yet verified on real hardware beyond what `scripts/demo.sh`
  exercises.
- Real facility Wi-Fi password no longer passed to `nmcli` as a command
  argument. `connect_to_network()` now writes it into a `0600`
  NetworkManager keyfile (`_write_target_connection_profile` in
  `device/network_manager.py`) and only runs `nmcli connection up`,
  closing the `/proc/<pid>/cmdline` exposure window this file used to
  list as a known gap. Built and tested
  (`tests/test_network_manager.py`). The setup AP's own one-time
  password is unaffected, by design, see `docs/ARCHITECTURE.md` section
  3.
- `systemd/teton-provisioning.service`: a unit for running
  `device/app.py` under systemd with `Restart=on-failure`, validated
  with `systemd-analyze verify` and covered by
  `tests/test_systemd_unit.py`. Per-machine config (currently just the
  Wi-Fi interface name) is deliberately kept out of the unit itself, in
  an optional `EnvironmentFile=` (`systemd/teton-provisioning.env.example`),
  so the same unit ships unchanged across a fleet image — see
  `docs/ARCHITECTURE.md` section 6. The unit also only starts when the
  device is not already provisioned
  (`ConditionPathExists=!/var/lib/teton-provisioning/provisioned`, set by
  `device/provisioning_session.py` on a real successful join);
  `scripts/factory_reset.sh` reverses this for a demo or a real reset.
  Not yet installed/tested on the actual Teton device hardware: the unit
  file's own syntax is verified (`systemd-analyze verify`), and
  `scripts/build_deb.sh`'s install/remove/purge cycle is tested for real
  with `dpkg`/`apt` (`tests/test_build_deb_script.py`), but neither
  confirms systemd actually starts, skips, or restarts this specific
  service correctly on a real boot, since nothing here runs under an
  actual systemd PID 1.
- `scripts/build_deb.sh`: builds a `.deb` (plain `dpkg-deb`, no
  debhelper) packaging only `device/` plus the systemd unit and env
  file, as one more optional, fully reversible install path alongside
  the manual `cp` steps and plain `python3 app.py` — see README.md.
- Full real end to end provisioning, achieved and confirmed: the device
  joined a real facility network (`ssid=Bunkeren`) and reached
  `ip=192.168.1.27`, with `provisioning_session.py` writing the
  provisioned marker. The first join attempt that day failed with
  `nmcli failed: ... Secrets were required, but not provided`, right
  after `connect_to_network()` deleted and rewrote the
  `teton-target-network` keyfile and reloaded it. The existing fallback
  in `provisioning_session.py` (restart the setup AP so the technician
  can retry) caught this and the retry succeeded immediately after,
  same credentials, no other change. Root cause not confirmed: the
  error's wording is nmcli reporting the secret as absent, not wrong,
  which rules out a mistyped Wi-Fi password (that only surfaces as an
  authentication failure once nmcli has a secret to try). Leading
  theory is a brief window where nmcli does not yet see the secret from
  a keyfile connection that was just deleted and rewritten under the
  same name, before `connection reload` settles. Fixed in
  `connect_to_network()`: it now waits for nmcli's own view of the
  connection to report the secret as loaded before calling
  `connection up` (`_wait_for_secret_loaded`), and if the join still
  fails with this exact message, deletes, rewrites, and retries once
  more before giving up, mirroring the `_wait_for_device_disconnected`
  pattern used for the AP-start races above. Covered by
  `tests/test_network_manager.py`. Root cause still not fully confirmed
  (nothing here runs under real `nmcli` in CI), so this is a mitigation
  for the observed symptom, not a proven fix; if it recurs on real
  hardware despite this, that is worth a closer look at NetworkManager's
  own logs at the moment of failure.
- A second full real-hardware run confirmed the same join again
  (`ssid=Bunkeren`, `ip=192.168.1.27`, provisioned marker present with
  the new session's device ID), this time with no join failure. The
  join itself was never seen in a live log, though: the terminal used
  to watch `app.py` was an SSH session into the device's own IP on
  `wlo1`, the same interface the test reconfigures twice (down to host
  the setup AP, then down again to join the real network). One of
  those switches silently broke the SSH connection partway through;
  the SSH client did not report it until a later keystroke was sent,
  by which point the whole run had already finished. Nothing was wrong
  in the provisioning flow, the dropped session just stopped relaying
  output. Confirmed after the fact with `ps aux` and
  `cat /var/lib/teton-provisioning/provisioned` instead of the live
  log. Lesson for testing, not a code fix: don't watch `app.py` over
  SSH into the device's own Wi-Fi-connected address, since the run
  itself takes that address away twice. Watch it from the device's own
  local screen and keyboard instead.
- Third real-hardware run found a genuine bug: after a factory reset and
  a fresh `app.py` start, the phone associated with the new setup AP at
  the Wi-Fi layer (confirmed in its own Wi-Fi settings) but never got an
  IP address, so it had no route to the device at all, not even by
  typing `https://10.42.0.1:8443` into Safari directly. The device's own
  DNS hijack was confirmed working at the same time
  (`dig @10.42.0.1 captive.apple.com` correctly returned `10.42.0.1`),
  which narrowed it to DHCP rather than DNS. Root cause, confirmed by
  reading `/var/lib/NetworkManager/dnsmasq-wlo1.leases` directly: that
  lease database is keyed by interface, not by which AP connection
  (name/SSID) is currently using it, and `stop_access_point()` never
  cleared it. A lease from an earlier AP session that day was still on
  disk and not yet expired, and with the setup AP's own
  `dhcp-lease-max=1` limit, that one stale lease was enough to make the
  new dnsmasq refuse every DHCP request on this run, phone included.
  Fixed: `remove_single_client_limit()` now also deletes
  `dnsmasq-<interface>.leases` for the AP's interface, so every fresh AP
  session starts with an empty lease table, not just a reset
  `dhcp-lease-max` conf file. Covered by `tests/test_network_manager.py`
  (stale-lease-file clearing, interface-scoping, and failure-is-logged
  cases) and `tests/test_session.py` (call site passes the session's
  interface). Confirmed against the real lease-file line from this
  finding: `1797168908 46:f2:5b:81:8d:4c 10.42.0.130 * 01:46:f2:5b:81:8d:4c`.
  Verified fixed on the same real hardware immediately after: a fresh
  run joined `ssid=Bunkeren` and reached `ip=192.168.1.27` again, this
  time with the phone's automatic captive-portal pop-up firing, the
  join fully visible in a live local log (not lost to a dropped SSH
  session this time), and "Cleared stale DHCP lease database for wlo1"
  logged during teardown exactly as designed.
- The `nmcli ... Secrets were required, but not provided` failure
  (first seen and mitigated with a bounded retry, above) recurred on a
  fourth real-hardware run, this time exhausting that retry: both the
  first attempt and the one retry failed with the exact same message,
  so the technician had to resubmit from a fresh setup-AP session for
  the join to succeed, which it then did on the first try. Root cause
  still not proven (nothing here runs under real `nmcli` in CI), but
  this recurrence ruled out the SSID itself as a factor (`_wait_for_ssid`
  already does an exact-match scan before any join attempt, and that
  had already succeeded both times), narrowing it to the secret
  specifically. Two changes attempted on top of the existing retry,
  both aimed at the same suspected window between writing the keyfile
  and nmcli's own view of it catching up:
  - `_write_target_connection_profile` now writes `psk-flags=0`
    explicitly, instead of leaving NetworkManager to infer the secret's
    storage flag when it parses the file.
  - `connect_to_network()` now runs `nmcli connection load <path>`,
    targeted at the exact file just written, instead of
    `nmcli connection reload`, which rescans every system connection NM
    knows about.
  Covered by `tests/test_network_manager.py` (`psk-flags=0` present in
  the written profile, `connection load <path>` called with the exact
  file path, no more blanket `connection reload`). The bounded retry
  stays in place either way, as a safety net. This has not yet been
  re-tested on real hardware against the actual race; it is a
  reasoned attempt based on how NetworkManager's keyfile plugin and
  secret flags work, not a confirmed fix.
- That re-test happened, on a fifth real-hardware run, with the
  `psk-flags=0`/targeted-load change above already in place: the join
  still failed once with the exact same `Secrets were required, but not
  provided` message, confirming this race is real on this hardware, not
  just a one-off. The pasted terminal log from that run only shows one
  failure block before the technician restarted the setup AP and
  resubmitted roughly a minute later, which then succeeded immediately;
  whether this function's own bounded retry also fired and also failed
  in between, or only the first attempt happened, is not fully clear
  from that log alone. Either way, the only thing that actually
  recovered the join was real wall-clock time plus a fresh AP, not a
  second quick write, so `connect_to_network()` now waits
  `TARGET_RETRY_BACKOFF_S` (5s) before its own retry instead of retrying
  immediately, on the theory that a short deliberate wait buys some of
  what the minute-long human retry got for free. Covered by
  `tests/test_network_manager.py::test_connect_to_network_retries_once_when_nmcli_reports_the_secret_missing`,
  which now also asserts the backoff sleep happens. This is still a
  pragmatic response to what was observed, not a confirmed root-cause
  fix, and still not proven on real hardware against the actual race.
- Added `GET /help`: the full `docs/CONFIGURATION_GUIDE.md` guide,
  rendered live by `device/guide_render.py` and linked from the
  configurator page, so a technician stuck mid-setup has the complete
  walkthrough one tap away with no laptop, repo clone, or internet
  access beyond this device's own setup AP. `docs/CONFIGURATION_GUIDE.pdf`
  is the same content, built once with `scripts/build_docs_pdf.py`
  (pure Python: `markdown` + `xhtml2pdf`, no pandoc/wkhtmltopdf) and
  committed, for anyone who would rather not clone the repo at all.
- While wiring up `/help` to also work on a real `.deb`-installed
  device (so `device/guide_render.py` could find `docs/` at all once
  installed), found and fixed a real, separate, pre-existing bug in
  `scripts/build_deb.sh`: the package only ever copied `device/`,
  never `configurator_web/static/`, which is `device/app.py`'s own
  `STATIC_DIR`. A real install from that package would have 404'd on
  every single page, `GET /` included, not just the new `/help` route;
  `tests/test_build_deb_script.py`'s install/remove/purge test never
  caught it because it never actually requests a page from the
  installed service. Fixed by also packaging `configurator_web/static/`
  and `docs/CONFIGURATION_GUIDE.md` + `docs/images/`, and added
  `test_a_packaged_install_can_actually_serve_its_own_pages`, which
  extracts the real built `.deb` and drives the real extracted
  `app.py` through Flask's test client; confirmed it actually fails
  (404) against the pre-fix script before confirming it passes after.

- `scripts/factory_reset.sh` had a real gap, found while answering "does
  the environment get put back the way it was": it removed the
  provisioned marker and the facility-network connection, but never the
  setup-AP connection (`teton-provisioning-ap`). Since `app.py` has no
  signal handler, killing it before anyone submits credentials leaves
  that AP running indefinitely; a reset run afterward did not clean it
  up either. The documented `.deb` "uninstall" steps had the same gap,
  they never touched any NetworkManager connection profile at all.
  Fixed: `factory_reset.sh` now also deletes `teton-provisioning-ap`,
  and `README.md` has a "Returning the machine to how it was" section
  that points reviewers at it regardless of which install path they
  used. Covered by `tests/test_factory_reset_script.py`.

- Two real bugs found running `./scripts/demo.sh` directly on real
  hardware for the first time (it had only been run in sandboxes
  before): (1) `demo.sh`, `build_docs_pdf.py`, and `build_deb.sh` were
  missing their executable bit, `device_commit_files`-style content
  copies and this environment's own filesystem do not carry Unix
  permissions, so it never surfaced until someone actually ran
  `./scripts/demo.sh` after a real `git clone`. Fixed with
  `git update-index --chmod=+x` on the three files (a plain local
  `chmod` is not enough, it has to be recorded in git's own index to
  survive a fresh clone). (2) `demo.sh` depends on `curl`
  (`/api/debug/pin`), which `setup.sh` never installed; not guaranteed
  present on a minimal/live Ubuntu image. Added to `setup.sh`'s apt
  install line. Covered by `tests/test_demo_script.py` (new) and
  `tests/test_build_docs_pdf_script.py`'s new executable-bit check;
  `test_build_deb_script.py` already had the equivalent check for
  `build_deb.sh`, it just could not catch this until run on a
  filesystem that actually enforces the executable bit.

## Commands

```bash
pip install --break-system-packages -r requirements.txt

# Simulated end-to-end run, no Wi-Fi hardware needed, saves evidence/:
./scripts/demo.sh

# Tests only:
python3 -m pytest tests/ -v

# Real device run (needs real hardware, see README.md):
# app.py generates its own TLS cert on every run, no separate step needed.
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=<iface> python3 app.py
```

## Conventions

- All crypto lives in `device/crypto_utils.py` only. Do not inline
  ECDH/AES-GCM logic anywhere else, including in the browser JS — the
  browser side intentionally mirrors this module's primitives exactly
  (X25519 via tweetnacl, HKDF + AES-GCM via native WebCrypto) so the two
  stay wire-compatible. If you change one side's crypto parameters
  (HKDF info string, AES tag length, nonce size), change the other side
  in the same commit.
- Real I/O that needs actual Wi-Fi hardware goes through
  `device/network_manager.py`'s `NetworkManager` class, which has a
  `simulate` flag. Never call `nmcli` directly from anywhere else; new
  hardware operations should be added as methods there, with a simulated
  branch, so the test suite keeps working without hardware.
- `device/provisioning_session.py` is the one place the state machine
  lives. Both `device/app.py` (Flask) and `tests/test_session.py` drive
  it the same way — do not duplicate state-machine logic into the Flask
  route handlers.

## Quality gates (read before changing crypto, auth, or state-machine code)

Per Robert C. Martin's current public position on agentic coding
(2026): review by automated gate, not necessarily line-by-line, but the
gate has to actually exist and actually run. These are this repo's
gates. A change that doesn't pass all of them is not done, regardless
of how it looks:

1. `python3 -m pytest tests/ -v` passes, 100%, no skips added to make it
   pass.
2. These specific tests must keep existing and must keep failing on
   broken input — they are the actual security guarantees of this
   project, not incidental coverage:
   - `test_tampered_ciphertext_is_rejected`
   - `test_wrong_session_key_cannot_decrypt`
   - `test_ciphertext_never_contains_plaintext_password`
   If you find yourself wanting to loosen or delete one of these to make
   a change pass, the change is wrong, not the test.
3. No real Wi-Fi password, API key, or token ever appears in a commit,
   in `evidence/`, or in a log file. Only the literal strings already
   used for demos (`HospitalWing-Main`, `S3cur3-...-Pass!`-style
   placeholders) are allowed in committed examples.
4. The fingerprint-confirmation step (human compares the code shown on
   the configurator to the one on the device) is the only defense
   against a rogue access point in this design. Do not add a "skip
   verification" path outside of `--yes`/test harnesses, and never wire
   `--yes` into the real browser flow.
5. `device/gen_cert.py` output (`device.crt`, `device.key`) and
   `device/pairing_qr.png` must never be committed — they're
   regenerated per run and are already in `.gitignore`. If you add
   another generated secret/artifact file, add it to `.gitignore` in the
   same commit.

## Known gaps, intentionally left for later

- No fleet-level audit/reporting (status callback to Smith). Scaling
  notes are in `docs/ARCHITECTURE.md` section 6; don't build this
  speculatively until it's actually needed.
- ~~`device/app.py` never exits on its own after a successful join~~
  Fixed: `provisioning_session.py` now sets a `connected_event` only on
  an actual successful join (never on a failed attempt, including one
  about to be retried), and `app.py`'s `run()` starts a background
  thread (`_exit_after_success`) that waits on it, waits
  `TETON_EXIT_GRACE_S` seconds (default 5, generous margin over
  `app.js`'s 1s status-poll interval) so the configurator's last
  `/api/status` poll can still land on "connected", then calls
  `.shutdown()` on both the main HTTPS server and the captive-portal
  server (both now built with `werkzeug.serving.make_server()` instead
  of Flask's `app.run()`/`captive_app.run()`, specifically so a server
  object with a real, version-stable `.shutdown()` exists to call from
  another thread). The process then exits cleanly (status 0), which is
  what `Restart=on-failure` (not `always`) in
  `systemd/teton-provisioning.service` was already written to expect.
  Settable to the old always-on behavior with `TETON_EXIT_ON_SUCCESS=0`.
  Covered by `tests/test_session.py` (event set only on real success)
  and `tests/test_app.py` (`_exit_after_success` actually stops two
  real werkzeug servers bound to ephemeral ports). Not yet re-verified
  on real hardware; the simulate-mode tests exercise the shutdown
  mechanism itself, not a real NetworkManager join triggering it.
- Werkzeug's own dev server is still what runs in production here
  (`WARNING: This is a development server...` is visible in every
  real-hardware log in this file). Fine for one technician at a time,
  which is the only case this project targets, but swap for
  `waitress` or `gunicorn` before this ever needs to serve more than
  one session at once.
