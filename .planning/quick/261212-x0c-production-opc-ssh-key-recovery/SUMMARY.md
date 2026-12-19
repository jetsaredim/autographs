---
status: complete
---

# Install configured SSH public keys during production deploys

PR #397 now passes `OCI_RUNTIME_SSH_PUBLIC_KEYS` to the runtime deployment role. Ansible validates every supplied key, then adds missing keys to `opc` while preserving existing entries and restrictions. Terraform still seeds new VMs from the list and ignores updates to the launch-time key metadata on existing VMs.

The local Ansible fixture verified check mode, file permissions, append behavior, duplicate prevention, key restrictions, invalid inputs, and empty lists. Ansible syntax and lint, Terraform formatting, repository hygiene, and 40 release workflow tests passed. Production deployment remains pending.

The manual **Preview production SSH keys** workflow reports current and pending fingerprints with writes disabled. Full deployments also remain in preview mode until `APPLY_RUNTIME_SSH_PUBLIC_KEYS` is set to `true`. A local fixture verified that both preview paths preserve file contents, inode, and permissions even if the standalone preview inherits the apply setting. The explicit apply path appended the missing key once. All 41 release workflow tests passed.

The preview forwards the same `DEPLOY_SSH_USER` override as full deployment. The role continues to inspect the `opc` account independently of the SSH login account.
