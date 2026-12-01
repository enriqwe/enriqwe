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

After the bridge and this form have been installed and enabled by the operator,
open `https://enriqwe.es/secrets/`, leave **Login del navegador** selected, and fill
URL, username and password. The URL must be literally `https://enriqwe.es` (no path,
userinfo or port). The browser constructs and validates the version-1 login JSON
envelope automatically, then encrypts it before any request. No JSON authoring is
required. The password is preserved byte-for-byte; padded usernames are rejected.
Only a stored receipt shows **native browser login (browser_vault)** success.
Rejection, conflict, failed enqueue and unconfirmed receipts never show success
or retry the login as an environment `INBOX_<ID>` entry.

**Secretos / variables (modo anterior)** retains the previous textarea semantics,
including explicit JSON envelopes for compatibility and opaque INBOX storage for
unlabelled free text. Its success message names the secrets/variables destination;
it does not claim that free text became a browser login. Never enter credentials
in chat, shell arguments, files, tickets or an LLM prompt.

Key storage is bound to the selected Techie home's exact `config.yaml`, using the
real `vault.key_storage` key. The receiver-local `ProfileLoginVault` subclass keeps
native encryption, locking and item APIs but does not consult inherited process
`HERMES_HOME` or mutate global configuration. An explicit `file` or `keychain`
policy is required; missing, malformed, duplicate or interpolated policy fails
closed. Keychain mode never falls back to a file; foreign key references,
conflicting file keys and missing referenced keys are refused. No real profile
configuration or keychain was opened during these synthetic tests.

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
2. Install `secret_inbox_receiver.py`, `browser_login_inbox.py` and
   `profile_login_vault.py` together into the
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
was changed during development. The structured form requires a separately approved
web release; none was performed. The encrypted transport itself is unchanged.
Rollback is restoring the backed-up receiver modules/task action and web assets, not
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
existing ones. On the CI-pinned Hermes revision the public tool fills both username
and password (`identifier_filled=true`); the native Python full-form fill is also
verified. Neither result exposes the password. This change does not add a remote login tool that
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

The merged browser-login source is not an active production feature. The versioned
overlay must also publish `templates/secret_inbox.html` and `inbox_static/intake.css`
and `intake.js` beside `secret_inbox_web.py`; the former module-only recipe did not
include them. The packaging follow-up corrects the exact COPY/context allowlists
without changing the pinned base or runtime. Activation still requires publishing
that correction, a separately approved web deployment, and the controlled receiver
cutover above. No image build, deployment or production change is part of that PR.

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
