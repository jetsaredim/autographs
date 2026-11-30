---
quick_id: 261129-svl
status: complete
---

# OCI deploy API signing-key rotation extraction

Extracted the OCI signing workflow and local rotation helper from PR #375. The legacy signer remains usable during adoption. Security maintenance and controller rollback retain the configured VM IP fallback. The candidate verification workflow is manual and checks Terraform state, a refresh-only plan, and Vault access.

Local automation tests, actionlint, Terraform formatting and version alignment, and repository hygiene passed. Live key enrollment, promotion, and retirement require a separate operator rotation.
