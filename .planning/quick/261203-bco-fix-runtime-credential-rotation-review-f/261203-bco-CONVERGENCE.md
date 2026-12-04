---
pr: 391
review_round: 3
reviewed_head: 7137cfa57263562b9d4e5f6086835db899e694d5
status: ready_to_resume
reviewed_assumptions: ../261203-ose-implement-reviewed-runtime-wallet-conver/261203-ose-ASSUMPTIONS-REVIEW.md
reviewed_implementation_plan: ../261203-ose-implement-reviewed-runtime-wallet-conver/261203-ose-PLAN-REVIEW.md
---

# PR 391 runtime credential rotation reassessment

The third GSD review found an incomplete fix in the wallet and release retry
contract and a regression in fresh deployment recovery. The branch remains
open for review. No further implementation round
starts until revised assumptions and a coherent implementation plan have both
been reviewed and referenced here.

[Round 3 review on the implementation head](https://github.com/jetsaredim/autographs/pull/391#pullrequestreview-6170959992)

## Finding lineage

- CR-01. The key now belongs to the protected production environment contract.
  The resolver consumes only GitHub metadata. The code does not change GitHub
  secret settings. [Round 1](https://github.com/jetsaredim/autographs/pull/391#discussion_r4781018236)
- CR-02. The initial fix added Oracle identity checks and prior-pair recovery.
  Round 2 found a backup reconstruction regression and a sibling path that
  could overwrite wallets during ordinary deployments. The fixes retained the
  original backup through release publication, refused to reconstruct it after
  Vault advanced, and restricted installation to an empty wallet path or a
  verified candidate. Round 3 found that retry still reenters the production
  cutover after unfreeze, an incomplete fix of the backup/retry issue. It also
  found that restricting the ordinary installer to empty directories prevents
  correction of an initial wallet that never passed startup, a fix regression.
  [Original finding](https://github.com/jetsaredim/autographs/pull/391#discussion_r4781018244)
  [Backup regression](https://github.com/jetsaredim/autographs/pull/391#discussion_r4785403443)
  [Installer sibling path](https://github.com/jetsaredim/autographs/pull/391#discussion_r4785403454)
- WR-01. A shared merge-time decision replaced mutable current label state.
  Round 2 found one-second timestamp ambiguity. Both consumers now reject tied
  events and the resolver requires the receipt to predate the merge.
  [Original finding](https://github.com/jetsaredim/autographs/pull/391#discussion_r4781018246)
  [Timestamp finding](https://github.com/jetsaredim/autographs/pull/391#discussion_r4785403470)
- WR-02. Production workflows use the bounded GitHub queue. An independent
  round 2 finding added the shared deployment lock to approved security reboots.
  [Queue](https://github.com/jetsaredim/autographs/pull/391#discussion_r4781018249)
  [Reboot](https://github.com/jetsaredim/autographs/pull/391#discussion_r4785406097)

## Resume evidence

The GSD reviewer independently approved the [revised assumptions](../261203-ose-implement-reviewed-runtime-wallet-conver/261203-ose-ASSUMPTIONS-REVIEW.md)
and the [revised implementation plan](../261203-ose-implement-reviewed-runtime-wallet-conver/261203-ose-PLAN-REVIEW.md).
The reviewed plan resolves both Round 3 findings as one recovery contract.

## Shared invariants

- While an approved cutover is open, the receipt, Vault version and owner run,
  VM wallet and previous pair, stopped-controller evidence, and active freeze
  must identify the same transaction before mutation. An unrelated runtime or
  newer credential cannot be rolled back by an old run.
- Once the runtime has passed Oracle and origin checks and publication is
  reopened, release bookkeeping can retry without freezing, restarting,
  reinstalling, rewriting Vault, or comparing a historical publication
  snapshot with the current pointer. A later publish is expected behavior.
- Release publication needs durable proof for its exact source, image digest,
  runtime cutover and publication transition. Temporary workflow outputs and
  current service health are insufficient across interrupted attempts.
- A wallet only becomes established after verified startup. An approved
  first-deployment retry may replace a never-verified initial wallet with a
  corrected archive for the same ADB and matching Vault password. An ordinary
  retry must preserve an already established wallet.

## Producers, consumers, and mutation boundaries

| Surface | Contract to reconcile |
| --- | --- |
| `runtime-secret-rotation.yml`, `resolve_runtime_secret_approval.py`, `sync_runtime_vault_secrets.py` | Produce and resolve the reviewed candidate, original run identity, prior version and exact applied Vault version. Retain guarded same-run replay and explicit restore. |
| `deploy.yml` request, release manifest and wallet preparation steps | Classify a retry before Terraform or production freeze. Verify immutable manifest, merge, Vault and runtime identity before reusing any earlier result. |
| `publish-freeze-preflight.yml`, `rotate-runtime-secret.yml`, and the deploy role | Own the publication snapshot and stopped-controller proof for a still-open cutover. Their outputs are only admissible while the corresponding freeze is active. |
| `runtime-wallet-rotation.yml`, `runtime_wallet_rotation.py`, and `wallet.yml` | Own candidate proof, the protected previous pair, freeze binding, guarded operator restoration and backup cleanup. |
| Fresh VM freeze, initial wallet installation, first runtime readiness, and manual release retry | Distinguish a pending first installation from an established wallet using durable readiness evidence. Decide how to recognize existing healthy deployments before applying the new contract. |
| `publish-unfreeze.yml` and its origin checks | Own the transition from validated frozen runtime to resumed publishing. The transition needs durable completion evidence recoverable if the runner disappears. |
| `deploy.yml` completion gate, production-status writer, and GitHub Release publish step | Consume durable cutover evidence for bookkeeping retries. Reject stale releases and preserve completed outcomes idempotently. |
| `runtime-wallet-recovery.yml` and the shared deployment and reboot locks | Read the same transaction state and permit restore only for an active, matching frozen cutover. |
| Workflow, Vault, host-wallet, and publish-freeze fixture tests | Exercise retries end to end, including transitions between separate SSH and workflow steps and publication advancing after unfreeze. |

## Assumption audit

- **Invalid:** A failed release job implies that the runtime is still frozen.
  GitHub status and release publication occur after unfreeze.
- **Invalid:** A publication fingerprint taken before unfreeze remains current
  until GitHub release bookkeeping succeeds. The operator can publish as soon
  as Caddy reopens the route.
- **Incomplete:** Retaining the previous wallet longer preserves restoration
  bytes. It does not make it safe to replay a production cutover after the
  runtime has already recovered and served new publication.
- **Invalid:** A nonempty, structurally valid wallet directory proves
  initialization. The first Oracle startup can fail after installation.
- **Verify in the revised plan:** Whether a durable completion record can be
  made part of the existing unfreeze transition, including interrupted final
  checks or deletion of the active freeze record. Record ordering, atomicity
  and reconciliation behavior before selecting the data format.

## Failure matrix

| Interruption or drift | Required retry behavior |
| --- | --- |
| Cancel before production freeze or Vault mutation | Revalidate original approval and current pair. Reuse an owned preparation record or start from the proven prior version. |
| Freeze or candidate preparation fails | Refuse the Vault write. Permit retry only against the matching active freeze or a proven unstarted transaction. |
| Vault writes, then wallet install or Oracle startup fails | Resume the matching transaction once or allow owner-triggered restoration of the exact prior pair. Keep publication frozen. |
| Unfreeze begins and the runner is interrupted | Reconcile the durable transition against actual Caddy and active freeze state. Refuse to guess when evidence is missing. |
| Unfreeze succeeds, status commit or release publish fails | Verify the durable completion against Vault, the live release identity and the saved manifest. Retry only the remaining GitHub bookkeeping without reopening cutover. |
| A publish advances pointer or history after unfreeze | Accept normal publication progress for bookkeeping-only retry. Never bind a second freeze to the old publication snapshot. |
| A later run changes the credential or deployed release | Refuse stale actions, including restoring the old pair or overwriting a newer production status. |
| Bookkeeping succeeds but previous-wallet cleanup fails | Retry cleanup using ownership and completion proof. Keep release and runtime state intact. |
| First deployment installs a complete wallet but Oracle startup fails | Permit replacing only the never-verified initial installation through the authorized frozen bootstrap retry. Verify Oracle startup before recording it as established. |
| An ordinary release supplies changed wallet bytes with an unchanged password | Preserve the established live wallet and require the approved rotation path for replacement. |

## Revised plan requirements

1. Define a durable transaction record that identifies the original run,
   approved credential and Vault version, protected prior pair, candidate
   database identity, release source and controller digest, and whether the
   matching freeze is active or publication is proven reopened. Store only
   metadata in the record.
2. Specify the publisher and unfreeze write order and how to reconcile an
   interrupted transition. Retain the existing Caddy, media and Oracle
   readiness evidence.
3. Choose the retry path before Terraform, controller stop, and any Vault or
   wallet write. Route completed cutovers to bookkeeping or cleanup only.
   Safely reject a bypass request with missing or contradictory proof.
4. Make release status, GitHub Release publication, manual retry, operator
   wallet recovery, and backup retention consume the same transaction contract.
   Define handling for already-published releases, superseded Vault and runtime
   identities, and a replay following a successful explicit restoration.
5. Add a fixture that actually advances the public pointer after unfreeze and
   verifies that retry neither freezes publication nor stops the controller.
   Cover failures around the durable completion write, release status commit,
   release publication, and backup cleanup.
6. Define trusted first-wallet acceptance evidence and compatibility with
   already-running deployments. Test a structurally valid wrong initial wallet,
   a corrected-archive retry with the same password, and preservation of a
   verified wallet on later releases. Include the role lint failure in CI
   acceptance. The registered role variables `autographs_existing_wallet` and
   `autographs_installed_wallet_file` need the `autographs_deploy_` prefix.
   [Ansible CI](https://github.com/jetsaredim/autographs/actions/runs/47118193404/job/144294891929)

## Resume criteria

- Revise the assumptions and implementation plan against every row in the
  failure matrix. Review both with explicit agreement on the unfreeze boundary,
  restore limits, and stale release protections.
- Record references to the reviewed assumptions and reviewed plan in this
  artifact, together with the PR review evidence, before moving the status to
  `ready_to_resume`. A status-only edit is invalid.
- Implement the reviewed transaction contract in one coherent change. Retain
  the original review lineage and verify with known-good fixtures before any
  live credential operation.
