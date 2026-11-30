# OCI Bootstrap Runbook

This phase keeps OCI setup manual only where Terraform cannot bootstrap itself.
The root in `infra/terraform/tenancy/` owns tenancy/home-region IAM and the state
bucket; the regional deployment root in `infra/terraform/` owns the runtime
Vault, key, secrets, network, compute, database, and media resources.

## OCI identities and Terraform state

| Identity | Used by | Terraform state |
| --- | --- | --- |
| Tenancy administrator | The operator running `infra/terraform/tenancy/` locally. This identity creates the state bucket, project compartment, deploy user, IAM policies, and deploy user's public-key registration. The tenancy example uses an OCI `SecurityToken` profile. An administrator can also use their own API signing key. | `envs/prod/tenancy-bootstrap.tfstate` after migration from local state. |
| OCI deploy user | GitHub Actions uses this user's API signing key for the regional root in `infra/terraform/`. A valid public key must be registered on this user, with its matching private key and fingerprint configured in GitHub, before Vault bootstrap or release deployment. | `envs/prod/terraform.tfstate`. |

The operator keeps the tenancy administrator credential outside GitHub. The
tenancy root uses that credential for both the OCI provider and the remote
backend once state is migrated. The two roots share a state bucket and use
different object keys. The controller's OCI instance principal and the VM's
SSH deployment key are separate identities.

## Manual-Once Boundary

Manual work should stop after these prerequisites:

1. The tenancy administrator has a working local OCI credential.
2. That identity can create or update the project compartment, IAM resources,
   and state bucket in the chosen scope.
3. You know both the tenancy home region and the runtime region.

Everything after that should happen through Terraform, with any unavoidable
manual bootstrap resources imported immediately afterward.

## Required Local Inputs

- Terraform CLI v1.12.0 or greater; use the repo-local binary at
  `.tools/terraform/terraform` when available.
- Optional but helpful: OCI CLI for discovering OCIDs and validating identity.
- A local copy of
  `infra/terraform/tenancy/environments/prod/terraform.tfvars`.
- A local backend config file derived from
  `infra/terraform/bootstrap/backend.hcl.example`.

## Region Model

- `home_region`: the OCI home region for IAM resources such as compartments and
  policies.
- `region`: the region for the Terraform state bucket and regional deployment
  resources, including Vault, keys, and secrets.

Do not guess these values. Set them explicitly in `terraform.tfvars`.

## Bootstrap Flow

