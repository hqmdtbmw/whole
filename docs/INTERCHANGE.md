# Interchange: compatibility with everything existing

Whole v1.0.0-rc1, Lane 8. `whole/interop.py` already covers OpenAPI
import and eject-to-conventional-code. `whole/interchange.py` covers
the rest of the existing world, both directions, standard library
only, no network:

| Direction | Formats |
|---|---|
| Import → `.whole` | SQL DDL, GraphQL SDL, Protocol Buffers, JSON Schema, CSV |
| Export ← graph | OpenAPI 3, GraphQL SDL, SQL DDL, TypeScript `.d.ts`, MCP manifest, A2A agent card |
| Wrap existing system | Legacy adapter spec → `integration` + operations, with consent/audit/permission mapping |

Every importer returns the same result dict and never raises for
malformed input:

```python
from whole.interchange import import_sql, export_graphql

result = import_sql(open("schema.sql").read())
result["source"]       # .whole text, checks with 0 checker errors
result["graph"]        # parsed graph dict (None if import failed)
result["diagnostics"]  # [{code, severity, node, line, message,
                       #   impact, repair}, ...]  (IX0xx codes)
result["entities"]     # ["User", "Post"]
result["operations"]   # ["CreateUser", "CreatePost"]
```

Anything lossy-but-recoverable is a `warning` diagnostic, never a
silent guess. Anything unreadable is `source == ""`, `graph is None`,
and at least one `error` diagnostic naming the exact problem.
Imported source follows the `interop.import_openapi` convention:
placeholders are labelled `imported default`, undecidable scope
(real actors/auth, payment provider, design) is an explicit
`unknown` block, and money operations always get `policy Money` plus
a `consent` node. Open unknowns warn (W007) by design; checker
*errors* are zero, and if the renderer ever produced one it would
surface as diagnostic `IX099` instead of shipping broken source.

Provenance is kept in ordinary node fields so exporters can restore
the original shape: `source: "sql:users"`, `primary_key: "id"`,
`references: "author_id -> User.id"`,
`source: "graphql:mutation createPet -> Pet!"`,
`source_enums: "status:PetStatus"`, `source: "proto:Order"`.

## Importers

### SQL DDL — `import_sql(text, product_name="ImportedDatabase")`

| SQL | Whole |
|---|---|
| `CREATE TABLE users` | `entity User` (singularised; original kept in `source: "sql:users"`) |
| `INTEGER/BIGINT/SERIAL` | `Integer` (`id` → `Id`) |
| `NUMERIC/DECIMAL/FLOAT` | `Decimal`, or `Money` for price/amount/balance/total/cost/fee columns |
| `VARCHAR/TEXT` | `Text` (`email` → `Email`, `status` → `Status`) |
| `BOOLEAN`, `DATE`, `TIME`, `TIMESTAMP`, `UUID` | `Boolean`, `Date`, `Time`, `DateTime`, `Id` |
| `ENUM('a','b')`, `CHECK (col IN (...))` | `Enum[a, b]`; on `status`, the lifecycle |
| `PRIMARY KEY` (single) | `unique required` + `primary_key:` field |
| `PRIMARY KEY (a, b)` | `primary_key: "a, b"` + composite-uniqueness invariant |
| `UNIQUE` / `CREATE UNIQUE INDEX` | `unique` modifier + invariant |
| `NOT NULL` / nullable | `required` / `optional` |
| `REFERENCES users(id)`, `FOREIGN KEY` | field typed as the target entity + `references:` line |
| each table | a synthesized `Create<Entity>` operation (write path) |

Limits: only `CREATE TABLE` and `CREATE [UNIQUE] INDEX` are read;
`INSERT`/`CREATE VIEW`/triggers/procedures are dropped with an
`IX002` warning each. `JSON/JSONB/BLOB/XML`/array/geometry columns
flatten to `Text` (`IX007`). Non-unique indexes, `CHECK`s that are
not `IN` lists, defaults, generated columns and `ON DELETE` actions
are not carried (warnings where they are dropped). Column length/
precision (`VARCHAR(255)`, `NUMERIC(10,2)`) is not preserved.

### GraphQL SDL — `import_graphql(text)`

