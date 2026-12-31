"""Whole runtime: stdlib HTTP server + SQLite store for a .whole graph.

One operation declaration is the UI action, the API endpoint and the
agent (MCP) tool. This module is the server side of that promise: every
surface executes through :meth:`WholeRuntime.execute`, so permission,
validation, consent, idempotency and audit are identical no matter who
calls -- human browser, API client, or agent.

Zero dependencies: Python standard library only (``http.server``,
``sqlite3``, ``hashlib``, ``secrets``, ``threading``).

Python API
----------
>>> runtime = WholeRuntime(graph, db_path="app.db")      # or ":memory:"
>>> token = runtime.issue_token("Customer")              # scoped to an actor
>>> runtime.execute("BookHaircut", actor="Customer",
...                 inputs={"barber": "Ada", "service": "Cut", "slot": "10:00"},
...                 token=token, idempotency_key="req-123")
{'ok': True, 'operation': 'BookHaircut', 'actor': 'Customer',
 'record_id': 1, 'record': {...}, 'event_seq': 1, 'replayed': False}
>>> runtime.list_records("Booking")   # [{'id': 1, 'entity': 'Booking', ...}]
>>> runtime.audit_log()               # append-only event log, oldest first
>>> runtime.close()

``execute`` never raises for domain errors (unknown operation, denied
permission, missing input, missing consent, bad token). It returns a
structured result instead::

    {"ok": False, "http_status": 403,
     "error": {"code": "permission_denied", "message": "...", ...}}

Error codes: ``unknown_operation`` (404), ``unauthenticated`` (401),
``permission_denied`` (403), ``consent_required`` / ``consent_limit_exceeded``
(403), ``validation_failed`` (422, with ``error["missing"]`` listing the
absent inputs, or ``error["invalid"]`` for typed-value failures),
``invariant_violation`` (409: unique/overlap/never-negative),
``idempotency_conflict`` (409), ``invalid_request`` (400).

Permission
----------
An operation declares ``actor:``. The caller must be that actor, or an
actor that (transitively) ``extends`` it in the graph -- e.g. in the
barbershop, ``Owner extends Barber``, so Owner may do anything Barber
may, but not the reverse.

Auth (honest limits)
--------------------
``issue_token(actor)`` mints a random token scoped to one actor role;
only its SHA-256 hash is stored. With ``require_auth=False`` (the local
dev default) a call without a token is allowed, but a call *with* an
invalid token is always rejected. With ``require_auth=True`` every
execute must present a valid token for the calling actor.
``POST /api/tokens`` lets anyone who can reach the server mint an actor
token (that is how a local dev / agent gets one); disable it with
``allow_token_endpoint=False`` outside local dev.

Per-person identity (v0.6, ``whole/identity.py`` wired in)
----------------------------------------------------------
``require_identity=True`` (or presenting a person token on a call, which
opts that call into identity enforcement) requires a person session
token -- ``whole_person_...``, distinct from actor tokens, hashed at
rest, expiring, revocable live -- for operations and record/audit
reads. The person must hold an actor role for this product (actor
inheritance applies; the claimed ``actor`` must be a role they hold or
extend) AND a live capability grant covering the operation, every
entity the effect touches, the amount (``amount_minor`` input, else
``amount``/``price``/``total``/``cost`` read as minor units, matching
the consent scale) and currency, within its expiry. Delegation is
subset-checked against the delegator's own grant and revocation
cascades to descendants, effective on the next call. Persons, roles,
grants/delegations, sharing grants, credentials and sessions persist
in ``identity_*`` SQLite tables in the same database file and survive
restart. Root identity administration over HTTP (create person, assign
role, root grant, issue session) requires the
``X-Identity-Admin-Token`` header matching ``identity_admin_token``;
without one configured those endpoints are disabled, so a person can
never mint their own authority -- they may only delegate a subset of
what they hold (``POST /api/identity/delegate``) and share records they
own. The coordinator Python API (``create_person``,
``assign_person_role``, ``grant_capability``, ``delegate_capability``,
``issue_person_token``, ``share_record``, ...) is trusted local code,
like ``issue_token``.

Record privacy in identity mode is owner-scoped: creates are stamped
``owner_id`` = the authenticated person (input ``owner_id`` is
overridden, never trusted), reads return only records the person owns,
is shared, or may see via a configured ``read_override_roles`` role,
and writes (move/mark/mutation clauses) require ownership, a write
share, or a configured ``write_override_roles`` role. A read share
never implies write; ownerless records fail closed (invisible and
unwritable except via an explicit override role). Audit events are
stamped with the person identity (person, product, held role, grant).

Honest limits: identity mode is opt-in for backward compatibility --
with it off and no person token presented, the legacy actor-token /
tokenless local-dev flow behaves exactly as before, including
unfiltered record reads, so do not expose a legacy-mode server to an
untrusted network. Person sessions are bearer tokens issued by the
coordinator/admin or via the passkey-*shaped* test flow
(``HMAC-SHA256-TEST-ONLY``, NOT production WebAuthn); there is no
password login. One process owns the database file.

Validation
----------
Every name in the operation's ``input:`` list is required; absent,
``None`` or empty-string values are reported together in
``error["missing"]``. Extra inputs are accepted and stored (e.g. a
``price`` alongside the declared inputs).

Effects
-------
The ``effect:`` text is interpreted generically:

- ``create <Entity> ...`` inserts a record holding the inputs. Its
  ``status`` is the explicit ``with status <state>`` from the effect if
  present, else the entity lifecycle's second state (the first state is
  typically the pre-confirmation state, e.g. ``requested`` ->
  ``confirmed``), else ``"created"``. The result carries ``record_id``.
- ``move <Entity> to <state>`` (and cancel-like effects) updates the
  status of the identifiable record: an input value matching a record
  id, or matching a stored field value (latest such record). If no
  record is identifiable, no record is touched -- the event is still
  logged. ``mark <Entity> <state>`` sets ``status`` when ``<state>`` is
  a lifecycle state, otherwise sets a boolean flag of that name (e.g.
  ``mark Booking paid`` -> ``paid: true``, status untouched).
- Multi-effect clauses separated by ``;`` all execute, atomically:
  ``create Order with status placed; decrement Product.stock by
  quantity`` creates the order AND decrements stock, or -- if any
  clause would break an invariant -- neither happens.
  ``increment``/``decrement``/``set``/``append`` target
  ``<Entity>.<field>`` with an input name or literal as the value;
  the target record is identified by the input named after the entity
  (``product`` -> Product) or a matching field value.
- Anything else is event-only: audited, no record change.

Typed fields and invariants ARE enforced here (whole/typed.py):
typed inputs are validated/coerced (``quantity: Quantity`` rejects
-1 and "abc"; ``slot: TimeRange`` accepts "10:00-11:00" or a lone
"10:00"), uniqueness ("sku is unique" / ``sku: Text unique``),
true time-interval overlap scoped per barber/doctor (half-open, so
adjacent slots are fine), and never-negative quantities (an oversell
decrement is refused, stock never goes below zero). Violations return
409 ``invariant_violation``; bad typed values return 422
``validation_failed`` with ``error["invalid"]``. V0.4 depth
(whole/depth.py) also enforces balance/sum identities, required-field
completeness and lifecycle transition legality, and effects may target
explicitly: ``decrement Item.stock by quantity where sku = sku``
(ambiguous where-matches are refused, never guessed). Invariant prose
outside the compiled shapes remains declarative only. Declared budgets
are tracked in telemetry (``GET /api/telemetry``); blown operation-count
or latency budgets surface as W020 diagnostics. HTTP responses carry
secure headers and per-IP rate limiting (429).

Idempotency
-----------
Pass ``idempotency_key`` and a repeat call with the same key (same
actor + operation) returns the original result with ``replayed: true``
-- no duplicate record, no duplicate event. This is what makes money
operations safe to retry; executing a money-like operation (pay /
charge / refund / payout) without a key succeeds but returns a
``warnings`` entry saying so. Reusing a key for a different actor or
operation is an ``idempotency_conflict``. Denied attempts do not claim
the key, so fixing the cause (e.g. granting consent) and retrying with
the same key executes for real.

Consent
-------
If the graph has ``consent`` nodes, an operation covered by one needs
an active grant for the calling actor. Coverage is declared either on
the consent node -- ``operations: [Pay]`` or ``scope: Pay`` -- or on
the operation -- ``consent: <ConsentNodeName>``. A grant is made with
``grant_consent(actor, scope, limits)`` where ``scope`` may name the
operation, the consent node, or the consent node's ``scope:`` value
(e.g. ``payments``). ``limits`` may carry ``max_amount`` (checked
against a numeric ``amount`` / ``price`` / ``total`` / ``cost`` input)
and ``max_uses``. A ``max_amount:`` field on the consent node itself
acts as a ceiling even if the grant sets none. ``revoke_consent(id)``
blocks further use. With no consent nodes in the graph, no consent is
ever required. The ``consent`` argument to ``execute`` may reference a
grant by id; it never substitutes for a stored grant.

Audit
-----
Every execute attempt -- success or denial -- appends one row to the
append-only ``events`` table (the single exception is an idempotent
replay, which appends nothing). ``audit_log()`` returns them oldest
first: ``seq, ts, actor, operation, inputs, result, idempotency_key``.

Storage (SQLite)
----------------
``records(entity, id, data_json, created_at)``,
``events(seq, ts, actor, operation, inputs_json, result_json,
idempotency_key UNIQUE)``, ``tokens(actor, token_hash, created_at)``,
``consents(id, actor, scope, limits_json, revoked)`` plus the
``identity_*`` tables (persons, role assignments, grants, shares,
credentials, person sessions; see ``whole/identity.py``) and an
``identity_json`` audit-stamp column on ``events``. One connection,
``check_same_thread=False``, every access under a lock, so the
threading HTTP server is safe.

HTTP API
--------
``make_server(graph, host="127.0.0.1", port=8765, db_path=":memory:",
require_auth=False)`` returns a ``ThreadingHTTPServer`` (not yet
serving; ``server.runtime`` is the ``WholeRuntime``). ``serve(...)``
is the blocking helper the CLI wires up. Routes:

- ``GET  /``                          generated web app HTML
                                      (``generator.web_app(graph)``;
                                      minimal fallback page if the
                                      generator is unavailable)
- ``GET  /api/graph``                 ``{ok, graph}``
- ``GET  /api/operations``            ``{ok, operations: [...]}``
- ``GET  /api/records/<Entity>``      ``{ok, entity, records: [...]}``
- ``GET  /api/audit``                 ``{ok, audit: [...]}``
- ``POST /api/operations/<Name>``     JSON ``{actor, inputs,
                                      idempotency_key, consent}`` with
                                      ``Authorization: Bearer <token>``
- ``POST /api/tokens``                ``{actor}`` -> ``{ok, actor, token}``
                                      (local dev only -- see Auth above;
                                      disable with
                                      ``allow_token_endpoint=False``)
- ``POST /api/consents``              ``{actor, scope, limits}`` -> 201
- ``DELETE /api/consents/<id>``       revoke a grant
- Identity (person token via ``X-Person-Token`` header, ``Authorization:
  Bearer whole_person_...``, or body ``person_token``; admin via
  ``X-Identity-Admin-Token``): ``GET /api/identity/me``,
  ``POST /api/identity/delegate``, ``POST|GET /api/identity/shares``,
  ``DELETE /api/identity/shares/<id>``, ``GET /api/identity/grants``,
  ``DELETE /api/identity/grants/<id>``,
  ``DELETE /api/identity/person-sessions`` (logout), admin-only
  ``POST /api/identity/persons``, ``.../persons/<id>/disable|enable``,
  ``POST|DELETE /api/identity/roles``, ``POST /api/identity/grants``
  (root grant), ``POST /api/identity/person-sessions`` (issue),
  ``POST /api/identity/credentials``, and the passkey-shaped test flow
  ``POST /api/identity/challenge`` + ``POST /api/identity/session``.
  ``GET /api/records/<Entity>/<id>`` reads one record (identity-filtered).

All API responses are JSON. Errors are
``{ok: false, error: {code, message, ...}}`` with a matching HTTP
status (400/401/403/404/405/409/422).

v0.9 runtime wiring (all opt-in; defaults preserve v0.8 behaviour)
------------------------------------------------------------------
Multi-tenancy: ``WholeRuntime(graph, multi_tenant=True)`` (or
``require_tenant=True``, which implies it and refuses tenant-less data
calls). Every data method takes ``tenant_id=`` -- ``execute``,
``list_records``, ``get_record``, ``evaluate_view``, ``audit_log``,
tokens, consents, person roles/grants/sessions/shares, notification
consent/ledger, SSE and ``tick`` -- and HTTP carries it in the
``X-Whole-Tenant`` header (validated as a tenancy slug; a conflicting
body ``tenant_id`` is refused, never trusted). Records are stamped
``tenant_id`` (input ``tenant_id`` is overridden, never trusted),
list/view/audit/SSE/notification reads are filtered, operation target
lookup and invariant checks see only the caller's tenant, and
idempotency keys, actor tokens, consent grants, person roles and
capability grants (via the tenancy scoped-product encoding) and
tenant-bound person sessions are scoped per tenant. A record that
exists only in another tenant is indistinguishable from a missing
one: ``get_record`` returns ``None`` and an operation targeting it
returns 404 ``record_not_found`` -- never a 403 existence leak.
Tenant-less calls in multi-tenant (non-required) mode see only
untagged records. The header is an isolation *context*, not
authentication: pair it with person/actor auth in real deployments.

Federation: an operation declares ``federation_product:`` +
``federation_operation:`` (optional ``federation_inputs: [field, ...]``
subset, ``federation_optional: true`` / ``federation_atomic: false``
to proceed locally on failure), or an ``integration`` node declares
``operation:``/``operations:`` + ``federation_product:`` (alias
``product:``) + ``federation_operation:`` (alias
``remote_operation:``); an operation may also name
``integration: <NodeName>``. Contracts/transport are injected:
``federation_contracts=[...]``, ``federation_transport=<callable
request->response | FederationEndpoint>`` (or a ready
``federation_caller=``). The call runs through
``federation.FederationCaller`` *before* the local effect, so a
federation failure is atomic by default: structured error
(403 consent / 422 validation+contract / 404 unknown contract /
502 callee+transport), no local record. Consent is checked on the
caller side (runtime consent grant for the actor covering the remote
operation/product/scope, tenant-scoped, or an explicit
``federation_mandate=`` / ``federation_consent_hook=``) and again by
the callee endpoint. Caller and operation each append a runtime
audit entry (``__federation__:<RemoteOp>`` plus the operation entry);
outputs land in ``result["federation"]``. Honest limit: if the local
effect then fails an invariant, the remote effect is not compensated
(no compensation protocol is declared).

Notifications: ``notification`` nodes with ``operation:`` /
``operations:`` / ``trigger_operation:`` (or an operation's
``notify: [Name, ...]``) enqueue+deliver through a sandbox
``notifications.NotificationCenter`` after a successful operation.
Fields: ``channel``/``channels``, ``template``/``body``, ``subject``,
``recipient_field:`` (input/record field holding the recipient) or
``recipient:`` (field name or literal); variables come from inputs,
record data and result fields. Recipient consent is default-deny and
re-checked at delivery: ``grant_notification_consent`` /
``revoke_notification_consent`` (tenant-scoped), HTTP
``POST /api/notifications/consent``. Failures are recorded in the
ledger + a ``__notification__:<Name>`` audit entry and in
``result["notifications"]`` without rolling the operation back,
unless the node declares ``required: true`` /
``rollback_on_failure: true``, in which case consent/recipient/
template are preflighted before any effect. Ledger/audit:
``notification_ledger()`` / ``notification_audit()``,
``GET /api/notifications``. Sandbox only: no provider sends anything;
the ledger is in-memory (audit entries persist).

Live SSE: one ``realtime.Broker`` + bounded replay log (monotonic
ids, ``sse_replay_limit``) per runtime. Successful/failed operations,
record changes, clock firings and notification outcomes publish to
declared ``subscription`` channels (entity/event filtered) and the
``operations`` channel. ``GET /api/events?channel=<slug>`` keeps the
v0.8 snapshot+heartbeat shape by default; with ``Last-Event-ID``,
``?since=<id>`` or ``?live=1`` it replays missed events then streams
live with heartbeats (``?timeout=<s>``, ``?heartbeat=<s>``),
tenant/channel filtered. ``events_since()`` / ``publish_event()``
expose the same log to Python callers.

Clock/schedule: ``tick(now=None, tenant_id=None)`` executes due
``clock`` declarations (``duration`` + ``expiry`` operation, optional
``start``/``at`` anchor; first tick baselines an unanchored clock) and
schedule declarations (any node with ``schedule:``/``recurrence:``
plus ``operation:``/``steps:``/``expiry:``, recurrence expanded via
``primitives.expand_recurrence``, ``start:`` anchor). Each occurrence
executes through the normal operation path with a deterministic
idempotency key and a persisted occurrence row, so re-ticking the
same instant never re-fires; firings are audited
(``__clock__:<Name>``) and published. ``serve(...,
scheduler=True, scheduler_interval=..., scheduler_tenants=[...])``
runs ``tick`` in a background thread; tests use deterministic
``tick(now)``.
"""
import copy
import hashlib
import html
import json
import math
import re
import secrets
import sqlite3
import threading
import time as _time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import depth as _depth
from . import federation as _federation
from . import identity as _identity
from . import money as _money
from . import notifications as _notifications
from . import primitives as _primitives
from . import realtime as _realtime
from . import tenancy as _tenancy
from . import typed as _typed
from . import query as _query
from .security import (APP_HEADERS, SECURE_HEADERS, RateLimiter,
                       parse_content_length, request_origin_allowed)

__all__ = ["WholeRuntime", "make_server", "serve"]

