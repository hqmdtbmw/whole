# Interop depth (rc4): TypeScript eject, SQL migrations, Docker

Whole v1.0.0-rc4, Lane 3. `whole/interop_rc4.py` adds three
generators on top of the rc1 interchange exporters
([INTERCHANGE.md](INTERCHANGE.md)). Each is a pure function: graph
dict (or `.whole` source text) in, `{filename: content}` dict out.
Nothing writes files, opens sockets or downloads anything;
`write_generated(files, out_dir)` is the one guarded writer (refuses
absolute paths and `..` escapes) for whoever wires the CLI.

```python
from whole.parser import parse
from whole.interop_rc4 import (
    eject_typescript_server, sql_migration, sql_migration_plan,
    docker_files, write_generated)

graph = parse(open("examples/inventory.whole").read())
write_generated(eject_typescript_server(graph), "dist/ts-server")
write_generated(sql_migration(old_graph, graph), "dist/migration")
write_generated(docker_files(graph,
                source_file="examples/inventory.whole"), ".")
```

## 1. Eject to a TypeScript server skeleton

`eject_typescript_server(graph, port=8787)` returns `server.ts`,
`server.mjs`, `package.json`, `tsconfig.json`, `README.md`.

- `server.ts` starts with the typed contract from
  `interchange.export_typescript` (one interface per entity, status
  lifecycles as string-literal unions, `<Operation>Input` interfaces,
  `WholeActor` union), then the runnable server with spec types
  (`WholeEntitySpec`, `WholeOperationSpec`, ...).
- `server.mjs` is the **identical logic without type annotations**,
  generated from the same body text (annotations are applied by
  checked string replacement, so the twins cannot silently drift).
  It runs and syntax-checks on stock Node >= 18 with zero installs:
  `node --check server.mjs`, `node server.mjs`. `server.ts` runs
  directly on Node >= 22.6 (type stripping) or through your own
  `tsc`; `npm run typecheck` needs the devDependencies
  (typescript + @types/node) declared in `package.json`. Runtime
  dependencies are empty either way — `node:http` only. The ejected
  TypeScript has **not** been verified with `tsc` inside this repo
  (zero-dependency rule: no typescript installed here); syntax is
  verified via Node's type stripping where available, and the `.mjs`
  twin is run and curled in `tests/test_rc4_interop.py`.
- Routes: `GET /health` (no header), `GET /api/operations`,
  `GET /api/entities`, `GET /api/audit`, and
  `POST /api/operations/<OperationName>` with a JSON body of the
  declared inputs. `PORT`/`HOST` env override the listen address;
  `WHOLE_AUDIT_LOG=/path/audit.jsonl` also appends audit records to a
  file (input **keys** only, never values).

### What is real vs stub

Real, running code: routing, 1 MiB body cap, JSON parsing, input
validation against declared types (required vs `optional`, numeric /
integer / non-negative, email / phone / url / date / time / datetime /
time-range shapes, `Enum[...]` and `List<T>`), unknown-input
rejection, actor-permission checks including `extends` inheritance
(`Owner extends Barber` may run Barber operations), consent-gate
placement, and an audit record for every attempt (denied, invalid,
accepted).

Stub, marked `STUB(...)` / `TODO(...)` in the generated source and
repeated in its README — do not expose the skeleton as-is:

- **Authentication** (`STUB(auth)`): the `x-whole-actor` header is
  self-asserted. Anyone who can reach the port can claim any declared
  actor. The permission *shape* is real; identity proof is not.
- **Consent** (`STUB(consent)`): operations named by a `consent` node
  and money operations require header `x-whole-consent: granted`.
  Presence only — no mandate scope, amount limits, expiry or
  revocation.
- **Effects** (`STUB(effect)`): the declared effect is echoed in the
  response with `stub: true`; no state changes. There is no store,
  so entity invariants (unique, overlap, balance, lifecycle
  legality) and entity privacy are carried in the spec but **not**
  enforced, and failure branches return their declared text rather
  than executing. `/api/entities` and `/api/audit` answer any
  declared actor.

The point of ejecting is that a TypeScript team owns the result
outright; the skeleton makes the graph's contracts executable-shaped
without pretending the hard parts are done.

## 2. SQL migration export

`sql_migration(old, new, rename_hints=None, state_remap=None,
defaults=None)` returns `forward.sql` + `rollback.sql`;
`sql_migration_plan(...)` returns the structured form
(`{forward, rollback, warnings, diff}`). The diff is
`evolution.diff_graphs`, so rename hints
(`{"Product": {"legacy_code": "note"}}`) and lifecycle state remaps
pass through with their existing validation. Output is deterministic
— same inputs, byte-identical files, no timestamps — and warnings are
embedded as `-- WARNING:` comments so they travel with the file.

