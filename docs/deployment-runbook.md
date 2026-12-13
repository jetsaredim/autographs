# Deployment Runbook

This runbook gets the project from a clean checkout to an OCI VM running systemd-managed Podman quadlets: public Caddy serving the generated static release, the Rust private controller for admin and publishing, and shared static release storage on a dedicated Podman network, with Terraform-managed hooks for Oracle Autonomous Database Free and private OCI Object Storage media.

## Preconditions

- OCI tenancy exists.
- An OCI user or deploy identity has API signing keys for the current deploy path.
- The tenancy bootstrap root has created or imported the project compartment, state bucket, deploy user, groups, and policies.
- The runtime VM image OCID, availability domain, and SSH public key are known.
- The target VM accepts SSH for the deploy user. Podman, firewalld, swap, service masking, secrets, and quadlets are managed by the merge-triggered Ansible deploy.
- GitHub repo-level GitHub Secrets and GitHub Variables from [configuration-contract.md](configuration-contract.md) are populated.
- Oracle Autonomous Database and Object Storage creation toggles are set intentionally before enabling data services.
- Optional GitHub Environments may be configured for approval gates, but they are not required for the baseline path.

## Local Validation

Run the same broad checks used by GitHub Actions:

```bash
cargo fmt --manifest-path controller/Cargo.toml --check
cargo test --manifest-path controller/Cargo.toml
cargo clippy --manifest-path controller/Cargo.toml --all-targets -- -D warnings
cargo check --manifest-path controller/Cargo.toml --features production-persistence
terraform -chdir=infra/terraform fmt -check -recursive -list=true -diff
```

To validate the committed runtime deployment shape:

```bash
ANSIBLE_LOCAL_TEMP=/tmp/ansible-local ANSIBLE_REMOTE_TEMP=/tmp/ansible-remote ANSIBLE_CONFIG=deploy/ansible/ansible.cfg ansible-playbook --syntax-check deploy/ansible/playbooks/deploy.yml deploy/ansible/playbooks/system-cleanup.yml
ANSIBLE_LOCAL_TEMP=/tmp/ansible-local ANSIBLE_REMOTE_TEMP=/tmp/ansible-remote ANSIBLE_CONFIG=deploy/ansible/ansible.cfg ansible-lint deploy/ansible/
```

Those commands run the same Rust, Terraform, and Ansible checks used by CI for the controller/static runtime.

## OCI Bootstrap

1. Follow [oci-bootstrap.md](oci-bootstrap.md) to prepare the tenancy, compartment path, and Terraform state bucket.
2. This tenancy is codified as `us-ashburn-1` for both the OCI home region and runtime region.
3. Run the tenancy bootstrap root locally with an administrative/operator identity.
4. The deploy workflow codifies the Terraform state bucket as `autographs-tf-state` and the runtime state object key as `envs/prod/terraform.tfstate`.
5. If resources were created manually, import them using [imports.md](../infra/terraform/bootstrap/imports.md).
6. Run runtime Terraform locally once if needed to prove the baseline and obtain outputs.
7. Follow [dns-runbook.md](dns-runbook.md) when enabling the public app hostname through Porkbun.

The runtime Terraform root discovers the project compartment created by the
tenancy root using its `${project_name}-${environment}-cmp` name and the tenancy OCID.
The redundant `OCI_COMPARTMENT_OCID` GitHub variable was removed after PR #354
merged and the production plan showed no changes.

Important operator inputs:

- `OCI_AVAILABILITY_DOMAIN`
- `OCI_RUNTIME_IMAGE_OCID`
- `OCI_RUNTIME_SSH_PUBLIC_KEYS`
- `OCI_OBJECT_STORAGE_NAMESPACE`

## GitHub Configuration

Populate repo-level GitHub Secrets:

- `OCI_CLI_USER_OCID`
- `OCI_TENANCY_OCID`
- `OCI_FINGERPRINT`
- `OCI_PRIVATE_KEY_PEM`
- `DEPLOY_SSH_PRIVATE_KEY`
- `ORACLE_DB_WALLET_ZIP_BASE64` when using an mTLS wallet
- `ORACLE_DB_WALLET_PASSWORD` matching the wallet zip and OCI Vault CURRENT value
- `AUTOGRAPHS_ADMIN_PASSWORD_HASH` matching the OCI Vault CURRENT value
- `AUTOGRAPHS_OPERATOR_API_TOKEN`

The controller reads the admin hash and wallet password from OCI Vault. Their
GitHub Secret copies seed only exact first-bootstrap placeholders and let
routine deployment detect drift; Ansible does not pass the hash directly.

Populate repo-level GitHub Variables:

- `OCI_AVAILABILITY_DOMAIN`
- `OCI_RUNTIME_IMAGE_OCID`
- `OCI_RUNTIME_SSH_PUBLIC_KEYS`
- `OCI_OBJECT_STORAGE_NAMESPACE`
- `ORACLE_DB_USER`
- `ORACLE_DB_CONNECT_STRING`
- `ORACLE_DB_WALLET_DIR` when using an mTLS wallet instead of walletless TLS
- `DEPLOY_SSH_READY_TIMEOUT_SECONDS`
- `DEPLOY_SSH_READY_INTERVAL_SECONDS`
- `GHCR_CONTROLLER_IMAGE_REPOSITORY`
- `GHCR_CLEANUP_RETAIN_DEPLOYED`
- `GHCR_CLEANUP_MIN_AGE_DAYS`
- `GHCR_CLEANUP_PROTECTED_TAGS`
- `AUTOGRAPHS_LOCAL_IMAGE_RETAIN_COUNT`
- `AUTOGRAPHS_DOMAIN`
- `AUTOGRAPHS_CONTROLLER_DB_PROVIDER`
- `AUTOGRAPHS_CONTROLLER_MEDIA_STORAGE_PROVIDER`

`GHCR_CONTROLLER_IMAGE_REPOSITORY` should be the exact `ghcr.io` image path used for the controller image, such as `ghcr.io/jetsaredim/autographs/controller`. The deployed runtime no longer publishes, pulls, or starts the old Next.js runner or tools images. Ansible defaults the SSH user to `opc`; set the optional `DEPLOY_SSH_USER` GitHub variable only if the VM uses another account.

