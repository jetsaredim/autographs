---
quick_id: 261129-rx9
status: needs_review
---

# Vault and database bootstrap

Commit `d4d5920` extracts the managed Vault password dependency for ADB from PR #375. It removes the three redundant Vault data lookups, preserves controller readiness, and leaves the existing targeted bootstrap and post-ADB rotation workflows in place.

All three mocked Terraform plans, eight Rust contract tests, and 126 repository automation tests passed. Terraform validation and formatting passed. PR CI runs the mocked plans before the authenticated production plan. The standalone no-VM drift check stays with runtime credential rotation.
