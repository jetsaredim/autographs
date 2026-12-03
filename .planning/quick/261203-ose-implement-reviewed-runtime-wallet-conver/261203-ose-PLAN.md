# Implement the PR 391 wallet convergence contract

Implements the requirements in the [convergence reassessment](../261203-bco-fix-runtime-credential-rotation-review-f/261203-bco-CONVERGENCE.md).
The [assumptions](261203-ose-ASSUMPTIONS.md) require independent review before
runtime implementation starts.

## Completed cutover

1. Extend the VM wallet state with release source and validated runtime
   identity. Record a run-scoped completion receipt only inside the existing
   explicit unfreeze after the final Caddy, origin, and publication postchecks
   and the workflow's Oracle proof. Bind the receipt to the run, prior and
   applied Vault version, exact release/source/controller digest and the
   matching freeze. Keep that small receipt independent of backup cleanup.
2. At original-run retry, classify wallet state before Terraform or the
   controller stop. Require the Vault verifier to confirm the same applied
   version and require the VM to confirm the receipt, installed identity,
   and the two reopened Caddy routes. Use the saved verified manifest. If
   the receipt exists but its matching freeze has not been removed, reconcile
   only that record after proving the route and receipt. A conflicting freeze,
   live runtime or Vault version aborts without mutation.
3. Once classified complete, skip Terraform, candidate staging, wallet bind,
   stop/start, Vault writes, install, and unfreeze. Validate release readiness
   from the terminal proof, then resume GitHub status and release publication
   and idempotent backup cleanup. In the status writer's fresh-main loop,
   compare both latest repository release and deployed runtime mapping.
   An already published exact target with newer bookkeeping can take only
   cleanup, and a stale draft cannot overwrite a later release or rollback
   mapping. If no terminal receipt exists after a
   Vault write, require the original bound freeze and prove it remains active
   before entering rerun preflight. Treat partial unfreeze as a distinct
   state and fail closed before producing a second freeze if it cannot be
   reconciled. Recovery is available only for the active, matching freeze.
4. Cover interrupted unfreeze and bookkeeping, later successful public
   publication, stale release/Vault identity, and interrupted cleanup in local
   host fixtures and workflow contract tests. Exercise interruption immediately
   after gate removal, after receipt creation and before freeze cleanup, and
   after GitHub Release publication and before backup cleanup. Request intake
   admits an already published release only for original-run rotation replay.
   That path requires terminal proof and may only reconcile bookkeeping and
   cleanup.

| Replayed VM state | Decision before production mutation |
| --- | --- |
| No completion receipt, matching active freeze, both managed frozen responses | Resume the owned frozen cutover. Authenticate the original run and preserve the previous pair. |
| Matching receipt, authenticated reopened responses, freeze absent | Retry GitHub bookkeeping and cleanup only. |
| Matching receipt, authenticated reopened responses, matching leftover freeze | Remove only the matching leftover control record, then retry GitHub bookkeeping and cleanup. |
| Reopened or mixed responses without a complete receipt, or receipt with unexpected or re-frozen routes | Stop before generic freeze or controller stop. Preserve evidence and previous pair. Document supervised reconciliation. |

## Initial wallet

1. The wallet role creates a private pending bootstrap record before
   installing the first archive on a proven fresh freeze. Bind it to release
   tag, source, controller digest, and the expected ADB configuration. Carry
   the record through a failed initial startup.
2. Existing wallet paths require the established-preservation branch unless
   the pending record matches a guarded manual retry and the active freeze.
   Validate the pending record read-only against the ADB resource identity
   in Terraform state and the selected release. Recognize the matching bootstrap freeze before the ordinary established
   runtime inspection. With a pending first startup, Caddy must be inactive
   or prove its managed freeze responses, and the controller must be stopped
   and absent from the running container inventory before reusing that
   original authoritative freeze. The corrected same-password archive may replace only that pending
   initial wallet. Oracle startup verification marks it established before
   reopening publication. A role variable rename fixes the two Ansible lint
   errors.
3. Exercise an initial install followed by failure, a corrected-archive retry,
   and a later normal release that preserves the verified wallet. Keep release,
   wallet, workflow, and Ansible checks as acceptance criteria. Do not run
   live rotations or mutate repository secret configuration.