Terraform defaults the runtime shape to `VM.Standard.E2.1.Micro` and the flex-shape OCPU and memory inputs to `1` each. Fixed shapes omit the Terraform `shape_config` block. `DEPLOY_SSH_READY_TIMEOUT_SECONDS`, `DEPLOY_SSH_READY_INTERVAL_SECONDS`, `GHCR_CONTROLLER_IMAGE_REPOSITORY`, image cleanup settings, and `AUTOGRAPHS_DOMAIN` have workflow defaults or fallbacks. The availability domain, runtime image OCID, SSH public keys, and Object Storage namespace are tenancy-specific and should be set explicitly.

Ansible uses `/opt/autographs` as the shared host deployment root for freeze,
deploy, unfreeze, rollback, and local image cleanup. Leave the `DEPLOY_PATH`
GitHub variable unset for that default. Set it only when a different host root
is required; the workflow passes it as an Ansible environment override across
those operations. Changing the root on an existing VM requires a coordinated
migration of its env, wallet, Caddy, private freeze records, and recovery files
before the next release. Terraform does not consume this path. The controller
container still uses `/opt/autographs/wallet` internally.

For initial bootstrap, supply the tenancy-specific Object Storage namespace and both manual GitHub Secrets. Dispatch `deploy.yml` from `main` with `operation=bootstrap_secrets` and approve the `secret-audit` environment review. Its saved, targeted Terraform plan may only create the Vault, key, and three secrets; it refuses an existing ADB state or resource updates. OCI generates the database password as version 1, which must never be overwritten out of band. The bootstrap step updates only the exact version-1 wallet-password and admin-hash placeholders from GitHub, then verifies their CURRENT bundles. It refuses any other mismatch. Afterward, a normal release deploy verifies GitHub and Vault still match, creates ADB from the generated password secret, and runs a guarded second Terraform plan to attach the ADB rotation target. The deploy step passes runtime coordinates through VM-local quadlet environment files.

The production database requires mTLS. Set `ORACLE_DB_CONNECT_STRING` to a wallet alias such as `autographsdb_medium`, set `ORACLE_DB_WALLET_DIR=/opt/autographs/wallet`, and store the base64-encoded wallet zip in the `ORACLE_DB_WALLET_ZIP_BASE64` GitHub Secret. Store the wallet download password in the OCI Vault wallet-password secret; the pure-Rust `oracledb` driver uses it to decrypt `ewallet.pem` even though the wallet has already been unpacked. The deploy workflow passes the Vault secret ID, installs the wallet on a fresh VM, and mounts it read-only into the Rust controller container. An existing runtime keeps its installed wallet on ordinary deploys. Use approved wallet rotation to replace it. Local Ansible runs may still use a direct `ORACLE_DB_WALLET_PASSWORD` as a transition fallback.

If the first controller startup fails, correct the wallet ZIP for the same
Autonomous Database and Vault password, then dispatch the guarded `retry` for
the same draft release. The VM's protected pending record and original
bootstrap freeze must match the release and database in Terraform state.
The retry verifies Oracle readiness before recording the first wallet as
established.

The regional runtime root owns the Vault, software key, and runtime secrets.
OCI owns generation and coordinated ADB rotation for the database password;
operators own the wallet password and admin hash values. The tenancy root retains IAM
ownership and scopes runtime dynamic-group bundle reads to the three stable
secret names, avoiding secret-OCID coupling between Terraform states. The
runtime root exports its managed secret OCIDs as the matching controller
environment coordinates:

- `ORACLE_DB_PASSWORD_VAULT_SECRET_ID`
- `ORACLE_DB_WALLET_PASSWORD_VAULT_SECRET_ID`
- `AUTOGRAPHS_ADMIN_PASSWORD_HASH_VAULT_SECRET_ID`

The same Oracle database password secret OCID is passed to the Terraform
Autonomous Database resource as its control-plane `secret_id` through an exact
in-root name lookup; the workflows do not receive the plaintext database ADMIN password. That provider path is
separate from the controller's runtime instance-principal retrieval. A green
pull-request plan verifies the resource linkage and planned in-place resource
change, but only a later controlled apply and fresh database connection prove
that OCI can consume the Vault value for the ADB update.

The manually operated tenancy root grants the GitHub deploy group
compartment-scoped `manage vaults`, `manage keys`, and `manage secret-family`.
It does not grant tenancy-wide security-resource management. The regional
Vault, key, and secrets are owned by runtime state; do not import them into the
tenancy root or merge a plan that proposes replacing or destroying them. See
[terraform-state.md](terraform-state.md) for the permanent ownership boundary.

The controller resolves these OCIDs with runtime instance-principal
authentication during startup. It retains the Oracle database password secret
OCID as a refresh coordinate: an exact `ORA-01017` on a later connection causes
one serialized read of the Vault secret's `CURRENT` version for that failed
credential generation and one connection retry. Other connection failures,
session initialization, queries, and application operations are not retried.
Each successful startup resolution logs the safe logical secret kind, numeric
OCI Vault bundle version, and requested `CURRENT` stage. A successful database
credential refresh also logs the failed and replacement controller generations
with the replacement Vault version. The controller does not log secret values,
secret OCIDs, user-defined version names, or customer metadata; these messages
are emitted only when a secret is loaded or refreshed, not for every use or
database connection. Controller generations reset on restart, while Vault
bundle versions remain durable and can be correlated with OCI rotation history.
Wallet-password and admin-hash changes still require a restart. OCI automatic
generation and scheduled `P90D` rotation apply only to the database password,
with the managed ADB as its target. The deploy workflow reads the OCIDs directly from the runtime
Terraform outputs; do not duplicate them in GitHub Variables. Do not put the
secret contents themselves in Terraform inputs or repository variables. When
one of these Vault ID coordinates is set, deploy
renders the matching direct secret env value blank and the controller treats
Vault as authoritative even if the old GitHub Secret remains populated. The
runtime root withholds these OCIDs and stops deployment before Ansible until
the generated database password exists and the wallet/admin intentionally
invalid version-1 bootstrap values have been replaced by `CURRENT` versions 2
or later.

