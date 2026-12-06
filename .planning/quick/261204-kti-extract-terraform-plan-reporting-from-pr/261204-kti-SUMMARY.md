---
quick_id: 261204-kti
status: complete
---

# Terraform plan reporting extraction

Moved the Terraform CI data-source action report and the Workflow checks job's
read-only permission from [PR #375](https://github.com/jetsaredim/autographs/pull/375).
The report prints only the address and actions for data entries recorded in the
saved plan's resource changes. The regression fixture includes a synthetic
lookup value and verifies the exact report output.

All 200 repository automation tests, CI YAML and shell syntax checks, and
`git diff --check` passed. The filter also reported the expected read from a
local Terraform plan generated with a built-in provider.
