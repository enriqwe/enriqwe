# Remote browser-login bridge

## Diagnosis and design

The existing `SharedInboxSource` is a bulk **environment secret source** backed by
DPAPI. It is not a browser password manager. Hermes' native `browser_vault` uses
`agent.vault_store.VaultStore` and its `LocalLoginBackend`; the two stores have no
implicit import path. Headless `save_login` requires a surface prompt and therefore
cannot repair remote ingestion.

This change keeps the existing HTTPS intake, browser-side RSA-OAEP encryption,
receiver key/token and status API unchanged. Explicit login envelopes are routed
**locally** into the supported native `VaultStore.add_item` API in the explicitly
selected Techie profile. No custom login backend, trust-rule exception, global
configuration change, environment-variable injection or Hermes-core patch is used.
The origin is an exact allowlist of one: `https://enriqwe.es`. Different schemes,
ports, hosts, paths and userinfo are rejected, not normalized into authorization.

The native vault remains encrypted with Hermes' configured Fernet/key storage;
this is not DPAPI encryption of the native password. Separate per-ID delivery
receipts are DPAPI encrypted. Native add/readback uses its supported target-handle
APIs internally; those APIs maintain a monolithic encrypted native store. No
operator diagnostic enumerates existing entries or emits their contents. An
existing native login is never overwritten. Credentials are not migrated between
profiles and cannot be inferred safely from old free-form deliveries.

## Remote input (no local user step)

After the bridge has been installed and enabled by the operator, the user submits
an explicit JSON object in the **existing** textarea at
`https://enriqwe.es/secrets/`. For example, with synthetic placeholder values only:

```json
{"version":1,"kind":"login","origin":"https://enriqwe.es","identifier_type":"email","identifier":"fixture@example.invalid","password":"SYNTHETIC-PLACEHOLDER-NOT-A-CREDENTIAL"}
```

This is entered only on the HTTPS secrets page, never in chat, shell arguments,
files, tickets or an LLM prompt. `identifier_type` is `email`, `username` or `phone`.
Password bytes are preserved; padded identifiers are rejected rather than silently
trimmed by the native API. Extra fields, duplicate JSON keys, empty fields and
malformed envelopes fail closed. Existing non-login intake semantics are unchanged.
This MVP uses an explicit JSON envelope, not a new structured form.

Remote success remains `/api/secret-inbox/status/ID` with `status=stored` and
`stored_at`, shown by the current page. That status is ACKed only after native
write, exact-handle value/origin readback and durable per-ID receipt readback.
An ACK transport failure remains unconfirmed and can retry without a duplicate.
An interruption between durable intent and durable receipt is `uncertain` locally;
it never automatically repeats `add_item`, overwrites an entry or sends a success
ACK. Operator-reviewed recovery is required for that uncommon crash window.

## Operator cutover — not executed by this change

1. Independently review the exact final diff and confirm applicable authorization
   for updating/restarting **only** `HermesSharedInboxReceiver`, not the Hermes
   gateway or another profile. Preserve its task definition, enabled/running state
   and installed source hashes as rollback evidence. Do not copy secret values.
2. Install `secret_inbox_receiver.py` and `browser_login_inbox.py` together into the
   existing Techie receiver tool directory using a unique backup of old code.
   Use the existing approved Hermes Python environment (native vault API required),
   public-key pin and transport credential paths; add `--enable-browser-logins` to
   the existing receiver command. No provider-key vault is repointed. Native target
   is `<explicit-techie-home>/vault`; receipts are
   `<explicit-techie-home>/browser-login-inbox/receipts`.
3. Before sustained consumption, stop only this receiver and verify it stopped.
   Using an approved authenticated web session, send **one new synthetic login**;
   poll only that ID with the new receiver, `--once --message-id ID`, and its
   separately dedicated existing `--receipt-dir` argument. Never replay a real or
   rejected user delivery, poll unrelated messages or decrypt their contents for
   diagnostics. Do not bypass the website's admin authentication to bootstrap this.
