# Address PR #391 rotation review

Use the protected production environment for receipt signing and the merged
PR's label history for both automatic resolution and manual retry. Preserve
waiting deploys in the shared production groups. Prove wallet connectivity
before cutover and after startup, and retain the prior pair for explicit,
ownership-checked restoration. Exercise failure and rerun cases with fixtures.
