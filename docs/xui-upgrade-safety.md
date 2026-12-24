# 3x-ui upgrade safety test

## Scope

The CI integration test exercises one explicit Docker image upgrade path:
3x-ui v3.12.0 to v3.13.0. It runs only on an ephemeral GitHub Actions runner
and uses a temporary runtime directory with synthetic settings, inbound,
client, and client-to-inbound association records. It never reads .env,
repository runtime/, production databases, real certificates, ACME accounts,
or real client records.

The baseline and candidate images are pinned by their published multi-platform
manifest digests in the test script. This test does not change
versions.lock.json; the deployed/default image remains unchanged until a
separate reviewed decision.

## What the upgrade test proves

1. The baseline v3.12.0 container initializes the disposable database.
2. The manager's real snapshot implementation captures the panel database,
   ACME directory, and certificate directory while the panel is stopped.
3. The v3.13.0 image starts against that database and exposes both management
   and subscription TCP listeners.
4. SQLite reports PRAGMA integrity_check = ok; the synthetic settings row,
   configured subPort, disabled inbound record, client record, and their
   association survive migration.
5. Restoring the pre-update snapshot restores the database and both auxiliary
   directories, and the baseline v3.12.0 image starts again with the restored
   data.

The synthetic inbound is disabled and uses port 0; it is a database migration
fixture, not a live Xray traffic test. The upgrade test does not prove real
client connectivity, subscription rendering, custom routing behavior, or
compatibility of every stored Xray configuration.

## v3.13.0 geodata compatibility

The production Xray routing configuration supplied for review has no top-level
`geodata` section and no custom DNS geodata references. It names the two Iran
databases only in `routing.rules`:

- `ext:geoip_IR.dat:ir`
- `ext:geosite_IR.dat:ir`

Upstream issue #7780 concerns a different case: regional files declared only
in the top-level Xray `geodata` section, without also being referenced by
routing, DNS, transport, outbound, or inbound sniffing configuration. The
v3.13.0 source scans `routing` and recognizes `ext:` tokens; its download
allowlist includes both Iran database filenames. Therefore the reported #7780
failure mode does not match the reviewed production configuration.

The additional `panel-geodata-routing-compatibility` CI job checks this against
the exact upstream v3.13.0 source. It runs upstream's missing-geofile and
on-demand restart tests, builds that release's Xray core, and runs its real-core
routing test. It also injects a repository-owned synthetic fixture containing
both Iran `ext:` references and asserts that the v3.13.0 downloader identifies
both files as missing/eligible for download. The fixture contains no real
usernames, credentials, or production data.

This establishes that v3.13.0's code path is designed to download the two
files when they are referenced in routing. It does not prove that the
production host can reach the Iran geodata upstream at upgrade time. Before
recreating the production container, outbound access to the configured
geodata source(s) must be available; otherwise the files must be supplied
through a separately verified, persistent asset path.

## v3.13.0 subscription output and client data path

The separate `panel-subscription-output-compatibility` CI job exercises the
exact upstream v3.13.0 subscription implementation. It runs focused upstream
tests for VLESS and VMess JSON output, flat Trojan/Shadowsocks JSON server
objects, and the golden share-link fixtures. It also builds the exact Xray
core shipped by that release and runs the upstream end-to-end test
`TestShadowsocksRealityGeneratedJSONConnects`: the test consumes JSON emitted
by the panel's subscription generator, starts local Xray server and client
processes, and verifies that application traffic crosses the generated
client configuration successfully.

All keys, endpoints, clients, and traffic in that test are synthetic and local
to the CI runner. This is a release-level compatibility test of the upstream
subscription generator and Xray core; it does not yet feed the migrated
temporary SQLite database from `test_panel_upgrade.py` into the subscription
server. Therefore it must not be interpreted as proof that every migrated
production inbound/client record renders correctly after upgrade.

## Other v3.13.0 compatibility notes

- Xray-core 26.12.22 changes XDRIVE transport and the xmc mask wire format.
  Older cores cannot connect to the new core; clients and chained servers at
  the other end must be upgraded together if either feature is used.
- JSON subscriptions now emit flat Trojan and Shadowsocks server objects.
  Clients using those JSON subscriptions should run Xray-core 25.10.15 or newer.
- Regional Iran/Russia geo databases are no longer bundled in the Docker image.
  They are downloaded on demand, so the server must be able to reach the
  configured upstream when a config first names them.
- On PostgreSQL the panel holds a session-level lock; installations using a
  pooler need session pooling or a direct connection.

These are release-specific operational checks, not covered by a passing
container/database migration test. Production rollout remains blocked until
the actual production client compatibility and geodata source reachability
are checked.

## Upgrade gate

This is evidence for one controlled migration path, not permission to enable
panel upgrades. The update-x-ui and promote x-ui operations remain
unavailable until the supported source-version range, representative
synthetic inbound/client fixtures, failure injection during migration,
restart/health behavior, and rollback boundaries are covered. A database
rollback must always pair the pre-update database snapshot with the exact
pre-update image; restoring an old database under a newer image is not a
supported rollback procedure.

## Upstream migration review

The v3.13.0 release includes automatic rewrites for stored Xray outbound
settings, plus database initialization and normalization routines. A
successful container start or file-level backup alone is not proof that all
real-world settings are preserved. The test checks SQLite integrity and
representative synthetic panel records, not every possible legacy database
shape.

No production service is updated by this workflow.