## Rotate the admin hash or Oracle wallet password

Set up the `approved-secret-rotation` PR label and place the receipt signing
key in the main-only `production` environment. Use a fresh key and remove any
previous repository-level copy of `RUNTIME_SECRET_ROTATION_AUTH_KEY`. From the
repository checkout, run:

```bash
gh label create approved-secret-rotation --description "Approve runtime secret rotation on PR merge"
openssl rand -hex 32 | gh secret set RUNTIME_SECRET_ROTATION_AUTH_KEY --env production
```

After the workflow lands on `main`, make the **Runtime secret drift** status a
required PR check if branch protection should block merges on drift. The check
runs trusted base-branch code. Fork and Dependabot PRs have no live-secret
check and cannot authorize rotation.

For a fresh tenancy, finish the `bootstrap_secrets` operation before the
first Release PR. The drift check works with Vault-only Terraform state and
initialized secret bundles. Missing secret IDs or uninitialized bundles fail
with a bootstrap message. A mismatch after initialization is reported as
credential drift.

1. Set the new GitHub secret for one credential. Use an Argon2id hash for
   `AUTOGRAPHS_ADMIN_PASSWORD_HASH`. For a wallet rotation, update
   `ORACLE_DB_WALLET_PASSWORD` and the matching `ORACLE_DB_WALLET_ZIP_BASE64`
   together. Keep values and wallet files out of source and PR comments.
2. Open or update a same-repository PR targeting `main`. Changing a GitHub
   secret does not trigger CI by itself. The next **Runtime secret drift**
   check flags the mismatch and names the credential.
3. As the repository owner, add `approved-secret-rotation` to that PR. The
   check reruns and records the checked candidate, Vault version, PR head,
   and label event. The check validates the admin Argon2id hash or uses the
   candidate wallet password to decrypt `ewallet.pem`. Wait for the green
   check, then merge within 24 hours.
   If the PR changes or the check has expired, remove and reapply the label
   before merging. The last label event before merge controls the rotation
   and must be an owner approval. Avoid editing the label during the merge.
   GitHub reports timestamps to the second, so an edit in the same second
   stops the rotation rather than guessing the event order.
4. The resulting `main` push selects the reviewed release if it deploys
   runtime changes, or verifies the installed release for a credential-only
   cutover. Under the production deployment lock, it revalidates the approval.
   For a wallet rotation, first deploy a normal release with the controller's
   `oracle-wallet-probe` command. The cutover stages the candidate privately on
   the VM, requires its Oracle network definition to match the installed wallet,
   and performs a read-only Oracle query to confirm the database and service.
   It records the previous wallet and Vault version before freezing publication.
   Apply any planned changes to the runtime VM or ADB in a separate release.
5. The cutover proves the controller is stopped before writing and verifying the
   new Vault version. It installs the checked ZIP while the controller is down.
   After restart, it verifies the installed release through the VM-local Caddy
   origin and repeats the read-only Oracle probe. Successful publication unfreeze
   allows cleanup of the protected previous wallet after the release is
   published, or immediately after unfreeze for a credential-only cutover.

The production queues preserve pending runs and serialize an approved
security reboot with deploy and wallet recovery. If the original workflow was
canceled before it started, use **Re-run all jobs** on that run so it keeps its
merge SHA. If the cutover fails after it starts, use **Re-run failed jobs** on
the original run.
That rerun retains the merge approval and run ID. It verifies any previously
published controller image against the release version and source, and checks
the recorded digest when the release manifest exists. It also recognizes the
Vault version written by the same run and can finish without creating another
version. Publishing stays frozen until the controller and unfreeze checks pass.
After the verified unfreeze, the VM keeps a completion receipt for that wallet
rotation. If GitHub status, release publication, or backup cleanup fails,
rerun the original job. It verifies the receipt, current Vault version,
runtime and Caddy, then skips the runtime cutover and resumes the remaining
bookkeeping. A successful publish between attempts is expected.

If the publish routes already reopened without a complete receipt, or their
responses disagree, the job stops before it can freeze or stop the controller.
Keep the active wallet and the prior-pair backup. Check the original run's
unfreeze outcome, the VM's private rotation and freeze records, the current
Vault version, and the matching release and controller. Reconcile an ambiguous
state under supervised deployment recovery before resuming GitHub bookkeeping.
Never synthesize a completion receipt from a healthy endpoint alone.

The manual release retry rejects a draft tied to an approved rotation and
directs you back to the original run. If the candidate or Vault version changed
after approval, restore the approved candidate where applicable or resolve any
outstanding draft before requesting fresh approval.

### Restore the previous wallet after a failed cutover

Use **Recover Oracle wallet** from `main` as the repository owner when the
original run wrote Vault and replaying the approved wallet cannot restore service.
On the production VM, read the original run ID and previous Vault version from
`<deploy-path>/private/wallet-rotation/state.json` as root. Enter those two
identifiers in the workflow dispatch. The workflow verifies the matching VM
record and Caddy publication freeze. It stops the controller, restores the
recorded previous password under a Vault version guard, reinstalls the previous
wallet, and verifies Oracle connectivity and the controller at the Caddy origin.
If recovery was interrupted, rerun that recovery workflow with the same inputs.

Once recovery succeeds, restore the matching GitHub wallet ZIP and password
so future drift checks see the restored pair. Use the existing explicit
publish-unfreeze playbook only after confirming that the running release,
source revision, and digest match the freeze record. If the failed release
left a different runtime installed, resolve the release and freeze through the
existing deployment recovery procedure before reopening publication. The failed
rotation cannot overwrite the restored Vault value when rerun.

## OCI-Managed Database Password Rotation Rollout

