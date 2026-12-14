/*
 * test_form_validation.js
 *
 * Plain Node, no test framework, no package.json: this project has had
 * no JavaScript test tooling at all until now, and canSubmit() is one
 * small pure function, not a reason to introduce one. Run directly:
 *
 *     node tests/test_form_validation.js
 *
 * or via `pytest`, see tests/test_form_validation_js.py, which shells
 * out to this file so it stays under the one `pytest -q` command this
 * project already uses for everything else, and skips cleanly (not a
 * failure) if Node is not installed wherever that runs.
 *
 * assert.strictEqual throws (and Node exits non-zero) on the first
 * failure, which is all the "framework" this needs.
 */

const assert = require("assert");
const { canSubmit } = require("../configurator_web/static/form_validation.js");

// Both fields filled and the checkbox confirmed: the only case that
// should actually enable the button.
assert.strictEqual(canSubmit(true, "HospitalWing-Main", "hunter2hunter2"), true);

// Checkbox not confirmed, even with every field filled.
assert.strictEqual(canSubmit(false, "HospitalWing-Main", "hunter2hunter2"), false);

// Each field empty in turn, checkbox confirmed. This is exactly the
// regression this change exists for: the old logic enabled the button
// as soon as the checkbox was ticked, regardless of these.
assert.strictEqual(canSubmit(true, "", "hunter2hunter2"), false);
assert.strictEqual(canSubmit(true, "HospitalWing-Main", ""), false);

// Whitespace-only counts as empty, matching the trim-before-use rule
// already enforced server-side in provisioning_session.py.
assert.strictEqual(canSubmit(true, "   ", "hunter2hunter2"), false);
assert.strictEqual(canSubmit(true, "HospitalWing-Main", "   "), false);

// Real content padded with incidental whitespace must still be
// accepted here; trimming it is the server/submit handler's job, not
// this enabled/disabled check's job to reject outright.
assert.strictEqual(canSubmit(true, "  HospitalWing-Main  ", " hunter2hunter2 "), true);

// No PIN parameter at all: this app ships on feature/button-instead-of-pin,
// which dropped the PIN step. A caller passing a 4th argument should have
// no effect, confirming the function does not silently depend on it.
assert.strictEqual(canSubmit(true, "HospitalWing-Main", "hunter2hunter2", "ignored"), true);

console.log("test_form_validation.js: all assertions passed");
