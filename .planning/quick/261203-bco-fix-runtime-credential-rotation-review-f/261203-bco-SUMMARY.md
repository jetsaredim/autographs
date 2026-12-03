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
