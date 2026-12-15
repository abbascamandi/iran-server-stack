# Aether instances

Each `*.json` file describes one independent Aether service. The manager discovers every JSON file; service count is not hardcoded.

To add another instance, copy an existing manifest, assign a matching unique `id`/filename and an unused host port, then render and validate. Its persistent state is placed under `runtime/aether/<id>`.

## Runtime-only settings

An optional `runtime/env/<id>.env` file can add per-instance settings not committed to Git, such as a custom `AETHER_MASQUE_SNI`. The Compose definition marks this file optional. Do not place WARP identity, private keys, certificates or panel credentials in manifests; WARP/Aether identity files are created under that instance's `/data` volume.

`AETHER_SOCKS` is the main SOCKS5 listener address. It is not the upstream proxy setting. If an instance uses a dedicated Psiphon listener (`AETHER_PSIPHON_BIND`), keep that separate setting and its host port aligned with the manifest.

Host-published ports always bind to `127.0.0.1`; Aether SOCKS listeners have no authentication and must not be exposed publicly.

## End-to-end health checks

Every instance manifest must declare `healthcheck.type` as `cloudflare-trace` and set `healthcheck.expected_warp` to `on` or `off`. The operations manager sends an HTTPS request to Cloudflare's trace endpoint through that instance's local SOCKS5 listener, requires HTTP 200, and compares the returned `warp` field with the manifest. It also reports `loc` and `colo` when present. This verifies HTTPS egress through the configured local SOCKS5 listener; `warp=off` by itself does not prove Psiphon internals are healthy, so application logs remain useful for diagnosing the Psiphon transport.
