# IaC operational review: open items

Status: owner disposition pending for P8-POSTURE-006 and Plan 08-08 Task 5.
The [IaC evidence register](iac-operational-review-findings.md) preserves
shared decisions and production plans. Follow each PR for the remaining
review decisions.

## Decisions for owner review

| Item | Proposed disposition | What to decide | Evidence |
|---|---|---|---|
| Deploy API signing key | PR #389 merged the local helper and verification workflow. Both rotating slots use the main-only production environment. | Confirm the existing registration with a tenancy admin session and exercise live rotation. | [Signing key](iac-operational-review-findings.md#deploy-api-signing-key) and [rotation workflow](iac-operational-review-findings.md#deploy-signing-key-rotation-with-one-primary-secret). |
| Ansible playbooks, roles, switches, and fixtures | Review the proposed dispositions. | Start with controller rollback and Oracle wallet recovery. | [PR #395](https://github.com/jetsaredim/autographs/pull/395) |
| GitHub workflows and local actions | Review the remaining workflow and action entries. | Assess triggers, approvals, production operations, and failure reporting. | [PR #375 workflow inventory](iac-operational-review-findings.md#github-workflows-and-local-actions) |

## Evidence to finish after disposition

| Item | Current state | Next step |
|---|---|---|
| Final Phase 8 closeout | `AGENTS.md` and `SECURITY.md` exist; private vulnerability reporting is enabled. | Recheck current-state guidance and the reporting link, then write `08-08-SUMMARY.md` and update Phase 8 state/requirement status. [Checkpoint](../.planning/phases/08-admin-media-review-and-operational-posture/08-08-CHECKPOINT.md). |
