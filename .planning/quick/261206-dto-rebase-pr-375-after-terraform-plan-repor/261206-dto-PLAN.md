# Rebase PR #375 after Terraform plan reporting merged

- Rebase the existing Phase 8 branch onto main while preserving merge history.
- Take the CI workflow and regression test from PR #392. Preserve the Phase 8
  evidence and the planning records from both branches.
- Verify that the remaining PR diff is documentation only and run the
  repository automation suite. Publish with an exact force-with-lease.