| GraphQL | Whole |
|---|---|
| `type Pet` | `entity Pet` |
| `input CreatePetInput` | entity marked `source: "graphql-input:CreatePetInput"` |
| `enum PetStatus` on `status` | lifecycle; elsewhere `Enum[...]` |
| `String/Int/Float/Boolean/ID` | `Text/Integer/Decimal/Boolean/Id` |
| `DateTime/Date/Time/Email/URL/UUID` scalars | matching Whole types |
| `T!` / `T` / `[T]` | `required` / `optional` / `List<T>` |
| `Query` / `Mutation` fields | operations (`read …` / create/update/move effects by verb) |
| `@unique` directive | `unique` modifier (the directive export_graphql emits) |
| `interface` + `implements` | fields flattened into implementors |

Limits: unions are dropped (`IX012`), subscriptions become plain
operations (`IX013`), field arguments on object types are not
carried (`IX014`), custom scalars become `Text` (`IX011`),
descriptions/directives other than `@unique` are not preserved, and
resolver behaviour is scope a human must declare as effects.

### Protocol Buffers — `import_protobuf(text)` (alias `import_proto`)

| Proto | Whole |
|---|---|
| `message Order` | `entity Order` (nested → `ParentChild`) |
| `enum OrderStatus` on `status` | lifecycle (values snake_cased) |
| `string/int32/int64/double/float/bool` | `Text/Integer/Decimal/Boolean` |
| `repeated T` | `List<T>` |
| proto2 `required` / proto3 `optional` | `required` / `optional` |
| message-typed field | entity-typed field + `references:` line |
| `service` + `rpc` | operation; inputs are the request message's fields |
| `google.protobuf.Timestamp/Duration` | `DateTime` / `Duration` |

Limits: field numbers and wire compatibility are **not** carried —
this imports the domain shape, it does not generate a `.proto` back.
`map<...>` and `bytes` flatten to `Text` (`IX023`/`IX022`), `oneof`
exclusivity becomes an invariant, streaming rpcs become plain
operations (`IX024`), and unresolved `import`s warn (`IX021`).
Request messages used only as rpc inputs are DTOs, not entities.

### JSON Schema — `import_json_schema(doc)` (dict or JSON string)

| JSON Schema | Whole |
|---|---|
| root object + `title` | entity named by the title |
| `properties` / `required` | typed fields / `required` modifier |
| `enum` | `Enum[...]` (lifecycle on `status`) |
| `format: email/date-time/date/time/uri/uuid` | `Email/DateTime/Date/Time/Url/Id` |
| nested object / array of objects | its own entity / `List<Entity>` |
| `$defs`, `definitions`, local `$ref`, `allOf` | resolved / merged |

Limits: `anyOf`/`oneOf` import the first non-null branch (`IX032`),
`additionalProperties` is reported, not carried (`IX034`), and
validation keywords (`pattern`, `minimum`, `minLength`, …) are not
translated into invariants. A non-object root is a structured error
(`IX030`).

### CSV — `import_csv(text, entity_name="ImportedRecord")`

Header + sample rows become one entity. Types are inferred from the
sample: `Boolean`, `Integer`, `Decimal`, `Money` (currency-prefixed),
`Date`, `DateTime`, `Email`, `Url`, else `Text`; mixed
Integer/Decimal widens to `Decimal`, any other mixture falls back to
`Text` with `IX044`. A column with no empty cells is `required`; an
`id`/`*_id` column with all-distinct sample values is `unique`.

Limits: inference is only as good as the sample — the entity comment
records how many rows were read, header-only input imports optional
`Text` columns (`IX041`), and duplicate headers are renamed with a
warning (`IX042`). This is a starting shape for review, not a schema
discovery guarantee.

## Exporters

All exporters accept a graph dict (`whole.parser.parse` output) or
`.whole` source text, and raise `InterchangeError` only for input
that is not a graph at all. `export_format(fmt, graph)` and
`import_format(fmt, text)` dispatch by name (`sql`, `graphql`,
`protobuf`, `json_schema`, `csv` / `openapi`, `graphql`, `sql`,
`typescript`, `mcp`, `a2a`).

### OpenAPI 3 — `export_openapi(graph) -> dict`

