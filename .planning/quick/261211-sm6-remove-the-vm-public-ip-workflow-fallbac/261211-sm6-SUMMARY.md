---
status: complete
---

# Require the Terraform runtime address in workflows

The shared resolver now requires the production Terraform output. Releases
use the post-apply address for freeze and deploy. Security maintenance,
cleanup, rollback, and credential rotation use the shared state lookup.

All 201 repository automation tests passed. The resolver regression test
covers missing signer, backend failure, missing and empty output, and
successful resolution. Repository hygiene and Terraform version alignment
also passed.

Production evidence remains part of the normal release verification.
