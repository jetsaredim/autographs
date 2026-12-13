#!/usr/bin/env python3

import base64
import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest

import yaml
from unittest.mock import Mock, patch
from pathlib import Path


SCRIPT_PATH = Path(__file__).with_name("cleanup-ghcr-images.py")
spec = importlib.util.spec_from_file_location("cleanup_ghcr_images", SCRIPT_PATH)
cleanup_ghcr_images = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(cleanup_ghcr_images)


def no_children(_version):
    return []


def make_version(version_id, name, tags, created_at="2020-01-01T00:00:00Z"):
    return {
        "id": version_id,
        "name": name,
        "created_at": created_at,
        "metadata": {"container": {"tags": tags}},
    }


def ids_to_delete(result):
    return sorted(version["id"] for version, reasons in result if not reasons)


REPOSITORY = "ghcr.io/example/autographs/controller"


def tag(number):
    return f"v{number}.0.0"


def digest(number):
    return f"sha256:{number:064x}"


def image(number):
    return f"{REPOSITORY}:{tag(number)}"


def reference(number, reason="deployment history"):
    return cleanup_ghcr_images.ImageReference(tag(number), digest(number), reason)


def package(number, tags=None, date="2020-01-01T00:00:00Z"):
    return make_version(number, digest(number), [tag(number)] if tags is None else tags, date)


def ledger(active, previous=None):
    result = {"deployedControllerVersion": tag(active), "deployedControllerDigest": digest(active)}
    if previous:
        result.update(previousControllerVersion=tag(previous), previousControllerDigest=digest(previous))
    return result