Entities become `components.schemas` (typed properties, `required`,
status lifecycle as enum, `x-whole-unique/-lifecycle/-invariants/
-privacy` extensions). Operations become paths with
`operationId` = the Whole operation name; an operation imported from
OpenAPI keeps its original method + path, everything else is
`POST /operations/<snake_name>`. Actor/effect/failure/offline ride in
`x-whole-*` extensions because OpenAPI has no slot for them.
Round-trip: `whole → OpenAPI → whole` (via
`interop.import_openapi`) preserves operation names and inputs.

### GraphQL SDL — `export_graphql(graph) -> str`

Entities become object types (`graphql-input:` entities become
`input` again), `Enum[...]` fields and status lifecycles become
named enum types (original names restored from `source_enums`),
`unique` becomes a declared `@unique` directive, read operations
become `Query` fields and the rest `Mutation` fields. A graph
imported from GraphQL exports only its original root fields, with
original names, kinds and return types; synthesized create
operations are left out. Round-trip: `GraphQL → whole → GraphQL`
preserves types, inputs, enums, operations and uniqueness.

### SQL DDL — `export_sql(graph) -> str`

One `CREATE TABLE` per entity, Postgres-flavoured portable DDL,
identifiers double-quoted. The original table name is restored from
`source: "sql:<table>"`; otherwise the snake_case entity name is
used. `unique`/`required` become `UNIQUE`/`NOT NULL`, a declared
`primary_key` (or unique `id`) becomes `PRIMARY KEY`, entity-typed
fields become `INTEGER REFERENCES <table>(id)`, and enums/lifecycles
become `CHECK … IN` constraints. `List<T>` flattens to `TEXT` with a
comment — a join table is a design decision the exporter does not
invent. Round-trip: `SQL → whole → SQL` preserves tables, columns,
uniqueness, primary keys, foreign keys and status lifecycles.

### TypeScript — `export_typescript(graph) -> str` (.d.ts)

One `export interface` per entity (`Enum[...]` and status lifecycles
become string-literal unions, optional fields get `?`), one
`<Operation>Input` interface and `<Operation>Operation` function
type per operation, and a `WholeActor` union. Types only — a
contract for a TypeScript team, not a runtime. `Id` exports as
`string`; dates/times export as ISO `string`s. Round-trip:
`JSON Schema → whole → TypeScript` preserves fields, optionality
and enum values.

### MCP manifest — `export_mcp_manifest(graph) -> dict`

`{name, version, description, tools: [{name, description,
inputSchema, annotations, x-whole-*}], mcp_tools: <same list>}` —
the MCP tool-listing shape, with actor permission and
read-only/destructive/idempotent hints in `annotations`, and
failure/offline/creates facts in `x-whole-*` keys. This is a
manifest a host can register; serving it is `whole/mcp_server.py`'s
job, and the per-operation shape matches `generator.manifests`.

### A2A agent card — `export_a2a_agent_card(graph, base_url=...)`

The A2A agent-card shape (`protocolVersion`, `name`, `description`,
`url`, `provider`, `version`, `capabilities`, default input/output
modes, `skills`): each operation becomes one skill whose id is the
snake_case operation name and whose tags carry the actor permission
(and `money` where relevant). `base_url` defaults to a placeholder
(`https://example.invalid`) and **must** be replaced with the real
agent endpoint before publishing at `/.well-known/agent-card.json`.
Nothing here contacts a network or registers the agent; the card is
not validated against a live A2A registry.

## Legacy adapter

Wrap an existing system as Whole operations with consent, audit and
permission mapping declared up front. The declaration format is a
spec dict:

```python
spec = {
    "name": "LegacyBilling",
    "system": "BillingCo SOAP service",
    "protocol": "https",                    # http/soap/grpc/sql/queue/file/…
    "endpoint": "https://billing.example.com/api",
    "auth": {"type": "api_key",
             "secret_ref": "env:BILLING_KEY"},   # references only
    "actors": ["Customer", "Owner"],
    "permissions": {"billing_admin": "Owner",
                    "billing_user": "Customer"},  # legacy role → actor
    "consent": {"actor": "Customer",
                "limits": "only the confirmed amount; revocable"},
    "audit": {"sink": "audit_log", "retain_days": 365},
    "entities": [{"name": "Invoice",
                  "fields": [{"name": "amount", "type": "Money"}]}],
    "operations": [{
        "name": "ChargeCard", "actor": "Customer",
        "permission": "billing:charge",
        "input": [{"name": "amount", "type": "Money"}],
        "effect": "create Invoice with status issued",
        "failure": "CardDeclined: offer another card or cash",
        "offline": "do not charge offline; queue and confirm",
        "consent": True, "idempotent": True, "timeout_ms": 5000,
    }],
}
```

