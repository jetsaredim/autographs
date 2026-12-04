---
status: complete
---

# PR #375 rebase

Rebased PR #375 from `659ff0c` onto `d9d90ed` after PR #385 merged. The cleanup workflow retains the post-prune snapshot, current-attempt guard, branch preview, and deployed-image retention. The OCI signer loads before the existing Terraform IP resolver. Both planning records remain in the quick-task table.

All 161 repository automation tests, actionlint, and repository hygiene validation passed locally.
