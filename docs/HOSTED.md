# Hosted runtime: deployment checklist and operations

This is the runbook for operating Whole's hosted surfaces yourself:
`whole hosted` (sync + registry over HTTP, `whole/hosted.py`) and
`whole serve` (the product runtime, `whole/runtime.py`), with the
backup/restore drill, dashboard and preflight in
`whole/hosted_ops.py`.

**Honest gate first: no public Whole hosting exists.** There is no
hosted service to sign up for, no public registry, no managed TLS,
no clustered deployment. What exists is a single-process,
stdlib-only Python server over one SQLite file plus a registry
directory, with the controls in [SECURITY-MODEL.md](SECURITY-MODEL.md).
This document is readiness for a deployer who runs that server on
their own machine or VPS, behind their own reverse proxy. If you
need multi-instance scaling, managed backups or an SLA, you are
building that layer yourself; nothing here pretends otherwise.

## What you are deploying

Durable state is exactly two things, which is what makes the
backup drill below complete:

| State | Where | Contents |
| --- | --- | --- |
| Runtime database | one SQLite file (`--db`) | records, append-only audit/event log, actor tokens (hashes), consents, the per-person identity store (`identity_*` tables, same file by design), the sync log (`sync_*` tables, incl. the persisted node id) |
| Registry | one directory (`--registry`) | published module directories with `manifest.json` provenance |

Everything else (rate-limiter windows, SSE replay, notification
ledger, telemetry counters) is in-memory and resets on restart.
Telemetry resetting is expected: the audit log in SQLite is the
durable record, the dashboard derives request/error counts from it.

One process, one writer. Do not run two servers against the same
database file, and never run a restored copy alongside the original:
the sync node id is persisted in the database, and two live copies
would impersonate one node.

## Preflight

Run these before first start and before every upgrade. All are
local; none phone home.

```sh
whole doctor --json                      # environment diagnosis
python3 -m whole.hosted_ops preflight \
    --db /srv/whole/whole.db --registry /srv/whole/registry \
    --host 127.0.0.1 --doctor            # deployment checklist
whole check app.whole                    # graph must check clean
whole scan-secrets .                     # zero findings before push
```

`preflight` never prints secret values, only presence and length.
It fails (exit 1) on: Python < 3.10, a non-loopback bind without a
hosted token, a too-short key, a database path that is a directory /
missing its parent / not SQLite, a missing registry directory, and
< 10 MiB free disk. Warnings are the honest gates: plain HTTP (TLS
is yours, below), unsigned sync, identity admin disabled, unsigned
backups, a world-readable database file, a database that does not
exist yet (expected on first deploy; on an upgrade it means the
path is wrong and history would silently restart — treat it as a
stop sign there).

### Secrets and environment

Inject secrets via the environment or your secret manager, never
in the repo, the unit file's world-readable parts, or chat.

| Variable | Used by | If unset |
| --- | --- | --- |
| `WHOLE_HOSTED_TOKEN` | `whole hosted` bearer gate | server is open to whoever can reach it; registry publishing is disabled (fail-closed) |
| `WHOLE_SYNC_KEY` | sync event HMAC signing (hex or raw, ≥ 16 bytes) | sync events are unsigned; peers are trusted |
| `WHOLE_IDENTITY_ADMIN_TOKEN` | `whole serve --require-identity` admin endpoints | identity administration over HTTP is disabled (safer default; seed the DB instead) |
| `WHOLE_BACKUP_KEY` | `whole.hosted_ops` backup manifest signing (hex or raw, ≥ 16 bytes) | backups are checksummed but unsigned; tampering is detectable only against a trusted copy of the manifest |

Generate keys with `whole.security.generate_key()` (32 bytes).
Rotate on suspicion: token rotation is a restart with the new
value; sync-key rotation must be coordinated with peers (old-key
events stop verifying); backup-key rotation means old backups need
the old key to verify — keep retired backup keys until those
backups age out. Known gap: the hosted registry signing key
(`registry_signing_key` in `whole/hosted.py`) is a constructor
parameter the CLI does not yet wire to an environment variable, so
CLI-hosted publishes are unsigned unless you embed the server.

### TLS termination and reverse proxy

The hosted and runtime servers are **plain HTTP**. Terminate TLS
at a reverse proxy you operate (nginx, Caddy, a cloud load
balancer) and bind Whole to loopback behind it:

```sh
WHOLE_HOSTED_TOKEN=... WHOLE_SYNC_KEY=... \
  whole hosted app.whole --host 127.0.0.1 --port 8767 \
      --db /srv/whole/whole.db --registry /srv/whole/registry
```

