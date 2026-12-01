# Secret inbox: maintained production overlay and Windows receiver

For the explicit remote website-login path into native `browser_vault`, see
[Remote browser-login bridge](REMOTE_BROWSER_LOGIN.md). Environment secret
sources and browser logins remain separate; this bridge is opt-in.

This subtree is deliberately independent of the historical dashboard at repository
root. It does not replace that application's architecture. The production dashboard
is inherited byte-for-byte from a verified immutable image; only its already-wired
`secret_inbox_web.py` module and the secret-inbox form assets are replaced.

## Production provenance

- Repository: `https://github.com/enriqwe/enriqwe`; overlay ref: the commit containing
  this subtree (release operators record the full commit in their release evidence).
- Existing Fly app: `enriqwe-hub`; public surface: `https://enriqwe.es/secrets/`.
- Base and rollback image:
  `registry.fly.io/enriqwe-hub@sha256:c0271e426b9284dc774eef406a96ee7f8ba15db66b22aa1f74c0d0fc29992813`.
  This is the actual production machine's image digest, independently pulled and
  inspected offline. Do not confuse a mutable local tag with this manifest digest.
- Inherited command: `/usr/local/bin/enriqwe-start`; empty entrypoint; workdir:
  `/home/flow/.openclaw/workspace/enriqwe`.
- Production module before overlay SHA256:
  `c53458df94e556374edb7fbd18543cf4d15b9e24861f3ba6c5d67469ecaab033`.
  It matches the preserved candidate module exactly.
- Inherited dashboard SHA256:
  `de246c48a628c274a48f2e0024f2fbaf38b1e00a956e35b2f13416a75b9a738a`.
  The Docker build guards both hashes before the four exact allowlisted COPYs.
- Overlay files, relative to this subtree, and their destinations under inherited
  workdir `/home/flow/.openclaw/workspace/enriqwe/`:
  `secret_inbox_web.py` -> `secret_inbox_web.py`,
  `templates/secret_inbox.html` -> `templates/secret_inbox.html`,
  `inbox_static/intake.css` -> `inbox_static/intake.css`, and
  `inbox_static/intake.js` -> `inbox_static/intake.js`.
  `Dockerfile.dockerignore` denies everything else except the Docker recipe files
  and these exact sources. Parent-directory traversal exceptions are followed by
  explicit subtree denials before allowing individual files, so sibling/nested
  assets stay excluded. Receiver modules, credentials and keys are not in the context.
- The original base-image Git ref is **not attested**. The pinned production image
  is the dependency/source artifact, not proof that repository main built the base.
  The older proposed overlay based on digest `8332e23b...` is not current production
  and is not used. No dashboard source, private key or token is republished here.

## Root cause and minimal repair

202 is enqueue-only. The installed receiver had no ID selector, so a safe synthetic
attempt could not poll without touching up to ten unrelated entries. The old local
receipt function also decrypts/validates the whole shared vault. The Windows task
was present but not running during inspection; `Ready` is not a running consumer.
A queued message is not evidence that the worker has executed or stored anything.

`HTTPSInbox.pull(message_id=...)`, `Worker.poll(message_id=...)` and the CLI now
constrain the entire response to at most one exact validated ID. Any different ID,
mixed response or duplicate is rejected before decrypt/store/terminal/ACK. Empty
target responses are not reported as successful delivery. The unscoped API remains
compatible and is **never used by the production verification procedure**.

