---
quick_id: 261203-bco
status: needs_review
---

# PR #391 rotation review fixes

CR-01 scopes the receipt key to the protected production environment. CR-02
requires Oracle connectivity with the candidate before freezing and with the
installed wallet before unfreezing. The stopped-controller Vault write has a
protected previous wallet and original-run recovery record. WR-01 shares the
merge-time approval decision across deploy and retry. WR-02 queues both
production locks without replacing pending runs.

Local automation, repository hygiene, Rust formatting, workflow shell syntax,
and playbook YAML checks passed. Production credential changes and hosted queue
behavior require operational verification.

The second review found a backup-reconstruction regression, an ordinary deploy
path that could overwrite an existing wallet, merge-time timestamp ambiguity,
and a reboot concurrency gap. The follow-up retains the original wallet pair
through completion, refuses a new backup after Vault advances, preserves
ordinary deploy wallets, stops on ambiguous merge timestamps, and serializes
approved reboots with credential changes.

The production queue is validated by workflow contract tests. Actionlint's
known unsupported queue-key diagnostic is filtered while other workflow checks
remain enabled.

Round 3 found two Critical wallet retry issues. The
[convergence reassessment](261203-bco-CONVERGENCE.md) records the hold and the
requirements for a reviewed transaction design.