4. Check the web status and target receipt; exercise `browser_vault fill` on the
   authorized origin without submitting a synthetic password to the real login
   server. Validate real authentication only against the synthetic test app below.
   Remove only the test-created native handle through its supported API if
   authorized, preserving receipts as historical evidence.
5. Only after this production-scoped check and an explicit sustained-consumer
   decision, restart the existing receiver task. Re-read its state and source
   hashes, verify a new remotely submitted synthetic status, then publish readiness.
   The user never needs to touch the miniPC or manually add a Hermes login.

No Fly image, resource, secret, gate, scheduled task or installed live receiver
was changed during development. A Fly deploy is not needed for this MVP: the
existing intake already transports the encrypted text envelope unchanged.
Rollback is restoring the backed-up two-module receiver code/task action, not
removing any accepted queue row or real saved login. Do not delete the new module
while an enabled receiver imports it.

## Target-only local status

```text
python browser_login_inbox.py --profile-home ABSOLUTE_TECHIE_HOME --message-id ID
```

Returns only ID/status/opaque native handle/exact origin. It loads neither the
native vault nor transport credentials and opens only the selected DPAPI receipt.
This is historical persistence evidence, **not** proof of backend ACK or current
login validity. Check the authenticated web status independently. The ID is
validated as exactly 32 lowercase hex characters before filesystem access.

The agent can use the native opaque handle with `browser_vault action=fill` after
opening the login page; exact-origin and in-page navigation checks remain Hermes'
existing ones. The public tool fills the password only; username/email is native
metadata and normally typed by the agent. The existing native Python fill function
also supports `with_identifier=True` for a completely model-blind full-form fill;
the synthetic browser test exercises both, without claiming that flag exists in
the model-facing tool schema. This change does not add a remote login tool that
returns passwords or codes.

## Verified synthetic checks

- `run_isolated_tests.py` denies live DPAPI/SQLite, network and non-scratch writes;
  includes RSA decrypt, real Windows DPAPI receipts, native encrypted write/readback,
  exact-ID status, wrong-origin envelopes, no environment injection, idempotency,
  uncertain-write retry refusal and constant error logs.
- `remote_login_live_e2e.py` runs actual Edge Chromium and the real Hermes
  `browser_vault` handler + supervisor CDP WebSocket. Playwright intercepts **all**
  page requests into an isolated Flask app; no production request is continued.
  The browser sees `https://enriqwe.es`, uses the unchanged intake JS to encrypt,
  waits for `stored`, fills the native-vault password, submits to a synthetic login
  verifier, reaches its authenticated success page and refuses a different origin.
  It also checks redaction and absence of password values in receipts/results/logs.
- The E2E runner requires a Windows Edge installation, Playwright, the existing
  Hermes runtime dependencies and Flask. Run with Hermes source on `PYTHONPATH`,
  a dedicated Hermes scratch `TMPDIR`, and `python remote_login_live_e2e.py`.
  It selects a fresh temporary `HERMES_HOME` **before** imports, then deletes only
  its own temporary test state. The browser test is local integration evidence,
  not a production-site login or a newly deployed/staging service.

## Current release boundary

Read-only production checks during this work found Fly `enriqwe-hub` v38 and a
running `HermesSharedInboxReceiver` without `--enable-browser-logins`. An anonymous
HTTPS request to `/secrets/` redirects to the HTTPS login page, not an available
authenticated agent session. No real credentials were read, tested or resubmitted.
Production installation, independent release review and an authenticated exact-ID
synthetic production check remain explicit release gates; do not describe the
existing public deployment as repaired until they are completed. A real-profile
browser probe also reported that the user's running Chrome locks its profile;
the tool fell back to an unsigned fresh session showing `/login`. That is **not**
proof that the user's actual Chrome has no authenticated session. Do not close
Chrome, enable automatic profile closure or change browser security configuration
without the specific approval required for losing unsaved browser tabs. The
remaining browser-access permission can be granted remotely; no miniPC interaction
or credential disclosure in chat is necessary.
