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
5. The v3.13.0 candidate serves both the raw /sub/{subId} and JSON
   /json/{subId} HTTP endpoints using the enabled synthetic VLESS client,
   inbound, and client_inbounds association stored in the migrated SQLite
   database. The test checks the emitted UUID, subscriber host, and inbound
   port rather than only calling the subscription generator in isolation.
6. Restoring the pre-update snapshot restores the database and both auxiliary
   directories, and the baseline v3.12.0 image starts again with the restored
   data and both synthetic client/inbound fixtures.

The disabled port-0 inbound remains a migration sentinel. A second enabled,
synthetic VLESS inbound/client pair is used for the subscription check; it
uses a documentation-only subscriber hostname and a high test port. The test
requests the candidate's actual HTTP subscription endpoints after migration,
but it does not prove public client connectivity, TLS/certificate behavior,
custom routing behavior, or compatibility of every stored Xray configuration.
The separate release-level subscription test covers a local Xray client-to-
server traffic path using generated subscription JSON, but it does not use this
migrated SQLite fixture for that traffic test.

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
  configured upstream when a config first names them. In the v3.13.0 installer
  script, Iran assets (geoip_IR.dat and geosite_IR.dat) come from
  FDeghy/Iran-v2ray-rules; this is distinct from the global
  Loyalsoldier/v2ray-rules-dat source. The exact source selection is visible
  in the v3.13.0 x-ui.sh:
  https://github.com/MHSanaei/3x-ui/blob/v3.13.0/x-ui.sh
- On PostgreSQL the panel holds a session-level lock; installations using a
  pooler need session pooling or a direct connection.

These are release-specific operational checks, not covered by a passing
container/database migration test. Production rollout remains blocked until
the actual production client compatibility and geodata source reachability
are checked.

## Failure injection and recovery

The migration integration test also injects a deterministic startup failure
before the candidate can write to the baseline SQLite database. It mounts only
the disposable database file read-only while leaving the rest of the temporary
runtime writable. The test requires the candidate container to exit
unsuccessfully, verifies that the database is byte-for-byte unchanged and
passes SQLite integrity plus the synthetic fixture checks, then simulates
partial changes to the database, ACME directory, and certificate directory.

Recovery uses the real snapshot restore implementation with the pre-update
snapshot and starts the exact v3.12.0 baseline image again. The test verifies
the settings sentinel, synthetic inbound/client association, subscription
settings, ACME fixture, and certificate fixture after recovery. It then
continues with the normal writable v3.12.0-to-v3.13.0 migration and the
successful-upgrade rollback test.

This failure injection proves fail-closed behavior when SQLite writes are
denied during candidate startup and verifies recovery from a partially changed
disposable runtime. It does not simulate every possible crash point inside
SQLite migration, power loss, filesystem corruption, Docker daemon failure,
or failure during extraction of a backup archive. The candidate is prevented
from writing the database in this scenario; this is not a substitute for
exhaustive migration fault injection.

The integration test also exercises the real `cmd_restore_backup` command
against a synthetic manual backup. It injects an interruption into the real
`restore_snapshot` implementation immediately after the first runtime root
has been removed, so the requested restore has crossed its destructive
boundary but has not completed. The command must then restore the automatically
created `pre-restore` safety snapshot. The test verifies the preserved SQLite
sentinel, ACME and certificate fixtures, and a successful restart of the exact
baseline image. Existing unit tests separately verify that a failure of the
safety recovery itself reports both backup IDs and does not claim recovery.

## Upgrade and rollback gate

The repository now exposes a guarded `update-x-ui` operation for the optional
panel service. It accepts only the digest-pinned candidate generated by
`releases.py stage`, requires the currently running panel image to match the
active lock, and requires the current panel to pass its read-only health check
before downtime. It pulls the candidate first, stops only `x-ui`, snapshots
the SQLite database, ACME state, and certificate directory, then recreates
only that service.

After startup, the updater waits for both configured TCP listeners, a readable
SQLite `subPort` matching configuration, and a successful response from the
private panel HTTP route. A failed check triggers automatic rollback using the
pre-update snapshot paired with the exact pre-update image. A second safety
snapshot protects the failed candidate state during recovery. If recovery also
fails, both backup identifiers are reported and the runtime data must be
preserved for manual recovery.

`releases.py promote x-ui` remains a separate explicit step. It verifies that
the candidate image is running in the expected Compose project, on host
networking, with the exact database/ACME/certificate mounts, and that the
read-only panel health command succeeds. It changes only the active lockfile;
it never deploys or restarts a container.

The generic `rollback BACKUP_ID` command supports the panel update snapshot
both before and after promotion. If the panel lock was promoted, it is changed
back to the recorded previous lock only after the old image and old database
have been restored and health-checked successfully. Aether rollback semantics
remain unchanged.

