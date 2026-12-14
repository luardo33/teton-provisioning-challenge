"""
app.py

HTTPS server the device runs on its temporary access point. Serves:

  GET  /                  -> the configurator web app (HTML/JS/CSS)
  GET  /api/pair          -> device's public key + fingerprint
  POST /api/provision     -> receive encrypted credentials, trigger connect
  GET  /api/status        -> poll connection status
  GET  /api/debug/pin     -> simulate mode only, see note below

Everything here is served over HTTPS with a self-signed certificate that
is generated fresh per device on first run (see gen_cert.py) and whose
fingerprint is embedded in the QR code, so the configurator can verify it
is talking to the real device and not a rogue AP impersonating it. The
browser will show a certificate warning on first connect (expected for a
self-signed cert with no CA); the pairing-code fingerprint check in the
web app is the actual trust anchor here, the TLS layer is defense in
depth on top of it.

run() also starts a second, plain-HTTP server (captive_portal.py, port
80) in a background thread. It exists only to answer the phone OS
connectivity checks that trigger an automatic "Sign in to network"
pop-up right after the QR-code Wi-Fi join, pointed at a landing page
that links across to this HTTPS server. See captive_portal.py for why
that landing page has to be plain HTTP, and why it does not weaken the
trust model above.

POST /api/provision is rate-limited per source IP (see
PROVISION_RATE_LIMIT_MAX_ATTEMPTS below): anyone on the setup AP can
build a cryptographically valid envelope around made-up credentials
(the device hands out its public key to anyone who asks, by design),
so without this, a second device on the AP could keep the session
cycling through failed attempts indefinitely and crowd out the real
technician. This does not require trusting IPs for anything else, it
only slows down one noisy source without touching any other device on
the same AP.

POST /api/provision also requires a PIN shown only on the device's own
screen/terminal (see provisioning_session._generate_pin), never served
by GET /api/pair or any other endpoint. This is what actually closes
the gap above for someone who never had physical access to the device:
knowing the public key is not enough. It is not, and cannot be, a
defense against someone who can see the device's own screen, since
they read the same PIN a real technician would; see docs/ARCHITECTURE.md.

GET /api/debug/pin exists only in simulate mode, so the automated demo
and test harness can learn the PIN the way a real technician reads it
off the screen, without a human present. It is not registered, in any
form, outside simulate mode.

The setup AP a provisioning attempt brings up (see start_attempt()
below) closes itself after TETON_AP_WINDOW_S seconds if nobody has
successfully provisioned by then (see _exit_after_ap_window_expires
below), not just after a successful join. This is what makes the
button-instead-of-PIN prototype's 3-6s "open the AP" action
(device/button_listener.py, feature/button-instead-of-pin branch, not
part of this submission) a bounded window rather than a standing one;
see docs/ARCHITECTURE.md section 6/7. The PIN above is unaffected
either way, both flows go through the same /api/provision check.

start_attempt() is what makes one provisioning attempt restartable
without restarting this whole process: button_listener.py (the same
branch) is now the always-on process, and it calls start_attempt()
itself, in the same process, each time the button opens the AP, and
start_attempt()'s returned Attempt's .extend_window()/.stop() each
time the button is pressed again or a factory reset happens. This
replaced an earlier design with two separate systemd units
coordinating over systemctl calls and a SIGUSR1 signal; see
docs/DEVELOPMENT_LOG.md for why that was dropped in favor of this.
run() below (the `python3 app.py` / scripts/demo.sh entry point) is
unaffected either way: it still starts exactly one attempt and blocks
until it is done, same observable behavior as before this existed.
"""

from __future__ import annotations

import logging
import os
import ssl
import sys
import threading
import time
from dataclasses import dataclass

from flask import Flask, jsonify, request, send_from_directory
from werkzeug.serving import WSGIRequestHandler, make_server