1. Copy the tenancy example variables file and fill in real values locally.
   Configure the tenancy administrator's provider credentials. For a fresh
   deployment, [prepare the GitHub deploy signing key](#register-the-github-deploy-signing-key)
   and add its public PEM to the tenancy inputs before the first apply.

```bash
cp infra/terraform/tenancy/environments/prod/terraform.tfvars.example \
  infra/terraform/tenancy/environments/prod/terraform.tfvars
```

2. Start the tenancy root with local state.

```bash
.tools/terraform/terraform -chdir=infra/terraform/tenancy init -backend=false
```

3. If the bucket, compartment, deploy identity, or policy resources had to be
   created manually first, import them before the first plan/apply. Follow
   [imports.md](../infra/terraform/bootstrap/imports.md).

4. Plan and apply the tenancy root so Terraform creates or updates the remote
   backend bucket, project compartment, deploy/operator identities, and IAM
   policy baseline. For a fresh GitHub deployment, confirm the plan also
   registers the deploy user's public key.

```bash
.tools/terraform/terraform -chdir=infra/terraform/tenancy plan \
  -var-file=environments/prod/terraform.tfvars
.tools/terraform/terraform -chdir=infra/terraform/tenancy apply \
  -var-file=environments/prod/terraform.tfvars
```

5. Create a local `infra/terraform/bootstrap/backend.hcl` from the example
   file. Configure the backend to authenticate as the tenancy administrator
   for migration and subsequent tenancy plans. The backend example uses
   `APIKey`, and backend authentication is configured separately from the
   OCI provider's `auth` setting. Keep private credentials out of the backend
   file and supply them through local authentication settings.

6. Migrate the existing tenancy local state into OCI Object Storage. The
   tenancy state must use the `envs/prod/tenancy-bootstrap.tfstate` key.

```bash
.tools/terraform/terraform -chdir=infra/terraform/tenancy init \
  -migrate-state \
  -backend-config=../bootstrap/backend.hcl \
  -backend-config=key=envs/prod/tenancy-bootstrap.tfstate
```

7. Re-run the tenancy plan after migration. From this point on, treat the
   remote OCI backend as the source of truth.

```bash
.tools/terraform/terraform -chdir=infra/terraform/tenancy plan \
  -var-file=environments/prod/terraform.tfvars
```

8. After the tenancy root is applied, configure the regional deployment
   inputs in `infra/terraform/`. Its remote backend uses the runtime state key,
   `envs/prod/terraform.tfstate`. Initialize locally only if an operator needs
   to inspect the state; the GitHub bootstrap operation initializes its own
   runner and performs the first targeted apply.

```bash
cp infra/terraform/environments/prod/terraform.tfvars.example \
  infra/terraform/environments/prod/terraform.tfvars

.tools/terraform/terraform -chdir=infra/terraform init \
  -backend-config=bootstrap/backend.hcl \
  -backend-config=key=envs/prod/terraform.tfstate
```

   The runtime Terraform root manages the Porkbun rollback A record and the
   Cloudflare A record from the same runtime VM address. Set the optional
   `autographs_dns_ttl` input to change the shared DNS-only TTL. See the
   [DNS runbook](dns-runbook.md#proxied-a-record-and-porkbun-rollback-copy).

9. Before dispatching the first GitHub deployment operation, finish
   [configuring the deploy user's GitHub credentials](#register-the-github-deploy-signing-key).
   For a fresh environment, also configure `AUTOGRAPHS_ADMIN_PASSWORD_HASH`
   and `ORACLE_DB_WALLET_PASSWORD`, then dispatch `deploy.yml` from `main`
   with `operation=bootstrap_secrets`. Approve the
   `secret-audit` environment review. The workflow targets only the Vault,
   key, and three runtime secrets; it rejects ADB state and non-create changes.
   OCI generates the database password as version 1. The workflow replaces only
   the exact wallet-password and admin-hash version-1 placeholders from GitHub
   and verifies the new CURRENT values. Never overwrite the generated database
   password or pass secret contents through Terraform or committed files.

10. Run the normal release deployment after bootstrap. It compares both manual
    GitHub Secrets against OCI Vault and fails before planning on a mismatch;
    it never silently rotates them. Terraform uses the managed, generated
    password secret OCID to order ADB creation. It checks secret version
    readiness before returning the controller's secret IDs. The workflow runs
    a guarded second plan to attach scheduled rotation after ADB exists.
    A future wallet/admin rotation must be explicit and update both stores.

## Register the GitHub deploy signing key

GitHub Actions requires a working API signing key registered on the deploy
user. An empty Terraform registration map is valid only for IAM-only bootstrap
or when a valid registration is already managed elsewhere. An IAM-only
bootstrap must be followed by key registration before the workflows can
authenticate.

For a fresh GitHub deployment, generate a separate deploy signing key before
the first tenancy plan. Use the tenancy administrator credential to plan and
apply. The tenancy root creates the deploy user and registers the public half
on that user.

```bash
oci_deploy_key_dir="$(mktemp -d)"
chmod 700 "$oci_deploy_key_dir"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 \
  -out "$oci_deploy_key_dir/deploy.pem"
chmod 600 "$oci_deploy_key_dir/deploy.pem"
openssl pkey -in "$oci_deploy_key_dir/deploy.pem" -pubout \
  -out "$oci_deploy_key_dir/deploy-public.pem"
```

For a fresh deployment, record the public key in the ignored file
`infra/terraform/tenancy/deploy-signing-keys.auto.tfvars.json` before step 4.
Terraform loads this file on subsequent tenancy plans.

```bash
jq -n --rawfile key "$oci_deploy_key_dir/deploy-public.pem" \
  '{deploy_user_api_public_keys: {a: $key}}' \
  > infra/terraform/tenancy/deploy-signing-keys.auto.tfvars.json
```

After tenancy bootstrap, set the `production` GitHub environment's
deployment branch rule to allow only `main`. Configure the first primary
signer using the slot A fingerprint and its matching private PEM:

```bash
(
  set -euo pipefail
  oci_deploy_user_id="$(terraform -chdir=infra/terraform/tenancy output -raw deploy_user_id)"
  oci_deploy_fingerprint="$(terraform -chdir=infra/terraform/tenancy output -raw deploy_api_key_fingerprint)"
  test -n "$oci_deploy_user_id" && test -n "$oci_deploy_fingerprint" || exit 1
  gh variable set OCI_DEPLOY_USER_OCID --body "$oci_deploy_user_id"
  jq -n --arg fingerprint "$oci_deploy_fingerprint" \
    --rawfile private_key_pem "$oci_deploy_key_dir/deploy.pem" \
    '{fingerprint: $fingerprint, private_key_pem: $private_key_pem}' \
    | gh secret set OCI_DEPLOY_KEY_PRIMARY --env production
)
```

Set the repository secret `OCI_TENANCY_OCID` from the tenancy inputs.
Configure the repository planning credentials for a separate OCI user before
running authenticated Terraform PR checks. See the
[configuration contract](configuration-contract.md#oci-signing-key-configuration)
for its required access. Terraform receives only public key material for the
registration. For an existing deployment, follow the
[OCI signing-key rotation runbook](oci-signing-key-rotation.md).

## IAM Boundary

The baseline is intentionally compartment-scoped:

- Deploy automation gets a dedicated policy seam for routine changes inside the
  project compartment, including state-bucket object access but not direct media
  object access.
- Deploy automation can manage vaults, keys, and the secret family only inside
  the dedicated Autographs project compartment. This permits the runtime root to
  own those regional resources and later coordinate native ADB secret rotation
  without granting tenancy-wide security-resource management.
- The human operator gets a separate policy seam for day-two management.
- Runtime instances get a dynamic-group policy for private media bucket object
  access through OCI instance principals.
- Routine deployment should not need tenancy-wide `manage all-resources`.

The runtime dynamic group intentionally matches instances in the single-purpose
project compartment rather than a specific runtime instance OCID. That avoids a
circular dependency between tenancy IAM and the runtime instance created by the
deployment root. Do not place unrelated VMs in the Autographs project
compartment without first splitting the dynamic-group selector or compartment
model.

Terraform creates the `autographs-operators` group and policy boundary, but it
does not create or assign human operator users. Add your human or federated OCI
identity to that group manually through the tenancy's normal identity process.
The deploy group, operator group, and GitHub deploy user are end-state managed
by Terraform; import existing resources before applying if they were created
manually.

If you need broader tenancy admin access during day zero, keep it outside the
steady-state deploy identity and remove it from normal operations once bootstrap
is complete.
