---
quick_id: 261128-u0d
status: needs_review
---

# GHCR cleanup and deployment retention

PR #385 splits WR-02 and WR-05 from PR #375. It retains recent distinct production controller digests, the live and configured VM references, unresolved draft images, protected tags, recent uploads, and child manifests of retained indexes. The workflow uses one preview control and suppresses GHCR deletion when verification is incomplete.

The independent review of `2672995` flagged SSH host authentication and failure guidance. Commit `9c0faf1` added a host pin and documented legacy release ledger limits. The follow-up adopted the existing Ansible SSH trust model and removed the separate host-pin variable. The local cleanup job resolves its SSH target through Terraform, prunes local images, and then collects the controller references. GHCR uses the resulting job output. The existing Ansible SSH configuration disables host-key checking. A missing inventory still prevents registry deletion.

Local verification passed 125 repository automation tests, actionlint, repository hygiene, focused Ansible syntax and lint, and a localhost Ansible fixture that published three distinct runtime image references. Production SSH and GHCR deletion were not exercised.

Manual branch previews run both jobs using the selected commit and production deployment history from current main. Branch runs force preview mode. The workflow reserves deletion for main.

[Standalone PR](https://github.com/jetsaredim/autographs/pull/385) · [Review findings](https://github.com/jetsaredim/autographs/pull/385#issuecomment-7250034433)
