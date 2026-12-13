# Install configured SSH public keys during production deploys

Replace the one-off recovery workflow in PR #397 with an additive Ansible task for the `opc` account. Pass the existing GitHub public-key list to the full deploy playbook. Use the same list to seed new VMs and ignore changes to the launch-only metadata key on existing VMs. Verify that Ansible preserves existing entries and restrictions, avoids duplicates, and rejects invalid inputs before writing.

Default the deploy role to preview mode. Add a manual preview workflow that runs only the SSH-key tasks with writes disabled, and require an explicit setting to enable writes on a later full deployment.
