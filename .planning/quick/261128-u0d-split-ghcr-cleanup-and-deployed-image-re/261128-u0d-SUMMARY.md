---
quick_id: 261128-u0d
status: needs_review
---

# GHCR cleanup and deployment retention

PR #385 splits WR-02 and WR-05 from PR #375. It retains recent distinct production controller digests, the live and configured VM references, unresolved draft images, protected tags, recent uploads, and child manifests of retained indexes. The workflow uses one preview control and suppresses GHCR deletion when verification is incomplete.

The independent review of `2672995` flagged SSH host authentication and failure guidance. Commit `9c0faf1` added a host pin and documented legacy release ledger limits. The follow-up adopted the existing Ansible SSH trust model and removed the separate host-pin variable. Both cleanup jobs now require the address from Terraform state. This removes the stale fallback path, while SSH server host-key checking follows the existing disabled setting. The registry cleanup still requires a successful runtime probe.

Local verification passed 125 repository automation tests, actionlint, repository hygiene, focused Ansible syntax and lint, and a localhost Ansible fixture that published three distinct runtime image references. Production SSH and GHCR deletion were not exercised.

[Standalone PR](https://github.com/jetsaredim/autographs/pull/385) · [Review findings](https://github.com/jetsaredim/autographs/pull/385#issuecomment-7250034433)