No request runs global expiry mutations or pruning, including legacy unscoped
pulls. All retained rows count toward the hard capacity of 200, regardless of
status, age or remaining ciphertext. The count and insert share `BEGIN IMMEDIATE`;
at or above capacity enqueue returns 429 without modifying any existing ID.
No rows are automatically removed to regain capacity: separately authorized
retention work is required before further intake. Existing queues above the limit
are preserved and reject new enqueues. Do not run unscoped consumers during
verification. Expired status is computed from timezone-aware instants without
mutating ciphertext. A deterministic offset fixture reproduced `queued` after
expiry under lexical comparison; this does not establish that the previously
observed production response had that cause (its response may have been stale).
Expiry is an admission deadline, not a deadline for completing a durable delivery.
Pull excludes expired entries and the receiver checks expiry again under the local
store lock before starting the write. Once write, validated readback and requested
per-ID evidence complete, the receiver ACKs even if the deadline crossed during
storage or before ACK. The authenticated ACK is the trusted receiver's attestation
of completed storage; the server does not independently inspect a local receipt.
It accepts a late ACK for a still-queued ID with a valid original lifetime, not
unknown IDs, corrupt lifetimes or terminal rejection/conflict states. Before ACK,
status may report `expired`; a later successful ACK changes it to `stored`.
An ACK transport failure remains `stored_ack_pending`, never a claimed backend
success. A restart after expiry does not re-pull the expired payload; any later
ACK recovery requires retained local evidence and a separately reviewed procedure.

Optional per-ID DPAPI evidence is created only after actual durable vault readback,
read back itself, and completed before ACK. It contains hashes, not secret values.
`verify_target_receipt(directory, id, synthetic_marker)` opens only that ID's evidence
file, verifies the opaque target entry's marker digest and returns booleans/metadata.
It is historical write/readback evidence, not proof of current whole-vault integrity
or backend ACK. Backend `stored` must be checked independently. Never call the old
`Vault.receipt()` against production merely to perform this scoped check.

## Tests

Packaging regression (`python -B -m unittest discover -s tests -p test_release_recipe.py -v`)
was run RED against the module-only overlay: missing form/assets COPYs and missing
dockerignore exceptions. It checks the exact source/destination allowlist, unchanged
base digest/hash guards and inherited runtime, plus nonempty source files and the
template's CSS/JS references. These are source-recipe checks, not a Docker build.

Run on native Windows with dependencies from `receiver-requirements.txt` and
`Flask==3.1.3`, plus existing Node and the real Hermes secret-source API on
`PYTHONPATH` (CI checks out `NousResearch/hermes-agent` at
`37106c475cabbcab4069af01d7116c2754f822e5` read-only, without installing/running
Hermes or creating a profile). No fabricated Hermes API is substituted. Set `TMPDIR` to a dedicated scratch directory:

```text
python run_isolated_tests.py
python -m compileall -q secret_inbox_receiver.py secret_inbox_web.py hermes_shared_inbox tests
node --check inbox_static/intake.js
git diff --check
```

The runner denies live DPAPI/SQLite paths, Python network connections, filesystem
writes outside scratch, and subprocesses except the two exact local Node browser
model harnesses. The fixtures use generated RSA keys, temporary SQLite queues and
real native DPAPI temporary vaults. No production inbox/vault is used in testing.
Two optional private-source interoperability tests skip when that separately
installed plugin is absent; the core shared-source tests remain self-contained.
Legacy dashboard patcher, provisioning GUI and external Hermes loader tests are
not included because those components are not part of this overlay.

Observed RED before implementation: unsafe unrelated-row housekeeping; missing
worker/HTTPS selector APIs; lexical expired status; missing per-ID receipt API;
empty targeted poll; missing CLI selection; enqueue touching pre-existing expired
ciphertext; receipt directory accepting unrelated files. Each slice was run GREEN
before moving to the next implementation. Existing security/idempotence/expiry,
DPAPI integrity and UI receipt tests are retained.

## Release and rollback (existing production only)

**Release boundary:** merging the browser-login source did not activate the feature.
It remains inactive until this overlay correction is published, a separately
approved web image containing the module, template and CSS/JS is deployed, and the
receiver undergoes the controlled cutover in [REMOTE_BROWSER_LOGIN.md](REMOTE_BROWSER_LOGIN.md).
This packaging follow-up runs no image build/deploy and changes no installed
receiver, scheduled task, app/environment, key or token. The steps below are an
operator-only release procedure, not authorization to execute them in this PR.

