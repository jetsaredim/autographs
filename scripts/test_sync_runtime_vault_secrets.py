"""Fail-closed tests for runtime Vault initialization, rotation, and recovery."""

import base64
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import sync_runtime_vault_secrets as sync


IDS = {
    "admin_password_hash": "admin-id",
    "oracle_db_wallet_password": "wallet-id",
}
GITHUB_VALUES = {
    "AUTOGRAPHS_ADMIN_PASSWORD_HASH": "argon2-hash",
    "ORACLE_DB_WALLET_PASSWORD": "wallet-password",
}


class SyncRuntimeVaultSecretsTests(unittest.TestCase):
    def run_sync(self, mode, bundles, github_values=None):
        updates = []
        names = {}

        def current_bundle(_oci_bin, _config_file, secret_id, *, include_name=False):
            bundle = bundles[secret_id]
            return (*bundle, names.get(secret_id)) if include_name else bundle

        def command(argv):
            updates.append(argv)
            secret_id = argv[argv.index("--secret-id") + 1]
            payload = Path(argv[argv.index("--from-json") + 1].removeprefix("file://"))
            encoded = json.loads(payload.read_text())["secretContentContent"]
            bundles[secret_id] = (base64.b64decode(encoded), 2)
            names[secret_id] = argv[argv.index("--secret-content-name") + 1]
            return b"{}"

        with patch.dict(os.environ, github_values or GITHUB_VALUES), patch.object(sync, "secret_ids", return_value=IDS), patch.object(
            sync, "current_bundle", side_effect=current_bundle
        ), patch.object(sync, "command", side_effect=command):
            sync.sync(mode, "oci", "config")
        return updates

    def test_verify_matching_values_does_not_write(self):
        bundles = {"admin-id": (b"argon2-hash", 3), "wallet-id": (b"wallet-password", 4)}
        self.assertEqual(self.run_sync("verify", bundles), [])

    def test_verify_rejects_mismatch_without_writing(self):
        bundles = {"admin-id": (b"different", 3), "wallet-id": (b"wallet-password", 4)}
        with self.assertRaisesRegex(sync.SyncError, "differs from GitHub"):
            self.run_sync("verify", bundles)

    def test_bootstrap_replaces_only_exact_version_one_placeholders(self):
        bundles = {
            "admin-id": (b"AUTOGRAPHS_UNCONFIGURED_ADMIN_PASSWORD_HASH", 1),
            "wallet-id": (b"AUTOGRAPHS_UNCONFIGURED_ORACLE_DB_WALLET_PASSWORD", 1),
        }
        updates = self.run_sync("bootstrap", bundles)
        self.assertEqual(len(updates), 2)
        self.assertEqual(bundles["admin-id"], (b"argon2-hash", 2))
        self.assertEqual(bundles["wallet-id"], (b"wallet-password", 2))

    def test_bootstrap_preflight_rejects_unexpected_value_before_any_write(self):
        bundles = {
            "admin-id": (b"AUTOGRAPHS_UNCONFIGURED_ADMIN_PASSWORD_HASH", 1),
            "wallet-id": (b"different", 2),
        }
        with self.assertRaisesRegex(sync.SyncError, "differs from GitHub"):
            self.run_sync("bootstrap", bundles)
        self.assertEqual(bundles["admin-id"][1], 1)

    def test_bootstrap_is_idempotent_after_success(self):
        bundles = {"admin-id": (b"argon2-hash", 2), "wallet-id": (b"wallet-password", 2)}
        self.assertEqual(self.run_sync("bootstrap", bundles), [])

    def test_bootstrap_rejects_placeholder_as_github_source(self):
        bundles = {
            "admin-id": (b"AUTOGRAPHS_UNCONFIGURED_ADMIN_PASSWORD_HASH", 1),
            "wallet-id": (b"AUTOGRAPHS_UNCONFIGURED_ORACLE_DB_WALLET_PASSWORD", 1),
        }
        values = dict(GITHUB_VALUES)
        values["AUTOGRAPHS_ADMIN_PASSWORD_HASH"] = "AUTOGRAPHS_UNCONFIGURED_ADMIN_PASSWORD_HASH"
        with self.assertRaisesRegex(sync.SyncError, "invalid bootstrap placeholder"):
            self.run_sync("bootstrap", bundles, values)
        self.assertEqual(bundles["admin-id"][1], 1)

    def test_bootstrap_rejects_mismatched_version_one_value(self):
        bundles = {
            "admin-id": (b"unexpected-version-one-value", 1),
            "wallet-id": (b"AUTOGRAPHS_UNCONFIGURED_ORACLE_DB_WALLET_PASSWORD", 1),
        }
        with self.assertRaisesRegex(sync.SyncError, "differs from GitHub"):
            self.run_sync("bootstrap", bundles)
        self.assertEqual(bundles["wallet-id"][1], 1)