class CleanupGhcrImagesTests(unittest.TestCase):
    def test_history_uses_deployment_order_and_deduplicates_reuse_and_rollback(self):
        statuses = [
            ledger(2, previous=5),
            ledger(5),
            ledger(5),
            ledger(4),
            ledger(3),
        ]

        def git(*args):
            if args[0] == "rev-parse":
                return "false"
            if args[0] == "log":
                self.assertIn("--first-parent", args)
                self.assertIn("refs/remotes/origin/main", args)
                return "0\n1\n2\n3\n4"
            revision = args[1].split(":")[0]
            return json.dumps(statuses[0 if revision == "refs/remotes/origin/main" else int(revision)])

        with patch.object(cleanup_ghcr_images, "git", side_effect=git):
            references = cleanup_ghcr_images.deployment_references(3)

        self.assertEqual([reference.tag for reference in references], [tag(2), tag(5), tag(5), tag(4)])

    def test_shallow_history_cannot_authorize_deletion(self):
        with patch.object(cleanup_ghcr_images, "git", return_value="true"):
            with self.assertRaisesRegex(RuntimeError, "Full main history"):
                cleanup_ghcr_images.deployment_references(3)

    def test_pre_digest_ledger_entries_cannot_fill_the_retention_window(self):
        results = ["false", json.dumps(ledger(2)), "legacy", json.dumps({"deployedControllerVersion": tag(1)})]
        with patch.object(cleanup_ghcr_images, "git", side_effect=results):
            with self.assertRaisesRegex(ValueError, "predates recorded digests"):
                cleanup_ghcr_images.deployment_references(2)

    def test_failed_status_write_retains_all_three_runtime_references(self):
        versions = [package(number) for number in range(1, 9)]
        history = [reference(8, "ledger active"), reference(7, "ledger previous"), reference(6)]
        runtime = {"running": [image(1), digest(1)], "current": [image(2), digest(2)], "previous": [image(3), digest(3)]}
        with self.runtime_snapshot(runtime):
            runtime_refs = cleanup_ghcr_images.runtime_references(REPOSITORY, history)
        result = self.select(versions, history + runtime_refs)
        self.assertEqual(ids_to_delete(result), [4, 5])

    def test_running_platform_digest_retains_parent_and_transitive_children(self):
        versions = [package(1), package(2, tags=[]), package(3, tags=[]), package(4, tags=[])]
        children = {digest(1): [digest(2)], digest(2): [digest(3)]}
        running = cleanup_ghcr_images.ImageReference(tag(1), digest(3), "VM running", True)
        result = self.select(versions, [running], resolver=lambda v: children.get(v["name"], []))
        self.assertEqual(ids_to_delete(result), [4])

    def test_registry_upload_order_does_not_determine_rollback_window(self):
        versions = [package(1), package(2), package(3), package(4, date="2025-01-01T00:00:00Z")]
        result = self.select(versions, [reference(1), reference(2), reference(3)])
        self.assertEqual(ids_to_delete(result), [4])

    def test_age_protected_tag_and_draft_tag_keep_their_children(self):
        versions = [package(1), package(2, date="2025-01-01T00:00:00Z"), package(3), package(4),
                    package(5, tags=[]), package(6, tags=[]), package(7, tags=[]), package(8)]
        children = {digest(2): [digest(5)], digest(3): [digest(6)], digest(4): [digest(7)]}
        result = self.select(
            versions, [reference(1)], cutoff=1_700_000_000, protected={tag(3)},
            drafts={tag(4), tag(99)}, resolver=lambda v: children.get(v["name"], []),
        )
        self.assertEqual(ids_to_delete(result), [8])

    def test_paginated_drafts_protect_pending_tag_and_reused_manifest_image(self):
        pages = [[{"draft": False}], [
            {"draft": True, "tag_name": tag(9), "assets": []},
            {"draft": True, "tag_name": tag(10), "assets": [{"name": "release-manifest.json", "id": 123}]},
        ]]
        manifest = {"repositoryVersion": tag(10), "controller": {"tag": tag(2), "digest": digest(2)}}
        with patch.object(cleanup_ghcr_images, "gh_api", side_effect=[json.dumps(pages), json.dumps(manifest)]) as api:
            tags, references = cleanup_ghcr_images.draft_protections("example/autographs")
        self.assertEqual(tags, {tag(9), tag(10)})
        self.assertEqual(references, [reference(2, "draft " + tag(10))])
        api.assert_called_with("-H", "Accept: application/octet-stream", "repos/example/autographs/releases/assets/123")

    def test_registry_failures_and_ambiguous_runtime_evidence_make_zero_deletions(self):
        scenarios = [
            (None, [package(1), package(2)], no_children),
            ({}, [package(1), package(2)], no_children),
            ({"running": [image(1), digest(1)], "current": [image(1), digest(1)], "previous": [image(2), digest(3)]},
             [package(1), package(2)], no_children),
            ({"running": [image(1), digest(1)], "current": [image(1), digest(1)], "previous": [image(2), digest(2)]},
             [package(1), package(2)], Mock(side_effect=RuntimeError("manifest unavailable"))),
            ({"running": [image(1), digest(1)], "current": [image(1), digest(1)], "previous": [image(2), digest(2)]},
             [package(1), package(3)], no_children),
        ]
        for snapshot, versions, resolver in scenarios:
            with self.subTest(snapshot=snapshot, versions=versions):
                code, output, delete = self.run_cleanup(snapshot, versions, resolver=resolver)
                self.assertEqual(code, 1)
                self.assertIn("inventory unverified", output)
                delete.assert_not_called()

    def test_preview_permits_unverified_inventory(self):
        code, output, delete = self.run_cleanup({}, [package(1)], dry_run="true")
        self.assertEqual(code, 0)
        self.assertIn("inventory unverified", output)
        self.assertNotIn("Would delete", output)
        delete.assert_not_called()

    def test_verified_deletion_and_preview(self):
        snapshot = {"running": [image(1), digest(1)], "current": [image(1), digest(1)], "previous": ["", ""]}
        for dry_run in ("true", "false"):
            with self.subTest(dry_run=dry_run):
                code, output, delete = self.run_cleanup(snapshot, [package(1), package(2)], dry_run=dry_run)
                self.assertEqual(code, 0)
                if dry_run == "true":
                    self.assertIn("Would delete GHCR version 2", output)
                    delete.assert_not_called()
                else:
                    self.assertIn("Deleted GHCR version 2", output)
                    self.assertEqual([call.args[-1] for call in delete.call_args_list], ["2"])

    def test_branch_cannot_delete_even_if_dry_run_is_disabled(self):
        snapshot = {"running": [image(1), digest(1)], "current": [image(1), digest(1)], "previous": ["", ""]}
        code, output, delete = self.run_cleanup(
            snapshot, [package(1), package(2)], github_ref="refs/heads/feature",
        )
        self.assertEqual(code, 0)
        self.assertIn("Would delete GHCR version 2", output)
        delete.assert_not_called()

    def test_runtime_probe_reads_only_image_metadata(self):
        probe_path = Path(__file__).parents[1] / "deploy/ansible/playbooks/files/read-controller-images.py"
        probe_spec = importlib.util.spec_from_file_location("runtime_image_probe", probe_path)
        probe = importlib.util.module_from_spec(probe_spec)
        probe_spec.loader.exec_module(probe)
        with tempfile.TemporaryDirectory() as tmp:
            app_env = Path(tmp) / "app.env"
            app_env.write_text(f"""AUTOGRAPHS_CONTROLLER_IMAGE={image(1)}
AUTOGRAPHS_CONTROLLER_DIGEST={digest(1)}
AUTOGRAPHS_PREVIOUS_CONTROLLER_IMAGE={image(2)}
AUTOGRAPHS_PREVIOUS_CONTROLLER_DIGEST={digest(2)}
PRIVATE_VALUE=example
""")
            with patch.object(probe.subprocess, "check_output", return_value=f"true {image(3)} {digest(3)}"):
                self.assertEqual(probe.read_images(app_env), {
                    "running": [image(3), digest(3)], "current": [image(1), digest(1)],
                    "previous": [image(2), digest(2)],
                })
            with patch.object(probe.subprocess, "check_output", return_value=f"false {image(3)} {digest(3)}"):
                with self.assertRaisesRegex(ValueError, "not running"):
                    probe.read_images(app_env)

    def test_workflow_reads_main_under_the_lock_and_requires_successful_probe(self):
        workflow_path = Path(__file__).parents[1] / ".github/workflows/image-cleanup.yml"
        workflow = yaml.load(workflow_path.read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(workflow["concurrency"]["group"], "deploy-production")
        self.assertEqual(workflow["on"]["workflow_dispatch"]["inputs"]["dry_run"]["default"], "false")
        self.assertIn("github.ref != 'refs/heads/main' && 'true'", workflow["env"]["IMAGE_CLEANUP_DRY_RUN"])
        resolution = workflow["jobs"]["resolve-runtime"]
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.dry_run == 'true'", resolution["if"])
        self.assertEqual(resolution["outputs"]["run_attempt"], "${{ github.run_attempt }}")
        resolver = resolution["steps"][-1]
        self.assertEqual(resolver["uses"], "./.github/actions/resolve-runtime-ip")
        self.assertEqual(set(resolver["with"]), {"oci-object-storage-namespace"})
        runtime = workflow["jobs"]["runtime-cleanup"]
        self.assertEqual(runtime["needs"], "resolve-runtime")
        self.assertEqual(runtime["if"], "needs.resolve-runtime.outputs.run_attempt == github.run_attempt")
        self.assertEqual(runtime["outputs"]["run_attempt"], "${{ github.run_attempt }}")
        self.assertEqual(runtime["outputs"]["runtime_images"], "${{ steps.runtime-images.outputs.inventory }}")
        _, local_cleanup, export = runtime["steps"]
        self.assertEqual(local_cleanup["with"]["playbook"], "playbooks/system-cleanup.yml")
        self.assertIn("autographs_ghcr_collect_runtime_images=", local_cleanup["with"]["options"])
        playbook_path = Path(__file__).parents[1] / "deploy/ansible" / local_cleanup["with"]["playbook"]
        play = yaml.load(playbook_path.read_text(), Loader=yaml.BaseLoader)[0]
        self.assertIn("autographs_system_cleanup", play["roles"])
        self.assertEqual(play["post_tasks"][0]["ansible.builtin.import_tasks"],
                         "tasks/collect-ghcr-runtime-images.yml")
        self.assertIn("jq -ce .", export["run"])
        job = workflow["jobs"]["ghcr-cleanup"]
        self.assertEqual(job["needs"], "runtime-cleanup")
        self.assertIn("refs/heads/main", job["if"])
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.dry_run == 'true'", job["if"])
        checkout, cleanup = job["steps"]
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(checkout["with"]["fetch-depth"], "0")
        references = cleanup["env"]["GHCR_CLEANUP_RUNTIME_REFERENCES"]
        self.assertIn("needs.runtime-cleanup.result == 'success'", references)
        self.assertIn("needs.runtime-cleanup.outputs.run_attempt == github.run_attempt", references)
        self.assertIn("needs.runtime-cleanup.outputs.runtime_images", references)
        self.assertNotIn("runtime_public_ip", yaml.safe_dump(job))
        self.assertNotIn("DEPLOY_SSH_PRIVATE_KEY", yaml.safe_dump(job))

    @staticmethod
    @contextlib.contextmanager
    def runtime_snapshot(snapshot):
        if snapshot is None:
            yield
            return
        with patch.dict(os.environ, {"GHCR_CLEANUP_RUNTIME_REFERENCES": json.dumps(snapshot)}):
            yield

    def run_cleanup(self, snapshot, versions, resolver=no_children, dry_run="false", github_ref="refs/heads/main"):
        output = io.StringIO()
        env = {"GITHUB_TOKEN": "mock", "GITHUB_REPOSITORY": "example/autographs", "GITHUB_REF": github_ref,
               "GHCR_IMAGE_REPOSITORY": REPOSITORY, "GHCR_CLEANUP_DRY_RUN": dry_run}
        with patch.dict(os.environ, env, clear=True), self.runtime_snapshot(snapshot), contextlib.redirect_stdout(output):
            with (
                patch.object(cleanup_ghcr_images, "deployment_references", return_value=[reference(1)]),
                patch.object(cleanup_ghcr_images, "list_package_versions", return_value=versions),
                patch.object(cleanup_ghcr_images, "draft_protections", return_value=(set(), [])),
                patch.object(cleanup_ghcr_images, "make_child_resolver", return_value=resolver),
                patch.object(cleanup_ghcr_images, "delete_package_version", return_value=True) as delete,
            ):
                code = cleanup_ghcr_images.main()
        return code, output.getvalue(), delete

    @staticmethod
    def select(versions, references, cutoff=float("inf"), protected=None, drafts=None, resolver=no_children):
        return cleanup_ghcr_images.select_versions(versions, references, cutoff, protected or set(), drafts or set(), resolver)

    def test_delete_package_version_distinguishes_deleted_missing_and_failed(self):
        package_info = {"owner": "example", "package_name": "controller", "owner_kind": "users"}
        with patch.object(cleanup_ghcr_images, "github_request", return_value=(204, {}, "")):
            self.assertTrue(cleanup_ghcr_images.delete_package_version("t", package_info, "1"))
        with patch.object(cleanup_ghcr_images, "github_request", return_value=(404, {}, "")):
            self.assertFalse(cleanup_ghcr_images.delete_package_version("t", package_info, "1"))
        with patch.object(cleanup_ghcr_images, "github_request", return_value=(500, {}, "boom")):
            with self.assertRaises(RuntimeError):
                cleanup_ghcr_images.delete_package_version("t", package_info, "1")

    def test_child_resolver_reads_index_children_from_registry(self):
        package_info = {"owner": "Example", "package_name": "autographs/controller", "owner_kind": "users"}
        index = {"schemaVersion": 2, "manifests": [{"digest": digest(1)}, {"digest": digest(2)}]}
        calls = []

        def fake_get(url, headers):
            calls.append((url, headers))
            if url.startswith("https://ghcr.io/token"):
                return 200, json.dumps({"token": "registry-token"})
            return 200, json.dumps(index)

        with patch.dict(os.environ, {"GITHUB_ACTOR": "octo"}, clear=True), patch.object(cleanup_ghcr_images, "http_get", side_effect=fake_get):
            resolve = cleanup_ghcr_images.make_child_resolver("gh-token", package_info)
            children = resolve({"name": "sha256:index"})
            resolve({"name": "sha256:index"})

        self.assertEqual(children, [digest(1), digest(2)])
        token_url, token_headers = calls[0]
        self.assertIn("repository%3Aexample%2Fautographs%2Fcontroller%3Apull", token_url)
        expected_basic = base64.b64encode(b"octo:gh-token").decode()
        self.assertEqual(token_headers["Authorization"], f"Basic {expected_basic}")
        manifest_url, manifest_headers = calls[1]
        self.assertEqual(manifest_url, "https://ghcr.io/v2/example/autographs/controller/manifests/sha256:index")
        self.assertEqual(manifest_headers["Authorization"], "Bearer registry-token")
        self.assertIn("application/vnd.oci.image.index.v1+json", manifest_headers["Accept"])
        # the registry token is fetched once and reused
        self.assertEqual(sum(1 for url, _ in calls if url.startswith("https://ghcr.io/token")), 1)

    def test_child_resolver_returns_nothing_for_a_plain_image_manifest(self):
        package_info = {"owner": "example", "package_name": "controller", "owner_kind": "users"}

        def fake_get(url, headers):
            if url.startswith("https://ghcr.io/token"):
                return 200, json.dumps({"token": "t"})
            return 200, json.dumps({"schemaVersion": 2, "config": {}, "layers": []})

        with patch.object(cleanup_ghcr_images, "http_get", side_effect=fake_get):
            resolve = cleanup_ghcr_images.make_child_resolver("gh-token", package_info)
            self.assertEqual(resolve({"name": "sha256:image"}), [])

    def test_child_resolver_raises_when_manifest_cannot_be_read(self):
        package_info = {"owner": "example", "package_name": "controller", "owner_kind": "users"}

        def fake_get(url, headers):
            if url.startswith("https://ghcr.io/token"):
                return 200, json.dumps({"token": "t"})
            return 404, "not found"

        with patch.object(cleanup_ghcr_images, "http_get", side_effect=fake_get):
            resolve = cleanup_ghcr_images.make_child_resolver("gh-token", package_info)
            with self.assertRaises(RuntimeError):
                resolve({"name": "sha256:missing"})

    def test_child_resolver_raises_when_registry_token_is_refused(self):
        package_info = {"owner": "example", "package_name": "controller", "owner_kind": "users"}
        with patch.object(cleanup_ghcr_images, "http_get", return_value=(401, "denied")):
            resolve = cleanup_ghcr_images.make_child_resolver("gh-token", package_info)
            with self.assertRaises(RuntimeError):
                resolve({"name": "sha256:index"})



if __name__ == "__main__":
    unittest.main()
