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

## A stale DHCP lease from a killed process blocked the next fresh AP

With the shutdown fix above live, the very next real join attempt could
not even reach the device: the phone associated with the setup AP at
the Wi-Fi layer but never got an IP, so nothing could reach either the
port 80 captive portal or the port 8443 setup page.
`cat /var/lib/NetworkManager/dnsmasq-wlo1.leases` on the real hardware
showed exactly one entry, for an iOS private (randomized) MAC address,
left over from the AP session two restarts earlier: the one whose
process had to be killed with `kill -9` to recover from the shutdown
hang this same night, before that process ever reached
`_connect_in_background`'s own cleanup
(`remove_single_client_limit()`, called only after a join attempt, as
teardown before connecting to the target network).

The AP is deliberately capped to one DHCP lease at a time
(`dhcp-lease-max=1`, see `docs/ARCHITECTURE.md` section 6 item 2 on
why), and NetworkManager's shared-mode dnsmasq persists its lease
database per interface independently of which AP connection is
currently using it (`stop_access_point()` deletes the connection, the
lease file survives). So a lease from a session that never cleaned up
after itself is still "active" as far as the next session's dnsmasq is
concerned, and with the cap at one, that is enough to refuse every
subsequent DHCP request, including a device that was never connected
before.

Fixed by splitting the lease-file deletion out of
`remove_single_client_limit()` into its own
`NetworkManager.clear_stale_dhcp_lease(interface)`, still called from
there, and also called directly from `provisioning_session.start()`,
before `start_access_point()` brings the AP up at all, the same timing
constraint `prestage_captive_dns()` and `limit_ap_to_single_client()`
already follow. A fresh session no longer depends on how the previous
one ended. Also added to the failed-join AP-restart path for symmetry,
though that one was very likely already a no-op (the lease clear a few
lines earlier in the same method already covers it). Covered by
`test_clear_stale_dhcp_lease_removes_the_file_directly`,
`test_clear_stale_dhcp_lease_is_a_no_op_in_simulate_mode`, and
`test_start_clears_a_stale_dhcp_lease_before_the_ap_comes_up`.

## nmcli calls had no timeout of their own, only the polling loops around them did

While investigating a separate real-hardware report the same night (a
technician submitted credentials, the UI stayed on "Connecting..." and
`systemctl status` showed the unit still `active (running)` with no
`Connected to target network` or `Failed to join` ever logged), a real
gap was found by reading the code, not by catching it with `py-spy` the
way the exit-hang bug was: `NetworkManager._run()`, the one function
every single nmcli call in this file goes through, called
`subprocess.run()` with no `timeout=` at all.
`connect_to_network()`'s own `timeout_s` and `scan_timeout_s`
parameters only ever bound its own polling loops (`_wait_for_active`,
`_wait_for_ssid`); the "connection up" subprocess call in between them
had no bound of its own. A single hung nmcli invocation, which
real-world nmcli is known to do against a slow or unresponsive AP,
would block that call forever, and with it the whole background thread
`_connect_in_background` runs on, since nothing downstream of a hung
subprocess call can ever run: not the success path, not the failure
path, not even the AP-restart-for-a-retry path. This matches the
symptom seen, but is not confirmed as the actual cause of that specific
session, since no stack trace was taken before the process was dealt
with; treat it as the best explanation found, the same honesty already
applied to the other nmcli timing findings in this file
(`TARGET_SECRET_MISSING_MARKER`, `TARGET_RETRY_BACKOFF_S`).

Fixed by adding a `timeout_s` parameter to `_run()` (default
`NMCLI_CALL_TIMEOUT_S = 30.0`, overridable per call), passed through to
`subprocess.run(..., timeout=timeout_s)`, with `subprocess.TimeoutExpired`
caught and turned into an ordinary failed `CompletedProcess` (non-zero
return code, a stderr message) so every existing caller's
`result.returncode != 0` check keeps working without needing its own
exception handling. Covered by
`test_run_treats_a_timed_out_nmcli_call_as_an_ordinary_failure`,
`test_run_passes_a_timeout_to_the_real_subprocess_call`,
`test_run_honors_a_caller_supplied_timeout`, and
`test_run_best_effort_timeout_is_still_logged_as_a_real_error` in
`tests/test_network_manager.py`.

## Investigated and ruled out: the new request-handler timeout cutting off a slow /api/provision response

Also investigated that same night, prompted by the same "stuck on
Connecting..." report: whether `_TimeoutWSGIRequestHandler` (added
above, for the exit-after-success hang) could itself cut off a slow
response on the main HTTPS server, since it is now passed to both
`make_server()` calls in `device/app.py`, not only the captive
portal's.

Traced the actual call chain rather than assumed it: `app.py`'s
`api_provision()` view calls `session.receive_credentials(...)`
directly and returns its result. `receive_credentials()`
(`device/provisioning_session.py`) decrypts and validates the
submitted credentials in memory, then starts `_connect_in_background`
in a daemon thread and returns `{"status": "connecting"}` immediately,
by design, documented in its own docstring: "The actual AP teardown and
target-network join now happen in a background thread... the
configurator is expected to learn the outcome from GET /api/status
instead." The slow, real network operations never run on the
request-handling thread at all, so there is no path by which a slow
join could keep an HTTP response pending long enough to meet a 10
second socket timeout.

Confirmed empirically, not just by reading the code: a real
`make_server(..., request_handler=_TimeoutWSGIRequestHandler)` serving
a view that does 12 seconds of plain `time.sleep()` (work with no
socket I/O of its own, standing in for the kind of slow, blocking work
a view could in principle do) still returned its real response after
the full 12 seconds, unaffected by the 10 second handler timeout.
`socket.settimeout()` only bounds blocking socket operations
(recv/send/accept) on that connection; it has no effect on wall-clock
time spent inside application code between them. Kept as a permanent
regression test, `test_timeout_request_handler_does_not_cut_off_a_slow_but_active_response`
in `tests/test_app.py`, protecting this property for any future
endpoint, not just today's.

No code change made for this one: there was nothing to fix. The
`ERROR werkzeug: ... Request timed out` line seen in that session's log
is a separate, expected thing: the handler correctly closing one idle
keep-alive connection after no request arrived on it for 10 seconds,
the exact mechanism the exit-after-success fix relies on. It is logged
at ERROR by Python's own `http.server`, which makes it look alarming
mid-investigation; it is not evidence of a failure on its own.