Proxy requirements, including one Whole-specific gotcha:

- **Rewrite the `Host` header to the loopback upstream**
  (e.g. nginx `proxy_set_header Host 127.0.0.1:8767;`). A
  loopback-bound Whole server refuses non-loopback `Host` headers
  as a DNS-rebinding guard (`request_origin_allowed` in
  `whole/security.py`); a proxy that forwards the public hostname
  gets 403s. Cross-origin `Origin` headers are likewise refused.
- Forward `Authorization` untouched; the bearer token is the gate.
- Cap request bodies at the proxy at or below Whole's own caps
  (16 MiB hosted, 1 MiB runtime) so floods die at the edge.
- Rate-limit at the proxy too. Whole's per-IP limiter sees the
  proxy's IP for every client unless you bind and expose directly,
  which collapses per-client limits into one shared bucket — the
  per-client publish/fetch limits key on IP + bearer fingerprint,
  so they still distinguish token holders, but the global per-IP
  limit becomes global. Size proxy limits accordingly.
- Serve the dashboard HTML/JSON (below) only behind your own auth;
  it contains counts and operation names, never record contents,
  but it is still operational detail.

Do not expose the server directly on a non-loopback interface
without the token set, and prefer not to at all: actor-token mode
is local-dev grade (anyone who can reach `POST /api/tokens` can
mint a token) unless you run `--require-identity` /
`--require-auth` with the token endpoint disabled. See the
deployer checklist in [SECURITY-MODEL.md](SECURITY-MODEL.md).

## Process supervision

Run one supervised process per deployment. A systemd sketch:

```ini
[Unit]
Description=Whole hosted sync+registry
After=network.target

[Service]
User=whole
WorkingDirectory=/srv/whole
EnvironmentFile=/srv/whole/secrets.env
ExecStart=/usr/bin/python3 -m whole hosted app.whole \
    --host 127.0.0.1 --port 8767 \
    --db /srv/whole/whole.db --registry /srv/whole/registry
Restart=on-failure
RestartSec=5
# SQLite + one writer: never run a second instance.
UMask=0077

[Install]
WantedBy=multi-user.target
```

- `secrets.env` mode 0600, owned by the service user; the data
  directory 0700, database 0600 (it holds records and token
  hashes). `UMask=0077` keeps new files that way.
- Health: `GET /health` returns `{ok, ...}` unauthenticated
  (detail requires the bearer token). Point the supervisor/proxy
  health check at it; alert on non-200, not on body content.
- Logs are the process's stdout/stderr; there is no log file or
  rotation in Whole. Capture with journald/your platform and
  rotate there. The audit log in SQLite, not the process log, is
  the record of what operations ran.
- Shutdown: Ctrl+C / SIGINT stops cleanly. There is no SIGTERM
  handler in the CLI loop yet, so a supervisor's SIGTERM kills the
  process; SQLite journal recovery makes this safe for committed
  data, but prefer `KillSignal=SIGINT` with a stop timeout so
  in-flight requests finish.
- `whole docker app.whole` emits a Dockerfile + compose file for
  the runtime if you deploy containers; the same one-writer,
  volume-for-`--db`-and-registry, secrets-via-environment rules
  apply. The database must be on a persistent volume, never the
  container layer.

## Capacity and resource limits

Enforced limits are inventoried in `whole/resilience.py`
(`whole resilience limits` prints them, introspected from the
owning modules so they cannot drift from the code). The ones that
size a hosted deployment:

| Surface | Limit | Source |
| --- | --- | --- |
| Hosted HTTP request body | 16 MiB | `whole.hosted._MAX_BODY` |
| Hosted HTTP response | 64 MiB | `whole.hosted._MAX_RESPONSE` |
| Hosted global rate limit | 600 req / 60 s / IP | `whole.hosted` default |
| Registry publish rate limit | 30 / min / client (IP + bearer fingerprint) | `DEFAULT_PUBLISH_RATE_LIMIT` |
| Registry fetch rate limit | 300 / min / client | `DEFAULT_FETCH_RATE_LIMIT` |
| Registry publish payload | 4 MiB | `DEFAULT_REGISTRY_MAX_PAYLOAD_BYTES` |
| Registry module size / files / count | 2 MiB / 64 files / 1000 modules | `whole.hosted` defaults |
| Runtime HTTP request body | 1 MiB | `whole.runtime._MAX_BODY` |
| Runtime rate limit | 600 req / 60 s / IP | `whole.runtime.make_server` |
| Runtime SSE replay log | 1000 events, stream clamp 300 s | `WholeRuntime(sse_replay_limit=1000)` |
| Rate-limiter keys | 10 000, fail-closed | `whole.security.RateLimiter` |
| Sync events per envelope | 10 000 | `resilience.validate_sync_envelope` |
| Bounded source / graph | 1 MiB / 10 000 nodes | `resilience.DEFAULT_SOURCE_LIMITS` |