class VaultOnlyDriftTests(unittest.TestCase):
    def setUp(self):
        self.outputs = {"runtime_secret_ids": {"value": dict(IDS)}}
        self.bundles = {"admin-id": (b"argon2-hash", 2), "wallet-id": (b"wallet-password", 2)}
        self.enterContext(patch.dict(os.environ, GITHUB_VALUES))
        self.terraform = self.enterContext(patch.object(sync, "command", side_effect=self.fixture_command))

    def fixture_command(self, argv):
        if argv == ["terraform", "output", "-json"]:
            return json.dumps(self.outputs).encode()
        self.assertEqual(argv[:3], ["oci", "secrets", "secret-bundle"])
        self.assertEqual(argv[3], "get")
        self.assertEqual(argv[-2:], ["--stage", "CURRENT"])
        value, version = self.bundles[argv[argv.index("--secret-id") + 1]]
        return json.dumps({"data": {
            "secret-bundle-content": {"content": base64.b64encode(value).decode()},
            "version-number": version,
        }}).encode()

    def check(self):
        return sync.preflight_rotation("owner/repo", 42, "1" * 40, 0, "oci", "config")

    def test_initialized_vault_without_vm_passes(self):
        self.assertIsNone(self.check())
        self.assertEqual(self.terraform.call_count, 3)

    def test_missing_ids_report_incomplete_bootstrap(self):
        with self.subTest("missing entire output"):
            self.outputs.clear()
            with self.assertRaisesRegex(sync.SyncError, "bootstrap incomplete.*Terraform state"):
                self.check()
        with self.subTest("missing one ID"):
            self.outputs["runtime_secret_ids"] = {"value": {"admin_password_hash": "admin-id"}}
            with self.assertRaisesRegex(sync.SyncError, "bootstrap incomplete.*Terraform state"):
                self.check()

    def test_wallet_placeholder_reports_bootstrap_before_an_admin_drift(self):
        self.bundles["admin-id"] = (b"changed", 2)
        self.bundles["wallet-id"] = (b"AUTOGRAPHS_UNCONFIGURED_ORACLE_DB_WALLET_PASSWORD", 1)
        with self.assertRaisesRegex(sync.SyncError, "bootstrap incomplete.*oracle_db_wallet_password"):
            self.check()

    def test_initialized_vault_still_reports_drift(self):
        self.bundles["wallet-id"] = (b"changed", 2)
        with self.assertRaisesRegex(sync.SyncError, "GitHub and Vault differ for oracle_db_wallet_password"):
            self.check()


class WalletArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pem = cls.openssl(
            ["genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
             "-aes-256-cbc", "-pass", "pass:wallet-password"],
        )

    @staticmethod
    def openssl(arguments):
        return subprocess.run(["openssl", *arguments], capture_output=True, check=True).stdout

    def validate(self, *, pem, password="wallet-password"):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            for name in ("ewallet.p12", "cwallet.sso", "tnsnames.ora"):
                archive.writestr(name, b"fixture")
            if pem is not None:
                archive.writestr("ewallet.pem", pem)
        with patch.dict(os.environ, {
            "ORACLE_DB_WALLET_ZIP_BASE64": base64.b64encode(data.getvalue()).decode(),
            "ORACLE_DB_WALLET_PASSWORD": password,
        }):
            self.assertEqual(sync.wallet_archive(), data.getvalue())

    def test_encrypted_pem_opens_with_candidate_password(self):
        self.validate(pem=self.pem)

    def test_missing_or_unusable_pem_prevents_approval(self):
        for pem in (None, b"invalid", b"-----BEGIN PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----"):
            with self.subTest(pem=pem), self.assertRaisesRegex(sync.SyncError, "Wallet ZIP validation failed"):
                self.validate(pem=pem)

    def test_mismatched_pem_password_prevents_approval(self):
        with self.assertRaisesRegex(sync.SyncError, "Wallet ZIP validation failed"):
            self.validate(pem=self.pem, password="wrong-password")


