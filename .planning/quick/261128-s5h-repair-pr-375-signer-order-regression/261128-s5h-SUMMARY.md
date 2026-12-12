---
quick_id: 261128-s5h
status: complete
---

# PR #375 signer-order fix and WR-02 review

Commit `c2afdb5` checks that the OCI signer loads before Terraform initializes the Vault drift backend. All 164 tests from the Workflow checks automation step passed locally.

WR-02 remains open. Read the latest `main` ledger within `deploy-production` and retain the ledger entries, the running controller image, and the VM's configured current and previous images. Rollback writes `app.env` before updating the Quadlet and restarting the controller. A selector replay showed that protecting two runtime references still exposed the third to deletion when the ledger was stale. Verify the exact GHCR manifest identities and retain the image indexes and their children as applicable. Missing or ambiguous evidence must produce zero GHCR DELETE calls. Report that any inventory produced in this case is unverified.
