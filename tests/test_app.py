import http.client
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

import pytest
from flask import Flask
from werkzeug.serving import make_server

import app as app_module
import crypto_utils as crypto
from provisioning_session import ProvisioningSession, State


@pytest.fixture
def client():
    # app.py keeps a single module-level session; give each test a fresh
    # one instead of sharing state (and leftover session._error) across
    # tests via the same global instance. Same reasoning for the rate
    # limiter's attempt counts: without clearing it, an earlier test's
    # POSTs from the test client's default IP would count against a
    # later, unrelated test and could trip the limiter by accident.
    app_module.session = ProvisioningSession(interface="wlan0", simulate=True)
    app_module._provision_attempts.clear()
    app_module.app.testing = True
    return app_module.app.test_client()


def test_decrypt_failure_does_not_leak_the_raw_exception_to_the_client(client):
    """Regression test: api_provision used to return str(exc) straight to
    whoever is connected to the setup AP. A garbled envelope must get a
    safe, generic message back, with the real detail only in the log."""
    session = app_module.session
    session.start()
    # A real, well-formed configurator public key, so the request gets
    # past parsing and actually reaches the decrypt step this test cares
    # about; it is the ciphertext/nonce that is garbage here.
    configurator_pubkey = crypto.KeyPair.generate().public_bytes_b64()

    resp = client.post(
        "/api/provision",
        json={
            "configurator_pubkey": configurator_pubkey,
            "envelope": {"nonce": "notbase64!!", "ciphertext": "alsobad"},
            "pin": session.pin_for_testing(),
        },
    )

    assert resp.status_code == 400
    body = resp.get_json()
    assert "error" in body
    # The safe message set by provisioning_session.py for a decrypt
    # failure, not any library-internal exception text.
    assert body["error"] == "Could not decrypt credentials. Check the pairing code and retry."
    assert session.state == State.FAILED


def test_out_of_order_request_gets_a_generic_message_not_an_internal_one(client):
    """A request that arrives while the session is in a state that does
    not accept credentials (e.g. a previous attempt is still CONNECTING)
    must not surface the internal state name or any other implementation
    detail to the client."""
    session = app_module.session
    session.start()
    session.state = State.CONNECTING  # simulate an attempt already in flight

    resp = client.post(
        "/api/provision",
        json={
            "configurator_pubkey": "not-a-real-key",
            "envelope": {"nonce": "x", "ciphertext": "y"},
            "pin": session.pin_for_testing(),
        },
    )

    assert resp.status_code == 400
    body = resp.get_json()
    assert "connecting" not in body["error"].lower()
    assert body["error"] == "Could not process the request. Check the pairing code and try again."


# -- captive-portal startup: must never be able to take the real HTTPS
# server down with it


def test_start_captive_portal_swallows_a_bind_failure(monkeypatch, caplog):
    """A bind failure (no root, port already taken) happens when
    constructing the werkzeug server, before any thread is started; it
    must be caught there and logged, and the function must return None
    rather than raise, never taking the real HTTPS server down with it."""

    def _fail(*args, **kwargs):
        raise OSError("Permission denied")

    # CAPTIVE_PORT is read from TETON_CAPTIVE_PORT once at import time, so
    # whatever value happened to be in the shell that started pytest is
    # otherwise still in effect here. scripts/demo.sh exports
    # TETON_CAPTIVE_PORT=0 for its own earlier app.py runs and then runs
    # pytest in that same shell, which made this test silently take the
    # "disabled" branch below instead of the bind-failure branch it is
    # meant to test: make_server was never called, result was still None
    # by coincidence, and only the caplog assertion caught the mismatch.
    # Pin it explicitly so this test exercises the same path regardless of
    # the invoking shell's environment.
    monkeypatch.setattr(app_module, "CAPTIVE_PORT", 80)
    monkeypatch.setattr(app_module, "make_server", _fail)
    fresh_session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = fresh_session.start()

    with caplog.at_level("WARNING", logger="teton.app"):
        result = app_module._start_captive_portal("0.0.0.0", pairing, pairing.server_url)

    assert result is None
    assert "Could not start captive-portal HTTP listener" in caplog.text


