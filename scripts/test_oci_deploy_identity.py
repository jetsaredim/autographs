import json
import os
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
                index = steps.index("Load OCI deploy signing key")
                self.assertLess(index, steps.index(consumer))
                self.assertTrue(job["steps"][index]["run"].endswith("oci_deploy_identity.py load"))
                credentials = job["steps"][index]["env"]
                self.assertIn("OCI_DEPLOY_KEY_PRIMARY", credentials)
                self.assertNotIn("OCI_DEPLOY_KEY_CANDIDATE", credentials)

    def test_manual_workflow_verifies_state_with_candidate_or_primary(self):
        workflow = yaml.load(
            Path(".github/workflows/oci-signing-key-rotation.yml").read_text(), Loader=yaml.BaseLoader,
        )
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
        self.assertEqual(workflow["on"]["workflow_dispatch"]["inputs"]["source"]["options"], ["candidate", "primary"])
        job = workflow["jobs"]["candidate"]
        self.assertNotIn("environment", job)
        self.assertIn("github.actor == github.repository_owner", job["if"])
        self.assertIn("github.ref == 'refs/heads/main'", job["if"])
        steps = job["steps"]
        self.assertEqual(steps[0]["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(steps[0]["with"]["persist-credentials"], "false")
        proof = steps[-1]["run"]
        self.assertIn("envs/prod/terraform.tfstate", proof)
        self.assertIn("terraform state list", proof)
        self.assertIn("terraform plan -refresh-only", proof)
        self.assertIn("secrets secret-bundle get", proof)
        self.assertNotIn("terraform apply", proof)
        self.assertNotIn("deployments", workflow["permissions"])


if __name__ == "__main__":
    unittest.main()