- `validate_adapter(spec)` → `ADAPT0xx` diagnostics:
  `ADAPT001` missing name/system · `ADAPT002` no/duplicate/misnamed
  operations · `ADAPT003` actor missing/undeclared · `ADAPT004`
  failure/offline branch missing · `ADAPT005` money without consent ·
  `ADAPT006` raw secret in the spec (error; secrets are `env:`/
  `vault:` references only) or unauthenticated network writes ·
  `ADAPT007` audit missing on a write · `ADAPT008` permission mapping
  missing/incomplete · `ADAPT009` unknown protocol / non-https
  endpoint · `ADAPT010` unknown/duplicate input type · `ADAPT011`
  retrying a non-idempotent write with no idempotency key ·
  `ADAPT012` timeout missing/implausible.
- `adapter_to_whole(spec)` → import-result dict. Renders an
  `integration` node (provider, purpose, protocol, endpoint, auth
  reference, permission mapping, audit sink, failure branch), one
  operation per wrapped capability with provenance in its `source:`
  line, a `consent` node, `policy Money` when money moves, and an
  `unknown LegacyCredentials` for the credential-ownership decision.
  Validation *errors* refuse the render entirely — a half-safe
  adapter is not guessed at.
- `adapter_from_graph(graph)` recovers a spec dict from a graph's
  integration node and legacy operations.
- `LegacyAdapter(spec, transport=None).call(operation, actor,
  inputs, consent_granted=False, idempotency_key=None)` is the
  runtime-shaped stub. Checks run in order — permission (actor
  match), consent (money/consent operations), required inputs and
  types — before the injected `transport(operation, payload, meta)`
  callable is touched. **This module never opens a socket**: with no
  transport, every call returns a structured
  `transport_not_configured` error. Transport exceptions surface as
  `legacy_call_failed` carrying the declared failure branch. Every
  attempt, allowed or refused, is appended to `adapter.audit_log`.
  Wiring a real transport (HTTP client, SOAP stack, queue) is the
  owner's reviewed integration, exactly like a payment provider.

## CLI wiring (coordinator)

Lane 8 deliberately does not edit `whole/cli.py`. The snippet below
is also available verbatim as `whole.interchange.CLI_SNIPPET`; add
`import-format`, `export-format` and `adapter-check` to the command
list and dispatch before the generic file handling:

```python
if args.command == "import-format":
    # whole import-format <sql|graphql|protobuf|json_schema|csv>
    #                     <file> [--out file.whole]
    from .interchange import import_format
    fmt, path = args.file, args.extra[0]
    with open(path, encoding="utf-8") as handle:
        result = import_format(fmt, handle.read())
    for diag in result["diagnostics"]:
        print(json.dumps(diag))
    if not result["source"]:
        return 1
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(result["source"])
        print(f"Imported {path} ({fmt}) -> {args.out}")
    else:
        print(result["source"])
    return 0

if args.command == "export-format":
    # whole export-format <openapi|graphql|sql|typescript|mcp|a2a>
    #                     <file.whole> [--out file]
    from .interchange import export_format, InterchangeError
    fmt, path = args.file, args.extra[0]
    with open(path, encoding="utf-8") as handle:
        graph = parse(handle.read())
    try:
        exported = export_format(fmt, graph)
    except InterchangeError as exc:
        print(json.dumps([{"code": "IX000", "severity": "error",
                           "message": str(exc)}], indent=2))
        return 1
    text = exported if isinstance(exported, str) else \
        json.dumps(exported, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"Exported {path} ({fmt}) -> {args.out}")
    else:
        print(text)
    return 0

if args.command == "adapter-check":
    # whole adapter-check <adapter.json> [--out file.whole]
    from .interchange import adapter_to_whole
    with open(args.file, encoding="utf-8") as handle:
        spec = json.load(handle)
    result = adapter_to_whole(spec)
    for diag in result["diagnostics"]:
        print(json.dumps(diag))
    if not result["source"]:
        return 1
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(result["source"])
    return 0
```

## Honest limits, in one place

