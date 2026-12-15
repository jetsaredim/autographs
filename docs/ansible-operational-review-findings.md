# Phase 8 Ansible operational review

The Phase 8 operating-contract review covers the Ansible playbooks, roles,
handlers, mode switches, and behavior fixtures used by production deployment
and maintenance. Paths are relative to the repository root. Workflow names
identify callers at the Ansible boundary. [PR #375](https://github.com/jetsaredim/autographs/pull/375) carries the
GitHub Actions review and the shared Terraform evidence.

**Dispositioned** records a decision already accepted by the owner or settled
by a reviewed change. **Proposed · owner review pending** marks a recommendation
awaiting acceptance for P8-POSTURE-006.

## Decisions for owner review

Review the controller-only rollback and Oracle wallet recovery paths first,
then review the remaining proposed dispositions in the switch, playbook, and
role inventories. The freeze/unfreeze and security patching safety flows
already have owner acceptance at the operating-flow level. Live wallet
recovery remains unverified.

## Ansible switch census

| Switch or mode | Producer and current/default value | Direct consumer and unsafe transition | Review state | Disposition status |
|---|---|---|---| --- |
| `autographs_deploy_publish_frozen` | Role default and deploy input `true`; unfreeze sets `false` | Full-deploy assertion and exact Caddy publish gate. | IAC-005; trace as one cutover contract. | **Dispositioned** · Retain freeze gate · IAC-005 |
| `autographs_deploy_explicit_cutover` | Role default `true` | Full-deploy assertion and restart-handler suppression. | IAC-005; trace role notifications and fixtures. | **Dispositioned** · Retain ordered cutover · IAC-005 |
| `autographs_deploy_allow_unfreeze` | Absent/false by default; unfreeze sets `true` | Allows removal of publish gate when frozen flag becomes false. | IAC-005; verify failure rescue and no bypass. | **Dispositioned** · Retain explicit unfreeze permission · IAC-005 |
| `autographs_publish_unfreeze_verify_only` | Unfreeze default `false`; ordinary deploy invokes only `false` | Optional `true` mode checks origin readiness without removing the gate; the ordinary `false` call checks readiness before removal after health. | Retain the optional read-only mode for diagnostics/fixtures; remove the duplicate production invocation. | **Dispositioned** · Retain optional mode, remove duplicate deploy call · IAC-005 |
| `autographs_publish_freeze_fixture_mode` | Preflight default `false`; disposable `test_publish_freeze_deploy.py` supplies `true` | Both paths reload the in-place Caddy publish gate and require live frozen-route proof. Production then stops the old controller; the fixture simulates that stop only after local connection, `media-probe.invalid`, temporary path, and environment assertions. | Retain test adapter. Source and Python fixture cover the branch; CI syntax-checks the playbook but does not execute this integration fixture. | **Proposed · owner review pending** |
| `autographs_publish_unfreeze_fixture_mode` | Unfreeze default `false`; disposable `test_publish_freeze_deploy.py` supplies `true` | `false` uses systemd on success/rescue; `true` reloads local fixture Caddy under the same local/domain/path/environment guard. | Retain test adapter; source and Python fixture cover both branches, with no CI behavior-run claim. | **Proposed · owner review pending** |
| `autographs_deploy_fixture_mode` | Deploy role defaults to `false`; `publish-freeze-role-reaudit-test.yml` sets `true` | `false` starts/restarts production Caddy under cutover; `true` uses guarded local fixture reload in success and rescue, preventing a fixture from touching production services. | Retain test adapter; CI syntax-checks and lints the fixture. The role re-audit passed locally against real Caddy on 2026-11-22. See `test_actual_unfreeze_all_marked_against_real_caddy` in `deploy/ansible/tests/test_publish_freeze_deploy.py`. | **Proposed · owner review pending** |
| `autographs_deploy_wallet_bootstrap_retry` | Defaults to `false`. `deploy.yml` sets `true` for a release retry only after a verified recovery audit. | Preflight requires the original protected bootstrap freeze and matching release and database identity. The wallet role admits an interrupted initial install only with the matching pending bootstrap record. | Retain guarded retry. CI executes the bootstrap-wallet failure and retry fixtures in `test_publish_freeze_deploy.py`. | **Proposed · owner review pending** |
| `WALLET_OPERATION` | Required environment input. `deploy.yml` supplies `classify`, `prepare`, `bind`, `verify`, or `finish`. `runtime-wallet-recovery.yml` supplies `recover-check` or `restore`. | The playbook rejects absent or unsupported operations and requires the inputs for the selected operation. The helper enforces wallet transaction state and identity. Recovery checks ownership and stopped-controller proof before restore, then verifies Oracle and Caddy. | Retain operation allowlist and state checks. CI syntax/lint and `scripts/test_runtime_wallet_rotation.py` cover the playbook and helper. Live recovery remains unverified. | **Proposed · owner review pending** |
| `autographs_ghcr_collect_runtime_images` | Defaults to `false`. `image-cleanup.yml` enables collection for the workflow's runtime cleanup job. | `system-cleanup.yml` imports the snapshot task when enabled. GHCR deletion requires valid inventory from the current run attempt. Missing proof blocks deletion. | Retain conditional collection. `scripts/test_cleanup_ghcr_images.py` covers the workflow wiring and missing-inventory behavior. | **Proposed · owner review pending** |
| `autographs_system_cleanup_dry_run` | Role and image-cleanup workflow defaults `"false"` | `true` reports selected local images and a would-prune message; `false` removes selected old images and prunes dangling images. The workflow's shared manual `dry_run` input previews both local and GHCR cleanup. | Retain the explicit preview override; scheduled and ordinary manual runs execute by default. | **Dispositioned** · Default to cleanup with preview override · owner decision |
| `security_patching_reboot_validate_dnf_noop` | Role default `true`; fixture overrides true/false | Gates DNF no-op proof before reboot cleanup. | IAC-006; verify production and test seam. | **Dispositioned** · Retain production validation and fixture override · IAC-006 |
| `security_patching_require_request_instance_match` | Target-scope helper defaults `false`; approval, update/reboot classification, and result tasks pass `true` | `false` still requires a configured nonempty live target group for scanner publication; `true` also requires the approved issue host set to match it exactly before mutation or success reporting. | Retain. Target-scope fixture passed locally with its declared inventory; production apply/reboot runs cover selected true paths. | **Proposed · owner review pending** |
| `security_patching_ksplice_apply_mode` | Patch task fixes `report_only`; result template reports it | No mutating Ksplice mode is reachable; changing this value would alter the maintenance contract and needs a separate reviewed plan. | Retain as fixed reporting value; update-result fixture and Python source test cover `report_only`. | **Proposed · owner review pending** |

## Detailed operational switch review

This section traces the six settings requested by the owner from their
producer to the action or refusal they control. The [deployment workflow](../.github/workflows/deploy.yml)
is the entry point for the first four. Its ordinary sequence is:

**Process-reduction pass (2026-11-22).** The preflight's redundant systemd
rewrite and Caddy restart were removed after the owner confirmed production
already runs the decoupled quadlet. The ordinary workflow now makes one
unfreeze playbook call after deployment health: it runs the frozen-state and
origin readiness checks before removing the gate, then checks the open route
and clears the freeze record only after success. The optional read-only
verify-only mode remains available for diagnostics and fixtures. The patching
scan, separate update/reboot approvals, fresh drift checks, DNF no-op proof,
and failure-label cleanup each guard a distinct action. No patching process
reduction is recommended from this review.

```mermaid
flowchart LR
  preflight[Freeze preflight records release and digest] --> full[Full deploy: frozen and explicit cutover]
  full --> health[Controller and Caddy health checks]
  health --> unfreeze[Unfreeze: recheck frozen origin, then remove Caddy publish gate]
  unfreeze --> postcheck[Confirm private publish routes require auth]
```

### `autographs_deploy_publish_frozen`

**Purpose and producer.** The [deploy role default](../deploy/ansible/roles/autographs_deploy/defaults/main.yml)
is `true`, and the production workflow explicitly passes `true` to the full
Ansible deployment. The [role's first assertion](../deploy/ansible/roles/autographs_deploy/tasks/main.yml)
rejects `false` before runtime files change. A preceding freeze preflight
records the exact release tag, controller digest, old process, static pointer,
and publication state. The full role checks that record again before routing
to the replacement controller.

**Effect.** The [shared publish-freeze task](../deploy/ansible/roles/autographs_deploy/tasks/publish_freeze.yml)
inserts a managed Caddy block ahead of the general admin API proxy. It returns
503 with `Cache-Control: no-store` for `/admin/api/publish/full` and
`/admin/api/publish/incremental`; `/admin/api/publish/status` remains proxied
to the controller with a frozen header. The role starts/restarts Caddy and
checks that both mutating routes still return 503. A cutover route failure
restores the saved frozen Caddyfile where available and retains the durable
freeze record. The release workflow will not run unfreeze unless deployment
health passes.

**Reachability and decision.** `false` is used by the dedicated unfreeze
playbook, not by a full deployment. Keep the explicit frozen assertion while
the full role and unfreeze playbook share the Caddy task. This is a publication
state guard, not a routine deploy tuning option.

### `autographs_deploy_explicit_cutover`

**Purpose and producer.** The deploy role defaults this to `true`; the
production workflow does not override it. The same first role assertion
requires `true`, so `false` cannot complete a full deploy. The
[handler file](../deploy/ansible/roles/autographs_deploy/handlers/main.yml)
contains restart/reload handlers conditional on `not explicit_cutover`.

**Effect.** Template and quadlet tasks can notify those handlers, but they do
not restart Caddy or the controller during the required explicit-cutover
path. The role instead reloads systemd, starts the reviewed controller,
compares its running image ID with the verified image, checks release/source
health, and then restarts Caddy with frozen routes. The Caddy cutover block
checks preview and public origin behavior, including the frozen publish
responses. Its rescue path restores the old frozen Caddyfile and fails while
preserving the freeze record.

**Reachability and decision.** The `false` handler path is effectively
unreachable through the current full role because its entry assertion refuses
it. The present value documents and enforces the cutover contract, but the
Boolean and conditional handlers could be simplified in a separate reviewed
refactor if all producers and tests move to an unconditional explicit cutover.
That refactor is not needed to close the current inventory.

### `autographs_deploy_allow_unfreeze`

**Purpose and producer.** There is no permissive role default. The
[unfreeze playbook](../deploy/ansible/playbooks/publish-unfreeze.yml) sets
`autographs_deploy_publish_frozen=false` and
`autographs_deploy_allow_unfreeze=true` together. The shared Caddy task
asserts `publish_frozen or allow_unfreeze` before it can remove the gate.

**Effect and failure.** This flag authorizes the gate-removal branch of that
shared task; it does not itself remove the gate or restart Caddy. The unfreeze
playbook must first match the durable freeze record to the exact release and
image digest, revalidate current pointer/manifest/history/markers and both
origins, and confirm the old publisher process is gone. If a caller sets
`publish_frozen=false` without the allowance, the task fails before editing
the Caddyfile. If later unfreeze checks fail, the rescue block restores the
frozen Caddyfile, restarts Caddy, and keeps the durable record.

**Decision.** Keep as a narrow authorization on the shared task. It is only
expected from the dedicated unfreeze playbook, not from full deployment.

### `autographs_publish_unfreeze_verify_only`

**Purpose and producer.** The unfreeze playbook defaults this to `false`.
After the full deploy and public/controller health checks, the workflow calls
that playbook once with `false` in “Explicitly unfreeze verified production
publication.” The `true` mode remains available as a read-only diagnostic
path and is exercised by fixtures.

**True path.** The playbook checks the freeze record and current release
identity, probes public HTTPS and the private preview origin, and tests exact
media marker denial. Its disposable probe file and marker are removed. The
block that edits the Caddy gate is skipped, so publication stays frozen.

**False path and failure.** The playbook performs the readiness checks, saves
the frozen Caddyfile, removes the managed gate, restarts Caddy, and expects
unauthenticated full/incremental publish requests to return 401 or 403 rather
than 503. It also checks private status auth, current 200s, exact-marker 404s,
and retained-old-media 200s on public and preview origins. Only after all
postchecks does it record the approved digest and remove the freeze record.
Its rescue block restores frozen Caddy and leaves that record for retry. The
release completion gate requires the real unfreeze step to succeed.

**Decision.** Ordinary deploy uses only the guarded `false` path, with all
readiness checks before gate removal. Retain the optional non-opening `true`
path for targeted diagnostics and fixture coverage.

### `autographs_system_cleanup_dry_run`

**Purpose and producer.** The [cleanup role default](../deploy/ansible/roles/autographs_system_cleanup/defaults/main.yml)
is the string `"false"`. In [image-cleanup.yml](../.github/workflows/image-cleanup.yml),
the manual `dry_run` input also defaults to `"false"`; the weekly schedule has no
input and falls back to `"false"`. This variable affects local
Podman cleanup on the VM. The same workflow input sets `GHCR_CLEANUP_DRY_RUN`
for GHCR cleanup.

**Selection before mutation.** The role requires active controller image
metadata from `app.env`, reads the previous image, containers, and local
images, then calls `select-removable-images.py`. That selector protects the
current and previous image, images attached to containers, configured
protected tags, and the newest configured count (default three) for the
controller repository. Missing active image metadata stops cleanup.

**True versus false.** Both paths log selected candidates. `true` prints
“Would remove” and “Would run podman image prune” messages. `false` runs
`podman rmi --force` only on selected IDs, then `podman image prune --force`
for dangling images. There is no automatic rollback after image deletion;
retained/protected images are the recovery margin. The workflow applies
the same `dry_run` value to both local and GHCR cleanup. A manual `true`
previews both. Ordinary manual and scheduled runs from `main` can delete
eligible images. Branch runs require an explicit preview.

**Decision.** Keep the explicit preview override for troubleshooting. Both
weekly and ordinary manual dispatch perform local and GHCR cleanup; the owner
selected that manual default after recent manual runs were used to remove images,
then requested a shared dry-run setting for both parts of the workflow.

### `security_patching_reboot_validate_dnf_noop`

**Purpose and producer.** The [security-patching role default](../deploy/ansible/roles/security_patching/defaults/main.yml)
is `true`; production workflows do not set it to `false`. The
[reboot-state validation task](../deploy/ansible/roles/security_patching/tasks/validate_reboot_state.yml)
first checks that approved advisory IDs match the current scan, that the
authoritative next action is `reboot`, and that finding packages are eligible
for the reboot path.

**True path.** It runs `dnf --assumeno upgrade-minimal --security` limited to
approved advisories. The result must have exit code zero and a “nothing to
do” or “no packages marked” signal. A non-no-op result writes bounded
failure context without dumping the full DNF output. Only a proven no-op
permits target-kernel resolution and contributes to
`security_patching_reboot_preflight_ready`, which must be true before reboot
mutation.

**False path and fixture seam.** `false` skips the live DNF probe, but it also
leaves `security_patching_reboot_dnf_noop_proven=false`; therefore it cannot
make the reboot preflight ready or authorize a production reboot. The
reboot-state fixture uses `false` to test classification branches without
calling DNF. Other fixture cases use `true` with a bounded probe override to
test no-op success and refusal. Keep the production default; this is a test
seam, not an operator bypass.

## Security patching decision flow

The [security patching runbook](security-patching.md) has the full operator
procedure. This is the decision path that places the probe adapters below:

```mermaid
flowchart TD
    Scan["Weekly or manual OpenSCAP scan"] --> Complete{"Complete results?"}
    Complete -->|No| FailScan["Fail; no approvable result"]
    Complete -->|Yes| Classify["Kernel posture + advisory-scoped DNF probe"]
    Classify --> Action{"Next action"}
    Action -->|Close, configure, investigate| Report["Close or report; no mutation approval"]
    Action -->|Update| UpdateLabel["Separate update approval"]
    Action -->|Reboot| RebootLabel["Separate reboot approval"]
    UpdateLabel --> UpdateAuth["Validate actor, issue, and metadata"]
    UpdateAuth --> UpdateRescan{"Fresh scan: exact advisory IDs and update action?"}
    UpdateRescan -->|No| Reconcile["Refresh issue; consume stale label; no mutation"]
    UpdateRescan -->|Yes| DNF["DNF approved advisory IDs only"]
    DNF --> UpdateResult["Rescan and refresh or close issue"]
    RebootLabel --> RebootAuth["Validate actor, issue, and metadata"]
    RebootAuth --> RebootGate{"Fresh scan: exact IDs, reboot action, allowed packages, DNF no-op, bootable UEK?"}
    RebootGate -->|Drift or action changed| Reconcile
    RebootGate -->|Unsafe proof| FailApproval["Fail; remove approval label; report reason"]
    RebootGate -->|All targets ready| Recheck{"UEK target unchanged immediately before mutation?"}
    Recheck -->|No| FailApproval
    Recheck -->|Yes| Boot["Set default; reboot; verify booted UEK and service health"]
    Boot --> Cleanup["Remove old installonly kernels; rescan; refresh or close issue"]
```

The scan/update/reboot workflows share one GitHub Actions concurrency group.
An incomplete scan never creates an approvable result. Update and reboot
approvals are separate: package approval cannot authorize downtime. A failed
approval workflow runs cleanup that removes the stale approval label and
reports the failure. The probe adapters substitute command results only in
local fixtures; production runs the real host commands.

| Census rows | Gate and purpose |
|---|---|
| 1 | Advisory-scoped DNF classification decides whether there is update work, reboot-only follow-up, or an unsafe result. |
| 2–8 | Installed RHCK/UEK inventory and running/default kernel, ownership, boot-entry, and initramfs proofs prevent unsafe kernel classification. |
| 9 | Reboot preflight repeats the advisory-scoped DNF no-op proof so a reboot cannot replace pending package updates. |
| 10–12 | Reboot preflight selects and validates the newest installed bootable UEK target before allowing downtime. |
| 13–15 | Immediate pre-mutation recheck catches a changed UEK candidate, RPM owner, or boot entry before `grubby --set-default`. |

### Fixture probe adapter census

The 15 named security-patching probe adapters below have two reachable states:
absent or non-mapping in production invokes the real host probe; a
fixture-supplied mapping substitutes a bounded command result. The adapters
let local tests present safe, unsafe, and changed host evidence without
depending on the test runner's RPM database, bootloader, or kernel. They do
not disable filesystem checks or provide a supported production operation
mode. Each listed fixture passed locally on 2026-11-20; CI syntax-checks the
playbooks but does not run these behavior fixtures. The first eight adapters
classify findings and the existing boot posture. The remaining seven control
reboot approval and the final check immediately before boot mutation.

| Adapter | What it lets the fixture establish | Real probe and direct consumer | Fixture evidence |
|---|---|---|---|
| `security_patching_classification_dnf_probe_override` | Whether the current advisory set still has package work, is already a DNF no-op, or has an unsafe/unrecognized result. This determines the reported next action before an approval issue is treated as actionable. | Advisory-scoped `dnf --assumeno upgrade-minimal --security` in `classify_findings.yml`. | `security-finding-classification-validate-test.yml` exercises work, no-op, and unsafe outputs. |
| `security_patching_installed_package_names_probe_override` | Whether RHCK packages remain installed alongside the expected UEK packages, including a missing or inconsistent package inventory that must be reported rather than treated as healthy. | `rpm -qa` package-name inventory in `kernel_posture.yml`. | `security-kernel-posture-validate-test.yml` supplies complete and drifted inventories. |
| `security_patching_running_kernel_probe_override` | Which kernel is actually running now, so the scan can distinguish a booted UEK from an old or unexpected kernel even if packages are installed. | `uname -r` in `kernel_posture.yml`. | `security-kernel-posture-validate-test.yml` varies the running release. |
| `security_patching_default_kernel_probe_override` | Which image the bootloader would select on the next reboot; a good running kernel alone cannot prove the next boot is safe. | `grubby --default-kernel` in `kernel_posture.yml`. | `security-kernel-posture-validate-test.yml` supplies matching and inconsistent defaults. |
| `security_patching_running_kernel_owner_probe_override` | Whether the running kernel image belongs to an installed UEK RPM rather than being an unowned or mismatched file. | `rpm -qf` for the running image in `kernel_posture.yml`. | `security-kernel-posture-validate-test.yml` covers valid, missing, and mismatched ownership. |
| `security_patching_default_kernel_owner_probe_override` | Whether the default-boot image belongs to an installed UEK RPM, protecting the next reboot even when the currently running image is valid. | `rpm -qf` for the default image in `kernel_posture.yml`. | `security-kernel-posture-validate-test.yml` covers valid, missing, and mismatched ownership. |
| `security_patching_kernel_boot_entry_probe_overrides` | Supplies separate boot-entry results for `running` and `default`, so the fixture can prove each image has an exact boot entry and concrete initramfs rather than treating either kernel name as sufficient. | `kernel_posture.yml` selects a mapping by label and passes it to `inspect_kernel_boot_entry.yml`. | `security-kernel-posture-validate-test.yml` provides valid and missing-entry cases. |
| `security_patching_kernel_entry_probe_override` | Delivers the selected running or default boot-entry result to the shared parser; invalid image or initramfs lines must yield an unsafe entry result. This is the inner per-entry adapter, not a second independent host probe. | `grubby --info=<image>` in `inspect_kernel_boot_entry.yml`. | Reached through `security-kernel-posture-validate-test.yml` and the outer mapping. |
| `security_patching_reboot_dnf_noop_probe_override` | Proves that an approved reboot is only a reboot follow-up: the approved advisories must have no pending DNF package transaction. Actionable work or ambiguous output blocks reboot approval. | Advisory-scoped `dnf --assumeno upgrade-minimal --security` in `validate_reboot_state.yml`. | `security-reboot-state-validate-test.yml` supplies no-op and still-actionable results. |
| `security_patching_reboot_kernel_candidate_probe_override` | Selects the newest installed UEK core package by RPM ordering as the proposed reboot target; missing or malformed candidate output must refuse selection. | `dnf repoquery --installed --latest-limit=1` in `resolve_reboot_kernel.yml`. | `security-reboot-kernel-selection-validate-test.yml` covers valid and invalid candidates. |
| `security_patching_reboot_kernel_owner_probe_override` | Proves the proposed target kernel image is owned by an installed UEK package before choosing it as a boot target. | `rpm -qf` for the selected image in `resolve_reboot_kernel.yml`. | `security-reboot-kernel-selection-validate-test.yml` covers valid and invalid ownership. |
| `security_patching_reboot_kernel_boot_entry_probe_override` | Proves the proposed target has an exact boot entry pointing to its image and an existing concrete initramfs before any default-boot change. | `grubby --info=<selected image>` in `resolve_reboot_kernel.yml`. | `security-reboot-kernel-selection-validate-test.yml` covers valid and invalid entries. |
| `security_patching_reboot_premutation_candidate_probe_override` | Re-queries the newest UEK immediately before changing the boot default; a newly installed or changed target since approval must stop the mutation. | `dnf repoquery --installed --latest-limit=1` in `revalidate_reboot_kernel.yml`. | `security-reboot-kernel-selection-validate-test.yml` exercises pre-mutation candidate drift. |
| `security_patching_reboot_premutation_owner_probe_override` | Rechecks that the selected kernel image still has the expected RPM owner immediately before boot mutation; ownership drift must stop the reboot path. | `rpm -qf` for the selected image in `revalidate_reboot_kernel.yml`. | `security-reboot-kernel-selection-validate-test.yml` exercises pre-mutation owner drift. |
| `security_patching_reboot_premutation_boot_entry_probe_override` | Rechecks the selected image's exact boot entry and initramfs before mutation; changed or missing boot evidence must stop the reboot path. | `grubby --info=<selected image>` in `revalidate_reboot_kernel.yml`. | `security-reboot-kernel-selection-validate-test.yml` exercises pre-mutation boot-entry drift. |

## Ansible playbooks

The Ansible CI job syntax-checks playbooks and runs Ansible lint. It also runs
the deployment path fixture with default and overridden settings, and the wallet
bootstrap failure and retry fixtures. Other local behavior results are recorded
below. Syntax and lint establish static coverage.
Live workflow runs are cited only where already recorded in this register or
the Phase 8 checkpoint.

| Playbook | Caller / purpose | Supported states, failure/recovery, validation, disposition | Disposition status |
|---|---|---| --- |
| `deploy/ansible/playbooks/controller-rollback.yml` | `deploy.yml`, `ci.yml` | The workflow selects the target from a published release manifest and verifies the registry digest. If the active Caddyfile uses `.media-tombstones`, the playbook requires that target digest in the approved pointer-first registry. Previous-image fields come from the installed controller metadata. The playbook installs `app.env` and the Quadlet, restarts the controller, and checks controller and Caddy health. A failed post-install health check can leave the rollback target installed. The `always` block removes staging files. Inspect the installed image identity, Quadlet and service state before retrying. CI syntax/lint and `scripts/test_release_workflow.py` cover the source contract. Retain controller-only rollback. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/deploy-admin-credentials-validate-test.yml` | `ci.yml` | Disposable local negative fixture omits current Vault coordinate and direct hash; imports real credential selector and expects failure via `rescue`. CI syntax/lint only; local behavior pass (see evidence note); retain credential fail-closed fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/deploy-path-contract-test.yml` | `ci.yml` | Loads deploy and cleanup role defaults and asserts that the environment, wallet, Caddy, and freeze-record paths share the deployment root. CI runs it with `/opt/autographs` and `opc`, then with a custom root and SSH user. An assertion failure blocks CI. Retain this fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/deploy.yml` | `deploy.yml`, `ci.yml` | Production runtime host waits for SSH then invokes `autographs_deploy` with privilege; role refuses unfrozen full cutover, while workflow health and unfreeze are separate. CI syntax/lint plus release workflow tests, no local host deploy; retain. | **Dispositioned** · Retain frozen deploy and ordered cutover · IAC-005 |
| `deploy/ansible/playbooks/publish-freeze-deploy-test.yml` | `ci.yml` | Disposable local real-Caddy fixture exercises freeze, role deployment and unfreeze against HTTP origins; must prove denied publishing and healthy static route, then remove fixture directory. The real-Caddy cases passed locally on 2026-11-28. The one stale workflow assertion passed after updating the test for shared release and rotation preflight and unfreeze; retain integration fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/publish-freeze-preflight.yml` | `deploy.yml`, `ci.yml` | Fresh VM and installed runtime are separate states; validates release/digest, reloads live 503 publish gate in place, verifies Caddy's installed quadlet is independent of the controller, audits old process and media before stop, persists freeze record. No preflight systemd rewrite or restart is needed after the production quadlet conversion. Failure leaves frozen old route or refuses cutover; local real-Caddy integration fixture passed on 2026-11-22, and Ansible syntax/lint passed; retain. | **Dispositioned** · Retain freeze and reload Caddy in place · IAC-005 |
| `deploy/ansible/playbooks/publish-freeze-render-test.yml` | `ci.yml` | Disposable copied Caddyfile renders both frozen and normal `publish_freeze.yml` states; asserts exact routes and restart notification. Local behavior passed on 2026-11-28 (20 tasks, zero failures); retain rendering fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/publish-freeze-role-reaudit-test.yml` | `ci.yml` | Local disposable origin imports production role reaudit tasks to verify frozen Caddy and static media contract; fixture guard rejects a nonlocal path. Local real-Caddy integration fixture passed on 2026-11-22, along with CI syntax/lint; retain role-boundary fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/publish-unfreeze.yml` | `deploy.yml`, `ci.yml` | Optional verify-only state checks frozen release and origin readiness; the single ordinary mutating invocation checks readiness before removing the Caddy gate after health. Failed unfreeze restores frozen Caddyfile and durable record; both modes and failure recovery passed the local real-Caddy integration fixture on 2026-11-22, along with CI syntax/lint; retain. | **Dispositioned** · Retain readiness checks and one production invocation · IAC-005 |
| `deploy/ansible/playbooks/rotate-runtime-secret.yml` | `deploy.yml`, `ci.yml` | Checks the installed release or proves a matching freeze record and stopped controller before Vault writes. It also starts the installed controller during credential-only cutover. The wallet transaction uses the separate wallet playbook below. Production rotation evidence is pending. | **Dispositioned** · Add the approved rotation runtime step |
| `deploy/ansible/playbooks/runtime-wallet-rotation.yml` | `deploy.yml`, `runtime-wallet-recovery.yml`, `ci.yml` | Deploy classifies, prepares, binds, verifies, and finishes the wallet transaction. Recovery checks transaction ownership and stops the controller before restore, then verifies Oracle and Caddy after restart. The playbook removes private staging in `always`. CI syntax/lint and `scripts/test_runtime_wallet_rotation.py` cover the playbook and helper at different levels. Live recovery remains unverified. Retain the transaction and recovery path. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/runtime-kernel-persistence-validate-test.yml` | `ci.yml` | Local fixture invokes production kernel image/owner/boot-entry and DNF exclusion tasks with good and bad probes; asserts scoped idempotent exclusion merge and rejects unsafe boot state. CI syntax/lint only; local behavior pass (see evidence note); retain kernel safety fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-create-issue-status-validate-test.yml` | `ci.yml` | Fixture mixes complete/degraded scans and fake GitHub outcomes; issue creation must refuse incomplete host evidence and unsafe kernel approval. CI syntax/lint only; local behavior pass (see evidence note); retain issue safety fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-finding-classification-validate-test.yml` | `ci.yml` | Fixture covers DNF-applicable, reboot and investigation classifications using probe overrides; wrong/missing metadata must not produce approval. CI syntax/lint only; local behavior pass (see evidence note); retain classification fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-kernel-posture-validate-test.yml` | `ci.yml` | Fixture uses failed default-kernel and missing boot-entry probes; should report unsafe posture without approving or configuring. CI syntax/lint only; local behavior pass (see evidence note); retain boot safety fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-patch-cleanup.yml` | `apply-security-updates.yml`, `ci.yml`, `reboot-security-runtime.yml` | Failure-only workflow imports `cleanup_failed_request` with issue/run context; removes stale approval label and comments bounded failure, including partial update paths. CI syntax/lint and production failure-path run evidence in checkpoint, no local GitHub mutation; retain. | **Dispositioned** · Retain failure cleanup in the accepted approval flow · IAC-006 |
| `deploy/ansible/playbooks/security-patch.yml` | `apply-security-updates.yml`, `ci.yml` | Approval play checks actor/label/metadata, all-host preflight rescans and classifies drift before DNF, then per-host advisory apply and issue result. Failed workflow calls cleanup; CI syntax/lint and production apply runs `43556618370`/`43630320143`; retain. | **Dispositioned** · Retain approved patch flow · IAC-006 |
| `deploy/ansible/playbooks/security-post-result-refresh-validate-test.yml` | `ci.yml` | Fake GitHub fixture forces partial-result issue refresh and inventory-only reconciliation failure; result must remain actionable and preserve current findings. CI syntax/lint only; local behavior pass (see evidence note); retain reporting fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-post-result-status-validate-test.yml` | `ci.yml` | Fixture mixes complete and degraded post-update host scans; result publication must fail before false success. CI syntax/lint only; local behavior pass (see evidence note); retain completeness fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-reboot-kernel-selection-validate-test.yml` | `ci.yml` | Fixture orders installed UEK RPMs and boot entries, selecting newest valid target; post-reboot cleanup guard must accept only verified target. CI syntax/lint only; local behavior pass (see evidence note); retain reboot selection fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-reboot-preflight-validate-test.yml` | `ci.yml` | Fixture combines recovered-clean and still-affected targets plus action reclassification; aggregate preflight must reconcile or refuse reboot rather than mutate. CI syntax/lint only; local behavior pass (see evidence note); retain preflight fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-reboot-result-validate-test.yml` | `ci.yml` | Fake GitHub fixture forces result refresh after reboot drift and inventory-only reconciliation; remaining findings must stay actionable. CI syntax/lint only; local behavior pass (see evidence note); retain reporting fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-reboot-state-validate-test.yml` | `ci.yml` | Fixture checks matching advisory state, DNF no-op, and nonkernel finding rejection before reboot mutation. CI syntax/lint only; local behavior pass (see evidence note); retain state/drift fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-reboot.yml` | `ci.yml`, `reboot-security-runtime.yml` | Approval and host scope precede scan, aggregate preflight and UEK boot mutation; post-reboot health precedes old-kernel cleanup and issue result. Failure workflow clears label; CI syntax/lint plus successful production reboot run `43631340188`; retain. | **Dispositioned** · Retain approved reboot flow · IAC-006 |
| `deploy/ansible/playbooks/security-report-render-test.yml` | `ci.yml` | Fixture renders clean, finding and unsafe-kernel issue bodies; unsafe status must stay unapproved and body bounded. Local behavior passed on 2026-11-28 (20 tasks, zero failures); retain report fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-request-metadata-validate-test.yml` | `ci.yml` | Fixture imports scanner issue metadata extractor and requires one valid metadata block; malformed/multiple blocks must fail approval parsing. CI syntax/lint only; local behavior pass (see evidence note); retain metadata fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-scan.yml` | `weekly-security-scan.yml`, `ci.yml` | Runner OpenSCAP scan collects every runtime host then publishes or closes one scanner issue; incomplete scan blocks actionable issue. CI syntax/lint plus successful production scan `43932933877`; retain. | **Dispositioned** · Retain production scan flow · IAC-006 |
| `deploy/ansible/playbooks/security-target-scope-validate-test.yml` | `ci.yml` | Fixture supplies missing, empty and mismatched host groups; issue publication/approval must fail before mutation. CI syntax/lint only; local behavior pass (see evidence note); retain scope fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/security-update-reconciliation-validate-test.yml` | `ci.yml` | Fixture combines clean and affected update targets and fake GitHub failure; aggregate request must reconcile authoritative findings without mutating a clean host. CI syntax/lint only; local behavior pass (see evidence note); retain reconciliation fixture. | **Proposed · owner review pending** |
| `deploy/ansible/playbooks/system-cleanup.yml` | `image-cleanup.yml`, `ci.yml` | Image cleanup workflow invokes `autographs_system_cleanup` on runtime with dry-run or prune mode; role protects active/previous images and reports removable set. CI syntax/lint and image-cleanup script tests, no live deletion evidence here; retain. | **Dispositioned** · Retain cleanup with shared preview setting · owner decision |

## Ansible roles, task files, and handlers

Every row below is covered by CI Ansible syntax/lint. That is parse/style
coverage only. Named validation playbooks and local Python tests provide
behavior fixtures; their 2026-11-20 local run results are recorded below. Other
playbooks retain syntax-only evidence until exercised. Production scan/apply/reboot
run IDs in the Phase 8 checkpoint are live evidence for those paths only.

| Element | Caller / owner | Supported states, failure/recovery, validation, disposition | Disposition status |
|---|---|---| --- |
| role `autographs_deploy` | Playbook imports / production runtime or maintenance | `deploy.yml` invokes this root-privileged role after freeze preflight; full cutover requires `publish_frozen=true` and `explicit_cutover=true`. Missing release/digest record or live old publisher blocks routing; `publish-unfreeze.yml` owns reopening. Freeze deploy fixture and release workflow tests exist; retain. | **Dispositioned** · Retain freeze and cutover contract · IAC-005 |
| task file `tasks/admin_credentials.yml` | `autographs_deploy` | Role resolves Vault secret ID, supplied hash or existing hash without logging; refuses missing admin credential before deployed route starts. `deploy-admin-credentials-validate-test.yml` checks negative path when executed; retain. | **Proposed · owner review pending** |
| task file `tasks/controller_health_at_origin.yml` | `autographs_deploy` | Imported by `publish-unfreeze.yml` and `rotate-runtime-secret.yml`. Requests health directly through the local Caddy origin and requires the expected release version and source revision before unfreeze or rotation resume continues. A failed request or metadata mismatch fails the task. `scripts/test_release_workflow.py` checks both callers and the source contract. Retain the shared check. | **Proposed · owner review pending** |
| task file `tasks/assert_kernel_images.yml` | `autographs_deploy` | `kernel_persistence.yml` and pre-removal revalidation require running/default UEK images to be regular files; missing images block RHCK removal. `runtime-kernel-persistence-validate-test.yml` fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/assert_kernel_ownership.yml` | `autographs_deploy` | `kernel_persistence.yml` and pre-removal revalidation require installed UEK RPM ownership of both boot images; failed `rpm -qf` blocks RHCK removal. Kernel persistence fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/derive_dnf_exclusions.yml` | `autographs_deploy` | Kernel role merges existing DNF main excludes with managed RHCK packages, preserving unrelated entries; malformed/duplicate merge fails fixture assertions before writing. Kernel persistence fixture covers idempotence; retain. | **Proposed · owner review pending** |
| task file `tasks/kernel_persistence.yml` | `autographs_deploy` | Production deploy verifies running/default UEK boot entries, image ownership and initramfs before removing RHCK; then merges DNF excludes and masks crash services. Failed proof leaves packages untouched; kernel persistence fixture covers safe and unsafe states; retain. | **Proposed · owner review pending** |
| task file `tasks/main.yml` | `autographs_deploy` | Full role checks frozen release/digest and stopped old process/container before package, secret, quadlet and Caddy mutations; explicit cutover suppresses handlers until workflow health/unfreeze. Freeze deploy/reaudit fixtures and release workflow tests; retain. | **Proposed · owner review pending** |
| task file `tasks/publish_freeze.yml` | `autographs_deploy` | Role copies exact publish status/full/incremental routes into Caddyfile when frozen; unfreeze removes them only with `allow_unfreeze=true`. Missing unique proxy insertion point blocks edit; `publish-freeze-render-test.yml` tests both states; retain. | **Dispositioned** · Retain freeze and cutover contract · IAC-005 |
| task file `tasks/revalidate_uek_boot_state.yml` | `autographs_deploy` | Immediately before RHCK removal, role rechecks running/default UEK identity, image files, RPM owner and exact boot entries; drift aborts removal. Kernel persistence fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/validate_kernel_boot_entry.yml` | `autographs_deploy` | Looped running/default UEK task validates exact grubby entry, kernel image and concrete initramfs components; fixture probe override exercises missing/incomplete entry. Kernel persistence fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/wallet.yml` | `autographs_deploy` and `rotate-runtime-secret.yml` | Stages the complete Oracle wallet with restricted permissions and normalized network configuration, then atomically replaces the live directory. Verified wallets are preserved on ordinary deployments. A guarded same-release retry can replace a pending first wallet. | **Dispositioned** · Share the wallet installation tasks |
| handler `Reload systemd` | `deploy/ansible/roles/autographs_deploy/handlers/main.yml` | Notified by kernel/coredump or service files; runs only when `explicit_cutover=false`. During full cutover, workflow owns ordered reload after freeze; suppression avoids premature service changes. Source condition plus freeze deploy fixture; retain. | **Proposed · owner review pending** |
| handler `Restart controller container` | `deploy/ansible/roles/autographs_deploy/handlers/main.yml` | Notified by controller quadlet/env changes; suppressed when `explicit_cutover=true` so workflow controls replacement and health gate. In ordinary role mode it restarts service; source condition and freeze deploy fixture; retain. | **Proposed · owner review pending** |
| handler `Restart Caddy container` | `deploy/ansible/roles/autographs_deploy/handlers/main.yml` | Notified by Caddyfile/quadlet and freeze task; suppressed during explicit cutover to preserve live frozen route until workflow switch. Non-cutover mode restarts; render/role reaudit fixtures; retain. | **Proposed · owner review pending** |
| role `autographs_system_cleanup` | Playbook imports / production runtime or maintenance | `system-cleanup.yml` invokes root-privileged cleanup with retain count, protected tags and dry-run flag; dry run reports candidates, live mode prunes only unprotected images. Missing active image metadata aborts; image-cleanup tests and syntax/lint; retain. | **Dispositioned** · Retain local cleanup with preview override · owner decision |
| task file `tasks/main.yml` | `autographs_system_cleanup` | Reads active and previous controller image IDs and protected tags, retains configured newest count, reports removable images in dry-run, prunes only in live mode. Missing active metadata fails before removal; image-cleanup script tests; retain. | **Dispositioned** · Retain local cleanup with preview override · owner decision |
| role `security_patching` | Playbook imports / production runtime or maintenance | No role `main.yml`; scan, patch, reboot and failure-cleanup playbooks import separate task files. Approval actor/label, exact host/advisory drift and full post-action reporting guard mutation; failure cleanup clears stale approval. Security fixtures and production run IDs cover selected paths; retain. | **Dispositioned** · Retain production patching flow · IAC-006 |
| task file `tasks/classify_findings.yml` | `security_patching` | Scanner maps parsed OVAL findings to DNF update, reboot or investigation using bounded DNF probe and package family eligibility; absent metadata or probe failure must not approve. `security-finding-classification-validate-test.yml`; retain. | **Proposed · owner review pending** |
| task file `tasks/classify_reboot_request.yml` | `security_patching` | Reboot preflight compares every live host with approved scope, clean/reclassified/drifted and operationally unsafe states; rejects aggregate mutation if any target fails. Reboot preflight fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/classify_update_request.yml` | `security_patching` | Update preflight compares live target scope and current findings; clean hosts enter reconciliation instead of DNF mutation, drifted hosts block. Update reconciliation fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/cleanup_failed_request.yml` | `security_patching` | Failure playbook uses issue/run context, bounds diagnostics, removes approval label and comments failure. Missing issue context aborts cleanup and must surface workflow failure; failure-path production records in checkpoint and request fixtures; retain. | **Proposed · owner review pending** |
| task file `tasks/create_issue.yml` | `security_patching` | Scanner publisher validates target group and complete host scan before create/update/close; stale approval is removed on changed findings and unsafe posture remains investigation. Issue-status and target-scope fixtures; retain. | **Proposed · owner review pending** |
| task file `tasks/extract_issue_metadata.yml` | `security_patching` | Approval parser requires exactly one scanner metadata block and parses structured fields; missing/duplicate/malformed metadata fails before patch/reboot. Request metadata fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/inspect_kernel_boot_entry.yml` | `security_patching` | Kernel posture helper reads exact grubby entry, image and concrete initramfs; records unsafe facts instead of silently approving. Kernel posture fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/kernel_posture.yml` | `security_patching` | Scanner inventories RHCK/UEK packages, running/default kernels and boot entries; unsafe/missing probe facts are reportable but unapproved. Kernel posture and report-render fixtures; retain. | **Proposed · owner review pending** |
| task file `tasks/patch.yml` | `security_patching` | Per-host path applies only still-approved advisory IDs after fresh scan; clean/reconciled host does no DNF, DNF no-op with remaining OpenSCAP findings fails. Re-scan records post-state; update reconciliation fixture and production apply runs; retain. | **Proposed · owner review pending** |
| task file `tasks/post_reboot_result.yml` | `security_patching` | All-host result requires complete post-reboot scans, refreshes authoritative issue with remaining findings/action and comments result; partial data cannot close issue. Reboot result fixture and production reboot run; retain. | **Proposed · owner review pending** |
| task file `tasks/post_result.yml` | `security_patching` | All-host update result requires complete post-update scans, refreshes issue and removes stale approval when findings change; partial data fails rather than reporting success. Post-result status/refresh fixtures; retain. | **Proposed · owner review pending** |
| task file `tasks/reboot_cleanup.yml` | `security_patching` | Revalidates newest UEK immediately before boot mutation, sets default, reboots, checks services/public/admin health, then removes old installonly kernels. Failed proof or health skips cleanup and preserves failure context; reboot kernel/result fixtures and production reboot run; retain. | **Proposed · owner review pending** |
| task file `tasks/resolve_reboot_kernel.yml` | `security_patching` | Preflight selects RPM-newest installed UEK with complete kernel image, ownership, boot entry and initramfs; incomplete candidate fails reboot approval. Kernel-selection fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/revalidate_reboot_kernel.yml` | `security_patching` | Before setting default, re-queries selected UEK and compares package, owner and boot entry with preflight; drift refuses reboot and records context. Kernel-selection fixture; retain. | **Proposed · owner review pending** |
| task file `tasks/scan.yml` | `security_patching` | Runner verifies `oscap-ssh`, downloads Oracle Linux OVAL, scans host via SSH, parses findings, then imports kernel posture/classification. Tool/download/parse failure leaves scan incomplete and issue publisher refuses approval; production scan run `43932933877`; retain. | **Proposed · owner review pending** |
| task file `tasks/validate_post_reboot_kernel.yml` | `security_patching` | Requires running kernel equals verified selected default UEK with files and installed ownership before installonly removal; writes bounded failure context on mismatch. Reboot result/kernel-selection fixtures; retain. | **Proposed · owner review pending** |
| task file `tasks/validate_reboot_state.yml` | `security_patching` | Compares approved advisory set to current scan, rejects action reclassification and non-kernel families, checks DNF no-op (production true, fixture override supported), selects UEK target; failed gate prevents reboot. Reboot-state/preflight fixtures; retain. | **Dispositioned** · Retain DNF no-op validation and fixture override · IAC-006 |
| task file `tasks/validate_request.yml` | `security_patching` | Requires issue number, allowlisted actor, scanner-created issue, approval label, parsed metadata, target scope before accepting patch/reboot request. Missing/forged inputs fail before mutation; request metadata/target-scope fixtures and production drift run; retain. | **Proposed · owner review pending** |
| task file `tasks/validate_target_scope.yml` | `security_patching` | Requires configured nonempty runtime inventory group and exact approved-host match; missing/extra host fails publication or apply. Target-scope fixture; retain. | **Proposed · owner review pending** |

### Shared playbook tasks

| Task file | Caller | Failure behavior, coverage, disposition | Disposition status |
|---|---|---|---|
| `deploy/ansible/playbooks/tasks/collect-ghcr-runtime-images.yml` | `system-cleanup.yml` when `autographs_ghcr_collect_runtime_images=true` | Requires one runtime host and runner temp storage, reads the running and configured controller image references, and writes the snapshot on the runner. Rescue reports unavailable inventory. The workflow and cleanup script require a valid current-attempt snapshot before deleting GHCR images. `scripts/test_cleanup_ghcr_images.py` covers snapshot wiring and refusal on missing or invalid evidence. Retain the shared task. | **Proposed · owner review pending** |

## Local behavior evidence (2026-11-20)

The command below passed 62 tests:

```bash
python3 -m unittest scripts/test_release_workflow.py scripts/test_security_patching_create_issue_tasks.py scripts/test_cleanup_ghcr_images.py
```

All 14
`deploy/ansible/playbooks/*validate-test.yml` fixtures passed locally outside
the sandbox: 13 with `-i localhost,`; the target-scope fixture required its
declared `-i deploy/ansible/test-fixtures/security-target-scope-inventory.yml`
and passed with that inventory. This is local fixture evidence only. CI
syntax-checks the validation playbooks and runs Ansible lint; it does not
execute them, and these local runs do not exercise production deploy, DNS,
reboot, or package mutation.

`terraform -chdir=infra/terraform validate`, repository hygiene validation,
and `ansible-lint deploy/ansible/` passed on 2026-11-20. Terraform formatting
passed for all 37 tracked `.tf` and `.tfvars` files. The literal recursive
format check also inspected an ignored operator-local
`infra/terraform/tenancy/environments/prod/terraform.tfvars` and reported that
file as unformatted; it was not changed because it is outside the committed
review surface and may contain private production inputs.

## Local behavior evidence (2026-11-28)

| Fixture playbook | Local result |
|---|---|
| `publish-freeze-deploy-test.yml` | The wrapper ran the 23-test Python suite against a disposable Caddy container. The initial run passed 22 tests, including the real-Caddy cases. The failing assertion still expected the old release-only workflow condition. The corrected assertion passed on targeted rerun and now checks the shared release and credential-only cutover. |
| `publish-freeze-render-test.yml` | Ran separately with a disposable Caddyfile. All 20 tasks passed. The fixture verified both frozen and restored routes and the restart notification. |
| `security-report-render-test.yml` | All 20 tasks passed. The fixture checked clean, finding, and unsafe-kernel reports, including refusal to approve unsafe recovery. |
