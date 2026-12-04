# Extract Terraform plan reporting from PR #375

- Move the data-source address and action summary and the Workflow checks
  read-only permission into a standalone branch based on main.
- Exercise the jq filter with a mixed plan containing a synthetic lookup
  value. Verify that the output contains only the data-source address and action.
- Run the repository automation tests and open a ready-for-review PR.
  Keep the IaC evidence register and Phase 8 closeout in PR #375.
