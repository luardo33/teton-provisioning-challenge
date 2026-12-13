/*
 * app.js — the configurator application.
 *
 * Runs entirely in the technician's browser (phone or laptop), served
 * locally by the device over its temporary access point. No CDN, no
 * external network calls: nacl-fast.min.js is vendored locally so this
 * works with zero internet access, as required.
 *
 * POST /api/provision also carries the one-time setup PIN the
 * technician reads off the device's own screen (see
 * device/provisioning_session.py). It is never fetched by this script;
 * GET /api/pair already hands the device's public key to anyone on the
 * setup AP, so confirming the fingerprint only guards against a rogue
 * device, not a rogue configurator, and the PIN is what closes that gap.
 *
 * Crypto split:
 *   - X25519 scalar multiplication: done with tweetnacl (nacl.scalarMult),
 *     because browser support for X25519 inside native WebCrypto is
 *     inconsistent across browsers/versions.
 *   - HKDF-SHA256 and AES-256-GCM: done with the browser's native
 *     SubtleCrypto, which has solid, consistent support for both and is
 *     wire-compatible with Python's `cryptography` library used on the
 *     device side (same RFC 5869 HKDF, same AES-GCM ciphertext||tag
 *     framing).
 */

const HKDF_INFO = new TextEncoder().encode("teton-provisioning-v1");

function b64urlEncode(bytes) {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_");
}

function b64urlDecode(str) {
  let s = str.replace(/-/g, "+").replace(/_/g, "/");
  while (s.length % 4) s += "=";
  const bin = atob(s);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes;
}

async function deriveSessionKey(sharedSecretBytes) {
  // Matches device/crypto_utils.py derive_session_key(): HKDF-SHA256,
  // salt = 32 zero bytes (the RFC 5869 default used when no salt is
  // supplied), info = "teton-provisioning-v1", 32-byte output.
  const ikm = await crypto.subtle.importKey(
    "raw",
    sharedSecretBytes,
    "HKDF",
    false,
    ["deriveBits"]
  );
  const zeroSalt = new Uint8Array(32); // all zeros, matches the Python default
  const bits = await crypto.subtle.deriveBits(
    { name: "HKDF", hash: "SHA-256", salt: zeroSalt, info: HKDF_INFO },
    ikm,
    256
  );
  return crypto.subtle.importKey("raw", bits, "AES-GCM", false, ["encrypt", "decrypt"]);
}

async function encryptPayload(aesKey, obj, associatedData) {
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const plaintext = new TextEncoder().encode(JSON.stringify(obj));
  // additionalData is authenticated but not encrypted: matches
  // device/crypto_utils.py's associated_data, set to the device_id so
  // this envelope only decrypts against the one device it was built
  // for, not any other device waiting for setup at the same time.
  const ciphertextBuf = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv: nonce, additionalData: associatedData, tagLength: 128 },
    aesKey,
    plaintext
  );
  return {
    nonce: b64urlEncode(nonce),
    ciphertext: b64urlEncode(new Uint8Array(ciphertextBuf)),
  };
}

// -- app state ---------------------------------------------------------

let devicePublicKeyBytes = null;
let deviceId = null;
let configuratorPrivateKey = null;
let configuratorPublicKeyBytes = null;

const fingerprintEl = document.getElementById("fingerprint");
const confirmCheckbox = document.getElementById("confirm-match");
const submitBtn = document.getElementById("submit-btn");
const form = document.getElementById("wifi-form");
const statusSection = document.getElementById("step-status");
const statusText = document.getElementById("status-text");
const ssidInput = document.getElementById("ssid");
const passwordInput = document.getElementById("password");
const pinInput = document.getElementById("pin");
const togglePasswordBtn = document.getElementById("toggle-password");

// canSubmit() itself lives in form_validation.js (loaded before this
// file, see index.html), kept dependency-free there so it can be unit
// tested directly under plain Node (tests/test_form_validation.js).
// This file has document/fetch calls at its own top level, so it can
// never be require()'d by a Node test itself, that split is why the
// function isn't just defined here.
function updateSubmitEnabled() {
  submitBtn.disabled = !canSubmit(
    confirmCheckbox.checked,
    ssidInput.value,
    passwordInput.value,
    pinInput.value
  );
}

confirmCheckbox.addEventListener("change", updateSubmitEnabled);
ssidInput.addEventListener("input", updateSubmitEnabled);
passwordInput.addEventListener("input", updateSubmitEnabled);
pinInput.addEventListener("input", updateSubmitEnabled);