Treat the first deployment that enables OCI generation and ADB-coordinated
rotation as a guarded production change. Review the authenticated pull-request
Terraform plan before merge and stop if it proposes any replacement or destroy,
a database-password secret OCID change, an unexpected ADB update, or an
unrelated database diff. The existing Vault secret and ADB must remain at their
current deployment-state addresses.

Immediately before merge, obtain only the stable secret OCID from Terraform and
record its non-secret version and rotation metadata. Do not call
`oci secrets secret-bundle get`, request bundle content, or print secret values.

```bash
secret_id="$(terraform -chdir=infra/terraform output -json runtime_secret_ids |
  jq -er '.oracle_db_password')"

before_apply_version="$(oci vault secret get \
  --secret-id "$secret_id" \
  --query 'data."current-version-number"' \
  --raw-output)"

oci vault secret get \
  --secret-id "$secret_id" \
  --query 'data.{autoGeneration:"is-auto-generation-enabled",targetType:"rotation-config"."target-system-details"."target-system-type",targetAdb:"rotation-config"."target-system-details"."adb-id",currentVersion:"current-version-number",rotationStatus:"rotation-status",lastRotation:"last-rotation-time",nextRotation:"next-rotation-time"}'
```

Merge and let the normal deployment apply configure generation, the ADB target,
and the `P90D` schedule. Terraform `apply` updates that configuration but does
not invoke `RotateSecret`. The stable secret OCID and the VM's
`ORACLE_DB_PASSWORD_VAULT_SECRET_ID` coordinate do not change. After deployment,
repeat the metadata query, confirm auto-generation is enabled and the target ADB
is the expected existing database, and compare the current version with
`before_apply_version`.

Oracle does not document exactly when the first scheduled run occurs after an
existing secret gains a schedule. If the version already advanced, treat that
scheduled event as the acceptance candidate: inspect rotation status, ADB
health, and controller refresh evidence completely before considering another
rotation. Never issue an on-demand rotation while rotation is pending or failed.
Stop instead and preserve the OCI status, timing, and controller logs.

Before any on-demand rotation, confirm the ordinary DB-backed admin status and
an incremental publish both succeed. On the VM, record the controller start
timestamp without restarting it:

```bash
controller_started_before="$(sudo systemctl show autographs-controller.service \
  --property=ActiveEnterTimestamp --value)"
printf 'Controller started: %s\n' "$controller_started_before"
```

When metadata is idle/healthy and no scheduled event needs validation, invoke
exactly one coordinated rotation and wait for OCI's work request to succeed:

```bash
before_version="$(oci vault secret get \
  --secret-id "$secret_id" \
  --query 'data."current-version-number"' \
  --raw-output)"

oci vault secret rotate \
  --secret-id "$secret_id" \
  --wait-for-state SUCCEEDED \
  --max-wait-seconds 1200

after_version="$(oci vault secret get \
  --secret-id "$secret_id" \
  --query 'data."current-version-number"' \
  --raw-output)"

test "$after_version" -gt "$before_version"

oci vault secret get \
  --secret-id "$secret_id" \
  --query 'data.{currentVersion:"current-version-number",rotationStatus:"rotation-status",lastRotation:"last-rotation-time",nextRotation:"next-rotation-time"}'
```

Exercise a fresh DB-backed admin operation after rotation; an already-open
Oracle session is not sufficient evidence. Require the privacy-safe credential
refresh log to name `after_version`, then complete another incremental publish:

```bash
sudo journalctl -u autographs-controller.service --since '15 minutes ago' \
  --grep='ORA-01017\|refreshed Oracle database credential\|reusing concurrently refreshed'

controller_started_after="$(sudo systemctl show autographs-controller.service \
  --property=ActiveEnterTimestamp --value)"
test "$controller_started_after" = "$controller_started_before"
```

Success requires the DB-backed request and incremental publish to succeed, the
refresh or concurrent-refresh log to report the new numeric Vault version, and
the controller start timestamp to remain unchanged. Do not restart or bounce the
controller to make this test pass. If rotation, ADB access, credential refresh,
or publish fails, stop and preserve the work-request metadata and logs.

Production admin authentication is hash-only. Do not deploy
`AUTOGRAPHS_ADMIN_PASSWORD` and do not create a Vault secret for it. Keep the
actual login password in the operator's password manager, and rotate access by
generating a new Argon2 hash for `AUTOGRAPHS_ADMIN_PASSWORD_HASH`.

The OCI API signing key remains a GitHub Secret named `OCI_PRIVATE_KEY_PEM` for Terraform and deployment control-plane operations. Runtime deploy does not copy it to the VM or mount it into the Rust controller. The controller's OCI media adapter uses the VM instance principal instead.

## Data and Media Smoke

Production verification uses the deployed Rust controller health route, static release manifest, and live static publish smoke from [static-runtime-runbook.md](static-runtime-runbook.md).

