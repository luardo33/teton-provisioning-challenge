# Development log

A chronological record of the real bugs found while building and testing
this project, mostly on real hardware, how each was diagnosed, and what
was actually fixed versus mitigated. Written for a human reader, a
reviewer curious about the process behind this submission, not for an
agent working in this repo day to day, see `CLAUDE.md` for that: a short
file of current state and conventions, deliberately kept free of this
history so it stays something worth reading in full.

This project was built with heavy use of Claude (Anthropic's AI
assistant) throughout design, implementation, debugging, and
documentation, which the assignment brief explicitly invites. This log
is the evidence of that process rather than a claim about it: real
failures on real hardware, root-caused as far as the available evidence
allowed, with every entry below marked plainly as confirmed, mitigated,
or still open. Nothing here is overstated.

## Build and simulated testing

Protocol logic, crypto, the HTTP server, the browser app, and the CLI
configurator were built and tested with `TETON_SIMULATE=1` (the
default) first: no real Wi-Fi hardware involved, the full `pytest` suite
passing with no skips, before any of this ever touched a real device.

## First real-hardware run

Real hardware, actually creating a Wi-Fi AP and joining a real network
with `nmcli`, confirmed on a native Ubuntu install with a real Wi-Fi
adapter, `TETON_SIMULATE=0`, confirmed with `nmcli connection show
--active`. That first run surfaced several real bugs: a hardcoded
`192.168.4.1` instead of NetworkManager's actual hotspot IP, a stale
nmcli scan cache right after leaving AP mode, the configurator page
freezing after a successful join, and `start_access_point()` failing
with "IP configuration could not be reserved" when the interface was
already holding a lease from an unrelated connection. All fixed and
covered by tests; see `docs/ARCHITECTURE.md` for the design these fixes
sit inside.

## Captive portal: the DNS hijack that didn't take effect

The captive portal (QR auto-joins the AP, the device answers OS
connectivity probes to pop up the setup page automatically) was tested
on a real Ubuntu 26.04 LTS laptop and an iPhone, which surfaced a real
bug: the SIGHUP used to make dnsmasq re-read the DNS hijack file did
nothing on this system, confirmed with `dig` against the AP's own
dnsmasq. Fixed by writing the hijack file before the AP's dnsmasq exists
(`NetworkManager.prestage_captive_dns`) and only bouncing the AP
connection (`_restart_dnsmasq`) when the real gateway IP differs from
the guessed default, verified with `dig` resolving correctly on real
hardware afterward. Covered by tests in `tests/test_network_manager.py`.

The automatic phone pop-up itself is still not fully confirmed: on the
test iPhone it never appeared, which is documented on Apple's own
developer forums as more likely when joining via QR code specifically
and on current iOS generally. See `docs/ARCHITECTURE.md` section 3 for
exactly what is and is not confirmed, and the manual fallback that is
kept for this reason.

## Closing a known DoS finding

`/api/provision` hardening: per-source-IP rate limiting
(`PROVISION_RATE_LIMIT_MAX_ATTEMPTS` in `device/app.py`) plus a one-time
setup PIN, shown only on the device's own screen and never served by any
API endpoint (`device/provisioning_session.py`, `device/qr_display.py`),
required on every `/api/provision` call. Built and tested. This closes
the gap for an attacker who never had physical access to the device; it
does not, and architecturally cannot, defend against someone who can see
the device's own screen, since they read the same PIN a real technician
would, see `docs/ARCHITECTURE.md`'s trust-model section for why.

## Facility Wi-Fi password off the command line

The real facility Wi-Fi password is no longer passed to `nmcli` as a
command argument. `connect_to_network()` now writes it into a `0600`
NetworkManager keyfile (`_write_target_connection_profile` in
`device/network_manager.py`) and only runs `nmcli connection up`,
closing the `/proc/<pid>/cmdline` exposure window this project used to
have. Built and tested (`tests/test_network_manager.py`). The setup AP's
own one-time password is unaffected, by design, see
`docs/ARCHITECTURE.md` section 3.