Covered, in emission order: `CREATE TABLE` for added entities (FK
targets before dependents; cyclic references warn), `RENAME COLUMN`,
`ADD COLUMN` (with `DEFAULT` from `defaults={"Entity.field": value}`),
enum/status `CHECK` constraints for added columns,
`ALTER COLUMN ... TYPE ... USING` for type changes,
`SET/DROP NOT NULL` and unique-constraint add/drop for modifier
changes, lifecycle `CHECK` replacement plus `UPDATE` statements for
remapped states, `DROP COLUMN`, and `DROP TABLE` last (dependents
before FK targets). Rollback is the exact inverse in reverse order.
The type map and `CREATE TABLE` shape are `interchange.export_sql`'s,
so a migrated schema and a freshly exported schema agree. One plan
entry may contain two statements (the lifecycle CHECK replacement is
paired so rollback cannot drop the constraint it just restored).

Honest limits:

- **Postgres-flavoured DDL**, same dialect choice as `export_sql`.
  `ALTER COLUMN TYPE ... USING`, `ADD/DROP CONSTRAINT` and
  `DROP CONSTRAINT IF EXISTS` are not SQLite; the test suite applies
  the SQLite-supported subset (create/drop table, rename/add/drop
  column) to a real database in both directions and asserts the
  Postgres-only forms as text. No Postgres server is run here.
- **Rollback restores schema, not data.** A forward `DROP COLUMN` /
  `DROP TABLE` destroys rows; rollback re-creates the empty shape.
  Every such step carries a warning.
- A required column added without a `defaults` value emits
  `NOT NULL` with a warning: it fails on a non-empty table. Supply a
  default or backfill first. `SET NOT NULL` and adding `UNIQUE`
  likewise fail on violating rows, and type-change casts fail on
  unconvertible values — the migration stops there; wrap it in a
  transaction where your engine allows.
- Heuristic renames from the diff (no hint) are emitted as
  `RENAME COLUMN` with a warning naming the score; confirm before
  applying. Added columns append at the end of the table — declared
  field order is not column order.
- If the original lifecycle/unique constraint was created unnamed
  (as `export_sql` emits), the generated named-constraint drop will
  not remove it; the warning says to drop it by its real name too,
  or both constraints apply.
- `List<T>` fields flatten to `TEXT` with a comment, exactly as in
  `export_sql`; a join table is a design decision the exporter does
  not invent. Operation/actor/policy changes produce no DDL.

## 3. Docker / compose generation

`docker_files(graph, source_file="product.whole", port=8765,
python_version="3.12")` returns `Dockerfile`, `compose.yaml`,
`.dockerignore` for running the product on the Whole runtime
(`python -m whole serve <source> --host 0.0.0.0 --port <port>
--db /app/data/whole.db`).

- `Dockerfile`: `python:<version>-slim`, non-root `whole` user,
  `EXPOSE`, `HEALTHCHECK` against `/health` (stdlib `urllib`, no
  curl needed in the slim image), `WHOLE_HOST` / `WHOLE_PORT` /
  `WHOLE_DB` env honoured by the CMD. Assumes the build context
  contains the `whole/` package and the source file (the repo
  layout); `.dockerignore` trims the context to match.
- `compose.yaml`: one `app` service, host port via
  `${WHOLE_HOST_PORT:-<port>}`, database on a named
  `<product>-data` volume, `restart: unless-stopped`, read-only root
  filesystem with `/tmp` tmpfs, `cap_drop: [ALL]`,
  `no-new-privileges`, and the same healthcheck.
- `validate_dockerfile(text)` / `validate_compose_yaml(text)` are
  stdlib structural checkers (instruction presence, non-root user,
  indentation discipline, required keys) returning problem lists.
  They are shape checks, **not** a YAML parser and not a build.

Honest limits: no image is built, pulled or run by this module or
its tests (no daemon, no downloads). The base image tag is not
digest-pinned — the generated file says so; pin it in your repo for
reproducible builds. No auth flags are invented: the CMD binds
`0.0.0.0` inside the container with a comment to add
`--require-auth` or `--require-identity` before exposing the port
beyond a trusted network. Volume backup, TLS termination and log
shipping are yours to add.

## CLI wiring (coordinator)

Not wired here by design. Suggested surface, mirroring existing
commands (`eject`, `export-format`, `diff`):

```text
whole eject-ts   <file.whole> [--out dist/ts-server] [--port 8787]
whole migrate-sql <old.whole> <new.whole> [--out dist/migration]
                  [--rename Entity.old->new ...] [--default Entity.field=value ...]
whole docker     <file.whole> [--out .] [--port 8765] [--python 3.12]
```

Each handler: parse the file(s), call the generator, `write_generated`
into `--out`, print written paths plus any plan warnings (migration).
`--rename` values feed `rename_hints` (evolution's `"Entity.old->new"`
string form is accepted by `diff_graphs`); `--default` values need a
small literal parser (number/bool/string) before becoming the
`defaults` dict. Refuse to overwrite a non-empty `--out` without a
flag, consistent with `eject`.