from provisioning_session import ProvisioningSession

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class ColorLogFormatter(logging.Formatter):
    """Colors log lines by level in an interactive terminal, so a
    technician watching the console can spot a WARNING/ERROR at a
    glance instead of reading every line. Plain text (no color codes)
    when the output is not a terminal, such as when demo.sh pipes it
    through `tee` into evidence/: a log file full of escape codes is
    harder to read later, not easier."""

    _COLORS = {
        "DEBUG": "\033[90m",  # gray
        "INFO": "\033[32m",  # green
        "WARNING": "\033[33m",  # yellow
        "ERROR": "\033[31m",  # red
        "CRITICAL": "\033[97;41m",  # white on red
    }
    _RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        color = self._COLORS.get(record.levelname)
        return f"{color}{message}{self._RESET}" if color else message


def _configure_logging() -> None:
    handler = logging.StreamHandler()
    formatter = ColorLogFormatter(LOG_FORMAT) if sys.stderr.isatty() else logging.Formatter(LOG_FORMAT)
    handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[handler])


_configure_logging()
logger = logging.getLogger("teton.app")

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "configurator_web", "static")
DOCS_IMAGES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "docs", "images")

app = Flask(__name__, static_folder=None)

# A single provisioning session per device process. A real fleet deployment
# would restart this service (or create a fresh session) each time a
# technician puts the device into setup mode, never reusing keys across
# devices or across provisioning attempts.
INTERFACE = os.environ.get("TETON_WIFI_INTERFACE", "wlan0")
SIMULATE = os.environ.get("TETON_SIMULATE", "1") != "0"
# Every OS's captive-portal probe expects plain HTTP on the standard
# port 80, so that is the real default. Settable to something else (or
# to 0 to disable the listener outright) for environments that cannot
# bind a privileged port, such as this project's own test suite and
# scripts/demo.sh.
CAPTIVE_PORT = int(os.environ.get("TETON_CAPTIVE_PORT", "80"))
# Anyone connected to the setup AP knows its password by design (it is
# shown on screen for the technician to read), and GET /api/pair hands
# out the device's public key to anyone who asks, also by design, so a
# second device on the AP can build a perfectly valid encrypted envelope
# around made-up credentials and keep submitting it. Each failure now
# restarts the AP for a legitimate retry (see provisioning_session.py),
# which also gives that second device another shot at winning the race
# against the real technician's next attempt, indefinitely, unless this
# is bounded somehow. Rate limiting by source IP is that bound: distinct
# devices on the AP get distinct DHCP-assigned addresses, so this slows
# down one noisy or malicious device without penalizing anyone else on
# the same AP, including the real technician on a different IP.
PROVISION_RATE_LIMIT_MAX_ATTEMPTS = int(os.environ.get("TETON_PROVISION_RATE_LIMIT_MAX", "5"))
PROVISION_RATE_LIMIT_WINDOW_S = float(os.environ.get("TETON_PROVISION_RATE_LIMIT_WINDOW_S", "300"))
# This process is meant to run once per boot, only until a device has
# actually joined a real network (see provisioning_session.py's module
# docstring and PROVISIONED_MARKER_PATH). EXIT_ON_SUCCESS is what
# actually fulfills that: without it, app.py used to keep serving
# forever after a successful join, with no one watching, until a
# technician killed it by hand. See docs/DEVELOPMENT_LOG.md's history on this.
# Settable to "0" to keep the old behavior, mainly useful for a manual
# session where you want to keep the page up after success to read logs.
EXIT_ON_SUCCESS = os.environ.get("TETON_EXIT_ON_SUCCESS", "1") != "0"
# Grace period between seeing a successful join and actually shutting
# the servers down. Exists so app.js's pollStatus() (one GET
# /api/status per second) has time to land on the "connected" state at
# least once before this server disappears out from under it; 5s is
# generous margin over that 1s interval, not a tuned minimum.
EXIT_GRACE_S = float(os.environ.get("TETON_EXIT_GRACE_S", "5"))
# How long the setup AP stays up with no successful join yet, before
# this process closes it and exits on its own, same as a successful
# join does (see _exit_after_ap_window_expires below). Without this, a
# device whose AP was opened by a button press (or that is just never
# approached) would sit with the AP, and everything reachable on it,
# up indefinitely. 300s (5 minutes) by design, not 2: a technician
# still has to scan the QR, check the fingerprint, and type the real
# facility SSID/password/PIN by hand, and 2 minutes is tight for that
# without feeling rushed. 0 (or negative) disables this and restores
# the old always-open-until-success behavior.
AP_WINDOW_S = float(os.environ.get("TETON_AP_WINDOW_S", "300"))

