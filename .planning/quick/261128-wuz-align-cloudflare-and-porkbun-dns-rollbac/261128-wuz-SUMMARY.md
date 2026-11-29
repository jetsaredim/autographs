---
quick_id: 261128-wuz
status: complete
---

# Cloudflare and Porkbun DNS rollback configuration

Commit `7ee6855` extracts the DNS changes from PR #375. The runtime Terraform root uses one configurable DNS-only TTL across the Porkbun backup and Cloudflare A records. Proxied Cloudflare continues to use automatic TTL. The runbooks describe checking the configured origin IP and Porkbun mail records before restoring delegation.

Terraform formatting, configuration validation, and version alignment passed. Five mocked plan cases passed for DNS-only, proxied, off, and both out-of-range TTL values. The authenticated production plan runs in PR CI.
