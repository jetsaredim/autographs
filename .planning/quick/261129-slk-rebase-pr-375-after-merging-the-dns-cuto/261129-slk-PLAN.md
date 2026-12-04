# Rebase PR #375 after the Vault and database bootstrap split

Rebase `086069a` from its shared base `782897e` onto `caf7bfd`. Preserve the merged DNS, cutover, and Vault bootstrap work. Compare the old and new trees to confirm only the merged CI and planning changes enter the rebased tree. Run the repository automation and Vault/ADB tests before updating the PR branch with an explicit lease.
