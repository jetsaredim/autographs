"""Exercise both approval consumers with synthetic GitHub API pages."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


RESOLVER = Path(__file__).with_name("resolve_runtime_secret_approval.py")
REPOSITORY = "owner/repo"
MERGE = "a" * 40
HEAD = "b" * 40
MERGED_AT = "2026-11-25T12:00:00Z"
BEFORE = "2026-11-25T11:00:00Z"
AFTER = "2026-11-25T13:00:00Z"
LABEL = {"name": "approved-secret-rotation"}
PR = {
    "base": {"ref": "main"},
    "head": {"sha": HEAD, "repo": {"full_name": REPOSITORY}},
    "user": {"login": "owner"},
    "merge_commit_sha": MERGE,
    "merged_at": MERGED_AT,
    "number": 42,
    "labels": [],
}
APPROVE = {
    "id": 11, "event": "labeled", "label": LABEL,
    "created_at": BEFORE, "actor": {"login": "owner"},
}
REVOKE = {**APPROVE, "id": 12, "event": "unlabeled"}
RECEIPT = {
    "request": {"repository": REPOSITORY, "pull_request": 42, "head": HEAD, "label_event": 11},
    "signature": "c" * 64,
}


def receipt_comment(receipt=RECEIPT, *, created_at=BEFORE, comment_id=31):
    return {
        "body": f"<!-- AUTOGRAPHS_PR_ROTATION {json.dumps(receipt)} -->\n\nChecked the candidate.",
        "user": {"login": "github-actions[bot]"},
        "created_at": created_at,
        "id": comment_id,
    }


class RotationMergeApprovalTests(unittest.TestCase):
    def invoke(self, mode, *, pulls=None, events=None, comments=None):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            gh = directory / "gh"
            gh.write_text(
                "#!/bin/bash\n"
                '[[ "$1" == api && "$3" == --paginate && "$4" == --slurp ]] || exit 2\n'
                'case "$2" in\n'
                '  "$FIXTURE_REPO/commits/$FIXTURE_MERGE/pulls") cat "$FIXTURE_DIR/pulls";;\n'
                '  "$FIXTURE_REPO/issues/42/events") cat "$FIXTURE_DIR/events";;\n'
                '  "$FIXTURE_REPO/issues/42/comments") cat "$FIXTURE_DIR/comments";;\n'
                "  *) exit 2;;\n"
                "esac\n",
                encoding="utf-8",
            )
            gh.chmod(0o700)
            for name, data in {"pulls": pulls if pulls is not None else [[PR]],
                               "events": events, "comments": comments}.items():
                if data is not None:
                    (directory / name).write_text(json.dumps(data), encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(RESOLVER), mode, "--repository", REPOSITORY,
                 "--owner", "owner", "--merge-sha", MERGE],
                env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}",
                     "FIXTURE_DIR": temporary, "FIXTURE_REPO": f"repos/{REPOSITORY}",
                     "FIXTURE_MERGE": MERGE},
                text=True, capture_output=True,
            )

    def test_post_merge_removal_or_reapplication_does_not_change_approval(self):
        for events in (
            [[APPROVE], [{**REVOKE, "created_at": AFTER}]],
            [[APPROVE], [{**REVOKE, "created_at": AFTER}, {**APPROVE, "id": 13, "created_at": AFTER}]],
        ):
            with self.subTest(events=events):
                result = self.invoke("resolve", events=events, comments=[[], [receipt_comment()]])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {
                    "approval": RECEIPT, "pull_request": 42, "head": HEAD,
                    "label_event": 11, "merged_at": MERGED_AT,
                })
                retry = self.invoke("require-original-run", events=events)
                self.assertEqual(retry.returncode, 1)
                self.assertIn("original Actions run", retry.stderr)

    def test_pre_merge_revocation_and_non_owner_label_allow_ordinary_deploy(self):
        for events in (
            [[]], [[APPROVE, REVOKE]],
            [[APPROVE, REVOKE, {**APPROVE, "id": 13, "created_at": AFTER}]],
            [[{**APPROVE, "actor": {"login": "collaborator"}}]],
        ):
            with self.subTest(events=events):
                for mode in ("resolve", "require-original-run"):
                    result = self.invoke(mode, events=events)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, "")

    def test_owner_approved_merge_without_the_checked_receipt_fails_closed(self):
        wrong_head = {**RECEIPT, "request": {**RECEIPT["request"], "head": "d" * 40}}
        wrong_event = {**RECEIPT, "request": {**RECEIPT["request"], "label_event": 99}}
        for comments in (
            [[]], [[receipt_comment(wrong_head)]], [[receipt_comment(wrong_event)]],
            [[receipt_comment(created_at=AFTER)]], [[receipt_comment(created_at=MERGED_AT)]],
        ):
            with self.subTest(comments=comments):
                result = self.invoke("resolve", events=[[APPROVE]], comments=comments)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("No checked rotation approval", result.stderr)

    def test_both_consumers_fail_closed_on_ambiguous_or_missing_api_data(self):
        for mode in ("resolve", "require-original-run"):
            self.assertEqual(self.invoke(mode, pulls=[[]]).returncode, 0)
            ambiguous = self.invoke(mode, pulls=[[PR], [{**PR, "number": 43}]])
            self.assertIn("Multiple main-branch PRs", ambiguous.stderr)
            malformed = self.invoke(mode, events=[{"message": "invalid"}])
            self.assertIn("Unexpected GitHub pagination", malformed.stderr)
            unavailable = self.invoke(mode)
            self.assertIn("Could not read GitHub metadata", unavailable.stderr)
            for failure in (ambiguous, malformed, unavailable):
                self.assertEqual(failure.returncode, 1)
                self.assertEqual(failure.stdout, "")

    def test_same_second_label_change_cannot_be_ordered_at_merge(self):
        events = [[APPROVE, {**REVOKE, "created_at": MERGED_AT}]]
        for mode in ("resolve", "require-original-run"):
            result = self.invoke(mode, events=events, comments=[[receipt_comment()]])
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertIn("same second as the merge", result.stderr)


if __name__ == "__main__":
    unittest.main()