session = ProvisioningSession(interface=INTERFACE, simulate=SIMULATE)

# IP -> list of attempt timestamps, within the current window. Reset only
# by process restart, deliberately not by a new session.start(): an AP
# restart after a failed join is exactly the moment a malicious device
# would try again, so its attempt count must survive that restart.
_provision_attempts: dict[str, list[float]] = {}


def _is_rate_limited(client_ip: str) -> bool:
    now = time.time()
    attempts = [t for t in _provision_attempts.get(client_ip, []) if now - t < PROVISION_RATE_LIMIT_WINDOW_S]
    _provision_attempts[client_ip] = attempts
    return len(attempts) >= PROVISION_RATE_LIMIT_MAX_ATTEMPTS


def _record_provision_attempt(client_ip: str) -> None:
    _provision_attempts.setdefault(client_ip, []).append(time.time())


@app.get("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/<path:filename>")
def static_files(filename):
    return send_from_directory(STATIC_DIR, filename)


@app.get("/help")
def help_page():
    """Renders docs/CONFIGURATION_GUIDE.md on the fly, so a non-technical
    technician stuck on this page has the full step-by-step guide one
    tap away, without needing a laptop, a repo clone, or network access
    beyond this device's own setup AP. See guide_render.py for why this
    renders fresh per request rather than a cached/precomputed copy."""
    import guide_render

    return guide_render.render_guide_html(
        image_url_prefix="/help/images/",
        back_link='<p class="back-link"><a href="/">&larr; Back to setup</a></p>',
    )


@app.get("/help/images/<path:filename>")
def help_images(filename):
    return send_from_directory(DOCS_IMAGES_DIR, filename)


@app.get("/api/pair")
def api_pair():
    return jsonify(session.pairing_response())


@app.post("/api/provision")
def api_provision():
    client_ip = request.remote_addr or "unknown"
    if _is_rate_limited(client_ip):
        logger.warning("Rate limit exceeded for %s on /api/provision", client_ip)
        return (
            jsonify(
                {
                    "status": "failed",
                    "error": "Too many attempts from this address. Wait a few minutes and try again.",
                }
            ),
            429,
            {"Retry-After": str(int(PROVISION_RATE_LIMIT_WINDOW_S))},
        )
    _record_provision_attempt(client_ip)

    body = request.get_json(force=True, silent=False)
    configurator_pubkey = body["configurator_pubkey"]
    envelope = body["envelope"]
    pin = body["pin"]
    try:
        result = session.receive_credentials(configurator_pubkey, envelope, pin)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Provisioning request failed")
        # Never forward str(exc) to the client: it can repeat internal
        # detail (a library's own exception text, an internal state
        # name) that has no business leaving the device over the setup
        # AP, to whoever is connected to it. session._error already
        # holds a safe, specific message for the cases that set it
        # (e.g. a decrypt failure); anything else gets a generic one.
        # The real detail is in the log line above either way.
        safe_message = session._error or "Could not process the request. Check the pairing code and try again."
        return jsonify({"status": "failed", "error": safe_message}), 400
    return jsonify(result)


@app.get("/api/status")
def api_status():
    return jsonify(session.status())


@app.get("/api/debug/pin")
def api_debug_pin():
    """Exists only so the automated demo/test harness, which has no
    human present, can learn the session PIN the same way a real
    technician reads it off the device's own screen (see scripts/demo.sh
    and scripts/node_configurator_sim.js). Disabled outside simulate
    mode: the PIN's entire purpose is that it never crosses the network,
    so a real deployment must never serve it here, under any
    circumstance."""
    if not SIMULATE:
        return jsonify({"error": "not found"}), 404
    return jsonify({"pin": session.pin_for_testing()})