`threaded=True` was considered and deliberately not added to the main
server. Ruling out the hypothesis above removes the main reason to
consider it (the server was never shown to block on slow work), and
adding it would introduce real, new risk that does not currently
exist: `ProvisioningSession`'s mutable state
(`self.state`, `self._error`, `self.connected_event`, and related
fields) is designed around being touched from exactly one
request-handling thread plus the one background join thread, not from
several concurrent request-handling threads at once. Making that
change safe would need its own concurrency review and its own tests;
doing it as a side effect of an unrelated investigation, with no
real-hardware evidence it is even needed, was not a reasonable trade
for tonight.

Still unconfirmed, and worth real-hardware testing before trusting
this is fully closed: whether the credential submission on the session
that prompted this reached the server at all. The partial log seen
that night showed only GET requests (page loads, `/api/pair`,
`/api/status` polling, Apple captive-portal probes) and the one
benign timeout above; it did not include a search across the full log
for `POST`, so it remains possible the "Connecting..." UI was simply
caught mid-poll (`app.js`'s `pollStatus()` waits up to 40 seconds
before giving up) rather than genuinely stuck, or that the nmcli
timeout fix above is what was actually needed. Confirm on real
hardware: submit credentials, wait the full 40 seconds, and check
`systemctl status` actually goes `inactive (dead)`.

