# CLAUDE.md

Context for any Claude Code session working in this repository. Keep this
file short: every line here should change how an agent acts, otherwise it
belongs in `docs/ARCHITECTURE.md` or `README.md` instead. This file states
current, forward-looking facts only, not the history of how each was
found.

## What this is

A Wi-Fi provisioning flow for a Teton Device: a temporary Wi-Fi access
point + a browser/CLI configurator, with X25519 + AES-256-GCM
application-layer encryption on top of WPA2. Full design rationale is in
`docs/ARCHITECTURE.md`, do not duplicate it here either.

## Current status

- Protocol logic, crypto, HTTP server, browser app, and CLI configurator:
  built and tested (`TETON_SIMULATE=1`, the default). Full `pytest`
  suite passing, no skips.
- Real hardware: AP creation, real network join, captive portal,
  `/help`, auto-exit on success, and factory reset have all been
  confirmed end to end on a real Ubuntu laptop.
- One item is not fully closed: the `nmcli ... Secrets were required,
  but not provided` race on the target-network join. Mitigated with a
  deliberate backoff (`TARGET_RETRY_BACKOFF_S` in
  `device/network_manager.py`) before the existing retry, not a
  confirmed root-cause fix; a real-hardware retest reproduced it again
  with the backoff in place, so treat it as still open. Do not remove
  or shorten that backoff without re-testing on real hardware.
- The automatic captive-portal pop-up is confirmed working end to end
  on a real iPhone. A real Android phone (Samsung Galaxy S8) did not
  auto-pop-up after the QR scan, but completed a real provisioning
  through the manual fallback. See `docs/ARCHITECTURE.md` section 3.
- `systemd/teton-provisioning.service` and `scripts/build_deb.sh`: unit
  syntax verified (`systemd-analyze verify`), install/remove/purge cycle
  tested for real with `dpkg`/`apt` (`tests/test_build_deb_script.py`),
  but neither has actually run under a real systemd PID 1 or been
  installed on the Teton device hardware itself.
- `TETON_EXIT_ON_SUCCESS=0` restores the old always-on behavior if
  `app.py`'s auto-exit after a successful join is ever not wanted.

## Commands

```bash
pip install --break-system-packages -r requirements.txt

# Simulated end-to-end run, no Wi-Fi hardware needed, saves evidence/:
./scripts/demo.sh

# Tests only:
python3 -m pytest tests/ -v

# Manual device run, demo/dev only, no button gate (needs real hardware,
# see README.md). app.py generates its own TLS cert on every run, no
# separate step needed.
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=<iface> python3 app.py

# The real-hardware path instead runs device/button_listener.py under
# systemd/teton-provisioning.service (see README.md's "Installing as a
# systemd service" section): a 3-6s button hold opens the AP, 6+ seconds
# factory-resets. There is no PIN anymore; the button hold is what
# proves physical presence (docs/DESIGN_DISCUSSION.md item 3).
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

- The setup button is a held keyboard key (evdev), not a real GPIO
  button; see `device/button_listener.py` and
  `docs/CONFIGURATION_GUIDE.md`.
- No status LED. This repo assumes a screen/console is always
  available to show the QR, fingerprint, and state; a screenless
  device would need both a fixed factory-printed identity key (not the
  session's ephemeral one) and a status LED communicating mode, see
  `docs/DESIGN_DISCUSSION.md` items 1 and 6. Neither is
  implemented, since no test hardware available here has either a
  secure element or addressable LEDs to validate a design against.
- No fleet-level audit/reporting (status callback to Smith). Scaling
  notes are in `docs/ARCHITECTURE.md` section 6; don't build this
  speculatively until it's actually needed.
- Werkzeug's own dev server is still what runs in production here
  (`WARNING: This is a development server...` is visible in every
  real-hardware log in this file). Fine for one technician at a time,
  which is the only case this project targets, but swap for
  `waitress` or `gunicorn` before this ever needs to serve more than
  one session at once.
- A failed join's retry does not extend the overall 300s AP window
  (`AP_WINDOW_S`). `provisioning_session.py` restarts the setup AP for
  the retry, but only `Attempt.extend_window()` in `app.py` pushes the
  window deadline out, and that is only ever called from a repeated
  button press while the AP is already up. A retry late in the window
  can get cut off by the window's own unrelated expiry. Confirmed on
  real hardware, see `docs/ARCHITECTURE.md` section 4. Workaround needs
  no code change: press the button again for a fresh 300s window.
