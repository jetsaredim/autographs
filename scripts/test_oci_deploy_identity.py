import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from scripts import oci_deploy_identity as identity


class DeployIdentityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pem = subprocess.check_output(
            ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        cls.fingerprint = identity.key_fingerprint(cls.pem)

    def setUp(self):
        self.bundle = json.dumps({"fingerprint": self.fingerprint, "private_key_pem": self.pem})
        self.settings = patch.dict(os.environ, {
            "OCI_DEPLOY_USER_OCID": "ocid1.user.oc1..deploy",
            "OCI_CLI_USER_OCID": "ocid1.user.oc1..legacy",
            "OCI_TENANCY_OCID": "ocid1.tenancy.oc1..example",
            "OCI_PRIVATE_KEY_PEM": self.pem,
            "OCI_FINGERPRINT": self.fingerprint,
            "OCI_DEPLOY_KEY_CANDIDATE": self.bundle,
        }, clear=True)
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def test_primary_uses_legacy_only_during_bootstrap(self):
        self.assertEqual(identity.credentials()[0], "ocid1.user.oc1..legacy")
        with patch.dict(os.environ, {"OCI_DEPLOY_KEY_PRIMARY": self.bundle}):
            self.assertEqual(identity.credentials("primary", self.fingerprint)[0], "ocid1.user.oc1..deploy")
        with patch.dict(os.environ, {"OCI_DEPLOY_KEY_PRIMARY": "{}"}):
            with self.assertRaisesRegex(ValueError, "primary"):
                identity.credentials()

    def test_candidate_loading_is_explicit_and_fingerprint_bound(self):
        self.assertEqual(identity.credentials("candidate", self.fingerprint)[0], "ocid1.user.oc1..deploy")
        with patch.dict(os.environ, {"OCI_DEPLOY_KEY_CANDIDATE": ""}):
            with self.assertRaisesRegex(ValueError, "candidate"):
                identity.credentials("candidate", self.fingerprint)
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            identity.credentials("candidate", "00:" * 15 + "00")

    def test_bundle_must_match_its_actual_key(self):
        other = "00:" * 15 + "00"
        with patch.dict(os.environ, {
            "OCI_DEPLOY_KEY_PRIMARY": json.dumps({"fingerprint": other, "private_key_pem": self.pem}),
        }), self.assertRaisesRegex(ValueError, "fingerprint"):
            identity.credentials("primary", other)

    def test_loader_does_not_export_private_key_material(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "RUNNER_TEMP": tmp, "GITHUB_ENV": f"{tmp}/env",
        }):
            old_umask = os.umask(0o077)
            try:
                identity.load("candidate", self.fingerprint)
            finally:
                os.umask(old_umask)
            pem = Path(tmp, "oci", "api_key.pem")
            self.assertEqual(pem.stat().st_mode & 0o777, 0o600)
            self.assertEqual(pem.read_text(), self.pem)
            exported = Path(tmp, "env").read_text()
            for variable in ("tenancy_ocid", "user_ocid", "fingerprint", "private_key_path"):
                self.assertIn(f"TF_VAR_{variable}=", exported)
            self.assertIn(f"TF_VAR_private_key_path={pem}", exported)
            self.assertNotIn("PRIVATE KEY-----", exported)

    def test_regional_workflows_load_the_selected_signer_before_using_oci(self):
        workflows = Path(".github/workflows")
        consumers = {
            "ci": ("terraform-checks", "Terraform plan"),
            "deploy": ("production", "Terraform apply"),
            "apply-security-updates": ("update", "Resolve runtime VM IP"),
            "reboot-security-runtime": ("reboot", "Resolve runtime VM IP"),
            "weekly-security-scan": ("scan", "Resolve runtime VM IP"),
            "image-cleanup": ("resolve-runtime", "Resolve runtime VM IP"),

        }
        for workflow, (job_name, consumer) in consumers.items():
            with self.subTest(workflow=workflow):
                jobs = yaml.load(
                    (workflows / f"{workflow}.yml").read_text(), Loader=yaml.BaseLoader,
                )["jobs"]
                job = jobs[job_name]
                if workflow == "deploy":
                    self.assertEqual(job["environment"], "production")
                else:
                    self.assertNotIn("environment", job)
                steps = [step.get("name") for step in job["steps"]]
                loader = "Load OCI deploy signing key" if workflow == "deploy" else "Load OCI planning key"
                index = steps.index(loader)
                self.assertLess(index, steps.index(consumer))
                self.assertTrue(job["steps"][index]["run"].endswith("oci_deploy_identity.py load"))
                credentials = job["steps"][index]["env"]
                if workflow == "deploy":
                    self.assertIn("OCI_DEPLOY_KEY_PRIMARY", credentials)
                else:
                    self.assertNotIn("OCI_DEPLOY_KEY_PRIMARY", credentials)
                self.assertNotIn("OCI_DEPLOY_KEY_CANDIDATE", credentials)

    def test_separate_planning_principal_is_required_for_retirement(self):
        command = ["python3", "scripts/oci_deploy_identity.py", "verify-plan-identity"]
        self.assertEqual(subprocess.run(command, check=False, capture_output=True).returncode, 0)
        with patch.dict(os.environ, {"OCI_DEPLOY_USER_OCID": os.environ["OCI_CLI_USER_OCID"]}):
            result = subprocess.run(command, check=False, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("separate OCI planning user", result.stderr)

    def test_runtime_resolver_requires_the_terraform_state_output(self):
        action = yaml.load(Path(".github/actions/resolve-runtime-ip/action.yml").read_text(),
                           Loader=yaml.BaseLoader)
        setup, resolve = action["runs"]["steps"]
        self.assertEqual(setup["if"], "env.OCI_PRIVATE_KEY_PATH != ''")
        run = re.sub(r"\$\{\{ inputs\.[a-z-]+ \}\}", "fixture", resolve["run"])
        cases = [
            ("missing signer", "", "working", "", (), "signing key unavailable"),
            ("backend failure", "key.pem", "bad-backend", "", ("init",), "backend failed"),
            ("missing output", "key.pem", "no-output", "", ("init", "output"), "did not expose"),
            ("empty output", "key.pem", "working", "", ("init", "output"), "did not expose"),
            ("healthy state", "key.pem", "working", "192.0.2.1", ("init", "output"), None),
        ]
        for name, key_path, mode, ip, calls, error in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                terraform = root / "terraform"
                terraform.write_text('''#!/bin/bash
printf '%s\n' "$1" >> "$FIXTURE_CALLS"
case "$1" in
  init)
    if [[ "$FIXTURE_MODE" == bad-backend ]]; then
      echo 'backend failed' >&2
      exit 1
    fi
    ;;
  output)
    [[ "$*" == "output -raw runtime_public_ip" && "$FIXTURE_MODE" != no-output ]] || exit 1
    printf '%s' "$FIXTURE_IP"
    ;;
  *) exit 1 ;;
esac
''')
                terraform.chmod(0o755)
                output = root / "output"
                log = root / "calls"
                env = {
                    "PATH": tmp,
                    "GITHUB_OUTPUT": str(output),
                    "OCI_PRIVATE_KEY_PATH": key_path,
                    "FIXTURE_CALLS": str(log),
                    "FIXTURE_MODE": mode,
                    "FIXTURE_IP": ip,
                }
                result = subprocess.run(["/bin/bash", "-e", "-c", run], env=env,
                                        capture_output=True, text=True)
                self.assertEqual(tuple(log.read_text().splitlines()) if log.exists() else (), calls)
                if error:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stdout + result.stderr)
                    self.assertFalse(output.exists())
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(output.read_text(), f"runtime_public_ip={ip}\n")

    def test_manual_workflow_verifies_state_with_candidate_or_primary(self):
        workflow = yaml.load(
            Path(".github/workflows/oci-signing-key-rotation.yml").read_text(), Loader=yaml.BaseLoader,
        )
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
        self.assertEqual(workflow["on"]["workflow_dispatch"]["inputs"]["source"]["options"], ["candidate", "primary"])
        job = workflow["jobs"]["candidate"]
        self.assertEqual(job["environment"], "production")
        self.assertIn("github.actor == github.repository_owner", job["if"])
        self.assertIn("github.ref == 'refs/heads/main'", job["if"])
        steps = job["steps"]
        self.assertEqual(steps[0]["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(steps[0]["with"]["persist-credentials"], "false")
        planning_job = workflow["jobs"]["planning_identity"]
        self.assertNotIn("environment", planning_job)
        self.assertIn("inputs.require_separate_plan_identity", planning_job["if"])
        self.assertEqual(job["needs"], "planning_identity")
        self.assertIn("!inputs.require_separate_plan_identity || needs.planning_identity.result == 'success'",
                      job["if"])
        guard = planning_job["steps"][-1]
        self.assertNotIn("OCI_DEPLOY_KEY_PRIMARY", guard["env"])
        self.assertIn("verify-plan-identity", guard["run"])
        proof = steps[-1]["run"]
        self.assertIn("envs/prod/terraform.tfstate", proof)
        self.assertIn("terraform state list", proof)
        self.assertIn("terraform plan -refresh-only", proof)
        self.assertIn("secrets secret-bundle get", proof)
        self.assertNotIn("terraform apply", proof)
        self.assertNotIn("deployments", workflow["permissions"])


if __name__ == "__main__":
    unittest.main()
