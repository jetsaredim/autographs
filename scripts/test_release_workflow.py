#!/usr/bin/env python3

"""Structural regression tests for the privileged production release graph."""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github/workflows/deploy.yml"
CI_WORKFLOW_PATH = ROOT / ".github/workflows/ci.yml"
FIXTURE_PATH = ROOT / "scripts/test-fixtures/release-workflow/cases.json"
ROLE_TASKS_PATH = ROOT / "deploy/ansible/roles/autographs_deploy/tasks/main.yml"
APP_ENV_PATH = ROOT / "deploy/ansible/roles/autographs_deploy/templates/app.env.j2"
ROLLBACK_PATH = ROOT / "deploy/ansible/playbooks/controller-rollback.yml"
DOCKER_BAKE_PATH = ROOT / ".github/docker-bake.hcl"
RECOVERY_SCRIPT_PATH = ROOT / "scripts/retry_recovery.py"
RECOVERY_CONTRACT_PATH = ROOT / "scripts/retry-recovery-contracts.json"
RELEASE_SCRIPT_PATH = ROOT / "scripts/release.py"

recovery_spec = importlib.util.spec_from_file_location(
    "retry_recovery", RECOVERY_SCRIPT_PATH
)
retry_recovery = importlib.util.module_from_spec(recovery_spec)
assert recovery_spec.loader is not None
recovery_spec.loader.exec_module(retry_recovery)

release_spec = importlib.util.spec_from_file_location("release", RELEASE_SCRIPT_PATH)
release = importlib.util.module_from_spec(release_spec)
assert release_spec.loader is not None
release_spec.loader.exec_module(release)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def git_bytes(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    ).stdout