// Lets the technician see the Wi-Fi password they are typing, the same way
// most Wi-Fi join dialogs do, so a typo (the actual cause of more than one
// failed join while testing this) is caught before submitting rather than
// after the device reports it could not connect.
togglePasswordBtn.addEventListener("click", () => {
  const showing = passwordInput.type === "text";
  passwordInput.type = showing ? "password" : "text";
  togglePasswordBtn.textContent = showing ? "Show" : "Hide";
  togglePasswordBtn.setAttribute("aria-label", showing ? "Show password" : "Hide password");
});

async function init() {
  const res = await fetch("/api/pair");
  const data = await res.json();
  fingerprintEl.textContent = data.pubkey_fp;
  devicePublicKeyBytes = b64urlDecode(data.pubkey);
  deviceId = data.device_id;

  configuratorPrivateKey = crypto.getRandomValues(new Uint8Array(32));
  configuratorPublicKeyBytes = nacl.scalarMult.base(configuratorPrivateKey);

  // A failed join tears the AP down and brings it back up for a retry
  // (see provisioning_session.py's _connect_in_background), which drops
  // the phone's Wi-Fi connection for a few seconds. Reconnecting to the
  // same SSID after a full drop commonly reopens the captive portal as
  // a brand new page load rather than resuming the one that was running
  // pollStatus() when the AP went down, especially on iOS. Without this
  // check, that fresh page shows only the blank form again, with no
  // indication the previous attempt failed.
  const statusRes = await fetch("/api/status");
  const status = await statusRes.json();
  if (status.state === "failed" && status.error) {
    statusSection.classList.remove("hidden");
    statusText.textContent = status.error;
    statusText.className = "error";
  }
}

async function pollStatus() {
  // The device always tears down this setup network partway through,
  // win or lose: either it is leaving to join the facility Wi-Fi, or
  // the join failed and it is restarting this same AP so the form can
  // be tried again. Either way the phone drops this connection for a
  // few seconds. A single failed fetch is expected mid-attempt, not a
  // final answer, so keep polling through it instead of giving up on
  // the first one. Only a connection that never comes back is reported
  // as the honest, ambiguous case below.
  let sawFailure = false;
  for (let i = 0; i < 40; i++) {
    await new Promise((r) => setTimeout(r, 1000));

    let data;
    try {
      const res = await fetch("/api/status");
      data = await res.json();
    } catch (err) {
      sawFailure = true;
      continue;
    }

    if (data.state === "connected") {
      statusText.textContent = `Connected. Device IP: ${data.ip}`;
      statusText.className = "ok";
      return;
    }
    if (data.state === "failed") {
      statusText.textContent = data.error || "Connection failed. Check the network name, password, and PIN, then try again.";
      statusText.className = "error";
      // The device's setup AP is back up for another attempt, let the
      // technician resubmit without reloading the page.
      submitBtn.disabled = false;
      return;
    }
  }

  if (sawFailure) {
    statusText.textContent =
      "Lost connection to the device's setup network and it did not come back. That is expected if it joined your facility Wi-Fi; check the device itself, or look for it on your facility network, to confirm.";
    statusText.className = "warn";
  } else {
    statusText.textContent = "Still working, this is taking longer than expected.";
  }
}

form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  submitBtn.disabled = true;

  // Trimmed here so a trailing space (easy to add by accident on a phone
  // keyboard, and invisible once typed) does not silently become part of
  // the SSID or password. The "required" attributes on these fields only
  // block a fully empty value, not one that is just whitespace, so a
  // field holding nothing but spaces would otherwise pass that check and
  // reach the device as an empty string after this trim. The device
  // rejects that too (see provisioning_session.py), this check is just
  // the faster, same-device version of that same rule.
  const ssid = document.getElementById("ssid").value.trim();
  const password = document.getElementById("password").value.trim();
  const pin = document.getElementById("pin").value.trim();

  if (!ssid || !password) {
    statusSection.classList.remove("hidden");
    statusText.textContent = "Network name and password can't be empty.";
    statusText.className = "error";
    submitBtn.disabled = false;
    return;
  }

  const sharedSecret = nacl.scalarMult(configuratorPrivateKey, devicePublicKeyBytes);
  const aesKey = await deriveSessionKey(sharedSecret);
  const envelope = await encryptPayload(
    aesKey,
    { ssid, password },
    new TextEncoder().encode(deviceId)
  );

  statusSection.classList.remove("hidden");
  statusText.textContent = "Sending credentials...";
  statusText.className = "";

  const res = await fetch("/api/provision", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      configurator_pubkey: b64urlEncode(configuratorPublicKeyBytes),
      envelope,
      pin,
    }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    statusText.textContent = err.error || "Could not reach the device.";
    statusText.className = "error";
    submitBtn.disabled = false;
    return;
  }

  statusText.textContent = "Connecting the device to your Wi-Fi...";
  await pollStatus();
});

init().catch((err) => {
  fingerprintEl.textContent = "Could not load device info";
  console.error(err);
});