Confirmed the next morning, with a clear head: `sudo
TETON_WIFI_INTERFACE=wlo1 TETON_SIMULATE=0 python3 app.py`, a real
join to the actual facility network, start to finish, with no manual
intervention. The log showed `Cleared stale DHCP lease database for
wlo1` (last night's lease fix firing correctly), credentials decrypted
and accepted, `Connected to target network` six seconds later, and
`Provisioning service stopped`, with the shell landing back at a
prompt on its own. All three of last night's fixes confirmed working
together in one real run.

## Auto-detecting the Wi-Fi interface, so a technician never edits a config file

Raised by a direct question worth recording: if
`TETON_WIFI_INTERFACE` has to be hand-edited into
`/etc/teton-provisioning.env`, who actually does that on a real
device, given the PDF's own constraint that the flow has to be usable
by a non-developer facilities technician? Hand-editing a config file on
a Linux box is exactly the kind of step that constraint rules out.

`scripts/build_deb.sh`'s `postinst` now tries to do this for the
technician, best-effort: if the device has exactly one Wi-Fi radio
(the common case), it reads it with `nmcli -t -f DEVICE,TYPE device
status`, filters for `TYPE=wifi`, and writes it into
`TETON_WIFI_INTERFACE` automatically, but only if that line still has
this package's own untouched `wlan0` placeholder, so a value someone
already customized, or a second postinst run on a package upgrade, is
never silently overwritten. If nmcli reports zero or more than one
Wi-Fi device, it is genuinely ambiguous which one to pick, so it leaves
the file alone and prints the same manual instructions as before this
existed. A production BSP image would instead bake the right interface
name in at build time rather than guess at install time; see
`docs/ARCHITECTURE.md` section 6.

`postinst` reads its target path from `TETON_ENV_FILE`, defaulting to
the real `/etc/teton-provisioning.env`, the same test-seam pattern
`provisioning_session.py` already uses for its provisioned marker
path, so `tests/test_build_deb_script.py` can run the real extracted
`postinst` script against a throwaway file and a fake `nmcli` on
`PATH`, with no root and no real Wi-Fi hardware needed, covering all
four cases: exactly one radio, two radios, zero radios, and an
already-customized value.

## Starting the service on its own after `apt install`, not just configuring it

Validated the auto-detection above on real hardware the same morning,
right after the `.deb` install actually worked end to end. That
surfaced the next, obvious question: if the interface is already set
automatically, why does the technician still have to type `sudo
systemctl enable --now teton-provisioning.service` themselves?

`postinst` now does that too, guarded by the same "is this actually a
running systemd" check it already used before touching unit files.
This is unconditionally safe to always attempt, on a brand new install
and on a reinstall of an already-provisioned device alike: the unit's
own `ConditionPathExists=!/var/lib/teton-provisioning/provisioned`
means `enable --now` against a provisioned device is a silent no-op
skip, identical to what happens on every one of its normal boots.

The one case worth being deliberate about: a device where the
interface could not be auto-detected (zero or two-plus Wi-Fi radios).
`postinst` still enables the service there. With a wrong or missing
`TETON_WIFI_INTERFACE`, that means a loud, visible failure in the
journal instead of nothing happening at all, which is the one signal a
technician on an ambiguous device actually gets, consistent with the
loud-failure-over-silent-misconfiguration choice already made for the
interface detection logic itself.

Covered by `test_postinst_enables_and_starts_the_service_under_real_systemd`,
`test_postinst_still_enables_the_service_even_with_an_ambiguous_interface`,
and `test_postinst_does_not_start_the_service_without_real_systemd` in
`tests/test_build_deb_script.py`, using a second fake command on
`PATH` (`systemctl`, logging every call it receives) alongside the
existing fake `nmcli`.

## Validated on real hardware, and a real misdiagnosis caught along the way

Ran the full `.deb`/`systemd` cycle on the real device right after the
two features above: `sudo apt purge`, `sudo ./scripts/factory_reset.sh`,
rebuild, reinstall. `postinst` detected `wlo1` and started the service
on its own, with nobody typing `systemctl enable --now`. First join
attempt failed with the same `Secrets were required, but not provided`
message documented three times already as the nmcli timing race, so the
immediate assumption was that it had recurred a fourth time.

It had not. Reading `journalctl -u NetworkManager` for the exact
failure window (`07:57:55` to `07:58:10`) showed something the `nmcli`
CLI output alone never surfaces: `connection 'teton-target-network' has
security, and secrets exist. No new secrets needed`, followed by a
normal WPA handshake attempt, which then failed with `psk mismatch
reported by supplicant, asking for new key`. That is a plain wrong
password, not a timing race at all: the secret was found and used fine,
it just did not match the real access point. `nmcli`'s own wrapper text
for "the handshake rejected my secret, and nobody is around to give me
a corrected one" happens to read identically to "the keyfile's secret
was not visible yet", which is the whole reason this got mistaken for
the known race on first read.

The retry-then-restart-the-AP fallback in `provisioning_session.py`
handles both cases the same way regardless, by design, so nothing
needed changing there. What is now documented, in
`docs/ARCHITECTURE.md` section 4, is that this ambiguity exists and
that it is fine: a wrong password just fails again the same way until
corrected, which is correct behavior, not a second bug hiding behind
the first one. Retyping the real password carefully on the second
attempt joined immediately
(`evidence/real-hardware-deb-systemd-join-20261214-0817.log`):
`Cleared stale DHCP lease database for wlo1`, `Connected to target
network, ip=192.168.1.27`, `Wrote provisioned marker`, and
`systemd[1]: teton-provisioning.service: Deactivated successfully.`
with `status=0/SUCCESS` on `systemctl status`, closing out this same
process's lifetime from first failed attempt to clean exit.

Lesson worth keeping for next time a familiar-looking error shows up:
check the lower-level daemon's own log before assuming a previously
documented bug has recurred. The generic CLI wrapper text had already
cost three real mitigations' worth of attention on this exact string;
this time, five minutes with `journalctl -u NetworkManager` settled it
instead of a fourth guess.

## Starting a button prototype on its own branch (`feature/button-instead-of-pin`)

With the `.deb`/systemd path fully validated, picked up the
button-instead-of-PIN exploration docs/ARCHITECTURE.md section 6 item
8 already called for as future work, on a separate branch rather than
touching the PIN flow that is already working and already has real
hardware evidence behind it.

`device/button_listener.py` reads raw keyboard events (`evdev`) for a
held F12 as a development-only stand-in for a real GPIO button,
neither this sandbox nor the test laptop has one wired up. Chose F12
over the laptop's own power button: hijacking the real power button for
a demo carries a real risk (an accidental suspend/shutdown) for no
benefit, since the duration-classification logic this is actually
proving out does not care which key or GPIO line it is reading.

`classify_press()` (a pure function: duration in, "open_ap" /
"factory_reset" / `None` out) and `iter_actions()` (turns a raw
key-down/key-up event stream into a sequence of those actions,
tolerant of autorepeat and of a key-up with no matching key-down) have
no dependency on `evdev` or real hardware at all, so
`tests/test_button_listener.py` covers both fully without anything
installed beyond what the rest of the suite already needs; only
`run()`/`main()`, which open a real input device, import `evdev`, and
only when actually called.

Caught, and fixed, before it ever ran against real hardware: the
first draft of the "open AP" action called `start_access_point()` on a
second, independent `ProvisioningSession` object (this prototype's own
process has no access to app.py's in-memory session). That call
generates a fresh random AP password on whichever object it runs
against; calling it from a second process would have overwritten the
real, already-running AP's connection profile with a password nobody
had ever seen printed anywhere, silently locking out the technician
already looking at the old one. Caught by re-reading what
`start_access_point()` actually does, not by testing on real hardware.
Fixed by adding `NetworkManager.is_connection_active()` and making the
open-AP action a true no-op check-and-log instead: today's scope is
proving the duration logic, not yet rebuilding the
always-on-AP-at-startup behavior the real "AP only during the button
window" design in section 6 calls for, so there was no safe action to
take here beyond confirming the AP is already up. `is_connection_active()`
itself had the same near-miss `connection show` output check this
project has now hit twice: an early version used `"activated" in
result.stdout.lower()`, which also matches `"deactivated"`; fixed to an
exact match before it ever shipped, caught by its own test, not by luck.

`factory_reset()` on `ProvisioningSession`, and `NetworkManager.delete_connection()`
it's built on, duplicate `scripts/factory_reset.sh`'s three steps in
Python rather than sharing code with it: the script runs standalone
via `sudo` from a terminal, this runs inside a long-lived process. Each
side stays independently tested rather than unified.

Not yet run against real hardware: a real GPIO button, or even F12 on
the actual Ubuntu laptop. The logic itself (`classify_press`,
`iter_actions`) is proven by its own tests regardless of what reads the
events; what is not yet proven is `evdev` actually finding and reading
this laptop's keyboard device correctly as root, the same privilege
level every nmcli call elsewhere in this project already needs.

## Turning the button's "open AP" action from a no-op into a real, bounded one, and why that meant dropping this morning's own auto-start feature

The button prototype's first version (previous entry above) left the
3-6s action as a read-only check, deliberately, because the AP was
still always up from the moment `teton-provisioning.service` started,
the same as the PIN-based flow validated on real hardware earlier
today. Pressing the button could not meaningfully "open" something
that was already open indefinitely.

Working through whether the button could ever actually replace the PIN
(not just sit next to it) surfaced that `docs/ARCHITECTURE.md` section
7 already answers this: the PIN and a button are described as two ways
of proving the same thing, "a human is at the device right now," not
as two layers that stack. For the button to actually carry that
weight, the AP has to stop being a standing feature and become a
bounded one the button arms, the same pattern real pairing buttons on
commercial IoT devices use (open a window, close it again if nobody
finishes).

What changed, each with its own tests before being wired together:

- `device/app.py`: a new `_exit_after_ap_window_expires()` watcher
  thread, `TETON_AP_WINDOW_S` (default 300s), closes the AP the same
  way a successful join already does if nobody provisions in time.
  5 minutes, not 2: a technician still has to scan the QR, check the
  fingerprint, and type a real facility SSID/password/PIN by hand.
  A `SIGUSR1` handler installed in `run()` lets a second button press,
  while the AP is already up, restart that window from the moment of
  the signal rather than the thread's next poll. Checked against a
  real running process, not just the unit tests with injected
  objects: launched `app.py` with `TETON_AP_WINDOW_S=2`, confirmed it
  shut itself down and exited cleanly right on schedule with nothing
  provisioned, then repeated it sending `SIGUSR1` partway through and
  confirmed it ran past the original 2s deadline before closing.
- `device/button_listener.py`: the 3-6s action now actually calls
  `systemctl start teton-provisioning.service` (AP dormant) or
  `systemctl kill --signal=SIGUSR1 teton-provisioning.service` (AP
  already up, extend instead of restart, since `systemctl start` on an
  already-active unit is a no-op and would not touch app.py's window
  clock at all). This dropped the dependency on a `ProvisioningSession`
  object for this action entirely (it only ever needed one for the
  now-removed no-op check), simplifying `main()` along the way.
- A real question worth recording: once the AP closes after an
  unsuccessful 5 minutes, does the service stay running, dormant,
  waiting for the next press? No. It exits completely, the exact same
  shutdown path a successful join already uses, confirmed with the
  live-process test above. The next press does `systemctl start`
  against an inactive unit, which runs `app.py` fully fresh: new
  keypair, new AP password, new fingerprint, nothing stale left
  resident between attempts. Chose this over keeping the process alive
  and waiting, since it reuses an already-validated path outright and
  keeps with the existing "ephemeral session, every time" framing
  already documented for why a fresh X25519 keypair is generated per
  attempt in the first place.
- This also means the always-on part of docs/ARCHITECTURE.md section
  6/7 item 8's "small, separate, always-on watcher" is `button_listener.py`
  itself, not `teton-provisioning.service`: it is what has to still be
  running, and reading `/dev/input` directly at the kernel level, no
  matter what state the provisioning service is in, to ever notice the
  press that starts or extends it. Packaged that as its own unit,
  `systemd/teton-button-watcher.service`: `Restart=always` rather than
  `on-failure` (this process has no clean "done" exit the way `app.py`
  does), no `ConditionPathExists=` (must run whether or not the device
  is already provisioned, since its 6+s factory-reset action is the
  only way to get a provisioned device back into setup mode from the
  button at all), same shared `/etc/teton-provisioning.env` as the
  provisioning unit so the two can never disagree about
  `TETON_WIFI_INTERFACE`.
- The real reversal: this morning's `postinst` change
  (`systemctl enable --now teton-provisioning.service`, so installing
  the package alone started the AP) is now actively wrong for this
  design, an always-up AP is exactly what is being removed, so it came
  back out. `postinst` now enables and starts
  `teton-button-watcher.service` instead, unconditionally, and never
  touches `teton-provisioning.service` at all; that unit is only ever
  started on demand, by the watcher, from here on. Re-verified with
  the same fake-`nmcli`/fake-`systemctl` scratch-directory approach
  used this morning, across all three branches (detected interface,
  ambiguous interface, no real systemd): confirmed
  `teton-provisioning.service` is never enabled or started by
  `postinst` in any of them, only the watcher is, and the printed
  message is honest about what actually happened in each case.
- `python3-evdev` added to the `.deb`'s `Depends:`, since
  `teton-button-watcher.service` needs it; it lives in Ubuntu's
  Universe component, not Main, noted as a comment in
  `scripts/build_deb.sh` in case a minimal image needs
  `add-apt-repository universe` first.

233 tests passing after this (up from 225). Still not run against a
real GPIO button or even F12 on the actual Ubuntu laptop; what is
validated so far is the logic itself, the unit files' own syntax
(`systemd-analyze verify`), the packaged `.deb`'s `postinst`/`postrm`
behavior with faked `systemctl`/`nmcli`, and one live, real `app.py`
process's actual timeout and signal-extend behavior in simulate mode.
feature/button-instead-of-pin branch only; `master`'s PIN-based flow,
already validated end to end on real hardware, is untouched by any of
this.

## Two bugs found testing the button on real hardware, and folding the two systemd units into one

Installing the above package on the real Ubuntu laptop (purging an
earlier install first, see below) surfaced two separate problems, one
small and one architectural.

**Bug 1: factory reset bypassed the button's own gate.** The button's
whole point this morning was that the AP no longer comes up on its
own; it needs a deliberate 3-6s press. Factory reset's own
`_restart_service_into_setup_mode()` still called
`systemctl restart teton-provisioning.service`, which brings the AP up
immediately, same as the old always-on design. So a 6+s hold was the
one case that still opened a live AP without ever going through the
3-6s gesture every other case required. Fixed by having factory reset
stop at clearing the marker and the saved connection profiles: no
restart, no AP, device left exactly as a never-provisioned one,
waiting for the next 3-6s press like any other case.

**Bug 2 (really a design question, not a bug): did this need two
systemd units at all?** Asked directly: `teton-provisioning.service`
(one-shot, gated by the provisioned marker, exits on success or AP
timeout) could not simply absorb the watcher, because once a device is
provisioned that unit does not run at all, so there would be no
process left to catch a button press for factory reset. That was true,
but it answered the wrong question: the actual proposal was a single
process that never exits, which starts and stops the AP/Flask side of
things *in-process* rather than never running it at all. That holds up
completely, and is a materially cleaner design: it removes an entire
layer this branch had built that morning (`SIGUSR1` between processes,
`systemctl start`/`kill`/`restart` as the way one process told the
other what to do, a second unit file, a second set of postinst/postrm
branches) in favor of direct method calls inside one process.

The actual rework:

- `device/app.py`: `run()`'s body (session, AP, cert, servers, the two
  watcher threads) moved into a new `start_attempt()`, which starts
  all of that on a background thread and returns immediately with an
  `Attempt` handle (`.is_running()`, `.extend_window()`, `.stop()`)
  instead of blocking until the process would have exited.
  `start_attempt()` reassigns the module-level `session` each call
  (the Flask routes already read that name dynamically, so a second
  attempt's fresh PIN/keys just work, no new indirection needed).
  `run()` itself is now a three-line wrapper: log, `start_attempt()`,
  join its thread, so `python3 app.py` and `scripts/demo.sh` are
  completely unaffected. The `SIGUSR1` signal handler is gone; nothing
  needs to reach across a process boundary anymore.
- `device/button_listener.py`: `_is_service_active`,
  `_open_ap_window`, and `_restart_service_into_setup_mode`
  (`subprocess`/`systemctl` calls) are gone, replaced by a small
  `Orchestrator` class that holds at most one `Attempt` for the life
  of this one process. `open_ap()` starts a fresh attempt or extends
  the running one; `factory_reset()` stops any running attempt, clears
  the marker and connections, and deliberately does not start a new
  one (bug 1's fix lives here). `_start_attempt()` (a thin,
  monkeypatchable wrapper) does `import app` lazily, inside itself,
  the first time the button is actually pressed, not at process
  startup: Flask/cryptography/werkzeug only get loaded into this
  always-on process once they are actually needed, not for the whole
  time it sits idle watching for a button.
- `systemd/teton-button-watcher.service` deleted outright.
  `systemd/teton-provisioning.service` is now the one unit: no
  `ConditionPathExists=` (always runs, provisioned or not, same
  reasoning the deleted watcher unit had), `Restart=always` (this
  process's own main loop has no clean exit-0 case either), and its
  `ExecStart` now points at `button_listener.py`, not `app.py`
  directly.
- `scripts/build_deb.sh`: packages one unit again instead of two;
  `postinst` goes back to unconditionally enabling and starting it
  (same shape as the very first version, before this branch existed,
  just pointed at the merged unit now); `postrm` only ever
  disables/stops the one unit.
- Hit the same self-inflicted bug as this morning's unit file: a
  comment in the new unit explaining the *absence* of
  `ConditionPathExists=` and a non-restart-only policy literally
  contained those tokens as prose, which tripped the regression tests
  checking for their absence. Reworded the comments, same fix as
  before.

Verified: a real `app.start_attempt()` called twice in sequence in the
same process produces two independent attempts with different
PIN/password/QR each time (checked by hand, not just unit tests).
`Orchestrator.open_ap()`/`.factory_reset()` exercised end to end
against the real `app.py` (simulate mode, not mocked): open, open
again while running (extends, does not replace), factory reset (stops
the running attempt, clears state, and does *not* bring the AP back),
then one more explicit open (works, fresh attempt). 231 tests passing
after all of this (two systemd-unit tests and five
subprocess-mocking button tests removed, replaced by five
`start_attempt`/`Attempt` tests in `tests/test_app.py` and six
`Orchestrator` tests in `tests/test_button_listener.py`).

Still not re-run against the real F12/Ubuntu-laptop hardware past this
point; that is the next step, now against the merged single-unit
package. `master`'s PIN-based flow is untouched by any of this.

## A device stayed reconfigurable after provisioning, and a latent test-isolation bug it surfaced

Real hardware confirmed the merged single-service design worked end to
end: a 3-6s press opened a real AP, a phone paired, submitted
credentials for a real facility network (`Bunkeren`), and the device
joined it, wrote its provisioned marker, and shut the attempt down
cleanly.

That success raised the next question: what happens if the button is
pressed again on an already-provisioned device? Reading the code gave
an uncomfortable answer. Nothing in `app.start_attempt()`,
`ProvisioningSession.start()`, or `Orchestrator.open_ap()` ever checked
the provisioned marker. A plain 3-6s press reopened the AP
unconditionally, provisioned or not, and let anyone repeat the pairing
flow and repoint the device at a different network.

This is not how `master` behaves. `master`'s README is explicit about
why: "a device that already joined a network has nothing to gain from
the setup AP coming back... and offering it as an attack surface."
`master` enforces that with `systemd/teton-provisioning.service`'s
boot-time condition on the same marker file, so the one-shot service
never even starts again once it is set. This branch's service is
always on, specifically to watch the button at all times, so that
boot-time gate does not apply to it, and the single-service merge
removed it without putting anything back in its place. The gap was a
direct, unintended side effect of that refactor, not a design choice.

Fixed by giving `Orchestrator.open_ap()` the same check `master` makes
at boot, enforced per press instead: a new `_is_provisioned()`
(`device/button_listener.py`) reads the same marker file
`ProvisioningSession.factory_reset()` already clears, and `open_ap()`
does nothing at all if it is set, after first checking for a running
attempt (so a legitimate in-progress pairing is never cut short by
this). The only way back into a state where a 3-6s press does
anything is `factory_reset()`, unchanged from before. Also updated two
comments in `device/provisioning_session.py` that still described the
systemd condition as the only consumer of this marker, now stale on
this branch.

Six new tests in `tests/test_button_listener.py` cover this: blocked
while provisioned, still extends a running attempt even if the marker
happens to be set, and working again once the marker is gone, tying
`open_ap()`'s gate directly to `factory_reset()`'s own effect rather
than mocking either one.

**A second, unrelated bug those tests found in the test suite itself,
not in the device code.** The first two ran fine alone but failed only
when the full suite ran together, always landing on the real,
unmonkeypatched default marker path instead of the test's own
`tmp_path`. Root cause: `tests/test_build_deb_script.py`'s packaged-
install test (`test_a_packaged_install_can_actually_serve_its_own_pages`)
deliberately pops `provisioning_session` out of `sys.modules` so it can
force a fresh import of the actually-installed copy, rather than the
dev-tree copy already cached by earlier tests. That pop is correct and
deliberate for what that test needs. Its side effect, never noticed
before because nothing had tried this: `tests/conftest.py`'s own
autouse fixture had imported `provisioning_session` once, at its own
top level, and kept patching that same object for the rest of the
suite. After the pop-and-reimport, every later `import
provisioning_session` elsewhere, including `button_listener.py`'s own
lazy ones, picked up the new module object, while the fixture went on
quietly patching the old, now-disconnected one. The fixture had been
protecting the real filesystem path by accident for every test written
so far, only because none of them had ever exercised a lazy,
call-time `import provisioning_session` against the real marker file
the way `_is_provisioned()` now does. Fixed by moving the import
inside the fixture function, so it resolves against whatever is
currently live in `sys.modules` on every test, not a reference frozen
at conftest load time. The three new tests do the same, importing
`provisioning_session` locally rather than at this test file's own top
level. 234 tests passing, confirmed order-independent by running the
suite with `test_button_listener.py` and `test_build_deb_script.py` in
both orders and with the full suite reversed.

A related question, asked directly rather than found by testing:
should `factory_reset()` itself require more than physical access to
the button, so reconfiguring a provisioned device needs something
stronger than anyone who can hold it for six seconds? The project's
own threat model (`docs/ARCHITECTURE.md` section 3) already answers
this for the AP password and PIN: a person with physical access to the
device has exactly the same information a legitimate technician does,
and no protocol-level check can tell them apart. The same holds for a
local button press. A factory-provisioned secret checked over mutual
TLS, floated as future work in that same section, does not actually
apply here: mTLS authenticates two parties talking over a network
connection, and a local button press is a GPIO interrupt handled
entirely on-device, with no network session for a handshake to run
over. The future-work idea that does fit is the other one already
named, a remote reset authenticated by Smith's fleet API once a device
has ever been online, with the local button kept only as the offline
fallback it is. Not attempted here, for the same reason it was already
future work and not current scope.

## Automating the button-device workaround (task tracked earlier this session)

Reinstalling the package to pick up the fix above (`sudo apt purge`
then a fresh install) wiped the manual `TETON_BUTTON_DEVICE` override
applied earlier the same day. `/etc/teton-provisioning.env` is a dpkg
conffile, and a purge removes conffiles entirely; the fresh install
put back the unmodified template. The service came back up listening
on `/dev/input/event6` (`ELAN1400:00 04F3:30AD Keyboard`) again, and a
3-6s press produced no log output at all, same symptom as the first
time this was found.

This was tracked at the time as the one piece of this session's
real-hardware findings deliberately left as a manual workaround rather
than a code fix, specifically so it would not need reapplying by hand
on every reinstall. Fixed now: `device/button_listener.py`'s
`_find_button_device` used to return the first `/dev/input/eventN`
device whose capabilities included the button's key code. The ELAN
device is a touchpad vendor's auxiliary HID interface that apparently
declares the full standard keyboard usage table (a common pattern for
combo touchpad/hotkey chips) without physically having most of those
keys, and it enumerated before the real keyboard,
`/dev/input/event3` ("AT Translated Set 2 keyboard", the name Linux's
legacy i8042/atkbd driver gives a laptop's actual built-in keyboard on
virtually every x86 machine). First-match picked the declaring-but-
not-emitting device every time.

New `_pick_preferred_device(candidates)` breaks the tie: given every
device that reported the key code, it prefers one named "AT
Translated Set 2 keyboard" if any is, else falls back to the first
candidate, unchanged from the original behavior. `_find_button_device`
now collects all matching devices instead of returning on the first
one, hands them to `_pick_preferred_device`, and closes the file
handles of whichever it did not choose.

Deliberately not oversold as a universal fix. It resolves the exact
false positive found on this laptop, and should resolve the same
class of problem on most ordinary x86 laptops, since "AT Translated
Set 2 keyboard" is a very common name for the real one. It is not a
guarantee for hardware that names things differently;
`TETON_BUTTON_DEVICE` stays as the override for that case, and is the
only option at all for the real production hardware, which uses an
actual GPIO button through `gpio-keys` rather than a keyboard, where
this kind of enumeration ambiguity does not arise in the first place.

Three new tests in `tests/test_button_listener.py` cover
`_pick_preferred_device` directly, using a plain stand-in object with
just a `.name` attribute rather than a real `evdev.InputDevice`, so
they need no evdev install and no real hardware: prefers the known
real-keyboard name regardless of which position it is in the
candidate list, falls back to the first candidate when nothing
matches, and handles a single candidate. 237 tests passing.
Not yet re-verified on the real laptop past this point; that is the
next step.

## The AP window's timeout only closed the servers, not the access point itself

Asked directly, before testing it: if the AP window runs out with
nobody pairing, should the actual Wi-Fi hotspot disappear too, not
just stop responding? Reading `_exit_after_ap_window_expires`
confirmed the concern. On timeout it shut down the main HTTPS server
and the captive-portal HTTP server, but never called anything on
`NetworkManager`. The setup AP itself, `stop_access_point()`'s job,
is only ever invoked from `_connect_in_background`, which only runs
once someone actually submits credentials through `/api/provision`.
If nobody gets that far, the radio keeps broadcasting a password-
protected, joinable network with nothing behind it until the next
button press replaces it, for however long `wlo1` stays in AP mode on
its own. A log line that said "closing the setup AP" was not fully
true: it closed what was listening on top of the AP, not the AP.

Fixed with a new `ProvisioningSession.close_ap()`
(`device/provisioning_session.py`): the same three-call
NetworkManager cleanup `_connect_in_background` already does right
before attempting a join (`stop_access_point`, `disable_captive_dns`,
`remove_single_client_limit`), reused rather than duplicated, just
without the join itself, and resets `state` to `IDLE`.
`_exit_after_ap_window_expires` (`device/app.py`) now calls it before
shutting the servers down, so the hotspot itself comes down first,
closing the exact window this was about: no stretch where the AP is
still joinable but silent. Only reachable on the "ran out the clock,
nobody ever connected" path, same as before; a real join still exits
through `_exit_after_success`, which this change does not touch.

Six new tests: four in `tests/test_session.py` for `close_ap()`
directly (stops the AP, disables captive DNS and the client limit,
resets state to `IDLE`, tolerates being called when nothing was ever
started), two in `tests/test_app.py` confirming
`_exit_after_ap_window_expires` calls it on timeout and does not call
it on the already-connected early return. 243 tests passing.

Confirmed live, on the pre-fix build, before the fix had even been
rebuilt and installed: a fresh AP opened on the real laptop, left
alone deliberately for the full 5-minute window. The journal showed
`No successful join within 300s, closing the setup AP` /
`Provisioning attempt stopped`, and `nmcli connection show --active`
a couple of minutes later still listed `teton-provisioning-ap` as
active on `wlo1`. Not a unit test's idea of NetworkManager; the radio
really was still up and joinable after the log line said otherwise.

A second live test, against the fixed build after purge, reinstall,
and a factory reset to clear the stale leftover connection from the
first test, confirmed the fix: after the same 5-minute wait, the
journal showed `Stopping temporary AP` and `Cleared stale DHCP lease
database for wlo1` immediately after the timeout line, neither of
which appeared in the pre-fix run. Both lines come straight out of
`stop_access_point()` and `remove_single_client_limit()`, the two
calls that actually run `nmcli connection down` /
`connection delete` against `teton-provisioning-ap`. `close_ap()`
tears the AP down on timeout as intended.

## Removing the PIN itself, now that the button is confirmed enough on its own

With the provisioned-gate, device-detection, and `close_ap()` fixes
above all confirmed on real hardware, the branch's namesake step was
still undone: `device/app.py`/`device/provisioning_session.py` kept
requiring and checking a PIN on every `/api/provision` call, same as
`master`, even though nothing about this branch's own design still
needed it. Asked directly whether the button alone is now enough to
drop it, and decided yes: the setup AP a configurator ever talks to
cannot exist in the first place without someone having physically
held the button for 3-6s first (`Orchestrator.open_ap()`, this
session's own earlier fixes), which is exactly the "a human is at the
device right now" property the PIN existed to prove over a network
request that otherwise carries no such guarantee. Requiring both
would mean proving the same fact twice.

Removed everywhere it existed on this branch, not left as a disabled
or optional field:

- `device/provisioning_session.py`: `_generate_pin()`, the `_pin`
  field, `pin_for_testing()`, and the `pin != self._pin` check inside
  `receive_credentials()`, which now takes two arguments instead of
  three. The two comments in this file that still described the
  systemd boot-time condition as the only enforcement mechanism (from
  an earlier fix this session) needed no further change; a separate
  stale comment calling the DHCP single-client limit "complementary to
  the PIN, not a replacement for it" was reworded, since there may be
  no PIN to be complementary to at all now, depending on the branch.
- `device/app.py`: the `pin` field read out of the `/api/provision`
  body, and the `/api/debug/pin` route entirely (it existed only so a
  human-free harness could learn the PIN the way a technician reads it
  off the screen; with no PIN, there is nothing for it to serve).
  Several comments across this file and `button_listener.py` that
  described the PIN/button as coexisting, or the replacement as still
  hypothetical, were corrected to say what is actually true on this
  branch now.
- `device/qr_display.py`: the `pin` field on `PairingInfo`, and the
  pairing banner's PIN box and "enter this PIN" step (steps renumbered
  accordingly).
- `configurator_web/static/index.html`, `app.js`, `form_validation.js`:
  the PIN input field, its submit-enable check, and the field sent in
  the `/api/provision` body.
- `configurator_cli/configurator_cli.py`: the `--pin` argument
  entirely (not just made optional), and the `--yes`-with-no-PIN error
  path that only existed because of it.
- `scripts/node_configurator_sim.js`, `scripts/demo.sh`: the
  `/api/debug/pin` fallback fetch and the PIN argument passed to both
  configurator implementations.

Tests updated to match, and new ones added specifically to catch the
PIN quietly coming back rather than just deleting the old coverage:
`test_pairing_info_has_no_pin_field` (both `test_session.py` and
`test_qr_display.py`), `test_session_has_no_pin_for_testing_method`,
`test_receive_credentials_rejects_an_extra_positional_argument` (a
reintroduced PIN check would take a third positional argument; this
must now fail loudly with `TypeError` instead of silently working),
`test_api_debug_pin_route_no_longer_exists`,
`test_api_provision_succeeds_with_no_pin_field_in_the_request_body`,
`test_api_pair_response_has_only_the_expected_keys`, and on the CLI
side `test_no_pin_argument_exists_at_all` (argparse itself must now
reject `--pin` as unrecognized) and
`test_yes_with_no_pin_option_works_fine`. 239 tests passing (net four
fewer than before: several PIN-specific tests no longer apply and
were removed rather than contorted into testing something else).

`scripts/demo.sh` run end to end afterward, both configurator
implementations (the Node.js simulation of the real browser `app.js`,
and the Python CLI), to confirm the actual crypto handshake still
completes with no PIN anywhere in either payload, not just that the
unit tests agree with each other. Both reported success.

Not yet verified on real hardware. The provisioned-gate,
device-detection, and `close_ap()` fixes above were each confirmed
live on the Ubuntu laptop before being considered done; this one
still needs the same treatment: a real phone pairing through the
captive portal and web app with no PIN prompt at all, end to end. The
fingerprint-confirmation step is unaffected by any of this and still
needs checking on the setup page as before.

See `docs/ARCHITECTURE.md` section 8 for the threat-model update
(why removing the PIN here is sound, and what still has to hold for
it to stay sound: the fingerprint check, and the provisioned-gate and
single-client-limit fixes already in place) and `docs/BUTTON_TESTING.md`
for the pairing banner's updated expected output.

## Credential validation: a real keyfile-injection gap found asking about special characters

Prompted by a straightforward question after the button/PIN work above
was done: does anything limit special characters in the target Wi-Fi
SSID or password? `receive_credentials()` only ever trimmed whitespace
and rejected an empty result; it never checked either value against
the actual 802.11/WPA-PSK limits (32-byte SSID, 8-63 character
passphrase or 64 hex-character raw PSK).

Checked first whether this was a shell-injection risk: it is not.
`network_manager._run()` calls `subprocess.run(["nmcli", *args], ...)`
with a list, never a shell string, and the target SSID/password never
reach nmcli's argv at all (the password goes into a 0600 keyfile;
`connection up` uses the fixed profile name, not the SSID). While
checking that, found that `connect_to_network`'s own docstring still
claimed the SSID appeared on that command line — stale, now corrected.

The real gap was elsewhere: `_write_target_connection_profile` writes
the SSID and password straight into the `.nmconnection` keyfile (an
INI-style format) with a plain f-string (`f"psk={password}\n"`), no
escaping. `.strip()` trims the ends of a value, not the middle, so a
password or SSID containing a literal newline (trivial from a JSON
payload, e.g. `"password": "x\nkey-mgmt=none\n"`) would end that line
early and let the rest be parsed as new keyfile directives, injected
into a 0600 root-owned connection profile — a keyfile-injection bug,
the same class as CRLF/log injection, not a shell-exploit one.

**Fixed in two independent layers**, same reasoning as the rest of this
project's defense-in-depth choices (see the single-client-limit and
provisioned-marker fixes earlier in this log):

- `provisioning_session._validate_wifi_credentials()`, the primary
  check, run in `receive_credentials()` right after the existing
  empty-string rejection. Enforces the 32-byte SSID limit, the
  passphrase/raw-PSK password shapes, and rejects any control
  character, newline included, in either value, before anything is
  handed to `NetworkManager` at all.
- `network_manager._reject_control_characters()`, a second guard
  inside `_write_target_connection_profile` itself (and checked again,
  earlier, inside `connect_to_network`, so a rejection returns a plain
  `False` through the existing wrong-password recovery path — AP
  restart, state `FAILED` — rather than raising out of a function every
  caller treats as returning bool). This one only checks for control
  characters, not length or hex format, and exists for a future caller
  that reaches `connect_to_network` directly without going through
  `receive_credentials`'s validation: the keyfile itself can never be
  corrupted regardless of what validates the input upstream.

12 new tests added across `tests/test_session.py` and
`tests/test_network_manager.py`, including both the standards cases
(too-long SSID, too-short/too-long password, the 64-hex-character raw
PSK format accepted, a 64-character non-hex password rejected) and the
keyfile-injection case itself (a password or SSID with an embedded
newline, asserting it is rejected before any file is written and
before `connect_to_network` ever calls into nmcli). Three existing
tests that used placeholder passwords shorter than the real 8-character
WPA-PSK minimum (`"wrong"`, `"y"`, `"hunter2"`) were updated to
valid-length placeholders; none of those tests were about credential
format, so this is a test-data fix, not a behavior change. Full suite:
251 passing (was 239).

See `docs/ARCHITECTURE.md` section 7 for the write-up of both checks
and why they are layered this way.

## Merging the button flow into master, and a documentation sweep

`feature/button-instead-of-pin` merged into `master` today as a clean
fast-forward (`f00b54d..4db94fc`, 32 files changed), once the
real-hardware button validation described above was confirmed.
`master` is now the button flow: holding the setup button 3-6s opens
the setup AP, 6+ seconds factory-resets, and there is no PIN anymore.
The old PIN-based flow this log's earlier entries describe is design
history, not current behavior.

Rebuilding and reinstalling the `.deb` from the merged `master` on the
Ubuntu laptop surfaced two stale strings baked into the running
service: the systemd unit's own `Description=` line and
`button_listener.py`'s own startup log line both still said this was
a prototype "not part of the submission on master." With the merge,
that framing is no longer true: this is what master ships. That
prompted a repo-wide sweep for the same stale framing ("this branch",
"feature/button-instead-of-pin", "not part of the submission",
"master's own PIN-based ___") across code comments, docstrings, and
docs. All found instances were fixed except one that cannot be: the
13 real-hardware screenshots in `docs/CONFIGURATION_GUIDE.md` (also
served live at `GET /help`) still show the old PIN-based setup page,
and retaking them needs a phone and the physical hardware, which this
pass did not have. That guide got an explicit "Update" notice at the
top instead of a silent rewrite, pointing to `README.md` and
`docs/BUTTON_TESTING.md` for the current flow.

## Captive-portal pop-up: confirmed on iPhone, tested (and found not to fire) on Android

Closing the open question from the "DNS hijack that didn't take
effect" entry above and from `docs/ARCHITECTURE.md` section 3: the
automatic "sign in to network" pop-up has since been confirmed firing
correctly on the test iPhone, end to end including the fingerprint
confirmation and credential submission, once the DNS hijack fix and
the separate stale-DHCP-lease fix (see "Third real-hardware run"
above) were both in place. Screenshots of this run exist on the
device used to test it.

Also tested on a real Android phone, a Samsung Galaxy S8: scanning the
QR code joined the Wi-Fi network but did not trigger the automatic
pop-up the way it does on the iPhone. The manual fallback, joining the
printed network name and password by hand and opening the printed
URL, worked without issue and completed a real provisioning on that
same phone. Not root-caused the way the DNS/DHCP bugs above were, this
is a difference in how (or whether) this particular Android version's
connectivity-check UI reacts to a QR-joined network, not a bug in this
project's own DNS/HTTP handling, which the earlier protocol-level
checks already confirmed correct regardless of what any given phone's
OS does with it. This is exactly the scenario the manual fallback
exists for, and it held up.

## Dress rehearsal: full clean-room reboot, end-to-end confirmed, one new bug found

With `master` merged and the documentation sweep done, the Ubuntu
laptop was deliberately rebooted into a fresh live session (this
machine runs a non-persistent live Ubuntu 26.04 LTS, so a reboot wipes
the git clone, the installed package, the provisioned marker, and SSH
host keys) to rehearse the exact sequence a real tester would follow
from nothing: clone the repo, cache a git credential, build the `.deb`,
install it, and watch the service through `journalctl` while holding
the physical button. No step outside what `README.md` itself documents
was used for the install and run, confirming the instructions there
are sufficient on their own for someone who has never seen this repo.

### Full flow confirmed end to end on real hardware

A full run completed successfully: button held 3-6s, setup AP came up,
QR code and fingerprint printed to the journal, a real phone scanned
the QR code, confirmed the fingerprint matched, entered the real
facility Wi-Fi name and password, and the device joined it and wrote
its provisioned marker:

```
Dec 14 19:32:42 ubuntu python3[11995]: INFO teton.network_manager: Joining target network on interface=wlo1
Dec 14 19:32:48 ubuntu python3[11995]: INFO teton.session: Connected to target network, ip=192.168.1.27
Dec 14 19:32:48 ubuntu python3[11995]: INFO teton.session: Wrote provisioned marker at /var/lib/teton-provisioning/provisioned
Dec 14 19:32:48 ubuntu python3[11995]: INFO teton.app: Provisioning succeeded, exiting in 5s so the last status poll can land
```

The provisioned gate was then also confirmed on real hardware: holding
the button again on an already-provisioned device does nothing but log
it, exactly as `button_listener.py` is written to do, with no way to
accidentally reopen the AP without a factory reset first:

```
Dec 14 19:33:08 ubuntu python3[11995]: INFO teton.button_listener: Button held 3-6s: open-AP action triggered
Dec 14 19:33:08 ubuntu python3[11995]: INFO teton.button_listener: Device is already provisioned, ignoring open-AP press. Factory reset (6+s) first to reconfigure.
```

### A new bug: the AP window is not extended when a failed join is retried

Separately, a deliberate wrong-password test (real SSID, wrong
password, to reproduce the known `nmcli` timing race from an earlier
entry) surfaced a second, previously undocumented issue. The relevant
real-hardware log, timestamps unchanged:

```
Dec 14 19:17:59 ubuntu python3[11995]: ERROR teton.network_manager: nmcli failed: ... Secrets were required, but not provided
Dec 14 19:18:08 ubuntu python3[11995]: ERROR teton.network_manager: Failed to join target network: ... Secrets were required, but not provided
Dec 14 19:18:08 ubuntu python3[11995]: ERROR teton.session: Failed to join target ssid=Bunkeren
Dec 14 19:18:08 ubuntu python3[11995]: INFO teton.session: Restarting setup AP Teton-Setup-... so the technician can retry
Dec 14 19:18:08 ubuntu python3[11995]: INFO teton.network_manager: Starting temporary AP ssid=Teton-Setup-... on interface=wlo1
Dec 14 19:18:08 ubuntu python3[11995]: (phone reconnects to the setup AP and reloads the pairing page, through 19:18:52)
Dec 14 19:19:10 ubuntu python3[11995]: INFO teton.app: No successful join within 300s, closing the setup AP
Dec 14 19:19:10 ubuntu python3[11995]: INFO teton.network_manager: Stopping temporary AP
```

The retry worked exactly as `docs/ARCHITECTURE.md` section 4 describes:
the setup AP came back and the phone reconnected to it. But 62 seconds
later, the AP was torn down anyway, mid-retry, with no warning to the
technician. Root cause, confirmed by reading the code rather than
guessing from the log:

```mermaid
sequenceDiagram
    participant Btn as button_listener.py
    participant App as app.py (Attempt, 300s window)
    participant Sess as provisioning_session.py

    Btn->>App: start_attempt() on button press, t=0
    App->>App: window deadline = t+300s
    Sess->>Sess: join fails at t=184s
    Sess->>Sess: restart setup AP so technician can retry
    Note over App: window deadline unchanged, still t=300s
    App->>App: deadline reached at t=300s
    App->>Sess: close_ap(), regardless of the retry in progress
```

`Attempt.extend_window()` is the only thing that pushes the 300s
deadline out, and it is wired to exactly one case in
`button_listener.py`'s Orchestrator: the button pressed again while the
AP is already up. The failed-join retry path in
`provisioning_session.py` restarts the actual NetworkManager hotspot
and the captive DNS hijack, but has no reference to the `Attempt`
object in `app.py` and never calls `extend_window()`. So a retry that
happens late enough in the original window can still be cut off by
that window's own unrelated expiry, as it was here.

Not yet fixed. The practical workaround needs no code change: holding
the button again starts a brand new `start_attempt()` with a fresh
300s window from zero, which is what let testing continue immediately
after this was found. A real fix would have the retry path in
`provisioning_session.py` signal the window forward too, most likely
by giving it a callback or a reference to `extend_window()` rather than
duplicating the timer. See `CLAUDE.md`'s "Known gaps" for the current
status of this item.

A second attempt to deliberately reproduce this same interaction, by
waiting near the 300s mark before submitting a wrong password, instead
caught a plain idle timeout (the window expired with no join attempt
at all in between), which is also correct behavior but is not a second
confirmation of the bug above. The log quoted here remains the only
real-hardware evidence of it.
