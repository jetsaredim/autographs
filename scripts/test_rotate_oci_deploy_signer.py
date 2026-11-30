import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from scripts import rotate_oci_deploy_signer as rotation


OLD = "old-fingerprint"
NEW = "new-fingerprint"
KEYS = {"a": "old public key", "b": "new public key"}


def key_change(slot, actions, before=None, after=None):
    return {
        "mode": "managed", "address": rotation.KEY_ADDRESS.format(slot),
        "change": {"actions": actions, "before": before, "after": after},
    }


def plan(keys, *resources):
    return {
        "complete": True, "errored": False,
        "variables": {
            "deploy_user_api_public_key": {"value": ""},
            "deploy_user_api_public_keys": {"value": keys},
        },
        "resource_changes": list(resources),
    }


class RotationPlanTests(unittest.TestCase):
    def test_enrollment_accepts_only_creation_beside_the_existing_key(self):
        old = key_change("a", ["no-op"], {"fingerprint": OLD})
        new = key_change("b", ["create"], after={"key_value": KEYS["b"]})
        self.assertEqual(
            rotation.validate_plan(plan(KEYS, old, new), KEYS, "a", OLD, "b", NEW, retire=False),
            [rotation.KEY_ADDRESS.format("b")],
        )
        for bad in (
            plan(KEYS, old, key_change("b", ["create"], after={"key_value": "other key"})),
            plan(KEYS, key_change("a", ["delete"], {"fingerprint": OLD}), new),
            plan(KEYS, key_change("a", ["no-op"], {"fingerprint": "different"}), new),
            plan(KEYS, old, new, {"mode": "managed", "address": "oci_objectstorage_bucket.state",
                                "change": {"actions": ["delete", "create"]}}),
        ):
            with self.subTest(plan=bad), self.assertRaises(rotation.RotationError):
                rotation.validate_plan(bad, KEYS, "a", OLD, "b", NEW, retire=False)

    def test_retirement_preserves_the_verified_key_and_can_resume_after_apply(self):
        keys = {"b": KEYS["b"]}
        old = key_change("a", ["delete"], {"fingerprint": OLD})
        new = key_change("b", ["no-op"], {"fingerprint": NEW})
        self.assertEqual(
            rotation.validate_plan(plan(keys, old, new), keys, "a", OLD, "b", NEW, retire=True),
            [rotation.KEY_ADDRESS.format("a")],
        )
        self.assertEqual(
            rotation.validate_plan(plan(keys, new), keys, "a", OLD, "b", NEW, retire=True), [],
        )
        with self.assertRaises(rotation.RotationError):
            rotation.validate_plan(plan(keys, old), keys, "a", OLD, "b", NEW, retire=True)
        for outgoing in (
            key_change("a", ["delete"], {}),
            key_change("a", ["no-op"], {"fingerprint": OLD}),
        ):
            with self.subTest(outgoing=outgoing), self.assertRaises(rotation.RotationError):
                rotation.validate_plan(plan(keys, outgoing, new), keys, "a", OLD, "b", NEW, retire=True)


class RotationPersistenceTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.public_keys = directory / "deploy-signing-keys.auto.tfvars.json"
        self.public_keys.write_text(json.dumps({"deploy_user_api_public_keys": KEYS}))
        self.original_configuration = self.public_keys.read_text()
        self.enterContext(patch.object(rotation, "PUBLIC_KEYS", self.public_keys))
        self.runner = rotation.Rotation.__new__(rotation.Rotation)
        self.runner.directory = directory
        self.runner.args = SimpleNamespace(terraform="terraform", tenancy_vars=directory / "prod.tfvars")
        self.runner.state = {
            "keys": KEYS, "old_slot": "a", "new_slot": "b",
            "old_fingerprint": OLD, "new_fingerprint": NEW,
        }
        self.keys_after_retirement = {"b": KEYS["b"]}
        self.outgoing_registered = True
        self.apply_failure = None

    def terraform_command(self, executable, working_directory, operation, *args, context=None):
        self.assertEqual(self.public_keys.read_text(), self.original_configuration)
        if operation == "plan":
            variables = [argument.removeprefix("-var-file=") for argument in args if argument.startswith("-var-file=")]
            self.assertEqual(variables[0], str(self.runner.args.tenancy_vars))
            self.assertEqual(json.loads(Path(variables[1]).read_text())["deploy_user_api_public_keys"],
                             self.keys_after_retirement)
            return ""
        if operation == "show":
            new = key_change("b", ["no-op"], {"fingerprint": NEW})
            resources = [new]
            if self.outgoing_registered:
                resources.append(key_change("a", ["delete"], {"fingerprint": OLD}))
            return json.dumps(plan(self.keys_after_retirement, *resources))
        self.assertEqual(operation, "apply")
        self.assertTrue(self.outgoing_registered)
        if self.apply_failure:
            raise self.apply_failure
        self.outgoing_registered = False
        return ""

    def test_failed_or_interrupted_apply_leaves_outgoing_registration_in_normal_inputs(self):
        for interruption in (rotation.RotationError("apply failed"), KeyboardInterrupt()):
            with self.subTest(interruption=interruption):
                self.apply_failure = interruption
                with patch.object(rotation, "command", side_effect=self.terraform_command):
                    with self.assertRaises(type(interruption)):
                        self.runner.terraform(retire=True)
                self.assertEqual(self.public_keys.read_text(), self.original_configuration)

    def test_retry_after_apply_succeeded_before_persistence_reconciles_without_reapplying(self):
        with patch.object(rotation, "command", side_effect=self.terraform_command) as terraform:
            with patch.object(rotation, "atomic_write", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.runner.terraform(retire=True)
            self.assertEqual(self.public_keys.read_text(), self.original_configuration)
            self.assertFalse(self.outgoing_registered)
            terraform.reset_mock()
            self.runner.terraform(retire=True)
        self.assertEqual([entry.args[2] for entry in terraform.call_args_list], ["plan", "show"])
        self.assertEqual(json.loads(self.public_keys.read_text())["deploy_user_api_public_keys"],
                         self.keys_after_retirement)


class RotationSequenceTests(unittest.TestCase):
    def setUp(self):
        self.runner = rotation.Rotation.__new__(rotation.Rotation)
        self.runner.state = {"phase": "new", "old_fingerprint": OLD, "new_fingerprint": NEW}
        self.runner.args = SimpleNamespace(retire=False, terraform="terraform")
        self.runner.old_key = Path("old.pem")
        self.runner.new_key = Path("new.pem")
        self.runner.repository = "owner/repo"
        self.steps = Mock()
        for name in ("require_production_boundary", "verify", "set_secret", "terraform", "gh"):
            setattr(self.runner, name, getattr(self.steps, name))
        self.runner.save = Mock(side_effect=lambda phase: self.runner.state.update(phase=phase))
        self.enterContext(patch.object(rotation, "command", return_value="ocid1.user.oc1..deploy"))

    def test_candidate_passes_before_primary_changes(self):
        self.runner.run()
        self.assertEqual(self.steps.mock_calls, [
            call.require_production_boundary(),
            call.verify("primary", OLD),
            call.terraform(retire=False),
            call.gh("variable", "set", "OCI_DEPLOY_USER_OCID",
                    "--body", "ocid1.user.oc1..deploy"),
            call.set_secret(rotation.CANDIDATE, self.runner.new_key, NEW),
            call.verify("candidate", NEW),
            call.set_secret(rotation.PRIMARY, self.runner.new_key, NEW),
            call.verify("primary", NEW),
        ])
        self.assertEqual(self.runner.state["phase"], "verified")

    def test_failed_candidate_keeps_primary_untouched(self):
        self.runner.state["phase"] = "enrolled"
        self.steps.verify.side_effect = rotation.RotationError("candidate failed")
        with self.assertRaisesRegex(rotation.RotationError, "candidate failed"):
            self.runner.run()
        self.steps.set_secret.assert_called_once_with(rotation.CANDIDATE, self.runner.new_key, NEW)
        self.assertEqual(self.runner.state["phase"], "enrolled")

    def test_failed_promotion_restores_outgoing_key_and_requires_a_retry(self):
        self.runner.state["phase"] = "promoting"
        self.steps.verify.side_effect = [rotation.RotationError("new primary failed"), None]
        with self.assertRaisesRegex(rotation.RotationError, "restored and verified"):
            self.runner.run()
        self.assertEqual(self.steps.mock_calls, [
            call.require_production_boundary(),
            call.set_secret(rotation.PRIMARY, self.runner.new_key, NEW),
            call.verify("primary", NEW),
            call.set_secret(rotation.PRIMARY, self.runner.old_key, OLD),
            call.verify("primary", OLD),
        ])
        self.assertEqual(self.runner.state["phase"], "candidate_verified")

    def test_retirement_is_explicit_and_requires_a_fresh_primary_check(self):
        self.runner.args.retire = True
        self.runner.state["phase"] = "verified"
        self.steps.gh.return_value = json.dumps([{"name": rotation.CANDIDATE}])
        self.runner.run()
        self.assertEqual(self.steps.mock_calls, [
            call.require_production_boundary(),
            call.verify("primary", NEW, require_separate_plan_identity=True),
            call.terraform(retire=True),
            call.gh("secret", "list", "--env", rotation.PRODUCTION_ENVIRONMENT, "--json", "name"),
            call.gh("secret", "delete", rotation.CANDIDATE, "--env", rotation.PRODUCTION_ENVIRONMENT),
        ])
        self.assertEqual(self.runner.state["phase"], "retired")

    def test_a_skipped_verification_job_does_not_count_as_a_success(self):
        self.runner.gh = Mock(side_effect=[
            "", json.dumps([{"databaseId": 42, "displayTitle": "Verify OCI deploy signer (request)"}]), "",
            json.dumps({"jobs": [{"name": "Verify OCI signer against production state and Vault",
                                  "conclusion": "skipped"}]}),
        ])
        with patch.object(rotation.secrets, "token_hex", return_value="request"):
            with self.assertRaisesRegex(rotation.RotationError, "did not execute"):
                rotation.Rotation.verify(self.runner, "primary", NEW, require_separate_plan_identity=True)
        self.assertIn("require_separate_plan_identity=true", self.runner.gh.call_args_list[0].args)
        self.runner.gh.assert_any_call("run", "watch", "42", "--exit-status")

    def test_boundary_failure_stops_before_sensitive_operations(self):
        self.steps.require_production_boundary.side_effect = rotation.RotationError("unsafe environment")
        with self.assertRaisesRegex(rotation.RotationError, "unsafe environment"):
            self.runner.run()
        self.assertEqual(self.steps.mock_calls, [call.require_production_boundary()])

    def test_production_boundary_requires_an_exact_main_branch_rule(self):
        environment = json.dumps({"deployment_branch_policy": {
            "custom_branch_policies": True, "protected_branches": False,
        }})
        with patch.object(rotation, "command", side_effect=[environment, "branch\tmain\n"]):
            self.runner.gh.return_value = "[]"
            rotation.Rotation.require_production_boundary(self.runner)
        for rules in ("", "branch\tmain\ntag\tmain\n", "branch\tmain\nbranch\trelease/*\n"):
            with self.subTest(rules=rules):
                with patch.object(rotation, "command", side_effect=[environment, rules]):
                    with self.assertRaisesRegex(rotation.RotationError, "Allow only the main branch"):
                        rotation.Rotation.require_production_boundary(self.runner)
        with patch.object(rotation, "command", return_value='{"deployment_branch_policy": null}'):
            with self.assertRaisesRegex(rotation.RotationError, "Restrict the GitHub production environment"):
                rotation.Rotation.require_production_boundary(self.runner)
        with patch.object(rotation, "command", side_effect=[environment, "branch\tmain\n"]):
            self.runner.gh.return_value = json.dumps([{"name": rotation.PRIMARY}])
            with self.assertRaisesRegex(rotation.RotationError, "exclusively"):
                rotation.Rotation.require_production_boundary(self.runner)

    def test_rotation_secret_writes_target_the_production_environment(self):
        with patch.object(rotation, "bundle", return_value="opaque test bundle"):
            rotation.Rotation.set_secret(self.runner, rotation.CANDIDATE, self.runner.new_key, NEW)
        self.steps.gh.assert_called_once_with(
            "secret", "set", rotation.CANDIDATE, "--env", rotation.PRODUCTION_ENVIRONMENT,
            data="opaque test bundle", context=f"Update GitHub secret {rotation.CANDIDATE}",
        )


if __name__ == "__main__":
    unittest.main()
