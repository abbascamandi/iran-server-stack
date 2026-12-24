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

## What the test proves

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
fixture, not a live Xray traffic test. The integration test does not prove
real client connectivity, subscription rendering, custom routing behavior,
or compatibility of every stored Xray configuration.

## v3.13.0 upstream compatibility notes

The upstream v3.13.0 release notes require attention to the following before
any production upgrade:

- Xray-core 26.12.22 changes XDRIVE transport and the xmc mask wire format.
  Older cores cannot connect to the new core; clients and chained servers at
  the other end must be upgraded together if either feature is used.
- JSON subscriptions now emit flat Trojan and Shadowsocks server objects.
  Clients using those JSON subscriptions should run Xray-core 25.10.15 or newer.
- Regional Iran/Russia geo databases are no longer bundled in the Docker image.
  They are downloaded on demand, so the server must be able to reach GitHub
  before the container is recreated.
- Upstream issue
  https://github.com/MHSanaei/3x-ui/issues/7780 reports that files declared
  only in the Xray geodata section can be missed by the on-demand downloader,
  preventing Xray startup when those files are absent. This issue was open
  when this test plan was prepared. The CI fixture does not currently
  reproduce this exact custom-geodata configuration.

These are release-specific operational checks, not covered by a passing
container/database migration test. Production rollout remains blocked until
the geodata issue is fixed upstream or the actual production configuration is
verified not to be affected, and client compatibility is checked.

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
