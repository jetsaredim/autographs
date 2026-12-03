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
        self.expected = {"run": "42", "previous_version": 7, "release": "v1.2.3", "digest": "sha256:" + "a" * 64}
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

    def test_unsupported_installed_image_cannot_start_controller_during_probe(self):
        inspect = subprocess.CompletedProcess([], 0, stdout="<no value>")
        with patch.object(Path, "read_text", return_value="Image=controller:image\n"), \
                patch.object(wallet.subprocess, "run", return_value=inspect) as run:
            with self.assertRaisesRegex(wallet.RotationError, "controller release with the Oracle wallet probe"):
                wallet.probe(self.root, self.active)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][:3], ["podman", "image", "inspect"])
