---
quick_id: 261129-ucm
status: complete
---

# PR #375 rebase after the OCI signing-key split

The rebased Phase 8 branch includes PR #389 at `6530e3e`. The signer implementation, maintenance workflows, and bootstrap approval path match main. The remaining Vault drift check uses the protected production signer with a trusted main checkout. Approval resolution still uses only GitHub metadata.

Local automation, workflow lint, Terraform formatting and mocked Vault/ADB checks, repository hygiene, and Ansible syntax were included in the rebase verification.
