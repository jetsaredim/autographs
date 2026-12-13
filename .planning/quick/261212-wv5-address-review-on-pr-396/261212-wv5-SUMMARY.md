---
status: complete
---

Completed wallet replays skip Terraform apply and reuse the address already
read from production Terraform state. Fresh release cutovers still require
the post-apply address. Both paths emit the cutover identity that downstream
steps need for release completion and wallet cleanup.

The regression test executes the cutover script for a fresh release and a
completed replay. It checks that each rejects a missing address from its
required source. All 201 repository automation tests passed, along with
repository hygiene and Terraform version alignment.

[Review finding](https://github.com/jetsaredim/autographs/pull/396#discussion_r4896328322).