class _TimeoutWSGIRequestHandler(WSGIRequestHandler):
    """Same request handler werkzeug uses by default, with one addition:
    an idle-read timeout on each accepted connection.

    Caught on real hardware: a phone's own OS keeps re-polling a
    captive-portal endpoint in the background to notice when it should
    drop the "sign in to network" prompt, sometimes over a connection it
    leaves open rather than one it closes between checks. Without a
    timeout, this server's single serving thread can be sitting inside a
    blocking read on that one idle connection indefinitely (not making
    the request fail, just never returning), which leaves no opportunity
    for its serve_forever() loop to ever notice a shutdown() request and
    exit, in turn leaving _exit_after_success's shutdown() call (which
    waits for exactly that) blocked forever too. http.server's own
    handle_one_request() already catches a TimeoutError on this
    connection and closes it, which is enough for the loop to cycle and
    actually see the shutdown flag. See docs/DEVELOPMENT_LOG.md."""

    timeout = 10


def _run_server(server, name: str) -> None:
    """Runs a werkzeug server's blocking serve_forever() loop in its own
    background thread, until something calls server.shutdown() (see
    _exit_after_success below, which is the normal way this now
    happens). Any other exception escaping the loop would otherwise just
    vanish silently in a daemon thread; logging it here is the only way
    it would ever be noticed."""
    try:
        server.serve_forever()
    except Exception:  # noqa: BLE001
        logger.exception("%s server loop exited unexpectedly", name)


def _start_captive_portal(host: str, pairing, secure_url: str):
    """Returns the running werkzeug server (so _exit_after_success can
    shut it down later), or None if captive-portal support is disabled
    or the port could not be bound. A bind failure here (no root,
    something else already on the port) must never take down the real
    HTTPS provisioning server: it only means a phone never gets the
    automatic captive-portal pop-up and has to open a browser by hand,
    exactly as before this feature existed."""
    if CAPTIVE_PORT == 0:
        logger.info("Captive-portal HTTP listener disabled (TETON_CAPTIVE_PORT=0)")
        return None
    import captive_portal

    captive_app = captive_portal.build_app(pairing, secure_url)
    try:
        captive_server = make_server(
            host, CAPTIVE_PORT, captive_app, request_handler=_TimeoutWSGIRequestHandler
        )
    except OSError as exc:
        logger.warning("Could not start captive-portal HTTP listener on port %d: %s", CAPTIVE_PORT, exc)
        return None

    thread = threading.Thread(target=_run_server, args=(captive_server, "captive-portal"), daemon=True)
    thread.start()
    logger.info("Captive-portal HTTP listener starting on port %d", CAPTIVE_PORT)
    return captive_server


def _exit_after_success(session: ProvisioningSession, main_server, captive_server, grace_s: float) -> None:
    """Waits for an actual successful join, then stops both listeners so
    this process exits cleanly instead of serving forever with no one
    watching. A clean exit (status 0) matters specifically because
    systemd/teton-provisioning.service uses Restart=on-failure, not
    Restart=always: that unit was already written for a one-shot,
    once-per-boot process, this is what makes app.py actually behave
    like one. See docs/DEVELOPMENT_LOG.md for the history of this gap.

    Never fires on a failed attempt, including one that is about to be
    retried (session.connected_event is only set on the CONNECTED
    branch of _connect_in_background), so a technician can keep
    retrying after a bad password without the server vanishing under
    them.
    """
    session.connected_event.wait()
    logger.info("Provisioning succeeded, exiting in %.0fs so the last status poll can land", grace_s)
    time.sleep(grace_s)
    logger.info("Shutting down, provisioning is done for this boot")
    if captive_server is not None:
        captive_server.shutdown()
    main_server.shutdown()


