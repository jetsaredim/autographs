# Rebase PR #375 after the OCI signing-key split

Replay PR #375 from `d59b045` onto `6530e3e`. Remove superseded signing-key commits, preserve the reviewed implementation from PR #389, and reconcile shared workflows with the remaining Vault rotation and closeout changes. Verify the old and new trees and run local checks before pushing with a lease on the previous PR head.