- Importers read *shape*, not behaviour: stored procedures, GraphQL
  resolvers, proto service implementations and CSV business rules
  become declared effects a human must review, with `unknown` blocks
  for what the shape cannot decide.
- No importer invents actors, privacy, lifecycles or design; those
  are labelled `imported default` placeholders plus unknowns.
- Round-trips preserve the facts listed per format above, not byte
  identity: comments, formatting, column widths, proto field numbers
  and GraphQL descriptions do not survive.
- The A2A card and MCP manifest are declarations, not registrations;
  the legacy adapter stub makes no network call without an injected
  transport.

## rc2: compatibility behaviour (Lane 2)

The rc1 importers above carry *shape* and honestly warn about the
behaviour they drop. rc2 carries that behaviour, in two new modules
that wrap — never edit — `interchange.py`/`interop.py`:
`whole/interchange_behaviour.py` and `whole/legacy_runtime.py`.
Every behaviour helper returns the rc1 result dict plus a
`behaviour` key; injected invariants/nodes are re-parsed and
re-checked, and if injection ever produced a checker error the
helper returns the unmodified shape import with a `BX099` error
instead of shipping broken source. Lossy or prose-only carriage is
always a `BX0xx`/`RT0xx` warning, never silent.

### SQL behaviour — `import_sql_behaviour(text)`

| SQL | Whole |
|---|---|
| `CHECK (qty >= 0)`, `BETWEEN`, cross-column, `length(x) >= n` | entity invariant; a check proving `>= 0` also adds the enforceable `nonneg` modifier |
| `CHECK ... IN (...)` | enum/lifecycle (rc1 handling, unchanged) |
| unrecognised `CHECK` (arithmetic, functions) | verbatim invariant + `BX001` warning (present, honestly unenforced) |
| `DEFAULT 'draft'` | invariant naming the default + `behaviour["defaults"]` |
| `DEFAULT now()` / expression | invariant + `BX003` warning (no executor; the creating operation must supply it); a status default outside the lifecycle also warns `BX003` |
| `ON DELETE/UPDATE CASCADE/SET NULL/SET DEFAULT/RESTRICT/NO ACTION` | invariant on the child entity + `behaviour["foreign_keys"]`; `SET NULL` on a `NOT NULL` column warns `BX004` |

`behaviour` is `{checks, defaults, foreign_keys}` keyed by raw table
name. Note the rc1 `IX005` "CHECK dropped" warning disappears for
checks now carried; `export_sql` does **not** emit behaviour
invariants back as DDL constraints (documented loss below).

### GraphQL behaviour — `import_graphql_behaviour(text)`

| Directive | Whole |
|---|---|
| `@auth`/`@authenticated`/`@requiresAuth`/`@permission`/`@role`/`@policy`/… | `policy GraphqlAuthPolicy` naming each guarded field and its arguments verbatim + `BX013` (roles are not yet actors; `unknown AuthModel` still stands) |
| `@consent`/`@privacy`/`@gdpr`/`@pii` on a root field | `consent GraphqlConsent` covering that operation |
| same, on an object field | invariant on the entity |
| `@deprecated` | `policy DeprecatedGraphqlFields` + entity invariant + `BX012` (no removal date declared) |
| federation `@key` | identifying invariant; `@requires`/`@provides`/`@external`/`@shareable`/`@override`/`@inaccessible`/`@tag` → `unknown GraphqlFederationBehaviour` + `BX014` |
| any other directive | `unknown GraphqlDirective<Name>` + `BX010` |

`@unique`/`@skip`/`@include`/`@specifiedBy`/`@oneOf` are recorded in
`behaviour["directives"]` (`@unique` is already the `unique`
modifier). Directive definitions and locations are preserved in
`behaviour["directive_definitions"]`. Limit: a directive-looking
token inside a description string on the same line as a field can
be misread as a use; descriptions on their own line are blanked.

### Protobuf wire identity — manifest + `export_proto`

`import_protobuf_behaviour(text)` adds
`behaviour["proto_manifest"]`: a JSON-able dict
`{syntax, package, messages, enums, services, diagnostics}` keyed by
Whole entity name, preserving each field's number, original type,
label, `oneof` membership and options, plus `reserved` ranges/names
for messages and enums. Duplicate numbers (`BX021`), numbers in
protobuf's 19000–19999 implementation band (`BX022`), and reuse of
reserved numbers/names (`BX023`) are diagnostics.

