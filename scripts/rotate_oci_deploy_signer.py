#!/usr/bin/env python3
"""Rotate the GitHub deploy signer using the operator's local OCI and GitHub access."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time

if __package__:
    from .oci_deploy_identity import key_fingerprint
else:
    from oci_deploy_identity import key_fingerprint

ROOT = Path(__file__).resolve().parents[1]
TENANCY = ROOT / "infra/terraform/tenancy"
PUBLIC_KEYS = TENANCY / "deploy-signing-keys.auto.tfvars.json"
WORKFLOW = "oci-signing-key-rotation.yml"
PRODUCTION_ENVIRONMENT = "production"
PRIMARY = "OCI_DEPLOY_KEY_PRIMARY"
CANDIDATE = "OCI_DEPLOY_KEY_CANDIDATE"
KEY_ADDRESS = 'module.iam.oci_identity_api_key.deploy["{}"]'


class RotationError(Exception):
    pass


def command(*args, data=None, context=None):
    result = subprocess.run(args, cwd=ROOT, input=data, text=True, capture_output=True, check=False)
    if result.returncode:
        raise RotationError(f"{context or ' '.join(args[:2])} failed with exit {result.returncode}.")
    return result.stdout


def atomic_write(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as target:
        target.write(value)
        target.flush()
        os.fsync(target.fileno())
        temporary = Path(target.name)
    temporary.replace(path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def bundle(path, expected_fingerprint):
    pem = path.read_text()
    if key_fingerprint(pem) != expected_fingerprint:
        raise RotationError("The local private key no longer matches the recorded fingerprint.")
    return json.dumps({"private_key_pem": pem, "fingerprint": expected_fingerprint})


def validate_plan(plan, keys, old_slot, old_fingerprint, new_slot, new_fingerprint, *, retire):
    variables = plan["variables"]
    if (variables["deploy_user_api_public_key"]["value"]
            or variables["deploy_user_api_public_keys"]["value"] != keys):
        raise RotationError("Use the local signing-key map as the only Terraform public-key input.")
    if plan.get("errored") or plan.get("complete") is not True:
        raise RotationError("Terraform did not produce a complete plan.")
    old_address, new_address = KEY_ADDRESS.format(old_slot), KEY_ADDRESS.format(new_slot)
    target = old_address if retire else new_address
    allowed = ["delete"] if retire else ["create"]
    confirmed = {}
    changes = []
    for resource in plan["resource_changes"]:
        if resource["mode"] != "managed":
            continue
        address = resource["address"]
        change = resource["change"]
        if resource.get("previous_address") and (
            retire or address != old_address or resource["previous_address"] != "module.iam.oci_identity_api_key.deploy[0]"
        ):
            raise RotationError(f"Unexpected Terraform state move at {address}.")
        if change["actions"] != ["no-op"]:
            if address != target or change["actions"] != allowed:
                raise RotationError(f"Unexpected Terraform change at {address}: {change['actions']}.")
            changes.append(address)
        if address in (old_address, new_address):
            confirmed[address] = (change["before"] or {}).get("fingerprint")
            if change["actions"] == ["create"] and change["after"]["key_value"] != keys[new_slot]:
                raise RotationError("The plan would register a different candidate public key.")
    if retire:
        if confirmed.get(new_address) != new_fingerprint:
            raise RotationError("The plan does not preserve the verified replacement key.")
        if changes and confirmed.get(old_address) != old_fingerprint:
            raise RotationError("The plan would retire an unrecognized outgoing key.")
        if not changes and old_address in confirmed:
            raise RotationError("Terraform still tracks the outgoing key without planning to retire it.")
    elif (confirmed.get(old_address) != old_fingerprint
          or confirmed.get(new_address) not in (None, new_fingerprint)
          or (not changes and confirmed.get(new_address) != new_fingerprint)):
        raise RotationError("The plan does not preserve the outgoing key and enroll the candidate.")
    return changes


class Rotation:
    def __init__(self, args, repository):
        self.args = args
        self.repository = repository
        self.directory = args.session_dir.resolve()
        if self.directory.is_relative_to(ROOT):
            raise RotationError("Keep the private rotation session directory outside the checkout.")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.directory.stat().st_uid != os.getuid() or self.directory.stat().st_mode & 0o077:
            raise RotationError("The rotation session directory must be owned by you with mode 0700.")
        self.journal = self.directory / "rotation.json"
        self.old_key = self.directory / "outgoing.pem"
        self.new_key = self.directory / "candidate.pem"
        if self.journal.exists():
            self.state = json.loads(self.journal.read_text())
            if (self.state["repository"] != repository or self.state["tenancy"] != str(TENANCY)
                    or self.state["tenancy_vars"] != str(args.tenancy_vars.resolve())):
                raise RotationError("Resume from the original repository, checkout, and tenancy inputs.")
            return

        if args.retire or not args.outgoing_key:
            raise RotationError("Start a new rotation with --outgoing-key pointing to the current private key.")
        keys = json.loads(PUBLIC_KEYS.read_text())["deploy_user_api_public_keys"]
        if len(keys) != 1 or not set(keys) <= {"a", "b"}:
            raise RotationError("Start with one active public key in deploy-signing-keys.auto.tfvars.json.")
        old_slot = next(iter(keys))
        if self.old_key.exists() or self.new_key.exists():
            raise RotationError("This session directory already contains key files. Use a new empty directory.")
        atomic_write(self.old_key, args.outgoing_key.read_text())
        command("openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                "-out", str(self.new_key), context="Generate the candidate signer")
        self.new_key.chmod(0o600)
        new_slot = "b" if old_slot == "a" else "a"
        public = command("openssl", "pkey", "-in", str(self.new_key), "-pubout", context="Read the candidate public key")
        self.state = {
            "repository": repository, "tenancy": str(TENANCY), "phase": "new",
            "tenancy_vars": str(args.tenancy_vars.resolve()),
            "old_slot": old_slot, "new_slot": new_slot, "keys": {**keys, new_slot: public},
            "old_fingerprint": key_fingerprint(self.old_key.read_text()),
            "new_fingerprint": key_fingerprint(self.new_key.read_text()),
        }
        self.save("new")

    def save(self, phase):
        self.state["phase"] = phase
        atomic_write(self.journal, json.dumps(self.state, indent=2) + "\n")

    def gh(self, *args, data=None, context=None):
        return command("gh", *args, "--repo", self.repository, data=data, context=context)

    def require_production_boundary(self):
        endpoint = f"repos/{self.repository}/environments/{PRODUCTION_ENVIRONMENT}"
        environment = json.loads(command("gh", "api", endpoint, context="Read production environment rules"))
        branch_policy = environment.get("deployment_branch_policy") or {}
        if branch_policy.get("custom_branch_policies") is not True or branch_policy.get("protected_branches") is not False:
            raise RotationError("Restrict the GitHub production environment to the main branch before rotation.")
        rules = command(
            "gh", "api", f"{endpoint}/deployment-branch-policies", "--paginate",
            "--jq", ".branch_policies[] | [.type, .name] | @tsv",
            context="Read allowed production branches and tags",
        )
        if rules.splitlines() != ["branch\tmain"]:
            raise RotationError("Allow only the main branch, with no tags, for the GitHub production environment.")
        repository_secrets = json.loads(self.gh("secret", "list", "--app", "actions", "--json", "name"))
        if any(secret["name"] in {PRIMARY, CANDIDATE} for secret in repository_secrets):
            raise RotationError("Keep both rotation secrets exclusively in the GitHub production environment.")

    def verify(self, source, fingerprint, *, require_separate_plan_identity=False):
        # The CLI may not return a run ID. Use a unique dispatch input and exact
        # display title to identify the run, including on older CLI versions.
        marker = secrets.token_hex(16)
        title = f"Verify OCI deploy signer ({marker})"
        dispatch = ("workflow", "run", WORKFLOW, "--ref", "main", "--field", f"source={source}",
                    "--field", f"fingerprint={fingerprint}", "--field", f"verification_id={marker}")
        if require_separate_plan_identity:
            dispatch += ("--field", "require_separate_plan_identity=true")
        self.gh(*dispatch)
        for _ in range(30):
            runs = json.loads(self.gh("run", "list", "--workflow", WORKFLOW, "--branch", "main",
                                      "--event", "workflow_dispatch", "--limit", "50",
                                      "--json", "databaseId,displayTitle"))
            match = [run for run in runs if run["displayTitle"] == title]
            if len(match) == 1:
                run_id = str(match[0]["databaseId"])
                print(f"Waiting for {source} verification: GitHub run {run_id}.", flush=True)
                self.gh("run", "watch", run_id, "--exit-status")
                verification = json.loads(self.gh("run", "view", run_id, "--json", "jobs"))
                checks = [job for job in verification["jobs"] if job["name"] == "Verify OCI signer against production state and Vault"]
                if len(checks) != 1 or checks[0]["conclusion"] != "success":
                    raise RotationError(f"GitHub run {run_id} did not execute a passing signer verification.")
                return
            if len(match) > 1:
                raise RotationError("Multiple workflow runs matched the verification request.")
            time.sleep(2)
        raise RotationError("GitHub did not return the requested verification run.")

    def set_secret(self, name, key, expected_fingerprint):
        self.gh("secret", "set", name, "--env", PRODUCTION_ENVIRONMENT,
                data=bundle(key, expected_fingerprint), context=f"Update GitHub secret {name}")

    def terraform(self, *, retire):
        state = self.state
        keys = dict(state["keys"])
        if retire:
            del keys[state["old_slot"]]
        desired = json.dumps({"deploy_user_api_public_keys": keys}, indent=2) + "\n"
        previous = PUBLIC_KEYS.read_text()
        previous_keys = json.loads(previous)["deploy_user_api_public_keys"]
        old_slot = state["old_slot"]
        expected_current_keys = state["keys"] if retire else {old_slot: keys[old_slot]}
        if previous_keys not in (expected_current_keys, keys):
            raise RotationError("The normal tenancy public-key file changed outside this rotation.")
        with tempfile.TemporaryDirectory(dir=self.directory, prefix="plan-") as temporary:
            plan = Path(temporary) / "tenancy.tfplan"
            proposed = Path(temporary) / "signing-keys.tfvars.json"
            proposed.write_text(desired)
            tf = (self.args.terraform, f"-chdir={TENANCY}")
            command(*tf, "plan", "-input=false", "-lock-timeout=60s", f"-var-file={self.args.tenancy_vars.resolve()}",
                    f"-var-file={proposed}", f"-out={plan}", context="Plan the tenancy signing-key change")
            changes = validate_plan(json.loads(command(*tf, "show", "-json", str(plan))), keys,
                                    old_slot, state["old_fingerprint"], state["new_slot"],
                                    state["new_fingerprint"], retire=retire)
            if retire and changes and previous_keys == keys:
                raise RotationError("The normal tenancy inputs omit the outgoing registration before retirement.")
            print(f"Tenancy plan: {'retire' if retire else 'enroll'} {changes[0]}" if changes
                  else "The signing-key registration already matches the plan.", flush=True)
            if changes or not retire:
                command(*tf, "apply", "-input=false", "-lock-timeout=60s", str(plan),
                        context="Apply the reviewed tenancy signing-key plan")
        if PUBLIC_KEYS.read_text() != previous:
            raise RotationError("The normal tenancy public-key file changed during this rotation.")
        if previous_keys != keys:
            atomic_write(PUBLIC_KEYS, desired)

    def run(self):
        self.require_production_boundary()
        state = self.state
        if self.args.retire or state["phase"] == "retired":
            if state["phase"] not in ("verified", "retired"):
                raise RotationError("Verify the promoted primary before retiring the outgoing registration.")
            self.verify("primary", state["new_fingerprint"], require_separate_plan_identity=True)
            if state["phase"] == "verified":
                self.terraform(retire=True)
                self.save("retired")
            names = json.loads(self.gh("secret", "list", "--env", PRODUCTION_ENVIRONMENT, "--json", "name"))
            if any(secret["name"] == CANDIDATE for secret in names):
                self.gh("secret", "delete", CANDIDATE, "--env", PRODUCTION_ENVIRONMENT)
            print("Outgoing registration retired. The temporary GitHub candidate was cleared.")
            return

        if state["phase"] == "new":
            self.verify("primary", state["old_fingerprint"])
            self.terraform(retire=False)
            self.save("enrolled")
        if state["phase"] == "enrolled":
            user = command(self.args.terraform, f"-chdir={TENANCY}", "output", "-raw", "deploy_user_id").strip()
            if not user.startswith("ocid1.user."):
                raise RotationError("Tenancy state did not return a deploy user OCID.")
            self.gh("variable", "set", "OCI_DEPLOY_USER_OCID", "--body", user)
            self.set_secret(CANDIDATE, self.new_key, state["new_fingerprint"])
            self.verify("candidate", state["new_fingerprint"])
            self.save("candidate_verified")
        if state["phase"] in ("candidate_verified", "promoting"):
            self.save("promoting")
            try:
                self.set_secret(PRIMARY, self.new_key, state["new_fingerprint"])
                self.verify("primary", state["new_fingerprint"])
            except (RotationError, OSError, ValueError, KeyError, TypeError) as failure:
                try:
                    self.set_secret(PRIMARY, self.old_key, state["old_fingerprint"])
                    self.verify("primary", state["old_fingerprint"])
                except (RotationError, OSError, ValueError, KeyError, TypeError):
                    raise RotationError(
                        "Promotion failed and restoration could not be verified. "
                        "Keep the outgoing OCI registration and recover using outgoing.pem in the session."
                    ) from failure
                self.save("candidate_verified")
                raise RotationError("Promotion failed. The outgoing key was restored and verified.")
            self.save("verified")
        if state["phase"] == "verified":
            print("The new primary passed verification. Run this command with --retire after outgoing-key jobs finish.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-dir", type=Path, required=True, help="Private directory outside the checkout.")
    parser.add_argument("--outgoing-key", type=Path, help="Current deploy private key; required for a new session.")
    parser.add_argument("--tenancy-vars", type=Path, default=TENANCY / "environments/prod/terraform.tfvars")
    parser.add_argument("--terraform", default="terraform")
    parser.add_argument("--retire", action="store_true", help="Retire the outgoing key after its jobs have finished.")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        repository = command("gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner").strip()
        if not repository:
            raise RotationError("GitHub did not identify the repository.")
        if not (TENANCY / ".terraform").is_dir():
            raise RotationError("Initialize the tenancy Terraform backend locally before rotating the signer.")
        with (TENANCY / ".terraform/oci-signer-rotation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            Rotation(args, repository).run()
    except (OSError, ValueError, KeyError, TypeError, RotationError) as error:
        parser.exit(1, f"Signing-key rotation stopped: {error}\n")


if __name__ == "__main__":
    main()
