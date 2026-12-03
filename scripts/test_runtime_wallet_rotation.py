import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
HOST_FILES = ROOT / "deploy/ansible/roles/autographs_deploy/files"
sys.path.insert(0, str(HOST_FILES))
try:
    import exchange_wallet_directories
    import runtime_wallet_rotation as wallet
finally:
    sys.path.remove(str(HOST_FILES))


class RuntimeWalletRotationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.active = self.root / "wallet"
        self.active.mkdir()
        (self.active / "tnsnames.ora").write_text("expected service descriptor")
        (self.active / "sqlnet.ora").write_text("trusted client config")
        (self.active / "ewallet.pem").write_text("previous wallet")
        self.private = self.root / "private"
        self.private.mkdir()
        self.directory = self.private / "wallet-rotation"
        self.record = self.directory / "state.json"
        self.expected = {
            "run": "42", "previous_version": 7, "release": "v1.2.3",
            "digest": "sha256:" + "a" * 64, "source": "1" * 40,
        }
        self.domain = "media-probe.invalid"
        self.current_version = 9
        self.freeze = self.private / "publish-freeze.json"
        self.terminal = wallet.receipt_path(self.root, self.expected["run"])
        self.image = "registry.example/controller:v1.2.2"
        self.runtime = {"version": "v1.2.2", "image": self.image, "image_id": "sha256:" + "e" * 64}
        self.archive = self.root / "candidate.b64"
        self.password_file = self.root / "password"

    def write_candidate(self, descriptor):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("tnsnames.ora", descriptor)
            archive.writestr("ewallet.pem", "candidate wallet")
            archive.writestr("sqlnet.ora", "untrusted client config")
        self.archive.write_bytes(base64.b64encode(buffer.getvalue()))

    def prepare(self, current_version=7):
        wallet.prepare(
            self.root, self.directory, self.record, self.expected,
            self.archive, self.password_file, current_version,
        )

    def begin_cutover(self):
        self.directory.mkdir()
        (self.directory / "previous").mkdir()
        (self.directory / "previous/ewallet.pem").write_text("previous wallet")
        published = self.root / "static"
        (published / "releases/before-rotation").mkdir(parents=True)
        (published / "current").symlink_to("releases/before-rotation")
        self.freeze.write_text(json.dumps({
            "release_tag": self.expected["release"], "controller_digest": self.expected["digest"],
            "current_target": "releases/before-rotation", "current_manifest_sha256": "a",
            "history_digest": "b", "marker_digest": "c", "old_container_id": "original-controller",
        }))
        wallet.write_record(self.record, {
            **self.expected, "freeze_digest": wallet.require_freeze(self.root, self.expected),
            "oracle_identity": "known-good",
            "oracle_proof": {"current_version": self.current_version, "runtime": self.runtime},
        })

    def record_completion(self):
        with patch.object(wallet, "publication_state", return_value="reopened"), \
                patch.object(wallet, "runtime_identity", return_value=self.runtime):
            wallet.complete(self.root, self.directory, self.record, self.expected, self.current_version, self.domain)

    def classify(self, *, current_version=None):
        return wallet.classify(
            self.root, self.directory, self.record, self.expected,
            self.current_version if current_version is None else current_version, self.domain,
        )

    def test_different_network_definition_never_probes_candidate(self):
        self.write_candidate("wrong database")
        with patch.object(wallet, "probe", return_value="trusted") as probe:
            with self.assertRaisesRegex(wallet.RotationError, "trusted Oracle network"):
                self.prepare()
        probe.assert_called_once_with(self.root, self.active)
        self.assertFalse(self.record.exists())

    def test_stage_uses_trusted_client_config_and_requires_live_oracle_identity(self):
        self.write_candidate("expected service descriptor")

        def query(_root, staged, password=None):
            self.assertEqual((staged / "sqlnet.ora").read_text(), "trusted client config")
            return "wrong-identity" if password else "known-good"

        with patch.object(wallet, "probe", side_effect=query):
            with self.assertRaisesRegex(wallet.RotationError, "different Oracle database"):
                self.prepare()
        self.assertFalse(self.record.exists())

    def test_replay_retains_original_wallet_after_installation(self):
        self.write_candidate("expected service descriptor")
        with patch.object(wallet, "probe", return_value="known-good") as probe:
            self.prepare()
            self.assertEqual(wallet.read_json(self.record)["previous_version"], 7)
            (self.active / "ewallet.pem").write_text("newly installed wallet")
            self.prepare(current_version=8)
        self.assertEqual(probe.call_count, 3)
        self.assertEqual((self.directory / "previous/ewallet.pem").read_text(), "previous wallet")

    def test_cannot_reconstruct_an_old_wallet_after_vault_advanced(self):
        self.write_candidate("expected service descriptor")
        with patch.object(wallet, "probe") as probe:
            with self.assertRaisesRegex(wallet.RotationError, "Cannot reconstruct"):
                self.prepare(current_version=8)
        probe.assert_not_called()

    def test_restore_replaces_live_wallet_and_retains_previous_pair(self):
        self.write_candidate("expected service descriptor")
        with patch.object(wallet, "probe", return_value="known-good"):
            self.prepare()
        (self.active / "ewallet.pem").write_text("newly installed wallet")
        with patch.dict(sys.modules, {"exchange_wallet_directories": exchange_wallet_directories}):
            wallet.restore_wallet(self.root, self.directory)
            wallet.restore_wallet(self.root, self.directory)
        self.assertEqual((self.active / "ewallet.pem").read_text(), "previous wallet")
        self.assertEqual((self.directory / "previous/ewallet.pem").read_text(), "previous wallet")

    def test_freeze_fingerprint_rejects_changed_publication_state(self):
        freeze = {
            "release_tag": self.expected["release"], "controller_digest": self.expected["digest"],
            "current_target": "releases/current", "current_manifest_sha256": "a",
            "history_digest": "b", "marker_digest": "c", "audit_timestamp": 1,
        }
        path = self.private / "publish-freeze.json"
        path.write_text(json.dumps(freeze))
        fingerprint = wallet.require_freeze(self.root, self.expected)
        record = {**self.expected, "freeze_digest": fingerprint}
        path.write_text(json.dumps({**freeze, "audit_timestamp": 2}))
        self.assertEqual(wallet.require_freeze(self.root, record), fingerprint)
        path.write_text(json.dumps({**freeze, "history_digest": "different"}))
        with self.assertRaisesRegex(wallet.RotationError, "freeze changed"):
            wallet.require_freeze(self.root, record)

    def test_wallet_completion_requires_the_matching_oracle_proof(self):
        self.begin_cutover()
        record = wallet.read_json(self.record)
        record["oracle_proof"]["current_version"] = self.current_version - 1
        wallet.write_record(self.record, record)
        with self.assertRaisesRegex(wallet.RotationError, "requires matching Oracle"):
            self.record_completion()
        self.assertFalse(self.terminal.exists())
        self.assertTrue(self.freeze.exists())

    def test_verify_records_matching_oracle_runtime_and_version_before_unfreeze(self):
        self.begin_cutover()
        record = wallet.read_json(self.record)
        record.pop("oracle_proof")
        wallet.write_record(self.record, record)
        with patch.object(wallet, "probe", return_value="known-good"), \
                patch.object(wallet, "runtime_identity", return_value=self.runtime), \
                patch("sys.argv", [
                    "runtime_wallet_rotation.py", "verify", "--root", str(self.root), "--domain", self.domain,
                    "--run", self.expected["run"], "--previous-version", str(self.expected["previous_version"]),
                    "--current-version", str(self.current_version), "--release", self.expected["release"],
                    "--digest", self.expected["digest"], "--source", self.expected["source"],
                ]):
            self.assertEqual(wallet.main(), 0)
        self.assertEqual(wallet.read_json(self.record)["oracle_proof"], {
            "current_version": self.current_version, "runtime": self.runtime,
        })
        self.assertFalse(self.terminal.exists())

    def test_interrupted_unfreeze_without_receipt_refuses_reopened_routes(self):
        self.begin_cutover()
        with patch.object(wallet, "publication_state", return_value="reopened"):
            with self.assertRaisesRegex(wallet.RotationError, "reopened without"):
                self.classify()
        self.assertTrue(self.freeze.exists())
        self.assertTrue((self.directory / "previous/ewallet.pem").exists())

    def test_active_frozen_retry_retains_original_proof_and_backup(self):
        self.begin_cutover()
        with patch.object(wallet, "publication_state", return_value="frozen"), \
                patch.object(wallet, "runtime_identity") as runtime:
            self.assertEqual(self.classify(), "frozen")
        runtime.assert_not_called()
        self.assertTrue(self.freeze.exists())

    def test_canceled_after_receipt_reconciles_leftover_and_ignores_later_publish(self):
        self.begin_cutover()
        self.record_completion()
        published = self.root / "static"
        (published / "releases/after-rotation").mkdir(parents=True)
        (published / "next").symlink_to("releases/after-rotation")
        (published / "next").replace(published / "current")
        with patch.object(wallet, "publication_state", return_value="reopened"), \
                patch.object(wallet, "runtime_identity", return_value=self.runtime):
            self.assertEqual(self.classify(), "complete")
            self.assertEqual(self.classify(), "complete")
        self.assertFalse(self.freeze.exists())
        self.assertEqual((published / "current").readlink(), Path("releases/after-rotation"))
        self.assertTrue((self.directory / "previous/ewallet.pem").exists())
        self.assertEqual(wallet.read_json(self.terminal)["current_version"], self.current_version)

    def test_receipt_rejects_refrozen_route_different_runtime_or_current_and_conflicting_freeze(self):
        self.begin_cutover()
        self.record_completion()
        with patch.object(wallet, "publication_state") as routes:
            with self.assertRaisesRegex(wallet.RotationError, "belongs to a different run"):
                self.classify(current_version=self.current_version + 1)
        routes.assert_not_called()
        with patch.object(wallet, "publication_state", return_value="frozen"):
            with self.assertRaisesRegex(wallet.RotationError, "does not match the reopened runtime"):
                self.classify()
        with patch.object(wallet, "publication_state", return_value="reopened"), \
                patch.object(wallet, "runtime_identity", return_value={**self.runtime, "image_id": "other"}):
            with self.assertRaisesRegex(wallet.RotationError, "does not match the reopened runtime"):
                self.classify()
        freeze = wallet.read_json(self.freeze)
        freeze["old_container_id"] = "different-controller"
        wallet.write_record(self.freeze, freeze)
        with patch.object(wallet, "publication_state", return_value="reopened"), \
                patch.object(wallet, "runtime_identity", return_value=self.runtime):
            with self.assertRaisesRegex(wallet.RotationError, "conflicting leftover freeze"):
                self.classify()
        self.assertTrue(self.freeze.exists())

    def test_cleanup_recovers_after_backup_deletion_and_retains_terminal_receipt(self):
        self.begin_cutover()
        self.record_completion()
        self.freeze.unlink()
        previous = self.directory / "previous"
        (previous / "ewallet.pem").unlink()
        previous.rmdir()
        for _ in range(2):
            wallet.finish(self.root, self.directory, self.record, self.expected, self.current_version)
        self.assertFalse(self.directory.exists())
        self.assertTrue(self.terminal.exists())
        with patch.object(wallet, "publication_state", return_value="reopened"), \
                patch.object(wallet, "runtime_identity", return_value=self.runtime):
            self.assertEqual(self.classify(), "complete")

    def test_route_classification_requires_managed_frozen_body_or_exact_reopened_statuses(self):
        fixture = [
            ("503", "Publishing temporarily unavailable"),
            ("503", "Publishing temporarily unavailable"),
        ]
        with patch.object(wallet, "local_caddy", side_effect=fixture) as origin:
            self.assertEqual(wallet.publication_state(self.domain), "frozen")
        self.assertEqual(origin.call_count, 2)
        for responses in (
            [fixture[0], ("503", "Service Unavailable")],
            [fixture[0], ("401", "")],
            [("401", ""), ("403", ""), ("403", "")],
        ):
            with self.subTest(responses=responses), patch.object(wallet, "local_caddy", side_effect=responses):
                with self.assertRaisesRegex(wallet.RotationError, "do not prove"):
                    wallet.publication_state(self.domain)
        with patch.object(wallet, "local_caddy", side_effect=[("401", ""), ("403", ""), ("401", "")]) as origin:
            self.assertEqual(wallet.publication_state(self.domain), "reopened")
        origin.assert_called_with(self.domain, "GET", "/admin/api/publish/status")

    def test_runtime_proof_checks_installed_digest_source_running_image_and_local_release(self):
        environment = self.root / "env"
        environment.mkdir()
        (environment / "app.env").write_text(
            f"AUTOGRAPHS_REPO_VERSION={self.expected['release']}\n"
            f"AUTOGRAPHS_CONTROLLER_VERSION={self.runtime['version']}\n"
            f"AUTOGRAPHS_CONTROLLER_DIGEST={self.expected['digest']}\n"
            f"AUTOGRAPHS_SOURCE_REVISION={self.expected['source']}\n"
            f"AUTOGRAPHS_CONTROLLER_IMAGE={self.image}\n"
        )
        health = {
            "release": {"repoVersion": self.expected["release"], "sourceRevision": self.expected["source"],
                        "controllerVersion": self.runtime["version"], "controllerImage": self.image},
            "controllerDbProvider": "oracle", "oracleConfigured": True,
        }
        result = subprocess.CompletedProcess([], 0, stdout=self.runtime["image_id"] + "\n")
        with patch.object(wallet.subprocess, "run", return_value=result), \
                patch.object(wallet, "local_caddy", return_value=("200", json.dumps(health))):
            self.assertEqual(wallet.runtime_identity(self.root, self.expected, self.domain), self.runtime)
            with self.assertRaisesRegex(wallet.RotationError, "Installed controller"):
                wallet.runtime_identity(self.root, {**self.expected, "source": "0" * 40}, self.domain)
        health["release"]["sourceRevision"] = "0" * 40
        with patch.object(wallet.subprocess, "run", return_value=result), \
                patch.object(wallet, "local_caddy", return_value=("200", json.dumps(health))):
            with self.assertRaisesRegex(wallet.RotationError, "Local Caddy origin"):
                wallet.runtime_identity(self.root, self.expected, self.domain)

    def test_unsupported_installed_image_cannot_start_controller_during_probe(self):
        inspect = subprocess.CompletedProcess([], 0, stdout="<no value>")
        with patch.object(Path, "read_text", return_value="Image=controller:image\n"), \
                patch.object(wallet.subprocess, "run", return_value=inspect) as run:
            with self.assertRaisesRegex(wallet.RotationError, "controller release with the Oracle wallet probe"):
                wallet.probe(self.root, self.active)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][:3], ["podman", "image", "inspect"])