def test_start_captive_portal_is_a_no_op_when_disabled_via_env(monkeypatch, caplog):
    monkeypatch.setattr(app_module, "CAPTIVE_PORT", 0)
    fresh_session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = fresh_session.start()

    with caplog.at_level("INFO", logger="teton.app"):
        result = app_module._start_captive_portal("0.0.0.0", pairing, pairing.server_url)

    assert result is None
    assert "disabled" in caplog.text.lower()


def _free_tcp_port() -> int:
    """A free, unprivileged port for a test to bind to. CAPTIVE_PORT=0
    means something different in this codebase (disabled, see above),
    so a real port number is needed here, not that sentinel."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_start_captive_portal_returns_the_running_server_on_success(monkeypatch):
    """_exit_after_success needs a real handle to shut this down later;
    confirm the happy path actually returns one, bound to a free,
    unprivileged port so this test needs no special privileges."""
    monkeypatch.setattr(app_module, "CAPTIVE_PORT", _free_tcp_port())
    fresh_session = ProvisioningSession(interface="wlan0", simulate=True)
    pairing = fresh_session.start()
    server = app_module._start_captive_portal("127.0.0.1", pairing, pairing.server_url)
    try:
        assert server is not None
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


# -- app.py's own exit-after-success watcher: app.py is meant to run once
# per boot and stop once it has actually done its job (see docs/DEVELOPMENT_LOG.md),
# not keep serving forever after a successful join with no one watching


def _make_test_server():
    """A tiny real werkzeug server bound to an OS-assigned ephemeral
    port, standing in for app.py's main_server/captive_server in these
    tests. Using a real server (not a mock) is what actually proves
    server.shutdown() called from another thread works the way
    _exit_after_success depends on, not just that the function calls it."""
    stub_app = Flask("teton-test-stub")

    @stub_app.get("/")
    def _root():
        return "ok"

    server = make_server("127.0.0.1", 0, stub_app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_server_shutdown_does_not_hang_on_an_idle_connection(monkeypatch):
    """Caught on real hardware: a phone's OS periodically re-polls a
    captive-portal endpoint in the background, sometimes leaving the
    connection open between checks rather than closing it. The tests
    above only ever call shutdown() with no client ever connected, so
    the server's serve_forever() loop is always idle in select(),
    immediately ready to notice the shutdown flag; that is exactly why
    they did not catch this. With a real idle connection open and no
    read timeout on the request handler, this server's one serving
    thread sits blocked inside a read on that connection forever, so its
    serve_forever() loop never gets back to select() to notice
    shutdown() was called, and _exit_after_success's call to it (which
    waits for exactly that) hangs forever too, see
    device.app._TimeoutWSGIRequestHandler and
    docs/DEVELOPMENT_LOG.md. This reproduces that exact situation with a
    raw idle socket and proves shutdown() still returns."""
    monkeypatch.setattr(app_module._TimeoutWSGIRequestHandler, "timeout", 1)

    stub_app = Flask("teton-test-stub")

    @stub_app.get("/")
    def _root():
        return "ok"

    server = make_server("127.0.0.1", 0, stub_app, request_handler=app_module._TimeoutWSGIRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    idle_socket = socket.create_connection(server.server_address)
    try:
        time.sleep(0.2)  # let the server actually accept it before shutdown races it

        shutdown_done = threading.Event()

        def _shutdown():
            server.shutdown()
            shutdown_done.set()

        shutdown_thread = threading.Thread(target=_shutdown, daemon=True)
        shutdown_thread.start()
        shutdown_thread.join(timeout=5)
        assert shutdown_done.is_set(), "server.shutdown() hung on an idle connection"
    finally:
        idle_socket.close()
        server.server_close()
        thread.join(timeout=5)


def test_timeout_request_handler_does_not_cut_off_a_slow_but_active_response(monkeypatch):
    """_TimeoutWSGIRequestHandler's timeout bounds socket reads (the idle
    connection above), not wall-clock time spent inside the view itself.
    Checked directly rather than assumed: real-hardware concern raised
    after adding this handler to both make_server() calls in app.py
    (device/app.py, _start_captive_portal and run()) was whether a view
    doing real work for longer than `timeout` (subprocess calls to
    nmcli, in /api/provision's case, though that work actually runs in a
    background thread, see provisioning_session.receive_credentials) could
    have its own response killed. socket.settimeout() only fires on a
    blocking socket call (recv/send/accept); a view that is simply slow
    without touching the socket never trips it. This proves that
    directly: a view that sleeps longer than the timeout, with no socket
    I/O of its own in between, still returns its real response."""
    monkeypatch.setattr(app_module._TimeoutWSGIRequestHandler, "timeout", 2)

    stub_app = Flask("teton-test-stub")

    @stub_app.get("/slow")
    def _slow():
        time.sleep(4)  # longer than the 2s handler timeout above
        return "done"

    server = make_server("127.0.0.1", 0, stub_app, request_handler=app_module._TimeoutWSGIRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        conn = http.client.HTTPConnection(*server.server_address, timeout=10)
        conn.request("GET", "/slow")
        resp = conn.getresponse()
        assert resp.status == 200
        assert resp.read() == b"done"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_exit_after_success_waits_for_the_connected_event_before_shutting_down():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    main_server, main_thread = _make_test_server()
    captive_server, captive_thread = _make_test_server()

    watcher = threading.Thread(
        target=app_module._exit_after_success,
        args=(session, main_server, captive_server, 0),
        daemon=True,
    )
    watcher.start()

    # Not connected yet: both servers must still be serving.
    time.sleep(0.2)
    assert main_thread.is_alive()
    assert captive_thread.is_alive()

    session.connected_event.set()
    main_thread.join(timeout=5)
    captive_thread.join(timeout=5)
    watcher.join(timeout=5)

    assert not main_thread.is_alive()
    assert not captive_thread.is_alive()


def test_exit_after_success_tolerates_no_captive_server():
    """CAPTIVE_PORT=0 or a bind failure means captive_server is None;
    the watcher must not blow up trying to shut down something that was
    never started."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    main_server, main_thread = _make_test_server()
    session.connected_event.set()  # already connected, no waiting needed

    app_module._exit_after_success(session, main_server, None, 0)  # must not raise

    main_thread.join(timeout=5)


