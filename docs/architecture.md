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

`versions.policy.json` supports `latest-stable`, `pinned` and `locked`. The active lock in `versions.lock.json` always resolves to exact digest-pinned image references. `scripts/releases.py check` is read-only; `stage` writes a candidate only. Neither deploys nor restarts containers.

## Deliberately not migrated

No panel database, users, client/subscription data, panel credentials, private certificates, ACME account state, WARP identity or Aether runtime state is included. A clean installation starts with fresh panel state and fresh Aether identities unless runtime data is separately restored from a secure backup.

There is no independent `cloudflared` service in the audited server. Aether's WARP/MASQUE transport is not a `cloudflared` daemon.

## Deployment caution

This is a clean-install baseline. Do not deploy it over the current `/opt/aether-xray` project. Verify on a separate host or with different project/container names and unused ports first.