_MONEY_WORDS = ("pay", "charge", "refund", "payout")
_AMOUNT_KEYS = ("amount", "price", "total", "cost")
_MAX_BODY = 1_000_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    entity TEXT NOT NULL,
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT,
    operation TEXT,
    inputs_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    idempotency_key TEXT UNIQUE,
    identity_json TEXT
);
CREATE TABLE IF NOT EXISTS tokens (
    actor TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at REAL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS consents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    scope TEXT NOT NULL,
    limits_json TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    person_id TEXT
);
CREATE TABLE IF NOT EXISTS person_session_tenants (
    session_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runtime_clock_state (
    state_key TEXT PRIMARY KEY,
    state_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runtime_schedule_occurrences (
    occurrence_key TEXT PRIMARY KEY,
    fired_at TEXT NOT NULL,
    result_json TEXT NOT NULL
);
"""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _number(value):
    """Best-effort numeric parse; None when not numeric."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[^\d.\-]", "", value.replace(",", ""))
        try:
            return float(cleaned) if cleaned not in ("", "-", ".") else None
        except ValueError:
            return None
    return None


def _error(status, code, message, **extra):
    err = {"code": code, "message": message}
    err.update(extra)
    return {"ok": False, "http_status": status, "error": err}


def _truthy(value):
    return value is True or str(value).strip().lower() in (
        "true", "yes", "1", "on")


def _parse_instant(value, clock=None):
    """datetime (aware, UTC default) from datetime/epoch/ISO/date."""
    if value is None:
        ts = clock() if clock else _time.time()
        return datetime.fromtimestamp(ts, timezone.utc)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(
            tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day,
                        tzinfo=timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, timezone.utc)
    text = str(value).strip()
    try:
        return _parse_instant(float(text))
    except ValueError:
        pass
    parsed = _primitives.parse_datetime(text)
    if isinstance(parsed, datetime):
        return parsed if parsed.tzinfo else parsed.replace(
            tzinfo=timezone.utc)
    day = _primitives.parse_date(text)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


class WholeRuntime:
    """Execute a graph's operations against a SQLite store.

    ``graph`` is the canonical dict from ``whole.parser.parse``.
    ``db_path`` is a SQLite file path or ``":memory:"`` (default).
    ``require_auth=True`` makes a valid actor token mandatory on every
    execute; the default ``False`` is local-dev mode (tokenless calls
    allowed, invalid tokens still rejected).

    ``require_identity=True`` makes a valid person session token (see
    the module docstring) mandatory on operations and record/audit
    reads, with role + capability-grant checks and owner-scoped record
    privacy. Presenting a person token opts a single call into the
    same enforcement even when ``require_identity`` is off.
    ``identity_admin_token`` gates root identity administration over
    HTTP. ``read_override_roles`` / ``write_override_roles`` name actor
    roles allowed to read/write records they do not own (default: none;
    a read override never implies write) -- either an iterable of roles
    for every entity, or a dict ``{entity: [roles], "*": [roles]}``.
    ``shared_read_entities`` / ``shared_write_entities`` name entities
    any authenticated person may read/write (e.g. a product catalog;
    default: none, strict owner-scoping). Entity ``privacy:`` prose is
    NOT compiled into overrides -- the coordinator maps it explicitly,
    because prose like "Spectator sees name only" must not become a
    full-record read. ``clock`` (seconds) drives
    identity expiry, injectable for tests. ``audit_key`` makes identity
    audit stamps HMAC-tamper-evident.
    """

    def __init__(self, graph, db_path=":memory:", require_auth=False,
                 require_identity=False, identity_admin_token=None,
                 read_override_roles=(), write_override_roles=(),
                 shared_read_entities=(), shared_write_entities=(),
                 clock=None, audit_key=None,
                 multi_tenant=False, require_tenant=False,
                 federation_contracts=(), federation_transport=None,
                 federation_caller=None, federation_consent_hook=None,
                 notification_sender=None, notification_consent=None,
                 sse_replay_limit=1000):
        self.graph = graph
        self.require_auth = require_auth
        self.require_identity = require_identity
        self.require_tenant = bool(require_tenant)
        self.multi_tenant = bool(multi_tenant) or self.require_tenant
        self._federation_contracts = tuple(federation_contracts or ())
        self._federation_transport = federation_transport
        self._federation_caller = federation_caller
        self._federation_consent_hook = federation_consent_hook
        self._notification_sender = notification_sender
        self._notification_consent_seed = notification_consent
        self._sse_replay_limit = max(1, int(sse_replay_limit))
        self.identity_admin_token = identity_admin_token
        self.read_override_roles = read_override_roles or ()
        self.write_override_roles = write_override_roles or ()
        self.shared_read_entities = tuple(shared_read_entities or ())
        self.shared_write_entities = tuple(shared_write_entities or ())
        self._clock = clock or _time.time
        self._lock = threading.RLock()
        self._closed = False
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(_SCHEMA)
            cols = {r[1] for r in self._db.execute(
                "PRAGMA table_info(tokens)")}
            if "expires_at" not in cols:
                self._db.execute(
                    "ALTER TABLE tokens ADD COLUMN expires_at REAL")
            if "revoked" not in cols:
                self._db.execute(
                    "ALTER TABLE tokens ADD COLUMN revoked "
                    "INTEGER NOT NULL DEFAULT 0")
            consent_cols = {r[1] for r in self._db.execute(
                "PRAGMA table_info(consents)")}
            if "person_id" not in consent_cols:
                self._db.execute(
                    "ALTER TABLE consents ADD COLUMN person_id TEXT")
            event_cols = {r[1] for r in self._db.execute(
                "PRAGMA table_info(events)")}
            if "identity_json" not in event_cols:
                self._db.execute(
                    "ALTER TABLE events ADD COLUMN identity_json TEXT")
            for table in ("events", "tokens", "consents"):
                cols = {r[1] for r in self._db.execute(
                    f"PRAGMA table_info({table})")}
                if "tenant_id" not in cols:
                    self._db.execute(
                        f"ALTER TABLE {table} ADD COLUMN tenant_id TEXT")
            self._db.commit()
        self._budgets = _depth.BudgetTracker(graph)

        nodes = graph.get("nodes", [])
        self._actors = {n["name"]: n for n in nodes if n["kind"] == "actor"}
        self._entities = {n["name"]: n for n in nodes if n["kind"] == "entity"}
        self._operations = {n["name"]: n for n in nodes
                            if n["kind"] == "operation"}
        self._consent_nodes = [n for n in nodes if n["kind"] == "consent"]
        product = next((n for n in nodes if n["kind"] == "product"), None)
        self._product = product["name"] if product else None
        # Persisted identity, in the same SQLite database. The runtime
        # lock serialises identity writes with record/event writes on
        # the shared connection.
        self.identity = _identity.PersistentIdentityStore(
            self._db, clock=self._clock, audit_key=audit_key,
            external_lock=self._lock)
        # v0.9 subsystems (inert until declared/injected).
        self._integrations = [n for n in nodes
                              if n["kind"] == "integration"]
        self._notification_nodes = [n for n in nodes
                                    if n["kind"] == "notification"]
        self._subscription_nodes = [n for n in nodes
                                    if n["kind"] == "subscription"]
        self.notifications = _notifications.NotificationCenter(
            consent=self._notification_consent_seed,
            sender=self._notification_sender,
            clock=lambda: _now())
        self._notification_meta = {}   # delivery_id -> tenant/op/name
        self.broker = _realtime.Broker(clock=lambda: _now())
        self.realtime_broker = self.broker
        self._replay = deque(maxlen=self._sse_replay_limit)
        self._event_condition = threading.Condition(self._lock)
        self._scheduler_stop = threading.Event()
        self._scheduler_thread = None

    # -- graph introspection -------------------------------------------

    def operations(self):
        """Operation declarations, API/MCP-manifest shaped."""
        out = []
        for op in self._operations.values():
            f = op["fields"]
            out.append({
                "name": op["name"],
                "actor": f.get("actor"),
                "input": _typed.input_names(op),
                "input_types": _typed.input_types(
                    op, list(self._entities) + list(self._actors)),
                "effect": f.get("effect"),
                "failure": f.get("failure"),
                "requires_consent": bool(self._consents_covering(op)),
            })
            fed = self._federation_target(op)
            if fed:
                out[-1]["federation"] = {
                    "product": fed["product"],
                    "operation": fed["operation"],
                    "optional": fed["optional"]}
            notes = [n["name"] for n in self._notifications_for(op)]
            if notes:
                out[-1]["notifications"] = notes
        return out

    def _actor_can_act_as(self, caller, required):
        """True if caller is `required` or transitively extends it."""
        seen, current = set(), caller
        while current and current not in seen:
            if current == required:
                return True
            seen.add(current)
            node = self._actors.get(current)
            current = node.get("extends") if node else None
        return False

    # -- v0.9 tenant context -------------------------------------------

    def _resolve_tenant(self, tenant_id):
        """(tenant_id_or_None, error_result_or_None).

        Disabled multi-tenancy ignores tenant context entirely, so
        single-tenant behaviour is byte-for-byte the v0.8 behaviour.
        """
        if not self.multi_tenant:
            return None, None
        if tenant_id is None or tenant_id == "":
            if self.require_tenant:
                return None, _error(
                    400, "tenant_required",
                    "this runtime requires a tenant context "
                    "(tenant_id= / X-Whole-Tenant header)")
            return None, None
        try:
            return _tenancy.validate_tenant_id(tenant_id), None
        except _tenancy.TenancyError as exc:
            return None, _error(400, exc.code,
                                "invalid tenant id; expected a "
                                "lowercase slug [a-z][a-z0-9-]{0,63}")

    def _tenant_or_raise(self, tenant_id):
        tid, error = self._resolve_tenant(tenant_id)
        if error is not None:
            raise _tenancy.TenancyError(
                error["error"]["code"], error["error"]["message"])
        return tid

    def _scoped_product(self, tenant_id):
        if tenant_id and self.multi_tenant:
            return _tenancy.scoped_product(self._product or "Whole",
                                           tenant_id)
        return self._product

    def _tenant_matches(self, data_tenant, tenant_id):
        return not self.multi_tenant or data_tenant == tenant_id

    def _entity_rows(self, entity, tenant_id=None):
        rows = self._db.execute(
            "SELECT * FROM records WHERE entity = ? ORDER BY id",
            (entity,)).fetchall()
        if not self.multi_tenant:
            return rows
        return [r for r in rows if self._tenant_matches(
            json.loads(r["data_json"]).get("tenant_id"), tenant_id)]

    @staticmethod
    def _stamp_tenant(result, tenant_id):
        if tenant_id and isinstance(result, dict):
            result.setdefault("tenant_id", tenant_id)
        return result

    # -- v0.9 federation -------------------------------------------------

    def _federation_target(self, op):
        f = op["fields"]
        product = f.get("federation_product")
        operation = f.get("federation_operation")
        source = dict(f)
        integration_name = f.get("integration")
        for node in getattr(self, "_integrations", []):
            nf = node["fields"]
            ops = [str(x) for x in _as_list(
                nf.get("operations") or nf.get("operation"))]
            if integration_name and node["name"] != str(integration_name):
                continue
            if not integration_name and op["name"] not in ops:
                continue
            product = product or nf.get("federation_product") \
                or nf.get("product") or nf.get("target_product")
            operation = operation or nf.get("federation_operation") \
                or nf.get("remote_operation") or nf.get("target_operation")
            source = {**nf, **f}
            break
        if not product or not operation:
            return None
        optional = _truthy(source.get("federation_optional")) \
            or str(source.get("federation_atomic", "")).strip().lower() \
            in ("false", "no", "0") \
            or str(source.get("federation_failure", "")).strip().lower() \
            in ("continue", "optional", "ignore")
        return {"product": str(product), "operation": str(operation),
                "optional": optional, "fields": source}

    def _build_federation_caller(self, target, op):
        if self._federation_caller is not None:
            return self._federation_caller
        cache = getattr(self, "_federation_caller_cache", None)
        cache_key = (target["product"], target["operation"])
        if isinstance(cache, dict) and cache_key in cache:
            return cache[cache_key]
        if self._federation_transport is None:
            return None
        contracts = list(self._federation_contracts)
        if not contracts:
            src = target["fields"]
            input_names = [str(x) for x in _as_list(
                src.get("federation_inputs"))] or _typed.input_names(op)
            outputs = {"ok": "Boolean", "record_id": "Id optional"}
            for name in _as_list(src.get("federation_outputs")):
                outputs[str(name)] = "Any optional"
            contracts = [{
                "product": target["product"],
                "operation": target["operation"],
                "inputs": {n: "Any optional" for n in input_names},
                "outputs": outputs,
                "consent_required": _truthy(
                    src.get("federation_consent_required",
                            src.get("consent_required"))),
                "consent_scope": src.get("federation_consent_scope")
                or src.get("consent_scope"),
            }]
        transport = self._federation_transport
        if isinstance(transport, _federation.FederationEndpoint) \
                or hasattr(transport, "execute_operation"):
            transport = _federation.InProcessTransport(transport)
        elif callable(transport):
            try:
                import inspect
                params = [p for p in inspect.signature(transport)
                          .parameters.values()
                          if p.kind in (p.POSITIONAL_ONLY,
                                        p.POSITIONAL_OR_KEYWORD)]
                if len(params) != 1:
                    transport = _federation.InProcessTransport(transport)
            except (TypeError, ValueError):
                pass
        caller = _federation.FederationCaller(
            self._product or "Whole", contracts, transport,
            consent_hook=self._federation_consent_hook
            or self._federation_consent_ok, clock=self._clock)
        if not isinstance(getattr(self, "_federation_caller_cache",
                                  None), dict):
            self._federation_caller_cache = {}
        self._federation_caller_cache[cache_key] = caller
        return caller

    def _federation_consent_ok(self, context):
        """Caller-side consent: explicit mandate, else a live runtime
        consent grant (tenant-scoped) covering the remote call."""
        ctx = getattr(self, "_fed_ctx", {}) or {}
        mandate = context.get("mandate")
        if mandate:
            cache = getattr(self, "_federation_caller_cache", None)
            caller = self._federation_caller or (
                next(iter(cache.values()))
                if isinstance(cache, dict) and cache else None)
            contract = caller.registry.get(
                context["product"], context["operation"]) \
                if caller is not None else None
            if contract is None:
                return False
            try:
                return _federation.check_consent_mandate(
                    mandate, contract, actor=context.get("actor"),
                    inputs=context.get("inputs") or {},
                    clock=self._clock)
            except _federation.FederationError:
                return False
        actor = ctx.get("actor")
        if not actor:
            return False
        accepted = {context["operation"],
                    f"{context['product']}.{context['operation']}",
                    f"{context['product']}:{context['operation']}",
                    "federation"}
        if context.get("consent_scope"):
            accepted.add(str(context["consent_scope"]))
        if ctx.get("integration"):
            accepted.add(str(ctx["integration"]))
        tenant_id = ctx.get("tenant_id")
        person_id = ctx.get("person_id")
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM consents WHERE actor = ? AND revoked = 0",
                (actor,)).fetchall()
        amount = context.get("amount_minor")
        for row in rows:
            if row["scope"] not in accepted:
                continue
            if self.multi_tenant and row["tenant_id"] != tenant_id:
                continue
            if person_id is not None and row["person_id"] != person_id:
                continue
            limits = json.loads(row["limits_json"] or "{}")
            cap = _number(limits.get("max_amount"))
            if amount is not None and cap is not None and amount > cap:
                continue
            return True
        return False

    def _call_federation(self, op, inputs, actor, person_ctx, tenant_id,
                         idempotency_key, mandate):
        """(info, error_result_or_None); runs before the local effect."""
        target = self._federation_target(op)
        if target is None:
            return None, None
        info = {"product": target["product"],
                "operation": target["operation"],
                "optional": target["optional"], "ok": False}
        caller = self._build_federation_caller(target, op)
        if caller is None:
            info["error"] = {"code": "federation_unconfigured",
                             "message": "operation declares a "
                             "federation target but no "
                             "federation_transport/caller is injected"}
            return info, _error(
                502, "federation_unconfigured",
                info["error"]["message"], operation=op["name"],
                federation=info)
        contract = caller.registry.get(target["product"],
                                       target["operation"])
        declared = [str(x) for x in _as_list(
            target["fields"].get("federation_inputs"))]
        if declared:
            fed_inputs = {k: inputs[k] for k in declared if k in inputs}
        elif contract is not None:
            fed_inputs = {k: inputs[k] for k in contract.inputs
                          if k in inputs}
        else:
            fed_inputs = {k: v for k, v in inputs.items()
                          if k not in ("tenant_id", "owner_id")}
        fed_actor = person_ctx["person_id"] if person_ctx else actor
        previous = getattr(self, "_fed_ctx", None)
        self._fed_ctx = {
            "actor": actor, "tenant_id": tenant_id,
            "person_id": person_ctx["person_id"] if person_ctx else None,
            "integration": target["fields"].get("integration")}
        try:
            result = caller.call(
                target["product"], target["operation"], fed_inputs,
                actor=fed_actor, consent_mandate=mandate,
                tenant_id=tenant_id,
                idempotency_key=(f"fed:{tenant_id or ''}:"
                                 f"{idempotency_key}"
                                 if idempotency_key else None))
        finally:
            self._fed_ctx = previous
        info["call_id"] = result.get("call_id")
        if result.get("ok"):
            info["ok"] = True
            info["outputs"] = result.get("outputs") or {}
            return info, None
        error = result.get("error") or {}
        info["error"] = {"code": error.get("code", "callee_failure"),
                         "message": error.get(
                             "message", "federation call failed")}
        for key in ("callee_code", "unknown_fields", "missing_fields",
                    "invalid_fields"):
            if key in error:
                info["error"][key] = error[key]
        status = {"consent_denied": 403, "validation_failed": 422,
                  "contract_mismatch": 422, "contract_unknown": 404,
                  }.get(info["error"]["code"], 502)
        return info, _error(
            status, f"federation_{info['error']['code']}",
            f"federation call {target['product']}."
            f"{target['operation']} failed "
            f"({info['error']['code']}): {info['error']['message']}",
            operation=op["name"], federation=info)

    def federation_audit(self, tenant_id=None):
        """Caller-side federation audit entries (tenant-filtered)."""
        tid = self._tenant_or_raise(tenant_id)
        cache = getattr(self, "_federation_caller_cache", None)
        callers = [self._federation_caller] if self._federation_caller \
            else list(cache.values()) if isinstance(cache, dict) else []
        if not callers:
            return []
        entries = [e for c in callers for e in c.audit.entries()]
        if self.multi_tenant:
            entries = [e for e in entries
                       if e.get("tenant_id") == tid]
        return entries

    # -- v0.9 notifications ----------------------------------------------

    def _notifications_for(self, op):
        named = {str(x) for x in _as_list(
            op["fields"].get("notify")
            or op["fields"].get("notifications"))}
        out = []
        for node in getattr(self, "_notification_nodes", []):
            f = node["fields"]
            triggers = [str(x) for x in _as_list(
                f.get("operations") or f.get("operation")
                or f.get("trigger_operation"))]
            trigger = f.get("trigger")
            if trigger and str(trigger) == op["name"]:
                triggers.append(op["name"])
            if node["name"] in named or op["name"] in triggers:
                out.append(node)
        return out

    def _notification_consent_key(self, recipient, tenant_id):
        rid = _notifications.recipient_id(recipient)
        if self.multi_tenant:
            return f"{tenant_id or ''}\x00{rid}"
        return rid

    def grant_notification_consent(self, recipient, channels,
                                   tenant_id=None):
        """Record recipient consent for channel(s); default is deny."""
        tid = self._tenant_or_raise(tenant_id)
        key = self._notification_consent_key(recipient, tid)
        self.notifications.consent.grant(key, channels)
        return {"ok": True, "recipient": _notifications.recipient_id(
            recipient), "channels": [str(c) for c in _as_list(channels)],
            "tenant_id": tid, "granted": True}

    def revoke_notification_consent(self, recipient, channels=None,
                                    tenant_id=None):
        tid = self._tenant_or_raise(tenant_id)
        key = self._notification_consent_key(recipient, tid)
        self.notifications.consent.revoke(key, channels)
        return {"ok": True, "recipient": _notifications.recipient_id(
            recipient), "channels": channels, "tenant_id": tid,
            "granted": False}

    def notification_consent(self, recipient, tenant_id=None):
        tid = self._tenant_or_raise(tenant_id)
        key = self._notification_consent_key(recipient, tid)
        return {channel: self.notifications.consent.has_consent(
            key, channel) for channel in _notifications.CHANNELS}

    def _notification_recipient(self, fields, inputs, record_data,
                                person_ctx, actor):
        merged = {**(record_data or {}), **inputs}
        value = None
        field = fields.get("recipient_field") \
            or fields.get("recipient_input")
        if field and merged.get(str(field)) not in (None, ""):
            value = merged[str(field)]
        if value is None and fields.get("recipient") not in (None, ""):
            raw = str(fields["recipient"])
            value = merged.get(raw, raw)
        if value is None:
            for key in ("recipient", "recipient_id", "person_id",
                        "owner_id", "email", "phone", "customer_email"):
                if merged.get(key) not in (None, ""):
                    value = merged[key]
                    break
        if value is None and person_ctx:
            value = person_ctx["person_id"]
        if value is None:
            value = fields.get("actor") or actor
        if value in (None, ""):
            return None
        recipient = {"id": str(value)}
        email = value if "@" in str(value) else merged.get("email") \
            or merged.get("customer_email")
        phone = value if re.fullmatch(r"\+?[\d][\d\s\-()]{5,}",
                                      str(value)) else merged.get("phone")
        if email:
            recipient["email"] = str(email)
        if phone:
            recipient["phone"] = str(phone)
        if merged.get("push_token"):
            recipient["push_token"] = merged["push_token"]
        return recipient

    def _notification_required(self, node):
        f = node["fields"]
        return _truthy(f.get("required")) \
            or _truthy(f.get("rollback_on_failure")) \
            or str(f.get("on_failure", "")).strip().lower() == "rollback"

    def _notification_preflight(self, op, inputs, actor, person_ctx,
                                tenant_id):
        """Error result if a required notification cannot deliver."""
        for node in self._notifications_for(op):
            if not self._notification_required(node):
                continue
            spec = _notifications.parse_notification_declaration(node)
            recipient = self._notification_recipient(
                node["fields"], inputs, None, person_ctx, actor)
            if recipient is None:
                return _error(422, "notification_recipient_missing",
                              f"notification {node['name']} has no "
                              "resolvable recipient",
                              operation=op["name"],
                              notification=node["name"])
            key = self._notification_consent_key(recipient["id"],
                                                 tenant_id)
            for channel in spec["channels"] or ["in_app"]:
                probe = dict(recipient, id=key)
                if not self.notifications.consent.has_consent(
                        probe, channel):
                    return _error(
                        403, "notification_consent_denied",
                        f"recipient has not granted {channel} "
                        f"consent for required notification "
                        f"{node['name']}", operation=op["name"],
                        notification=node["name"], channel=channel)
            variables = {**inputs, "record_id": "", "status": "",
                         "operation": op["name"], "actor": actor}
            try:
                _notifications.render_template(spec["template"] or "",
                                               variables)
                if spec["subject"]:
                    _notifications.render_template(spec["subject"],
                                                   variables)
            except _notifications.NotificationError as exc:
                return _error(422, "notification_template_invalid",
                              str(exc), operation=op["name"],
                              notification=node["name"])
        return None

    def _deliver_notifications(self, op, inputs, record, actor,
                               person_ctx, tenant_id):
        entries = []
        record_data = (record or {}).get("data") or {}
        for node in self._notifications_for(op):
            spec = _notifications.parse_notification_declaration(node)
            recipient = self._notification_recipient(
                node["fields"], inputs, record_data, person_ctx, actor)
            if recipient is None:
                entries.append({
                    "notification": node["name"], "status": "failed",
                    "reason": "recipient_missing",
                    "error": "no resolvable recipient"})
                continue
            variables = {**record_data, **inputs,
                         "record_id": (record or {}).get("id"),
                         "status": (record or {}).get("status"),
                         "operation": op["name"], "actor": actor,
                         "tenant_id": tenant_id,
                         "record": record_data}
            scoped = dict(recipient)
            scoped["id"] = self._notification_consent_key(
                recipient["id"], tenant_id)
            for channel in spec["channels"] or ["in_app"]:
                try:
                    queued = self.notifications.enqueue(
                        scoped, channel=channel,
                        template=spec["template"],
                        subject=spec["subject"], variables=variables)
                    delivery = self.notifications.deliver(queued["id"])
                except _notifications.NotificationError as exc:
                    entries.append({
                        "notification": node["name"], "channel": channel,
                        "status": "failed", "reason": "template_error",
                        "error": str(exc),
                        "recipient_id": recipient["id"]})
                    continue
                self._notification_meta[delivery["id"]] = {
                    "tenant_id": tenant_id, "operation": op["name"],
                    "notification": node["name"],
                    "recipient_id": recipient["id"]}
                entries.append({
                    "notification": node["name"],
                    "delivery_id": delivery["id"], "channel": channel,
                    "status": delivery["status"],
                    "reason": delivery.get("reason"),
                    "error": delivery.get("error"),
                    "recipient_id": recipient["id"],
                    "subject": delivery.get("subject"),
                    "body": delivery.get("body")})
                self._publish_operation_event(
                    "notification", {
                        "operation": op["name"],
                        "notification": node["name"],
                        "delivery_id": delivery["id"],
                        "channel": channel,
                        "status": delivery["status"],
                        "reason": delivery.get("reason"),
                        "tenant_id": tenant_id},
                    entity=(record or {}).get("entity"),
                    operation=op["name"], tenant_id=tenant_id)
        return entries

    def _annotate_delivery(self, delivery):
        meta = self._notification_meta.get(delivery["id"], {})
        out = dict(delivery)
        out["tenant_id"] = meta.get("tenant_id")
        out["operation"] = meta.get("operation")
        out["notification"] = meta.get("notification")
        if meta.get("recipient_id"):
            out["recipient_id"] = meta["recipient_id"]
        recipient = out.get("recipient")
        if isinstance(recipient, dict) and meta.get("recipient_id"):
            recipient = dict(recipient)
            recipient["id"] = meta["recipient_id"]
            out["recipient"] = recipient
        return out

    def notification_ledger(self, tenant_id=None, status=None,
                            channel=None, recipient=None):
        tid = self._tenant_or_raise(tenant_id)
        deliveries = [self._annotate_delivery(d) for d in
                      self.notifications.ledger(status=status,
                                                channel=channel)]
        if self.multi_tenant:
            deliveries = [d for d in deliveries
                          if d.get("tenant_id") == tid]
        if recipient:
            rid = _notifications.recipient_id(recipient)
            deliveries = [d for d in deliveries
                          if d.get("recipient_id") == rid]
        return deliveries

    def notification_audit(self, tenant_id=None):
        tid = self._tenant_or_raise(tenant_id)
        entries = self.notifications.audit_log()
        if self.multi_tenant:
            allowed = {d["id"] for d in self.notification_ledger(
                tenant_id=tid)}
            entries = [e for e in entries
                       if e.get("delivery_id") in allowed]
        return entries

    def retry_notification(self, delivery_id, tenant_id=None):
        tid = self._tenant_or_raise(tenant_id)
        meta = self._notification_meta.get(str(delivery_id))
        if self.multi_tenant and (meta is None
                                  or meta.get("tenant_id") != tid):
            return None
        try:
            return self._annotate_delivery(
                self.notifications.retry(str(delivery_id)))
        except _notifications.NotificationError:
            return None

    # -- v0.9 realtime / SSE ----------------------------------------------

    def _declared_channels(self):
        channels = []
        for node in getattr(self, "_subscription_nodes", []):
            spec = _realtime.parse_subscription(node)
            if spec["channel"]:
                channels.append(spec)
        return channels

    def publish_event(self, channel, event_type, payload=None,
                      entity=None, operation=None, tenant_id=None):
        """Publish to the broker + bounded replay log; returns event."""
        tid = self._tenant_or_raise(tenant_id)
        body = dict(payload or {})
        if tid:
            body.setdefault("tenant_id", tid)
        with self._event_condition:
            published = self.broker.publish(
                channel, event_type, payload=body, entity=entity,
                operation=operation)
            event = dict(published["event"])
            event["tenant_id"] = tid
            self._replay.append(copy.deepcopy(event))
            self._event_condition.notify_all()
            return copy.deepcopy(event)

    def _publish_operation_event(self, event_type, payload, entity=None,
                                 operation=None, tenant_id=None):
        channels = ["operations"]
        status = payload.get("status") if isinstance(payload, dict) \
            else None
        for spec in self._declared_channels():
            if spec["entity"] and entity and spec["entity"] != entity:
                continue
            if spec["entity"] and not entity:
                continue
            events = spec["events"]
            if events and "*" not in events and not (
                    event_type in events or operation in events
                    or status in events):
                continue
            if spec["channel"] not in channels:
                channels.append(spec["channel"])
        return [self.publish_event(ch, event_type, payload,
                                   entity=entity, operation=operation,
                                   tenant_id=tenant_id)
                for ch in channels]

    def events_since(self, since=0, channel=None, tenant_id=None,
                     limit=None):
        """Replay-log events after ``since`` (tenant/channel filtered)."""
        tid = self._tenant_or_raise(tenant_id)
        try:
            since_id = int(since or 0)
        except (TypeError, ValueError):
            since_id = 0
        with self._lock:
            events = [copy.deepcopy(e) for e in self._replay
                      if e["id"] > since_id
                      and (channel is None or e["channel"] == channel)
                      and (not self.multi_tenant
                           or e.get("tenant_id") == tid)]
        return events[:limit] if limit else events

    def _wait_events(self, since, channel, tenant_id, timeout):
        deadline = _time.monotonic() + max(0.0, timeout)
        with self._event_condition:
            while True:
                events = [copy.deepcopy(e) for e in self._replay
                          if e["id"] > since
                          and (channel is None
                               or e["channel"] == channel)
                          and (not self.multi_tenant
                               or e.get("tenant_id") == tenant_id)]
                if events:
                    return events
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    return []
                self._event_condition.wait(remaining)

    # -- tokens ---------------------------------------------------------

    def issue_token(self, actor, ttl_seconds=86400, tenant_id=None):
        """Mint a token scoped to `actor`; only its hash is stored.

        Raises ValueError for an actor the graph does not declare.
        Local-dev identity only -- see the module docstring.
        """
        if self._actors and actor not in self._actors:
            raise ValueError(
                f"unknown actor {actor!r}; declared: {sorted(self._actors)}")
        tid = self._tenant_or_raise(tenant_id)
        token = "whole_" + secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        expires = None if ttl_seconds is None else _time.time() + ttl_seconds
        with self._lock:
            self._check_open()
            self._db.execute(
                "INSERT INTO tokens (actor, token_hash, created_at,"
                " expires_at, revoked, tenant_id)"
                " VALUES (?, ?, ?, ?, 0, ?)",
                (actor, digest, _now(), expires, tid))
            self._db.commit()
        return token

    def revoke_token(self, token):
        """Revoke one token immediately; True if it was live."""
        if not token:
            return False
        digest = hashlib.sha256(str(token).encode()).hexdigest()
        with self._lock:
            self._check_open()
            cur = self._db.execute(
                "UPDATE tokens SET revoked = 1 WHERE token_hash = ?"
                " AND revoked = 0", (digest,))
            self._db.commit()
            return cur.rowcount > 0

    def revoke_actor_tokens(self, actor, tenant_id=None):
        """Revoke every live token for an actor; returns the count.
        Tenant-scoped in multi-tenant mode."""
        tid = self._tenant_or_raise(tenant_id)
        with self._lock:
            self._check_open()
            if self.multi_tenant:
                cur = self._db.execute(
                    "UPDATE tokens SET revoked = 1 WHERE actor = ?"
                    " AND revoked = 0 AND tenant_id IS ?",
                    (actor, tid))
            else:
                cur = self._db.execute(
                    "UPDATE tokens SET revoked = 1 WHERE actor = ?"
                    " AND revoked = 0", (actor,))
            self._db.commit()
            return cur.rowcount

    def _token_valid(self, actor, token, tenant_id=None):
        if not token:
            return False
        digest = hashlib.sha256(str(token).encode()).hexdigest()
        with self._lock:
            row = self._db.execute(
                "SELECT expires_at, revoked, tenant_id FROM tokens"
                " WHERE actor = ? AND token_hash = ?",
                (actor, digest)).fetchone()
        if row is not None and self.multi_tenant \
                and row["tenant_id"] != tenant_id:
            return False
        if row is None or row["revoked"]:
            return False
        return row["expires_at"] is None or _time.time() < row["expires_at"]

    # -- per-person identity (v0.6) --------------------------------------
    # Coordinator API: trusted local code, like issue_token(). Root
    # grants / role assignment / session issuing assert authority the
    # caller must gate; over HTTP they need the identity admin token.
    # Everything here persists in the identity_* tables and takes
    # effect on the next call (revocation included).

    _RUNTIME_PRODUCT = object()   # sentinel: scope to this product

    def create_person(self, display_name, person_id=None, email=None,
                      attributes=None):
        with self._lock:
            self._check_open()
            return self.identity.create_person(
                display_name, person_id=person_id, email=email,
                attributes=attributes)

    def disable_person(self, person_id):
        """Disable a person and revoke all their person sessions."""
        with self._lock:
            self._check_open()
            return self.identity.disable_person(person_id)

    def enable_person(self, person_id):
        with self._lock:
            self._check_open()
            return self.identity.enable_person(person_id)

    def assign_person_role(self, person_id, actor_role,
                           product=_RUNTIME_PRODUCT, tenant_id=None,
                           **kw):
        tid = self._tenant_or_raise(tenant_id)
        if product is self._RUNTIME_PRODUCT:
            product = self._scoped_product(tid)
        if product in (self._product, self._scoped_product(tid)) \
                and self._actors and actor_role not in self._actors:
            raise ValueError(
                f"unknown actor {actor_role!r}; declared: "
                f"{sorted(self._actors)}")
        with self._lock:
            self._check_open()
            return self.identity.assign_role(person_id, product,
                                             actor_role, **kw)

    def revoke_person_role(self, person_id, actor_role,
                           product=_RUNTIME_PRODUCT, tenant_id=None):
        tid = self._tenant_or_raise(tenant_id)
        if product is self._RUNTIME_PRODUCT:
            product = self._scoped_product(tid)
        with self._lock:
            self._check_open()
            return self.identity.revoke_role(
                person_id=person_id, product=product,
                actor_role=actor_role)

    def person_roles(self, person_id, tenant_id=None):
        tid = self._tenant_or_raise(tenant_id)
        return self.identity.roles_for(person_id,
                                       self._scoped_product(tid))

    def _validate_grant_scope(self, operation, entity):
        if operation != "*" and self._operations \
                and operation not in self._operations:
            raise ValueError(
                f"unknown operation {operation!r}; declared: "
                f"{sorted(self._operations)} (or '*' for a root grant)")
        if entity not in (None, "*") and self._entities \
                and entity not in self._entities:
            raise ValueError(
                f"unknown entity {entity!r}; declared: "
                f"{sorted(self._entities)}")

    @staticmethod
    def _norm_currency(currency):
        return currency.strip().upper() \
            if isinstance(currency, str) and currency.strip() else currency

    def grant_capability(self, person_id, operation, entity=None,
                         product=_RUNTIME_PRODUCT, max_amount_minor=None,
                         currency=None, ttl_seconds=None, expires_at=None,
                         granted_by=None, delegable=False,
                         tenant_id=None):
        """Root capability grant (or subset-checked delegation when
        ``granted_by`` names a person). Defaults to this product
        (tenant-scoped product encoding in multi-tenant mode)."""
        tid = self._tenant_or_raise(tenant_id)
        self._validate_grant_scope(operation, entity)
        if product is self._RUNTIME_PRODUCT:
            product = self._scoped_product(tid)
        with self._lock:
            self._check_open()
            return self.identity.grant_capability(
                person_id=person_id, operation=operation, entity=entity,
                product=product, max_amount_minor=max_amount_minor,
                currency=self._norm_currency(currency),
                ttl_seconds=ttl_seconds, expires_at=expires_at,
                granted_by=granted_by, delegable=delegable)

    def delegate_capability(self, grantor_id, grantee_id, operation,
                            entity=None, product=None,
                            max_amount_minor=None, currency=None,
                            ttl_seconds=None, expires_at=None,
                            delegable=False, parent_grant_id=None,
                            tenant_id=None):
        """Delegate a subset of the grantor's own capability; anything
        wider is refused (``delegation_exceeds_scope``). Unspecified
        dimensions inherit the parent grant's, never widen."""
        tid = self._tenant_or_raise(tenant_id)
        if product is None and tid:
            product = self._scoped_product(tid)
        self._validate_grant_scope(operation, entity)
        with self._lock:
            self._check_open()
            return self.identity.delegate(
                grantor_id=grantor_id, grantee_id=grantee_id,
                operation=operation, entity=entity, product=product,
                max_amount_minor=max_amount_minor,
                currency=self._norm_currency(currency),
                ttl_seconds=ttl_seconds, expires_at=expires_at,
                delegable=delegable, parent_grant_id=parent_grant_id)

    def revoke_capability_grant(self, grant_id, revoked_by=None,
                                reason=None, tenant_id=None):
        """Revoke a grant, cascading to delegated descendants.
        Returns the revoked grant ids. A grant belonging to another
        tenant is indistinguishable from a missing one ([])."""
        tid = self._tenant_or_raise(tenant_id)
        if self.multi_tenant:
            grant = self.identity.get_grant(grant_id)
            if grant is None or grant.get("product") != \
                    self._scoped_product(tid):
                return []
        with self._lock:
            self._check_open()
            return self.identity.revoke_grant(
                grant_id, revoked_by=revoked_by, reason=reason)

    def capability_grants(self, person_id, live_only=False,
                          tenant_id=None):
        tid = self._tenant_or_raise(tenant_id)
        grants = self.identity.grants_for(person_id,
                                          live_only=live_only)
        if self.multi_tenant:
            grants = [g for g in grants if g.get("product")
                      == self._scoped_product(tid)]
        return grants

    def issue_person_token(self, person_id, ttl_seconds=86400,
                           auth_method="person_token", tenant_id=None):
        """Mint a person session token (distinct from actor tokens).
        Returns the session dict including the token, shown once.
        With ``tenant_id`` the session is bound to that tenant: using
        it under another tenant is refused as an invalid token."""
        tid = self._tenant_or_raise(tenant_id)
        with self._lock:
            self._check_open()
            session = self.identity.issue_person_session(
                person_id, ttl_seconds=ttl_seconds,
                auth_method=auth_method)
            if tid:
                self._db.execute(
                    "INSERT OR REPLACE INTO person_session_tenants"
                    " (session_id, tenant_id) VALUES (?, ?)",
                    (session["session_id"], tid))
                self._db.commit()
                session["tenant_id"] = tid
            return session

    def authenticate_person_token(self, token, tenant_id=None):
        """Session dict for a valid person token; IdentityError with a
        distinct code for forged/expired/revoked tokens. A
        tenant-bound session presented under another tenant is
        refused as invalid (no cross-tenant existence leak)."""
        tid = self._tenant_or_raise(tenant_id)
        session = self.identity.authenticate_person_session(token)
        bound = self._session_tenant(session["session_id"])
        if bound is not None and self.multi_tenant and bound != tid:
            raise _identity.IdentityError(
                "person_token_invalid",
                "person token is not recognised")
        if bound:
            session["tenant_id"] = bound
        return session

    def _session_tenant(self, session_id):
        with self._lock:
            row = self._db.execute(
                "SELECT tenant_id FROM person_session_tenants"
                " WHERE session_id = ?", (session_id,)).fetchone()
        return row[0] if row else None

    def revoke_person_token(self, token=None, session_id=None):
        with self._lock:
            self._check_open()
            return self.identity.revoke_person_session(
                token=token, session_id=session_id)

    def revoke_person_tokens(self, person_id):
        with self._lock:
            self._check_open()
            return self.identity.revoke_person_sessions(person_id)

    def share_record(self, entity, record_id, owner_id, grantee_id,
                     access="read", ttl_seconds=None, expires_at=None,
                     tenant_id=None):
        """Share one record; only its owner may share it. A read share
        never implies write. Another tenant's record is
        indistinguishable from a missing one."""
        tid = self._tenant_or_raise(tenant_id)
        with self._lock:
            self._check_open()
            record = self._get_record_row(entity, record_id, tid)
            if record is None:
                raise _identity.IdentityError(
                    "record_unknown",
                    f"no {entity} record {record_id!r}",
                    entity=entity, record_id=record_id)
            return self.identity.share_record(
                record, entity=entity, owner_id=owner_id,
                grantee_id=grantee_id, access=access,
                ttl_seconds=ttl_seconds, expires_at=expires_at)

    def revoke_share(self, share_id, tenant_id=None):
        tid = self._tenant_or_raise(tenant_id)
        if self.multi_tenant:
            share = self.identity.get_share(share_id)
            if share is None or self._get_record_row(
                    share.get("entity"), share.get("record_id"),
                    tid) is None:
                return False
        with self._lock:
            self._check_open()
            return self.identity.revoke_share(share_id)

    def _get_record_row(self, entity, record_id, tenant_id=None):
        row = self._db.execute(
            "SELECT * FROM records WHERE entity = ? AND id = ?",
            (entity, record_id)).fetchone()
        if row is None:
            return None
        record = self._record_dict(row)
        if not self._tenant_matches(
                record["data"].get("tenant_id"), tenant_id):
            return None
        return record

    def _resolve_person(self, person_token, tenant_id=None):
        """(person_ctx_or_None, error_result_or_None) for a call.

        No token + identity not required -> (None, None): legacy flow.
        A presented token is always validated (forged/expired/revoked
        is a 401 even in legacy mode); a missing token when identity
        is required is a 401.
        """
        if not person_token:
            if self.require_identity:
                result = _error(
                    401, "person_token_required",
                    "this runtime requires a person session token "
                    "(X-Person-Token header); actor-role tokens do not "
                    "identify a person")
                result["identity"] = {
                    "person_id": None, "product": self._product,
                    "auth_method": "person_token",
                    "auth_error": "person_token_required"}
                return None, result
            return None, None
        try:
            session = self.identity.authenticate_person_session(
                person_token)
        except _identity.IdentityError as exc:
            result = _error(401, exc.code, str(exc))
            result["identity"] = {
                "person_id": exc.details.get("person_id"),
                "product": self._product,
                "auth_method": "person_token", "auth_error": exc.code}
            return None, result
        bound = self._session_tenant(session["session_id"])
        if bound is not None and self.multi_tenant \
                and bound != tenant_id:
            result = _error(401, "person_token_invalid",
                            "person token is not recognised")
            result["identity"] = {
                "person_id": None, "product": self._product,
                "auth_method": "person_token",
                "auth_error": "person_token_invalid"}
            return None, result
        ctx = {"person_id": session["person_id"],
               "session_id": session["session_id"],
               "auth_method": session.get("auth_method")
               or "person_token",
               "tenant_id": tenant_id,
               "roles": self.identity.roles_for(
                   session["person_id"],
                   self._scoped_product(tenant_id))}
        return ctx, None

    def _stamp_result(self, result, person_ctx, held_role=None,
                      grant_ids=(), effective_actor=None):
        """Stamp a result/audit event with the person identity."""
        if not person_ctx:
            return result
        try:
            stamped = self.identity.stamp_event(
                result, person_id=person_ctx["person_id"],
                product=self._product, actor_role=held_role,
                grant_id=grant_ids[0] if grant_ids else None,
                auth_method=person_ctx["auth_method"])
        except _identity.IdentityError:
            # Denial paths (no held role / grant not live): stamp the
            # authenticated person plainly rather than dropping audit
            # identity.
            stamped = dict(result)
            stamped["identity"] = {
                "person_id": person_ctx["person_id"],
                "product": self._product, "actor_role": held_role,
                "grant_id": grant_ids[0] if grant_ids else None,
                "auth_method": person_ctx["auth_method"],
                "stamped_at": self._clock()}
        stamped["identity"]["effective_actor"] = effective_actor
        stamped["identity"]["grant_ids"] = list(grant_ids)
        if person_ctx.get("tenant_id"):
            stamped["identity"]["tenant_id"] = person_ctx["tenant_id"]
            stamped.setdefault("tenant_id", person_ctx["tenant_id"])
        return stamped

    @staticmethod
    def _identity_amount(inputs):
        """(amount_minor_or_None, error_result_or_None).

        ``amount_minor`` wins; otherwise amount/price/total/cost read
        as minor units (the consent scale), fractional values rounded
        up so a cap cannot be slipped by a fraction.
        """
        if inputs.get("amount_minor") is not None:
            value = inputs["amount_minor"]
            if isinstance(value, bool) or not isinstance(value, int) \
                    or value < 0:
                return None, _error(
                    422, "invalid_amount",
                    "amount_minor must be a non-negative integer of "
                    "minor units")
            return value, None
        for key in _AMOUNT_KEYS:
            if key in inputs and inputs[key] not in (None, ""):
                number = _number(inputs[key])
                if number is None:
                    continue
                if number < 0:
                    return None, _error(
                        422, "invalid_amount",
                        f"{key} must not be negative")
                return int(math.ceil(number)), None
        return None, None

    @staticmethod
    def _override_roles_for(config, entity):
        if isinstance(config, dict):
            roles = list(config.get("*", ())) + \
                list(config.get(entity, ()))
            return tuple(dict.fromkeys(roles))
        return tuple(config or ())

    def _person_can_read(self, person_id, record, tenant_id=None):
        if record.get("entity") in self.shared_read_entities:
            person = self.identity.get_person(person_id)
            return bool(person and person["status"] == "active")
        return self.identity.can_read(
            person_id, record, entity=record.get("entity"),
            product=self._scoped_product(tenant_id),
            override_roles=self._override_roles_for(
                self.read_override_roles, record.get("entity")))

    def _person_can_write(self, person_id, entity, record_id, data,
                          tenant_id=None):
        if entity in self.shared_write_entities:
            person = self.identity.get_person(person_id)
            return bool(person and person["status"] == "active")
        record = {"id": record_id, "entity": entity, "data": data}
        return self.identity.can_write(
            person_id, record, entity=entity,
            product=self._scoped_product(tenant_id),
            write_override_roles=self._override_roles_for(
                self.write_override_roles, entity))

    # -- consent --------------------------------------------------------

    def grant_consent(self, actor, scope, limits=None, person_id=None,
                      tenant_id=None):
        """Record an active consent grant; returns the grant dict.

        ``scope`` names an operation, a consent node, or a consent
        node's ``scope:`` value. ``limits`` is a dict that may carry
        ``max_amount`` / ``max_uses`` (a bare number means max_amount).
        In identity mode consent is person-bound: pass ``person_id``
        (the HTTP endpoint binds the authenticated person); an
        actor-wide grant with no person does not satisfy a
        person-authenticated call.
        """
        tid = self._tenant_or_raise(tenant_id)
        if isinstance(limits, (int, float)) and not isinstance(limits, bool):
            limits = {"max_amount": limits}
        limits = dict(limits or {})
        with self._lock:
            self._check_open()
            cur = self._db.execute(
                "INSERT INTO consents (actor, scope, limits_json, revoked,"
                " person_id, tenant_id) VALUES (?, ?, ?, 0, ?, ?)",
                (actor, str(scope), json.dumps(limits), person_id, tid))
            self._db.commit()
            consent_id = cur.lastrowid
        result = {"ok": True, "id": consent_id,
                  "consent_id": consent_id, "actor": actor,
                  "scope": str(scope), "limits": limits,
                  "person_id": person_id, "revoked": False}
        if tid:
            result["tenant_id"] = tid
        return result

    def revoke_consent(self, consent_id, tenant_id=None):
        """Revoke a grant by id; revoked grants block execution.
        Another tenant's grant is indistinguishable from missing."""
        tid = self._tenant_or_raise(tenant_id)
        with self._lock:
            self._check_open()
            if self.multi_tenant:
                cur = self._db.execute(
                    "UPDATE consents SET revoked = 1 WHERE id = ?"
                    " AND tenant_id IS ?", (consent_id, tid))
            else:
                cur = self._db.execute(
                    "UPDATE consents SET revoked = 1 WHERE id = ?",
                    (consent_id,))
            self._db.commit()
            found = cur.rowcount > 0
        return {"ok": found, "id": consent_id, "revoked": found}

    def _consents_covering(self, op):
        """Consent nodes that gate this operation (see module docstring)."""
        covering = []
        op_consent = op["fields"].get("consent") or \
            op["fields"].get("consent_scope")
        for node in self._consent_nodes:
            f = node["fields"]
            listed = (_as_list(f.get("operations")) +
                      _as_list(f.get("operation")) +
                      _as_list(f.get("scope")) +
                      _as_list(f.get("scopes")))
            if (op["name"] in listed
                    or node["name"] in (op["name"], op["name"] + "Consent",
                                        "Consent" + op["name"])
                    or (op_consent and str(op_consent) in
                        (node["name"], str(f.get("scope"))))):
                covering.append(node)
        if op_consent and not covering:
            # Operation declares a consent the graph has no node for:
            # still gate it, under a synthetic node named by the field.
            covering.append({"name": str(op_consent), "kind": "consent",
                             "fields": {"scope": str(op_consent)}})
        return covering

    def _check_consent(self, op, actor, inputs, consent_ref,
                       person_id=None, tenant_id=None):
        """None if consent is satisfied/not required, else error result."""
        covering = self._consents_covering(op)
        if not covering:
            return None
        accepted_scopes = {op["name"]}
        node_ceiling = None
        for node in covering:
            accepted_scopes.add(node["name"])
            accepted_scopes.update(str(s) for s in
                                   _as_list(node["fields"].get("scope")))
            ceiling = _number(node["fields"].get("max_amount"))
            if ceiling is not None:
                node_ceiling = ceiling if node_ceiling is None \
                    else min(node_ceiling, ceiling)

        with self._lock:
            if person_id is not None:
                rows = self._db.execute(
                    "SELECT * FROM consents WHERE actor = ?"
                    " AND person_id = ? AND revoked = 0 ORDER BY id",
                    (actor, person_id)).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT * FROM consents WHERE actor = ?"
                    " AND revoked = 0 ORDER BY id", (actor,)).fetchall()
        grants = [r for r in rows if r["scope"] in accepted_scopes
                  and self._tenant_matches(r["tenant_id"], tenant_id)]
        if isinstance(consent_ref, dict):
            consent_ref = consent_ref.get("id", consent_ref.get("consent_id"))
        if isinstance(consent_ref, (int, str)) and str(consent_ref).isdigit():
            grants = [g for g in grants if g["id"] == int(consent_ref)] or grants
        if not grants:
            return _error(
                403, "consent_required",
                f"operation {op['name']} requires an active consent grant "
                f"for actor {actor} (scope one of {sorted(accepted_scopes)}); "
                f"grant one with grant_consent() / POST /api/consents",
                operation=op["name"], actor=actor,
                scopes=sorted(accepted_scopes))

        amount = next((_number(inputs[k]) for k in _AMOUNT_KEYS
                       if k in inputs and _number(inputs[k]) is not None),
                      None)
        # A grant satisfies the call if any active grant's limits allow it.
        limit_errors = []
        for grant in grants:
            limits = json.loads(grant["limits_json"] or "{}")
            max_amount = _number(limits.get("max_amount"))
            if node_ceiling is not None:
                max_amount = node_ceiling if max_amount is None \
                    else min(max_amount, node_ceiling)
            if amount is not None and max_amount is not None \
                    and amount > max_amount:
                limit_errors.append(
                    f"amount {amount:g} exceeds consent max_amount "
                    f"{max_amount:g}")
                continue
            max_uses = limits.get("max_uses")
            if isinstance(max_uses, int) and not isinstance(max_uses, bool):
                with self._lock:
                    if self.multi_tenant:
                        used = self._db.execute(
                            "SELECT COUNT(*) AS c FROM events"
                            " WHERE actor = ? AND operation = ?"
                            " AND tenant_id IS ?"
                            " AND json_extract(result_json, '$.ok') = 1",
                            (actor, op["name"],
                             tenant_id)).fetchone()["c"]
                    else:
                        used = self._db.execute(
                            "SELECT COUNT(*) AS c FROM events"
                            " WHERE actor = ? AND operation = ?"
                            " AND json_extract(result_json, '$.ok') = 1",
                            (actor, op["name"])).fetchone()["c"]
                if used >= max_uses:
                    limit_errors.append(
                        f"consent max_uses {max_uses} already reached")
                    continue
            return None
        return _error(403, "consent_limit_exceeded",
                      "; ".join(limit_errors) or "consent limits exceeded",
                      operation=op["name"], actor=actor)

    # -- records --------------------------------------------------------

    def list_records(self, entity=None, person_token=None,
                     tenant_id=None):
        """Records (oldest first), optionally filtered to one entity.

        Each record: ``{id, entity, created_at, status, data}`` where
        ``data`` holds the stored inputs plus ``status``. An unknown
        entity simply has no records.

        With a person token (or ``require_identity``), only records the
        person may read are returned -- owned, shared, or via a read
        override role; ownerless records fail closed. An invalid or
        missing (when required) token raises ``IdentityError``.
        Without identity, the legacy unfiltered list is returned.
        """
        tid = self._tenant_or_raise(tenant_id)
        with self._lock:
            self._check_open()
            ctx, error = self._resolve_person(person_token, tid)
            if error is not None:
                raise _identity.IdentityError(
                    error["error"]["code"], error["error"]["message"])
            if entity is None:
                rows = self._db.execute(
                    "SELECT * FROM records ORDER BY id").fetchall()
            else:
                rows = self._db.execute(
                    "SELECT * FROM records WHERE entity = ? ORDER BY id",
                    (entity,)).fetchall()
            records = [self._record_dict(r) for r in rows]
            if self.multi_tenant:
                records = [r for r in records if self._tenant_matches(
                    r["data"].get("tenant_id"), tid)]
            if ctx is not None:
                records = [r for r in records
                           if self._person_can_read(ctx["person_id"], r,
                                                    tid)]
                records = [self._filter_fields(ctx["person_id"], r, tid)
                           for r in records]
            return records

    def get_record(self, entity, record_id, person_token=None,
                   tenant_id=None):
        """One record, or None. In identity mode a record the person
        may not read is indistinguishable from a missing one."""
        tid = self._tenant_or_raise(tenant_id)
        with self._lock:
            self._check_open()
            ctx, error = self._resolve_person(person_token, tid)
            if error is not None:
                raise _identity.IdentityError(
                    error["error"]["code"], error["error"]["message"])
            record = self._get_record_row(entity, record_id, tid)
            if record is None:
                return None
            if ctx is not None and not self._person_can_read(
                    ctx["person_id"], record, tid):
                return None
            if ctx is not None:
                record = self._filter_fields(ctx["person_id"], record,
                                             tid)
            return record

    @staticmethod
    def _record_dict(row):
        data = json.loads(row["data_json"])
        record = {"id": row["id"], "entity": row["entity"],
                  "created_at": row["created_at"],
                  "status": data.get("status"), "data": data}
        if data.get("tenant_id") is not None:
            record["tenant_id"] = data["tenant_id"]
        return record

    def _filter_fields(self, person_id, record, tenant_id=None):
        entity_node = self._entities.get(record.get("entity"))
        if entity_node is None:
            return record
        try:
            return self.identity.filter_fields_for(
                person_id, record, entity_node,
                entity=record.get("entity"),
                product=self._scoped_product(tenant_id),
                override_roles=self._override_roles_for(
                    self.read_override_roles, record.get("entity")))
        except Exception:
            return record

    def evaluate_view(self, view_name, params=None, person_token=None,
                      tenant_id=None):
        """Rows for a declared view over stored records (v0.7).

        Identity-filtered like record reads; field privacy applied to
        source records before aggregation so private values cannot leak
        through a view."""
        views = {v["name"]: v for v in
                 _query.constructs_from_graph(self.graph)["views"]}
        view = views.get(view_name)
        if view is None:
            snake = {re.sub(r"(?<!^)(?=[A-Z])", "_", n).lower(): n
                     for n in views}
            view = views.get(snake.get(str(view_name).lower(), ""))
        if view is None:
            return None
        records = self.list_records(view.get("entity"),
                                    person_token=person_token,
                                    tenant_id=tenant_id)
        flat = []
        for r in records:
            row = dict(r.get("data") or {})
            row.setdefault("id", r.get("id"))
            row.setdefault("_id", r.get("id"))
            flat.append(row)
        return _query.evaluate_view_result(view, flat, params or {})

    def _find_record(self, entity, inputs, person_id=None,
                     tenant_id=None):
        """Latest record of `entity` identifiable from `inputs`, or None.

        Identifiable means an input value equals a record id, or equals
        a stored field value. No identifier -> None (never guess).
        In identity mode an explicit id match is returned as-is (the
        write check then denies cross-owner access, never silently
        retargets); a field-value match prefers a record the person
        may write, so a heuristic match cannot land on someone else's
        record when the person's own also matches.
        """
        rows = list(reversed(self._entity_rows(entity, tenant_id)))
        if not rows:
            return None
        values = [v for v in inputs.values() if v not in (None, "")]
        for v in values:  # exact id match wins
            for row in rows:
                if str(v) == str(row["id"]):
                    return row
        matches = []
        for row in rows:  # else latest record sharing a field value
            data = json.loads(row["data_json"])
            if any(str(v) == str(data.get(k)) for k, v in inputs.items()
                   if k in data and v not in (None, "")):
                matches.append((row, data))
        if not matches:
            return None
        if person_id is not None:
            for row, data in matches:
                if self._person_can_write(person_id, entity,
                                          row["id"], data, tenant_id):
                    return row
        return matches[0][0]

    def _foreign_target_exists(self, entity, inputs, tenant_id):
        """True if inputs identify a record only in another tenant.
        Used solely to shape the refusal as 404 record_not_found --
        the message never confirms the other tenant's record."""
        if not self.multi_tenant:
            return False
        rows = self._db.execute(
            "SELECT * FROM records WHERE entity = ?", (entity,)).fetchall()
        for row in rows:
            data = json.loads(row["data_json"])
            if self._tenant_matches(data.get("tenant_id"), tenant_id):
                continue
            for k, v in inputs.items():
                if v in (None, ""):
                    continue
                if str(v) == str(row["id"]) or (
                        k in data and str(v) == str(data.get(k))):
                    return True
        return False

    def _find_mutation_target(self, entity, inputs, exclude=(),
                              person_id=None, tenant_id=None):
        """Record a mutation clause acts on: the input named after the
        entity (product -> Product) first, then inputs matching a
        declared field, then any id match. Never the amount input.
        Identity mode: explicit ids are honoured (write check denies
        cross-owner), field matches prefer writable records."""
        rows = list(reversed(self._entity_rows(entity, tenant_id)))
        if not rows:
            return None
        fields = _typed.field_names(self._entities[entity])
        ordered = []
        named = entity.lower()
        if inputs.get(named) not in (None, ""):
            ordered.append(inputs[named])
        ordered += [v for k, v in inputs.items()
                    if k in fields and k not in exclude
                    and v not in (None, "")]
        ordered += [v for k, v in inputs.items()
                    if k not in exclude and v not in (None, "")]
        for value in ordered:
            for row in rows:
                if str(value) == str(row["id"]):
                    return row
            matches = []
            for row in rows:
                data = json.loads(row["data_json"])
                if any(str(value) == str(data.get(k)) for k in fields):
                    matches.append((row, data))
            if matches:
                if person_id is not None:
                    for row, data in matches:
                        if self._person_can_write(person_id, entity,
                                                  row["id"], data,
                                                  tenant_id):
                            return row
                return matches[0][0]
        return None

    def _apply_effect(self, op, inputs, person_id=None,
                      tenant_id=None):
        """Apply every effect clause atomically.

        Returns (record_dict_or_None, note, error_result_or_None).
        All clauses are planned and invariant-checked against the
        would-be state before any write, so a rejected multi-effect
        operation (oversell, duplicate sku, overlapping slot) leaves
        the store exactly as it was.
        """
        effect = str(op["fields"].get("effect", ""))
        # v0.4 explicit targeting: `... where field = value` per
        # ;-separated clause; conditions apply to mutation/move clauses.
        where_conditions = []
        cleaned_segments = []
        for segment in effect.split(";"):
            clean, conditions = _depth.strip_where(segment)
            cleaned_segments.append(clean)
            where_conditions.extend(conditions)
        clauses = _typed.parse_effects("; ".join(cleaned_segments),
                                       list(self._entities))
        # rc5 money rules: preflight against the pre-operation store
        # (tenant-scoped) before any clause runs, so a refused ledger
        # entry / escrow release / split / rotation payout / service
        # without deposit writes nothing. Computed split parts are
        # injected into inputs so the created record (and audit)
        # carries the exact allocation.
        if _money.has_money_rules(op):
            records_by_entity = {}
            for entity_name in self._entities:
                rows = []
                for row in self._entity_rows(entity_name, tenant_id):
                    data = json.loads(row["data_json"])
                    data["_id"] = row["id"]
                    rows.append(data)
                records_by_entity[entity_name] = rows
            violations, computed = _money.enforce_money(
                op, inputs, records_by_entity,
                context={"person_id": person_id})
            if violations:
                v = violations[0]
                return None, "", _error(
                    409, "money_rule_violation",
                    f"operation {op['name']} refused: {v['message']}. "
                    f"{op['fields'].get('failure', '')}",
                    operation=op["name"], invariant=v,
                    violations=violations)
            inputs.update(computed)
        if not clauses:
            return None, "event recorded only", None
        known_refs = list(self._entities) + list(self._actors)
        # planned[entity] = {id: data} working copies + created list
        planned = {}
        created = []      # (entity, data)
        notes = []
        primary = None    # (entity, data, row_id_or_None)

        def working(entity):
            if entity not in planned:
                rows = self._entity_rows(entity, tenant_id)
                planned[entity] = {r["id"]: json.loads(r["data_json"])
                                   for r in rows}
            return planned[entity]

        def existing(entity):
            rows = list(working(entity).values())
            rows += [data for name, data in created if name == entity]
            return rows

        def where_row(entity):
            rows = self._entity_rows(entity, tenant_id)
            records = [{"id": r["id"],
                        "data": working(entity).get(
                            r["id"], json.loads(r["data_json"]))}
                       for r in rows]
            try:
                match = _depth.select_target(records, where_conditions,
                                             inputs)
            except ValueError as exc:
                return None, _error(
                    422, "validation_failed",
                    f"operation {op['name']}: {exc}",
                    operation=op["name"])
            if match is None:
                return None, None
            return next(r for r in rows if r["id"] == match["id"]), None

        def depth_error(node, candidate, others, from_status=None):
            violations = _depth.check_depth_invariants(
                node, candidate, others, from_status=from_status)
            violations = violations + _query.enforce_composite(
                node, candidate, others)
            if not violations:
                return None
            v = violations[0]
            return _error(
                409, "invariant_violation",
                f"operation {op['name']} refused: {v['message']}. "
                f"{op['fields'].get('failure', '')}",
                operation=op["name"], invariant=v)

        def write_denied(entity, row):
            """403 result if the person may not write this record
            (identity mode), else None. Ownerless fails closed; a
            read share never implies write."""
            if person_id is None \
                    or entity in self.shared_write_entities:
                return None
            data = working(entity)[row["id"]]
            try:
                self.identity.assert_can_write(
                    person_id,
                    {"id": row["id"], "entity": entity, "data": data},
                    entity=entity,
                    product=self._scoped_product(tenant_id),
                    write_override_roles=self._override_roles_for(
                        self.write_override_roles, entity))
            except _identity.IdentityError as exc:
                return _error(
                    403, "record_access_denied",
                    f"operation {op['name']} refused: person "
                    f"{person_id!r} may not write {entity} record "
                    f"{row['id']} ({exc.details.get('reason')}); "
                    "ownership, a write share, or a write-override "
                    "role is required",
                    operation=op["name"], entity=entity,
                    record_id=row["id"],
                    reason=exc.details.get("reason"))
            return None

        for clause in clauses:
            verb, entity = clause["verb"], clause["entity"]
            node = self._entities[entity]
            lifecycle = _as_list(node["fields"].get("lifecycle"))
            if verb == "create":
                if clause["initial_status"]:
                    status = clause["initial_status"]
                elif len(lifecycle) >= 2:
                    status = lifecycle[1]
                elif lifecycle:
                    status = lifecycle[0]
                else:
                    status = "created"
                data = dict(inputs)
                data["status"] = status
                if self.multi_tenant:
                    # Tenant is the resolved context; an input
                    # tenant_id is never trusted (spoofing).
                    if tenant_id:
                        data["tenant_id"] = tenant_id
                    else:
                        data.pop("tenant_id", None)
                if person_id is not None:
                    # Owner is the authenticated person; an input
                    # owner_id is never trusted (spoofing).
                    data["owner_id"] = person_id
                violation = _typed.check_invariants(
                    node, data, existing(entity), known_refs)
                if violation:
                    return None, "", _error(
                        409, "invariant_violation",
                        f"operation {op['name']} refused: "
                        f"{violation['message']}. {op['fields'].get('failure', '')}",
                        operation=op["name"], invariant=violation)
                derr = depth_error(node, data, existing(entity))
                if derr:
                    return None, "", derr
                created.append((entity, data))
                primary = (entity, data, None)
                notes.append(f"created {entity} ({status})")
            elif verb in ("move", "mark", "cancel"):
                if where_conditions:
                    row, werr = where_row(entity)
                    if werr:
                        return None, "", werr
                else:
                    row = self._find_record(entity, inputs,
                                            person_id=person_id,
                                            tenant_id=tenant_id)
                if row is not None:
                    denied = write_denied(entity, row)
                    if denied is not None:
                        return None, "", denied
                if row is None:
                    if self._foreign_target_exists(entity, inputs,
                                                   tenant_id):
                        return None, "", _error(
                            404, "record_not_found",
                            f"no {entity} record matches the given "
                            "inputs", operation=op["name"],
                            entity=entity)
                    if len(clauses) == 1:
                        return None, (f"no identifiable {entity} record; "
                                      "event recorded only"), None
                    return None, "", _error(
                        422, "validation_failed",
                        f"operation {op['name']}: no identifiable "
                        f"{entity} record to {verb}",
                        operation=op["name"])
                data = working(entity)[row["id"]]
                state = clause["to_state"]
                if self.multi_tenant and state == "tenant_id":
                    return None, "", _error(
                        404, "record_not_found",
                        f"no {entity} record matches the given inputs",
                        operation=op["name"], entity=entity)
                if person_id is not None and state == "owner_id":
                    return None, "", _error(
                        403, "record_access_denied",
                        f"operation {op['name']} refused: record "
                        "ownership cannot be transferred by an "
                        "operation in identity mode",
                        operation=op["name"], entity=entity,
                        record_id=row["id"], reason="owner_transfer")
                if state in lifecycle or verb in ("move", "cancel"):
                    violation = _depth.check_transition(
                        node, data.get("status"), state)
                    if violation:
                        return None, "", _error(
                            409, "invariant_violation",
                            f"operation {op['name']} refused: "
                            f"{violation['message']}. "
                            f"{op['fields'].get('failure', '')}",
                            operation=op["name"], invariant=violation)
                    data["status"] = state
                else:
                    data[state] = True
                primary = (entity, data, row["id"])
                notes.append(f"{entity} -> {state}")
            else:  # increment / decrement / set / append
                if where_conditions:
                    row, werr = where_row(entity)
                    if werr:
                        return None, "", werr
                else:
                    row = self._find_mutation_target(
                        entity, inputs, exclude=(clause["expr"],),
                        person_id=person_id, tenant_id=tenant_id)
                if row is not None:
                    denied = write_denied(entity, row)
                    if denied is not None:
                        return None, "", denied
                    if person_id is not None \
                            and clause["field"] == "owner_id":
                        return None, "", _error(
                            403, "record_access_denied",
                            f"operation {op['name']} refused: record "
                            "ownership cannot be transferred by an "
                            "operation in identity mode",
                            operation=op["name"], entity=entity,
                            record_id=row["id"], reason="owner_transfer")
                if row is None:
                    if self._foreign_target_exists(entity, inputs,
                                                   tenant_id):
                        return None, "", _error(
                            404, "record_not_found",
                            f"no {entity} record matches the given "
                            "inputs", operation=op["name"],
                            entity=entity)
                    return None, "", _error(
                        422, "validation_failed",
                        f"operation {op['name']}: no identifiable "
                        f"{entity} record to {verb} {clause['field']}",
                        operation=op["name"])
                if self.multi_tenant and clause["field"] == "tenant_id":
                    return None, "", _error(
                        404, "record_not_found",
                        f"no {entity} record matches the given inputs",
                        operation=op["name"], entity=entity)
                data = working(entity)[row["id"]]
                try:
                    new_value = _typed.apply_mutation(clause, data, inputs)
                except ValueError as exc:
                    return None, "", _error(
                        422, "validation_failed",
                        f"operation {op['name']}: {exc}",
                        operation=op["name"])
                field_type = _typed.field_types(node, known_refs).get(
                    clause["field"])
                if field_type:
                    ok, coerced, msg = _typed.validate_value(
                        field_type, new_value, known_refs)
                    if not ok:
                        return None, "", _error(
                            409, "invariant_violation",
                            f"operation {op['name']} refused: "
                            f"{entity}.{clause['field']}: {msg}. "
                            f"{op['fields'].get('failure', '')}",
                            operation=op["name"],
                            invariant={"kind": "nonneg"
                                       if "negative" in msg else "type",
                                       "field": clause["field"],
                                       "message": msg})
                    new_value = coerced
                candidate = dict(data)
                candidate[clause["field"]] = new_value
                others = [d for rid, d in working(entity).items()
                          if rid != row["id"]]
                others += [d for name, d in created if name == entity]
                violation = _typed.check_invariants(
                    node, candidate, others, known_refs)
                if violation:
                    return None, "", _error(
                        409, "invariant_violation",
                        f"operation {op['name']} refused: "
                        f"{violation['message']}. "
                        f"{op['fields'].get('failure', '')}",
                        operation=op["name"], invariant=violation)
                derr = depth_error(node, candidate, others)
                if derr:
                    return None, "", derr
                data[clause["field"]] = new_value
                primary = primary or (entity, data, row["id"])
                notes.append(f"{entity}.{clause['field']} {verb} "
                             f"-> {new_value}")

        # commit: updates first, then inserts (all preflighted above)
        for entity, rows in planned.items():
            for row_id, data in rows.items():
                self._db.execute(
                    "UPDATE records SET data_json = ? WHERE id = ?",
                    (json.dumps(data), row_id))
        created_ids = {}
        for entity, data in created:
            cur = self._db.execute(
                "INSERT INTO records (entity, data_json, created_at)"
                " VALUES (?, ?, ?)",
                (entity, json.dumps(data), _now()))
            created_ids[id(data)] = cur.lastrowid
        record = None
        if primary is not None:
            entity, data, row_id = primary
            record_id = row_id if row_id is not None \
                else created_ids.get(id(data))
            row = self._db.execute("SELECT * FROM records WHERE id = ?",
                                   (record_id,)).fetchone()
            record = self._record_dict(row)
        return record, "; ".join(notes), None

    def _validate_typed_inputs(self, op, inputs):
        """(coerced_inputs, error_result_or_None) for typed inputs.

        Types come from the operation's input declarations, falling
        back to the created entity's field types for same-named inputs.
        Untyped legacy operations validate nothing here.
        """
        known_refs = list(self._entities) + list(self._actors)
        types = dict(_typed.input_types(op, known_refs))
        clauses = _typed.parse_effects(op["fields"].get("effect"),
                                       list(self._entities))
        for clause in clauses:
            if clause["verb"] == "create":
                for name, type_name in _typed.field_types(
                        self._entities[clause["entity"]], known_refs).items():
                    types.setdefault(name, type_name)
        coerced = dict(inputs)
        invalid = []
        for name, type_name in types.items():
            if name not in inputs or inputs[name] in (None, ""):
                continue
            ok, value, msg = _typed.validate_value(type_name, inputs[name],
                                                   known_refs)
            if ok:
                coerced[name] = value
            else:
                invalid.append({"input": name, "type": type_name,
                                "message": msg})
        if invalid:
            detail = "; ".join(f"{i['input']}: {i['message']}" for i in invalid)
            return inputs, _error(
                422, "validation_failed",
                f"operation {op['name']} typed input(s) invalid: {detail}",
                operation=op["name"], invalid=invalid)
        return coerced, None

    # -- audit ----------------------------------------------------------

    def audit_log(self, person_token=None, tenant_id=None):
        """Append-only event log, oldest first (see module docstring).

        Each entry carries ``identity``: the person stamp for
        identity-mode calls (person, product, held role, grant), an
        auth-error stamp for rejected person tokens, or None for
        legacy actor-flow calls. With a person token (or
        ``require_identity``) only that person's events are returned,
        unless they hold a read-override role; an invalid/missing
        token raises ``IdentityError``.
        """
        tid = self._tenant_or_raise(tenant_id)
        with self._lock:
            self._check_open()
            ctx, error = self._resolve_person(person_token, tid)
            if error is not None:
                raise _identity.IdentityError(
                    error["error"]["code"], error["error"]["message"])
            rows = self._db.execute(
                "SELECT * FROM events ORDER BY seq").fetchall()
            entries = []
            for r in rows:
                identity = None
                identity_mac = None
                raw = r["identity_json"] if "identity_json" in r.keys() \
                    else None
                if raw:
                    payload = json.loads(raw)
                    identity = payload.get("identity")
                    identity_mac = payload.get("identity_mac")
                entry_tenant = r["tenant_id"] \
                    if "tenant_id" in r.keys() else None
                idem = r["idempotency_key"]
                prefix = f"tenant:{entry_tenant or ''}:"
                if self.multi_tenant and isinstance(idem, str) \
                        and idem.startswith(prefix):
                    idem = idem[len(prefix):]
                entry = {
                    "seq": r["seq"], "ts": r["ts"], "actor": r["actor"],
                    "operation": r["operation"],
                    "inputs": json.loads(r["inputs_json"]),
                    "result": json.loads(r["result_json"]),
                    "idempotency_key": idem,
                    "identity": identity,
                }
                if entry_tenant is not None:
                    entry["tenant_id"] = entry_tenant
                if identity_mac:
                    entry["identity_mac"] = identity_mac
                entries.append(entry)
            if self.multi_tenant:
                entries = [e for e in entries
                           if e.get("tenant_id") == tid]
            global_overrides = self._override_roles_for(
                self.read_override_roles, None)
            if ctx is not None and not (
                    set(ctx["roles"]) & set(global_overrides)):
                entries = [e for e in entries
                           if (e["identity"] or {}).get("person_id")
                           == ctx["person_id"]]
            return entries

    def telemetry(self):
        """Operation counts + latency vs declared budgets (v0.4)."""
        return self._budgets.snapshot()

    def budget_diagnostics(self):
        """W020 diagnostics for blown declared budgets."""
        return self._budgets.check()

    @staticmethod
    def _redact_audit_inputs(inputs):
        if not isinstance(inputs, dict):
            return inputs
        return {k: ("[redacted]" if re.search(
                    r"(?i)password|secret|token|api[_-]?key", str(k))
                    else v) for k, v in inputs.items()}

    def _append_event(self, actor, operation, inputs, result, key,
                      tenant_id=None):
        identity_payload = None
        if isinstance(result, dict) and result.get("identity") is not None:
            identity_payload = json.dumps(
                {"identity": result["identity"],
                 "identity_mac": result.get("identity_mac")},
                default=str)
        cur = self._db.execute(
            "INSERT INTO events (ts, actor, operation, inputs_json,"
            " result_json, idempotency_key, identity_json, tenant_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_now(), actor, operation, json.dumps(self._redact_audit_inputs(inputs), default=str),
             json.dumps(result, default=str), key, identity_payload,
             tenant_id))
        return cur.lastrowid

    # -- execute --------------------------------------------------------

    def execute(self, operation_name, actor=None, inputs=None, token=None,
                idempotency_key=None, consent=None, person_token=None,
                tenant_id=None, federation_mandate=None):
        """Execute one operation; structured result, never raises for
        domain errors. See the module docstring for the full contract.

        ``actor`` may be omitted when ``person_token`` identifies a
        person holding a suitable role (the effective actor is derived
        from their live roles). A person token passed as ``token`` is
        recognised by its prefix; an actor token passed as
        ``person_token`` is rejected -- the two are not interchangeable.
        """
        inputs = dict(inputs) if isinstance(inputs, dict) else {}
        # Credentials never become record data or audit inputs.
        for reserved in ("person_token", "token",
                         "identity_admin_token"):
            inputs.pop(reserved, None)
        tid, tenant_error = self._resolve_tenant(tenant_id)
        if self.multi_tenant:
            # Tenant context is resolved, never taken from inputs.
            if tid:
                inputs["tenant_id"] = tid
            else:
                inputs.pop("tenant_id", None)
        stored_key = None
        if idempotency_key:
            stored_key = (f"tenant:{tid or ''}:{idempotency_key}"
                          if self.multi_tenant
                          else str(idempotency_key))
        if person_token is None and isinstance(token, str) \
                and token.startswith("whole_person_"):
            person_token, token = token, None
        with self._lock:
            self._check_open()
            if tenant_error is not None:
                tenant_error.setdefault("operation", operation_name)
                tenant_error.setdefault("actor", actor)
                self._append_event(actor, operation_name, inputs,
                                   tenant_error, None)
                self._db.commit()
                return tenant_error
            person_ctx, person_error = self._resolve_person(
                person_token, tid)

            # Idempotent replay: original result, no new record/event.
            # Auth is resolved first, so a forged token cannot replay,
            # and a replay never leaks another person's result.
            if idempotency_key and person_error is None:
                prior = self._db.execute(
                    "SELECT * FROM events WHERE idempotency_key = ?",
                    (stored_key,)).fetchone()
                if prior is not None:
                    prior_identity = None
                    raw = prior["identity_json"] \
                        if "identity_json" in prior.keys() else None
                    if raw:
                        prior_identity = json.loads(raw).get("identity")
                    prior_person = (prior_identity or {}).get("person_id")
                    person_mismatch = person_ctx is not None and \
                        prior_person != person_ctx["person_id"]
                    if prior["operation"] != operation_name or \
                            (actor is not None
                             and prior["actor"] != actor) or \
                            person_mismatch:
                        result = _error(
                            409, "idempotency_conflict",
                            f"idempotency_key {idempotency_key!r} was "
                            "already used for a different operation, "
                            "actor, or person",
                            operation=operation_name, actor=actor)
                        result = self._stamp_result(
                            result, person_ctx, effective_actor=actor)
                        self._stamp_tenant(result, tid)
                        self._append_event(actor, operation_name, inputs,
                                           result, None, tid)
                        self._db.commit()
                        return result
                    replay = json.loads(prior["result_json"])
                    replay["replayed"] = True
                    return replay

            _started = _time.perf_counter()
            result = self._execute_inner(
                operation_name, actor, inputs, token, consent,
                idempotency_key, person_ctx=person_ctx,
                person_error=person_error, tenant_id=tid,
                federation_mandate=federation_mandate)
            self._stamp_tenant(result, tid)
            audit_before = result.pop("_audit_before", [])
            audit_after = result.pop("_audit_after", [])
            self._budgets.record(
                operation_name,
                latency_ms=(_time.perf_counter() - _started) * 1000)
            blown = self._budgets.check()
            if blown:
                result.setdefault("budget_diagnostics", blown)
            # Only successes claim the idempotency key; a denied attempt
            # is audited but a fixed retry with the same key still runs.
            key = stored_key if (idempotency_key
                                 and result.get("ok")) else None
            event_actor = result.get("actor") or (
                result.get("identity") or {}).get("effective_actor") \
                or actor
            for extra_op, extra_result in audit_before:
                self._append_event(event_actor, extra_op, inputs,
                                   self._stamp_tenant(
                                       dict(extra_result), tid),
                                   None, tid)
            seq = self._append_event(event_actor, operation_name,
                                     inputs, result, key, tid)
            for extra_op, extra_result in audit_after:
                self._append_event(event_actor, extra_op, inputs,
                                   self._stamp_tenant(
                                       dict(extra_result), tid),
                                   None, tid)
            if result.get("ok"):
                result["event_seq"] = seq
                # Store the final result (with event_seq) so a replay
                # returns exactly what the first caller saw.
                self._db.execute(
                    "UPDATE events SET result_json = ? WHERE seq = ?",
                    (json.dumps(result, default=str), seq))
            self._db.commit()
            record = result.get("record") or {}
            if not result.get("ok"):
                event_type = "operation_failed"
            elif str(result.get("note", "")).startswith("created") \
                    or "; created" in str(result.get("note", "")):
                event_type = "created"
            elif record:
                event_type = "updated"
            else:
                event_type = operation_name
            try:
                self._publish_operation_event(
                    event_type,
                    {"operation": operation_name,
                     "ok": bool(result.get("ok")),
                     "actor": event_actor,
                     "record_id": result.get("record_id"),
                     "record": record or None,
                     "status": record.get("status"),
                     "error": (result.get("error") or {}).get("code"),
                     "event_seq": result.get("event_seq"),
                     "tenant_id": tid},
                    entity=record.get("entity"),
                    operation=operation_name, tenant_id=tid)
            except Exception:
                pass  # realtime must never break the operation path
            return result

    def _execute_inner(self, operation_name, actor, inputs, token, consent,
                       idempotency_key=None, person_ctx=None,
                       person_error=None, tenant_id=None,
                       federation_mandate=None):
        if person_error is not None:
            person_error.setdefault("operation", operation_name)
            person_error.setdefault("actor", actor)
            if isinstance(person_error.get("error"), dict):
                person_error["error"].setdefault("operation",
                                                 operation_name)
            return person_error

        op = self._operations.get(operation_name)
        if op is None:
            return self._stamp_result(_error(
                404, "unknown_operation",
                f"no operation {operation_name!r} in this graph; "
                f"declared: {sorted(self._operations)}",
                operation=operation_name, actor=actor),
                person_ctx, effective_actor=actor)

        required_actor = op["fields"].get("actor")
        held_role = None
        if person_ctx is not None:
            roles = person_ctx["roles"]
            if actor is not None:
                # The claimed actor must be a role the person holds or
                # extends (Owner may claim Barber; nobody may claim a
                # role they do not hold).
                candidates = [r for r in roles
                              if self._actor_can_act_as(r, actor)]
                candidates.sort(key=lambda r: (r != actor, r))
                if not candidates:
                    return self._stamp_result(_error(
                        403, "permission_denied",
                        f"person {person_ctx['person_id']!r} does not "
                        f"hold actor role {actor} in product "
                        f"{self._product} (holds: {roles or 'none'})",
                        operation=operation_name, actor=actor,
                        person_id=person_ctx["person_id"], roles=roles),
                        person_ctx, effective_actor=actor)
                held_role = candidates[0]
                effective_actor = actor
            else:
                candidates = [r for r in roles
                              if required_actor is None
                              or self._actor_can_act_as(r, required_actor)]
                candidates.sort(key=lambda r: (r != required_actor, r))
                if not candidates:
                    return self._stamp_result(_error(
                        403, "permission_denied",
                        f"operation {operation_name} requires actor "
                        f"{required_actor}; person "
                        f"{person_ctx['person_id']!r} holds "
                        f"{roles or 'no roles'} in product "
                        f"{self._product}",
                        operation=operation_name, actor=None,
                        required_actor=required_actor,
                        person_id=person_ctx["person_id"], roles=roles),
                        person_ctx, effective_actor=None)
                held_role = candidates[0]
                effective_actor = held_role
        else:
            if actor is None:
                return _error(
                    400, "invalid_request",
                    "actor is required when no person token is "
                    "presented", operation=operation_name, actor=None)
            effective_actor = actor

        if token is not None and not (
                self._token_valid(effective_actor, token, tenant_id)
                or (held_role and self._token_valid(
                    held_role, token, tenant_id))):
            return self._stamp_result(_error(
                401, "unauthenticated",
                f"token is not valid for actor {effective_actor}",
                operation=operation_name, actor=effective_actor),
                person_ctx, held_role=held_role,
                effective_actor=effective_actor)
        if self.require_auth and not token and person_ctx is None:
            return _error(401, "unauthenticated",
                          "this runtime requires a token "
                          "(Authorization: Bearer <token>); mint one with "
                          "issue_token() / POST /api/tokens",
                          operation=operation_name, actor=effective_actor)

        if required_actor and not self._actor_can_act_as(
                effective_actor, required_actor):
            return self._stamp_result(_error(
                403, "permission_denied",
                f"operation {operation_name} requires actor "
                f"{required_actor} (or an actor extending it); "
                f"caller is {effective_actor}",
                operation=operation_name, actor=effective_actor,
                required_actor=required_actor),
                person_ctx, held_role=held_role,
                effective_actor=effective_actor)

        # Capability grants: a person-authenticated call needs a live
        # grant covering operation + every entity touched + amount +
        # currency, within expiry. Revocation (incl. cascade) and
        # expiry are checked live on every call.
        grant_ids = []
        if person_ctx is not None:
            amount, amount_error = self._identity_amount(inputs)
            if amount_error is not None:
                amount_error["error"].update(
                    operation=operation_name, actor=effective_actor)
                return self._stamp_result(
                    amount_error, person_ctx, held_role=held_role,
                    effective_actor=effective_actor)
            if inputs.get("currency") not in (None, "") and not \
                    isinstance(inputs["currency"], str):
                return self._stamp_result(_error(
                    422, "validation_failed",
                    "currency must be a currency code string",
                    operation=operation_name, actor=effective_actor),
                    person_ctx, held_role=held_role,
                    effective_actor=effective_actor)
            currency = self._norm_currency(inputs.get("currency"))
            if not isinstance(currency, str):
                currency = None
            clauses = _typed.parse_effects(
                op["fields"].get("effect"), list(self._entities))
            entities = []
            for clause in clauses:
                if clause["entity"] not in entities:
                    entities.append(clause["entity"])
            for entity in entities or [None]:
                try:
                    grant = self.identity.check_capability(
                        person_ctx["person_id"], operation_name,
                        entity=entity,
                        product=self._scoped_product(tenant_id),
                        amount_minor=amount, currency=currency)
                except _identity.IdentityError as exc:
                    status = 422 if exc.code == "invalid_amount" else 403
                    return self._stamp_result(_error(
                        status, exc.code, str(exc),
                        operation=operation_name, actor=effective_actor,
                        person_id=person_ctx["person_id"],
                        entity=entity),
                        person_ctx, held_role=held_role,
                        effective_actor=effective_actor)
                if grant["id"] not in grant_ids:
                    grant_ids.append(grant["id"])

        missing = [name for name in _typed.input_names(op)
                   if inputs.get(name) in (None, "")]
        if missing:
            return self._stamp_result(_error(
                422, "validation_failed",
                f"operation {operation_name} is missing required "
                f"input(s): {', '.join(missing)}",
                operation=operation_name, actor=effective_actor,
                missing=missing),
                person_ctx, held_role=held_role, grant_ids=grant_ids,
                effective_actor=effective_actor)

        consent_error = self._check_consent(
            op, effective_actor, inputs, consent,
            person_id=person_ctx["person_id"] if person_ctx else None,
            tenant_id=tenant_id)
        if consent_error is not None:
            consent_error.setdefault("actor", effective_actor)
            return self._stamp_result(
                consent_error, person_ctx, held_role=held_role,
                grant_ids=grant_ids, effective_actor=effective_actor)

        inputs, typed_error = self._validate_typed_inputs(op, inputs)
        if typed_error is not None:
            typed_error.setdefault("actor", effective_actor)
            return self._stamp_result(
                typed_error, person_ctx, held_role=held_role,
                grant_ids=grant_ids, effective_actor=effective_actor)

        audit_before = []
        preflight = self._notification_preflight(
            op, inputs, effective_actor, person_ctx, tenant_id)
        if preflight is not None:
            preflight.setdefault("actor", effective_actor)
            return self._stamp_result(
                preflight, person_ctx, held_role=held_role,
                grant_ids=grant_ids, effective_actor=effective_actor)
        fed_info, fed_error = self._call_federation(
            op, inputs, effective_actor, person_ctx, tenant_id,
            idempotency_key, federation_mandate)
        if fed_info is not None:
            audit_before.append((
                f"__federation__:{fed_info['operation']}",
                {"ok": fed_info["ok"], "operation": operation_name,
                 "actor": effective_actor, "federation": fed_info}))
            if fed_error is not None and not fed_info["optional"]:
                fed_error.setdefault("actor", effective_actor)
                stamped = self._stamp_result(
                    fed_error, person_ctx, held_role=held_role,
                    grant_ids=grant_ids, effective_actor=effective_actor)
                stamped["_audit_before"] = audit_before
                return stamped
        record, note, effect_error = self._apply_effect(
            op, inputs,
            person_id=person_ctx["person_id"] if person_ctx else None,
            tenant_id=tenant_id)
        if effect_error is not None:
            effect_error.setdefault("actor", effective_actor)
            if fed_info is not None:
                effect_error["federation"] = fed_info
            stamped = self._stamp_result(
                effect_error, person_ctx, held_role=held_role,
                grant_ids=grant_ids, effective_actor=effective_actor)
            if audit_before:
                stamped["_audit_before"] = audit_before
            return stamped
        result = {"ok": True, "operation": operation_name,
                  "actor": effective_actor, "replayed": False,
                  "note": note}
        if record is not None:
            result["record_id"] = record["id"]
            result["record"] = record
        if fed_info is not None:
            result["federation"] = fed_info
        notifications = self._deliver_notifications(
            op, inputs, record, effective_actor, person_ctx, tenant_id)
        audit_after = []
        if notifications:
            result["notifications"] = notifications
            for entry in notifications:
                audit_after.append((
                    f"__notification__:{entry['notification']}",
                    {"ok": entry["status"] == "sent",
                     "operation": operation_name,
                     "actor": effective_actor,
                     "notification": entry}))
        text = (operation_name + " " +
                str(op["fields"].get("effect", ""))).lower()
        if not idempotency_key and any(w in text for w in _MONEY_WORDS):
            result.setdefault("warnings", []).append(
                "money operation: pass an idempotency_key so retries "
                "cannot double-charge")
        stamped = self._stamp_result(
            result, person_ctx, held_role=held_role,
            grant_ids=grant_ids, effective_actor=effective_actor)
        if audit_before:
            stamped["_audit_before"] = audit_before
        if audit_after:
            stamped["_audit_after"] = audit_after
        return stamped

    # -- v0.9 clock / schedule -------------------------------------------

    def _schedule_declarations(self):
        """Normalised clock/schedule declarations from the graph.

        Clock nodes: duration + expiry operation (+ optional start/at
        anchor, schedule/recurrence). Any other node with
        schedule:/recurrence: plus operation:/steps:/expiry: is a
        recurring schedule. ``input_<name>:`` fields become operation
        inputs; ``actor:`` overrides the operation's actor.
        """
        declarations = []
        for node in self.graph.get("nodes", []):
            f = node["fields"]
            schedule = f.get("schedule") or f.get("recurrence") \
                or f.get("recurring")
            operation = f.get("expiry_operation") or f.get("expiry") \
                or f.get("on_expire") or f.get("on_expiry") \
                or f.get("operation")
            if operation is None and f.get("steps"):
                steps = [str(x) for x in _as_list(f["steps"])
                         if str(x) in self._operations]
                operation = steps[0] if steps else None
            if node["kind"] == "clock":
                if not operation:
                    continue
                try:
                    parsed = _realtime.parse_clock_declaration(node)
                except Exception:
                    continue
                declarations.append({
                    "name": node["name"], "kind": "clock",
                    "operation": str(operation),
                    "duration_seconds": parsed["duration_seconds"],
                    "schedule": str(schedule) if schedule else None,
                    "start": f.get("start") or f.get("at")
                    or f.get("anchor") or f.get("starts_at"),
                    "actor": f.get("actor"), "fields": f})
            elif schedule and operation \
                    and str(operation) in self._operations:
                declarations.append({
                    "name": node["name"], "kind": "schedule",
                    "operation": str(operation),
                    "duration_seconds": None,
                    "schedule": str(schedule),
                    "start": f.get("start") or f.get("at")
                    or f.get("anchor") or f.get("starts_at")
                    or f.get("from"),
                    "actor": f.get("actor"), "fields": f})
        return declarations

    def _clock_state(self, key):
        row = self._db.execute(
            "SELECT state_json FROM runtime_clock_state"
            " WHERE state_key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _set_clock_state(self, key, state):
        self._db.execute(
            "INSERT INTO runtime_clock_state (state_key, state_json)"
            " VALUES (?, ?) ON CONFLICT(state_key) DO UPDATE SET"
            " state_json = excluded.state_json",
            (key, json.dumps(state, default=str)))

    def tick(self, now=None, tenant_id=None):
        """Execute due clock/schedule declarations at ``now``.

        ``now`` is a datetime, epoch seconds, ISO string, or None for
        the runtime clock. Deterministic and idempotent per
        occurrence: each firing carries a deterministic idempotency
        key and a persisted occurrence row, so re-ticking the same
        instant (even after restart) never re-fires. Returns
        ``{ok, now, tenant_id, fired: [...], skipped: [...]}`` where
        each fired entry carries the operation result.
        """
        tid, tenant_error = self._resolve_tenant(tenant_id)
        if tenant_error is not None:
            return {**tenant_error, "fired": [], "skipped": []}
        try:
            moment = _parse_instant(now, clock=self._clock)
        except Exception as exc:
            return {**_error(400, "invalid_request",
                             f"tick now is not a valid instant: {exc}"),
                    "fired": [], "skipped": []}
        fired, skipped = [], []
        for decl in self._schedule_declarations():
            occurrences = self._due_occurrences(decl, moment, tid)
            for occurrence in occurrences:
                occ_iso = occurrence.isoformat()
                occ_key = (f"{tid or ''}\x00{decl['kind']}:"
                           f"{decl['name']}:{occ_iso}")
                with self._lock:
                    self._check_open()
                    seen = self._db.execute(
                        "SELECT 1 FROM runtime_schedule_occurrences"
                        " WHERE occurrence_key = ?",
                        (occ_key,)).fetchone()
                if seen:
                    skipped.append({"name": decl["name"],
                                    "occurrence": occ_iso,
                                    "reason": "already_fired"})
                    continue
                op = self._operations.get(decl["operation"])
                actor = decl["actor"] or (
                    op["fields"].get("actor") if op else None) \
                    or "System"
                inputs = {"scheduled_for": occ_iso,
                          "occurrence": occ_iso,
                          "source": decl["name"]}
                for key, value in decl["fields"].items():
                    if key.startswith("input_"):
                        inputs[key[len("input_"):]] = value
                # Only pass declared inputs plus scheduling context
                # the operation actually declares, unless the
                # declaration explicitly supplied input_<name>.
                if op is not None:
                    declared = set(_typed.input_names(op))
                    inputs = {k: v for k, v in inputs.items()
                              if k in declared
                              or decl["fields"].get(f"input_{k}")
                              is not None}
                    for name in declared:
                        inputs.setdefault(name, occ_iso
                                          if name in ("scheduled_for",
                                                      "occurrence",
                                                      "at", "when")
                                          else decl["name"])
                result = self.execute(
                    decl["operation"], actor=str(actor), inputs=inputs,
                    idempotency_key=(
                        f"clock:{decl['name']}:{occ_iso}"),
                    tenant_id=tid)
                entry = {"name": decl["name"], "kind": decl["kind"],
                         "operation": decl["operation"],
                         "occurrence": occ_iso, "result": result}
                with self._lock:
                    self._db.execute(
                        "INSERT OR IGNORE INTO"
                        " runtime_schedule_occurrences"
                        " (occurrence_key, fired_at, result_json)"
                        " VALUES (?, ?, ?)",
                        (occ_key, moment.isoformat(),
                         json.dumps(result, default=str)))
                    self._append_event(
                        str(actor), f"__clock__:{decl['name']}",
                        {"occurrence": occ_iso,
                         "operation": decl["operation"]},
                        {"ok": bool(result.get("ok")),
                         "operation": decl["operation"],
                         "actor": str(actor), "occurrence": occ_iso,
                         "record_id": result.get("record_id")},
                        None, tid)
                    self._db.commit()
                try:
                    self._publish_operation_event(
                        "clock",
                        {"operation": decl["operation"],
                         "clock": decl["name"],
                         "occurrence": occ_iso,
                         "ok": bool(result.get("ok")),
                         "record_id": result.get("record_id"),
                         "tenant_id": tid},
                        entity=(result.get("record") or {}).get(
                            "entity"),
                        operation=decl["operation"], tenant_id=tid)
                except Exception:
                    pass
                fired.append(entry)
        return {"ok": True, "now": moment.isoformat(),
                "tenant_id": tid, "fired": fired, "skipped": skipped}

    def _due_occurrences(self, decl, moment, tenant_id):
        state_key = f"{tenant_id or ''}\x00{decl['kind']}:{decl['name']}"
        with self._lock:
            state = self._clock_state(state_key)
            if decl["schedule"]:
                if decl["start"]:
                    anchor = _parse_instant(decl["start"])
                    window_start = anchor
                    if state and state.get("last_tick"):
                        last = _parse_instant(state["last_tick"])
                        # Occurrences at/before the last tick were
                        # already considered; the occurrence table
                        # is the idempotence backstop regardless.
                        window_start = max(anchor, last)
                elif state and state.get("baseline"):
                    anchor = _parse_instant(state["baseline"])
                    window_start = _parse_instant(
                        state.get("last_tick") or state["baseline"])
                else:
                    # Unanchored schedule: baseline at first tick,
                    # fire from the next occurrence onwards.
                    self._set_clock_state(state_key, {
                        "baseline": moment.isoformat(),
                        "last_tick": moment.isoformat()})
                    self._db.commit()
                    return []
                self._set_clock_state(state_key, {
                    "baseline": anchor.isoformat(),
                    "last_tick": moment.isoformat()})
                self._db.commit()
                if moment < window_start:
                    return []
                try:
                    expanded = _primitives.expand_recurrence_result(
                        decl["schedule"], anchor, moment, cap=366)
                except Exception:
                    return []
                occurrences = []
                for occ in expanded["occurrences"]:
                    occ_dt = _parse_instant(occ)
                    # Anchor time-of-day applies to date occurrences.
                    if not isinstance(occ, datetime):
                        occ_dt = occ_dt.replace(
                            hour=anchor.hour, minute=anchor.minute,
                            second=anchor.second)
                    if window_start <= occ_dt <= moment:
                        occurrences.append(occ_dt)
                return occurrences
            # Plain duration clock.
            duration = decl["duration_seconds"]
            if not duration:
                return []
            if decl["start"]:
                anchor = _parse_instant(decl["start"])
            elif state and state.get("baseline"):
                anchor = _parse_instant(state["baseline"])
            else:
                self._set_clock_state(state_key, {
                    "baseline": moment.isoformat(),
                    "last_tick": moment.isoformat()})
                self._db.commit()
                return []
            self._set_clock_state(state_key, {
                "baseline": anchor.isoformat(),
                "last_tick": moment.isoformat()})
            self._db.commit()
            due = anchor + timedelta(seconds=float(duration))
            return [due] if due <= moment else []

    def start_scheduler(self, interval_seconds=1.0, tenants=()):
        """Background tick loop (serve(scheduler=True) uses this)."""
        if self._scheduler_thread is not None \
                and self._scheduler_thread.is_alive():
            return self._scheduler_thread
        self._scheduler_stop.clear()
        tenant_list = list(tenants or ())

        def loop():
            while not self._scheduler_stop.wait(
                    max(0.01, float(interval_seconds))):
                try:
                    if tenant_list:
                        for tid in tenant_list:
                            self.tick(tenant_id=tid)
                    else:
                        self.tick()
                except Exception:
                    pass  # a bad declaration must not kill the loop

        self._scheduler_thread = threading.Thread(
            target=loop, name="whole-scheduler", daemon=True)
        self._scheduler_thread.start()
        return self._scheduler_thread

    def stop_scheduler(self):
        self._scheduler_stop.set()
        thread = self._scheduler_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        self._scheduler_thread = None

    # -- lifecycle ------------------------------------------------------

    def _check_open(self):
        if self._closed:
            raise ValueError("runtime is closed")

    def close(self):
        self.stop_scheduler()
        with self._lock:
            if not self._closed:
                self._closed = True
                self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


# ----------------------------------------------------------------------
# HTTP layer
# ----------------------------------------------------------------------

def _fallback_page(graph):
    """Minimal page when generator.web_app is unavailable/broken."""
    nodes = graph.get("nodes", [])
    product = next((n for n in nodes if n["kind"] == "product"), None)
    name = html.escape(product["name"]) if product else "Whole"
    ops = "".join(
        f"<li><strong>{html.escape(n['name'])}</strong> — "
        f"{html.escape(str(n['fields'].get('effect', '')))}</li>"
        for n in nodes if n["kind"] == "operation")
    return (f"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<meta name=\"viewport\" content=\"width=device-width, "
            f"initial-scale=1\">"
            f"<title>{name} — built with Whole</title><style>"
            f":focus-visible{{outline:3px solid #000;outline-offset:2px}}"
            f"</style></head><body>"
            f"<a href=\"#main\">Skip to content</a>"
            f"<header><p>Whole runtime</p></header>"
            f"<main id=\"main\"><h1>{name}</h1><p>Generated by the Whole "
            f"runtime (fallback page).</p><h2>Operations</h2>"
            f"<ul>{ops}</ul></main>"
            f"<footer><p>Built with Whole</p></footer>"
            f"</body></html>")


def _web_assets(graph):
    """External-asset split of the generated app (v0.9): index +
    app.css/app.js + strict CSP. Falls back to inline page on any
    split refusal, honestly labelled in the returned dict."""
    try:
        from .generator import web_app
        page = web_app(graph)
        if isinstance(page, str) and page.strip():
            try:
                from .assets import split_web_app
                split = split_web_app(page)
                return {"index_html": split["index_html"],
                        "assets": split["assets"],
                        "csp": split["csp"], "external": True}
            except Exception:
                return {"index_html": page, "assets": {},
                        "csp": None, "external": False}
    except Exception:
        pass
    return {"index_html": _fallback_page(graph), "assets": {},
            "csp": None, "external": False}


def _web_page(graph):
    return _web_assets(graph)["index_html"]


def make_server(graph, host="127.0.0.1", port=8765, db_path=":memory:",
                require_auth=False, allow_token_endpoint=True,
                require_identity=False, identity_admin_token=None,
                read_override_roles=(), write_override_roles=(),
                shared_read_entities=(), shared_write_entities=(),
                clock=None, audit_key=None, allow_body_tokens=False,
                multi_tenant=False, require_tenant=False,
                federation_contracts=(), federation_transport=None,
                federation_caller=None, federation_consent_hook=None,
                notification_sender=None, notification_consent=None,
                sse_replay_limit=1000, scheduler=False,
                scheduler_interval=1.0, scheduler_tenants=()):
    """Build (but do not start) a ThreadingHTTPServer for `graph`.

    The runtime is attached as ``server.runtime``. Call
    ``server.serve_forever()`` to serve; ``server.server_close()`` plus
    ``server.runtime.close()`` to stop cleanly. ``port=0`` picks an
    ephemeral port (read it back from ``server.server_address``).
    Identity parameters are documented on :class:`WholeRuntime`; in
    ``require_identity`` mode the actor-token and consent endpoints
    additionally require the identity admin token (or, for consents, a
    person holding the actor role), so they cannot be used to bypass
    per-person checks.
    """
    runtime = WholeRuntime(
        graph, db_path=db_path, require_auth=require_auth,
        require_identity=require_identity,
        identity_admin_token=identity_admin_token,
        read_override_roles=read_override_roles,
        write_override_roles=write_override_roles,
        shared_read_entities=shared_read_entities,
        shared_write_entities=shared_write_entities,
        clock=clock, audit_key=audit_key,
        multi_tenant=multi_tenant, require_tenant=require_tenant,
        federation_contracts=federation_contracts,
        federation_transport=federation_transport,
        federation_caller=federation_caller,
        federation_consent_hook=federation_consent_hook,
        notification_sender=notification_sender,
        notification_consent=notification_consent,
        sse_replay_limit=sse_replay_limit)
    limiter = RateLimiter(max_requests=600, window_seconds=60)
    web_assets = _web_assets(graph)

    class Handler(BaseHTTPRequestHandler):
        server_version = "WholeRuntime/0.1"
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep test/CLI output clean
            pass

        # -- helpers -------------------------------------------------
        def _send_json(self, status, payload):
            body = json.dumps(payload, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in SECURE_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, page):
            body = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            headers = dict(APP_HEADERS)
            if web_assets.get("csp"):
                headers["Content-Security-Policy"] = web_assets["csp"]
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_asset(self, name):
            text = web_assets["assets"].get(name)
            if text is None:
                return self._fail(404, "not_found", "asset not found")
            body = text.encode()
            self.send_response(200)
            self.send_header(
                "Content-Type",
                "text/css; charset=utf-8" if name.endswith(".css")
                else "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            headers = dict(APP_HEADERS)
            if web_assets.get("csp"):
                headers["Content-Security-Policy"] = web_assets["csp"]
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _fail(self, status, code, message, **extra):
            self._send_json(status, _error(status, code, message, **extra))

        def _read_json_body(self):
            try:
                length = parse_content_length(self.headers, _MAX_BODY)
            except ValueError as e:
                self.close_connection = True
                status = 413 if str(e).startswith("too large") else 400
                return None, (status, "invalid_request",
                              "invalid or oversized body")
            raw = self.rfile.read(length) if length else b""
            if not raw:
                return {}, None
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None, (400, "invalid_request", "body is not valid JSON")
            if not isinstance(data, dict):
                return None, (400, "invalid_request",
                              "body must be a JSON object")
            return data, None

        def _bearer(self):
            auth = self.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                return auth[7:].strip()
            return None

        def _person_token(self, body=None):
            """Person token from headers only by default (v0.8 D3);
            body person_token only with allow_body_tokens=True."""
            from .app_crypto import decide_token_source
            d = decide_token_source(dict(self.headers), body or {},
                                    kind="person",
                                    allow_body_token=allow_body_tokens)
            return d.token if d.accepted else None

        def _actor_token(self, body=None):
            from .app_crypto import decide_token_source
            d = decide_token_source(dict(self.headers), body or {},
                                    kind="actor",
                                    allow_body_token=allow_body_tokens)
            return d.token if d.accepted else None

        def _tenant(self, body=None):
            """(tenant_id, ok) from X-Whole-Tenant; sends the failure.

            Disabled multi-tenancy ignores the header (v0.8 shape).
            A body tenant_id conflicting with the header is refused;
            the body alone never establishes tenant context.
            """
            if not runtime.multi_tenant:
                return None, True
            header = self.headers.get("X-Whole-Tenant")
            body_tenant = (body or {}).get("tenant_id")
            if header and body_tenant and str(body_tenant) != header:
                self._fail(400, "tenant_mismatch",
                           "body tenant_id conflicts with the "
                           "X-Whole-Tenant header")
                return None, False
            tid, error = runtime._resolve_tenant(header)
            if error is not None:
                self._send_json(error["http_status"], error)
                return None, False
            return tid, True

        def _sse(self, query):
            """Realtime SSE: snapshot by default (v0.8 shape); replay +
            live stream with Last-Event-ID / ?since / ?live=1."""
            channel = (query.get("channel") or ["operations"])[0]
            declared = {spec["channel"]
                        for spec in runtime._declared_channels()}
            if declared and channel not in declared \
                    and channel != "operations":
                return self._fail(404, "unknown_channel",
                                  "no such declared subscription channel")
            if declared and channel == "operations" \
                    and "operations" not in declared:
                # v0.8: declared channels replace the default.
                return self._fail(404, "unknown_channel",
                                  "no such declared subscription channel")
            tid, ok = self._tenant()
            if not ok:
                return
            since_raw = self.headers.get("Last-Event-ID")
            if since_raw is None:
                since_raw = (query.get("since") or [None])[0]
            live = (query.get("live") or ["0"])[0] in ("1", "true")
            try:
                since = int(since_raw) if since_raw is not None else None
            except ValueError:
                return self._fail(400, "invalid_request",
                                  "since / Last-Event-ID must be an "
                                  "integer event id")
            if since is None and not live:
                # v0.8 snapshot: recent audit as events + heartbeat,
                # now tenant-filtered through the replay log when
                # available, else the audit tail.
                events = runtime.events_since(0, channel=channel,
                                              tenant_id=tid)[-20:]
                if events:
                    body = "".join(
                        _realtime.format_sse_event(e) for e in events)
                else:
                    try:
                        entries = runtime.audit_log(tenant_id=tid)[-20:]
                    except Exception:
                        entries = []
                    broker = _realtime.Broker()
                    sub = broker.subscribe(channel)
                    for entry in entries:
                        broker.publish(channel, "audit", entry)
                    body = "".join(_realtime.format_sse_event(e)
                                   for e in broker.poll(sub["id"]))
                body += _realtime.format_sse_heartbeat()
                data = body.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            # Replay then live wait with heartbeat.
            try:
                timeout = float((query.get("timeout") or ["30"])[0])
                heartbeat = float(
                    (query.get("heartbeat") or ["15"])[0])
            except ValueError:
                return self._fail(400, "invalid_request",
                                  "timeout/heartbeat must be numbers")
            timeout = max(0.0, min(timeout, 300.0))
            heartbeat = max(0.05, min(heartbeat, 60.0))
            cursor = since if since is not None else max(
                [e["id"] for e in runtime.events_since(
                    0, channel=channel, tenant_id=tid)] or [0])
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            for k, v in SECURE_HEADERS.items():
                if k.lower() != "content-length":
                    self.send_header(k, v)
            self.end_headers()
            deadline = _time.monotonic() + timeout
            try:
                while True:
                    events = runtime.events_since(
                        cursor, channel=channel, tenant_id=tid)
                    for event in events:
                        cursor = max(cursor, event["id"])
                        self.wfile.write(
                            _realtime.format_sse_event(event).encode())
                    if events:
                        self.wfile.flush()
                    remaining = deadline - _time.monotonic()
                    if remaining <= 0:
                        break
                    waited = runtime._wait_events(
                        cursor, channel, tid,
                        min(heartbeat, remaining))
                    if not waited and _time.monotonic() < deadline:
                        self.wfile.write(
                            _realtime.format_sse_heartbeat().encode())
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def _admin_ok(self):
            configured = runtime.identity_admin_token
            presented = self.headers.get("X-Identity-Admin-Token")
            return bool(configured and presented
                        and secrets.compare_digest(str(presented),
                                                   str(configured)))

        def _require_admin(self):
            if self._admin_ok():
                return True
            if not runtime.identity_admin_token:
                self._fail(403, "identity_admin_disabled",
                           "identity administration over HTTP is "
                           "disabled (no identity_admin_token "
                           "configured); use the coordinator Python API")
            else:
                self._fail(403, "identity_admin_required",
                           "this endpoint requires the "
                           "X-Identity-Admin-Token header; a person "
                           "cannot mint their own authority")
            return False

        def _identity_fail(self, exc, status=None):
            if status is None:
                status = {
                    "person_token_invalid": 401,
                    "person_token_expired": 401,
                    "person_token_revoked": 401,
                    "person_token_required": 401,
                    "person_disabled": 401,
                    "signature_invalid": 401,
                    "challenge_expired": 401,
                    "challenge_replayed": 401,
                    "challenge_unknown": 401,
                    "credential_revoked": 401,
                    "credential_mismatch": 401,
                    "rp_mismatch": 401,
                    "sign_count_regressed": 401,
                    "assertion_invalid": 401,
                    "delegation_exceeds_scope": 403,
                    "delegation_self": 403,
                    "capability_denied": 403,
                    "capability_amount_exceeded": 403,
                    "grant_revoked": 403,
                    "grant_expired": 403,
                    "record_access_denied": 403,
                    "share_not_owner": 403,
                    "person_unknown": 404,
                    "grant_unknown": 404,
                    "record_unknown": 404,
                    "credential_unknown": 404,
                    "person_exists": 409,
                    "credential_exists": 409,
                }.get(exc.code, 400)
            self._fail(status, exc.code, str(exc), **exc.details)

        def _person_ctx(self, body=None):
            """Authenticated person context, or None (401 already sent)."""
            token = self._person_token(body)
            if not token:
                self._fail(401, "person_token_required",
                           "this endpoint requires a person session "
                           "token (X-Person-Token header)")
                return None
            tid, ok = self._tenant(body)
            if not ok:
                return None
            ctx, error = runtime._resolve_person(token, tid)
            if error is not None:
                self._send_json(error["http_status"], error)
                return None
            return ctx

        def _require_fields(self, body, fields):
            missing = [f for f in fields if body.get(f) in (None, "")]
            if missing:
                self._fail(400, "invalid_request",
                           "body must include "
                           + ", ".join(repr(f) for f in missing))
                return False
            return True

        def _session_ttl(self, body):
            """Clamped HTTP session TTL (seconds) or None if invalid.
            A passkey-authenticated caller cannot mint a never-expiring
            or multi-year session for themselves."""
            ttl = body.get("ttl_seconds", 86400)
            if isinstance(ttl, bool) or not isinstance(ttl, (int, float)):
                self._fail(400, "invalid_request",
                           "ttl_seconds must be a number")
                return None
            return max(60, min(int(ttl), 7 * 86400))

        # -- routes ----------------------------------------------------
        def _rate_limited(self):
            allowed, retry = limiter.allow(self.client_address[0])
            if allowed:
                return False
            self._send_json(429, _error(
                429, "rate_limited",
                f"too many requests; retry in {retry:.0f}s",
                retry_after_seconds=round(retry, 1)))
            return True

        def _origin_ok(self):
            if request_origin_allowed(self.headers, host):
                return True
            self.close_connection = True
            self._fail(403, "origin_refused",
                       "cross-origin or rebound-host request refused")
            return False

        def do_GET(self):
            if not self._origin_ok():
                return
            if self._rate_limited():
                return
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if path == "/":
                return self._send_html(web_assets["index_html"])
            if path in ("/app.css", "/app.js"):
                return self._send_asset(path[1:])
            if path == "/health":
                from .app_crypto import build_health_payload
                from . import __version__ as _v
                authed = bool(self._actor_token() or self._person_token())
                return self._send_json(200, build_health_payload(
                    authed, node_id="runtime", version=_v))
            if path == "/api/events":
                return self._sse(query)
            if path == "/api/graph":
                return self._send_json(200, {"ok": True, "graph": graph})
            if path == "/api/operations":
                return self._send_json(
                    200, {"ok": True, "operations": runtime.operations()})
            if path == "/api/telemetry":
                return self._send_json(200, {
                    "ok": True, "telemetry": runtime.telemetry(),
                    "budget_diagnostics": runtime.budget_diagnostics()})
            if path == "/api/audit":
                tid, ok = self._tenant()
                if not ok:
                    return
                try:
                    audit = runtime.audit_log(
                        person_token=self._person_token(),
                        tenant_id=tid)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                return self._send_json(200, {"ok": True, "audit": audit})
            if path == "/api/notifications":
                tid, ok = self._tenant()
                if not ok:
                    return
                return self._send_json(200, {
                    "ok": True,
                    "notifications": runtime.notification_ledger(
                        tenant_id=tid),
                    "audit": runtime.notification_audit(
                        tenant_id=tid)})
            if path == "/api/federation/audit":
                tid, ok = self._tenant()
                if not ok:
                    return
                return self._send_json(200, {
                    "ok": True,
                    "audit": runtime.federation_audit(tenant_id=tid)})
            m = re.fullmatch(r"/api/views/([^/]+)", path)
            if m:
                tid, ok = self._tenant()
                if not ok:
                    return
                try:
                    result = runtime.evaluate_view(
                        unquote(m.group(1)),
                        params={k: v[0] for k, v in query.items()},
                        person_token=self._person_token(),
                        tenant_id=tid)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                if result is None:
                    return self._fail(404, "unknown_view",
                                      "no such declared view")
                return self._send_json(200, {"ok": True, **result})
            if path == "/api/records":
                tid, ok = self._tenant()
                if not ok:
                    return
                try:
                    records = runtime.list_records(
                        person_token=self._person_token(),
                        tenant_id=tid)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                return self._send_json(
                    200, {"ok": True, "records": records})
            m = re.fullmatch(r"/api/records/([^/]+)/(\d+)", path)
            if m:
                entity, record_id = unquote(m.group(1)), int(m.group(2))
                if entity not in runtime._entities:
                    return self._fail(
                        404, "unknown_entity",
                        f"no entity {entity!r} in this graph; declared: "
                        f"{sorted(runtime._entities)}", entity=entity)
                tid, ok = self._tenant()
                if not ok:
                    return
                try:
                    record = runtime.get_record(
                        entity, record_id,
                        person_token=self._person_token(),
                        tenant_id=tid)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                if record is None:
                    # Missing and not-yours are indistinguishable.
                    return self._fail(
                        404, "record_not_found",
                        f"no readable {entity} record {record_id}",
                        entity=entity, record_id=record_id)
                return self._send_json(200, {
                    "ok": True, "entity": entity, "record": record})
            m = re.fullmatch(r"/api/records/([^/]+)", path)
            if m:
                entity = unquote(m.group(1))
                if entity not in runtime._entities:
                    return self._fail(
                        404, "unknown_entity",
                        f"no entity {entity!r} in this graph; declared: "
                        f"{sorted(runtime._entities)}", entity=entity)
                tid, ok = self._tenant()
                if not ok:
                    return
                try:
                    records = runtime.list_records(
                        entity, person_token=self._person_token(),
                        tenant_id=tid)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                return self._send_json(200, {
                    "ok": True, "entity": entity, "records": records})
            if path == "/api/identity/me":
                ctx = self._person_ctx()
                if ctx is None:
                    return
                return self._send_json(200, {
                    "ok": True, "person_id": ctx["person_id"],
                    "person": runtime.identity.get_person(
                        ctx["person_id"]),
                    "product": runtime._product, "roles": ctx["roles"],
                    "grants": runtime.capability_grants(
                        ctx["person_id"],
                        tenant_id=ctx.get("tenant_id")),
                    **({"tenant_id": ctx["tenant_id"]}
                       if ctx.get("tenant_id") else {}),
                    "auth_method": ctx["auth_method"]})
            if path == "/api/identity/persons":
                if not self._require_admin():
                    return
                return self._send_json(200, {
                    "ok": True,
                    "persons": runtime.identity.list_persons()})
            if path == "/api/identity/grants":
                person_id = (query.get("person_id") or [None])[0]
                tid, ok = self._tenant()
                if not ok:
                    return
                if self._admin_ok():
                    if person_id:
                        grants = runtime.capability_grants(
                            person_id, tenant_id=tid)
                    else:
                        grants = runtime.identity.export_state()["grants"]
                        if runtime.multi_tenant:
                            grants = [g for g in grants
                                      if g.get("product") == runtime
                                      ._scoped_product(tid)]
                    return self._send_json(
                        200, {"ok": True, "grants": grants})
                ctx = self._person_ctx()
                if ctx is None:
                    return
                if person_id and person_id != ctx["person_id"]:
                    return self._fail(
                        403, "permission_denied",
                        "a person may only list their own grants")
                return self._send_json(200, {
                    "ok": True,
                    "grants": runtime.capability_grants(
                        ctx["person_id"], tenant_id=tid)})
            if path == "/api/identity/shares":
                person_id = (query.get("person_id") or [None])[0]
                if self._admin_ok() and not person_id:
                    tid, ok = self._tenant()
                    if not ok:
                        return
                    shares = runtime.identity.export_state()["shares"]
                    if runtime.multi_tenant:
                        shares = [sh for sh in shares
                                  if runtime._get_record_row(
                                      sh.get("entity"),
                                      sh.get("record_id"), tid)
                                  is not None]
                    return self._send_json(200, {
                        "ok": True, "shares": shares})
                if self._admin_ok() and person_id:
                    subject = person_id
                else:
                    ctx = self._person_ctx()
                    if ctx is None:
                        return
                    if person_id and person_id != ctx["person_id"]:
                        return self._fail(
                            403, "permission_denied",
                            "a person may only list their own shares")
                    subject = ctx["person_id"]
                shares = {s["id"]: s for s in
                          runtime.identity.shares_for(subject)
                          + runtime.identity.shares_by_owner(subject)}
                values = list(shares.values())
                tid, ok = self._tenant()
                if not ok:
                    return
                if runtime.multi_tenant:
                    values = [sh for sh in values
                              if runtime._get_record_row(
                                  sh.get("entity"),
                                  sh.get("record_id"), tid) is not None]
                return self._send_json(200, {
                    "ok": True, "shares": values})
            return self._fail(404, "not_found", f"no route GET {path}")

        def do_POST(self):
            if not self._origin_ok():
                return
            if self._rate_limited():
                return
            path = urlparse(self.path).path
            body, problem = self._read_json_body()
            if problem:
                return self._fail(*problem)

            m = re.fullmatch(r"/api/operations/([^/]+)", path)
            if m:
                name = unquote(m.group(1))
                actor = body.get("actor")
                person_token = self._person_token(body)
                if not actor and not person_token \
                        and not runtime.require_identity:
                    return self._fail(400, "invalid_request",
                                      "body must include 'actor'")
                tid, ok = self._tenant(body)
                if not ok:
                    return
                inputs = body.get("inputs")
                if not isinstance(inputs, dict):
                    inputs = {k: v for k, v in body.items() if k not in
                              ("actor", "inputs", "idempotency_key",
                               "consent", "token", "person_token",
                               "tenant_id", "federation_mandate")}
                result = runtime.execute(
                    name, actor=actor, inputs=inputs,
                    token=self._actor_token(body),
                    idempotency_key=body.get("idempotency_key"),
                    consent=body.get("consent"),
                    person_token=person_token, tenant_id=tid,
                    federation_mandate=body.get("federation_mandate"))
                status = 200 if result.get("ok") \
                    else result.get("http_status", 400)
                return self._send_json(status, result)

            if path == "/api/tokens":
                if not allow_token_endpoint:
                    return self._fail(
                        403, "permission_denied",
                        "token endpoint is disabled on this server; "
                        "tokens are issued out of band")
                if runtime.require_identity and not self._admin_ok():
                    return self._fail(
                        403, "identity_admin_required",
                        "in identity mode actor tokens are issued by "
                        "the identity admin only")
                actor = body.get("actor")
                if not actor:
                    return self._fail(400, "invalid_request",
                                      "body must include 'actor'")
                tid, ok = self._tenant(body)
                if not ok:
                    return
                try:
                    ttl = body.get("ttl_seconds", 86400)
                    token = runtime.issue_token(actor, ttl_seconds=ttl,
                                                tenant_id=tid)
                except (ValueError, TypeError) as exc:
                    return self._fail(400, "invalid_request", str(exc))
                payload = {"ok": True, "actor": actor, "token": token}
                if tid:
                    payload["tenant_id"] = tid
                return self._send_json(201, payload)

            if path == "/api/consents":
                actor, scope = body.get("actor"), body.get("scope")
                if not actor or not scope:
                    return self._fail(
                        400, "invalid_request",
                        "body must include 'actor' and 'scope'")
                consent_person = body.get("person_id")
                if runtime.require_identity and not self._admin_ok():
                    ctx = self._person_ctx(body)
                    if ctx is None:
                        return
                    if not any(runtime._actor_can_act_as(r, actor)
                               for r in ctx["roles"]):
                        return self._fail(
                            403, "permission_denied",
                            "a person may only grant consent for an "
                            "actor role they hold")
                    # Consent is bound to the authenticated person,
                    # never to a person_id claimed in the body.
                    consent_person = ctx["person_id"]
                tid, ok = self._tenant(body)
                if not ok:
                    return
                grant = runtime.grant_consent(
                    actor, scope, body.get("limits"),
                    person_id=consent_person, tenant_id=tid)
                return self._send_json(201, {"ok": True, "consent": grant,
                                             "consent_id": grant["id"]})

            # -- identity administration (admin token) ----------------
            if path == "/api/identity/persons":
                if not self._require_admin():
                    return
                if not self._require_fields(body, ["display_name"]):
                    return
                try:
                    person = runtime.create_person(
                        body["display_name"],
                        person_id=body.get("person_id"),
                        email=body.get("email"),
                        attributes=body.get("attributes"))
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                return self._send_json(201, {"ok": True, "person": person})

            m = re.fullmatch(
                r"/api/identity/persons/([^/]+)/(disable|enable)", path)
            if m:
                if not self._require_admin():
                    return
                person_id, action = unquote(m.group(1)), m.group(2)
                try:
                    person = runtime.disable_person(person_id) \
                        if action == "disable" \
                        else runtime.enable_person(person_id)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                return self._send_json(200, {"ok": True, "person": person})

            if path == "/api/identity/roles":
                if not self._require_admin():
                    return
                if not self._require_fields(body, ["person_id",
                                                   "actor_role"]):
                    return
                tid, ok = self._tenant(body)
                if not ok:
                    return
                try:
                    assignment = runtime.assign_person_role(
                        body["person_id"], body["actor_role"],
                        product=body.get("product")
                        or runtime._RUNTIME_PRODUCT,
                        assigned_by=body.get("assigned_by"),
                        ttl_seconds=body.get("ttl_seconds"),
                        expires_at=body.get("expires_at"),
                        tenant_id=tid)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                except (ValueError, TypeError) as exc:
                    return self._fail(400, "invalid_request", str(exc))
                return self._send_json(201, {"ok": True,
                                             "role": assignment})

            if path == "/api/identity/grants":
                # Root grants are admin-only: a person presenting their
                # own token here is attempting scope escalation.
                if not self._require_admin():
                    return
                if not self._require_fields(body, ["person_id",
                                                   "operation"]):
                    return
                tid, ok = self._tenant(body)
                if not ok:
                    return
                try:
                    grant = runtime.grant_capability(
                        body["person_id"], body["operation"],
                        entity=body.get("entity"),
                        product=body["product"] if "product" in body
                        else runtime._RUNTIME_PRODUCT,
                        max_amount_minor=body.get("max_amount_minor"),
                        currency=body.get("currency"),
                        ttl_seconds=body.get("ttl_seconds"),
                        expires_at=body.get("expires_at"),
                        delegable=bool(body.get("delegable")),
                        tenant_id=tid)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                except (ValueError, TypeError) as exc:
                    return self._fail(400, "invalid_request", str(exc))
                return self._send_json(201, {"ok": True, "grant": grant})

            if path == "/api/identity/person-sessions":
                if not self._require_admin():
                    return
                if not self._require_fields(body, ["person_id"]):
                    return
                ttl = self._session_ttl(body)
                if ttl is None:
                    return
                tid, ok = self._tenant(body)
                if not ok:
                    return
                try:
                    session = runtime.issue_person_token(
                        body["person_id"], ttl_seconds=ttl,
                        tenant_id=tid)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                return self._send_json(201, {"ok": True, **session})

            if path == "/api/identity/credentials":
                if not self._require_admin():
                    return
                credential = body.get("credential") or body
                try:
                    stored = runtime.identity.register_credential(
                        credential)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                return self._send_json(201, {
                    "ok": True, "credential": stored,
                    "authenticator": "HMAC-SHA256-TEST-ONLY (not "
                    "production WebAuthn)"})

            # -- identity self-service (person token) -----------------
            if path == "/api/identity/delegate":
                ctx = self._person_ctx(body)
                if ctx is None:
                    return
                if body.get("grantor_id") not in (None, ctx["person_id"]):
                    return self._fail(
                        403, "delegation_exceeds_scope",
                        "the delegator is the authenticated person; "
                        "delegating as someone else is refused")
                if not self._require_fields(body, ["grantee_id",
                                                   "operation"]):
                    return
                try:
                    grant = runtime.delegate_capability(
                        ctx["person_id"], body["grantee_id"],
                        body["operation"], entity=body.get("entity"),
                        product=body.get("product"),
                        max_amount_minor=body.get("max_amount_minor"),
                        currency=body.get("currency"),
                        ttl_seconds=body.get("ttl_seconds"),
                        expires_at=body.get("expires_at"),
                        delegable=bool(body.get("delegable")),
                        parent_grant_id=body.get("parent_grant_id"),
                        tenant_id=ctx.get("tenant_id"))
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                except (ValueError, TypeError) as exc:
                    return self._fail(400, "invalid_request", str(exc))
                return self._send_json(201, {"ok": True, "grant": grant})

            if path == "/api/identity/shares":
                ctx = self._person_ctx(body)
                if ctx is None:
                    return
                if not self._require_fields(
                        body, ["entity", "record_id", "grantee_id"]):
                    return
                try:
                    share = runtime.share_record(
                        body["entity"], body["record_id"],
                        owner_id=ctx["person_id"],
                        grantee_id=body["grantee_id"],
                        access=body.get("access", "read"),
                        ttl_seconds=body.get("ttl_seconds"),
                        expires_at=body.get("expires_at"),
                        tenant_id=ctx.get("tenant_id"))
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                return self._send_json(201, {"ok": True, "share": share})

            # -- passkey-shaped test flow ------------------------------
            if path == "/api/identity/challenge":
                if not self._require_fields(body, ["person_id"]):
                    return
                try:
                    challenge = runtime.identity.issue_challenge(
                        body["person_id"],
                        credential_id=body.get("credential_id"),
                        purpose=body.get("purpose", "login"),
                        ttl_seconds=body.get("ttl_seconds", 120))
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc)
                return self._send_json(201, {
                    "ok": True, "challenge": challenge,
                    "authenticator": "HMAC-SHA256-TEST-ONLY (not "
                    "production WebAuthn)"})

            if path == "/api/identity/session":
                assertion = body.get("assertion")
                if not isinstance(assertion, dict):
                    return self._fail(400, "invalid_request",
                                      "body must include 'assertion'")
                ttl = self._session_ttl(body)
                if ttl is None:
                    return
                tid, ok = self._tenant(body)
                if not ok:
                    return
                try:
                    verified = runtime.identity.verify_assertion(assertion)
                    session = runtime.issue_person_token(
                        verified["person_id"], ttl_seconds=ttl,
                        auth_method=verified["auth_method"],
                        tenant_id=tid)
                except _identity.IdentityError as exc:
                    return self._identity_fail(exc, status=401)
                return self._send_json(201, {
                    "ok": True, **session,
                    "authenticator": "HMAC-SHA256-TEST-ONLY (not "
                    "production WebAuthn)"})

            if path == "/api/notifications/consent":
                tid, ok = self._tenant(body)
                if not ok:
                    return
                if not self._require_fields(body, ["recipient"]):
                    return
                channels = body.get("channels") or body.get("channel") \
                    or list(_notifications.CHANNELS)
                try:
                    if body.get("granted", True):
                        result = runtime.grant_notification_consent(
                            body["recipient"], channels, tenant_id=tid)
                    else:
                        result = runtime.revoke_notification_consent(
                            body["recipient"], channels, tenant_id=tid)
                except _notifications.NotificationError as exc:
                    return self._fail(422, "notification_invalid",
                                      str(exc))
                return self._send_json(201, result)

            m = re.fullmatch(r"/api/notifications/([^/]+)/retry", path)
            if m:
                tid, ok = self._tenant(body)
                if not ok:
                    return
                delivery = runtime.retry_notification(
                    unquote(m.group(1)), tenant_id=tid)
                if delivery is None:
                    return self._fail(
                        404, "notification_not_found",
                        "no such notification delivery")
                return self._send_json(200, {"ok": True,
                                             "notification": delivery})

            if path == "/api/clock/tick":
                if runtime.require_identity and not self._admin_ok():
                    return self._fail(
                        403, "identity_admin_required",
                        "clock tick requires the identity admin token "
                        "in identity mode")
                tid, ok = self._tenant(body)
                if not ok:
                    return
                result = runtime.tick(now=body.get("now"),
                                      tenant_id=tid)
                status = 200 if result.get("ok") \
                    else result.get("http_status", 400)
                return self._send_json(status, result)

            return self._fail(404, "not_found", f"no route POST {path}")

        def do_DELETE(self):
            if self._rate_limited():
                return
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            body, problem = self._read_json_body()
            if problem:
                return self._fail(*problem)

            m = re.fullmatch(r"/api/consents/(\d+)", path)
            if m:
                if runtime.require_identity and not self._admin_ok():
                    ctx = self._person_ctx(body)
                    if ctx is None:
                        return
                    row = runtime._db.execute(
                        "SELECT person_id FROM consents WHERE id = ?",
                        (int(m.group(1)),)).fetchone()
                    if row is not None and row["person_id"] not in \
                            (None, ctx["person_id"]):
                        return self._fail(
                            403, "permission_denied",
                            "a person may only revoke their own "
                            "consent grants")
                tid, ok = self._tenant(body)
                if not ok:
                    return
                result = runtime.revoke_consent(int(m.group(1)),
                                                tenant_id=tid)
                if not result["ok"]:
                    return self._fail(404, "not_found",
                                      f"no consent grant {m.group(1)}")
                return self._send_json(200, result)

            m = re.fullmatch(r"/api/identity/grants/([^/]+)", path)
            if m:
                grant_id = unquote(m.group(1))
                ctx = None
                if not self._admin_ok():
                    ctx = self._person_ctx(body)
                    if ctx is None:
                        return
                tid, ok = self._tenant(body)
                if not ok:
                    return
                grant = runtime.identity.get_grant(grant_id)
                if grant is None or (runtime.multi_tenant and
                                     grant.get("product") != runtime
                                     ._scoped_product(tid)):
                    return self._fail(404, "grant_unknown",
                                      f"no grant {grant_id!r}")
                if ctx is not None:
                    if ctx["person_id"] not in (grant["person_id"],
                                                grant.get("granted_by")):
                        return self._fail(
                            403, "permission_denied",
                            "only the grantee, the delegator, or the "
                            "identity admin may revoke this grant")
                    revoked_by = ctx["person_id"]
                else:
                    revoked_by = "admin"
                revoked = runtime.revoke_capability_grant(
                    grant_id, revoked_by=revoked_by,
                    reason=body.get("reason"), tenant_id=tid)
                return self._send_json(200, {"ok": True,
                                             "revoked": revoked})

            m = re.fullmatch(r"/api/identity/shares/([^/]+)", path)
            if m:
                share_id = unquote(m.group(1))
                ctx = None
                if not self._admin_ok():
                    ctx = self._person_ctx(body)
                    if ctx is None:
                        return
                tid, ok = self._tenant(body)
                if not ok:
                    return
                share = runtime.identity.get_share(share_id)
                if share is None or (runtime.multi_tenant and
                                     runtime._get_record_row(
                                         share.get("entity"),
                                         share.get("record_id"), tid)
                                     is None):
                    return self._fail(404, "share_unknown",
                                      f"no share {share_id!r}")
                if ctx is not None:
                    if ctx["person_id"] not in (share["owner_id"],
                                                share["grantee_id"]):
                        return self._fail(
                            403, "permission_denied",
                            "only the share owner, grantee, or the "
                            "identity admin may revoke this share")
                revoked = runtime.revoke_share(share_id, tenant_id=tid)
                return self._send_json(200, {"ok": True,
                                             "revoked": revoked})

            if path == "/api/identity/roles":
                if not self._require_admin():
                    return
                if body.get("assignment_id"):
                    count = runtime.identity.revoke_role(
                        body["assignment_id"])
                elif body.get("person_id") and body.get("actor_role"):
                    tid, ok = self._tenant(body)
                    if not ok:
                        return
                    count = runtime.revoke_person_role(
                        body["person_id"], body["actor_role"],
                        product=body.get("product")
                        or runtime._RUNTIME_PRODUCT, tenant_id=tid)
                else:
                    return self._fail(
                        400, "invalid_request",
                        "body must include 'assignment_id' or "
                        "'person_id' + 'actor_role'")
                return self._send_json(200, {"ok": True,
                                             "revoked": count})

            if path == "/api/identity/person-sessions":
                person_id = body.get("person_id") or \
                    (query.get("person_id") or [None])[0]
                session_id = body.get("session_id") or \
                    (query.get("session_id") or [None])[0]
                if self._admin_ok() and (person_id or session_id):
                    if session_id:
                        revoked = runtime.revoke_person_token(
                            session_id=session_id)
                        return self._send_json(
                            200, {"ok": True, "revoked": revoked})
                    count = runtime.revoke_person_tokens(person_id)
                    return self._send_json(200, {"ok": True,
                                                 "revoked": count})
                # Logout: revoke the presented person token itself.
                token = self._person_token(body)
                ctx = self._person_ctx(body)
                if ctx is None:
                    return
                revoked = runtime.revoke_person_token(token=token)
                return self._send_json(200, {"ok": True,
                                             "revoked": revoked})

            return self._fail(404, "not_found", f"no route DELETE {path}")

        def do_PUT(self):
            self._fail(405, "method_not_allowed",
                       "PUT is not supported; operations are POST")

        do_PATCH = do_PUT

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.runtime = runtime
    server.graph = graph
    if scheduler:
        runtime.start_scheduler(
            interval_seconds=scheduler_interval,
            tenants=scheduler_tenants)
        _close = server.server_close

        def _server_close():
            runtime.stop_scheduler()
            _close()
        server.server_close = _server_close
    return server


def serve(graph, host="127.0.0.1", port=8765, db_path=":memory:",
          require_auth=False, allow_token_endpoint=True,
          require_identity=False, identity_admin_token=None,
          read_override_roles=(), write_override_roles=(),
          shared_read_entities=(), shared_write_entities=(),
          clock=None, audit_key=None, allow_body_tokens=False,
          multi_tenant=False, require_tenant=False,
          federation_contracts=(), federation_transport=None,
          federation_caller=None, federation_consent_hook=None,
          notification_sender=None, notification_consent=None,
          sse_replay_limit=1000, scheduler=False,
          scheduler_interval=1.0, scheduler_tenants=()):
    """Blocking helper: serve `graph` until Ctrl-C, then shut down."""
    server = make_server(
        graph, host=host, port=port, db_path=db_path,
        require_auth=require_auth,
        allow_token_endpoint=allow_token_endpoint,
        require_identity=require_identity,
        identity_admin_token=identity_admin_token,
        read_override_roles=read_override_roles,
        write_override_roles=write_override_roles,
        shared_read_entities=shared_read_entities,
        shared_write_entities=shared_write_entities,
        clock=clock, audit_key=audit_key,
        allow_body_tokens=allow_body_tokens,
        multi_tenant=multi_tenant, require_tenant=require_tenant,
        federation_contracts=federation_contracts,
        federation_transport=federation_transport,
        federation_caller=federation_caller,
        federation_consent_hook=federation_consent_hook,
        notification_sender=notification_sender,
        notification_consent=notification_consent,
        sse_replay_limit=sse_replay_limit, scheduler=scheduler,
        scheduler_interval=scheduler_interval,
        scheduler_tenants=scheduler_tenants)
    bound_host, bound_port = server.server_address[:2]
    print(f"Whole runtime serving on http://{bound_host}:{bound_port} "
          f"(require_auth={require_auth}, "
          f"require_identity={require_identity}, db={db_path})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.runtime.close()