1. Record machine image/config metadata without inspecting environment secret
   values. Verify the pinned base and module/dashboard hashes. Preserve dirty
   worktrees; use an isolated branch and an allowlisted snapshot before editing.
2. Close `SECRET_INBOX_ENABLED` to `0` (an activation flag, not key/token rotation),
   verify generic 503. Disable the general receiver scheduled task (preserve its
   original configuration/enabled state) and verify zero receiver processes.
   Independently verify legacy dashboard writers/consumers and in-flight requests
   are quiescent before taking the snapshot; a 503 from the new gate alone does
   not prove this. Preserve both old queues. If quiescence cannot be verified,
   stop with intake closed, without touching payloads.
3. Snapshot the existing Fly volume; verify that the same snapshot ID is `created`.
   Reconcile IDs and ciphertext hashes through metadata-only inspection while
   writers are frozen; do not open payloads. Save existing image/config for rollback.
4. From this directory use **existing local Docker only**:

   ```sh
   docker buildx build --file Dockerfile --tag enriqwe-hub:secret-inbox-exact-id --load .
   fly auth docker
   docker tag enriqwe-hub:secret-inbox-exact-id registry.fly.io/enriqwe-hub:secret-inbox-exact-id-COMMIT
   docker push registry.fly.io/enriqwe-hub:secret-inbox-exact-id-COMMIT
   docker logout registry.fly.io
   fly deploy --image registry.fly.io/enriqwe-hub:secret-inbox-exact-id-COMMIT --config "$EXISTING_PRODUCTION_CONFIG" --app enriqwe-hub --ha=false --update-only --no-public-ips --yes
   ```

   Reuse the existing production config unchanged. No builder/app/volume/resources,
   runtime command, key or token changes. Compare mounted-volume metadata and
   non-secret runtime settings before and after. CI verifies code; it never deploys.
5. Only after a fresh independent review of the exact release diff and verified
   readiness, keep the general receiver scheduled task **disabled**, verify zero
   receiver processes again, then briefly set `SECRET_INBOX_ENABLED` to literal `1`.
   Verify the authenticated `/secrets/` page is available (not 503) before enqueue.
   The gate is global: opening it permits intake, but does not start a consumer.
   Use an authenticated browser to enqueue a **new synthetic marker only**, then obtain its
   exact ID. Never reuse/manipulate an expired synthetic message. Run the receiver
   with existing explicitly provisioned profile/vault/credential paths and public
   key pin, plus `--message-id ID --once --receipt-dir DEDICATED_ABSOLUTE_DIRECTORY`.
   Credential values are loaded only internally by the receiver, never shown to the
   operator/agent. No CLI without selector is permitted for this test.
6. Require `stored_acknowledged`, target-only local marker proof, independent exact
   backend status `stored` with `stored_at`, and visible UI success. Reconcile all
   pre-existing IDs/ciphertext fingerprints unchanged. Health checks and 202 alone
   do not establish success. Close the brief test window by setting
   `SECRET_INBOX_ENABLED` to `0` and verify generic 503 again. Record the final gate
   and task states explicitly; leave the general task disabled. Any sustained
   intake activation or general-consumer restart is a separate reviewed step,
   never a side effect of a successful scoped test.
7. On failed readiness/session/E2E, close activation again and retain all data and
   evidence. Never claim repaired. Roll back using the pinned base digest with the
   same existing config; explicitly retain `SECRET_INBOX_ENABLED=0` and the general
   task disabled, verify 503 and zero receiver processes after rollback. Do not roll back the data volume
   or erase newer accepted ciphertext. Re-read health/image after rollback.

Per-ID receipt directories must be dedicated and separate from the shared vault;
the code refuses mixed-use/nested directories before applying storage ACLs. The
shared monolithic DPAPI vault is still opened internally for an authorized target
write; the *subsequent evidence verification* does not decrypt other entries.
