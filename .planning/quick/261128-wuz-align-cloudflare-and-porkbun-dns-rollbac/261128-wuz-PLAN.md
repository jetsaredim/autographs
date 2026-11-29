# Align Cloudflare and Porkbun DNS rollback configuration

Extract the DNS portion of PR #375 from `f51f998` onto `main` after PR #385. Share the DNS-only TTL, preserve automatic TTL on proxied Cloudflare records, and document how to verify the Porkbun rollback copy.

Run Terraform formatting and validation, check both Cloudflare modes, and inspect the authenticated PR plan for DNS changes before merge.
