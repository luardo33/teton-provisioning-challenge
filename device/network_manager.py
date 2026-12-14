"""
network_manager.py

Wraps the two network operations the device needs, both done through
NetworkManager's CLI (nmcli), which is the standard way to manage Wi-Fi on
Ubuntu without hand-rolling wpa_supplicant config files:

  1. Bring up a temporary software access point (AP mode) on the device's
     Wi-Fi radio, so the configurator can join it and deliver credentials.
  2. Tear down the AP and join the real target network as a client
     (station mode), using the credentials just received.

A --simulate mode is included so the protocol logic (crypto, HTTP, state
machine) can be developed and tested on any machine, including one with no
Wi-Fi radio at all (e.g. this cloud sandbox). In simulate mode, no real
`nmcli` calls are made; instead the class logs what it *would* do and
returns a fabricated success/failure so the rest of the pipeline can be
exercised end to end. Real hardware runs must use --simulate false
(the default), which requires:
  - Ubuntu with NetworkManager installed and running
  - A Wi-Fi adapter whose driver supports AP (master) mode, exclusively
    available to this machine/VM (see README for passthrough notes)
  - Root privileges (nmcli needs them for most of these operations)
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("teton.network_manager")

AP_CONNECTION_NAME = "teton-provisioning-ap"
TARGET_CONNECTION_NAME = "teton-target-network"

# Seen once on real hardware: nmcli running "connection up" immediately
# after deleting and rewriting a same-named keyfile connection, then
# reloading, can report the secret as missing even though the keyfile on
# disk already has it. See connect_to_network()'s retry around this exact
# message, and CLAUDE.md's "Known gaps" for the current status.
TARGET_SECRET_MISSING_MARKER = "Secrets were required, but not provided"

# Confirmed a second time on real hardware: two attempts
# roughly 10 seconds apart, each doing its own delete/rewrite/reload,
# both failed with this exact message. The join only succeeded once a
# human restarted the whole setup AP and resubmitted close to a minute
# later. The retry below previously moved straight to its second attempt
# with no real delay; the only thing that correlated with success so far
# is wall-clock time for NetworkManager to settle, not a second write by
# itself, so the retry now waits for some of that before trying again.
# This is a pragmatic mitigation chosen from what was actually observed,
# not a confirmed root-cause fix.
TARGET_RETRY_BACKOFF_S = 5.0

# Every nmcli call below went through subprocess.run with no timeout at
# all until a real-hardware session where the device got stuck in
# State.CONNECTING indefinitely (systemd showed the unit still
# active/running minutes after a technician submitted credentials, with
# no "Connected to target network" or "Failed to join" ever logged).
# connect_to_network()'s own timeout_s/scan_timeout_s only bound the
# polling loops around nmcli, never the "connection up" call itself: if
# that single subprocess call hangs, which real-world nmcli is known to
# do against a slow or unresponsive AP, nothing here would ever notice,
# the background thread in provisioning_session.py would never return,
# and the technician would be stuck with no error and no way to retry
# short of killing the process by hand. This was not confirmed with a
# py-spy dump the way the earlier shutdown hang was, so treat this as
# the best explanation found, not a certainty, the same honesty
# TARGET_RETRY_BACKOFF_S above already applies to a different nmcli
# flakiness finding. Chosen generously: any
# single nmcli call legitimately finishing in under half a minute is a
# reasonable floor, well above connect_to_network's own 25s
# default for the whole join, including this call.
NMCLI_CALL_TIMEOUT_S = 30.0

# NetworkManager's "shared" hotspot mode (used by `nmcli device wifi
# hotspot`, see start_access_point) runs its own dnsmasq instance for
# the AP, and that instance reads every *.conf file in this directory
# each time it starts. Dropping a wildcard "address=/#/<ip>" record
# here is what makes every DNS lookup on the setup AP resolve to the
# device itself, which is what a phone's OS-level captive-portal probe
# needs in order to reach captive_portal.py at all (it always looks up
# a hostname, never an IP). A module-level constant, not hardcoded
# inline, so tests can point it at a throwaway directory instead of the
# real system path.
DNSMASQ_HIJACK_DIR = "/etc/NetworkManager/dnsmasq-shared.d"
DNSMASQ_HIJACK_FILE = "90-teton-captive-portal.conf"

# Same conf-dir, a different dnsmasq setting: dhcp-lease-max caps how many
# DHCP leases this dnsmasq instance will ever hand out at once. Setting it
# to 1 means at most one device can hold a usable IP address on the setup
# AP at any moment. A second phone can still associate to the Wi-Fi radio
# itself (dnsmasq does not control that, hostapd/wpa_supplicant does), but
# without a lease it has no IP in the AP's subnet and no route to this
# device's HTTP server, so it cannot reach /api/pair or /api/provision at
# all. This is enforcement at the DHCP layer, not the application layer:
# it closes the "which of two connected phones does this attempt's
# credentials apply to" ambiguity by making sure there is never more
# than one actual candidate on the AP at all, regardless of whatever
# else (physical button access) is also checked before credentials are
# accepted. See docs/ARCHITECTURE.md.
DHCP_SINGLE_CLIENT_FILE = "10-teton-single-client.conf"

# NetworkManager's shared-mode dnsmasq helper persists its DHCP lease
# database here, named per interface, independently of which connection
# (AP name/SSID) is currently using that interface. Seen on real hardware:
# stop_access_point() deletes the connection, but this file survives that,
# so a lease handed out during one AP session is still on disk, and still
# counted as active until its lease time naturally elapses, the next time
# a fresh AP comes up on the same interface. Combined with
# dhcp-lease-max=1 above, one stale-but-unexpired lease from an earlier
# session is enough to make the new dnsmasq refuse every DHCP request on
# a later run: the phone associates at the Wi-Fi layer but never gets an
# IP, so it has no route to this device at all. remove_single_client_limit
# clears this file for exactly that reason, not just the conf snippet.
NM_DNSMASQ_LEASE_DIR = "/var/lib/NetworkManager"

# NetworkManager watches this directory for connection profile files
# (*.nmconnection, "keyfile" format). connect_to_network() writes the
# target network's profile directly here instead of passing the real
# facility password to nmcli as a command-line argument, which would
# otherwise be briefly visible to anything able to read
# /proc/<pid>/cmdline while that command runs. A module-level constant,
# not hardcoded inline, so tests can point it at a throwaway directory
# instead of the real system path.
NM_SYSTEM_CONNECTIONS_DIR = "/etc/NetworkManager/system-connections"

# NetworkManager's "shared" connection mode has used this exact gateway
# address as its deterministic default for its autoconfigured subnet for a
# long time, as long as that address is not already in use elsewhere on the
# system, which is true for a dedicated provisioning device with no other
# shared connections. It is only ever used as a guess to pre-stage the
# hijack file before the AP (and its dnsmasq) exist, so the common case
# needs no restart at all. The actual gateway IP is always re-read from
# NetworkManager afterwards and never trusted blindly; this file already
# got burned once assuming a fixed address (192.168.4.1, see start()).
DEFAULT_SHARED_AP_GATEWAY = "10.42.0.1"


class NetworkOperationError(RuntimeError):
    pass


def _reject_control_characters(ssid: str, password: str) -> None:
    """Raises ValueError if ssid or password contains a control character
    (anything below 0x20, or 0x7F/DEL, newline and carriage return
    included).

    _write_target_connection_profile below writes both values straight
    into a NetworkManager keyfile (an INI-style format), one key per
    line, with a plain f-string and no escaping. A literal newline or
    carriage return in either value would not just produce a malformed
    SSID or password: it would end the current "ssid=" or "psk=" line
    early and let whatever follows be parsed as new lines in that same
    file, letting a crafted value inject arbitrary keys into a 0600
    root-owned connection profile, for example a "key-mgmt=none" line
    that disables WPA entirely.

    provisioning_session.receive_credentials() is the one place every
    real submission path goes through, and it already rejects this
    before ever calling in here (see its own validation, which also
    enforces the 802.11/WPA-PSK length limits this check does not).
    This is a second, independent guard placed at the point the file is
    actually written, so a future caller of connect_to_network() that
    skips that validation still cannot corrupt a system connection
    file.
    """
    for label, value in (("ssid", ssid), ("password", password)):
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
            raise ValueError(
                f"Refusing to write a NetworkManager keyfile: {label} contains a "
                "control character, which would corrupt the connection profile."
            )


def _redact_for_log(args: list[str]) -> list[str]:
    """Return a copy of an nmcli argument list with any value following a
    literal "password" token replaced. nmcli takes a Wi-Fi password as a
    plain positional argument, which otherwise ends up verbatim in the
    log line below. connect_to_network() no longer passes the real
    facility password to nmcli this way (see
    _write_target_connection_profile), but start_access_point() still
    passes the setup AP's own one-time password as a "password" argument,
    and this redaction covers that and any future nmcli call shaped the
    same way."""
    redacted = list(args)
    for i, token in enumerate(redacted):
        if token == "password" and i + 1 < len(redacted):
            redacted[i + 1] = "***"
    return redacted


@dataclass
class ApConfig:
    interface: str
    ssid: str
    passphrase: str
    band: str = "bg"  # 2.4GHz is the safest default for widest device support


class NetworkManager:
    """Thin wrapper over nmcli, with a simulate mode for hardware-free testing."""

    def __init__(self, simulate: bool = False):
        self.simulate = simulate

    # -- low level -----------------------------------------------------

    def _run(
        self,
        args: list[str],
        best_effort: bool = False,
        timeout_s: float = NMCLI_CALL_TIMEOUT_S,
    ) -> subprocess.CompletedProcess:
        """best_effort=True marks a call whose own caller never treats a
        non-zero exit as a real failure, such as an idempotent "delete
        this profile if it exists" cleanup, where nmcli's "unknown
        connection" just means there was nothing to clean up. Logging
        that at ERROR unconditionally meant every single AP start, on
        the very first run or any run after a clean teardown, printed a
        scary-looking error line for a condition that was never actually
        a problem. Such a call is still logged, just at DEBUG, so the
        detail is there for anyone actually debugging nmcli behavior,
        without reading as something broken on every normal run.

        timeout_s bounds the nmcli process itself, not just whatever
        polling loop a caller builds on top of this (see
        NMCLI_CALL_TIMEOUT_S's own comment for the real-hardware hang
        that had no such bound anywhere). A timeout is reported back as
        an ordinary failed CompletedProcess, the same shape every
        existing caller already handles via returncode/stderr, rather
        than a raised exception a caller would otherwise have to add
        handling for individually.
        """
        logger.debug("nmcli %s", " ".join(_redact_for_log(args)))
        if self.simulate:
            logger.info("[SIMULATE] would run: nmcli %s", " ".join(_redact_for_log(args)))
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        try:
            result = subprocess.run(
                ["nmcli", *args],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            logger.error(
                "nmcli %s timed out after %.0fs with no response",
                " ".join(_redact_for_log(args)),
                timeout_s,
            )
            return subprocess.CompletedProcess(
                args, returncode=1, stdout="", stderr=f"nmcli call timed out after {timeout_s:.0f}s"
            )
        if result.returncode != 0:
            if best_effort:
                logger.debug(
                    "nmcli %s (non-zero, expected if there was nothing to do): %s",
                    " ".join(_redact_for_log(args)),
                    result.stderr.strip(),
                )
            else:
                logger.error("nmcli failed: %s", result.stderr.strip())
        return result

    # -- AP mode ---------------------------------------------------------

    def start_access_point(self, config: ApConfig) -> None:
        """Bring up a temporary Wi-Fi AP on the given interface."""
        logger.info(
            "Starting temporary AP ssid=%s on interface=%s",
            config.ssid,
            config.interface,
        )
        # Release the interface from whatever it is currently connected
        # to. "nmcli device wifi hotspot" documents doing this handoff
        # itself, but on real hardware it has been observed to fail with
        # "IP configuration could not be reserved" when the interface
        # was still actively holding a lease from a prior connection.
        # Disconnecting first removes that race entirely. A
        # freshly-flashed production device is never connected to
        # anything yet, so this is a no-op there (nmcli reports "not
        # active", caught by best_effort below); it matters for a
        # general-purpose laptop doubling as the test device, or a
        # device recovering from an earlier interrupted run, putting
        # either into the same clean starting state a real device would
        # have, without needing a separate manual reset step first.
        self._run(["device", "disconnect", config.interface], best_effort=True)
        if not self.simulate:
            # Disconnecting is not instantaneous: NetworkManager can still
            # be tearing down the old connection, or racing to autoconnect
            # it again, for a brief moment after the command above
            # returns. Starting the hotspot activation during that window
            # was observed on real hardware to fail with "Connection
            # activation failed: The device's active connection
            # disappeared." Waiting for the device to actually report
            # disconnected first removes that race, the same pattern
            # _wait_for_ssid uses for the post-AP scan cache below.
            self._wait_for_device_disconnected(config.interface)
        # Remove any stale profile with the same name first (idempotency).
        # Expected to fail with "unknown connection" whenever there is
        # nothing stale to remove, which is the common case.
        self._run(["connection", "delete", AP_CONNECTION_NAME], best_effort=True)

        result = self._run(
            [
                "device",
                "wifi",
                "hotspot",
                "ifname",
                config.interface,
                "con-name",
                AP_CONNECTION_NAME,
                "ssid",
                config.ssid,
                "password",
                config.passphrase,
            ]
        )
        if not self.simulate and result.returncode != 0:
            raise NetworkOperationError(f"Failed to start AP: {result.stderr}")

    def stop_access_point(self) -> None:
        logger.info("Stopping temporary AP")
        # Neither call's return code is checked: this is also best-effort
        # cleanup, and "unknown connection" here just means the AP was
        # already down or never started.
        self._run(["connection", "down", AP_CONNECTION_NAME], best_effort=True)
        self._run(["connection", "delete", AP_CONNECTION_NAME], best_effort=True)

    def is_connection_active(self, name: str) -> bool:
        """True if a saved connection by this name is currently
        activated. Point query, no polling/waiting, unlike
        _wait_for_active's own use of the same underlying nmcli query:
        a caller deciding whether to start something idempotently wants
        the state right now, not to wait for a transition. In simulate
        mode, always False (nothing real is ever actually up), so a
        caller relying on this for idempotency gets exercised the same
        way --simulate drives every other nmcli-backed check."""
        if self.simulate:
            return False
        result = self._run(["-t", "-f", "GENERAL.STATE", "connection", "show", name], best_effort=True)
        # Exact match, not a substring check: "deactivated" contains
        # "activated" too, which a naive "in" check would wrongly treat
        # as active.
        return result.stdout.strip().lower() == "activated"

    def delete_connection(self, name: str) -> None:
        """Deletes a saved connection profile by name, if one exists.
        Always best-effort: "unknown connection" just means there was
        nothing to remove, the common case right after a fresh install
        or a previous clean reset, not a real failure. Factored out of
        stop_access_point()/connect_to_network()'s own inline delete
        calls (which stay as they were, each already covered by its own
        tests) so ProvisioningSession.factory_reset() has one public,
        named operation to call instead of reaching into private nmcli
        argument lists itself."""
        self._run(["connection", "delete", name], best_effort=True)

    # -- captive-portal DNS hijack -----------------------------------------
    #
    # Best effort on both sides: if any step here fails (no root, the
    # distro lays out NetworkManager's config differently, dnsmasq is not
    # what is actually running), this only means a phone never gets the
    # automatic pop-up and has to open a browser by hand, exactly like
    # before this feature existed. It must never raise and block or break
    # the core provisioning flow, which has to keep working regardless.
    #
    # A SIGHUP to dnsmasq, which is the commonly documented way to make it
    # re-read --conf-dir snippets without dropping its DHCP leases, was
    # tried first and measured on a real Ubuntu 26.04 LTS laptop: the
    # signal had no effect at all, confirmed with repeated `dig` queries
    # against the AP's own dnsmasq both before and after a manual SIGHUP.
    # A freshly spawned dnsmasq, with the same file already on disk,
    # picked it up immediately. So the only confirmed-working way to make
    # an already-running AP apply a hijack file is to bounce the whole
    # connection and let NetworkManager respawn dnsmasq from scratch.

    def prestage_captive_dns(self, guessed_ip: str = DEFAULT_SHARED_AP_GATEWAY) -> None:
        """Write the hijack file before start_access_point() is even
        called, so the very first dnsmasq NetworkManager spawns for this
        AP already has it and enable_captive_dns below needs no restart
        at all in the common case where guessed_ip turns out right.
        Deliberately does not restart anything itself: there is nothing
        running yet to restart."""
        if self.simulate:
            return
        try:
            os.makedirs(DNSMASQ_HIJACK_DIR, exist_ok=True)
            path = os.path.join(DNSMASQ_HIJACK_DIR, DNSMASQ_HIJACK_FILE)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"address=/#/{guessed_ip}\n")
            logger.debug("Pre-staged captive-portal DNS hijack for guessed gateway %s", guessed_ip)
        except OSError as exc:
            logger.warning("Could not pre-stage captive-portal DNS hijack: %s", exc)

    def limit_ap_to_single_client(self) -> None:
        """Writes a dnsmasq conf-dir snippet capping this AP's DHCP server
        to one active lease (dhcp-lease-max=1), so only one device can
        ever hold a usable IP on the setup AP at a time.

        Must be called before start_access_point(), for the same reason
        prestage_captive_dns() must be: dnsmasq only reads *.conf files in
        DNSMASQ_HIJACK_DIR when it starts, not on SIGHUP (see
        enable_captive_dns's docstring for the measured proof of that).
        Unlike the captive-DNS hijack, this value never depends on
        anything discovered at runtime (it is always 1, by policy, not a
        guess), so there is no equivalent of enable_captive_dns needed
        here: nothing to compare against, nothing to conditionally
        restart for. It is simply written once, ahead of time.
        """
        if self.simulate:
            return
        try:
            os.makedirs(DNSMASQ_HIJACK_DIR, exist_ok=True)
            path = os.path.join(DNSMASQ_HIJACK_DIR, DHCP_SINGLE_CLIENT_FILE)
            with open(path, "w", encoding="utf-8") as f:
                f.write("dhcp-lease-max=1\n")
            logger.info("Setup AP limited to a single connected device (dhcp-lease-max=1)")
        except OSError as exc:
            logger.warning("Could not write single-client DHCP limit: %s", exc)

    def clear_stale_dhcp_lease(self, interface: str) -> None:
        """Deletes NM_DNSMASQ_LEASE_DIR's per-interface lease file, if any.

        Split out of remove_single_client_limit() (which still calls this)
        after a real-hardware session where that was not enough: it was
        only ever called right after a join attempt, as teardown before
        connecting to the target network. A process that never reaches
        that point, a `kill -9` of a stuck process being the concrete
        case seen, leaves this exact file behind. The next fresh
        start() then calls limit_ap_to_single_client
        (dhcp-lease-max=1) against a dnsmasq instance whose lease file
        already has an entry in it from the dead session, so the very
        first real DHCP request on the new AP is refused, and the
        technician's phone associates at the Wi-Fi layer but never gets
        an IP: confirmed directly on real hardware by inspecting the
        lease file and finding exactly one stale entry.

        Called from two places now: here (after a join, the original
        case) and from start(), before the AP comes up at all, so a
        fresh session is never at the mercy of how the previous one
        ended."""
        if self.simulate:
            return
        try:
            lease_path = os.path.join(NM_DNSMASQ_LEASE_DIR, f"dnsmasq-{interface}.leases")
            if os.path.exists(lease_path):
                os.remove(lease_path)
                logger.info("Cleared stale DHCP lease database for %s", interface)
        except OSError as exc:
            logger.warning("Could not clear stale DHCP lease database for %s: %s", interface, exc)

    def remove_single_client_limit(self, interface: str) -> None:
        """Mirrors disable_captive_dns(): only ever called right after
        stop_access_point() has already torn down the AP connection and
        its dnsmasq along with it, so there is nothing left to restart,
        just stale files to clean up before the next AP start.

        Also clears the interface's dnsmasq lease database via
        clear_stale_dhcp_lease(), not just the dhcp-lease-max conf
        snippet: see NM_DNSMASQ_LEASE_DIR's own comment for the
        real-hardware finding that made this necessary. Without this,
        dhcp-lease-max=1 can end up enforced against a lease from a
        previous session rather than the current one, silently refusing
        the current technician's phone an IP. This alone was not enough
        on its own, see clear_stale_dhcp_lease()'s docstring for why
        start() now also calls it directly, before the AP even exists."""
        if self.simulate:
            return
        try:
            path = os.path.join(DNSMASQ_HIJACK_DIR, DHCP_SINGLE_CLIENT_FILE)
            if os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            logger.warning("Could not remove single-client DHCP limit file: %s", exc)
        self.clear_stale_dhcp_lease(interface)

    def enable_captive_dns(self, ap_ip: str) -> None:
        """Ensures the hijack file matches the AP's real ap_ip, which is
        only known once the AP is actually up. If prestage_captive_dns
        already wrote this exact address, the running dnsmasq already has
        it loaded correctly and nothing further needs to happen. Only
        when the file is missing or wrong (no prestage call was made, or
        NetworkManager picked a gateway other than the guessed default)
        does this write the correct file and pay for a restart."""
        if self.simulate:
            logger.info("[SIMULATE] would redirect all DNS lookups on the AP to %s", ap_ip)
            return
        path = os.path.join(DNSMASQ_HIJACK_DIR, DNSMASQ_HIJACK_FILE)
        wanted_contents = f"address=/#/{ap_ip}\n"
        try:
            try:
                with open(path, encoding="utf-8") as f:
                    already_correct = f.read() == wanted_contents
            except FileNotFoundError:
                already_correct = False
            if already_correct:
                logger.info(
                    "Captive-portal DNS hijack already correct for %s, no restart needed", ap_ip
                )
                return
            os.makedirs(DNSMASQ_HIJACK_DIR, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(wanted_contents)
            self._restart_dnsmasq()
            logger.info("Captive-portal DNS hijack enabled: all AP lookups resolve to %s", ap_ip)
        except OSError as exc:
            logger.warning("Could not enable captive-portal DNS hijack: %s", exc)

    def disable_captive_dns(self) -> None:
        """Only ever called right after stop_access_point(), which has
        already deleted the AP connection and its dnsmasq along with it
        (see provisioning_session.py). There is nothing left to restart
        here, so this just removes the now-stale hijack file so it is not
        sitting there the next time an AP starts."""
        if self.simulate:
            return
        try:
            path = os.path.join(DNSMASQ_HIJACK_DIR, DNSMASQ_HIJACK_FILE)
            if os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            logger.warning("Could not remove captive-portal DNS hijack file: %s", exc)

    def _restart_dnsmasq(self) -> None:
        # Bounce the AP connection so NetworkManager tears down and
        # respawns its shared-mode dnsmasq helper, which reads every
        # *.conf file in DNSMASQ_HIJACK_DIR again as part of starting up.
        # This briefly drops the AP; enable_captive_dns is only ever
        # called right after the AP first comes up, before a phone has
        # had any chance to join it yet.
        self._run(["connection", "down", AP_CONNECTION_NAME])
        self._run(["connection", "up", AP_CONNECTION_NAME])

    # -- joining the real network -----------------------------------------

    def _write_target_connection_profile(self, interface: str, ssid: str, password: str) -> str:
        """Writes the target network's connection as a NetworkManager
        keyfile at NM_SYSTEM_CONNECTIONS_DIR, with 0600 permissions from
        the moment the file is created (the mode is passed directly to
        os.open's O_CREAT, not applied with a separate chmod afterward,
        which would leave a brief window at the more permissive default
        mode).

        This exists so the real facility Wi-Fi password never has to be
        passed to nmcli as a command-line argument, which would make it
        briefly visible to anything able to read /proc/<pid>/cmdline
        while that command runs. The setup AP's own one-time password
        (start_access_point) is not changed by this: it is random,
        single-session, and expired within minutes of being shown, a
        different risk than a standing facility password.

        Raises ValueError (via _reject_control_characters) if ssid or
        password contains a control character, which this keyfile's
        plain INI-style format has no escaping for.
        """
        _reject_control_characters(ssid, password)
        if self.simulate:
            return os.path.join(NM_SYSTEM_CONNECTIONS_DIR, f"{TARGET_CONNECTION_NAME}.nmconnection")
        os.makedirs(NM_SYSTEM_CONNECTIONS_DIR, exist_ok=True)
        path = os.path.join(NM_SYSTEM_CONNECTIONS_DIR, f"{TARGET_CONNECTION_NAME}.nmconnection")
        contents = (
            "[connection]\n"
            f"id={TARGET_CONNECTION_NAME}\n"
            "type=wifi\n"
            f"interface-name={interface}\n"
            # NetworkManager's own default for a new connection is
            # autoconnect=true, so leaving this out would behave the
            # same today. Written explicitly anyway: this is exactly
            # the setting a brief facility Wi-Fi outage after a
            # successful join relies on (NetworkManager reconnects on
            # its own, this project is not involved), so it should not
            # be left to an implicit default that could change. See
            # docs/DESIGN_DISCUSSION.md item 5.
            "autoconnect=true\n"
            "\n"
            "[wifi]\n"
            "mode=infrastructure\n"
            f"ssid={ssid}\n"
            "\n"
            "[wifi-security]\n"
            "key-mgmt=wpa-psk\n"
            f"psk={password}\n"
            # Without an explicit flags value, whether this secret counts as
            # "already stored, no agent needed" is left for NetworkManager to
            # infer, and that inference happens at the moment the file is
            # parsed. Right after a delete+rewrite of the same filename, that
            # moment can land before NM's own parse of this file has fully
            # settled (see TARGET_SECRET_MISSING_MARKER and the "connection
            # load" comment below). Writing 0 (NM_SETTING_SECRET_FLAG_NONE)
            # here makes that explicit in the file itself, so there is
            # nothing left to infer: this was seen as a plausible
            # contributor to the real-hardware race, not a confirmed
            # single cause.
            "psk-flags=0\n"
            "\n"
            "[ipv4]\n"
            "method=auto\n"
            "\n"
            "[ipv6]\n"
            "method=auto\n"
        )
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(contents)
        return path

    def connect_to_network(
        self,
        interface: str,
        ssid: str,
        password: str,
        timeout_s: float = 25.0,
        scan_timeout_s: float = 15.0,
    ) -> bool:
        """Join the target Wi-Fi network as a client using the given credentials.

        Returns True if NetworkManager reports the connection as active
        within timeout_s, False otherwise. The password is written
        straight into a 0600 keyfile connection profile
        (_write_target_connection_profile), never passed to nmcli as a
        command-line argument. Neither does the SSID: "connection up"
        below takes the fixed profile name (TARGET_CONNECTION_NAME) and
        the interface name, not the SSID itself, so the real facility
        SSID never reaches argv either. (An earlier version of this
        docstring said the SSID still appeared there; it no longer
        does.)

        The radio was just running in AP mode (start_access_point /
        stop_access_point). NetworkManager's scan cache is stale right
        after that switch, so an immediate join attempt can fail with
        "no network with SSID found" even though the target network is
        reachable and the credentials are correct. Rather than guessing
        a fixed number of retries, this waits for the condition that
        actually matters: the target SSID showing up in a fresh scan,
        bounded by scan_timeout_s, before attempting to join at all.

        Seen on real hardware more than once: "connection up" failing
        right after the keyfile write and load below, with nmcli reporting
        the wifi-security secret as missing even though the keyfile on
        disk already has it (TARGET_SECRET_MISSING_MARKER). The first time,
        a single retry of the whole write/load/up sequence recovered
        immediately. The second time, both the first attempt and that one
        retry failed with the exact same message, which is why this now
        also writes the secret with explicit psk-flags=0 and loads the
        written file directly with "connection load <path>" instead of a
        blanket "connection reload", on top of waiting for nmcli's own
        view of the connection to show the secret before calling
        "connection up" at all. None of this is a confirmed root-cause fix
        (nothing here runs under real nmcli in CI); the bounded retry
        stays in place as a safety net either way.

        Seen a third time since then, still with this same message. What
        is not fully clear from that run's own log is whether this
        function's one internal retry also fired and also failed, or
        whether only the first attempt was captured; either way, the only
        thing that actually recovered it was a human restarting the whole
        setup AP and resubmitting roughly a minute later, not a second
        quick write. TARGET_RETRY_BACKOFF_S now puts a real wait in front
        of this function's own retry for that reason, a pragmatic
        response to what was observed, still not a confirmed root-cause
        fix. See CLAUDE.md's "Known gaps" for the current status.
        """
        logger.info("Joining target network on interface=%s", interface)
        # Same idempotent cleanup as start_access_point(): expected to
        # fail with "unknown connection" whenever there is no stale
        # profile from an earlier attempt to remove. This also deletes
        # the old keyfile on disk, if one is left over from a prior
        # attempt.
        self._run(["connection", "delete", TARGET_CONNECTION_NAME], best_effort=True)

        if self.simulate:
            logger.info(
                "[SIMULATE] would write a keyfile connection profile (password never on "
                "the command line) and run: nmcli connection up %s ifname %s",
                TARGET_CONNECTION_NAME,
                interface,
            )
            # Simulated "real" network join always succeeds so the rest of
            # the pipeline (status reporting back to the configurator) can
            # be exercised in tests.
            time.sleep(0.2)
            return True

        if not self._wait_for_ssid(interface, ssid, scan_timeout_s):
            logger.error(
                "Gave up waiting for ssid to appear in scan results after %.0fs",
                scan_timeout_s,
            )
            return False

        # receive_credentials() already validates ssid/password before a
        # real submission ever reaches here, so this should never fire
        # in practice. It exists for a caller that bypasses that
        # validation: failing the join cleanly here, through the same
        # retry/AP-restart path as a wrong password, beats letting
        # _write_target_connection_profile's ValueError propagate out of
        # this function, which callers (receive_credentials runs this on
        # a background thread) do not expect and are not set up to
        # catch.
        try:
            _reject_control_characters(ssid, password)
        except ValueError as exc:
            logger.error("Refusing to join target network: %s", exc)
            return False

        max_attempts = 2
        for attempt in range(1, max_attempts + 1):
            profile_path = self._write_target_connection_profile(interface, ssid, password)
            # Force NetworkManager to notice the keyfile just written.
            # Previously this was "connection reload", which rescans every
            # system connection file NM knows about looking for anything
            # changed out of band. "connection load <path>" instead targets
            # this exact file: it is nmcli's documented way to pick up one
            # new or just-changed keyfile, and gives NM one specific file to
            # parse right now instead of a sweep over everything, which is
            # less work to race against. This is the other half of the
            # psk-flags=0 change above: together they were the best
            # explanation found for nmcli occasionally reporting this
            # connection's secret as missing immediately after a
            # delete+rewrite (TARGET_SECRET_MISSING_MARKER), though the
            # exact root cause is still not confirmed, since nothing here
            # runs under real nmcli in CI.
            self._run(["connection", "load", profile_path])
            if not self._wait_for_secret_loaded():
                logger.debug(
                    "nmcli did not report the target connection's secret "
                    "as loaded within the wait window, attempting the "
                    "join anyway"
                )
            result = self._run(["connection", "up", TARGET_CONNECTION_NAME, "ifname", interface])

            if result.returncode == 0:
                return self._wait_for_active(timeout_s)

            if attempt < max_attempts and TARGET_SECRET_MISSING_MARKER in result.stderr:
                logger.info(
                    "Join failed with nmcli reporting the secret as "
                    "missing right after a reload, waiting %.0fs before "
                    "retrying once (known real-hardware timing issue, see "
                    "CLAUDE.md's Known gaps)",
                    TARGET_RETRY_BACKOFF_S,
                )
                self._run(["connection", "delete", TARGET_CONNECTION_NAME], best_effort=True)
                time.sleep(TARGET_RETRY_BACKOFF_S)
                continue

            logger.error("Failed to join target network: %s", result.stderr.strip())
            return False

        return False

    def _wait_for_secret_loaded(
        self, timeout_s: float = 3.0, poll_interval_s: float = 0.2
    ) -> bool:
        """Polls nmcli's own view of the just-written target connection
        until it reports the wifi-security secret as present, or gives up
        after timeout_s.

        Best-effort: if this never sees the secret, connect_to_network()
        still tries "connection up" anyway and relies on its own retry if
        that fails, rather than stopping the whole join attempt here.
        """
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            result = self._run(
                ["-s", "-g", "802-11-wireless-security.psk", "connection", "show", TARGET_CONNECTION_NAME],
                best_effort=True,
            )
            if result.stdout.strip():
                return True
            time.sleep(poll_interval_s)
        return False

    def _wait_for_ssid(
        self, interface: str, ssid: str, scan_timeout_s: float, poll_interval_s: float = 1.5
    ) -> bool:
        """Rescan until the given ssid shows up, or scan_timeout_s runs out.

        Right after stop_access_point(), the radio's scan list still
        reflects AP mode. A rescan request can also be rejected with
        "too soon" if one just ran on this interface; that is not fatal,
        it just means the next poll below will pick up whatever the
        radio already found in the meantime.
        """
        deadline = time.time() + scan_timeout_s
        self._run(["device", "wifi", "rescan", "ifname", interface])
        while time.time() < deadline:
            result = self._run(["-t", "-f", "SSID", "device", "wifi", "list", "ifname", interface])
            seen = {line.strip() for line in result.stdout.splitlines() if line.strip()}
            if ssid in seen:
                return True
            time.sleep(poll_interval_s)
            self._run(["device", "wifi", "rescan", "ifname", interface])
        return False

    def _wait_for_active(self, timeout_s: float) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            result = self._run(["-t", "-f", "GENERAL.STATE", "connection", "show", TARGET_CONNECTION_NAME])
            if "activated" in result.stdout.lower():
                return True
            time.sleep(1.0)
        return False

    def _wait_for_device_disconnected(self, interface: str, timeout_s: float = 5.0, poll_interval_s: float = 0.3) -> bool:
        """Polls the device's own state (not a named connection, since we
        do not know what it was previously connected to) until it reports
        disconnected, or gives up after timeout_s.

        Best-effort by nature: if the device never settles (stuck on
        "deactivating", or some driver-specific quirk), this just returns
        False and start_access_point() proceeds anyway, logging whatever
        nmcli reports for the hotspot attempt itself. Giving up rather
        than blocking forever is the right trade-off here, same as
        _wait_for_ssid's own timeout.
        """
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            result = self._run(["-t", "-f", "GENERAL.STATE", "device", "show", interface])
            if "disconnected" in result.stdout.lower():
                return True
            time.sleep(poll_interval_s)
        logger.debug(
            "Gave up waiting for interface=%s to report disconnected after %.1fs, "
            "proceeding to start the AP anyway",
            interface,
            timeout_s,
        )
        return False

    def current_ip_address(self, interface: str) -> Optional[str]:
        if self.simulate:
            return "192.0.2.42"  # TEST-NET-1, obviously fake, for simulated runs
        result = self._run(["-t", "-f", "IP4.ADDRESS", "device", "show", interface])
        line = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
        # Format is typically "IP4.ADDRESS[1]:192.168.1.23/24"
        if ":" in line:
            addr = line.split(":", 1)[1]
            return addr.split("/")[0]
        return None
