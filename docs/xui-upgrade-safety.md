# 3x-ui upgrade safety test

## Scope

The CI integration test exercises one explicit upgrade path: 3x-ui v3.11.0 to
the digest-pinned v3.12.0 image in `versions.lock.json`. It runs only on an
ephemeral GitHub Actions runner and uses a temporary runtime directory with
synthetic settings data and marker files. It never reads `.env`, repository
`runtime/`, production databases, real certificates, ACME accounts, or client
records.

## What the test proves

1. The baseline v3.11.0 container can initialize and open the test database.
2. The manager's real snapshot implementation captures the panel database,
   ACME directory, and certificate directory while the panel is stopped.
3. The v3.12.0 image starts against that database and exposes both the management
   and subscription TCP listeners. The separate panel runtime integration job
   continues to verify the private HTTP route.
4. SQLite reports `PRAGMA integrity_check = ok`; the synthetic settings row
   and configured `subPort` survive migration.
5. Restoring the pre-update snapshot restores the database and both auxiliary
   directories, and the baseline v3.11.0 image starts again with the restored
   data.

The test intentionally does not claim that every historical 3x-ui version or
every real-world panel dataset has been covered. It also does not test external
ACME renewal, real certificate validity, Xray traffic, or client subscription
behavior.

## Upgrade gate

This is evidence for one controlled migration path, not permission to enable
panel upgrades. The `update-x-ui` and `promote x-ui` operations remain
unavailable until the supported source-version range, representative
synthetic inbound/client fixtures, failure injection during migration,
restart/health behavior, and rollback boundaries are covered. A database
rollback must always pair the pre-update database snapshot with the exact
pre-update image; restoring an old database under a newer image is not a
supported rollback procedure.

## Upstream migration review

The v3.12.0 upstream database initialization includes both GORM schema
migration and data-normalization/cleanup routines. Among other operations,
the source includes table rebuilds for legacy SQLite constraints, column
backfills, index changes, and pruning of orphaned records. Those operations
make a successful container start or a file-level backup insufficient proof
of reversibility. See the upstream
[3x-ui v3.12.0 database implementation](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/internal/database/db.go)
and [migration model coverage test](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/internal/database/migration_models_test.go).

No production service is updated by this workflow.