`export_proto(graph, manifest)` renders a `.proto` back with the
original numbers/reserved/oneof grouping restored exactly (the
round-trip rc1 could not do), returning
`{proto, manifest, diagnostics}`. Without a manifest, numbers are
assigned sequentially with a `BX024` warning — that breaks wire
compatibility with deployed peers, and says so. Manifest messages
absent from the graph (rpc request DTOs) are still emitted with a
`BX025` warning rather than silently breaking the service shape.
Store the manifest beside the graph; it is the wire contract.

### OpenAPI security — `import_openapi_behaviour(spec)`

Wraps `interop.import_openapi`. `components.securitySchemes` plus
global/per-operation `security` become `policy ApiSecurity`
describing every scheme (type, apiKey placement, HTTP scheme,
OAuth flows/scopes, OpenID discovery) and which operations require
it. OAuth2/OpenID Connect — user consent in substance — also
becomes `consent ApiAccessConsent` covering the requiring
operations, scopes as its limits. Machine credentials (apiKey,
basic/bearer, mutual TLS) get policy only plus `BX031`: no user
consent is invented for them, and token issuance/validation is not
generated. `security: []` operations are recorded as explicitly
unauthenticated (`BX032`), unused schemes warn (`BX034`), no
schemes at all warns (`BX033`), malformed input is a structured
`BX030` error result. `behaviour` carries `security_schemes`,
`secured_operations`, `unauthenticated_operations`, `scopes`.

### Legacy runtime — `whole/legacy_runtime.py`

`LegacyHttpRuntime(spec, base_url=None, audit_sink=None)` executes
the rc1 adapter spec for real (stdlib `urllib`, no other network):
per-operation `http: {method, path, headers}` (default
`POST /operations/<snake_name>`), `rollback: {operation: Name}` or
inline `{method, path}`. Check order is unknown operation →
permission → **consent → validation → idempotency → HTTP**, so a
consent denial makes no HTTP call at all (proven against a
localhost mock in `tests/test_rc2_compat.py`). Idempotency keys are
sent as `Idempotency-Key` and remembered in memory: same key +
same payload replays the recorded outcome with no second call;
same key + different payload is refused as a conflict. On primary
failure (non-2xx, timeout, connection error) the declared
rollback/compensation is called with a derived
`<key>:rollback` key and audited as its own phase; a failed
rollback is reported, never hidden. Every attempt appends an audit
entry (`audit_log` + optional sink) carrying a payload hash and
input key names — never input values or secret material.
`validate_runtime_spec` adds `RT001` (endpoint missing or plain
http to a non-local host; http is localhost-only), `RT002` (bad
method/path), `RT003` (rollback names nothing declared), `RT004`
(write with no rollback — warning), `RT005` (secret_ref this
runtime cannot resolve). Auth `secret_ref: "env:NAME"` is resolved
from the environment at call time; `vault:` references refuse as
not configured rather than pretending. `make_http_transport`
bridges the runtime into the rc1 `LegacyAdapter` stub for existing
callers (without replay/rollback — prefer the runtime directly).
Honest limits: idempotency/audit state is in-memory only (not
durable across restarts, not shared between processes), and a
rollback fires even if the primary request may never have reached
the legacy system, so compensations must themselves be idempotent.

### Exporter conformance — `conformance_report(graph, manifest=None)`

Round-trips a graph through OpenAPI, GraphQL, SQL, TypeScript and
the proto manifest, re-importing where a re-importer exists, and
reports surviving entities/operations/fields plus the documented
known losses per format (`EXPORT_LOSSES`). In one place, the losses
that remain: OpenAPI keeps actor/effect/failure/offline only in
`x-whole-*` extensions and drops journeys/design/consent; GraphQL
drops invariants/privacy/failure/consent and flattens
Money/Decimal→Float, Email/Phone/Url→String (re-import may
synthesize `Create<Entity>`); SQL flattens `List<T>`→TEXT, drops
operations/actors/consent (re-import synthesizes creates), and
does not emit behaviour invariants back as CHECK/DEFAULT/FK-action
constraints; TypeScript is types only; proto without a preserved
manifest renumbers fields and loses reserved ranges. Entities and
fields survive every format; operation survival is exact for
OpenAPI/GraphQL/TypeScript and synthesized for SQL, as the report
states rather than hides.
