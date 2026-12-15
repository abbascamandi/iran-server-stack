# Operations stage 1 patch

This patch adds controlled operations for the declarative stack.

## Files

- `scripts/operations.py` — read-only end-to-end SOCKS5 egress health checks, private backups/restores, targeted Aether update and rollback.
- `scripts/releases.py` — explicit Aether lock promotion after every declared instance is confirmed to run the candidate.
- `tests/test_operations.py` and `tests/test_releases.py` — added unit tests.
- `README.md` and `docs/architecture.md` — operating instructions and safety boundaries.

## Apply

Extract this archive into the root of `/opt/iran-server-stack-v0.2` (or the root of the matching clone), preserving directories. It overwrites `scripts/releases.py` and the two documentation files, and adds the other files.

Then run:

```bash
cd /opt/iran-server-stack-v0.2
sudo chmod 755 scripts/operations.py
sudo python3 -m compileall -q scripts tests
sudo python3 -m unittest discover -s tests -v
sudo python3 scripts/stack.py render
sudo python3 scripts/xray.py
```

All of these checks are non-deploying. Do **not** run `scripts/stack.py up` over the existing `/opt/aether-xray` project.

## Important limitations

- The new manager refuses mutating operations unless the container's Compose project/service labels, bind mounts, and Aether loopback port mapping match this checkout exactly.
- Aether update smoke tests verify the local TCP listener, not end-to-end proxy egress.
- `3x-ui` backup and restore are supported; `3x-ui` upgrades are deliberately disabled pending DB migration and application-health validation.
- Docker/Compose runtime validation must still be performed on the target host. This patch was unit-tested in an environment without Docker CLI, so no containers were operated here.


# Operations stage 2: end-to-end health checks

This follow-up adds per-instance Cloudflare trace expectations and verifies real HTTPS egress through each local SOCKS5 listener. H2 expects `warp=on`; Psiphon expects `warp=off`. The health command requires HTTP 200 and a valid trace body. Update, restore, automatic rollback, and manual rollback now require both the listener and SOCKS5 egress check to recover.

The check confirms the behavior observable from the local SOCKS5 endpoint. For Psiphon, `warp=off` is expected but is not by itself a cryptographic or application-internal proof of the Psiphon transport.

Run the unit tests and non-deploying render/validate commands after applying. The patch does not start, stop, pull, recreate, or alter containers.