Capacity planning from those numbers: disk = database + registry +
one backup of each + logs, with the preflight headroom warnings as
the floor, not the plan. Memory is one Python process; the largest
single allocation shapes are a 16 MiB request body and a 64 MiB
sync/registry response, so a few hundred MiB is a sane container
floor, not a measured guarantee. Throughput is bounded by one
SQLite writer and Python threads; there are no published load
numbers for the hosted server, and inventing some here would be
dishonest. Measure with your graph (`whole perf` covers checker/
generator scales, not hosted HTTP) before promising anyone a rate.
Known unbounded surfaces (parser/checker on untrusted source,
whole-table list/audit reads) are listed by
`whole resilience limits` under `unbounded`, each with its repair;
the HTTP edges cap what reaches them, direct library callers are
trusted.

## Backup and restore drill

Backups are a directory: a consistent SQLite snapshot (backup API,
safe while the server runs — never `cp` a live WAL database), a
copy of the registry tree, and `manifest.json` with SHA-256 + size
for every file, per-table row counts and an integrity verdict,
HMAC-signed when `WHOLE_BACKUP_KEY` is set.

```sh
export WHOLE_BACKUP_KEY=...            # from your secret manager
python3 -m whole.hosted_ops backup \
    --db /srv/whole/whole.db --registry /srv/whole/registry \
    --out /srv/backups/2026-12-31 --label "pre-upgrade"
python3 -m whole.hosted_ops verify /srv/backups/2026-12-31 \
    --require-signature
python3 -m whole.hosted_ops restore /srv/backups/2026-12-31 \
    --dest /srv/whole-restored --require-signature
```

Rules the drill enforces, so you do not have to remember them:

- Backup refuses a non-empty destination (one directory per
  backup); `overwrite=True` / `--overwrite` moves the old backup
  to `<out>.pre-backup` instead of deleting it. The backup is
  assembled in a temp sibling and renamed into place, so a crashed
  backup never looks complete.
- Verify detects missing, extra, resized or altered files,
  manifest path traversal, snapshot corruption, row-count drift
  and signature mismatch. A signed backup verified without the key
  warns; `--require-signature` makes unsigned or unverifiable a
  failure. Verify every backup after taking it, and re-verify
  before relying on an old one.
- Restore verifies first and refuses a corrupt/tampered backup
  outright, writing nothing. It refuses a non-empty destination;
  `--overwrite` moves the old destination to `<dest>.pre-restore`.
  After copying, the restored tree is re-verified (checksums,
  SQLite integrity, table counts, registry modules through the
  registry gate) before success is reported.
- A restored tree verifies as a backup until the server writes to
  it. Restore into a fresh directory, start the server against it
  on a scratch port, check `/health` and the dashboard, then swap.
- **Backups are not encrypted.** Anyone with the backup directory
  has the records, token hashes and identity data. Store and
  transport backups with the same care as the database (0600,
  encrypted volume/object storage, off-host copy). Signing detects
  tampering; it does not provide confidentiality, and HMAC is
  symmetric — anyone who can verify can forge.

Rehearse the drill on a schedule (the test-suite version is
`tests/test_rc6_hosted.py`: seed, backup, destroy, restore, verify
records/audit/identity/registry; corrupt-backup and
restore-over-existing refusals). A backup you have never restored
is a hope, not a backup.

## Observability dashboard

```sh
python3 -m whole.hosted_ops dashboard app.whole \
    --db /srv/whole/whole.db --html /srv/whole/dashboard.html \
    --peer-vector shop-tablet='{"node-hosted": 41}'
```

Emits a JSON payload (`whole-hosted-dashboard/1`) and, with
`--html`, a static page (inline CSS, no scripts, no external
assets) you serve behind your own auth. There is deliberately no
new server route; generating the file on a cron/supervisor timer
keeps the attack surface unchanged. Payload sections:

- `requests` — total/ok/errors/error-rate from the audit log (one
  entry per `execute`, refusals included, so rates are honest),
  broken down by operation, error code, HTTP status and actor.
  `__`-prefixed federation/notification bookkeeping entries are
  counted separately under `audit.system_entries`.
- `refusals` — money-rule refusals (`money_rule_violation`,
  W039–W043), consent denials (`consent_required`,
  `consent_limit_exceeded`, …), permission and invariant refusals,
  each by code and operation. A spike in money/consent refusals is
  either an attack or a broken client; either way, look.