def write_file(repo: Path, path: str, content: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def make_recovery_repo(allowed_path: str, extra_paths: list[str]) -> tuple[Path, str, str]:
    repo = Path(tempfile.mkdtemp())
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Recovery Tests")
    git(repo, "config", "user.email", "recovery-tests@example.invalid")
    write_file(repo, allowed_path, "broken\n")
    for path in extra_paths:
        write_file(repo, path, "release\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "release source")
    git(repo, "tag", "v1.0.0")
    source = git(repo, "rev-parse", "HEAD")
    write_file(repo, allowed_path, "fixed\n")
    for path in extra_paths:
        write_file(repo, path, "later main\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "recovery candidate")
    recovery = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "--detach", source)
    return repo, source, recovery


def write_recovery_contract(
    repo: Path, recovery_revision: str, allowed_path: str
) -> Path:
    digest = hashlib.sha256(
        git_bytes(repo, "show", f"{recovery_revision}:{allowed_path}")
    ).hexdigest()
    contract = {
        "schemaVersion": 1,
        "releases": {
            "v1.0.0": {
                "recoveryRevision": recovery_revision,
                "approvedFiles": {allowed_path: f"sha256:{digest}"},
            }
        },
    }
    path = repo / "recovery-contract.json"
    path.write_text(json.dumps(contract), encoding="utf-8")
    return path


def load_workflow() -> dict:
    return yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def named_steps(job: dict) -> list[dict]:
    return [step for step in job.get("steps", []) if isinstance(step, dict) and step.get("name")]


class ReleaseWorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load_workflow()
        cls.cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.release_job = cls.workflow["jobs"]["release"]
        cls.production_job = cls.workflow["jobs"]["production"]
        cls.release_steps = {step["name"]: step for step in named_steps(cls.release_job)}
        cls.production_steps = {
            step["name"]: step for step in named_steps(cls.production_job)
        }
        cls.production_step_names = [
            step["name"] for step in named_steps(cls.production_job)
        ]

    def assert_ordered(self, expected: list[str]):
        indexes = [self.production_step_names.index(name) for name in expected]
        self.assertEqual(indexes, sorted(indexes), expected)

    def assert_action_repository(self, step: dict, repository: str) -> None:
        self.assertRegex(step["uses"], rf"^{re.escape(repository)}@[^@]+$")

    def test_ci_scopes_expensive_jobs_without_skipping_required_checks(self):
        ci = yaml.load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        jobs = ci["jobs"]
        classifier = next(step["run"] for step in jobs["impact"]["steps"]
                          if step.get("name") == "Classify changed paths")
        jq_filter = classifier.split("jq -r '", 1)[1].split("' --arg head_ref", 1)[0]
        expected = {
            "docs/phase-08-posture-findings.md": set(),
            "controller/src/main.rs": {"controller-image", "controller-checks", "dockerfile-checks"},
            "infra/terraform/main.tf": {"controller-checks", "terraform-checks"},
            "deploy/ansible/playbooks/deploy.yml": {"controller-checks", "ansible-checks"},
            "quality/ast-grep/rules/no-distributed-env-read.yml": {"controller-checks"},
            "docs/cdn-cache-contract.md": {"controller-checks"},
            "docs/deployment-runbook.md": {"controller-checks"},
            ".gitignore": {"controller-checks"},
            ".github/.env.github.example": {"controller-checks"},
            ".github/workflows/deploy.yml": {"controller-checks", "terraform-checks", "ansible-checks"},
            ".github/workflows/ci.yml": {
                "controller-image", "controller-checks", "terraform-checks",
                "ansible-checks", "dockerfile-checks",
            },
        }
        for path, enabled in expected.items():
            with self.subTest(path=path):
                classification = release._classify_paths([path])
                result = subprocess.run(["jq", "-r", "--arg", "head_ref", "feature-branch", jq_filter],
                                        input=json.dumps(classification),
                                        text=True, capture_output=True, check=True)
                outputs = dict(line.split("=", 1) for line in result.stdout.splitlines())
                self.assertEqual({name for name, value in outputs.items() if value == "true"}, enabled)
        release_result = subprocess.run(
            ["jq", "-r", "--arg", "head_ref", "release-please--branches--main--components--autographs", jq_filter],
            input=json.dumps(release._classify_paths(["docs/phase-08-posture-findings.md"])),
            text=True, capture_output=True, check=True,
        )
        self.assertIn("terraform-checks=true", release_result.stdout)
        for name, output in {
            "controller-checks": "controller-checks",
            "terraform-checks": "terraform-checks",
            "validate-ansible": "ansible-checks",
            "dockerfile-checks": "dockerfile-checks",
            "image-build": "controller-image",
        }.items():
            job = jobs[name]
            self.assertEqual(job["needs"], "impact")
            self.assertIn("needs.impact.result != 'success'", job["if"])
            self.assertIn(f"needs.impact.outputs.{output} == 'true'", job["if"])
        self.assertNotIn("paths", ci["on"]["pull_request"])
        self.assertIn("'controller-checks=true'", classifier)

    def test_normal_push_gating(self):
        case = self.cases["normal_push_gating"]
        release_names = [step["name"] for step in named_steps(self.release_job)]
        indexes = [release_names.index(name) for name in case["release_steps"]]
        self.assertEqual(indexes, sorted(indexes))
        condition = self.production_job.get("if", "")
        for term in case["production_condition_terms"]:
            self.assertIn(term, condition)
        self.assertNotIn("release", self.workflow["on"])

    def test_secret_rotation_is_read_only_until_the_controller_is_frozen_and_stopped(self):
        source = WORKFLOW_PATH.parent
        check = yaml.load((source / "ci-runtime-secrets.yml").read_text(), Loader=yaml.BaseLoader)
        reused = yaml.load((source / "runtime-secret-rotation.yml").read_text(), Loader=yaml.BaseLoader)
        caller = self.workflow["jobs"]["runtime-secrets"]
        self.assertEqual(check["jobs"]["drift"]["with"]["mode"], "check")
        self.assertIn("pull_request_target", check["on"])
        self.assertEqual(caller["with"]["mode"], "resolve")
        self.assertEqual(self.release_job["needs"], "runtime-secrets")
        self.assertNotIn("issues", reused["on"])
        job = reused["jobs"]["rotation"]
        checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout"))
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        self.assertFalse(any("rotation-apply" in step.get("run", "") for step in job["steps"]))
        self.assertFalse(any(step.get("uses") == "./.github/actions/resolve-runtime-ip" for step in job["steps"]))
        rotation_steps = {step["name"]: step for step in named_steps(job)}
        state_init = rotation_steps["Initialize Terraform state for the Vault drift check"]
        self.assertEqual(state_init["working-directory"], "infra/terraform")
        self.assertIn('key=envs/prod/terraform.tfstate', state_init["run"])
        self.assertLess(list(rotation_steps).index(state_init["name"]),
                        list(rotation_steps).index("Check the candidate in OCI Vault"))
        frozen = "Freeze and verify publisher cutover preflight"
        stopped = "Prove the frozen controller is stopped before rotating Vault"
        update = "Apply the approved rotation while the controller is stopped"
        resume = "Start and verify the current controller after credential-only rotation"
        unfreeze = "Explicitly unfreeze verified production publication"
        self.assert_ordered([
            "Revalidate approved rotation before taking the controller down",
            frozen, stopped, update, resume, "Run full deployment",
            "Verify deployment health", unfreeze,
        ])
        steps = self.production_steps
        self.assertIn("steps.publish_freeze_preflight.outcome == 'success'", steps[stopped]["if"])
        self.assertIn("steps.rotation_stopped.outcome == 'success'", steps[update]["if"])
        self.assertIn("steps.wallet_bind.outcome == 'success'", steps[update]["if"])
        self.assertIn("steps.wallet_verify.outcome == 'success'", steps[unfreeze]["if"])
        self.assert_ordered([
            "Prove the candidate wallet before freezing publication", frozen, stopped,
            "Bind the previous wallet to the active freeze", update,
            "Verify the installed wallet against Oracle", unfreeze,
            "Validate release completion gate", "Commit production release status",
            "Publish GitHub Release", "Remove the previous wallet after successful rotation",
        ])
        self.assertIn("steps.cutover.outputs.mode == 'rotation'", steps[resume]["if"])
        self.assertIn("steps.rotation_apply.outcome == 'success'", steps[resume]["if"])
        deploy = steps["Run full deployment"]
        self.assertIn("steps.cutover.outputs.mode == 'release'", deploy["if"])
        self.assertIn("steps.rotation_apply.outcome == 'success'", deploy["if"])
        for step in (steps[resume], deploy):
            self.assertEqual(step["env"]["AUTOGRAPHS_VERIFIED_WALLET_FILE"],
                             "${{ steps.rotation_apply.outputs.wallet_file }}")
        self.assertIn("steps.rotation_resume.outcome == 'success'", steps[unfreeze]["if"])
        self.assertIn("steps.deployment_health.outputs.verified == 'true'", steps[unfreeze]["if"])

    def test_rotation_and_unfreeze_verify_the_same_local_caddy_origin(self):
        playbooks = ROOT / "deploy/ansible/playbooks"
        shared_probe = "../roles/autographs_deploy/tasks/controller_health_at_origin.yml"
        for name in ("rotate-runtime-secret.yml", "publish-unfreeze.yml"):
            play = yaml.load((playbooks / name).read_text(), Loader=yaml.BaseLoader)[0]
            probe = next(task for task in play["tasks"] if task.get("ansible.builtin.import_tasks") == shared_probe)
            if name == "rotate-runtime-secret.yml":
                self.assertIn("rotation_resume", probe["tags"])
                self.assertEqual(probe["vars"]["autographs_deploy_origin_health_retries"], "30")
        shared_tasks = yaml.load((playbooks / shared_probe).read_text(), Loader=yaml.BaseLoader)
        argv = shared_tasks[0]["ansible.builtin.command"]["argv"]
        self.assertEqual(argv[argv.index("--resolve") + 1], "{{ autographs_deploy_domain }}:443:127.0.0.1")
        self.assertEqual(argv[-1], "https://{{ autographs_deploy_domain }}/admin/api/health")
        resume = self.production_steps["Start and verify the current controller after credential-only rotation"]
        for variable in ("autographs_deploy_domain", "autographs_deploy_source_revision",
                         "autographs_deploy_deployed_controller_version", "autographs_deploy_controller_media_storage_provider"):
            self.assertIn(f"--extra-vars {variable}=", resume["with"]["options"])

    def test_merge_rotation_uses_the_reviewed_pr_head_and_latest_premerge_label(self):
        workflow = yaml.load(
            (WORKFLOW_PATH.parent / "runtime-secret-rotation.yml").read_text(), Loader=yaml.BaseLoader,
        )
        resolver = next(step["run"] for step in workflow["jobs"]["resolve"]["steps"] if step.get("id") == "request")
        rotation = workflow["jobs"]["rotation"]
        check = next(step["run"] for step in rotation["steps"]
                     if step.get("name") == "Check the candidate in OCI Vault")
        self.assertEqual(rotation["environment"], "production")
        self.assertIn("github.event_name == 'pull_request_target'", rotation["if"])
        self.assertIn("github.ref == 'refs/heads/main'", rotation["if"])
        steps = {step["name"]: step for step in rotation["steps"]}
        checkout = steps["Check out trusted base or merged code"]
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(checkout["with"]["persist-credentials"], "false")
        names = list(steps)
        self.assertLess(names.index("Load OCI deploy signing key"),
                        names.index("Initialize Terraform state for the Vault drift check"))
        self.assertNotIn("environment", workflow["jobs"]["resolve"])
        head, merged_sha = "a" * 40, "b" * 40
        merged_at = "2026-11-25T12:30:00Z"
        label = "approved-secret-rotation"
        label_event = {"id": 41, "event": "labeled", "label": {"name": label},
                       "actor": {"login": "owner"}, "created_at": "2026-11-25T12:20:00Z"}
        pr = {
            "merged_at": merged_at, "merge_commit_sha": merged_sha, "number": 123,
            "base": {"ref": "main"}, "head": {"sha": head, "repo": {"full_name": "owner/repo"}},
            "user": {"login": "owner"}, "labels": [{"name": label}],
        }

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            fake_gh = directory / "gh"
            fake_gh.write_text(
                '#!/bin/bash\ncase "$2" in\n'
                '  comment) cat > "$RUNNER_TEMP/comment-body";;\n'
                '  */events) cat "$RUNNER_TEMP/events";;\n'
                '  */comments) cat "$RUNNER_TEMP/comments";;\n'
                '  */pulls) cat "$RUNNER_TEMP/pulls";;\n'
                '  *) exit 1;;\nesac\n'
            )
            fake_gh.chmod(0o700)
            fake_python = directory / "python3"
            fake_python.write_text(
                '#!/bin/bash\n'
                'if [[ "$1" == scripts/resolve_runtime_secret_approval.py ]]; then '
                'exec "$FIXTURE_PYTHON" "$@"; fi\nshift\nexec "$FIXTURE_PYTHON" -c \'\n'
                "import os\n"
                "from unittest.mock import patch\n"
                "from scripts import sync_runtime_vault_secrets as rotation\n"
                'record = {"request": {"head": os.environ["PR_HEAD"], '
                '"label_event": int(os.environ["LABEL_EVENT"]), '
                '"credential": "admin_password_hash", "version": 7, '
                '"repository": "owner/repo", "pull_request": 123}, "signature": "a" * 64}\n'
                'with patch.object(rotation, "preflight_rotation", return_value=record):\n'
                '    raise SystemExit(rotation.main())\n'
                '\' "$@"\n'
            )
            fake_python.chmod(0o700)
            env = {
                **os.environ, "PATH": f"{temp}:{os.environ['PATH']}", "RUNNER_TEMP": temp,
                "GITHUB_OUTPUT": str(directory / "output"), "MODE": "resolve", "OWNER": "owner",
                "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": merged_sha,
                "GITHUB_REPOSITORY": "owner/repo", "APPROVAL_LABEL": label,
                "FIXTURE_PYTHON": sys.executable, "PYTHONPATH": str(ROOT), "ROTATION_PR": "123",
                "LABEL_EVENT": "41", "LABEL_PRESENT": "true", "GITHUB_REPOSITORY_OWNER": "owner",
            }

            def comment(checked_head):
                result = subprocess.run(["bash", "-c", check], cwd=ROOT / "infra/terraform",
                                        env={**env, "PR_HEAD": checked_head}, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return {"id": 1, "body": (directory / "comment-body").read_text(),
                        "created_at": "2026-11-25T12:25:00Z", "user": {"login": "github-actions[bot]"}}

            checked_receipt = comment(head)
            for event, receipt, expected in [
                (label_event, checked_receipt, True),
                (label_event, comment("c" * 40), False),
                ({**label_event, "id": 42}, checked_receipt, False),
                ({**label_event, "created_at": "2026-11-25T12:31:00Z"}, checked_receipt, True),
            ]:
                with self.subTest(event=event, receipt=receipt):
                    for filename, data in {"pulls": [pr], "events": [event], "comments": [receipt]}.items():
                        (directory / filename).write_text(json.dumps([data]))
                    (directory / "output").write_text("")
                    result = subprocess.run(["bash", "-c", resolver], env=env, capture_output=True, text=True)
                    self.assertEqual(result.returncode == 0, expected, result.stderr)
                    if expected:
                        lines = (directory / "output").read_text().splitlines()
                        self.assertEqual(len(lines), 1)
                        value = lines[0].removeprefix("approval=")
                        if event["created_at"] > merged_at:
                            self.assertEqual(value, "")
                        else:
                            self.assertEqual(json.loads(value)["head"], head)

    def test_rotation_resume_requires_the_original_automatic_run(self):
        request = self.production_steps["Resolve release request"]["run"]
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            gh = directory / "gh"
            gh.write_text('#!/bin/bash\n[[ "$1 $2 $3 $4 $5" == '
                          '"release view v1.1.0 --json isDraft,tagName" ]] || exit 2\n'
                          'printf \'%s\\n\' \'{"tagName":"v1.1.0","isDraft":true}\'\n')
            gh.chmod(0o700)
            output = directory / "output"
            env = {
                **os.environ, "PATH": f"{temp}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(output),
                "AUTOMATIC_TAG": "v1.1.0", "AUTOMATIC_RELEASE_CREATED": "true",
                "DISPATCH_OPERATION": "retry", "DISPATCH_TAG": "v1.1.0",
                "GITHUB_REF": "refs/heads/main",
            }
            for event, attempt, approval, resume in (
                ("push", "1", "approved", "false"),
                ("push", "2", "", "false"),
                ("workflow_dispatch", "2", "approved", "false"),
                ("push", "2", "approved", "true"),
            ):
                with self.subTest(event=event, attempt=attempt, approval=bool(approval)):
                    output.write_text("")
                    result = subprocess.run(
                        ["bash", "-c", request],
                        env={**env, "GITHUB_EVENT_NAME": event, "GITHUB_RUN_ATTEMPT": attempt,
                             "ROTATION_APPROVAL": approval},
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"resume_rotation={resume}", output.read_text().splitlines())

    def test_published_release_intake_only_accepts_original_wallet_rerun(self):
        request = self.production_steps["Resolve release request"]["run"]
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            gh = Path(temp) / "gh"
            gh.write_text("""#!/bin/bash
printf '%s\n' '{"tagName":"v1.1.0","isDraft":false}'
""")
            gh.chmod(0o700)
            env = {
                **os.environ, "PATH": f"{temp}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(output),
                "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "push", "GITHUB_RUN_ATTEMPT": "2",
                "AUTOMATIC_TAG": "v1.1.0", "AUTOMATIC_RELEASE_CREATED": "true",
            }
            for credential, attempt, allowed in (
                ("oracle_db_wallet_password", "2", True),
                ("oracle_db_wallet_password", "1", False),
                ("admin_password_hash", "2", False),
            ):
                with self.subTest(credential=credential, attempt=attempt):
                    output.write_text("")
                    approval = json.dumps({"approval": {"request": {"credential": credential}}})
                    result = subprocess.run(
                        ["bash", "-c", request], env={**env, "GITHUB_RUN_ATTEMPT": attempt,
                                                      "ROTATION_APPROVAL": approval},
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode == 0, allowed, result.stderr)
                    self.assertEqual("already_published=true" in output.read_text(), allowed)

    def test_rotation_rerun_verifies_existing_image_before_reuse(self):
        run = self.production_steps["Resolve controller image plan"]["run"]
        repo, _, source = make_recovery_repo("controller/src/main.rs", [])
        self.addCleanup(shutil.rmtree, repo)
        git(repo, "checkout", "main")
        git(repo, "tag", "v1.1.0")
        write_file(repo, "scripts/release.py", RELEASE_SCRIPT_PATH.read_text())
        docker = repo / "bin/docker"
        write_file(repo, "bin/docker", """#!/bin/bash
set -eu
[[ "$1 $2 $3 $4" == "buildx imagetools inspect ghcr.io/owner/controller:v1.1.0" ]] || exit 2
if [[ "$#" == 4 ]]; then
  exit 0
fi
[[ "$5" == --format ]] || exit 2
case "$6" in
  '{{json .Image.Config.Labels}}')
    jq -n --arg revision "$IMAGE_SOURCE" --arg version "$IMAGE_VERSION" \
      '{"org.opencontainers.image.revision":$revision,"org.opencontainers.image.version":$version}';;
  '{{json .Manifest}}') jq -n --arg digest "$IMAGE_DIGEST" '{digest:$digest}';;
  *) exit 2;;
esac
""")
        docker.chmod(0o700)
        digest = "sha256:" + "c" * 64
        write_file(repo, "release-assets/release-manifest.json", json.dumps({
            "controller": {"tag": "v1.1.0", "digest": digest}, "controllerChanged": True,
        }))
        output = repo / "output"
        env = {
            **os.environ, "PATH": f"{docker.parent}:{os.environ['PATH']}", "RUNNER_TEMP": str(repo),
            "GITHUB_OUTPUT": str(output), "OPERATION": "automatic", "RELEASE_TAG": "v1.1.0",
            "SOURCE_REVISION": source, "GHCR_CONTROLLER_IMAGE_REPOSITORY": "ghcr.io/owner/controller",
            "IMAGE_SOURCE": source, "IMAGE_VERSION": "v1.1.0", "IMAGE_DIGEST": digest,
            "RETRY_MANIFEST_FOUND": "false", "RESUME_ROTATION": "true",
        }
        for changes, error in (
            ({}, None),
            ({"RETRY_MANIFEST_FOUND": "true"}, None),
            ({"RESUME_ROTATION": "false"}, "already exists"),
            ({"IMAGE_SOURCE": "0" * 40}, "does not match"),
            ({"IMAGE_VERSION": "v1.0.0"}, "Existing image version"),
            ({"RETRY_MANIFEST_FOUND": "true", "IMAGE_DIGEST": "sha256:" + "d" * 64}, "digest"),
        ):
            with self.subTest(changes=changes):
                output.write_text("")
                result = subprocess.run(["bash", "-c", run], cwd=repo, env={**env, **changes},
                                        capture_output=True, text=True)
                if error:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                    self.assertEqual(output.read_text(), "")
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("build_required=false", output.read_text().splitlines())

    def test_manual_retry_rejects_rotation_approved_at_the_merge(self):
        step = self.production_steps["Require original deployment run for an approved rotation"]
        self.assertEqual(step["if"], "steps.request.outputs.operation == 'retry'")
        self.assert_ordered(["Validate selected release source", step["name"], "Prepare retry recovery contract"])
        self.assertIn(".vault-automation/scripts/resolve_runtime_secret_approval.py require-original-run", step["run"])
        self.assertIn('--merge-sha "$SOURCE_REVISION"', step["run"])
        checkout = self.production_steps["Checkout current Vault and signing-key automation"]
        self.assertIn("scripts/resolve_runtime_secret_approval.py", checkout["with"]["sparse-checkout"])

    def test_wallet_recovery_shares_production_locks_and_checks_ownership_before_write(self):
        workflow = yaml.load(
            (WORKFLOW_PATH.parent / "runtime-wallet-recovery.yml").read_text(), Loader=yaml.BaseLoader,
        )
        self.assertEqual(workflow["concurrency"]["group"], self.workflow["concurrency"]["group"])
        self.assertEqual(workflow["concurrency"]["queue"], "max")
        job = workflow["jobs"]["recover"]
        self.assertEqual(job["concurrency"]["group"], self.production_job["concurrency"]["group"])
        self.assertEqual(job["concurrency"]["queue"], "max")
        self.assertEqual(job["environment"], "production")
        self.assertIn("github.repository_owner", job["if"])
        recovery_signer = next(
            step for step in job["steps"] if step["name"] == "Load the production OCI signing key"
        )
        deploy_signer = self.production_steps["Load OCI deploy signing key"]
        for name in ("OCI_CLI_USER_OCID", "OCI_TENANCY_OCID", "OCI_FINGERPRINT"):
            with self.subTest(name=name):
                self.assertEqual(recovery_signer["env"][name], "${{ secrets." + name + " }}")
                self.assertEqual(recovery_signer["env"][name], deploy_signer["env"][name])
        steps = [step["name"] for step in job["steps"]]
        self.assertEqual(steps[-5:-1], [
            "Check Vault ownership before stopping the controller",
            "Verify the VM recovery record and stop the controller",
            "Restore the recorded previous Vault wallet password",
            "Restore the previous wallet and verify Oracle and the controller",
        ])

    def test_wallet_bootstrap_retry_requires_verified_release_and_authoritative_database(self):
        tasks = yaml.safe_load(
            (ROOT / "deploy/ansible/roles/autographs_deploy/tasks/wallet.yml").read_text(),
        )
        role = json.dumps(tasks)
        self.assertIn("autographs_deploy_existing_wallet", role)
        self.assertIn("autographs_deploy_verified_wallet_file", role)
        self.assertIn("autographs_deploy_wallet_bootstrap_retry", role)
        self.assertIn("autographs_deploy_bootstrap_database_id", role)
        for name in ("Freeze and verify publisher cutover preflight", "Run full deployment"):
            options = self.production_steps[name]["with"]["options"]
            self.assertIn("steps.retry_recovery.outputs.verified == 'true'", options)
            self.assertIn("steps.terraform_apply.outputs.autonomous_database_id", options)

    def test_completed_wallet_replay_uses_only_saved_bookkeeping(self):
        probe = "Classify the original wallet cutover before mutating production"
        decision = "Require terminal wallet proof before replaying a published release"
        self.assert_ordered([probe, decision, "Terraform apply",
                             "Freeze and verify publisher cutover preflight",
                             "Validate release completion gate", "Publish GitHub Release"])
        for name in (
            "Terraform apply", "Prove the candidate wallet before freezing publication",
            "Freeze and verify publisher cutover preflight", "Run full deployment",
            "Verify deployment health",
        ):
            self.assertIn("steps.wallet_replay.outputs.completed != 'true'", self.production_steps[name]["if"])
        self.assertIn("--protect-newer-deployment", self.production_steps["Commit production release status"]["run"])
        run = self.production_steps[decision]["run"]
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            for marker, published, saved, expected in (
                ("complete", "true", "true", "completed=true"),
                ("complete", "false", "false", None),
                ("frozen", "true", "true", None),
                ("frozen", "false", "true", ""),
                ("mixed", "false", "true", None),
            ):
                with self.subTest(marker=marker, published=published, saved=saved):
                    output.write_text("")
                    result = subprocess.run(
                        ["bash", "-c", run], text=True, capture_output=True,
                        env={**os.environ, "GITHUB_OUTPUT": str(output),
                             "RELEASE_ALREADY_PUBLISHED": published, "RELEASE_OP": "automatic",
                             "SAVED_RELEASE_MANIFEST": saved,
                             "WALLET_REPLAY_REPORT": f"Ansible result: WALLET_ROTATION_STATE={marker}"},
                    )
                    self.assertEqual(result.returncode, 1 if expected is None else 0, result.stderr)
                    self.assertEqual(output.read_text().strip(), expected or "")

    def test_combined_release_remains_unready_until_rotation_health_and_unfreeze_pass(self):
        run = self.production_steps["Validate release completion gate"]["run"]
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            env = {
                **os.environ, "GITHUB_OUTPUT": str(output), "OPERATION": "automatic",
                "ROTATION_REQUIRED": "true", "ROTATION_OUTCOME": "success",
                "PRODUCTION_MUTATION_REQUIRED": "true", "DEPLOYMENT_VERIFIED": "true",
                "PUBLISH_UNFREEZE_OUTCOME": "success", "WALLET_CUTOVER_COMPLETED": "false",
            }
            for overrides, error in (
                ({"ROTATION_OUTCOME": "failure"}, "approved rotation"),
                ({"DEPLOYMENT_VERIFIED": "false"}, "deployment health"),
                ({"PUBLISH_UNFREEZE_OUTCOME": "skipped"}, "verified publication unfreeze"),
                ({"WALLET_CUTOVER_COMPLETED": "true", "ROTATION_OUTCOME": "skipped",
                  "DEPLOYMENT_VERIFIED": "false", "PUBLISH_UNFREEZE_OUTCOME": "skipped"}, None),
                ({}, None),
            ):
                with self.subTest(overrides=overrides):
                    output.write_text("")
                    result = subprocess.run(["bash", "-c", run], env={**env, **overrides},
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 1 if error else 0, result.stderr)
                    if error:
                        self.assertIn(error, result.stderr)
                    self.assertEqual(output.read_text(), "" if error else "ready=true\n")

    def test_terraform_changes_use_reviewed_release_deploy(self):
        jobs = self.workflow["jobs"]
        production_gate = jobs["production"]["if"]
        self.assertIn("inputs.operation == 'retry' || inputs.operation == 'rollback'", production_gate)
        self.assertNotIn("cloudflare", jobs)
        options = self.workflow["on"]["workflow_dispatch"]["inputs"]["operation"]["options"]
        self.assertNotIn("cloudflare_plan", options)
        self.assertNotIn("cloudflare_apply", options)
        self.assertNotIn("expected_plan_sha", self.workflow["on"]["workflow_dispatch"]["inputs"])
        self.assertFalse((WORKFLOW_PATH.parent / "cloudflare-terraform.yml").exists())

        production_plan = self.production_steps["Terraform apply"]
        self.assertIn("Changed Terraform resources in the saved release plan",
                      production_plan["run"])
        self.assertIn('terraform apply -input=false -lock-timeout=10m "$terraform_plan_file"',
                      production_plan["run"])
        self.assertNotIn("plan_review.py", production_plan["run"])
        self.assertNotIn("Routine deploy cannot change Cloudflare", production_plan["run"])
        self.assertNotIn("TF_VAR_cloudflare_mode", production_plan["env"])
        self.assertIn("vars.CLOUDFLARE_MODE", production_plan["env"]["CLOUDFLARE_MODE_OVERRIDE"])
        self.assertIn('if [ -n "$CLOUDFLARE_MODE_OVERRIDE" ]; then', production_plan["run"])
        self.assertIn('export TF_VAR_cloudflare_mode="$CLOUDFLARE_MODE_OVERRIDE"', production_plan["run"])
        ci = yaml.load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        ci_plan = next(step for step in ci["jobs"]["terraform-checks"]["steps"]
                       if step.get("name") == "Terraform plan")
        self.assertNotIn("TF_VAR_cloudflare_mode", ci_plan["env"])
        self.assertIn("vars.CLOUDFLARE_MODE", ci_plan["env"]["CLOUDFLARE_MODE_OVERRIDE"])
        self.assertIn('export TF_VAR_cloudflare_mode="$CLOUDFLARE_MODE_OVERRIDE"', ci_plan["run"])
        self.assertNotIn("plan_review.py", ci_plan["run"])
        self.assertIn("terraform-destructive-plan-approved", ci_plan["run"])
        self.assertIn('default     = "proxied"', (ROOT / "infra/terraform/variables.tf").read_text())
        self.assertIn("release-please--branches--main", ci["jobs"]["impact"]["steps"][1]["run"])

    def test_runtime_deploy_path_is_owned_by_ansible(self):
        production_plan = self.production_steps["Terraform apply"]
        self.assertNotIn("TF_VAR_runtime_deploy_path", production_plan["env"])
        ci = yaml.load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        ci_plan = next(step for step in ci["jobs"]["terraform-checks"]["steps"]
                       if step.get("name") == "Terraform plan")
        self.assertNotIn("TF_VAR_runtime_deploy_path", ci_plan["env"])
        self.assertNotIn("runtime_deploy_path", (ROOT / "infra/terraform/variables.tf").read_text())

        self.assertIn("vars.DEPLOY_PATH", self.workflow["env"]["AUTOGRAPHS_DEPLOY_PATH_OVERRIDE"])
        group_defaults = (ROOT / "deploy/ansible/playbooks/group_vars/all.yml").read_text()
        self.assertIn("AUTOGRAPHS_DEPLOY_PATH_OVERRIDE", group_defaults)
        self.assertIn("/opt/autographs", group_defaults)
        cleanup = yaml.load((ROOT / ".github/workflows/image-cleanup.yml").read_text(), Loader=yaml.BaseLoader)
        self.assertIn("vars.DEPLOY_PATH", cleanup["env"]["AUTOGRAPHS_DEPLOY_PATH_OVERRIDE"])
        local_cleanup = next(step for step in cleanup["jobs"]["runtime-cleanup"]["steps"]
                             if step.get("with", {}).get("playbook") == "playbooks/system-cleanup.yml")
        self.assertNotIn("autographs_system_cleanup_deploy_path=", local_cleanup["with"]["options"])

    def test_runtime_deploy_user_is_owned_by_ansible(self):
        production_plan = self.production_steps["Terraform apply"]
        self.assertNotIn("TF_VAR_runtime_deploy_user", production_plan["env"])
        ci = yaml.load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        ci_plan = next(step for step in ci["jobs"]["terraform-checks"]["steps"]
                       if step.get("name") == "Terraform plan")
        self.assertNotIn("TF_VAR_runtime_deploy_user", ci_plan["env"])
        self.assertNotIn("runtime_deploy_user", (ROOT / "infra/terraform/variables.tf").read_text())

        group_defaults = (ROOT / "deploy/ansible/playbooks/group_vars/all.yml").read_text()
        self.assertIn("AUTOGRAPHS_DEPLOY_SSH_USER_OVERRIDE", group_defaults)
        self.assertIn("default('opc', true)", group_defaults)
        for name in (
            "deploy.yml", "image-cleanup.yml", "weekly-security-scan.yml",
            "apply-security-updates.yml", "reboot-security-runtime.yml",
        ):
            workflow = yaml.load((ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader)
            self.assertIn("vars.DEPLOY_SSH_USER", workflow["env"]["AUTOGRAPHS_DEPLOY_SSH_USER_OVERRIDE"])
            self.assertNotIn("ansible_user=", (ROOT / ".github/workflows" / name).read_text())

    def test_vault_bootstrap_and_routine_deploy_have_distinct_write_gates(self):
        self.assertIn("bootstrap_secrets", self.workflow["on"]["workflow_dispatch"]["inputs"]["operation"]["options"])
        approval = self.workflow["jobs"]["bootstrap_secrets_approval"]
        self.assertIn("inputs.operation == 'bootstrap_secrets'", approval["if"])
        self.assertIn("github.ref == 'refs/heads/main'", approval["if"])
        self.assertEqual(approval["environment"], "secret-audit")
        bootstrap = self.workflow["jobs"]["bootstrap_secrets"]
        self.assertEqual(bootstrap["needs"], "bootstrap_secrets_approval")
        self.assertEqual(bootstrap["environment"], "production")
        self.assertEqual(bootstrap["steps"][0]["with"]["ref"], "${{ github.sha }}")
        bootstrap_run = next(step["run"] for step in bootstrap["steps"]
                             if step.get("name") == "Create Vault resources and populate only untouched placeholders")
        bootstrap_step = next(step for step in bootstrap["steps"]
                              if step.get("name") == "Create Vault resources and populate only untouched placeholders")
        self.assertNotIn("TF_VAR_cloudflare_mode", bootstrap_step["env"])
        self.assertIn('export TF_VAR_cloudflare_mode="$CLOUDFLARE_MODE_OVERRIDE"', bootstrap_run)
        self.assertTrue(all("env" not in step for step in approval["steps"]))
        self.assertLess(bootstrap_run.index('if [ -z "$AUTOGRAPHS_ADMIN_PASSWORD_HASH" ]'),
                        bootstrap_run.index("terraform init"))
        self.assertIn('[ -z "$ORACLE_DB_WALLET_PASSWORD" ]', bootstrap_run)
        self.assertIn("-target=oci_vault_secret.runtime", bootstrap_run)
        self.assertIn("terraform apply -input=false -lock-timeout=10m \"$bootstrap_plan\"", bootstrap_run)
        self.assertIn("sync_runtime_vault_secrets.py bootstrap", bootstrap_run)

        production_run = self.production_steps["Terraform apply"]["run"]
        verify = production_run.index("sync_runtime_vault_secrets.py\" verify")
        first_plan = production_run.index("terraform plan -input=false")
        first_apply = production_run.index("terraform apply -input=false")
        self.assertLess(verify, first_plan)
        self.assertLess(first_plan, first_apply)
        self.assertIn("Post-ADB plan does not contain the expected database password rotation target", production_run)
        self.assertNotIn("sync_runtime_vault_secrets.py\" bootstrap", production_run)

        self.assertNotIn("scripts/validate_terraform_plan.py", production_run)
        ci = yaml.load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        ci_plan_step = next(step for step in ci["jobs"]["terraform-checks"]["steps"]
                       if step.get("name") == "Terraform plan")
        ci_plan = ci_plan_step["run"]
        self.assertIn('terraform plan -input=false -lock=false -out="$terraform_plan_file"', ci_plan)
        self.assertNotIn("terraform apply", ci_plan)
        self.assertIn('index("delete")', ci_plan)
        self.assertIn('index("forget")', ci_plan)
        self.assertIn('if [ "$DESTRUCTIVE_PLAN_APPROVED" != "true" ]', ci_plan)
        approval_gate = ci_plan_step["env"]["DESTRUCTIVE_PLAN_APPROVED"]
        self.assertIn("github.event.action == 'labeled'", approval_gate)
        self.assertIn("github.event.label.name == 'terraform-destructive-plan-approved'", approval_gate)
        self.assertNotIn("labels.*.name", approval_gate)
        self.assertIn("labeled", ci["on"]["pull_request"]["types"])
        self.assertIn("unlabeled", ci["on"]["pull_request"]["types"])
        self.assertIn("terraform state list | sort", ci_plan)
        jq_filter = ci_plan.split('destructive_actions="$(terraform show -json "$terraform_plan_file" | jq -r \'', 1)[1].split("\n')\"", 1)[0]
        plan = {"resource_changes": [
            {"mode": "managed", "address": "oci_core_instance.runtime", "change": {"actions": ["delete", "create"]}},
            {"mode": "managed", "address": "oci_core_vcn.main", "change": {"actions": ["update"]}},
            {"mode": "managed", "address": "oci_objectstorage_bucket.retired", "change": {"actions": ["forget"]}},
            {
                "mode": "data",
                "address": "data.oci_identity_compartments.project",
                "change": {
                    "actions": ["read"],
                    "after": {"compartment_id": "synthetic-private-compartment-id"},
                },
            },
        ]}
        result = subprocess.run(["jq", "-r", jq_filter], input=json.dumps(plan),
                                text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [
            "oci_core_instance.runtime: delete,create",
            "oci_objectstorage_bucket.retired: forget",
        ])
        data_report = ci_plan.split('echo "Data lookup actions:"', 1)[1]
        data_filter = data_report.split("| jq -r '", 1)[1].split("'", 1)[0]
        data_result = subprocess.run(
            ["jq", "-r", data_filter], input=json.dumps(plan),
            text=True, capture_output=True, check=True,
        )
        self.assertEqual(data_result.stdout.splitlines(), [
            "data.oci_identity_compartments.project: read",
        ])

        bootstrap_env = next(step["env"] for step in bootstrap["steps"]
                             if step.get("name") == "Create Vault resources and populate only untouched placeholders")
        self.assertEqual(bootstrap_env["TF_VAR_autographs_dns_record_id"],
                         "${{ vars.AUTOGRAPHS_DNS_RECORD_ID }}")
        root_variables = (ROOT / "infra/terraform/variables.tf").read_text(encoding="utf-8")
        required = {
            name for name, body in re.findall(
                r'^variable "([^"]+)" \{(.*?)^\}', root_variables, re.MULTILINE | re.DOTALL
            ) if not re.search(r'^\s+default\s*=', body, re.MULTILINE)
        }
        signer_variables = {"tenancy_ocid", "user_ocid", "fingerprint", "private_key_path"}
        self.assertTrue({f"TF_VAR_{name}" for name in required - signer_variables} <= bootstrap_env.keys())
        bootstrap_steps = [step.get("name") for step in bootstrap["steps"]]
        self.assertLess(bootstrap_steps.index("Load OCI deploy signing key"),
                        bootstrap_steps.index("Create Vault resources and populate only untouched placeholders"))

    def test_post_adb_plan_requires_rotation_even_when_no_changes_are_planned(self):
        run = self.production_steps["Terraform apply"]["run"]
        marker = '--arg adb_id "$(terraform output -raw autonomous_database_id)" \'\n'
        jq_filter = run.split(marker, 1)[1].split("\n' >/dev/null", 1)[0]
        adb_id = "ocid1.autonomousdatabase.oc1.test"
        address = 'oci_vault_secret.runtime["oracle_db_password"]'
        rotation = [{
            "target_system_details": [{"adb_id": adb_id}],
            "is_scheduled_rotation_enabled": True,
            "rotation_interval": "P90D",
        }]

        def accepted(config, changes):
            plan = {
                "planned_values": {"root_module": {"resources": [
                    {"address": address, "values": {"rotation_config": config}}
                ]}},
                "resource_changes": changes,
            }
            result = subprocess.run(
                ["jq", "-e", "--arg", "adb_id", adb_id, jq_filter],
                input=json.dumps(plan), text=True, capture_output=True, check=False,
            )
            return result.returncode == 0

        no_op = [{"address": address, "mode": "managed", "change": {"actions": ["no-op"]}}]
        self.assertFalse(accepted([], no_op))
        self.assertTrue(accepted(rotation, no_op))
        self.assertFalse(accepted([{**rotation[0], "rotation_interval": "P30D"}], no_op))
        self.assertFalse(accepted([{
            **rotation[0], "target_system_details": [{"adb_id": "another-adb"}]
        }], no_op))
        self.assertFalse(accepted([], []))
        attach = [{"address": address, "mode": "managed", "change": {
            "actions": ["update"], "before": {"rotation_config": []},
            "after": {"rotation_config": rotation},
        }}]
        self.assertTrue(accepted(rotation, attach))
        self.assertFalse(accepted(rotation, attach + [{
            "address": "module.compute.oci_core_instance.runtime", "mode": "managed",
            "change": {"actions": ["update"]},
        }]))

    def test_automatic_release(self):
        self.assert_ordered(self.cases["automatic_release"]["ordered_steps"])
        release_names = [step["name"] for step in named_steps(self.release_job)]
        token_name = "Generate short-lived release token"
        token = self.release_steps[token_name]
        self.assert_action_repository(token, "actions/create-github-app-token")
        self.assertEqual(
            token["with"]["client-id"],
            "${{ vars.RELEASE_PLEASE_APP_CLIENT_ID }}",
        )
        self.assertEqual(
            token["with"]["private-key"],
            "${{ secrets.RELEASE_PLEASE_APP_PRIVATE_KEY }}",
        )
        self.assertEqual(token["with"]["permission-contents"], "write")
        self.assertEqual(token["with"]["permission-pull-requests"], "write")
        self.assertNotIn("owner", token["with"])
        self.assertNotIn("repositories", token["with"])
        self.assertEqual(self.release_job["permissions"], {"contents": "read"})
        self.assertLess(
            release_names.index(token_name),
            release_names.index("Check unresolved draft releases"),
        )
        action = self.release_steps["Run release-please"]
        self.assert_action_repository(action, "googleapis/release-please-action")
        app_token = "${{ steps.release_app_token.outputs.token }}"
        self.assertEqual(action["with"]["token"], app_token)
        self.assertEqual(
            self.release_steps["Check unresolved draft releases"]["env"]["GH_TOKEN"],
            app_token,
        )
        retired_token = "RELEASE_PLEASE_" + "TOKEN"
        self.assertNotIn(retired_token, WORKFLOW_PATH.read_text(encoding="utf-8"))
        self.assertNotIn("continue-on-error", action)

    def test_release_and_production_state_machine_is_serialized(self):
        concurrency = self.workflow["concurrency"]
        self.assertEqual(concurrency["group"], "release-production")
        self.assertEqual(concurrency["cancel-in-progress"], "false")
        self.assertEqual(concurrency["queue"], "max")
        self.assertEqual(self.production_job["concurrency"]["queue"], "max")
        cleanup = yaml.load((WORKFLOW_PATH.parent / "image-cleanup.yml").read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(cleanup["concurrency"]["group"], self.production_job["concurrency"]["group"])
        self.assertEqual(cleanup["concurrency"]["queue"], "max")
        reboot = yaml.load(
            (WORKFLOW_PATH.parent / "reboot-security-runtime.yml").read_text(), Loader=yaml.BaseLoader,
        )
        self.assertEqual(reboot["concurrency"]["group"], "production-security-patching")
        self.assertEqual(reboot["jobs"]["reboot"]["concurrency"], {
            "group": self.production_job["concurrency"]["group"],
            "queue": "max",
        })
        self.assertNotIn("concurrency", self.release_job)
        self.assertNotEqual(
            concurrency["group"], self.production_job["concurrency"]["group"]
        )

    def test_retry_uses_current_main_automation_without_relabeling_release_content(self):
        case = self.cases["retry_automation_checkout"]
        release_source = self.production_steps[case["release_source_step"]]
        self.assertEqual(release_source["with"]["fetch-depth"], "0")
        self.assertEqual(
            release_source["with"]["ref"],
            "${{ steps.request.outputs.release_tag }}",
        )
        self.assertNotIn("path", release_source["with"])
        self.assertIn(
            "steps.request.outputs.operation != 'rollback'", release_source["if"]
        )

        retry_automation = self.production_steps[case["retry_automation_step"]]
        self.assertEqual(
            retry_automation["if"], "steps.request.outputs.operation == 'retry'"
        )
        self.assertEqual(retry_automation["with"]["fetch-depth"], "0")
        self.assertEqual(retry_automation["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(retry_automation["with"]["path"], case["automation_path"])
        self.assertEqual(
            retry_automation["with"]["sparse-checkout"].splitlines(),
            case["sparse_paths"],
        )
        self.assert_ordered(
            [
                case["release_source_step"],
                case["retry_automation_step"],
                "Validate selected release source",
                case["recovery_step"],
                "Terraform apply",
                "Run full deployment",
            ]
        )

        recovery = self.production_steps[case["recovery_step"]]
        self.assertEqual(recovery["id"], "retry_recovery")
        self.assertIn("scripts/retry_recovery.py", recovery["run"])
        self.assertIn("scripts/retry-recovery-contracts.json", recovery["run"])
        self.assertIn("retry-recovery-audit.json", recovery["run"])
        self.assertIn(
            "retry-recovery-attempt-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}.json",
            recovery["run"],
        )
        self.assertIn("--attempt-output", recovery["run"])
        self.assertIn("scripts/release.py reconcile-asset", recovery["run"])
        self.assertIn("gh release upload", recovery["run"])

        deploy = self.production_steps["Run full deployment"]
        self.assertEqual(deploy["with"]["directory"], "deploy/ansible")
        self.assertEqual(
            deploy["env"]["ANSIBLE_CONFIG"],
            "${{ format('{0}/deploy/ansible/ansible.cfg', github.workspace) }}",
        )
        for release_identity in (
            "steps.request.outputs.release_tag",
            "steps.manifest.outputs.controller_tag",
            "steps.manifest.outputs.controller_digest",
            "steps.source.outputs.source_revision",
        ):
            self.assertIn(release_identity, deploy["with"]["options"])

        self.assertEqual(
            self.production_steps["Build and publish semantic controller image"]["with"][
                "files"
            ].strip(),
            ".github/docker-bake.hcl",
        )
        self.assertEqual(
            self.production_steps["Terraform apply"]["working-directory"],
            "infra/terraform",
        )
        for step_name in (
            "Resolve controller image plan",
            "Build and publish semantic controller image",
            "Reconcile release manifest",
            "Terraform apply",
            "Verify deployment health",
            "Commit production release status",
            "Publish GitHub Release",
        ):
            self.assertNotIn(
                case["automation_path"], json.dumps(self.production_steps[step_name])
            )

        gate = self.production_steps["Validate release completion gate"]
        self.assertEqual(
            gate["env"]["RETRY_RECOVERY_VERIFIED"],
            "${{ steps.retry_recovery.outputs.verified }}",
        )
        self.assertIn("Retry completion requires a verified recovery audit", gate["run"])
        status = self.production_steps["Commit production release status"]["run"]
        self.assertIn("--retry-recovery-audit", status)

    def test_status_commit_uses_clean_current_main_checkout_after_recovery(self):
        checkout_name = "Checkout current main for production status"
        checkout = self.production_steps[checkout_name]
        tooling_checkout_name = "Checkout trusted production status tooling"
        tooling_checkout = self.production_steps[tooling_checkout_name]
        status = self.production_steps["Commit production release status"]
        status_condition = (
            "steps.request.outputs.operation == 'rollback' || "
            "(steps.release_gate.outputs.ready == 'true' && steps.request.outputs.already_published != 'true')"
        )

        self.assertEqual(checkout["if"], status_condition)
        self.assert_action_repository(checkout, "actions/checkout")
        self.assertEqual(checkout["with"]["fetch-depth"], "0")
        self.assertEqual(checkout["with"]["ref"], "main")
        self.assertEqual(checkout["with"]["path"], ".production-status")
        self.assertEqual(tooling_checkout["if"], status_condition)
        self.assert_action_repository(tooling_checkout, "actions/checkout")
        self.assertEqual(tooling_checkout["with"]["fetch-depth"], "1")
        self.assertEqual(tooling_checkout["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(tooling_checkout["with"]["path"], ".status-automation")
        self.assertEqual(
            tooling_checkout["with"]["sparse-checkout"], "scripts/release.py"
        )
        self.assertEqual(
            tooling_checkout["with"]["sparse-checkout-cone-mode"], "false"
        )
        self.assertEqual(tooling_checkout["with"]["persist-credentials"], "false")
        self.assertEqual(status["if"], status_condition)
        self.assertEqual(status["working-directory"], ".production-status")
        trusted_release_script = (
            'python3 "$GITHUB_WORKSPACE/.status-automation/scripts/release.py"'
        )
        self.assertEqual(status["run"].count(trusted_release_script), 2)
        self.assertIn(f"{trusted_release_script} rollback-status", status["run"])
        self.assertIn(f"{trusted_release_script} update-status", status["run"])
        self.assertNotIn("python3 scripts/release.py", status["run"])
        self.assertNotIn("git restore", status["run"])
        self.assertNotIn("git reset", status["run"])
        self.assert_ordered(
            [
                "Validate release completion gate",
                checkout_name,
                tooling_checkout_name,
                "Commit production release status",
                "Publish GitHub Release",
            ]
        )

    def test_retry_recovery_two_revision_allowlist_accepts_only_approved_bytes(self):
        case = self.cases["retry_automation_checkout"]
        allowed_path = case["allowed_path"]
        repo, source, recovery = make_recovery_repo(allowed_path, [])
        contract = write_recovery_contract(repo, recovery, allowed_path)

        audit = retry_recovery.apply_recovery(
            repo,
            contract,
            "v1.0.0",
            source,
        )

        self.assertEqual((repo / allowed_path).read_text(encoding="utf-8"), "fixed\n")
        self.assertTrue(audit["recoveryApplied"])
        self.assertEqual(audit["releaseSourceRevision"], source)
        self.assertEqual(audit["recoveryRevision"], recovery)
        self.assertEqual(audit["approvedFiles"][0]["path"], allowed_path)
        self.assertNotIn("automationRevision", audit)

    def test_retry_recovery_existing_asset_survives_a_later_dispatch(self):
        case = self.cases["retry_automation_checkout"]
        allowed_path = case["allowed_path"]
        repo, source, recovery = make_recovery_repo(allowed_path, [])
        contract = write_recovery_contract(repo, recovery, allowed_path)

        audit_a = retry_recovery.apply_recovery(repo, contract, "v1.0.0", source)
        attempt_a = retry_recovery.build_attempt_record(
            audit_a, "a" * 40, "100", "1"
        )
        existing_asset = retry_recovery._encode_json(audit_a)

        git(repo, "checkout", "--force", "--detach", source)
        audit_b = retry_recovery.apply_recovery(repo, contract, "v1.0.0", source)
        attempt_b = retry_recovery.build_attempt_record(
            audit_b, "b" * 40, "101", "1"
        )
        generated_asset = retry_recovery._encode_json(audit_b)

        self.assertEqual(
            release.reconcile_manifest_asset(existing_asset, generated_asset), "same"
        )
        self.assertEqual(audit_b, audit_a)
        self.assertNotEqual(
            attempt_b["automationRevision"], attempt_a["automationRevision"]
        )
        self.assertNotEqual(attempt_b["workflowRunId"], attempt_a["workflowRunId"])
        self.assertEqual(
            attempt_b["recoveryAuditSha256"], attempt_a["recoveryAuditSha256"]
        )

        git(repo, "checkout", "--force", "main")
        write_file(repo, allowed_path, "revised recovery\n")
        git(repo, "add", allowed_path)
        git(repo, "commit", "-m", "revise recovery payload")
        revised_recovery = git(repo, "rev-parse", "HEAD")
        revised_contract = write_recovery_contract(
            repo, revised_recovery, allowed_path
        )
        git(repo, "checkout", "--force", "--detach", source)
        revised_audit = retry_recovery.apply_recovery(
            repo, revised_contract, "v1.0.0", source
        )

        with self.assertRaisesRegex(release.ReleaseError, "conflict"):
            release.reconcile_manifest_asset(
                existing_asset, retry_recovery._encode_json(revised_audit)
            )

    def test_repository_recovery_contract_pins_revision_and_file_hashes(self):
        contract = json.loads(RECOVERY_CONTRACT_PATH.read_text(encoding="utf-8"))
        recovery = contract["releases"]["v0.2.4"]
        self.assertRegex(recovery["recoveryRevision"], r"^[0-9a-f]{40}$")
        self.assertEqual(
            sorted(recovery["approvedFiles"]),
            [
                "deploy/ansible/playbooks/runtime-kernel-persistence-validate-test.yml",
                "deploy/ansible/roles/autographs_deploy/tasks/validate_kernel_boot_entry.yml",
            ],
        )
        for digest in recovery["approvedFiles"].values():
            self.assertRegex(digest, r"^sha256:[0-9a-f]{64}$")

    def test_retry_recovery_rejects_each_non_allowlisted_desired_state_path(self):
        case = self.cases["retry_automation_checkout"]
        allowed_path = case["allowed_path"]
        for forbidden_path in case["forbidden_paths"]:
            with self.subTest(forbidden_path=forbidden_path):
                repo, source, recovery = make_recovery_repo(
                    allowed_path, [forbidden_path]
                )
                contract = write_recovery_contract(repo, recovery, allowed_path)

                with self.assertRaisesRegex(
                    retry_recovery.RecoveryError,
                    "unexpected=.*" + re.escape(forbidden_path),
                ):
                    retry_recovery.apply_recovery(
                        repo,
                        contract,
                        "v1.0.0",
                        source,
                    )

                self.assertEqual(
                    (repo / allowed_path).read_text(encoding="utf-8"), "broken\n"
                )

    def test_production_operations_require_main_before_the_environment(self):
        condition = self.production_job["if"]
        self.assertRegex(condition, r"always\(\)\s*&&\s*github\.ref == 'refs/heads/main'\s*&&\s*\(")
        self.assertIn("github.event_name == 'push'", condition)
        self.assertIn("github.event_name == 'workflow_dispatch'", condition)
        self.assertIn("github.ref == 'refs/heads/main'", condition)
        run = self.production_steps["Resolve release request"]["run"]
        guard = '$GITHUB_REF" != "refs/heads/main'
        self.assertIn(guard, run)
        self.assertLess(run.index(guard), run.index('gh release view "$release_tag"'))

    def test_runtime_recreation_handles_counted_state_migration(self):
        run = self.production_steps["Terraform apply"]["run"]
        self.assertIn("'module.compute.oci_core_instance.runtime'", run)
        self.assertIn("'module.compute.oci_core_instance.runtime[0]'", run)
        self.assertLess(run.index('terraform taint -lock-timeout=10m "$runtime_state_address"'),
                        run.index('terraform plan -input=false -lock-timeout=10m'))
        self.assertIn('"${{ inputs.recreate_runtime_instance }}" = "true"', run)

    def test_unresolved_draft_block(self):
        case = self.cases["unresolved_draft_block"]
        run = self.release_steps[case["step"]]["run"]
        for term in case["required_run_terms"]:
            self.assertIn(term, run)

    def test_retry_draft_lookup(self):
        case = self.cases["retry_draft_lookup"]
        run = self.production_steps[case["step"]]["run"]
        for term in case["required_run_terms"]:
            self.assertIn(term, run)

    def test_draft_manifest_asset_lookup(self):
        case = self.cases["draft_manifest_asset_lookup"]
        for step_name in case["steps"]:
            run = self.production_steps[step_name]["run"]
            for term in case["required_run_terms"]:
                self.assertIn(term, run)
            for term in case["forbidden_run_terms"]:
                self.assertNotIn(term, run)

    def test_published_manifest_rollback(self):
        self.assert_ordered(self.cases["published_manifest_rollback"]["ordered_steps"])
        load = self.production_steps["Load published rollback manifest"]
        self.assertIn("steps.request.outputs.operation == 'rollback'", load["if"])
        self.assertIn("gh release download", load["run"])

    def test_rollback_authenticates_before_private_image_inspection(self):
        release_login = self.production_steps["Log in to ghcr.io"]
        self.assert_action_repository(release_login, "docker/login-action")
        self.assertIn(
            "steps.request.outputs.operation != 'rollback'", release_login["if"]
        )
        self.assertEqual(release_login["with"]["password"], "${{ secrets.GITHUB_TOKEN }}")
        login_name = "Log in to ghcr.io for rollback inspection"
        login = self.production_steps[login_name]
        self.assert_action_repository(login, "docker/login-action")
        self.assertIn("steps.request.outputs.operation == 'rollback'", login["if"])
        self.assertEqual(login["with"]["registry"], "ghcr.io")
        self.assertEqual(login["with"]["password"], "${{ secrets.GHCR_TOKEN }}")
        self.assertLess(
            self.production_step_names.index(login_name),
            self.production_step_names.index("Recheck controller digest before rollback"),
        )

    def test_identical_versus_conflicting_manifest_assets(self):
        case = self.cases["identical_versus_conflicting_manifest_assets"]
        run = self.production_steps[case["step"]]["run"]
        for term in case["required_run_terms"]:
            self.assertIn(term, run)
        for term in case["forbidden_run_terms"]:
            self.assertNotIn(term, run)

    def test_release_completion_fails_closed_before_status_and_publication(self):
        manifest_run = self.production_steps["Reconcile release manifest"]["run"]
        mutation_assignment = (
            'production_mutation_required="$(jq -r \'.impact != "repo-only"\' '
            '"$manifest")"'
        )
        self.assertIn(mutation_assignment, manifest_run)
        self.assertIn(f"if ! {mutation_assignment}; then", manifest_run)
        self.assertNotIn('echo "production_mutation_required=$(jq', manifest_run)
        self.assertIn('case "$production_mutation_required" in', manifest_run)
        self.assertLess(
            manifest_run.index(mutation_assignment),
            manifest_run.index(
                'echo "production_mutation_required=${production_mutation_required}"'
            ),
        )

        health = self.production_steps["Verify deployment health"]
        self.assertEqual(health["id"], "deployment_health")
        self.assertEqual(
            health["env"]["EXPECTED_REPO_VERSION"],
            "${{ steps.request.outputs.release_tag }}",
        )
        self.assertEqual(
            health["env"]["EXPECTED_CONTROLLER_VERSION"],
            "${{ steps.manifest.outputs.controller_tag }}",
        )
        self.assertEqual(
            health["env"]["EXPECTED_SOURCE_REVISION"],
            "${{ steps.source.outputs.source_revision }}",
        )
        for release_field in (
            ".release.repoVersion == $repo",
            ".release.controllerVersion == $controller",
            ".release.sourceRevision == $source",
        ):
            self.assertIn(release_field, health["run"])
        self.assertIn('echo "verified=true" >> "$GITHUB_OUTPUT"', health["run"])

        gate_name = "Validate release completion gate"
        gate = self.production_steps[gate_name]
        self.assertEqual(gate["id"], "release_gate")
        self.assertEqual(
            gate["if"], "steps.request.outputs.operation != 'rollback' && steps.request.outputs.operation != 'rotation'"
        )
        self.assertEqual(
            gate["env"]["PRODUCTION_MUTATION_REQUIRED"],
            "${{ steps.manifest.outputs.production_mutation_required }}",
        )
        self.assertEqual(
            gate["env"]["DEPLOYMENT_VERIFIED"],
            "${{ steps.deployment_health.outputs.verified }}",
        )
        self.assertIn('case "$PRODUCTION_MUTATION_REQUIRED" in', gate["run"])
        self.assertIn('[ "$DEPLOYMENT_VERIFIED" != "true" ]', gate["run"])
        self.assertIn('echo "ready=true" >> "$GITHUB_OUTPUT"', gate["run"])

        status = self.production_steps["Commit production release status"]
        publish = self.production_steps["Publish GitHub Release"]
        ready = "steps.release_gate.outputs.ready == 'true'"
        self.assertEqual(
            status["if"],
            "steps.request.outputs.operation == 'rollback' || (" + ready
            + " && steps.request.outputs.already_published != 'true')",
        )
        self.assertEqual(
            publish["if"],
            "steps.request.outputs.operation != 'rollback' && " + ready
            + " && steps.request.outputs.already_published != 'true'",
        )
        self.assertLess(
            self.production_step_names.index(gate_name),
            self.production_step_names.index("Commit production release status"),
        )
        self.assertLess(
            self.production_step_names.index("Commit production release status"),
            self.production_step_names.index("Publish GitHub Release"),
        )

    def test_current_main_no_terraform_controller_rollback(self):
        case = self.cases["current_main_no_terraform_controller_rollback"]
        checkout = self.production_steps[case["checkout_step"]]
        self.assertEqual(checkout["with"]["ref"], "main")
        self.assertNotIn("path", checkout["with"])
        nested = self.production_steps["Checkout current Vault and signing-key automation"]
        self.assertEqual(nested["with"]["path"], ".vault-automation")
        self.assertIn("scripts/oci_deploy_identity.py", nested["with"]["sparse-checkout"])
        self.assertIn("github.sha", nested["with"]["ref"])
        signer = self.production_steps["Load OCI deploy signing key"]
        self.assertIn("needs.runtime-secrets.outputs.approval", signer["if"])
        self.assertNotIn("continue-on-error", signer)
        self.assertEqual(signer["run"], "python3 .vault-automation/scripts/oci_deploy_identity.py load")
        self.assert_ordered([case["checkout_step"], nested["name"], signer["name"],
                             "Resolve runtime VM IP for rollback or secret rotation", case["playbook_step"]])
        rollback = self.production_steps[case["playbook_step"]]
        self.assertEqual(rollback["with"]["playbook"], case["playbook"])
        self.assertIn("steps.request.outputs.operation == 'rollback'", rollback["if"])
        terraform = self.production_steps[case["forbidden_step"]]
        self.assertIn("steps.request.outputs.operation != 'rollback'", terraform["if"])
        status = self.production_steps["Commit production release status"]["run"]
        self.assertIn("rollback-status", status)
        self.assertNotIn("deployedRepositoryVersion", status)
        self.assertNotIn("sourceRevision", status)

    def test_cutover_uses_the_resolved_address_through_full_deployment(self):
        cutover = self.production_steps["Select release or credential-only cutover identity"]
        self.assertEqual(cutover["env"]["RELEASE_RUNTIME"], "${{ steps.terraform_apply.outputs.runtime_public_ip }}")
        self.assertEqual(cutover["env"]["RESOLVED_RUNTIME"], "${{ steps.rollback_runtime.outputs.runtime_public_ip }}")
        self.assertEqual(cutover["env"]["WALLET_CUTOVER_COMPLETED"], "${{ steps.wallet_replay.outputs.completed }}")
        for name in ("Run full deployment", "Remove the previous wallet after successful rotation"):
            self.assertIn("${{ steps.cutover.outputs.runtime_ip }}", self.production_steps[name]["with"]["inventory"])

        cases = (
            ("new release", "", "192.0.2.20", "192.0.2.10", "192.0.2.20"),
            ("new release without apply address", "", "", "192.0.2.10", None),
            ("completed replay skips apply", "true", "", "192.0.2.10", "192.0.2.10"),
            ("completed replay without resolved address", "true", "", "", None),
        )
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            for name, replay, applied_ip, resolved_ip, expected in cases:
                with self.subTest(name=name):
                    output.write_text("")
                    result = subprocess.run(
                        ["bash", "-c", cutover["run"]], text=True, capture_output=True,
                        env={**os.environ, "GITHUB_OUTPUT": str(output), "DEPLOY_RELEASE": "true",
                             "RELEASE_TAG": "v1.2.3", "RELEASE_CONTROLLER": "v1.2.3",
                             "RELEASE_DIGEST": "sha256:" + "a" * 64, "RELEASE_SOURCE": "b" * 40,
                             "RELEASE_RUNTIME": applied_ip, "RESOLVED_RUNTIME": resolved_ip,
                             "WALLET_CUTOVER_COMPLETED": replay},
                    )
                    if expected is None:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(output.read_text(), "")
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertIn(f"runtime_ip={expected}", output.read_text().splitlines())

    def test_immediate_pre_mutation_digest_verification(self):
        for digest_step, mutation_step in self.cases[
            "immediate_pre_mutation_digest_verification"
        ]["pairs"]:
            digest_index = self.production_step_names.index(digest_step)
            mutation_index = self.production_step_names.index(mutation_step)
            self.assertEqual(mutation_index, digest_index + 1)
            self.assertIn(
                "scripts/release.py assert-digest",
                self.production_steps[digest_step]["run"],
            )

    def test_ssh_key_preview_is_read_only_when_deploy_writes_default_on(self):
        workflow = yaml.safe_load(
            (WORKFLOW_PATH.parent / "preview-runtime-ssh-keys.yml").read_text()
        )
        preview_step = workflow["jobs"]["preview"]["steps"][-1]
        self.assertEqual(preview_step["with"]["options"], "--check")
        override = "AUTOGRAPHS_DEPLOY_SSH_USER_OVERRIDE"
        self.assertEqual(preview_step["env"][override], self.workflow["env"][override])
        self.assertNotIn("AUTOGRAPHS_APPLY_RUNTIME_SSH_KEYS", preview_step["env"])

        playbook = ROOT / "deploy/ansible" / preview_step["with"]["playbook"]
        play = yaml.safe_load(playbook.read_text())[0]
        self.assertIs(play["check_mode"], True)
        self.assertIs(play["vars"]["autographs_deploy_apply_runtime_ssh_keys"], False)

        apply_setting = self.production_steps["Run full deployment"]["env"][
            "AUTOGRAPHS_APPLY_RUNTIME_SSH_KEYS"
        ]
        self.assertIn("vars.APPLY_RUNTIME_SSH_PUBLIC_KEYS || 'true'", apply_setting)

    def test_full_deploy_preserves_controller_rollback_metadata(self):
        env_template = APP_ENV_PATH.read_text(encoding="utf-8")
        for field in (
            "AUTOGRAPHS_CONTROLLER_DIGEST",
            "AUTOGRAPHS_PREVIOUS_CONTROLLER_IMAGE",
            "AUTOGRAPHS_PREVIOUS_CONTROLLER_VERSION",
            "AUTOGRAPHS_PREVIOUS_CONTROLLER_DIGEST",
        ):
            self.assertIn(field, env_template)
        tasks = ROLE_TASKS_PATH.read_text(encoding="utf-8")
        self.assertLess(
            tasks.index("Resolve existing controller release metadata"),
            tasks.index("Write app environment file"),
        )
        self.assertIn("autographs_deploy_controller_digest", tasks)
        self.assertIn("@{{ autographs_deploy_controller_digest }}", tasks)

    def test_image_probe_fails_closed_and_bake_uses_only_semantic_tag(self):
        image_plan = self.production_steps["Resolve controller image plan"]["run"]
        self.assertIn("probe_controller_image()", image_plan)
        self.assertGreaterEqual(image_plan.count('probe_controller_image "$image"'), 2)
        self.assertIn("manifest unknown|not found|404", image_plan)
        self.assertIn("Unable to determine whether controller image", image_plan)
        self.assertNotIn("imagetools inspect \"$image\" >/dev/null 2>&1", image_plan)
        metadata_paths = re.findall(
            r"--format '\{\{json (\.[A-Za-z.]+)\}\}'", image_plan
        )
        self.assertEqual(metadata_paths, [".Image.Config.Labels", ".Manifest"])
        self.assertNotIn(".Image.config.Labels", image_plan)
        self.assertIn("scripts/release.py validate-reused-controller", image_plan)
        self.assertLess(
            image_plan.index("scripts/release.py validate-reused-controller"),
            image_plan.index('probe_controller_image "$image"'),
        )
        bake = DOCKER_BAKE_PATH.read_text(encoding="utf-8")
        self.assertEqual(bake.count("${GHCR_CONTROLLER_IMAGE_REPOSITORY}:"), 1)
        self.assertNotIn(":latest", bake)
        self.assertNotIn(":production", bake)

    def test_rollback_playbook_mutates_controller_only_and_verifies_pull(self):
        rollback = ROLLBACK_PATH.read_text(encoding="utf-8")
        self.assertIn("app.env.rollback", rollback)
        self.assertIn("autographs-controller.container.rollback", rollback)
        self.assertIn("@{{ autographs_rollback_controller_digest }}", rollback)
        self.assertIn("AUTOGRAPHS_PREVIOUS_CONTROLLER_DIGEST", rollback)
        self.assertIn("Restart controller after verified rollback", rollback)
        self.assertIn("Verify controller health after rollback", rollback)
        self.assertIn("Verify Caddy health after rollback", rollback)
        self.assertNotIn("terraform apply", rollback)
        self.assertNotIn("AUTOGRAPHS_REPO_VERSION", rollback)
        self.assertNotIn("AUTOGRAPHS_SOURCE_REVISION", rollback)


if __name__ == "__main__":
    unittest.main()
