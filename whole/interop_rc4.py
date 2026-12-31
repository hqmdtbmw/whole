"""Interop depth (rc4): eject to TypeScript, SQL migrations, Docker.

Three pure-ish generators. Each takes a parsed Whole graph (or ``.whole``
source text) and returns a ``{filename: content}`` dict; nothing here
writes files, opens sockets, or touches the network. The CLI (wired by
the coordinator, not this module) decides where the dict lands;
:func:`write_generated` is the one guarded writer offered for that.

    eject_typescript_server(graph)  -> server.ts + server.mjs twin +
                                       package.json + tsconfig.json +
                                       README.md
    sql_migration(old, new)         -> forward.sql + rollback.sql
    sql_migration_plan(old, new)    -> statements + warnings (dict)
    docker_files(graph)             -> Dockerfile + compose.yaml +
                                       .dockerignore

Honesty contract (see docs/INTEROP-RC4.md for the full version):

- The ejected server is a *skeleton*. Routing, input validation, the
  actor-permission shape, the consent gate shape and the audit log are
  real code that runs; authentication (the ``x-whole-actor`` header is
  self-asserted), consent mandates (presence of a header, not limits /
  expiry / revocation) and operation effects (echoed, never executed
  against a store) are stubs, marked ``STUB(...)`` / ``TODO(...)`` in
  the generated source. ``server.mjs`` is a plain-JS twin of
  ``server.ts`` with identical logic so it can be syntax-checked and
  run with zero dependencies; the TypeScript file carries the typed
  entity/operation interfaces from ``whole.interchange``.
- SQL migrations are Postgres-flavoured DDL (same dialect choice as
  ``interchange.export_sql``), derived from ``evolution.diff_graphs``.
  Rollback restores *schema*; data dropped by a forward DROP is not
  recoverable and the plan says so in ``warnings``.
- Docker files are generated text, validated structurally only. No
  image is built here and no base image is pulled.
"""
import json
import os
import re

from . import interchange as _ix
from .evolution import diff_graphs
from .parser import ParseError, parse as _parse

__all__ = [
    "InteropRc4Error",
    "eject_typescript_server",
    "sql_migration",
    "sql_migration_plan",
    "docker_files",
    "validate_compose_yaml",
    "validate_dockerfile",
    "write_generated",
]

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class InteropRc4Error(ValueError):
    """Bad input to an rc4 interop generator (not a graph, bad name...)."""


def _coerce_graph(graph_or_source):
    if isinstance(graph_or_source, str):
        try:
            return _parse(graph_or_source)
        except ParseError as exc:
            raise InteropRc4Error(
                f".whole source does not parse: {exc}") from exc
    if isinstance(graph_or_source, dict) and isinstance(
            graph_or_source.get("nodes"), list):
        return graph_or_source
    raise InteropRc4Error(
        "expected a Whole graph dict (whole.parser.parse output) or "
        f".whole source text, got {type(graph_or_source).__name__}")


def _check_ident(name, what):
    if not isinstance(name, str) or not _IDENT_RE.match(name):
        raise InteropRc4Error(
            f"{what} name {name!r} is not a plain identifier; rc4 "
            "generators refuse to guess how to quote it in generated "
            "code/SQL")
    return name


def _kebab(name):
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", str(name))
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return text or "whole-product"


def _snake(name):
    return _kebab(name).replace("-", "_")


def _check_port(port):
    if not isinstance(port, int) or isinstance(port, bool) \
            or not (1 <= port <= 65535):
        raise InteropRc4Error(f"port must be an int in 1..65535, got {port!r}")
    return port


def _facts(graph):
    facts = _ix._graph_facts(graph)
    for actor in facts["actors"]:
        _check_ident(actor["name"], "actor")
        if actor.get("extends"):
            _check_ident(actor["extends"], "actor")
    for entity in facts["entities"]:
        _check_ident(entity["name"], "entity")
        for field in entity["fields"]:
            _check_ident(field["name"], "field")
    for op in facts["operations"]:
        _check_ident(op["name"], "operation")
        for field in op["inputs"]:
            _check_ident(field["name"], "input")
    return facts