- `telemetry` + `budgets` — operation counts and latency from the
  runtime's budget tracker, and declared-budget status
  (`ok` / `warning` / `blown` / `unenforced` / `none_declared`)
  with W020 diagnostics. Telemetry is in-memory: after a restart
  it counts from zero while audit-derived requests do not. The
  payload says which source each number came from.
- `sync` — node id, vector, state hash, local event count, and
  per-peer lag (events the peer is missing + events you are
  missing) for each `--peer-vector` you supply from that peer's
  `GET /sync/vector`. Without a sync node the section reports
  `available: false` instead of inventing numbers.
- `health` — `ok` / `degraded` with reasons (blown budget, error
  rate > 25% over ≥ 20 requests, nonzero sync lag). It is a
  summary of the payload, not a substitute for reading it.

Alert on: `/health` non-200, dashboard `health.status` degraded,
backup verify failure, disk headroom below your plan. There is no
metrics exporter (Prometheus/OTLP) yet; the JSON payload is the
integration point if you build one.

## Upgrade and rollback

Upgrades use release bundles (`whole release <version>`,
`whole release-verify <tarball>`: deterministic tarball with
SHA256SUMS and SBOM) plus the backup drill. Schema handling, in
the order it can bite:

1. **Graph schema** — `whole compat graph.json` reports the graph
   schema version and migration path; pre-1.0 graphs migrate with
   `whole.compat.migrate_graph`. Check the new graph with
   `whole check` before it serves anything.
2. **Record shape** — when entity fields change between graph
   versions, `whole.evolution.verify_migration` (via
   `whole.release.run_upgrade_migration`) builds the migration,
   applies it to records, and proves the new graph checks and
   simulates. `whole diff old.whole new.whole` gives the graph
   diff + migration plan; `whole migrate-sql` emits forward/
   rollback DDL for ejected SQL deployments.
3. **Runtime SQLite schema** — additive only: the runtime creates
   missing tables and adds missing columns on open (e.g.
   `tokens.expires_at`, `events.identity_json`, `tenant_id`). There
   is no destructive migration and no downgrade path in code,
   which is exactly why rollback is a restore, not a reverse
   migration.

Procedure:

```sh
# 1. Verify the bundle before anything touches production.
whole release-verify whole-1.0.0.tar.gz
# 2. Signed backup of the live state; verify it.
python3 -m whole.hosted_ops backup --db /srv/whole/whole.db \
    --registry /srv/whole/registry --out /srv/backups/pre-upgrade
python3 -m whole.hosted_ops verify /srv/backups/pre-upgrade \
    --require-signature
# 3. Rehearse: restore the backup to staging, start the NEW
#    version against it on a scratch port, run preflight,
#    /health and the dashboard; run any record migration there.
# 4. Stop the old process (SIGINT), swap code + graph, start,
#    watch /health and the dashboard error rate.
```

Rollback is the mirror: stop, restore the pre-upgrade backup into
a fresh directory, start the old bundle against it, verify health
and dashboard. Honest costs: writes accepted after the backup are
lost unless sync peers re-replicate them (signed sync makes that
safe to accept; unsigned peers are trusted, so know your peers),
and the restored database carries its original sync node id — the
failed new instance must stay stopped, or two copies impersonate
one node. Until 1.0.0 ships, only the latest release receives
security fixes ([SECURITY-MODEL.md](SECURITY-MODEL.md)), so
"stay on the old version" is a short bridge, not a strategy.

## Honest gates

- No public hosting, public registry, managed TLS, clustering,
  failover, metrics exporter or encrypted backups exist. This
  document plus `whole/hosted_ops.py` is the readiness layer; the
  service, if any, is yours.
- Availability is single-process/single-writer. Rate limiting and
  structured refusal on corrupt/locked databases exist
  (`whole/resilience.py`); horizontal scale does not.
- Signing is symmetric HMAC (sync, registry, backups). Node
  Ed25519 identity exists (`whole/node_identity.py`) but pinned-key
  distribution is yours; there is no PKI.
- Payments and notification transports are sandboxes; money rules
  and consent are enforced, real money movement is not wired.
- No independent security audit has happened. Controls are tested
  by the repository suite (including the rc6 drill in
  `tests/test_rc6_hosted.py`), not by an external auditor.
- The `whole backup|backup-verify|restore|dashboard|preflight`
  CLI commands are wired into `whole/cli.py` (rc6) and delegate to
  `whole/hosted_ops.py` with the same arguments as
  `python3 -m whole.hosted_ops …`.
