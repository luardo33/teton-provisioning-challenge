/*
 * form_validation.js
 *
 * Pure, dependency-free logic for deciding when the configurator's
 * "Connect device" button should be enabled. Kept in its own file,
 * with no document/fetch/crypto calls at all, specifically so it can
 * be require()'d directly under plain Node by
 * tests/test_form_validation.js, with no build step, bundler, or test
 * framework added to this project just for one small function.
 *
 * Loaded as an ordinary global via a plain <script> tag, before
 * app.js (see index.html), the same way every other script here is
 * loaded, not as an ES module.
 *
 * Previously the Connect button was gated on the confirmation checkbox
 * alone: it looked clickable with the SSID or password field still
 * empty, relying entirely on the browser's own "required" validation
 * popup to catch that at actual submit time. That popup is not
 * something every captive-portal webview a phone opens automatically
 * renders consistently, so the button's own enabled state needed to
 * reflect this directly instead.
 *
 * No PIN field here: this app ships on feature/button-instead-of-pin,
 * which dropped the PIN step entirely (see device/app.py and
 * device/provisioning_session.py).
 */

function canSubmit(confirmed, ssid, password) {
  return Boolean(confirmed && ssid.trim() && password.trim());
}

// No-op in the browser: module is undefined there, since this file is
// loaded as a plain global script, not a CommonJS module.
if (typeof module !== "undefined" && module.exports) {
  module.exports = { canSubmit };
}