class RuntimeVaultRotationTests(unittest.TestCase):
    credential = "admin_password_hash"
    repository = "owner/repo"
    pull_request = 42
    head = "1" * 40
    label_event = 60
    admin_candidate = "$argon2id$v=19$m=19456,t=2,p=1$testsalt$testcandidate"

    def setUp(self):
        self.bundles = {
            "admin-id": (b"previous-hash", 7, "previous"),
            "wallet-id": (b"wallet-password", 4, "initial-wallet"),
        }
        self.enterContext(patch.dict(os.environ, {
            **GITHUB_VALUES,
            "AUTOGRAPHS_ADMIN_PASSWORD_HASH": self.admin_candidate,
            "RUNTIME_SECRET_ROTATION_AUTH_KEY": "test-only-key-" * 3,
            "GITHUB_RUN_ID": "100",
        }))
        self.enterContext(patch.object(sync, "secret_ids", return_value=IDS))
        self.enterContext(patch.object(
            sync, "current_bundle", side_effect=lambda _, __, key, **kw: self.bundles[key],
        ))
        self.metadata = self.enterContext(patch.object(sync, "current_etag", return_value="etag-7"))
        self.write = self.enterContext(patch.object(sync, "update_current", return_value=8))
        self.validate_hash = self.enterContext(patch.object(sync, "validate_admin_hash"))

    def check(self, label_event=None):
        return sync.preflight_rotation(
            self.repository, self.pull_request, self.head,
            self.label_event if label_event is None else label_event, "oci", "config",
            admin_hash_validator="validator",
        )

    def apply(self, approval, *, head=None, label_event=None, merged_at=None, write=True):
        return sync.apply_rotation(
            approval, self.repository, self.pull_request, head or self.head,
            label_event or self.label_event,
            merged_at or datetime.now(timezone.utc).isoformat(), "oci", "config", write=write,
        )

    def test_ci_flags_live_drift_without_label_and_a_labeled_check_never_writes(self):
        with self.assertRaisesRegex(sync.SyncError, "Add approved-secret-rotation"):
            self.check(label_event=0)
        self.validate_hash.assert_called_once_with("validator", self.admin_candidate.encode())
        approval = self.check()
        self.assertEqual(self.validate_hash.call_count, 2)
        self.assertNotIn(self.admin_candidate, json.dumps(approval))
        self.apply(approval, write=False)
        self.write.assert_not_called()
        self.metadata.assert_not_called()
        self.apply(approval)
        self.write.assert_called_once_with(
            "oci", "config", "admin-id", self.credential, self.admin_candidate.encode(), 7,
            "rotation", etag="etag-7",
        )
        self.metadata.assert_called_once_with("oci", "config", "admin-id", 7)
        self.assertEqual(self.validate_hash.call_count, 2)

    def test_invalid_hash_cannot_get_a_receipt_even_with_approval_label(self):
        self.validate_hash.side_effect = sync.SyncError("invalid hash")
        for label_event in (0, self.label_event):
            with self.assertRaisesRegex(sync.SyncError, "invalid hash"):
                self.check(label_event=label_event)
        self.write.assert_not_called()

    def test_no_drift_passes_without_an_approval(self):
        self.bundles["admin-id"] = (self.admin_candidate.encode(), 7, "already-matches")
        self.assertIsNone(self.check(label_event=0))
        self.write.assert_not_called()

    def test_changed_head_label_or_merge_time_prevents_writes(self):
        approval = self.check()
        for changes in ({"head": "2" * 40}, {"label_event": 61}, {"merged_at": "2020-01-01T00:00:00Z"}):
            with self.subTest(changes=changes), self.assertRaisesRegex(sync.SyncError, "merged PR"):
                self.apply(approval, **changes)
        self.write.assert_not_called()

    def test_changed_vault_version_or_github_value_prevents_writes(self):
        approval = self.check()
        with patch.dict(os.environ, {"AUTOGRAPHS_ADMIN_PASSWORD_HASH": self.admin_candidate + "new"}):
            with self.assertRaisesRegex(sync.SyncError, "candidate changed"):
                self.apply(approval)
        self.bundles["admin-id"] = (b"another-hash", 8, "different-writer")
        with self.assertRaisesRegex(sync.SyncError, "Vault version changed"):
            self.apply(approval)
        self.write.assert_not_called()

    def test_approval_binds_wallet_archive_as_well_as_password(self):
        self.bundles["admin-id"] = (self.admin_candidate.encode(), 7, "already-matches")
        with patch.dict(os.environ, {"ORACLE_DB_WALLET_PASSWORD": "new-wallet-password"}), patch.object(
            sync, "wallet_archive", side_effect=[b"checked-archive", b"changed-archive"]
        ):
            approval = self.check()
            with self.assertRaisesRegex(sync.SyncError, "candidate changed"):
                self.apply(approval)
        self.write.assert_not_called()

    def test_cli_wallet_validation_exports_private_archive_and_authenticated_version_without_writing(self):
        self.bundles["admin-id"] = (self.admin_candidate.encode(), 7, "already-matches")
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"ORACLE_DB_WALLET_PASSWORD": "new-wallet-password"},
        ), patch.object(sync, "wallet_archive", return_value=b"checked-archive"):
            directory = Path(directory)
            approval = directory / "approval.json"
            approval.write_text(json.dumps({
                "approval": self.check(),
                "pull_request": self.pull_request,
                "head": self.head,
                "label_event": self.label_event,
                "merged_at": datetime.now(timezone.utc).isoformat(),
            }))
            wallet = directory / "wallet.b64"
            output = directory / "github-output"
            logs = io.StringIO()
            with patch("sys.argv", [
                "sync_runtime_vault_secrets.py", "rotation-validate", "--repository", self.repository,
                "--oci-bin", "oci", "--oci-config-file", "config", "--approval", str(approval),
                "--wallet-output", str(wallet), "--github-output", str(output),
            ]), contextlib.redirect_stdout(logs):
                self.assertEqual(sync.main(), 0)
            self.assertEqual(base64.b64decode(wallet.read_bytes(), validate=True), b"checked-archive")
            self.assertEqual(wallet.stat().st_mode & 0o777, 0o600)
            self.assertEqual(output.read_text(), "previous_version=4\ncurrent_version=4\n")
            self.assertNotIn("new-wallet-password", logs.getvalue())
        self.write.assert_not_called()
        self.metadata.assert_not_called()

    def test_original_approval_cannot_reapply_rotation_after_recovery(self):
        self.bundles["admin-id"] = (self.admin_candidate.encode(), 7, "already-matches")
        with patch.dict(os.environ, {"ORACLE_DB_WALLET_PASSWORD": "new-wallet-password"}), patch.object(
            sync, "wallet_archive", return_value=b"checked-archive"
        ):
            approval = self.check()
            self.bundles["wallet-id"] = (b"wallet-password", 6, "github-wallet-recovery-100-v4")
            with self.assertRaisesRegex(sync.SyncError, "Vault version changed"):
                self.apply(approval)
        self.write.assert_not_called()

    def test_retry_reuses_only_the_version_written_by_the_same_merge_run(self):
        approval = self.check()
        value = self.admin_candidate.encode()
        self.bundles["admin-id"] = (value, 8, "another-run")
        with self.assertRaisesRegex(sync.SyncError, "Vault version changed"):
            self.apply(approval)
        self.write.assert_not_called()
        self.bundles["admin-id"] = (b"previous-hash", 7, "previous")

        def record_write(_oci, _config, secret_id, name, candidate, version, operation, *, etag):
            self.assertEqual(etag, "etag-7")
            self.bundles[secret_id] = (candidate, version + 1, sync.write_version_name(operation, name))
            return version + 1

        self.write.side_effect = record_write
        with patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "1"}):
            self.apply(approval)
        self.assertEqual(self.bundles["admin-id"], (value, 8, "github-rotation-100-admin_password_hash"))
        with patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "2"}):
            self.apply(approval, write=False)
            self.apply(approval)
        self.write.assert_called_once()
        self.metadata.assert_called_once()

    def test_preflight_rejects_drift_in_both_manual_credentials(self):
        self.bundles["wallet-id"] = (b"unexpected", 4, "unexpected")
        with self.assertRaisesRegex(sync.SyncError, "Stage one at a time"):
            self.check()
        self.write.assert_not_called()


class WalletRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.secret_versions = {
            4: (b"wallet-password", "initial-wallet"),
            7: (b"candidate-password", "github-rotation-100-oracle_db_wallet_password"),
        }
        self.current_version = 7
        self.rejected_etag = False
        self.writes = []
        self.enterContext(patch.object(sync, "command", side_effect=self.fixture_command))

    def fixture_command(self, argv):
        if argv == ["terraform", "output", "-json"]:
            return json.dumps({"runtime_secret_ids": {"value": IDS}}).encode()
        self.assertEqual(argv[argv.index("--secret-id") + 1], "wallet-id")
        if argv[:4] == ["oci", "secrets", "secret-bundle", "get"]:
            if "--version-number" in argv:
                version = int(argv[argv.index("--version-number") + 1])
            else:
                self.assertEqual(argv[-2:], ["--stage", "CURRENT"])
                version = self.current_version
            contents, name = self.secret_versions[version]
            return json.dumps({"data": {
                "secret-bundle-content": {"content": base64.b64encode(contents).decode()},
                "version-number": version,
                "version-name": name,
            }}).encode()
        if argv[:4] == ["oci", "vault", "secret", "get"]:
            return json.dumps({
                "data": {"current-version-number": self.current_version},
                "etag": f"etag-{self.current_version}",
            }).encode()
        self.assertEqual(argv[:4], ["oci", "vault", "secret", "update-base64"])
        self.assertEqual(argv[argv.index("--if-match") + 1], f"etag-{self.current_version}")
        self.assertNotIn("--secret-content-content", argv)
        if self.rejected_etag:
            raise sync.SyncError("fixture precondition failed")
        payload = Path(argv[argv.index("--from-json") + 1].removeprefix("file://"))
        contents = base64.b64decode(json.loads(payload.read_text())["secretContentContent"])
        version_name = argv[argv.index("--secret-content-name") + 1]
        self.writes.append(version_name)
        self.current_version += 1
        self.secret_versions[self.current_version] = (contents, version_name)
        return b"{}"

    def recover(self, **options):
        return sync.recover_wallet("oci", "config", "100", 4, **options)

    def test_read_only_check_and_guarded_recovery_restore_exact_prior_version_once(self):
        self.assertEqual(self.recover(write=False), 7)
        self.assertFalse(self.writes)
        self.assertEqual(self.recover(expected_current_version=7), 8)
        self.assertEqual(self.secret_versions[8], (b"wallet-password", "github-wallet-recovery-100-v4"))
        self.assertEqual(self.recover(write=False), 8)
        self.assertEqual(self.recover(), 8)
        self.assertEqual(self.writes, ["github-wallet-recovery-100-v4"])

    def test_another_writer_or_mismatched_version_cannot_be_restored(self):
        with self.assertRaisesRegex(sync.SyncError, "not owned"):
            self.recover(expected_current_version=6)
        self.secret_versions[7] = (b"candidate-password", "github-rotation-200-oracle_db_wallet_password")
        with self.assertRaisesRegex(sync.SyncError, "not owned"):
            self.recover(write=False)
        with self.assertRaisesRegex(sync.SyncError, "not owned"):
            self.recover()
        self.assertFalse(self.writes)

    def test_existing_restore_name_with_wrong_value_is_rejected(self):
        self.secret_versions[8] = (b"unexpected", "github-wallet-recovery-100-v4")
        self.current_version = 8
        with self.assertRaisesRegex(sync.SyncError, "does not match the recorded prior version"):
            self.recover()
        self.assertFalse(self.writes)

    def test_etag_conflict_cannot_write_recovery(self):
        self.rejected_etag = True
        with self.assertRaisesRegex(sync.SyncError, "precondition failed"):
            self.recover()
        self.assertFalse(self.writes)


if __name__ == "__main__":
    unittest.main()
