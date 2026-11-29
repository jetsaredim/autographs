---
quick_id: 261129-ogr
status: needs_review
---

# Production cutover safeguards

Commit `cdb68e3` extracts the production cutover from PR #375. Preflight checks the installed Caddy Quadlet and systemd's loaded controller stop dependencies. The workflow uses one unfreeze call, which verifies controller identity through the local Caddy origin before opening publication.

Ansible syntax and lint checks passed, along with 126 repository automation tests. The disposable Caddy fixture exercises a stale systemd dependency, public static serving while the controller is unavailable, and refusal to unfreeze on a mismatched source revision.
