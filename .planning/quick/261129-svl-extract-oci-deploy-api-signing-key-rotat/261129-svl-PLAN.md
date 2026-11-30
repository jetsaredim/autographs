# Extract OCI deploy API signing-key rotation

Extract the two-slot Terraform registration, local operator helper, verification workflow, regional signer consumers, and operator documentation from PR #375 onto main. Preserve the legacy signing path during adoption and the VM IP fallback for SSH-only maintenance. Validate the workflows, Terraform roots, and recovery tests before review and merge.
