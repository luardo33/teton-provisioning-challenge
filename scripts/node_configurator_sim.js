// Simulates exactly what configurator_web/static/app.js does in a real
// browser, but run under Node so it can be exercised in this sandbox
// without a phone. Loads the same vendored nacl-fast.min.js file (no
// separate crypto implementation) to prove the real app.js logic is
// interoperable with the Python device side.
//
// Usage: node node_configurator_sim.js <base_url> <ssid> <password> [pin]
//
// pin is the one-time setup PIN a real technician reads off the
// device's own screen (see device/provisioning_session.py). Since this
// script exists purely to stand in for a phone in automated/CI runs
// (unlike configurator_cli.py, which a real technician could also run),
// it falls back to the simulate-mode-only GET /api/debug/pin endpoint
// when no pin is given on the command line, for convenience when run
// by hand outside scripts/demo.sh. demo.sh itself always passes one
// explicitly.

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const BASE_URL = process.argv[2] || "https://127.0.0.1:8443";
const SSID = process.argv[3] || "HospitalWing-Main";
const PASSWORD = process.argv[4] || "S3cur3-Hospital-Pass!";
const PIN_ARG = process.argv[5];

// Load the vendored tweetnacl build into a sandbox exposing `window`/`self`
// so the UMD wrapper attaches `nacl` to it, then pull `nacl` back out.
const naclSrc = fs.readFileSync(
  path.join(__dirname, "..", "configurator_web", "static", "vendor", "nacl-fast.min.js"),
  "utf8"
);
// Run in the current realm (not vm.createContext, which creates a separate
// realm with its own Uint8Array/ArrayBuffer classes — nacl's `instanceof
// Uint8Array` checks would then fail against values created outside it).
globalThis.self = globalThis;
globalThis.window = globalThis;
vm.runInThisContext(naclSrc);
const nacl = globalThis.nacl;

const HKDF_INFO = new TextEncoder().encode("teton-provisioning-v1");

function b64urlEncode(bytes) {
  return Buffer.from(bytes).toString("base64").replace(/\+/g, "-").replace(/\//g, "_");
}
function b64urlDecode(str) {
  let s = str.replace(/-/g, "+").replace(/_/g, "/");
  while (s.length % 4) s += "=";
  return new Uint8Array(Buffer.from(s, "base64"));
}

async function deriveSessionKey(sharedSecretBytes) {
  const ikm = await crypto.subtle.importKey("raw", sharedSecretBytes, "HKDF", false, ["deriveBits"]);
  const zeroSalt = new Uint8Array(32);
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
  const ciphertextBuf = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv: nonce, additionalData: associatedData, tagLength: 128 },
    aesKey,
    plaintext
  );
  return { nonce: b64urlEncode(nonce), ciphertext: b64urlEncode(new Uint8Array(ciphertextBuf)) };
}

async function getPin(agent) {
  if (PIN_ARG) return PIN_ARG;
  console.log(
    "[configurator] no PIN given on the command line, fetching it from the simulate-only " +
    "GET /api/debug/pin endpoint (a real technician would read this off the device screen instead)"
  );
  const res = await fetch(`${BASE_URL}/api/debug/pin`, { agent });
  if (!res.ok) {
    throw new Error(
      "Could not fetch a PIN from /api/debug/pin (not running in simulate mode?). Pass one explicitly as the 5th argument."
    );
  }
  const data = await res.json();
  return data.pin;
}

async function main() {
  const agent = new (require("https").Agent)({ rejectUnauthorized: false }); // self-signed cert, as in a real browser's "proceed anyway"

  console.log(`[configurator] GET ${BASE_URL}/api/pair`);
  const pairRes = await fetch(`${BASE_URL}/api/pair`, { agent });
  const pairData = await pairRes.json();
  console.log("[configurator] device says its fingerprint is:", pairData.pubkey_fp);
  console.log("[configurator] (technician visually confirms this matches the device screen)");

  const pin = await getPin(agent);

  const devicePublicKeyBytes = b64urlDecode(pairData.pubkey);

  const configuratorPrivateKey = crypto.getRandomValues(new Uint8Array(32));
  const configuratorPublicKeyBytes = nacl.scalarMult.base(configuratorPrivateKey);

  const sharedSecret = nacl.scalarMult(configuratorPrivateKey, devicePublicKeyBytes);
  const aesKey = await deriveSessionKey(sharedSecret);
  const envelope = await encryptPayload(
    aesKey,
    { ssid: SSID, password: PASSWORD },
    new TextEncoder().encode(pairData.device_id)
  );

  console.log("[configurator] encrypted envelope (this is what crosses the air):", envelope);

  console.log(`[configurator] POST ${BASE_URL}/api/provision`);
  const provisionRes = await fetch(`${BASE_URL}/api/provision`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      configurator_pubkey: b64urlEncode(configuratorPublicKeyBytes),
      envelope,
      pin,
    }),
    agent,
  });
  const provisionData = await provisionRes.json();
  console.log("[configurator] provision response:", provisionData);

  for (let i = 0; i < 10; i++) {
    const statusRes = await fetch(`${BASE_URL}/api/status`, { agent });
    const statusData = await statusRes.json();
    console.log("[configurator] status poll:", statusData);
    if (statusData.state === "connected" || statusData.state === "failed") break;
    await new Promise((r) => setTimeout(r, 500));
  }
}

main().catch((err) => {
  console.error("[configurator] ERROR:", err);
  process.exit(1);
});