def _exit_after_ap_window_expires(
    session: ProvisioningSession,
    main_server,
    captive_server,
    window_s: float,
    reset_event: threading.Event,
    poll_interval_s: float = 0.2,
) -> None:
    """Closes the setup AP, both the HTTP/HTTPS servers behind it and
    the actual NetworkManager access point itself
    (session.close_ap()), if nobody provisions within window_s of
    this being called. Exists so the button-instead-of-PIN
    prototype's "open the AP" action (device/button_listener.py, not
    part of this submission) opens a bounded window, not a standing
    one; see AP_WINDOW_S above and docs/ARCHITECTURE.md section 6/7.

    Closing session.close_ap() here, not just the servers, is a fix,
    not the original behavior: an earlier version only shut the
    servers down, which left the actual Wi-Fi hotspot broadcasting
    and joinable, with nothing listening behind it, until the next
    button press replaced it. See docs/DEVELOPMENT_LOG.md.

    reset_event lets something outside this thread
    (button_listener.py's Orchestrator, via the Attempt handle's
    extend_window(), on the button's "pressed again while the AP is
    already up" case) restart the window from the moment of that call
    rather than from whenever this thread next happens to wake up.
    Polling at poll_interval_s, instead of one long wait(), is what
    makes that responsive without needing to interrupt a blocking
    wait() already in progress.

    Never closes anything once session.connected_event is set:
    _exit_after_success (not this function) owns shutting down after
    an actual successful join, including its own EXIT_GRACE_S delay so
    the last status poll lands. This function only ever fires on the
    "ran out the clock with no success" path, and does nothing at all
    if that event is already set by the time it is called.
    """
    deadline = time.monotonic() + window_s
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if session.connected_event.wait(timeout=min(poll_interval_s, remaining)):
            return  # successful join; _exit_after_success handles shutdown
        if reset_event.is_set():
            reset_event.clear()
            deadline = time.monotonic() + window_s
    logger.info("No successful join within %.0fs, closing the setup AP", window_s)
    session.close_ap()
    if captive_server is not None:
        captive_server.shutdown()
    main_server.shutdown()


@dataclass
class Attempt:
    """A handle to one in-progress (or just-finished) provisioning
    attempt, returned by start_attempt() below. Lets a long-lived
    caller (button_listener.py's Orchestrator, feature/button-
    instead-of-pin branch) start as many attempts as it wants across
    its own lifetime, one at a time, without the caller's own process
    ever exiting between them: extend_window()/stop() act directly on
    this attempt's own threading.Event and servers, in the same
    process, instead of the systemctl/SIGUSR1 round-trip an earlier
    version of this design needed to reach a second process; see
    docs/DEVELOPMENT_LOG.md."""

    thread: threading.Thread
    _reset_event: threading.Event
    _main_server: object
    _captive_server: object

    def is_running(self) -> bool:
        """False once this attempt has finished on its own (a
        successful join, or the AP window ran out), same as the old
        design's "is teton-provisioning.service active" check, just
        answered from this process's own state instead of a systemctl
        call."""
        return self.thread.is_alive()

    def extend_window(self) -> None:
        """The button's "pressed again while the AP is already up"
        case: restart _exit_after_ap_window_expires's clock from now,
        exactly as the old SIGUSR1 handler did, just called directly
        since both sides are the same process now."""
        self._reset_event.set()

    def stop(self) -> None:
        """Shuts this attempt down right now, regardless of
        AP_WINDOW_S or whether anyone ever connected: the factory-reset
        action's own use (see button_listener.Orchestrator), since a
        6+s hold must take the AP down immediately, not wait out
        whatever window is still open. Safe to call on an attempt that
        already finished on its own; shutdown()/server_close() on an
        already-stopped werkzeug server is a no-op, not an error."""
        if self._captive_server is not None:
            self._captive_server.shutdown()
        self._main_server.shutdown()
        self.thread.join(timeout=10)