For production mutations, the Ansible preflight installs and verifies the
temporary publish `503` gate before stopping the old controller. The
production workflow runs a fail-closed old-controller exit and shared-media
audit preflight. It checks the running systemd manager for stop dependencies
before stopping the controller and verifies public static availability after
exit. It deploys with `autographs_deploy_publish_frozen=true`, then invokes
unfreeze after production health passes. A failed
or ambiguous cutover remains frozen and cannot complete the release. Follow
the [publisher and Caddy rollout procedure](static-runtime-runbook.md#phase-8-publisher-and-caddy-rollout-freeze),
including read-only initial inventory, independently proven historical media,
the conservative frozen wait for an unarchived pruned release, durable
publication-history receipts, and exact-marker origin denial. Later mutating
deployments must preserve a previously committed old URL through preflight and
role reaudit. The origin readiness probe is a verified unmarked current WebP,
or `/manifest.json` when the current release is empty or every active image is
exactly marked. Verify-only and mutating unfreeze require 200 for the selected
path and 404 for every persistent marker on public and preview origins. The
ordinary deploy verifies controller readiness through the host's Caddy origin
during that single unfreeze. It runs the origin checks before removing the gate
and repeats them after Caddy restarts. The optional verify-only mode performs the prechecks without opening
publication. Unmarked byte corruption keeps the gate frozen.
A pending publication intent is reconciled after verified old-process exit.
The already-created `v0.5.0` tag predates the automatic gate installation. Its
first retry installed and verified the one-time manual gate but stopped at an
overly broad retained-media provenance check. The immutable retry audit for
that draft records no Ansible override, so its tagged retry must not silently
copy a newer helper. Resolve the old retained directories through a separately
reviewed one-time recovery before retrying. Later releases include the audit
correction and install the gate automatically. If the live gate is removed
before the draft retry, restore it with the linked one-time VM procedure. The
final pointer, history, marker inventory, selected probe, and dual-origin
responses decide whether deployment may proceed. Repair an invalid intent
under the frozen gate and use the production retry workflow.
Keep the history namespace, migration marker, shared media,
releases, pointer, and tombstones in the same backup set. Do not deploy with
`autographs_deploy_publish_frozen=false` to bypass it.

The deployed Rust controller exposes `GET /admin/api/health` for runtime readiness. A successful full or incremental publish verifies Oracle catalog access, private media access, generated derivatives, static release promotion, and Caddy static serving.

Published images are served as generated static derivatives from the promoted release. Public URLs contain generated artifact paths only; they do not expose Object Storage bucket credentials, signed direct URLs, or raw object keys as the public access contract.

Current operator work uses the static admin shell and Rust controller under `/admin` and `/admin/api/*`.

### Phase 8 CDN/cache verification probes

The Phase 8 CDN/cache contract and production probe list live in
[cdn-cache-contract.md](cdn-cache-contract.md). Do not enable production CDN
proxying until adjusted-media cache behavior is proven: an adjusted image must
publish new derivative bytes and a new fingerprinted `/media/*` URL without a
manual purge.

For the Phase 8 production verification record, use the six fields defined in
that contract: `security_scan_run_id`, `dry_run_apply_run_id`,
`adjusted_media_publish_evidence`, `cdn_admin_bypass_evidence`,
`cdn_media_cache_evidence`, and `rollback_evidence`. Owner production
adjustment/publish UAT is valid workflow evidence; keep it distinct from the
credential-gated automated smoke and post-proxy CDN evidence.

Use the contract probes after deploy and again when production CDN proxying is
enabled:

```bash
curl -I "https://${AUTOGRAPHS_DOMAIN}/admin/"
curl -I "https://${AUTOGRAPHS_DOMAIN}/admin/api/status"
curl -I "https://${AUTOGRAPHS_DOMAIN}/data/collection.json"
curl -I "https://${AUTOGRAPHS_DOMAIN}/media/...webp"
curl -I "https://${AUTOGRAPHS_DOMAIN}/media/...webp"
```

Inspect `Cache-Control` on every response and `CF-Cache-Status` on the repeated
media probes after Cloudflare is proxying the hostname. The unauthenticated
API 401 probe is only an origin check; follow the CDN contract's signed-in
200-response and Rule Trace procedure for `cdn_admin_bypass_evidence`.

## Oracle Schema Updates

The committed [`controller/db/schema.sql`](../controller/db/schema.sql) is the
canonical end state for fresh or recovered databases. Existing production
schemas should be advanced with the one-shot scripts under
[`controller/db/updates/`](../controller/db/updates/) before deploying the
controller image that depends on the new shape.

For Phase 06-03 media cleanup, run
[`controller/db/updates/06-03-media-cleanup.sql`](../controller/db/updates/06-03-media-cleanup.sql)
against the live Oracle catalog schema before merging or manually deploying the
updated controller. The script adds `autograph_cleanup_events`, ensures each
cleanup event has the private internal `target_object_key` needed for exact
retry cleanup, creates `autograph_cleanup_events_item_status_idx`, and replaces
`autograph_edit_events_type_ck` so edit history can record `cleanupChanged`.
After the script succeeds, deploy normally and verify `/admin/api/health`.
If an earlier version of this update created cleanup-warning rows before
`target_object_key` existed, the script backfills only targets that can be
proven from current image metadata and fails closed for unresolved legacy rows;
manually resolve or remove those warnings, then rerun the script.

With SQLcl or SQL*Plus configured for the same ADB wallet alias as the deployed
controller, the manual shape is:

```bash
export TNS_ADMIN="/path/to/adb-wallet"
sqlplus "${ORACLE_DB_USER}/${ORACLE_DB_PASSWORD}@${ORACLE_DB_CONNECT_STRING}" \
  @controller/db/updates/06-03-media-cleanup.sql
```

Then verify the schema shape before deploying the new controller:

```sql
select table_name from user_tables
 where table_name = 'AUTOGRAPH_CLEANUP_EVENTS';

select column_name
  from user_tab_columns
 where table_name = 'AUTOGRAPH_CLEANUP_EVENTS'
   and column_name = 'TARGET_OBJECT_KEY';

select constraint_name, search_condition_vc
  from user_constraints
 where table_name = 'AUTOGRAPH_EDIT_EVENTS'
   and constraint_name = 'AUTOGRAPH_EDIT_EVENTS_TYPE_CK';
```

For the Phase 7 schema/taxonomy migration, apply the additive schema update and
reviewed taxonomy backfill before relying on the schema version 2 admin/public
code. Generate and review the migration report and PL/SQL from
`.planning/phases/07-metadata-taxonomy-and-public-facets/taxonomy-backfill-mapping.json`,
optionally run the reviewed PL/SQL manually through SQL Developer, then deploy
the controller/admin/public code. A full rebuild is required after the
schema/taxonomy migration so the promoted static release rewrites
`collection.json`, `facets.json`, item detail JSON, and item pages with
schemaVersion 2 taxonomy data.

## Workflow Behavior

Pull requests run `.github/workflows/ci.yml`. Workflow checks and secret
scanning run on every PR. The change classifier runs controller tests/image
builds, Terraform validation and the authenticated plan, Dockerfile lint, and
Ansible syntax/lint when the corresponding source or workflow inputs change.
Manual CI dispatch runs the full set. Job-level skips keep the check names
visible on documentation-only PRs without running unrelated toolchains.

Ordinary merges run release-please to update its ready Release PR. Merging that
PR creates a semantic tag and draft GitHub Release. The same workflow then
classifies the full release range and deploys required changes. See
[release management](release-management.md) for token setup, manifests, retries,
controller-only rollback, and retention. An unresolved draft blocks further
release advancement until it is reconciled.

The workflow deploys only when changed paths require it:

- Controller image changes build and publish
  `GHCR_CONTROLLER_IMAGE_REPOSITORY:vX.Y.Z`, then deploy that semver image.
- Terraform, Ansible, or deploy wiring changes without controller image changes
  redeploy the last recorded controller semver image.
- Repo-only releases update release status without redeploying the runtime.

Manual dispatch selects an existing `release_tag` and `operation=retry` or
`operation=rollback`. Rollback changes the controller only, using current-main
automation and skipping Terraform. Image tags are verified against the recorded
digest before production mutation.

PR CI plans the production Terraform stack and reports managed-resource
deletes, replacements, or state removals. That check fails
unless a maintainer adds the `terraform-destructive-plan-approved` PR label
after reviewing the plan output. CI accepts a destructive plan only on the
event that adds that label; a later commit triggers a new failing plan check.
After reviewing the updated plan, remove and re-add the label to rerun CI.
The label does not override a Terraform `prevent_destroy` error. After the
Release PR merges, the release workflow applies its fresh saved plan without
a separate DNS or destructive-action approval gate. Tenancy bootstrap plans
remain a separate operator review.

When deployment is required, the deploy workflow:

1. publishes or selects the semver-tagged Rust controller image in `ghcr.io`,
2. enters the serialized `deploy-production` section and refuses superseded
   deploys before touching production,
3. optionally taints and recreates the runtime VM when manually requested,
4. saves a Terraform plan, reports changed resource addresses and actions,
   then applies that exact plan, including reviewed DNS/cache changes,
5. connects to the OCI VM over SSH through Ansible,
6. installs/maintains Podman, firewalld, swap, and masked systemd services,
7. copies wallet and OCI API key material to protected VM paths,
8. installs systemd quadlets for the dedicated Podman network, private controller, shared static volume, and Caddy container,
9. pulls the published controller image and restarts the quadlet services,
10. checks the Caddy-fronted static release and Rust controller health routes,
11. records repository/controller state in `.release-status.json`, then publishes
    the GitHub Release last.

The VM pulls images built by GitHub Actions. The VM does not build application code or generate catalog content during deploy.

Deploys intentionally ship code, infrastructure configuration, Caddy wiring,
quadlet shape, and runtime secrets only. They do not generate or export catalog
content from GitHub-hosted runners. Catalog reads, private original access,
derivative generation, candidate validation, and static release promotion remain
inside the OCI/runtime boundary through the Rust controller and shared static
volume. After structural public-contract changes such as the Phase 7
schema/taxonomy migration, deploy the code/config shape first and then trigger a
runtime full rebuild through the private controller.

The retired Next.js source tree has been removed from the active repository. Public behavior now lives in `controller/static-public/` and the Rust publisher/controller code.

### Static Preview

On the VM, Caddy exposes the current generated release through a localhost-bound preview in addition to the public hostname:

```bash
curl --fail --silent http://127.0.0.1:8081/releases/<release-id>/collection/
```

The `/admin` shell and `/admin/api/*` controller proxy are available through the normal hostname. The public static cutover route shape is now the deployed Caddy shape:

- `/admin/api/*` reverse-proxies to `autographs-controller:8080` on the private Podman network.
- `/admin/*` serves the static admin shell from `/srv/autographs/static/current/admin`.
- `/api/operator/*` continues to return `404`.
- Anonymous public traffic serves `/srv/autographs/static/current` directly.
- `127.0.0.1:8081` on the VM maps to Caddy's static preview listener and serves `/srv/autographs/static`.

The Ansible-managed `/opt/autographs/env/controller.env` intentionally uses persistent controller providers in deployment: `AUTOGRAPHS_CONTROLLER_DB_PROVIDER=oracle` and `AUTOGRAPHS_CONTROLLER_MEDIA_STORAGE_PROVIDER=oci-instance-principal`. The controller-specific environment also sets `OCI_AUTH_MODE=instance_principal` and relies on `OCI_MEDIA_NAMESPACE` plus `OCI_MEDIA_BUCKET_NAME` from the Ansible-managed runtime environment. Do not rely on a manual edit to `controller.env`; Ansible owns that file on each deploy. The deploy workflow verifies `/admin/api/health` reports those active provider modes before it succeeds.

The mandatory Phase 5 live static publish smoke from [static-runtime-runbook.md](static-runtime-runbook.md) is recorded in the Phase 5 closeout artifacts. Continue using that smoke path for future controller/publisher changes that need live Oracle, Object Storage, generated static output, and Caddy verification. The public hostname now serves the generated Rust/static runtime through Caddy. Recovery is roll-forward oriented: correct the source or controller, run a full rebuild, validate through the localhost candidate listener, and promote the repaired release.

The public Caddy route serves the same generated static release. `/api/catalog/*` and `/api/operator/*` are no longer part of the public runtime contract.

### Cache Headers

Caddy now sets explicit origin cache headers for the deployed static runtime:

- `/admin`, `/admin/*`, and `/admin/api/*`: `Cache-Control: no-store`.
- Generated public media under `/media/*`:
  `Cache-Control: public, max-age=86400`.
- Public assets such as `/assets/*`, `/favicon.ico`, and `/icon.png`:
  `Cache-Control: public, max-age=3600`.
- Public documents/data such as `/`, `/collection/*`, `/items/*`,
  `/architecture/*`, `/data/*`, `/manifest.json`, `index.html`, and `404.html`:
  `Cache-Control: public, max-age=60, must-revalidate`.

The media lifetime is intentionally longer than HTML/JSON because images are
large and generated derivative URLs include a 16-hex content fingerprint, for
example `/media/<item-slug>/<image-slug>-detail-<fingerprint>.webp`. Replacement,
rollback, and publish repair generate or restore the derivative filename that
matches the WebP bytes instead of reusing a stale public path. Keep CDN purge
access available for emergency takedown, accidental public exposure, or CDN
incident response, but routine image replacement should not need a purge.

The Ansible deploy role currently keeps `/.swapfile` at 2 GiB and writes
`vm.swappiness=20` through `/etc/sysctl.d/99-autographs-swap.conf`. This is
intentional for the Always Free runtime shape because controller publishing,
image processing, and tools/smoke scripts can briefly exceed the VM's physical
memory. The current file is still plaintext; encrypted boot-only-key swap is a
later C4 maintenance slice and is not changed by the core/Kdump deploy below.

The role also installs `python3-oci-cli` from the Oracle Linux 10 Development Packages repo for operator diagnostics. The application does not depend on the OCI CLI, but keeping it on the VM lets an operator verify instance-principal Object Storage access independently from the Rust controller, including emergency listing or deletion of orphaned private media objects.

### UEK-Only Kernel Posture

Production runs Oracle's Unbreakable Enterprise Kernel (UEK). Before ordinary
package installation, the deploy role requires both `uname -r` and
`grubby --default-kernel` to identify an `el10uek` kernel. It also requires the
corresponding running and default `/boot/vmlinuz-*` paths to be regular files
owned by installed `kernel-uek*` RPM packages. Only after those bootability
checks pass does it remove the
explicitly managed RHCK boot/development packages and version-coupled RHCK
artifacts such as `kernel-abi-stablelists` and `kernel-doc`, writes those exact names
to the `[main]` `exclude` setting in `/etc/dnf/dnf.conf`, and removes only GRUB
entries whose `/boot/vmlinuz-*` image is missing. Rescue entries beginning with
`/boot/vmlinuz-0-rescue-` are always preserved. Shared userspace packages such
as `kernel-headers`, `kernel-tools`, and `kernel-tools-libs` are neither removed
nor excluded.

The ordering is deliberate: a host using RHCK, configured to boot RHCK by
default, pointing at a stale UEK boot entry, or missing installed UEK ownership
for either image fails before package mutation. A verified running/defaulted
UEK host can converge RHCK drift without rebooting. Verify the result with:

```bash
set -euo pipefail

uname -r | grep -q 'el10uek'
sudo grubby --default-kernel | grep -q 'el10uek'
test -f "/boot/vmlinuz-$(uname -r)"
rpm -qf "/boot/vmlinuz-$(uname -r)" | grep -q '^kernel-uek'
default_kernel="$(sudo grubby --default-kernel)"
test -f "${default_kernel}"
rpm -qf "${default_kernel}" | grep -q '^kernel-uek'

unexpected_rhck="$(
  rpm -qa --qf '%{NAME}\n' \
    | grep -E '^(kernel|kernel-abi-stablelists|kernel-core|kernel-debug|kernel-debug-core|kernel-debug-devel|kernel-debug-devel-matched|kernel-debug-modules|kernel-debug-modules-core|kernel-debug-modules-extra|kernel-debug-uki-virt|kernel-devel|kernel-devel-matched|kernel-doc|kernel-modules|kernel-modules-core|kernel-modules-extra|kernel-modules-extra-matched|kernel-uki-virt|kernel-uki-virt-addons)$' \
    || true
)"
test -z "${unexpected_rhck}"

grep -E '^exclude=.*kernel-core' /etc/dnf/dnf.conf
sudo grubby --info=ALL
```

The security scanner independently inventories those exact RHCK package names
and verifies the running/default UEK image and RPM ownership state. RHCK
packages on a verified UEK host produce action `configure`, with no approval
label, so deployment convergence can remove the drift without rebooting. An
RHCK running/default kernel, missing image, or invalid RPM owner instead
produces action `investigate` with explicit recovery steps: install/select a
bootable UEK image, reboot when the running kernel must change, verify both UEK
states, then run deployment convergence and re-scan. This avoids a repeated
configure failure and prevents unsafe update or reboot approval loops.

Oracle documents `/etc/dnf/dnf.conf` package exclusions and confirms that an
unused RHCK can be removed from a UEK system:
[DNF package exclusions](https://docs.oracle.com/en/operating-systems/oracle-linux/software-management/sfw-mgmt-DisableUpdatesforParticularPackages.html) and
[Oracle Linux kernel management](https://docs.oracle.com/en-us/iaas/oracle-linux/boot/boot-about-system-boot-kernels.htm).

### Core and Kdump Persistence Gate

An ordinary deploy sets `LimitCORE=0` on the generated controller service,
installs `/etc/systemd/coredump.conf.d/99-autographs.conf` with `Storage=none`
and `ProcessSizeMax=0`, stops and masks `kdump.service`, and removes
`crashkernel` from installed boot entries. It preserves historical dump files
and does not reboot the VM. After that deploy, connect to the VM and verify the
staged state:

```bash
set -euo pipefail

test "$(sudo systemctl show autographs-controller.service --property=LimitCORE --value)" = "0"
controller_pid="$(sudo podman inspect --format '{{.State.Pid}}' autographs-controller)"
[[ "${controller_pid}" =~ ^[1-9][0-9]*$ ]]
sudo grep -Eq '^Max core file size[[:space:]]+0[[:space:]]+0[[:space:]]+bytes[[:space:]]*$' \
  "/proc/${controller_pid}/limits"

effective_coredump="$(sudo systemd-analyze cat-config systemd/coredump.conf)"
effective_storage="$(
  awk -F= '/^[[:space:]]*Storage[[:space:]]*=/ {
    value=$2; gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
  } END { print value }' <<<"${effective_coredump}"
)"
effective_process_max="$(
  awk -F= '/^[[:space:]]*ProcessSizeMax[[:space:]]*=/ {
    value=$2; gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
  } END { print value }' <<<"${effective_coredump}"
)"
test "${effective_storage}" = "none"
test "${effective_process_max}" = "0"

kdump_enabled="$(sudo systemctl is-enabled kdump.service 2>/dev/null || true)"
kdump_active="$(sudo systemctl is-active kdump.service 2>/dev/null || true)"
test "${kdump_enabled}" = "masked"
test "${kdump_active}" = "inactive"
test "$(cat /sys/kernel/kexec_crash_loaded)" = "0"

installed_entries="$(sudo grubby --info=ALL)"
if grep -Eq '(^|[="[:space:]])crashkernel(=[^"[:space:]]*)?(["[:space:]]|$)' \
  <<<"${installed_entries}"; then
  echo 'installed boot entry still contains crashkernel' >&2
  exit 1
fi

running_crashkernel=absent
if grep -Eq '(^|[[:space:]])crashkernel(=[^[:space:]]*)?([[:space:]]|$)' /proc/cmdline; then
  running_crashkernel=present
fi
printf 'staged persistence gate passed; running crashkernel=%s\n' "${running_crashkernel}"
```

The script exits nonzero if the generated or live core limit, effective merged
coredump policy, Kdump state, crash-kernel load state, or installed boot entries
do not match the staged contract. A successful run can report
`running crashkernel=present` because the active kernel may retain its old boot
argument. That is a required checkpoint, not a deploy failure: obtain approval
for the downtime and reboot through the established production reboot process.
The deploy role repeats this reminder on every run while the active argument is
present and never initiates the reboot.

After the approved reboot, repeat the checks above and require this additional
gate plus normal runtime health:

```bash
set -euo pipefail

if grep -Eq '(^|[[:space:]])crashkernel(=[^[:space:]]*)?([[:space:]]|$)' /proc/cmdline; then
  echo 'running kernel still contains crashkernel' >&2
  exit 1
fi
test "$(cat /sys/kernel/kexec_crash_loaded)" = "0"
curl --fail --silent --show-error https://autographs.jetsaredim.net/admin/api/health
```

This proves only the C4 controller/core/Kdump slice. Encrypted swap conversion,
wallet tmpfs materialization, secret cutover, and `/var/oled` reclamation remain
pending and require their own implementation and production evidence.

### Runtime VM Recreation

Terraform no longer embeds the runtime bootstrap state in cloud-init. If a clean VM is needed, manually run the deploy workflow with `recreate_runtime_instance=true`. The workflow taints `module.compute.oci_core_instance.runtime` before `terraform apply`, forcing OCI to recreate the runtime VM and then letting Ansible converge the full production state onto the replacement instance. During the counted-to-uncounted state migration, the retry path also accepts the old `[0]` address before the first apply of the moved block.

Image cleanup runs weekly and by manual dispatch. The default deletes eligible local and GHCR images. Set `dry_run=true` to preview both from `main`. Local cleanup preserves configured and container-used images, protected tags, and the most recent `AUTOGRAPHS_LOCAL_IMAGE_RETAIN_COUNT` images. GHCR cleanup runs from `main` and uses the production deployment history and the verified VM controller references. See the [retention policy](release-management.md#retention) before retiring Releases, source tags, or GHCR images.

### Post-Phase 6 Runtime Cleanup Checklist

Use this checklist after deploying Phase 6 optimization changes. These are
operator-run checks; the repository closeout only validates code and playbook
shape.

1. Preview VM-local image cleanup before deleting anything:

   ```bash
   ANSIBLE_LOCAL_TEMP=/tmp/ansible-local \
   ANSIBLE_REMOTE_TEMP=/tmp/ansible-remote \
   ANSIBLE_CONFIG=deploy/ansible/ansible.cfg \
   ansible-playbook -i deploy/ansible/inventory/ci.ini \
     deploy/ansible/playbooks/system-cleanup.yml \
     --extra-vars autographs_system_cleanup_dry_run=true
   ```

2. Confirm the active controller image in `${DEPLOY_PATH}/env/app.env` is not in
   the removal set, then rerun without dry-run only if the preview is correct.
3. Verify static release retention from the controller publish status and VM
   filesystem:

   ```bash
   curl --fail --silent "https://${AUTOGRAPHS_DOMAIN}/admin/api/health"
   sudo find /var/lib/autographs/static/releases -maxdepth 1 -mindepth 1 -type d | wc -l
   sudo find /var/lib/autographs/static/failed -maxdepth 1 -mindepth 1 -type d | wc -l
   ```

   The expected defaults are five promoted releases and one failed candidate
   unless the Ansible-rendered retention variables were intentionally changed.
4. Verify Caddy route shape and cache headers:

   ```bash
   curl -I "https://${AUTOGRAPHS_DOMAIN}/media/<item-slug>/<image-slug>-detail-<fingerprint>.webp"
   curl -I "https://${AUTOGRAPHS_DOMAIN}/data/collection.json"
   curl -I "https://${AUTOGRAPHS_DOMAIN}/admin/"
   test "$(curl --silent --output /dev/null --write-out '%{http_code}' "https://${AUTOGRAPHS_DOMAIN}/api/operator/catalog")" = "404"
   ```

   Public media/assets should be cacheable, HTML/JSON should be short-lived,
   admin routes should be `no-store`, and retired operator paths should remain
   unavailable.

## Manual Smoke Path

After deployment, verify from your workstation:

```bash
curl --fail --silent "https://${AUTOGRAPHS_DOMAIN}/manifest.json"
curl --fail --silent "https://${AUTOGRAPHS_DOMAIN}/admin/api/health"
```

If this fails, use the initialized production Terraform backend to find the VM:

```bash
runtime_ip="$(terraform -chdir=infra/terraform output -raw runtime_public_ip)" &&
  ssh opc@"${runtime_ip}"
```

On the VM, inspect the services:

```bash
sudo systemctl status autographs-network.service autographs-controller.service autographs-caddy.service
sudo journalctl -u autographs-controller.service -u autographs-caddy.service --since "30 minutes ago"
sudo podman ps
```

## Current Auth Note

The current deploy path uses OCI API signing keys in GitHub Secrets. That is intentionally documented as replaceable auth, so a later OIDC or short-lived credential flow can replace the auth step without changing the GHCR controller image publication, Terraform execution, or VM deployment shape.
