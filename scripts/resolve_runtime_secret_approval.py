#!/usr/bin/env python3
"""Resolve the runtime credential rotation authorized by a merged PR."""

import argparse
from datetime import datetime
import json
import re
import subprocess
import sys


APPROVAL_LABEL = "approved-secret-rotation"
RECEIPT_PREFIX = "<!-- AUTOGRAPHS_PR_ROTATION "
RECEIPT_SUFFIX = " -->"


class ApprovalError(Exception):
    """GitHub metadata did not establish a safe merge decision."""


def api_items(path):
    try:
        response = subprocess.run(
            ["gh", "api", path, "--paginate", "--slurp"],
            capture_output=True, text=True, check=True,
        )
        pages = json.loads(response.stdout)
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        raise ApprovalError(f"Could not read GitHub metadata from {path}") from error
    if not isinstance(pages, list) or not pages or any(
        not isinstance(page, list) or any(not isinstance(item, dict) for item in page)
        for page in pages
    ):
        raise ApprovalError(f"Unexpected GitHub pagination result for {path}")
    return [item for page in pages for item in page]


def timestamp(value):
    try:
        if not isinstance(value, str) or not value.endswith("Z"):
            raise ValueError
        return datetime.fromisoformat(value)
    except ValueError as error:
        raise ApprovalError("GitHub returned an invalid event or merge timestamp") from error


def positive_id(value):
    if type(value) is not int or value < 1:
        raise ApprovalError("GitHub returned an invalid PR, event, or comment ID")
    return value


def merged_pr(repository, merge_sha):
    pulls = api_items(f"repos/{repository}/commits/{merge_sha}/pulls")
    matching = [
        pr for pr in pulls
        if pr["merge_commit_sha"] == merge_sha
        and pr["base"]["ref"] == "main"
        and pr["merged_at"] is not None
    ]
    if len(matching) > 1:
        raise ApprovalError("Multiple main-branch PRs claim the same merge commit")
    return matching[0] if matching else None


def merge_label_event(repository, owner, number, merged_at):
    events = api_items(f"repos/{repository}/issues/{number}/events")
    before_merge = []
    for event in events:
        if event["event"] not in {"labeled", "unlabeled"} or event["label"]["name"] != APPROVAL_LABEL:
            continue
        occurred_at = timestamp(event["created_at"])
        if occurred_at == merged_at:
            raise ApprovalError(
                "Rotation label changed in the same second as the merge; "
                "verify Vault state and request a fresh rotation before retrying."
            )
        if occurred_at < merged_at:
            before_merge.append(event)
    latest = max(before_merge, key=lambda event: positive_id(event["id"]), default=None)
    if latest and latest["event"] == "labeled" and latest["actor"]["login"].casefold() == owner.casefold():
        return latest["id"]
    return None


def matching_receipt(comment, repository, number, head, label_event, merged_at):
    if comment["user"]["login"] != "github-actions[bot]" or timestamp(comment["created_at"]) >= merged_at:
        return None
    first_line = comment["body"].partition("\n")[0]
    if not first_line.startswith(RECEIPT_PREFIX) or not first_line.endswith(RECEIPT_SUFFIX):
        return None
    try:
        receipt = json.loads(first_line[len(RECEIPT_PREFIX):-len(RECEIPT_SUFFIX)])
        request = receipt["request"]
        signature = receipt["signature"]
        if (
            request["repository"] == repository and request["pull_request"] == number
            and request["head"] == head and request["label_event"] == label_event
            and re.fullmatch(r"[0-9a-f]{64}", signature)
        ):
            return receipt
    except (KeyError, TypeError, ValueError):
        pass
    return None


def merge_decision(repository, owner, merge_sha, *, require_original_run):
    pr = merged_pr(repository, merge_sha)
    if pr is None:
        return None
    origin = pr["head"]["repo"]
    if origin is None or origin["full_name"].casefold() != repository.casefold():
        return None
    if pr["user"]["login"] == "dependabot[bot]":
        return None
    number = positive_id(pr["number"])
    head = pr["head"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ApprovalError("GitHub returned an invalid merged PR head SHA")
    merged_at = timestamp(pr["merged_at"])
    label_event = merge_label_event(repository, owner, number, merged_at)
    if label_event is None:
        return None
    if require_original_run:
        raise ApprovalError(
            "This draft requires its original approved rotation. "
            "Rerun the failed deployment job from the original Actions run."
        )
    comments = api_items(f"repos/{repository}/issues/{number}/comments")
    for comment in sorted(comments, key=lambda item: positive_id(item["id"]), reverse=True):
        receipt = matching_receipt(comment, repository, number, head, label_event, merged_at)
        if receipt is not None:
            return {
                "approval": receipt, "pull_request": number, "head": head,
                "label_event": label_event, "merged_at": pr["merged_at"],
            }
    raise ApprovalError("No checked rotation approval was found for the merged head and label event")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("resolve", "require-original-run"))
    parser.add_argument("--repository", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--merge-sha", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repository) or not re.fullmatch(r"[0-9a-f]{40}", args.merge_sha):
        parser.error("Specify a GitHub owner/repository and a full merge commit SHA")
    try:
        result = merge_decision(
            args.repository, args.owner, args.merge_sha,
            require_original_run=args.mode == "require-original-run",
        )
    except ApprovalError as error:
        print(f"Runtime secret rotation: {error}", file=sys.stderr)
        return 1
    except (AttributeError, KeyError, TypeError):
        print("Runtime secret rotation: GitHub returned incomplete merge metadata", file=sys.stderr)
        return 1
    if result is not None:
        print(json.dumps(result, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