def start_attempt(
    host: str = "0.0.0.0", port: int = 8443, cert_path: str = "device.crt", key_path: str = "device.key"
) -> Attempt:
    """Starts one fresh provisioning attempt (a new ProvisioningSession,
    its own PIN/AP password/QR, its own AP window) on a background
    thread, and returns immediately with a handle to it rather than
    blocking until it is done; see run() below for the blocking,
    single-attempt-per-process entry point this itself replaces the
    inside of.

    Reassigns the module-level `session` (global, not a new indirection):
    the Flask routes above already read that name dynamically on every
    request, so pointing it at a fresh ProvisioningSession here is
    enough for them to see this attempt's own PIN/keys, no further
    wiring needed. A second call while a previous attempt's thread is
    still alive would silently replace `session` out from under that
    still-running attempt's own routes; callers (button_listener.py's
    Orchestrator) are expected to check Attempt.is_running() first and
    call extend_window() instead in that case, same discipline the
    systemctl-based design needed for the same reason.
    """
    global session
    session = ProvisioningSession(interface=INTERFACE, simulate=SIMULATE)

    reset_ap_window_event = threading.Event()
    ready = threading.Event()
    handles: dict = {}

    def _body() -> None:
        pairing = session.start()
        import qr_display

        # flush=True matters here specifically: under systemd (or any
        # run where stdout is not a tty), Python fully buffers stdout
        # instead of flushing per line, so this banner, the only place
        # the AP password, fingerprint, and PIN are shown, could sit
        # unflushed in the buffer for as long as the process keeps
        # running waiting for a configurator, invisible in
        # `journalctl` the whole time. Caught on real hardware the
        # first time this ran under systemd instead of an interactive
        # terminal.
        print(qr_display.render_qr_terminal(pairing), flush=True)
        try:
            qr_display.render_qr_png(pairing, "pairing_qr.png")
            print("QR code also saved to pairing_qr.png", flush=True)
        except Exception as exc:  # noqa: BLE001 - PNG rendering is a nice-to-have
            logger.warning("Could not render QR PNG: %s", exc)

        # The AP's real gateway IP is only known now, after
        # session.start() brought the hotspot up (NetworkManager picks
        # it, it is not always 192.168.4.1). Generate the cert here,
        # with that real IP in its SAN, instead of relying on a cert
        # made ahead of time with a guessed address: otherwise the
        # browser's certificate warning is for the wrong address
        # entirely, on top of being self-signed.
        from urllib.parse import urlparse

        import gen_cert

        ap_ip = urlparse(pairing.server_url).hostname
        gen_cert.generate_self_signed_cert(cert_path, key_path, ip_address=ap_ip)

        captive_server = _start_captive_portal(host, pairing, secure_url=pairing.server_url)

        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
        main_server = make_server(host, port, app, ssl_context=ctx, request_handler=_TimeoutWSGIRequestHandler)

        handles["main_server"] = main_server
        handles["captive_server"] = captive_server
        ready.set()

        if EXIT_ON_SUCCESS:
            threading.Thread(
                target=_exit_after_success,
                args=(session, main_server, captive_server, EXIT_GRACE_S),
                daemon=True,
            ).start()

        if AP_WINDOW_S > 0:
            threading.Thread(
                target=_exit_after_ap_window_expires,
                args=(session, main_server, captive_server, AP_WINDOW_S, reset_ap_window_event),
                daemon=True,
            ).start()

        logger.info("Serving setup page at %s", pairing.server_url)
        main_server.serve_forever()
        main_server.server_close()
        if captive_server is not None:
            captive_server.server_close()
        logger.info("Provisioning attempt stopped")

    thread = threading.Thread(target=_body, daemon=True)
    thread.start()
    # Bounded, not indefinite: session.start() makes real nmcli calls on
    # real hardware, which can legitimately take a couple of seconds;
    # 30s is generous slack over that, not a tuned minimum. If this
    # somehow still isn't ready by then, the returned Attempt's
    # .stop()/.is_running() would be acting on handles that were never
    # populated; that would only happen alongside a real startup
    # failure already logged above, not silently.
    ready.wait(timeout=30)
    return Attempt(
        thread=thread,
        _reset_event=reset_ap_window_event,
        _main_server=handles.get("main_server"),
        _captive_server=handles.get("captive_server"),
    )


def run():
    """`python3 app.py` / scripts/demo.sh entry point: starts exactly
    one attempt and blocks until it is done (a successful join, or the
    AP window running out with nobody provisioned), same observable
    behavior this process has always had. button_listener.py's
    Orchestrator (feature/button-instead-of-pin branch) calls
    start_attempt() directly instead, to start more than one across
    its own longer lifetime; see that module and
    docs/DEVELOPMENT_LOG.md."""
    # The one line this process is otherwise missing: confirmation of
    # what TETON_WIFI_INTERFACE, TETON_SIMULATE, and TETON_CAPTIVE_PORT
    # actually resolved to. Without it, mismatched env vars (the wrong
    # interface name, simulate mode left on by accident) have no visible
    # symptom in the log until something downstream fails confusingly.
    logger.info(
        "Starting Teton provisioning service: interface=%s simulate=%s captive_port=%d "
        "exit_on_success=%s exit_grace_s=%.0f",
        INTERFACE,
        SIMULATE,
        CAPTIVE_PORT,
        EXIT_ON_SUCCESS,
        EXIT_GRACE_S,
    )
    attempt = start_attempt()
    attempt.thread.join()


if __name__ == "__main__":
    run()