# -- the AP window (device/app.py's _exit_after_ap_window_expires): bounds
# how long the setup AP stays up with nobody provisioned yet, so the
# button-instead-of-PIN prototype's "open the AP" action
# (device/button_listener.py, feature/button-instead-of-pin branch, not
# part of this submission) opens it for a limited time, not forever


def test_ap_window_closes_the_servers_if_nobody_provisions_in_time():
    session = ProvisioningSession(interface="wlan0", simulate=True)
    main_server, main_thread = _make_test_server()
    captive_server, captive_thread = _make_test_server()

    watcher = threading.Thread(
        target=app_module._exit_after_ap_window_expires,
        args=(session, main_server, captive_server, 0.3, threading.Event()),
        daemon=True,
    )
    watcher.start()

    watcher.join(timeout=5)
    main_thread.join(timeout=5)
    captive_thread.join(timeout=5)

    assert not main_thread.is_alive()
    assert not captive_thread.is_alive()


def test_ap_window_closes_the_actual_access_point_too_not_just_the_servers(monkeypatch):
    """Fix, not the original behavior: an earlier version only shut the
    HTTP/HTTPS servers down on timeout, leaving the real Wi-Fi hotspot
    broadcasting and joinable with nothing listening behind it. See
    docs/DEVELOPMENT_LOG.md."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    main_server, _ = _make_test_server()
    captive_server, _ = _make_test_server()
    close_ap_calls = []
    monkeypatch.setattr(session, "close_ap", lambda: close_ap_calls.append(1))

    app_module._exit_after_ap_window_expires(session, main_server, captive_server, 0.1, threading.Event())

    assert close_ap_calls == [1]


def test_ap_window_does_not_close_the_servers_once_already_connected():
    """If session.connected_event is already set by the time this runs
    (a real join landed first), it must return immediately and leave
    both servers alone for _exit_after_success to handle instead."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    main_server, main_thread = _make_test_server()
    captive_server, captive_thread = _make_test_server()
    session.connected_event.set()

    app_module._exit_after_ap_window_expires(session, main_server, captive_server, 0.1, threading.Event())

    time.sleep(0.3)  # long enough that a bug here would have closed them by now
    assert main_thread.is_alive()
    assert captive_thread.is_alive()

    main_server.shutdown()
    captive_server.shutdown()
    main_thread.join(timeout=5)
    captive_thread.join(timeout=5)


