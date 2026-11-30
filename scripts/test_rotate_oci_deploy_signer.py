import json
from pathlib import Path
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


class RotationSequenceTests(unittest.TestCase):
    def setUp(self):
        self.runner = rotation.Rotation.__new__(rotation.Rotation)
        self.runner.state = {"phase": "new", "old_fingerprint": OLD, "new_fingerprint": NEW}
        self.runner.args = SimpleNamespace(retire=False, terraform="terraform")
        self.runner.old_key = Path("old.pem")
        self.runner.new_key = Path("new.pem")
        self.steps = Mock()
        for name in ("verify", "set_secret", "terraform", "gh"):
            setattr(self.runner, name, getattr(self.steps, name))
        self.runner.save = Mock(side_effect=lambda phase: self.runner.state.update(phase=phase))
        self.enterContext(patch.object(rotation, "command", return_value="ocid1.user.oc1..deploy"))

    def test_candidate_passes_before_primary_changes(self):
        self.runner.run()
        self.assertEqual(self.steps.mock_calls, [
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
            call.verify("primary", NEW),
            call.terraform(retire=True),
            call.gh("secret", "list", "--json", "name"),
            call.gh("secret", "delete", rotation.CANDIDATE),
        ])
        self.assertEqual(self.runner.state["phase"], "retired")

    def test_a_skipped_verification_job_does_not_count_as_a_success(self):
        self.runner.gh = Mock(side_effect=[
            "", json.dumps([{"databaseId": 42, "displayTitle": "Verify OCI deploy signer (request)"}]), "",
            json.dumps({"jobs": [{"name": "Verify OCI signer against production state and Vault",
                                  "conclusion": "skipped"}]}),
        ])
        with patch.object(rotation.secrets, "token_hex", return_value="request"),                 self.assertRaisesRegex(rotation.RotationError, "did not execute"):
            rotation.Rotation.verify(self.runner, "candidate", NEW)
        self.runner.gh.assert_any_call("run", "watch", "42", "--exit-status")


if __name__ == "__main__":
    unittest.main()
