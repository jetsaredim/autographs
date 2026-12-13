# Recover production SSH access for `opc`

Add a manual production workflow that verifies the OCI runtime host key and uses the existing deploy SSH credential to authorize the RSA public key from this workstation. Preserve the existing `authorized_keys` entries and make repeat runs harmless. Exercise the append logic against a temporary SSH directory before opening the PR.
