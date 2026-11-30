# Rotate the GitHub deploy API signing key

Use this runbook to replace the signing key for an existing GitHub deploy
user. For a new deployment, follow the [OCI bootstrap runbook's initial
key registration procedure](oci-bootstrap.md#register-the-github-deploy-signing-key).

Run the helper from the repository root after the **Verify OCI deploy signing
key** workflow is available on `main`. Authenticate Terraform using your
local tenancy administrator credential and sign in to GitHub CLI as the
repository owner with permission to manage the `production` environment's
secrets and repository variables. Configure the `production` environment to
allow only the `main` branch. Store the rotating credentials only in that
environment. GitHub runners use the deploy user. The administrator credential
stays local.

## Prepare an existing registration once

- Confirm which signing key is active and retain its matching private PEM.
- Move the exact existing public PEM into its slot in
  `infra/terraform/tenancy/deploy-signing-keys.auto.tfvars.json`. Remove
  `deploy_user_api_public_key` and `deploy_user_api_public_keys` assignments
  from the ordinary tenancy variables file. The auto-loaded file is the
  source for future public registrations. An externally managed key must be
  reconciled or imported before the helper can verify it in the tenancy plan.
- For an existing Terraform address `module.iam.oci_identity_api_key.deploy[0]`,
  preserve the public PEM in slot `a`. The reviewed Terraform plan can move
  the old address to `deploy["a"]` while retaining its registration.

## Enroll, verify, and promote

```bash
python3 scripts/rotate_oci_deploy_signer.py \
  --session-dir "$HOME/.local/state/autographs/oci-signer/rotation-01" \
  --outgoing-key /secure/path/current-deploy.pem
```

The helper first checks the outgoing fingerprint through the normal credential
path. It generates the candidate locally and applies a tenancy plan limited
to enrolling the candidate while retaining the existing registration. It
stages the private PEM and fingerprint together in the temporary
`OCI_DEPLOY_KEY_CANDIDATE` secret. The manual workflow uses the candidate from
`main` to verify the existing regional state, a refresh-only plan, and read
access to a CURRENT Vault bundle.

After that succeeds, the helper updates `OCI_DEPLOY_KEY_PRIMARY` in one secret
write and runs another verification through the normal credential loader.
New deployment jobs read the primary bundle. The legacy repository
credentials provide the initial deploy fallback until a primary is configured. The verification
workflow runs only read operations against OCI and never deploys the runtime.
If primary verification fails, the helper restores and verifies the retained
outgoing bundle. Resume by rerunning the same command with the same session
directory. Keep that private directory outside the checkout with mode 0700.

## Retire the outgoing registration

Before retiring an existing signer, update the repository secrets
`OCI_CLI_USER_OCID`, `OCI_FINGERPRINT`, and `OCI_PRIVATE_KEY_PEM` to use a
separate OCI planning user. Give it read access to the regional state and the
resources Terraform refreshes. Confirm a Terraform PR plan passes and that
SSH maintenance can resolve the VM. Wait for jobs using the outgoing signer
to finish, then run the helper with `--retire`. It checks the separate planning user, verifies the primary, and applies a tenancy plan limited to
removing the outgoing registration, and clears the temporary candidate secret.

```bash
python3 scripts/rotate_oci_deploy_signer.py \
  --session-dir "$HOME/.local/state/autographs/oci-signer/rotation-01" --retire
```

Keep the session directory until the rotation is complete. It holds local
copies of both private keys and a journal. The retained outgoing key in that
directory is usable for recovery while its OCI registration is still present.
The auto-loaded tenancy variables file contains only the public keys.
