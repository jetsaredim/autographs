---
quick_id: 261128-u0d
status: needs_review
---

# GHCR cleanup and deployment retention

PR #385 splits WR-02 and WR-05 from PR #375. It retains recent distinct production controller digests, the live and configured VM references, unresolved draft images, protected tags, recent uploads, and child manifests of retained indexes. The workflow uses one preview control and suppresses GHCR deletion when verification is incomplete.

The independent review of `2672995` found the need for SSH host authentication and better failure guidance. Commit `9c0faf1` pins the production VM's Ed25519 host key for GHCR evidence and documents legacy release ledger limits. Set the repository variable and run a preview before relying on scheduled deletion.

Local verification passed 125 repository automation tests, actionlint, repository hygiene, focused Ansible syntax and lint, and a localhost Ansible fixture that published three distinct runtime image references. Production SSH and GHCR deletion were not exercised.

[Standalone PR](https://github.com/jetsaredim/autographs/pull/385) · [Review findings](https://github.com/jetsaredim/autographs/pull/385#issuecomment-7250034433)