A database rollback must always pair the pre-update database snapshot with the
exact pre-update image; restoring an old database under a newer image is not a
supported rollback procedure. The CI tests use synthetic records and temporary
runtime directories only; they do not read or change production data.

## Temporary upgrade of the existing Aether-Xray deployment

The temporary `--existing-aether-xray` profile exists only for the confirmed production layout:

- Compose project: `aether-xray`
- Project directory: `/opt/aether-xray`
- Compose file: `/opt/aether-xray/compose.yaml`
- Service/container: `x-ui` / `x-ui-panel`
- Persistent mounts: `data/3xui`, `data/acme`, and `data/certs`
- Network and restart policy: host networking and `unless-stopped`

Before health checks, update, or rollback, the profile resolves the original Compose file and requires the service definition to retain the same container name, host network, restart policy, and exactly those three bind mounts. It also checks the running container's Compose project/service/working-directory/config-file labels and live mount destinations. A mismatch fails before the updater stops the panel. Compose commands explicitly use the original project name, project directory, and file; the update runs only `x-ui`, with `--no-deps`, and does not rename or migrate the project.

For the v3.13.0 release, the update path performs an additional pre-downtime reachability check for both Iran GeoData assets at `FDeghy/Iran-v2ray-rules`. The release no longer bundles the Iran/Russia GeoData files inside its Docker image; when a config references them, the core downloads them on first use. After startup the legacy health check also confirms that an Xray worker process is running, not merely that the web panel and subscription listeners respond.

The updater fingerprints stable inbound identity/settings, embedded clients/peers, the independent client registry and client-to-inbound associations, stable client-traffic identity/configuration fields, the panel login account table, optional client IP restrictions, and stable global panel settings before stopping the panel. It canonicalizes documented v3.13.0 migrations so valid upstream changes do not trigger a false rollback: refused XHTTP/XDNS stream values, legacy SOCKS-to-Mixed, missing subscription IDs/Telegram IDs, and removed VMess/Shadowsocks cipher values. It ignores newly added internal ownership/incarnation columns, usage counters, and transient session fields. All remaining account identities, credentials, client secrets, inbound identity/ports, and stable panel settings must remain identical. Xray template/version settings intentionally migrated by the release are excluded from the global-settings fingerprint. The post-start database must pass SQLite integrity checking and match the normalized pre-upgrade fingerprint. A mismatch enters the existing automatic rollback path. The private metadata stores hashes and counts only, never usernames, password hashes, emails, IP addresses, UUIDs, passwords, or raw inbound/client settings.

For v3.13.0, Xray-core changes the wire format used by XDRIVE transport and the `xmc` mask; older clients and chained servers using either are incompatible until updated together. The legacy preflight detects these features in inbound settings and refuses to stop the panel when they are present. JSON subscriptions that contain Trojan or Shadowsocks entries now use a flat format; clients consuming those JSON subscriptions require Xray-core 25.10.15 or newer. Review the [official v3.13.0 release notes](https://github.com/MHSanaei/3x-ui/releases/tag/v3.13.0) before deployment.

Snapshots use paths relative to the external data directory and are stored outside the checkout at `/opt/aether-xui-backups/stack-operations/`. Restore maps only the verified snapshot roots back to the external data directory. The profile obtains the original `subPort` and private `webBasePath` from the existing SQLite settings instead of assuming the new-install defaults. The original subscription port is recorded in the update metadata and reused during rollback health verification.

Use:

- `python3 scripts/releases.py stage`
- `sudo python3 scripts/operations.py health x-ui --existing-aether-xray`
- `sudo python3 scripts/operations.py update-x-ui --existing-aether-xray`
- `sudo python3 scripts/operations.py backup-list --existing-aether-xray`
- `sudo python3 scripts/operations.py backup-verify BACKUP_ID --existing-aether-xray`
- `sudo python3 scripts/operations.py rollback BACKUP_ID --existing-aether-xray`
- `python3 scripts/releases.py promote x-ui --existing-aether-xray` only after validation

The profile is intentionally limited to this one x-ui deployment. It does not support updating or rolling back the Aether services and does not modify the normal clean-install mode. CI exercises the external-path mapping, exact Compose identity/mount checks, SQLite-based port/private-route lookup, and promotion flag with synthetic data; it does not connect to or modify production.

## Upstream migration review

The v3.13.0 release includes automatic rewrites for stored Xray outbound
settings, plus database initialization and normalization routines. A
successful container start or file-level backup alone is not proof that all
real-world settings are preserved. The test checks SQLite integrity and
representative synthetic panel records, not every possible legacy database
shape.

No production service is updated by this workflow. The read-only-database failure scenario and recovery checks run only against synthetic data in the ephemeral CI runtime.