def write_generated(files, out_dir):
    """Write a ``{filename: content}`` dict under ``out_dir``.

    Refuses absolute paths and ``..`` escapes. Returns the sorted list
    of written paths. This is the only function in the module that
    touches the filesystem.
    """
    if not isinstance(files, dict) or not files:
        raise InteropRc4Error("files must be a non-empty {filename: content} dict")
    root = os.path.abspath(out_dir)
    written = []
    for name in sorted(files):
        if os.path.isabs(name) or ".." in name.split("/"):
            raise InteropRc4Error(f"refusing to write outside out_dir: {name!r}")
        path = os.path.join(root, name)
        if os.path.commonpath([root, path]) != root:
            raise InteropRc4Error(f"refusing to write outside out_dir: {name!r}")
        os.makedirs(os.path.dirname(path) or root, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(files[name])
        written.append(path)
    return written


# ---------------------------------------------------------------------------
# 1. Eject to a TypeScript server skeleton (+ plain-JS twin)
# ---------------------------------------------------------------------------

# The server logic exists exactly once, as plain JS. server.mjs is this
# body verbatim; server.ts is the same body with type annotations
# applied by _TS_ANNOTATIONS (each replacement must fire exactly once,
# so the twins cannot silently drift apart).
_SERVER_BODY = r'''
import { createServer as createHttpServer } from "node:http";
import { appendFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { pathToFileURL } from "node:url";

const PRODUCT = __PRODUCT_JSON__;
const ACTORS = __ACTORS_JSON__;
const ENTITIES = __ENTITIES_JSON__;
const OPERATIONS = __OPERATIONS_JSON__;
const DEFAULT_PORT = __PORT__;
const MAX_BODY_BYTES = 1024 * 1024;

const auditLog = [];

function audit(entry) {
  const record = { id: randomUUID(), at: new Date().toISOString(), ...entry };
  auditLog.push(record);
  const sink = process.env.WHOLE_AUDIT_LOG;
  if (sink) {
    try {
      appendFileSync(sink, JSON.stringify(record) + "\n");
    } catch {
      // TODO(audit): surface sink failures to the operator; a failed
      // audit write must not crash request handling, but silently
      // losing audit records is not acceptable in production either.
    }
  }
  return record;
}

// STUB(auth): the x-whole-actor header is SELF-ASSERTED. Anyone who can
// reach this server can claim to be any declared actor. The permission
// SHAPE below (declared actor, extends-inheritance) is real; the
// identity proof is not. Replace with real authentication (session,
// token verification, WebAuthn, ...) before exposing this server.
function actorCan(actor, required) {
  let current = actor || null;
  const seen = new Set();
  while (current && !seen.has(current)) {
    if (current === required) return true;
    seen.add(current);
    current = ACTORS[current] ?? null;
  }
  return false;
}

const NUMERIC_TYPES = new Set(["Money", "Quantity", "Integer", "Decimal", "Duration"]);
const INTEGER_TYPES = new Set(["Integer", "Quantity", "Duration"]);
const NONNEG_TYPES = new Set(["Quantity", "Duration"]);

// Input validation mirrors whole.typed.validate_value for the scalar
// types. It validates shape only: uniqueness, overlap, balance and
// other entity invariants need a store and are NOT checked here.
function validateValue(type, value) {
  if (type.startsWith("List<") && type.endsWith(">")) {
    if (!Array.isArray(value)) return "expected a list";
    for (const item of value) {
      const err = validateValue(type.slice(5, -1), item);
      if (err) return err;
    }
    return null;
  }
  if (type.startsWith("Enum[") && type.endsWith("]")) {
    const allowed = type.slice(5, -1).split(",").map((v) => v.trim());
    return typeof value === "string" && allowed.includes(value)
      ? null : `expected one of ${allowed.join(", ")}`;
  }
  if (NUMERIC_TYPES.has(type)) {
    if (typeof value !== "number" || !Number.isFinite(value)) {
      return `expected a ${type} number`;
    }
    if (INTEGER_TYPES.has(type) && !Number.isInteger(value) && type === "Integer") {
      return "expected a whole number";
    }
    if (NONNEG_TYPES.has(type) && value < 0) return `${type} cannot be negative`;
    return null;
  }
  if (type === "Boolean") {
    return typeof value === "boolean" ? null : "expected true or false";
  }
  if (typeof value === "number" && (type === "Id" || /^[A-Z]/.test(type))) {
    return null; // entity/actor reference by numeric id
  }
  if (typeof value !== "string" || value.trim() === "") {
    return `expected a non-empty ${type} string`;
  }
  const text = value.trim();
  if (type === "Email" && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(text)) {
    return "expected an email address";
  }
  if (type === "Phone" && !/^\+?[\d][\d\s\-()]{5,}$/.test(text)) {
    return "expected a phone number";
  }
  if (type === "Url" && !/^[a-zA-Z][\w+.-]*:\/\/\S+$/.test(text)) {
    return "expected a URL like https://example.com";
  }
  if (type === "Date" && !/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    return "expected a date YYYY-MM-DD";
  }
  if (type === "Time" && !/^\d{1,2}:\d{2}(:\d{2})?$/.test(text)) {
    return "expected a time HH:MM";
  }
  if (type === "DateTime" && Number.isNaN(Date.parse(text))) {
    return "expected an ISO datetime";
  }
  if (type === "TimeRange" && !/^\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}$/.test(text)) {
    return "expected a time range like 10:00-11:00";
  }
  return null;
}

function validateInput(spec, input) {
  const errors = [];
  if (input === null || typeof input !== "object" || Array.isArray(input)) {
    return ["request body must be a JSON object of operation inputs"];
  }
  const known = new Set(spec.inputs.map((f) => f.name));
  for (const key of Object.keys(input)) {
    if (!known.has(key)) errors.push(`unknown input: ${key}`);
  }
  for (const field of spec.inputs) {
    const value = input[field.name];
    const optional = field.modifiers.includes("optional");
    if (value === undefined || value === null || value === "") {
      if (!optional) errors.push(`${field.name} is required`);
      continue;
    }
    const err = validateValue(field.type, value);
    if (err) errors.push(`${field.name}: ${err}`);
    if ((field.modifiers.includes("nonneg") ||
         field.modifiers.includes("non_negative")) &&
        typeof value === "number" && value < 0) {
      errors.push(`${field.name} cannot be negative`);
    }
    // TODO(unique): "unique" modifiers need a store lookup; not checked.
  }
  return errors;
}

// STUB(consent): presence of the x-whole-consent: granted header only.
// A real mandate checks who granted it, per-operation scope, amount
// limits, expiry and revocation (see whole/payments.py in the Whole
// repo for the shape). Money operations and operations named by a
// consent node require the header in this skeleton.
function consentGranted(req) {
  return req.headers["x-whole-consent"] === "granted";
}

// STUB(effect): the declared effect is echoed, never executed. There is
// no store, no invariant enforcement and no failure-branch handling
// beyond returning the declared failure text. Implement the effect
// against your database here, atomically, honouring spec.failure.
async function executeOperation(spec, actor, input) {
  return {
    stub: true,
    operation: spec.name,
    actor,
    input,
    effect: spec.effect,
    failure: spec.failure,
    note: "STUB: effect not executed; no state was changed.",
  };
}

function sendJson(res, status, body) {
  const text = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(text),
    "x-content-type-options": "nosniff",
    "cache-control": "no-store",
  });
  res.end(text);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on("data", (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        reject(Object.assign(new Error("request body too large"), { status: 413 }));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf-8")));
    req.on("error", reject);
  });
}

async function handle(req, res) {
  const url = new URL(req.url || "/", "http://localhost");
  const path = url.pathname.replace(/\/+$/, "") || "/";
  if (req.method === "GET" && path === "/health") {
    return sendJson(res, 200, { ok: true, product: PRODUCT, stub: true });
  }
  // STUB(auth): see actorCan. Declared-actor check only.
  const actor = req.headers["x-whole-actor"];
  if (typeof actor !== "string" || !(actor in ACTORS)) {
    audit({ outcome: "denied", reason: "unknown_or_missing_actor", path });
    return sendJson(res, 401, {
      ok: false, error: "missing or undeclared x-whole-actor header",
      actors: Object.keys(ACTORS),
    });
  }
  if (req.method === "GET" && path === "/api/operations") {
    return sendJson(res, 200, { ok: true, operations: OPERATIONS });
  }
  if (req.method === "GET" && path === "/api/entities") {
    return sendJson(res, 200, { ok: true, entities: ENTITIES });
  }
  if (req.method === "GET" && path === "/api/audit") {
    return sendJson(res, 200, { ok: true, audit: auditLog });
  }
  const match = path.match(/^\/api\/operations\/([A-Za-z_][A-Za-z0-9_]*)$/);
  if (match) {
    if (req.method !== "POST") {
      return sendJson(res, 405, { ok: false, error: "use POST" });
    }
    const spec = OPERATIONS.find(
      (op) => op.name === match[1] ||
              op.name.toLowerCase() === match[1].toLowerCase());
    if (!spec) {
      audit({ outcome: "not_found", actor, operation: match[1] });
      return sendJson(res, 404, { ok: false, error: `unknown operation ${match[1]}` });
    }
    if (!actorCan(actor, spec.actor)) {
      audit({ outcome: "denied", actor, operation: spec.name, reason: "actor" });
      return sendJson(res, 403, {
        ok: false,
        error: `actor ${actor} may not run ${spec.name} (requires ${spec.actor})`,
      });
    }
    if (spec.consentRequired && !consentGranted(req)) {
      audit({ outcome: "denied", actor, operation: spec.name, reason: "consent" });
      return sendJson(res, 403, {
        ok: false, error: "consent_required",
        reasons: spec.consentReasons,
        hint: "STUB: send header x-whole-consent: granted",
      });
    }
    let input;
    try {
      const raw = await readBody(req);
      input = raw.trim() === "" ? {} : JSON.parse(raw);
    } catch (err) {
      const status = err && typeof err === "object" && "status" in err
        ? Number(err.status) || 400 : 400;
      audit({ outcome: "invalid", actor, operation: spec.name, reason: "body" });
      return sendJson(res, status, {
        ok: false,
        error: status === 413 ? "request body too large" : "body is not valid JSON",
      });
    }
    const errors = validateInput(spec, input);
    if (errors.length > 0) {
      audit({ outcome: "invalid", actor, operation: spec.name,
              inputKeys: Object.keys(input || {}) });
      return sendJson(res, 400, { ok: false, errors });
    }
    const result = await executeOperation(spec, actor, input);
    // Audit records input KEYS, never values: values may be personal.
    const record = audit({ outcome: "accepted_stub", actor,
                           operation: spec.name,
                           inputKeys: Object.keys(input) });
    return sendJson(res, 200, { ok: true, auditId: record.id, result });
  }
  return sendJson(res, 404, { ok: false, error: `no route for ${req.method} ${path}` });
}

export function createServer() {
  return createHttpServer((req, res) => {
    handle(req, res).catch((err) => {
      audit({ outcome: "error",
              reason: err instanceof Error ? err.message : String(err) });
      if (!res.headersSent) {
        sendJson(res, 500, { ok: false, error: "internal error" });
      } else {
        res.end();
      }
    });
  });
}

const isMain = process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href;
if (isMain) {
  const port = Number(process.env.PORT || DEFAULT_PORT);
  const host = process.env.HOST || "127.0.0.1";
  createServer().listen(port, host, () => {
    console.log(`${PRODUCT} skeleton server on http://${host}:${port} (STUB effects)`);
  });
}
'''

# (plain-JS text, TypeScript text) -- each must occur exactly once.
_TS_ANNOTATIONS = [
    ("const PRODUCT =", "const PRODUCT: string ="),
    ("const ACTORS =", "const ACTORS: Record<string, string | null> ="),
    ("const ENTITIES =", "const ENTITIES: WholeEntitySpec[] ="),
    ("const OPERATIONS =", "const OPERATIONS: WholeOperationSpec[] ="),
    ("const DEFAULT_PORT =", "const DEFAULT_PORT: number ="),
    ("const auditLog = [];", "const auditLog: WholeAuditEntry[] = [];"),
    ("function audit(entry) {",
     "function audit(entry: Record<string, unknown>): WholeAuditEntry {"),
    ("function actorCan(actor, required) {",
     "function actorCan(actor: string, required: string): boolean {"),
    ("const seen = new Set();", "const seen = new Set<string>();"),
    ("function validateValue(type, value) {",
     "function validateValue(type: string, value: unknown): string | null {"),
    ("function validateInput(spec, input) {",
     "function validateInput(spec: WholeOperationSpec, "
     "input: Record<string, unknown>): string[] {"),
    ("const errors = [];", "const errors: string[] = [];"),
    ("function consentGranted(req) {",
     "function consentGranted(req: IncomingMessage): boolean {"),
    ("async function executeOperation(spec, actor, input) {",
     "async function executeOperation(spec: WholeOperationSpec, "
     "actor: string, input: Record<string, unknown>): "
     "Promise<Record<string, unknown>> {"),
    ("function sendJson(res, status, body) {",
     "function sendJson(res: ServerResponse, status: number, "
     "body: unknown): void {"),
    ("function readBody(req) {",
     "function readBody(req: IncomingMessage): Promise<string> {"),
    ("async function handle(req, res) {",
     "async function handle(req: IncomingMessage, "
     "res: ServerResponse): Promise<void> {"),
    ("export function createServer() {",
     "export function createServer(): Server {"),
]

_TS_SPEC_TYPES = """
// --- rc4 skeleton spec types (the runtime shape of the graph) ---
export interface WholeFieldSpec {
  name: string;
  type: string;
  modifiers: string[];
}
export interface WholeEntitySpec {
  name: string;
  fields: WholeFieldSpec[];
  lifecycle: string[];
  invariants: string[];
  privacy: string;
}
export interface WholeOperationSpec {
  name: string;
  actor: string;
  inputs: WholeFieldSpec[];
  effect: string;
  failure: string;
  offline: string;
  money: boolean;
  consentRequired: boolean;
  consentReasons: string[];
  creates: string | null;
  target: string | null;
}
export interface WholeAuditEntry {
  id: string;
  at: string;
  [key: string]: unknown;
}
"""


def _server_spec(facts):
    consent_ops = {}
    for consent in facts["consents"]:
        for op_name in consent["operations"]:
            consent_ops.setdefault(op_name, []).append(
                f"consent {consent['name']} (actor {consent['actor'] or '?'}): "
                f"{consent['limits'] or 'limits not declared'}")
    operations = []
    for op in facts["operations"]:
        reasons = list(consent_ops.get(op["name"], []))
        if op["money"]:
            reasons.append("money operation: policy Money / consent "
                           "mandate required before real charges")
        operations.append({
            "name": op["name"], "actor": op["actor"],
            "inputs": op["inputs"], "effect": op["effect"],
            "failure": op["failure"], "offline": op["offline"],
            "money": op["money"],
            "consentRequired": bool(reasons),
            "consentReasons": reasons,
            "creates": op["creates"], "target": op["target"],
        })
    entities = [{
        "name": e["name"], "fields": e["fields"],
        "lifecycle": e["lifecycle"], "invariants": e["invariants"],
        "privacy": e["privacy"],
    } for e in facts["entities"]]
    actors = {a["name"]: a.get("extends") for a in facts["actors"]}
    return actors, entities, operations


def eject_typescript_server(graph_or_source, *, port=8787):
    """Eject a graph to a zero-dependency Node server skeleton.

    Returns ``{"server.ts", "server.mjs", "package.json",
    "tsconfig.json", "README.md"}`` -> content. ``server.ts`` carries
    typed interfaces per entity/operation (from
    ``interchange.export_typescript``) plus the runnable skeleton;
    ``server.mjs`` is the identical logic without type annotations so
    it runs and syntax-checks on stock Node >= 18 with no install.
    Effects/auth/consent are marked stubs -- see module docstring.
    """
    _check_port(port)
    graph = _coerce_graph(graph_or_source)
    facts = _facts(graph)
    product = facts["product"]["name"] or "Product"
    actors, entities, operations = _server_spec(facts)

    body = (_SERVER_BODY
            .replace("__PRODUCT_JSON__", json.dumps(product))
            .replace("__ACTORS_JSON__",
                     json.dumps(actors, indent=2, sort_keys=True))
            .replace("__ENTITIES_JSON__", json.dumps(entities, indent=2))
            .replace("__OPERATIONS_JSON__",
                     json.dumps(operations, indent=2))
            .replace("__PORT__", str(port)))
    header = (
        f"// {product} -- server skeleton ejected from a Whole graph "
        "(rc4 interop).\n"
        "// Zero runtime dependencies (node:http only). Routing, input\n"
        "// validation, actor-permission shape, consent-gate shape and\n"
        "// the audit log are real; authentication, consent mandates\n"
        "// and operation effects are STUBs marked in the source.\n"
        "// Do not expose this server as-is. See README.md.\n")
    server_mjs = header + body

    ts_body = body
    for plain, typed in _TS_ANNOTATIONS:
        if ts_body.count(plain) != 1:
            raise InteropRc4Error(
                f"internal: TS annotation anchor {plain!r} occurs "
                f"{ts_body.count(plain)} times; twins would drift")
        ts_body = ts_body.replace(plain, typed)
    ts_body = ts_body.replace(
        'import { createServer as createHttpServer } from "node:http";',
        'import { createServer as createHttpServer } from "node:http";\n'
        'import type { IncomingMessage, Server, ServerResponse } '
        'from "node:http";', 1)
    interfaces = _ix.export_typescript(graph)
    server_ts = (header
                 + "// Typed contract (entities + operation inputs):\n"
                 + interfaces.rstrip() + "\n"
                 + _TS_SPEC_TYPES
                 + ts_body)

    package = {
        "name": f"{_kebab(product)}-server",
        "version": "0.1.0",
        "private": True,
        "description": f"{product} server skeleton ejected from Whole "
                       "(stub effects; see README.md)",
        "type": "module",
        "engines": {"node": ">=18"},
        "scripts": {
            "start": "node server.mjs",
            "start:ts": "node server.ts",
            "check": "node --check server.mjs",
            "typecheck": "tsc --noEmit",
        },
        "dependencies": {},
        "devDependencies": {
            "@types/node": "^22.0.0",
            "typescript": "^5.0.0",
        },
    }
    tsconfig = {
        "compilerOptions": {
            "target": "ES2022",
            "module": "NodeNext",
            "moduleResolution": "NodeNext",
            "strict": True,
            "noEmit": True,
            "types": ["node"],
            "skipLibCheck": True,
            "forceConsistentCasingInFileNames": True,
        },
        "include": ["server.ts"],
    }
    readme = _eject_readme(product, facts, operations, port)
    return {
        "server.ts": server_ts,
        "server.mjs": server_mjs,
        "package.json": json.dumps(package, indent=2) + "\n",
        "tsconfig.json": json.dumps(tsconfig, indent=2) + "\n",
        "README.md": readme,
    }


def _eject_readme(product, facts, operations, port):
    op_lines = "\n".join(
        f"- `POST /api/operations/{op['name']}` -- actor "
        f"`{op['actor'] or '?'}`"
        + ("; consent header required (stub)" if op["consentRequired"]
           else "")
        + (f"; inputs: {', '.join(f['name'] for f in op['inputs'])}"
           if op["inputs"] else "; no inputs")
        for op in operations) or "- (no operations declared)"
    return f"""# {product} -- ejected server skeleton

Generated from a Whole graph by `whole.interop_rc4.eject_typescript_server`.
Zero runtime dependencies: `node:http` only, no install needed to run.

## Run

```sh
node server.mjs            # plain-JS twin, stock Node >= 18
node server.ts             # same logic with types (Node >= 22.6 type
                           # stripping, or compile with your own tsc)
PORT={port} HOST=127.0.0.1 node server.mjs
```

`npm run typecheck` needs the devDependencies in package.json
(typescript + @types/node); nothing at runtime does.

## Routes

- `GET /health` -- liveness, no actor header needed
- `GET /api/operations`, `GET /api/entities`, `GET /api/audit`
- Operation routes (JSON body = declared inputs):

{op_lines}

Every non-health route needs header `x-whole-actor: <DeclaredActor>`.
Consent-gated operations additionally need `x-whole-consent: granted`.
Set `WHOLE_AUDIT_LOG=/path/audit.jsonl` to also append audit records
(input keys only, never values) to a file.

## What is real vs stub -- read before shipping

Real: routing, JSON body cap, input validation against the declared
types (required/optional, numeric, email/phone/url/date/time,
Enum/List shapes), actor-permission checks including `extends`
inheritance, consent-gate placement, audit log of every attempt.

Stub, marked `STUB(...)` / `TODO(...)` in the source:

- **Authentication**: `x-whole-actor` is self-asserted. Anyone who can
  reach the port can claim any actor. Add real auth first.
- **Consent**: header presence only -- no mandate scope, amount
  limits, expiry or revocation.
- **Effects**: echoed, never executed. No store, no invariant
  enforcement (unique/overlap/balance), no failure-branch handling.
- **Privacy**: entity privacy text is carried in the spec, not
  enforced; `/api/entities` and `/api/audit` answer any declared actor.

This skeleton is a starting point a TypeScript team owns outright --
that is the point of ejecting -- not a production server.
"""


# ---------------------------------------------------------------------------
# 2. SQL migration export (graph diff -> forward + rollback DDL)
# ---------------------------------------------------------------------------

def _q(ident):
    """Double-quote a SQL identifier (Postgres style)."""
    return '"' + str(ident).replace('"', '""') + '"'


def _sql_literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def _table_of(entity):
    if entity.get("source", "").startswith("sql:"):
        return entity["source"][4:]
    return _snake(entity["name"])


def _sql_type(field, entity_names, table_of):
    """(sql_type, trailing_clause, check_values|None) for one field.

    Mirrors interchange.export_sql's type map so a migrated schema and
    a freshly exported schema agree.
    """
    type_name = field["type"] or "Text"
    values = _ix._enum_values(type_name)
    if values is not None:
        return "TEXT", "", values
    canon = _ix._typed.canonical_type(type_name, entity_names) or type_name
    if canon in entity_names:
        return "INTEGER", f" REFERENCES {_q(table_of[canon])}(id)", None
    if isinstance(canon, str) and canon.startswith("List<"):
        return "TEXT", f" /* List<{canon[5:-1]}> flattened to TEXT; " \
                       "use a join table in a real schema */", None
    return _ix._SQL_EXPORT_TYPES.get(canon, "TEXT"), "", None


def _column_def(entity, field, entity_names, table_of, default=None):
    sql_type, trailing, _ = _sql_type(field, entity_names, table_of)
    parts = [_q(field["name"]), sql_type]
    if "unique" in field["modifiers"]:
        parts.append("UNIQUE")
    if "optional" not in field["modifiers"]:
        parts.append("NOT NULL")
    if default is not None:
        parts.append(f"DEFAULT {_sql_literal(default)}")
    return " ".join(parts) + trailing


def _create_table(entity, entity_names, table_of):
    """CREATE TABLE for one entity, via interchange.export_sql on a
    one-entity subgraph so the DDL matches a fresh export exactly."""
    if not entity["fields"]:
        raise InteropRc4Error(
            f"entity {entity['name']} declares no fields; cannot emit "
            "a CREATE TABLE for it")
    node = {"id": f"entity:{entity['name']}", "kind": "entity",
            "name": entity["name"], "extends": None, "line": 1,
            "fields": {
                "fields": [f["name"] for f in entity["fields"]],
                "lifecycle": entity["lifecycle"],
                "source": entity.get("source", ""),
                "primary_key": entity.get("primary_key", ""),
            },
            "field_types": {f["name"]: f["type"]
                            for f in entity["fields"] if f["type"]},
            "field_modifiers": {f["name"]: f["modifiers"]
                                for f in entity["fields"]
                                if f["modifiers"]}}
    # Referenced entities must exist in the subgraph for FK typing.
    stubs = []
    for name in entity_names:
        if name == entity["name"]:
            continue
        stubs.append({"id": f"entity:{name}", "kind": "entity",
                      "name": name, "extends": None, "line": 1,
                      "fields": {"fields": ["id"],
                                 "source": (f"sql:{table_of[name]}"
                                            if table_of[name] != _snake(name)
                                            else "")},
                      "field_types": {"id": "Id"},
                      "field_modifiers": {"id": ["unique"]}})
    ddl = _ix.export_sql({"version": "0.1", "nodes": [node] + stubs})
    table = _q(_table_of(entity))
    for block in ddl.split("\n\n"):
        if block.startswith(f"CREATE TABLE {table} "):
            return block.strip()
    raise InteropRc4Error(f"internal: no CREATE TABLE for {entity['name']}")


def _dependency_order(names, entities, entity_names):
    """Entity names ordered so FK targets come before dependents.

    Alphabetical tie-break for determinism. Cycles (mutual references)
    fall back to alphabetical for the remaining names; the caller
    warns, because Postgres would need deferred FK creation there.
    Returns (ordered, cyclic_names).
    """
    names = sorted(names)
    deps = {}
    for name in names:
        refs = set()
        for field in entities[name]["fields"]:
            canon = _ix._typed.canonical_type(field["type"], entity_names)
            if canon in names and canon != name:
                refs.add(canon)
        deps[name] = refs
    ordered, done = [], set()
    remaining = list(names)
    while remaining:
        ready = [n for n in remaining if deps[n] <= done]
        if not ready:
            return ordered + remaining, remaining
        nxt = ready[0]
        ordered.append(nxt); done.add(nxt); remaining.remove(nxt)
    return ordered, []


def sql_migration_plan(old, new, *, rename_hints=None, state_remap=None,
                       defaults=None):
    """Plan a schema migration between two graphs.

    ``old``/``new`` are graph dicts or ``.whole`` source. The diff is
    ``evolution.diff_graphs`` (rename hints / state remaps pass
    through). ``defaults`` maps ``"Entity.field"`` to a Python value
    used as the SQL DEFAULT for an added required column.

    Returns ``{forward, rollback, warnings, diff}``: statement lists
    (rollback is the exact inverse of forward, in reverse order),
    human warnings (data loss, NOT NULL backfill, unnamed-CHECK
    caveats), and the raw diff. Deterministic: same inputs, same
    statements, no timestamps. Postgres-flavoured DDL; SQLite does
    not support several of these ALTER forms.
    """
    old_graph, new_graph = _coerce_graph(old), _coerce_graph(new)
    old_facts, new_facts = _facts(old_graph), _facts(new_graph)
    diff = diff_graphs(old_graph, new_graph, rename_hints=rename_hints,
                       state_remap=state_remap)
    defaults = defaults or {}
    old_entities = {e["name"]: e for e in old_facts["entities"]}
    new_entities = {e["name"]: e for e in new_facts["entities"]}
    old_names = list(old_entities)
    new_names = list(new_entities)
    old_tables = {n: _table_of(e) for n, e in old_entities.items()}
    new_tables = {n: _table_of(e) for n, e in new_entities.items()}

    # ops: (forward_stmt, rollback_stmt); warnings ride alongside.
    ops, warnings = [], []

    def add(forward, rollback, warning=None):
        ops.append((forward, rollback))
        if warning:
            warnings.append(warning)

    # 1. New tables first, FK targets before dependents.
    added_tables, cyclic = _dependency_order(
        set(new_entities) - set(old_entities), new_entities, new_names)
    if cyclic:
        warnings.append(
            f"new entities {cyclic} reference each other cyclically: "
            "CREATE TABLE order cannot satisfy every FK inline; "
            "create tables first, then add FK constraints")
    for name in added_tables:
        entity = new_entities[name]
        add(_create_table(entity, new_names, new_tables),
            f"DROP TABLE {_q(new_tables[name])};")

    # 2. Kept entities: renames, adds, type/modifier/lifecycle changes,
    #    then column drops.
    for name in sorted(set(old_entities) & set(new_entities)):
        old_e, new_e = old_entities[name], new_entities[name]
        table = new_tables[name]
        ediff = diff["entities"][name]["fields"]
        old_fields = {f["name"]: f for f in old_e["fields"]}
        new_fields = {f["name"]: f for f in new_e["fields"]}

        for rename in ediff["renamed"]:
            add(f"ALTER TABLE {_q(table)} RENAME COLUMN "
                f"{_q(rename['from'])} TO {_q(rename['to'])};",
                f"ALTER TABLE {_q(table)} RENAME COLUMN "
                f"{_q(rename['to'])} TO {_q(rename['from'])};",
                None if rename["basis"] == "hint" else
                f"{name}.{rename['from']} -> {rename['to']} is a "
                f"heuristic rename (score {rename['score']}); confirm "
                "it is a rename, not a drop+add, before applying")

        for fname in ediff["added"]:
            field = new_fields[fname]
            default = defaults.get(f"{name}.{fname}")
            warning = None
            if "optional" not in field["modifiers"] and default is None:
                warning = (f"{name}.{fname} is required with no default: "
                           "ADD COLUMN ... NOT NULL fails on a non-empty "
                           "table; pass defaults={"
                           f'"{name}.{fname}": <value>}} or backfill first')
            add(f"ALTER TABLE {_q(table)} ADD COLUMN "
                f"{_column_def(new_e, field, new_names, new_tables, default)};",
                f"ALTER TABLE {_q(table)} DROP COLUMN {_q(fname)};",
                warning)
            _, _, check_values = _sql_type(field, new_names, new_tables)
            values = check_values
            if field["type"] == "Status" and new_e["lifecycle"]:
                values = new_e["lifecycle"]
            if values:
                cname = f"ck_{table}_{fname}"
                add(f"ALTER TABLE {_q(table)} ADD CONSTRAINT {_q(cname)} "
                    f"CHECK ({_q(fname)} IN ("
                    + ", ".join(_sql_literal(v) for v in values) + "));",
                    f"ALTER TABLE {_q(table)} DROP CONSTRAINT {_q(cname)};")

        for fname in sorted(ediff["type_changes"]):
            change = ediff["type_changes"][fname]
            new_type, _, _ = _sql_type(new_fields[fname], new_names,
                                       new_tables)
            old_field = old_fields.get(fname) or new_fields[fname]
            old_type, _, _ = _sql_type(
                {**old_field, "type": change["from"] or "Text"},
                old_names, old_tables)
            if new_type == old_type:
                warnings.append(
                    f"{name}.{fname} type {change['from']} -> "
                    f"{change['to']} maps to the same SQL type "
                    f"({new_type}); no DDL emitted")
                continue
            add(f"ALTER TABLE {_q(table)} ALTER COLUMN {_q(fname)} "
                f"TYPE {new_type} USING {_q(fname)}::{new_type};",
                f"ALTER TABLE {_q(table)} ALTER COLUMN {_q(fname)} "
                f"TYPE {old_type} USING {_q(fname)}::{old_type};",
                f"{name}.{fname} type change {change['from']} -> "
                f"{change['to']} casts existing values; the cast "
                "fails (and the migration stops) on unconvertible rows")

        for fname in sorted(ediff["modifier_changes"]):
            change = ediff["modifier_changes"][fname]
            before, after = set(change["from"]), set(change["to"])
            if "optional" in before and "optional" not in after:
                add(f"ALTER TABLE {_q(table)} ALTER COLUMN {_q(fname)} "
                    "SET NOT NULL;",
                    f"ALTER TABLE {_q(table)} ALTER COLUMN {_q(fname)} "
                    "DROP NOT NULL;",
                    f"{name}.{fname} becomes required: SET NOT NULL "
                    "fails while NULL rows exist; backfill first")
            elif "optional" not in before and "optional" in after:
                add(f"ALTER TABLE {_q(table)} ALTER COLUMN {_q(fname)} "
                    "DROP NOT NULL;",
                    f"ALTER TABLE {_q(table)} ALTER COLUMN {_q(fname)} "
                    "SET NOT NULL;")
            if "unique" not in before and "unique" in after:
                cname = f"uq_{table}_{fname}"
                add(f"ALTER TABLE {_q(table)} ADD CONSTRAINT {_q(cname)} "
                    f"UNIQUE ({_q(fname)});",
                    f"ALTER TABLE {_q(table)} DROP CONSTRAINT {_q(cname)};",
                    f"{name}.{fname} becomes unique: fails while "
                    "duplicate values exist")
            elif "unique" in before and "unique" not in after:
                cname = f"uq_{table}_{fname}"
                add(f"ALTER TABLE {_q(table)} DROP CONSTRAINT "
                    f"IF EXISTS {_q(cname)};",
                    f"ALTER TABLE {_q(table)} ADD CONSTRAINT {_q(cname)} "
                    f"UNIQUE ({_q(fname)});",
                    f"{name}.{fname} drops uniqueness: if the original "
                    "UNIQUE came from CREATE TABLE it is unnamed and "
                    "must be dropped by its real constraint name")

        life = diff["entities"][name]["lifecycle"]
        status_fields = [f["name"] for f in new_e["fields"]
                         if f["type"] == "Status"]
        if life["from"] != life["to"] and status_fields:
            col = status_fields[0]
            for remap in life["remapped"]:
                add(f"UPDATE {_q(table)} SET {_q(col)} = "
                    f"{_sql_literal(remap['to'])} WHERE {_q(col)} = "
                    f"{_sql_literal(remap['from'])};",
                    f"UPDATE {_q(table)} SET {_q(col)} = "
                    f"{_sql_literal(remap['from'])} WHERE {_q(col)} = "
                    f"{_sql_literal(remap['to'])};")
            if life["removed"]:
                warnings.append(
                    f"{name} lifecycle states {life['removed']} removed "
                    "with no remap: rows in those states violate the "
                    "new CHECK; remap or migrate them first")
            cname = f"ck_{table}_{col}"
            # One paired op (two statements each way) so rollback
            # order cannot drop the constraint it just restored.
            add(f"ALTER TABLE {_q(table)} DROP CONSTRAINT IF EXISTS "
                f"{_q(cname)};\n"
                f"ALTER TABLE {_q(table)} ADD CONSTRAINT {_q(cname)} "
                f"CHECK ({_q(col)} IN ("
                + ", ".join(_sql_literal(s) for s in life["to"]) + "));",
                f"ALTER TABLE {_q(table)} DROP CONSTRAINT IF EXISTS "
                f"{_q(cname)};\n"
                f"ALTER TABLE {_q(table)} ADD CONSTRAINT {_q(cname)} "
                f"CHECK ({_q(col)} IN ("
                + ", ".join(_sql_literal(s) for s in life["from"]) + "));",
                f"{name}.{col} CHECK replaced as {cname}: if the "
                "original lifecycle CHECK was created unnamed by "
                "export_sql, drop it by its real name too or both "
                "constraints apply")

        for fname in ediff["removed"]:
            field = old_fields[fname]
            add(f"ALTER TABLE {_q(table)} DROP COLUMN {_q(fname)};",
                f"ALTER TABLE {_q(table)} ADD COLUMN "
                f"{_column_def(old_e, field, old_names, old_tables)};",
                f"{name}.{fname} dropped: rollback re-adds the column "
                "but its data is gone")

    # 3. Removed tables last, dependents dropped before FK targets
    #    (so rollback recreates targets first).
    removed_order, _ = _dependency_order(
        set(old_entities) - set(new_entities), old_entities, old_names)
    for name in reversed(removed_order):
        entity = old_entities[name]
        add(f"DROP TABLE {_q(old_tables[name])};",
            _create_table(entity, old_names, old_tables),
            f"table {old_tables[name]} ({name}) dropped: rollback "
            "recreates the schema only, rows are not restored")

    return {
        "forward": [f for f, _ in ops],
        "rollback": [r for _, r in reversed(ops)],
        "warnings": warnings,
        "diff": diff,
    }


def sql_migration(old, new, *, rename_hints=None, state_remap=None,
                  defaults=None):
    """Forward + rollback SQL files for a graph diff.

    Returns ``{"forward.sql": ..., "rollback.sql": ...}``.
    Deterministic (no timestamps); warnings from the plan are embedded
    as comments so they travel with the file. See
    :func:`sql_migration_plan` for the structured form.
    """
    plan = sql_migration_plan(old, new, rename_hints=rename_hints,
                              state_remap=state_remap, defaults=defaults)
    old_name = _facts(_coerce_graph(old))["product"]["name"]
    new_name = _facts(_coerce_graph(new))["product"]["name"]

    def render(direction, statements):
        lines = [f"-- {old_name} -> {new_name}: {direction} migration "
                 "(Whole rc4 interop).",
                 "-- Postgres-flavoured DDL. Review before applying; "
                 "run inside a transaction where your engine allows."]
        for warning in plan["warnings"]:
            lines.append(f"-- WARNING: {warning}")
        lines.append("")
        if statements:
            lines.append("\n\n".join(statements))
        else:
            lines.append("-- no schema changes")
        return "\n".join(lines) + "\n"

    return {
        "forward.sql": render("forward", plan["forward"]),
        "rollback.sql": render("rollback", plan["rollback"]),
    }


# ---------------------------------------------------------------------------
# 3. Docker / compose generation for the Whole runtime
# ---------------------------------------------------------------------------

def docker_files(graph_or_source, *, source_file="product.whole",
                 port=8765, python_version="3.12"):
    """Dockerfile + compose.yaml to run a product on the Whole runtime.

    Returns ``{"Dockerfile", "compose.yaml", ".dockerignore"}``.
    Assumes the build context contains the ``whole/`` package and the
    ``.whole`` source file (the repo layout); the container runs
    ``python -m whole serve <source> --host 0.0.0.0 --port <port>
    --db /app/data/whole.db`` as a non-root user with the database on
    a named volume. Generated text only: no image is built or pulled
    here, and the base tag is not digest-pinned (pin it in your repo).
    Auth flags are deliberately not invented: add ``--require-auth``
    or ``--require-identity`` to the CMD before exposing the port
    beyond a trusted network.
    """
    _check_port(port)
    if not re.fullmatch(r"\d+\.\d+", str(python_version)):
        raise InteropRc4Error(
            f"python_version must look like '3.12', got {python_version!r}")
    if (not isinstance(source_file, str) or not source_file
            or source_file.startswith("/") or ".." in source_file.split("/")
            or any(c in source_file for c in '"\'\\ \t\n')):
        raise InteropRc4Error(
            f"source_file must be a plain relative path, got {source_file!r}")
    graph = _coerce_graph(graph_or_source)
    facts = _facts(graph)
    product = facts["product"]["name"] or "Product"
    slug = _kebab(product)

    dockerfile = f"""# {product} -- Whole runtime image (generated, rc4 interop).
# Build context must contain: whole/ (the package) and {source_file}.
# The base tag is NOT digest-pinned; pin python:{python_version}-slim by
# digest in your repo before relying on reproducible builds.
FROM python:{python_version}-slim

ENV PYTHONDONTWRITEBYTECODE=1 \\
    PYTHONUNBUFFERED=1 \\
    WHOLE_HOST=0.0.0.0 \\
    WHOLE_PORT={port} \\
    WHOLE_DB=/app/data/whole.db

WORKDIR /app
RUN groupadd --system whole \\
    && useradd --system --gid whole --home-dir /app whole \\
    && mkdir -p /app/data \\
    && chown -R whole:whole /app

COPY whole ./whole
COPY {source_file} ./{source_file}

USER whole
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \\
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('WHOLE_PORT','{port}')+'/health',timeout=2)"

# NOTE: no auth flags. Add --require-auth or --require-identity (and
# its token env) before exposing this port beyond a trusted network.
CMD ["sh", "-c", "exec python -m whole serve {source_file} --host ${{WHOLE_HOST:-0.0.0.0}} --port ${{WHOLE_PORT:-{port}}} --db ${{WHOLE_DB:-/app/data/whole.db}}"]
"""
    compose = f"""# {product} -- Whole runtime (generated, rc4 interop).
# docker compose up --build   # then http://127.0.0.1:{port}/health
# Data lives on the {slug}-data volume; back it up like any database.
name: {slug}
services:
  app:
    build:
      context: .
      dockerfile: Dockerfile
    environment:
      WHOLE_HOST: "0.0.0.0"
      WHOLE_PORT: "{port}"
      WHOLE_DB: "/app/data/whole.db"
    ports:
      - "${{WHOLE_HOST_PORT:-{port}}}:{port}"
    volumes:
      - {slug}-data:/app/data
    restart: unless-stopped
    read_only: true
    tmpfs:
      - /tmp
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    healthcheck:
      test: ["CMD", "python", "-c", "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('WHOLE_PORT','{port}')+'/health',timeout=2)"]
      interval: 30s
      timeout: 3s
      start_period: 10s
      retries: 3
volumes:
  {slug}-data:
"""
    dockerignore = """# Keep the build context to what the image copies.
.git
__pycache__
*.pyc
dist
docs-site
tests
benchmark
*.db
.env
"""
    return {"Dockerfile": dockerfile, "compose.yaml": compose,
            ".dockerignore": dockerignore}


def validate_dockerfile(text):
    """Structural checks on a Dockerfile. Returns a list of problems
    (empty = shape is sane). Not a build; no daemon involved."""
    problems = []
    lines = [ln.rstrip() for ln in str(text).splitlines()]
    instructions = []
    for ln in lines:
        stripped = ln.strip()
        if stripped and not stripped.startswith("#"):
            instructions.append(stripped.split(None, 1)[0].upper())
    if not instructions or instructions[0] != "FROM":
        problems.append("first instruction must be FROM")
    if "USER" not in instructions:
        problems.append("no USER instruction (container would run as root)")
    elif any(ln.strip().upper() in ("USER ROOT", "USER 0")
             for ln in lines):
        problems.append("USER is root")
    if "HEALTHCHECK" not in instructions:
        problems.append("no HEALTHCHECK instruction")
    if "EXPOSE" not in instructions:
        problems.append("no EXPOSE instruction")
    if "CMD" not in instructions and "ENTRYPOINT" not in instructions:
        problems.append("no CMD or ENTRYPOINT")
    if any("\t" in ln for ln in lines):
        problems.append("tab characters present")
    return problems


def validate_compose_yaml(text):
    """Structural checks on compose YAML with stdlib only.

    This is deliberately a shape checker, not a YAML parser: it
    verifies indentation discipline (2-space steps, no tabs), that
    the top level has ``services:`` (and ``volumes:`` when a named
    volume is mounted), and that the first service declares build,
    ports and volumes. Returns a list of problems.
    """
    problems = []
    lines = str(text).splitlines()
    if any("\t" in ln for ln in lines):
        problems.append("tab characters present (YAML forbids tab indent)")
    top_keys, service_keys = [], []
    in_services = False
    current_service_indent = None
    for ln in lines:
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        indent = len(ln) - len(ln.lstrip(" "))
        if indent % 2 != 0:
            problems.append(f"odd indentation ({indent} spaces): {ln.strip()!r}")
        stripped = ln.strip()
        if indent == 0:
            key = stripped.split(":", 1)[0]
            top_keys.append(key)
            in_services = key == "services"
            current_service_indent = None
        elif in_services and indent == 2 and stripped.endswith(":"):
            current_service_indent = indent
        elif in_services and indent == 4 and current_service_indent == 2:
            service_keys.append(stripped.split(":", 1)[0])
    if "services" not in top_keys:
        problems.append("no top-level services: key")
    for required in ("build", "ports", "volumes", "environment"):
        if required not in service_keys:
            problems.append(f"service is missing {required}:")
    mounts_named = bool(re.search(r"^\s+- [a-z0-9][a-z0-9_-]*:/", text, re.M))
    if mounts_named and "volumes" not in top_keys:
        problems.append("named volume mounted but no top-level volumes: key")
    return problems