## systemd unit and the `.deb` package

`systemd/teton-provisioning.service`: a unit for running `device/app.py`
under systemd with `Restart=on-failure`, validated with
`systemd-analyze verify` and covered by `tests/test_systemd_unit.py`.
Per-machine config (currently just the Wi-Fi interface name) is
deliberately kept out of the unit itself, in an optional
`EnvironmentFile=` (`systemd/teton-provisioning.env.example`), so the
same unit ships unchanged across a fleet image, see
`docs/ARCHITECTURE.md` section 6. The unit also only starts when the
device is not already provisioned
(`ConditionPathExists=!/var/lib/teton-provisioning/provisioned`, set by
`device/provisioning_session.py` on a real successful join);
`scripts/factory_reset.sh` reverses this for a demo or a real reset.

`scripts/build_deb.sh` builds a `.deb` (plain `dpkg-deb`, no debhelper)
packaging `device/` plus the systemd unit and env file, as one more
optional, fully reversible install path alongside the manual `cp` steps
and plain `python3 app.py`, see `README.md`.

Neither the unit nor the package has actually run under a real systemd
PID 1 on the Teton device hardware itself: the unit file's own syntax is
verified (`systemd-analyze verify`), and `scripts/build_deb.sh`'s
install/remove/purge cycle is tested for real with `dpkg`/`apt`
(`tests/test_build_deb_script.py`), but neither confirms systemd
actually starts, skips, or restarts this specific service correctly on
a real boot.

## First full real end-to-end join, and the nmcli secrets race (first occurrence)

Full real end-to-end provisioning, achieved and confirmed: the device
joined a real facility network (`ssid=Bunkeren`) and reached
`ip=192.168.1.27`, with `provisioning_session.py` writing the
provisioned marker. The first join attempt that day failed with `nmcli
failed: ... Secrets were required, but not provided`, right after
`connect_to_network()` deleted and rewrote the `teton-target-network`
keyfile and reloaded it. The existing fallback in
`provisioning_session.py` (restart the setup AP so the technician can
retry) caught this and the retry succeeded immediately after, same
credentials, no other change.

Root cause not confirmed: the error's wording is nmcli reporting the
secret as absent, not wrong, which rules out a mistyped Wi-Fi password
(that only surfaces as an authentication failure once nmcli has a secret
to try). Leading theory is a brief window where nmcli does not yet see
the secret from a keyfile connection that was just deleted and rewritten
under the same name, before `connection reload` settles. Fixed in
`connect_to_network()`: it now waits for nmcli's own view of the
connection to report the secret as loaded before calling `connection
up` (`_wait_for_secret_loaded`), and if the join still fails with this
exact message, deletes, rewrites, and retries once more before giving
up, mirroring the `_wait_for_device_disconnected` pattern used for the
AP-start races above. Covered by `tests/test_network_manager.py`. Root
cause still not fully confirmed, nothing here runs under real `nmcli` in
CI, so this was a mitigation for the observed symptom, not a proven fix.

## A testing lesson, not a code bug: watching the device over its own Wi-Fi