def test_ap_window_does_not_close_the_access_point_once_already_connected(monkeypatch):
    """Same as above, for the access point itself: a real join landed
    first, so close_ap() must not run; _exit_after_success and the
    join itself own tearing the AP down on that path."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    main_server, main_thread = _make_test_server()
    captive_server, captive_thread = _make_test_server()
    session.connected_event.set()
    close_ap_calls = []
    monkeypatch.setattr(session, "close_ap", lambda: close_ap_calls.append(1))

    app_module._exit_after_ap_window_expires(session, main_server, captive_server, 0.1, threading.Event())

    assert close_ap_calls == []

    main_server.shutdown()
    captive_server.shutdown()
    main_thread.join(timeout=5)
    captive_thread.join(timeout=5)


def test_ap_window_extends_when_the_reset_event_is_set_before_expiry():
    """The button's "pressed again while the AP is already up" case
    (run()'s SIGUSR1 handler) sets reset_event; the window must restart
    from that moment rather than closing on the original deadline."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    main_server, main_thread = _make_test_server()
    captive_server, captive_thread = _make_test_server()
    reset_event = threading.Event()

    watcher = threading.Thread(
        target=app_module._exit_after_ap_window_expires,
        args=(session, main_server, captive_server, 0.3, reset_event),
        daemon=True,
    )
    watcher.start()

    time.sleep(0.2)  # inside the original 0.3s window
    reset_event.set()  # extend before it would have expired

    time.sleep(0.2)  # past the ORIGINAL deadline, inside the extended one
    assert main_thread.is_alive(), "window should have been extended, not expired yet"

    watcher.join(timeout=5)  # let the extended window actually run out
    assert not main_thread.is_alive()
    assert not captive_thread.is_alive()


def test_ap_window_tolerates_no_captive_server():
    """CAPTIVE_PORT=0 or a bind failure means captive_server is None;
    this must not blow up trying to shut down something that was never
    started, same as _exit_after_success already handles."""
    session = ProvisioningSession(interface="wlan0", simulate=True)
    main_server, main_thread = _make_test_server()

    app_module._exit_after_ap_window_expires(session, main_server, None, 0.1, threading.Event())  # must not raise

    main_thread.join(timeout=5)
    assert not main_thread.is_alive()
    assert not main_thread.is_alive()


# -- start_attempt()/Attempt: what lets button_listener.py's always-on
# process (feature/button-instead-of-pin branch) start more than one
# provisioning attempt across its own lifetime, one at a time, without
# the systemctl/SIGUSR1 round trip an earlier version of this needed to
# reach a second process; see docs/DEVELOPMENT_LOG.md.


def _start_test_attempt(monkeypatch, **overrides):
    """Every test below needs CAPTIVE_PORT disabled (no root for port
    80 in CI) and a free, unprivileged main port, plus throwaway
    cert/key paths so a test run never writes device.crt/device.key
    into the repo's own working directory. simulate mode is already
    the suite-wide default (see SIMULATE's own env-var default), so
    this never touches real nmcli."""
    monkeypatch.setattr(app_module, "CAPTIVE_PORT", 0)
    kwargs = {"host": "127.0.0.1", "port": _free_tcp_port()}
    kwargs.update(overrides)
    return app_module.start_attempt(**kwargs)


def test_start_attempt_returns_a_running_attempt(monkeypatch, tmp_path):
    attempt = _start_test_attempt(
        monkeypatch, cert_path=str(tmp_path / "d.crt"), key_path=str(tmp_path / "d.key")
    )
    try:
        assert attempt.is_running()
    finally:
        attempt.stop()


def test_start_attempt_stop_shuts_the_attempt_down(monkeypatch, tmp_path):
    attempt = _start_test_attempt(
        monkeypatch, cert_path=str(tmp_path / "d.crt"), key_path=str(tmp_path / "d.key")
    )
    attempt.stop()
    assert not attempt.is_running()


def test_start_attempt_assigns_a_fresh_module_level_session(monkeypatch, tmp_path):
    """The Flask routes above read the module-level `session` name
    dynamically on every request; start_attempt() has to actually
    reassign it (not some separate holder) for a second attempt's own
    PIN/keys to be what they see."""
    previous_session = app_module.session
    attempt = _start_test_attempt(
        monkeypatch, cert_path=str(tmp_path / "d.crt"), key_path=str(tmp_path / "d.key")
    )
    try:
        assert app_module.session is not previous_session
        assert app_module.session.pin_for_testing() != previous_session.pin_for_testing()
    finally:
        attempt.stop()


def test_start_attempt_extend_window_keeps_a_short_window_from_closing(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module, "AP_WINDOW_S", 0.3)
    attempt = _start_test_attempt(
        monkeypatch, cert_path=str(tmp_path / "d.crt"), key_path=str(tmp_path / "d.key")
    )
    try:
        time.sleep(0.2)  # inside the original 0.3s window
        attempt.extend_window()
        time.sleep(0.2)  # past the ORIGINAL deadline, inside the extended one
        assert attempt.is_running(), "window should have been extended, not expired yet"
    finally:
        attempt.stop()


def test_start_attempt_closes_itself_once_its_ap_window_runs_out(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module, "AP_WINDOW_S", 0.2)
    attempt = _start_test_attempt(
        monkeypatch, cert_path=str(tmp_path / "d.crt"), key_path=str(tmp_path / "d.key")
    )
    attempt.thread.join(timeout=5)
    assert not attempt.is_running()


# -- /api/provision rate limiting: a second device on the AP must not be
# able to lock the real technician out by spamming garbage submissions


def _garbage_request():
    # Deliberately malformed envelope and a PIN essentially guaranteed
    # to be wrong: the point of these tests is whether the request gets
    # counted and blocked at all, not what happens after it is accepted,
    # so it does not need to be a valid encrypted envelope or the real
    # PIN. This also happens to model the realistic attacker these tests
    # care about: one that never saw the device's own screen.
    return {
        "configurator_pubkey": "not-a-real-key",
        "envelope": {"nonce": "x", "ciphertext": "y"},
        "pin": "000000",
    }


def test_provision_is_rate_limited_after_too_many_attempts_from_one_ip(client, monkeypatch):
    monkeypatch.setattr(app_module, "PROVISION_RATE_LIMIT_MAX_ATTEMPTS", 3)
    app_module.session.start()

    for _ in range(3):
        resp = client.post("/api/provision", json=_garbage_request())
        assert resp.status_code != 429  # the first 3 are each judged on their own merits

    resp = client.post("/api/provision", json=_garbage_request())
    assert resp.status_code == 429
    assert "Retry-After" in resp.headers
    assert "too many attempts" in resp.get_json()["error"].lower()


def test_provision_rate_limit_is_tracked_per_ip_not_globally(client, monkeypatch):
    """A malicious second device on the AP must not be able to lock out
    the real technician's phone, which has a different DHCP-assigned
    address on the same access point."""
    monkeypatch.setattr(app_module, "PROVISION_RATE_LIMIT_MAX_ATTEMPTS", 2)
    app_module.session.start()

    attacker = {"REMOTE_ADDR": "10.42.0.50"}
    technician = {"REMOTE_ADDR": "10.42.0.99"}

    for _ in range(2):
        client.post("/api/provision", json=_garbage_request(), environ_overrides=attacker)
    attacker_resp = client.post("/api/provision", json=_garbage_request(), environ_overrides=attacker)
    assert attacker_resp.status_code == 429

    technician_resp = client.post("/api/provision", json=_garbage_request(), environ_overrides=technician)
    assert technician_resp.status_code != 429


def test_provision_rate_limit_forgets_attempts_older_than_the_window(client, monkeypatch):
    monkeypatch.setattr(app_module, "PROVISION_RATE_LIMIT_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(app_module, "PROVISION_RATE_LIMIT_WINDOW_S", 60)
    app_module.session.start()

    clock = {"now": 1000.0}
    monkeypatch.setattr(app_module.time, "time", lambda: clock["now"])

    client.post("/api/provision", json=_garbage_request())
    blocked = client.post("/api/provision", json=_garbage_request())
    assert blocked.status_code == 429

    clock["now"] += 61  # past the window
    allowed_again = client.post("/api/provision", json=_garbage_request())
    assert allowed_again.status_code != 429


def test_an_accepted_attempt_still_counts_toward_the_limit(client, monkeypatch):
    """The limit exists to bound how many tries one source gets, not just
    how many bad ones; a successful-looking submission must count too,
    or an attacker could burn through the exemption with syntactically
    valid envelopes carrying wrong credentials, which is the actual
    attack this defends against."""
    monkeypatch.setattr(app_module, "PROVISION_RATE_LIMIT_MAX_ATTEMPTS", 1)
    app_module.session.start()
    configurator_pubkey = crypto.KeyPair.generate().public_bytes_b64()

    first = client.post(
        "/api/provision",
        json={
            "configurator_pubkey": configurator_pubkey,
            "envelope": {"nonce": "x", "ciphertext": "y"},
            "pin": app_module.session.pin_for_testing(),
        },
    )
    assert first.status_code != 429

    second = client.post("/api/provision", json=_garbage_request())
    assert second.status_code == 429


# -- setup PIN: the one credential in this exchange that GET /api/pair
# never hands out, so it is what actually distinguishes a real
# technician from anyone who just scripted against the API


def test_provision_rejects_a_wrong_pin_with_a_safe_message(client):
    app_module.session.start()
    configurator_pubkey = crypto.KeyPair.generate().public_bytes_b64()

    resp = client.post(
        "/api/provision",
        json={
            "configurator_pubkey": configurator_pubkey,
            "envelope": {"nonce": "x", "ciphertext": "y"},
            "pin": "000000",
        },
    )

    assert resp.status_code == 400
    body = resp.get_json()
    assert "pin" in body["error"].lower()
    # Must not leak the real PIN back in the rejection message.
    assert app_module.session.pin_for_testing() not in body["error"]


def test_api_pair_never_includes_the_pin(client):
    app_module.session.start()
    resp = client.get("/api/pair")
    body = resp.get_json()
    assert "pin" not in body
    assert app_module.session.pin_for_testing() not in resp.get_data(as_text=True)


def test_api_debug_pin_returns_the_real_pin_in_simulate_mode(client):
    app_module.session.start()
    resp = client.get("/api/debug/pin")
    assert resp.status_code == 200
    assert resp.get_json()["pin"] == app_module.session.pin_for_testing()


def test_api_debug_pin_is_unavailable_outside_simulate_mode(client, monkeypatch):
    monkeypatch.setattr(app_module, "SIMULATE", False)
    resp = client.get("/api/debug/pin")
    assert resp.status_code == 404


# -- /api/status: the contract app.js's init() relies on to show a prior
# failure on a freshly (re)loaded captive-portal page -----------------------
#
# A failed join restarts the device's own AP so the technician can retry,
# which drops the phone's Wi-Fi connection for a few seconds. Reconnecting
# to the same SSID after a full drop commonly reopens the captive portal as
# a brand new page load rather than resuming the one that was polling when
# the AP went down, especially on iOS. app.js's init() now checks this
# endpoint on every load specifically to catch that case; this is the
# server-side contract that fix depends on.


def test_api_status_reports_state_and_error_after_a_failed_join(client):
    session = app_module.session
    session.start()
    session.state = State.FAILED
    session._error = "Could not connect with the details provided. Check the network name, password, and PIN, then try again."

    resp = client.get("/api/status")

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["state"] == "failed"
    assert (
        body["error"]
        == "Could not connect with the details provided. Check the network name, password, and PIN, then try again."
    )


def test_api_status_has_no_error_while_still_waiting_for_credentials(client):
    """The new init() check must stay silent on the ordinary first page
    load, not just on a retry: no error present means nothing shown."""
    session = app_module.session
    session.start()

    resp = client.get("/api/status")

    body = resp.get_json()
    assert body["state"] == "waiting_for_credentials"
    assert body["error"] is None


# -- GET /help: the full setup guide, rendered live, for a technician
# stuck on this page with no laptop or repo clone handy ----------------


def test_help_page_serves_the_rendered_guide(client):
    resp = client.get("/help")
    assert resp.status_code == 200
    assert b"Teton Device: step-by-step configuration guide" in resp.data


def test_help_page_rewrites_image_references_to_its_own_image_route(client):
    resp = client.get("/help")
    body = resp.get_data(as_text=True)
    assert 'src="/help/images/' in body
    assert 'src="images/' not in body


def test_help_page_has_a_link_back_to_the_setup_page(client):
    resp = client.get("/help")
    body = resp.get_data(as_text=True)
    assert 'href="/"' in body


def test_help_images_route_serves_a_real_guide_image(client):
    resp = client.get("/help/images/01-setup-complete.jpg")
    assert resp.status_code == 200
    assert resp.content_type.startswith("image/")


def test_help_images_route_404s_for_a_nonexistent_file(client):
    resp = client.get("/help/images/does-not-exist.jpg")
    assert resp.status_code == 404
