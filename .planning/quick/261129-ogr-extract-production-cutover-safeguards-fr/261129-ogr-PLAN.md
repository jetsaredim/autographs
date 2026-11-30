# Extract production cutover safeguards from PR #375

1. Keep Caddy serving the public catalog during the release cutover. Validate the installed Quadlet and the running systemd manager before the controller stop, then retain the existing origin checks after controller exit.
2. Invoke unfreeze once per release deployment. Reuse the local Caddy controller health check and verify the release identity before removing the publish gate.
3. Exercise a clean cutover, a stale systemd dependency despite a clean Quadlet, and unfreeze failure against the existing Caddy fixture. Verify the release workflow ordering and update both operator runbooks.