A second full real-hardware run confirmed the same join again
(`ssid=Bunkeren`, `ip=192.168.1.27`, provisioned marker present with the
new session's device ID), this time with no join failure. The join
itself was never seen in a live log, though: the terminal used to watch
`app.py` was an SSH session into the device's own IP on `wlo1`, the same
interface the test reconfigures twice (down to host the setup AP, then
down again to join the real network). One of those switches silently
broke the SSH connection partway through; the SSH client did not report
it until a later keystroke was sent, by which point the whole run had
already finished. Nothing was wrong in the provisioning flow, the
dropped session just stopped relaying output. Confirmed after the fact
with `ps aux` and `cat /var/lib/teton-provisioning/provisioned` instead
of the live log. Lesson for testing, not a code fix: don't watch
`app.py` over SSH into the device's own Wi-Fi-connected address, since
the run itself takes that address away twice. Watch it from the
device's own local screen and keyboard instead.

## Third real-hardware run: a stale DHCP lease

A third real-hardware run found a genuine bug: after a factory reset and
a fresh `app.py` start, the phone associated with the new setup AP at
the Wi-Fi layer (confirmed in its own Wi-Fi settings) but never got an
IP address, so it had no route to the device at all, not even by typing
`https://10.42.0.1:8443` into Safari directly. The device's own DNS
hijack was confirmed working at the same time (`dig @10.42.0.1
captive.apple.com` correctly returned `10.42.0.1`), which narrowed it to
DHCP rather than DNS.

Root cause, confirmed by reading
`/var/lib/NetworkManager/dnsmasq-wlo1.leases` directly: that lease
database is keyed by interface, not by which AP connection (name/SSID)
is currently using it, and `stop_access_point()` never cleared it. A
lease from an earlier AP session that day was still on disk and not yet
expired, and with the setup AP's own `dhcp-lease-max=1` limit, that one
stale lease was enough to make the new dnsmasq refuse every DHCP
request on this run, phone included. Fixed: `remove_single_client_limit()`
now also deletes `dnsmasq-<interface>.leases` for the AP's interface, so
every fresh AP session starts with an empty lease table, not just a
reset `dhcp-lease-max` conf file. Covered by `tests/test_network_manager.py`
(stale-lease-file clearing, interface-scoping, and failure-is-logged
cases) and `tests/test_session.py` (call site passes the session's
interface). Confirmed against the real lease-file line from this
finding: `1797168908 46:f2:5b:81:8d:4c 10.42.0.130 * 01:46:f2:5b:81:8d:4c`.
Verified fixed on the same real hardware immediately after: a fresh run
joined `ssid=Bunkeren` and reached `ip=192.168.1.27` again, this time
with the phone's automatic captive-portal pop-up firing, the join fully
visible in a live local log, and "Cleared stale DHCP lease database for
wlo1" logged during teardown exactly as designed.

## The nmcli secrets race, recurrence two: `psk-flags` and a targeted load

The `nmcli ... Secrets were required, but not provided` failure
recurred on a fourth real-hardware run, this time exhausting the
existing retry: both the first attempt and the one retry failed with
the exact same message, so the technician had to resubmit from a fresh
setup-AP session for the join to succeed, which it then did on the
first try. Root cause still not proven, nothing here runs under real
`nmcli` in CI, but this recurrence ruled out the SSID itself as a factor
(`_wait_for_ssid` already does an exact-match scan before any join
attempt, and that had already succeeded both times), narrowing it to the
secret specifically.

Two changes attempted on top of the existing retry, both aimed at the
same suspected window between writing the keyfile and nmcli's own view
of it catching up:

- `_write_target_connection_profile` now writes `psk-flags=0`
  explicitly, instead of leaving NetworkManager to infer the secret's
  storage flag when it parses the file.
- `connect_to_network()` now runs `nmcli connection load <path>`,
  targeted at the exact file just written, instead of `nmcli connection
  reload`, which rescans every system connection NM knows about.

Covered by `tests/test_network_manager.py` (`psk-flags=0` present in the
written profile, `connection load <path>` called with the exact file
path, no more blanket `connection reload`). The bounded retry stayed in
place either way, as a safety net. This was a reasoned attempt based on
how NetworkManager's keyfile plugin and secret flags work, not a
confirmed fix, not yet re-tested on real hardware against the actual
race at the time it was made.

## The nmcli secrets race, recurrence three: a deliberate backoff

That re-test happened, on a fifth real-hardware run, with the
`psk-flags=0`/targeted-load change above already in place: the join
still failed once with the exact same `Secrets were required, but not
provided` message, confirming this race is real on this hardware, not
just a one-off. The pasted terminal log from that run only showed one
failure block before the technician restarted the setup AP and
resubmitted roughly a minute later, which then succeeded immediately;
whether the function's own bounded retry also fired and also failed in
between, or only the first attempt happened, was not fully clear from
that log alone.

Either way, the only thing that actually recovered the join was real
wall-clock time plus a fresh AP, not a second quick write, so
`connect_to_network()` now waits `TARGET_RETRY_BACKOFF_S` (5s) before
its own retry instead of retrying immediately, on the theory that a
short deliberate wait buys some of what the minute-long human retry got
for free. Covered by
`tests/test_network_manager.py::test_connect_to_network_retries_once_when_nmcli_reports_the_secret_missing`,
which also asserts the backoff sleep happens.

**Current status of this race: still not resolved.** This is a
pragmatic response to what was observed, not a confirmed root-cause
fix, and still not proven on real hardware against the actual race. If
this is picked up again, the next step would be reading NetworkManager's
own logs at the moment of failure, not another guess at timing.

## Adding `GET /help`, and a packaging bug it surfaced

Added `GET /help`: the full `docs/CONFIGURATION_GUIDE.md` guide,
rendered live by `device/guide_render.py` and linked from the
configurator page, so a technician stuck mid-setup has the complete
walkthrough one tap away with no laptop, repo clone, or internet access
beyond this device's own setup AP. `docs/CONFIGURATION_GUIDE.pdf` is the
same content, built once with `scripts/build_docs_pdf.py` (pure Python:
`markdown` + `xhtml2pdf`, no pandoc/wkhtmltopdf) and committed, for
anyone who would rather not clone the repo at all.

While wiring up `/help` to also work on a real `.deb`-installed device
(so `device/guide_render.py` could find `docs/` at all once installed),
found and fixed a real, separate, pre-existing bug in
`scripts/build_deb.sh`: the package only ever copied `device/`, never
`configurator_web/static/`, which is `device/app.py`'s own
`STATIC_DIR`. A real install from that package would have 404'd on
every single page, `GET /` included, not just the new `/help` route;
`tests/test_build_deb_script.py`'s install/remove/purge test never
caught it because it never actually requests a page from the installed
service. Fixed by also packaging `configurator_web/static/` and
`docs/CONFIGURATION_GUIDE.md` + `docs/images/`, and added
`test_a_packaged_install_can_actually_serve_its_own_pages`, which
extracts the real built `.deb` and drives the real extracted `app.py`
through Flask's test client; confirmed it actually fails (404) against
the pre-fix script before confirming it passes after.

## `factory_reset.sh` never cleaned up a leftover setup AP

`scripts/factory_reset.sh` had a real gap, found while answering "does
the environment get put back the way it was": it removed the
provisioned marker and the facility-network connection, but never the
setup-AP connection (`teton-provisioning-ap`). Since `app.py` has no
signal handler, killing it before anyone submits credentials leaves
that AP running indefinitely; a reset run afterward did not clean it up
either. The documented `.deb` "uninstall" steps had the same gap, they
never touched any NetworkManager connection profile at all. Fixed:
`factory_reset.sh` now also deletes `teton-provisioning-ap`, and
`README.md` has a "Returning the machine to how it was" section that
points reviewers at it regardless of which install path they used.
Covered by `tests/test_factory_reset_script.py`.

## Running `demo.sh` on real hardware for the first time: two bugs it had never hit in a sandbox

Two real bugs found running `./scripts/demo.sh` directly on real
hardware for the first time, it had only ever been run inside a sandbox
before:

1. `demo.sh`, `build_docs_pdf.py`, and `build_deb.sh` were missing
   their executable bit. Content gets copied between this project's
   development environment and the real machine by tools that copy
   file content only, not Unix permissions, so this never surfaced
   until someone actually ran `./scripts/demo.sh` after a real `git
   clone`. Fixed with `git update-index --chmod=+x` on the three
   files, a plain local `chmod` is not enough, it has to be recorded in
   git's own index to survive a fresh clone.
2. `demo.sh` depends on `curl` (to read the simulate-mode debug PIN
   endpoint), which `setup.sh` never installed, not guaranteed present
   on a minimal or live Ubuntu image. Added to `setup.sh`'s apt install
   line.

Covered by a new `tests/test_demo_script.py` (checks the executable bit
and that every external command `demo.sh` calls is actually installed
by `setup.sh`) and a new executable-bit check in
`tests/test_build_docs_pdf_script.py`. `test_build_deb_script.py`
already had the equivalent check for `build_deb.sh`, it just could not
catch this bug until run against a filesystem that actually enforces
the executable bit, which the development sandbox this project was
built in does not.

## `demo.sh`'s own pytest run: a test that silently depended on the shell it was run from

After the fixes above, `demo.sh` ran end to end on real hardware, but
its own final `pytest` run failed one test it had never failed before:
`test_start_captive_portal_swallows_a_bind_failure`, on
`assert "Could not start captive-portal HTTP listener" in caplog.text`,
with `caplog.text` empty. `assert result is None`, the test's other
assertion, still passed, which is what made this one confusing: the
function returned the right value for the wrong reason.

Running `python3 -m pytest tests/` directly, outside `demo.sh`, always
passed, in isolation and as part of the full suite, on both Python
3.13 and the 3.14 the real hardware runs. Only running it from inside
`demo.sh` failed, and not reliably described as "intermittent": it
failed every time it was invoked through `demo.sh`, and passed every
time it was invoked directly.

Root cause: `device/app.py` reads `TETON_CAPTIVE_PORT` once at import
time into a module-level `CAPTIVE_PORT`, where `0` has a specific
meaning, disable the captive-portal listener outright (there is a
separate test,
`test_start_captive_portal_is_a_no_op_when_disabled_via_env`, for
exactly that path). `demo.sh` exports `TETON_CAPTIVE_PORT=0` for its
own earlier `app.py` runs, since it cannot bind the privileged port 80,
and then runs `python3 -m pytest tests/ -v` later in that same shell.
The exported variable is still in effect for pytest, so
`device/app.py` imports with the listener disabled for the whole test
run. `_start_captive_portal` then took the "disabled" branch instead of
the "bind failed" branch the failing test meant to exercise: it never
called the test's monkeypatched `make_server` at all, logged an `INFO`
line instead of the `WARNING` the test checks for, and returned `None`
anyway, coincidentally satisfying the test's first assertion while
failing its second. Confirmed by reproducing the exact failure locally
with `TETON_CAPTIVE_PORT=0 python3 -m pytest
tests/test_app.py::test_start_captive_portal_swallows_a_bind_failure`.

This was a test isolation bug, not a bug in `_start_captive_portal`
itself, which behaved correctly for the `CAPTIVE_PORT` it was actually
given. Fixed by pinning `CAPTIVE_PORT` explicitly in the test with
`monkeypatch.setattr(app_module, "CAPTIVE_PORT", 80)`, the same way the
disabled-path test already pins it to `0`, so the test no longer
depends on whatever the invoking shell happens to export. Re-verified
by reproducing the failing condition directly
(`TETON_CAPTIVE_PORT=0 python3 -m pytest tests/`, 178 passed) rather
than only confirming it some other way.

## First real run under systemd itself: the pairing banner never reached the log

After installing the `.deb` and starting `teton-provisioning.service` for
the first time on real hardware (not just `systemctl daemon-reload` and
an install/remove/purge cycle, the service actually running under a
real systemd PID 1), the AP came up for real on `wlo1`, simulate mode
was correctly off, and the log showed everything up through "Serving
setup page at...". What never appeared anywhere in
`journalctl -u teton-provisioning.service` was the pairing banner
itself, the QR code and the plain-text AP password, fingerprint, and
PIN that `device/app.py` prints right after `session.start()`.

Root cause: that banner is a plain `print()`, not `logger.info()` like
the rest of the codebase, because logging's formatter would prefix
every line of the QR/box-drawing output and destroy its alignment.
Under an interactive terminal, Python line-buffers stdout, so the
banner shows up immediately, which is why this had never been seen
before, every previous real-hardware run used `sudo python3 app.py` by
hand in a terminal. Under systemd, stdout is a pipe to journald, never
a tty, so Python fully buffers it instead, and the banner sat in that
buffer for as long as the process kept running waiting for a
configurator, which in production could be indefinitely.

Fixed two ways, deliberately redundant: `flush=True` on the specific
`print()` calls in `device/app.py` and `device/gen_cert.py` that a
technician actually needs to see immediately, and
`Environment=PYTHONUNBUFFERED=1` added to
`systemd/teton-provisioning.service`, the standard fix for any Python
process run under systemd, covering this and any future stdout output
the same way. Covered by a new `test_stdout_is_unbuffered` in
`tests/test_systemd_unit.py`.

While investigating this, README.md and docs/ARCHITECTURE.md's own
description of the headless-device fallback ("a connected console:
serial, HDMI, or SSH") turned out to have a real gap of its own: SSH
assumes the device is already reachable over some network, but a
Wi-Fi-only device has no network to SSH into until this exact process
finishes. Listing SSH as equivalent to serial or HDMI overstated it;
corrected in both files to say SSH only applies if the device already
has some other network path up, independent of the Wi-Fi being
provisioned.

## First real end-to-end join through systemd: the process never actually exited

With the buffering fix above in place, the pairing banner showed up
correctly, a real phone joined the AP, submitted real facility Wi-Fi
credentials (SSID `Bunkeren`), and the device joined that real network,
confirmed both in the log (`Connected to target network,
ip=192.168.1.27`) and in Ubuntu's own network indicator showing Wi-Fi
connected to `Bunkeren`. The provisioned marker was written. The log
even showed `Provisioning succeeded, exiting in 5s...` followed by
`Shutting down, provisioning is done for this boot`. But
`systemctl status` several minutes later still showed
`Active: active (running)`, same PID, no `Provisioning service
stopped` line ever logged: the process never actually exited.

`sudo py-spy dump --pid <pid>` on the still-running process pinpointed
it exactly: `Thread-2 (_exit_after_success)` was blocked inside
`socketserver.BaseServer.shutdown()`'s internal wait, called on the
captive-portal server (`app.py:320`, the first of the two `shutdown()`
calls in `_exit_after_success`, so `main_server.shutdown()` right after
it was never even reached). The captive-portal server's own serving
thread, `Thread-1 (_run_server)`, was not idle in `select()` waiting
for a new connection; it was deep inside handling one already-accepted
connection, blocked on a plain `socket.readinto()` with no timeout.
`BaseServer.shutdown()` only returns once the `serve_forever()` loop
gets back to its own `select()` call to notice the shutdown flag, and a
single-threaded werkzeug server stuck mid-request can never get there
on its own.

The idle connection almost certainly came from the phone's own OS
periodically re-polling the captive-portal endpoint in the background,
the exact behavior this endpoint exists to be probed by, sometimes over
a connection left open rather than closed between checks.

Reproduced directly (not just inferred from the trace): a tiny test
script opening a real idle socket to a plain `make_server()` instance
and calling `shutdown()` from another thread never returns within 5s;
the same script using a request handler with `timeout = 1` returns
immediately once the idle connection is dropped. `demo.sh` never
exercised this at all: it always force-kills `app.py` after each run
(`kill $SERVER_PID`) rather than waiting for the exit-on-success path
to finish on its own, so tonight was the first time anyone actually
observed whether this self-exit works, and the first time with an
actual phone involved rather than a scripted client that closes its
connections.

Fixed with `device.app._TimeoutWSGIRequestHandler`, a
`WSGIRequestHandler` subclass with `timeout = 10`, passed as
`request_handler=` to both `make_server()` calls (the captive portal
and the main HTTPS server, which was never observed to hang but faces
the identical risk from a phone's own `/api/status` polling holding a
connection open). `http.server.BaseHTTPRequestHandler` already catches
the resulting `TimeoutError` on an idle connection and closes it,
which is all `serve_forever()` needs to cycle back and notice
`shutdown()` was called. Covered by a new
`test_server_shutdown_does_not_hang_on_an_idle_connection` in
`tests/test_app.py`, which opens a real idle socket against a real
server, the same situation, and fails (confirmed by temporarily running
it against a server with no timeout handler) if shutdown ever hangs
again.
