# Runtime wallet retry assumptions

- The root-owned VM private directory survives runner restarts. A VM
  replacement does not inherit that evidence, so a missing receipt must not
  authorize a post-write wallet replay on a different host.
- The existing production workflow and job locks serialize release deploy,
  wallet restore, cleanup, and the approved security reboot. Publishing can
  resume before GitHub bookkeeping succeeds. Committed media and the public
  pointer can advance after that point.
- The matching release source and controller digest, the original run, and
  the exact run-owned Vault version are required to recognize a completed
  wallet rotation. A healthy endpoint by itself demonstrates neither an
  approved rotation nor that publication reopened by the approved path.
- Caddy's local publish endpoints provide a read-only decision signal. Reopen
  uses the existing contract: both credentialless POSTs return 401 or 403 and
  the credentialless status GET returns 401. A freeze is established by both
  503 responses and the managed freeze response evidence. An unexpected or
  mixed response is inconclusive.
- The unfreeze playbook can write a durable postcheck receipt before removing
  its matching freeze record. If the runner disappears in between, the
  receipt and active Caddy route disambiguate the state. A receipt with a
  re-frozen or ambiguous route cannot authorize completion.
- An empty wallet on a proven fresh release is the only automatic bootstrap
  entry. A failed first deployment can leave a nonempty wallet and a partial
  runtime. A private pending record must exist before that first installation.
  Any older installed wallet without such a record is preserved.
- A failed first startup can leave a Caddyfile and Quadlet without a running
  Caddy. The matching guarded fresh-host transaction must be identified before
  generic preflight treats the installation as established. Bootstrap retry
  uses the original durable bootstrap freeze and proves Caddy inactive or
  frozen and the controller stopped. It does not require origin readiness
  from a runtime that has never started successfully.
- A pending bootstrap retry can replace its wallet only through the guarded
  manual retry for the same release source, image and database identity. It
  still needs the Vault-matching password and verified Oracle startup before
  that wallet is marked established. A missing or mismatched record never
  authorizes archive replacement on an existing runtime.
