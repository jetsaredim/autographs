---
status: complete
---

# Production `opc` SSH key recovery

Implementation commit `1f648e9` adds a main-only, repository-owner-only manual workflow. It uses the deployment SSH credential and an operator-supplied trusted Ed25519 host key to connect to the Terraform-resolved runtime. The workflow accepts only the RSA public key with fingerprint `SHA256:ntTf7joPhCvqRf7f8yBPG7sY1Kh9wqQ5iM+GlRmZ0o4`.

Local checks passed for workflow parsing, Bash syntax, repository hygiene, input rejection, byte-preserving append, duplicate prevention, restricted-key preservation, and creation of a missing file with mode `0600`. The production run is pending. The local GitHub CLI reported an invalid token during the publishing preflight.
