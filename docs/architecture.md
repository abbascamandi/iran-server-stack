# Architecture and safety boundaries

## Aether instances

- Every `aether/instances/*.json` creates one Aether service; instance count is not hardcoded.
- Each instance has its own persistent `runtime/aether/<id>:/data` for WARP identity and Aether state.
- Each instance may have a private optional `runtime/env/<id>.env`, mounted as a Compose `env_file`. This is where values such as a custom `AETHER_MASQUE_SNI` belong. `environment` values in the manifest take precedence over duplicate names in the env file.
- Host-published ports bind only to `127.0.0.1`. Aether SOCKS has no authentication; do not expose it publicly.
- `AETHER_SOCKS` is the main SOCKS5 listen address. For the current Psiphon instance, `AETHER_PSIPHON_BIND` is a separate listener. Keep their roles distinct; do not treat `AETHER_SOCKS` as `AETHER_UPSTREAM`.

## Xray and 3x-ui

- 3x-ui is an optional `panel` Compose profile and uses host networking, as observed in the working stack. This lets Xray connect to `127.0.0.1:<Aether host port>`.
- `XUI_ENABLE_FAIL2BAN=false` matches the audited deployment. Enabling the bundled Fail2ban requires `NET_ADMIN` and `NET_RAW`; do not toggle it without adding and testing the required capabilities.
- `python3 scripts/xray.py` generates an Xray `outbounds` fragment for every Aether instance. It does not write to the panel database or reload Xray.
- The generated fragment is merged into the panel-managed Xray configuration. Existing inbounds, API, DNS, routing and user/client data remain panel-managed and are not included in Git.
- User routing examples use a placeholder client email only. Real client identifiers remain in the panel database.

## Certificates and persistent data

- The panel database is stored in `runtime/3xui`.
- ACME state is stored in `runtime/acme` and mounted at `/root/.acme.sh`.
- Panel certificate files are stored in `runtime/certs` and mounted at `/root/cert`.
- Never delete these paths as part of an ordinary container update. The ACME state must survive container recreation for renewals to continue.

## Version model

`versions.policy.json` supports `latest-stable`, `pinned` and `locked`. The active lock in `versions.lock.json` always resolves to exact digest-pinned image references. `scripts/releases.py check` is read-only; `stage` writes a candidate only. `promote aether` updates only the active lockfile after all Aether instances have been tested, and `promote x-ui` does the same for the panel after its deployment and health checks; neither command deploys or restarts containers.

## Operations and rollback

- `scripts/operations.py health` is read-only. For Aether it checks container ownership/state, the loopback TCP listener, and HTTPS egress through SOCKS5 against the per-instance Cloudflare trace contract. For the optional panel it checks container scope and mounts, both TCP listeners, the SQLite `subPort` value, and the private panel HTTP route.
- Mutating operations require exact Compose project/service labels and the expected runtime mount sources. Containers from another Compose project or checkout are rejected.
- Backups stop only the selected service briefly, archive its required runtime paths, and restart it if it was previously running. Manual backups can be restored only against the same image, after a safety snapshot is created. Backups are private and excluded from Git.
- Aether updates pull a digest-pinned candidate before downtime, snapshot the selected instance's data and private env file, recreate only that service, and require both its listener and its SOCKS5 HTTPS egress contract to pass. Failed updates take an additional safety snapshot before automatic rollback.
- Aether instances share one component image in `versions.lock.json`. A staged rollout may update instances one at a time while the active lock remains unchanged; the manager accepts either the active image or the validated candidate during that rollout. Promote only after every declared instance runs the candidate and has passed its update smoke test.
- Per-instance rollback is allowed before promotion and creates a safety snapshot of the candidate state before restoring the pre-update snapshot. `rollback-release` accepts one pre-update backup ID for every instance still running the candidate, snapshots all candidate states, and then rolls the group back. If any service fails its smoke test, the manager attempts to restore all candidate states. When the lock was already promoted, it is reverted to the previous lock entry only after every instance is back on the previous image.
- 3x-ui updates use `operations.py update-x-ui`: only the panel service is recreated, after the candidate image is pulled and the database, ACME state, and certificates are snapshotted. Post-start health requires both TCP listeners, the configured SQLite `subPort`, and the private panel HTTP route. A failed check triggers rollback to the exact previous image and snapshot. `releases.py promote x-ui` updates only the lock after the candidate is running in the expected Compose project and passes health checks.

## Deliberately not migrated

No panel database, users, client/subscription data, panel credentials, private certificates, ACME account state, WARP identity or Aether runtime state is included. A clean installation starts with fresh panel state and fresh Aether identities unless runtime data is separately restored from a secure backup.

There is no independent `cloudflared` service in the audited server. Aether's WARP/MASQUE transport is not a `cloudflared` daemon.

## Deployment caution

This is a clean-install baseline. Do not deploy it over the current `/opt/aether-xray` project. Verify on a separate host or with different project/container names and unused ports first.

## Aether health validation

- Each instance explicitly declares a Cloudflare trace health-check contract in its manifest. The H2 instance expects `warp=on`; the Psiphon listener expects `warp=off`.
- `python3 scripts/operations.py health` checks container ownership/state, the loopback TCP listener, then sends an HTTPS request through `socks5h://127.0.0.1:<port>` to Cloudflare's trace endpoint. It requires HTTP 200 and the expected `warp` field.
- This confirms SOCKS5 HTTPS egress and the observed Cloudflare WARP state. For the Psiphon instance, `warp=off` and an exit location are useful end-to-end signals but are not a standalone proof of every internal Psiphon transport stage; inspect application logs when diagnosing transport issues.
- Aether update, restore, and rollback smoke tests use the same SOCKS5 egress validation after the listener returns; a TCP-open listener alone is no longer considered sufficient.
- The check requires `curl`, installed by the prerequisite bootstrap. It performs a read-only outbound HTTPS request and does not modify container state.
