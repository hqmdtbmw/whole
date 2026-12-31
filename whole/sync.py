"""Local-first event-log replication between two Whole runtimes (v0.3).

Two nodes each run a normal :class:`whole.runtime.WholeRuntime` against
their own SQLite database. They may work fully offline (partitioned),
creating bookings and other records independently. When they reconnect,
they exchange their append-only event logs and deterministically
converge to identical state -- including when both booked the same
barber/slot while partitioned.

This module is layered *on top of* the runtime without modifying it.
It uses direct access to the runtime's SQLite connection
(``runtime._db`` / ``runtime._lock``) because the runtime's public API
has no global event identity, no logical clock, and no way to append a
remote event. The coordinator-facing hook request is recorded in the
module notes at the bottom of this docstring.

Model
-----
- A **node** is a runtime plus a stable ``node_id`` (persisted in the
  database; reopening the same DB with a different id is an error).
- Every runtime event (success *and* denial) is **stamped** into the
  sync log with a global ``event_id`` (``"<node_id>:<sync_seq>"``), a
  Lamport logical timestamp, the actor, the original idempotency key,
  a consent snapshot (grants held by the actor at stamp time plus any
  consent reference passed to :meth:`SyncNode.execute`), a causal
  vector of what the origin node had seen, and the record effect
  (create/update snapshot) captured from the runtime's own result.
- Records get a global ``record_uid`` equal to their creating
  ``event_id``. Local autoincrement ids differ between nodes and are
  never part of replicated state or the state hash.
- **Export** produces a JSON-serialisable envelope
  ``{"format": "whole-sync/1", ...}`` -- the transport abstraction.
  It can move in-process, through a file
  (:meth:`SyncNode.export_to_file` / :meth:`SyncNode.import_from_file`),
  or over any future HTTP route unchanged. No transport is baked in.
- **Import** is idempotent: an already-known ``event_id`` is skipped,
  so re-syncing never duplicates records, events, or audit entries.
  Imported events are appended to the receiving node's runtime audit
  log (idempotency key ``sync:<event_id>``) with actor/consent/audit
  metadata preserved. Permission and consent are *not* re-checked on
  import: the origin node authorised the event, and re-checking would
  break convergence when grants are local. The per-event SHA-256
  ``hash`` detects corruption. With ``signing_key=`` (v0.4) exports
  HMAC-sign every event and imports reject unsigned/forged events;
  without a key, peers remain trusted (documented local default).
  Keys come from whole.security.load_key (env/0600 file), never git.
- Updates to a record apply last-writer-wins by the deterministic
  ordering key ``(lamport, origin_node, sync_seq)``; stale updates
  arriving late never overwrite newer state, and a create arriving
  after its own update does not downgrade the record.

Conflict rule (invariant repair, never silent loss)
---------------------------------------------------
For entities whose invariant declares uniqueness -- e.g. Booking's
``"no two confirmed bookings overlap for one barber"`` -- records are
grouped by a conflict key (Booking: ``barber + slot``; Appointment:
``doctor + day + time``; a ``"sku is unique"`` entity: ``sku``; see
:func:`_derive_conflict_keys`, overridable per node). Among records in
one group whose *intended* status is active (``confirmed`` for
Booking), the winner is the earliest create by ordering key
``(lamport, origin_node, sync_seq)`` -- earliest logical timestamp,
node id tiebreak. Every other record in the group keeps existing with
effective status ``cancelled`` (or ``archived``/``conflict`` if the
lifecycle has no ``cancelled``), carries ``_sync.conflict`` metadata
naming the winner and the rule, and gets a ``__sync_conflict__`` audit
entry on every node. Nothing is deleted or silently dropped.

Resolution is a pure function of the replicated event set (intended
statuses + create ordering), recomputed after every stamp/import, so
batching and arrival order cannot change the outcome. One consequence
to know: if the winner is later cancelled, the earliest remaining
booking in the group becomes confirmed again (waitlist semantics),
with a ``__sync_conflict_resolved__`` audit entry. A booking its owner
explicitly cancelled never resurrects -- intended and effective status
are tracked separately.

Usage
-----
>>> a = SyncNode(WholeRuntime(graph, "a.db"), node_id="node-a")
>>> b = SyncNode(WholeRuntime(graph, "b.db"), node_id="node-b")
>>> a.execute("BookHaircut", actor="Customer",
...           inputs={"barber": "Ada", "service": "Cut", "slot": "10:00"})
>>> report = sync_nodes(a, b)      # push/pull both ways, then resolve
>>> report["converged"], a.state_hash() == b.state_hash()
(True, True)

Prefer :meth:`SyncNode.execute` over ``runtime.execute`` so events are
stamped (logical clock, consent reference) at creation time. Events
created directly on the runtime are still discovered and stamped at
the next export/sync -- that is the offline queue -- but their Lamport
time is then assigned at discovery, which can only make them look
*later* than they were, never earlier.

Honest limits
-------------
- Peers are trusted (see above); no signatures, no sync auth yet.
- Record data that embeds another record's *local* integer id (e.g. an
  input ``booking: 3`` stored on a created record) replicates verbatim;
  only the record's own identity is globalised.
- Free-text invariants beyond the uniqueness shapes above are not
  repaired; explicit ``conflict_keys`` covers other shapes.
- Delta export via a ``since`` vector assumes contiguous delivery per
  origin (the vector helper only claims the contiguous prefix).

Tenant tagging (v0.9): ``SyncNode(runtime, tenant_id="acme")`` (with a
multi-tenant runtime) stamps ``tenant_id`` into every sync event at
stamp time (before hashing/signing, so tags cannot be forged by
re-tagging), ``execute``/``export_events``/``import_events``/
``records``/``canonical_state`` take a tenant context, export filters
to the tenant and tags the envelope, and import rejects foreign or
untagged events via ``whole.tenancy.filter_import_events``. Conflict
groups are tenant-scoped, so the same slot/sku in two tenants never
cancels each other. Without a tenant, behaviour is unchanged.

Runtime hook requested from the coordinator (not required to work):
``WholeRuntime.execute`` stamping ``event_id``/Lamport/``record_uid``/
consent reference atomically, plus a public ``append_remote_event`` --
that would retire this module's use of ``runtime._db``/``runtime._lock``.
"""
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone

__all__ = [
    "SyncNode", "sync_nodes", "export_events", "import_events",
    "state_hash", "open_node", "FORMAT",
]

FORMAT = "whole-sync/1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_events (
    event_id TEXT PRIMARY KEY,
    origin_node TEXT NOT NULL,
    origin_seq INTEGER,
    sync_seq INTEGER NOT NULL,
    lamport INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE (origin_node, sync_seq)
);
CREATE TABLE IF NOT EXISTS sync_records (
    record_uid TEXT PRIMARY KEY,
    local_id INTEGER NOT NULL UNIQUE,
    entity TEXT NOT NULL,
    create_lamport INTEGER NOT NULL,
    create_node TEXT NOT NULL,
    create_seq INTEGER NOT NULL,
    intended_status TEXT,
    last_lamport INTEGER NOT NULL,
    last_node TEXT NOT NULL,
    last_seq INTEGER NOT NULL,
    conflict_winner TEXT
);
"""

# Fields that make a record occupy a resource at a time, used only to
# derive a default conflict key from a uniqueness invariant.
_TIME_FIELDS = ("slot", "time", "day", "date", "starts_at", "start",
                "appointment_time", "scheduled_for")
_TERMINAL_STATES = {"cancelled", "archived", "completed", "no_show",
                    "discharged", "returned", "fulfilled", "deleted"}
_UNIQUENESS_WORDS = ("no two", "at most one", "unique", "no duplicate",
                     "only one")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      default=str)


def _hash(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _ordering(event):
    """Deterministic total order over events / creates."""
    return (event["lamport"], event["origin_node"], event["sync_seq"])


def _graph_fingerprint(graph):
    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items()
                    if k not in ("line", "lines")}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value
    return _hash(strip(graph))


def _derive_conflict_keys(entities):
    """Default conflict key + active statuses per entity, from invariants.

    Returns ``{entity: {"key_fields": [...], "active_statuses": [...]}}``
    for entities whose invariant declares uniqueness. Key fields are the
    entity fields named in the invariant (``barber``, ``phone``, ``sku``)
    plus any time fields when the invariant speaks of overlap or a
    lifecycle state (``slot``; ``day`` + ``time``). Active statuses are
    the lifecycle states named in the invariant (``confirmed``), else
    every non-terminal state.
    """
    derived = {}
    for name, node in entities.items():
        fields = [str(f) for f in _as_list(node["fields"].get("fields"))]
        lifecycle = [str(s) for s in
                     _as_list(node["fields"].get("lifecycle"))]
        for invariant in _as_list(node["fields"].get("invariant")):
            text = str(invariant).lower()
            if not any(word in text for word in _UNIQUENESS_WORDS):
                continue
            named = [f for f in fields
                     if f != "status"
                     and re.search(r"\b" + re.escape(f) + r"\b", text)]
            key_fields = list(named)
            if "overlap" in text or any(s in text for s in lifecycle):
                for f in fields:
                    if f in _TIME_FIELDS and f not in key_fields:
                        key_fields.append(f)
            if not key_fields:
                continue
            active = [s for s in lifecycle
                      if re.search(r"\b" + re.escape(s) + r"\b", text)]
            if not active:
                active = [s for s in lifecycle
                          if s not in _TERMINAL_STATES] or lifecycle[:1]
            overlap = None
            try:
                from .typed import invariant_specs
                overlap = invariant_specs(node).get("overlap")
            except Exception:
                overlap = None
            derived[name] = {"key_fields": key_fields,
                             "active_statuses": active,
                             "overlap": overlap, "entity_node": node}
            break
    return derived


class SyncNode:
    """One replication node: a WholeRuntime plus sync identity/state.

    ``node_id`` is persisted in the runtime's database. Pass it
    explicitly for stable, meaningful ids (``"shop-tablet"``); omit it
    to reuse the persisted id, or mint a random one for a fresh DB.
    Reopening a DB with a *different* explicit id raises ``ValueError``
    -- that almost always means a copied database, which must not
    impersonate its origin.

    ``conflict_keys`` optionally overrides derivation per entity:
    ``{"Booking": ["barber", "slot"]}``, or ``{"Booking": []}`` to
    disable conflict repair for that entity.
    """

    def __init__(self, runtime, node_id=None, conflict_keys=None,
                 signing_key=None, tenant_id=None):
        self.runtime = runtime
        if tenant_id is not None:
            from .tenancy import validate_tenant_id
            tenant_id = validate_tenant_id(tenant_id)
        self.tenant_id = tenant_id
        self._db = runtime._db
        self._lock = runtime._lock
        nodes = runtime.graph.get("nodes", [])
        self._entities = {n["name"]: n for n in nodes
                          if n["kind"] == "entity"}
        self._operations = {n["name"]: n for n in nodes
                            if n["kind"] == "operation"}
        self.graph_fingerprint = _graph_fingerprint(runtime.graph)
        if isinstance(signing_key, str):
            signing_key = signing_key.encode("utf-8")
        self._signing_key = signing_key or None

        self._conflicts = _derive_conflict_keys(self._entities)
        for entity, key_fields in (conflict_keys or {}).items():
            if not key_fields:
                self._conflicts.pop(entity, None)
            else:
                existing = self._conflicts.get(entity, {})
                lifecycle = [str(s) for s in _as_list(
                    self._entities.get(entity, {}).get("fields", {})
                    .get("lifecycle"))]
                self._conflicts[entity] = {
                    "key_fields": list(key_fields),
                    "active_statuses": existing.get("active_statuses") or
                    [s for s in lifecycle
                     if s not in _TERMINAL_STATES] or lifecycle[:1],
                }

        with self._lock:
            self._db.executescript(_SCHEMA)
            stored = self._meta_get("node_id")
            if stored and node_id and stored != node_id:
                raise ValueError(
                    f"database already belongs to sync node {stored!r}; "
                    f"refusing to reopen it as {node_id!r} (copied DB?)")
            self.node_id = stored or node_id or ("node-" + uuid.uuid4().hex[:12])
            if not stored:
                self._meta_set("node_id", self.node_id)
            self._lamport = int(self._meta_get("lamport") or 0)
            self._next_sync_seq = int(self._meta_get("next_sync_seq") or 1)
            self._db.commit()

    # -- meta / clock ----------------------------------------------------

    def _meta_get(self, key):
        row = self._db.execute(
            "SELECT value FROM sync_meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def _meta_set(self, key, value):
        self._db.execute(
            "INSERT INTO sync_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)))

    def _persist_clock(self):
        self._meta_set("lamport", self._lamport)
        self._meta_set("next_sync_seq", self._next_sync_seq)

    def vector(self):
        """Contiguous per-origin sync_seq prefix this node holds.

        Safe to hand to a peer as ``export_events(since=vector)``:
        gaps from partial imports are never claimed.
        """
        with self._lock:
            self._stamp_local_events()
            rows = self._db.execute(
                "SELECT origin_node, sync_seq FROM sync_events "
                "ORDER BY origin_node, sync_seq").fetchall()
        vector = {}
        for origin, seq in rows:
            if seq == vector.get(origin, 0) + 1:
                vector[origin] = seq
        return vector

    def pending_for(self, peer_vector):
        """How many known events a peer at ``peer_vector`` is missing.

        This is the offline queue depth for that peer: events created
        while partitioned show up here until the next sync.
        """
        peer_vector = peer_vector or {}
        with self._lock:
            self._stamp_local_events()
            rows = self._db.execute(
                "SELECT origin_node, sync_seq FROM sync_events").fetchall()
        return sum(1 for origin, seq in rows
                   if seq > peer_vector.get(origin, 0))

    # -- executing locally -------------------------------------------------

    def grant_consent(self, actor, scope, limits=None, person_id=None,
                      tenant_id=None):
        """Record consent on this node's runtime.

        Consent grants are local authorisation state, like the
        runtime's other grants; the resulting operation event is what
        replicates. Delegating here keeps callers from reaching
        through ``node.runtime`` for a normal pre-operation step.
        """
        return self.runtime.grant_consent(
            actor, scope, limits=limits, person_id=person_id,
            tenant_id=self.tenant_id if tenant_id is None else tenant_id)

    def revoke_consent(self, consent_id, tenant_id=None):
        """Revoke a local consent grant by id."""
        return self.runtime.revoke_consent(
            consent_id,
            tenant_id=self.tenant_id if tenant_id is None else tenant_id)

    def execute(self, operation_name, actor, inputs=None, token=None,
                idempotency_key=None, consent=None, tenant_id=None,
                person_token=None):
        """Execute an operation locally and stamp it for replication.

        Same contract as ``WholeRuntime.execute``, plus the result gains
        ``sync: {event_id, lamport, record_uid}`` and, when the new
        record immediately loses a conflict the runtime did not refuse
        locally, ``sync_conflict: {...}`` with the record's effective
        status refreshed -- the caller is never told "confirmed" for a
        booking that resolution cancelled. (An invariant-enforcing
        runtime refuses a *local* double booking outright; sync
        resolution exists for conflicts created across a partition,
        where neither node could see the other, and import therefore
        applies record snapshots directly instead of re-executing.)
        """
        with self._lock:
            self._stamp_local_events()
            result = self.runtime.execute(
                operation_name, actor=actor, inputs=inputs, token=token,
                idempotency_key=idempotency_key, consent=consent,
                tenant_id=tenant_id if tenant_id is not None
                else self.tenant_id, person_token=person_token)
            seq = result.get("event_seq")
            if seq is None and not result.get("replayed"):
                row = self._db.execute(
                    "SELECT MAX(seq) AS s FROM events").fetchone()
                seq = row[0]
            consent_by_seq = {}
            if seq is not None and consent is not None:
                consent_by_seq[seq] = consent
            self._stamp_local_events(consent_by_seq=consent_by_seq)
            event = self._event_for_origin_seq(seq) if seq else None
            if event is None and idempotency_key:
                event = self._event_for_idempotency_key(str(idempotency_key))
            if event is not None:
                result["sync"] = {
                    "event_id": event["event_id"],
                    "lamport": event["lamport"],
                    "record_uid": event["effect"].get("record_uid"),
                }
            if result.get("record_id") is not None:
                fresh = self._record_by_local_id(result["record_id"])
                if fresh is not None:
                    result["record"] = fresh
                    conflict = fresh["data"].get("_sync", {}).get("conflict")
                    if conflict:
                        result["sync_conflict"] = conflict
            return result

    def _event_for_origin_seq(self, seq):
        row = self._db.execute(
            "SELECT payload_json FROM sync_events WHERE origin_node = ? "
            "AND origin_seq = ?", (self.node_id, seq)).fetchone()
        return json.loads(row[0]) if row else None

    def _event_for_idempotency_key(self, key):
        rows = self._db.execute(
            "SELECT payload_json FROM sync_events WHERE origin_node = ?",
            (self.node_id,)).fetchall()
        for (payload,) in rows:
            event = json.loads(payload)
            if event.get("idempotency_key") == key:
                return event
        return None

    def _record_by_local_id(self, local_id):
        row = self._db.execute(
            "SELECT * FROM records WHERE id = ?", (local_id,)).fetchone()
        return self.runtime._record_dict(row) if row else None

    # -- stamping local events (the offline queue) -------------------------

    def _consent_snapshot(self, actor, consent_ref, tenant_id=None):
        cols = {r[1] for r in self._db.execute(
            "PRAGMA table_info(consents)")}
        if "tenant_id" in cols:
            rows = self._db.execute(
                "SELECT scope, limits_json, revoked, tenant_id"
                " FROM consents WHERE actor = ? ORDER BY id",
                (actor,)).fetchall()
            rows = [r for r in rows if tenant_id is None
                    or r[3] == tenant_id]
        else:
            rows = self._db.execute(
                "SELECT scope, limits_json, revoked FROM consents "
                "WHERE actor = ? ORDER BY id", (actor,)).fetchall()
        grants = [{"scope": scope,
                   "limits": json.loads(limits or "{}"),
                   "revoked": bool(revoked)}
                  for scope, limits, revoked, *_ in rows]
        ref = consent_ref
        if ref is not None and not isinstance(ref, (str, int, float, bool,
                                                    dict, list)):
            ref = str(ref)
        return {"ref": ref, "grants": grants}

    def _effect_for(self, operation_name, result, event_id, ordering):
        """Record effect of a local event, from the runtime's result."""
        effect = {"kind": "none", "entity": None, "record_uid": None,
                  "snapshot": None, "intended_status": None}
        if not result.get("ok"):
            effect["kind"] = "denied"
            return effect
        op = self._operations.get(operation_name)
        record = result.get("record")
        if op is None or not record:
            effect["kind"] = "event"
            return effect
        text = str(op["fields"].get("effect", ""))
        entity = record["entity"]
        snapshot = {k: v for k, v in record["data"].items() if k != "_sync"}
        create = re.search(r"\bcreate\s+([A-Za-z_]\w*)", text)
        move = re.search(r"\bmove\s+([A-Za-z_]\w*)\s+to\s+([A-Za-z_]\w*)",
                         text)
        mark = re.search(r"\bmark\s+([A-Za-z_]\w*)\s+([A-Za-z_]\w*)", text)
        cancel = re.search(r"\bcancel\s+([A-Za-z_]\w*)", text, re.I)
        lifecycle = [str(s) for s in _as_list(
            self._entities.get(entity, {}).get("fields", {})
            .get("lifecycle"))]

        if create and create.group(1) == entity:
            uid = event_id
            intended = snapshot.get("status")
            self._upsert_mapping(uid, record["id"], entity, ordering,
                                 ordering, intended)
            effect.update(kind="create", entity=entity, record_uid=uid,
                          snapshot=snapshot, intended_status=intended)
            return effect

        if move or mark or cancel:
            if move:
                intended = move.group(2)
            elif cancel and not mark:
                intended = "cancelled"
            elif mark and mark.group(2) in lifecycle:
                intended = mark.group(2)
            else:  # mark <flag>: lifecycle status untouched
                intended = None
            mapping = self._mapping_by_local_id(record["id"])
            if mapping is None:
                uid = f"{self.node_id}:record:{record['id']}"
                self._upsert_mapping(
                    uid, record["id"], entity, ordering, ordering,
                    intended if intended is not None
                    else snapshot.get("status"))
            else:
                uid = mapping["record_uid"]
                if intended is None:
                    intended = mapping["intended_status"]
                self._db.execute(
                    "UPDATE sync_records SET intended_status = ?, "
                    "last_lamport = ?, last_node = ?, last_seq = ? "
                    "WHERE record_uid = ?",
                    (intended, ordering[0], ordering[1], ordering[2], uid))
            effect.update(kind="update", entity=entity, record_uid=uid,
                          snapshot=snapshot, intended_status=intended)
            return effect

        effect["kind"] = "event"
        return effect

    def _mapping_by_local_id(self, local_id):
        row = self._db.execute(
            "SELECT * FROM sync_records WHERE local_id = ?",
            (local_id,)).fetchone()
        return dict(row) if row else None

    def _mapping_by_uid(self, uid):
        row = self._db.execute(
            "SELECT * FROM sync_records WHERE record_uid = ?",
            (uid,)).fetchone()
        return dict(row) if row else None

    def _upsert_mapping(self, uid, local_id, entity, create_ordering,
                        last_ordering, intended):
        self._db.execute(
            "INSERT INTO sync_records (record_uid, local_id, entity, "
            "create_lamport, create_node, create_seq, intended_status, "
            "last_lamport, last_node, last_seq, conflict_winner) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL) "
            "ON CONFLICT(record_uid) DO UPDATE SET "
            "create_lamport = excluded.create_lamport, "
            "create_node = excluded.create_node, "
            "create_seq = excluded.create_seq",
            (uid, local_id, entity, create_ordering[0], create_ordering[1],
             create_ordering[2], intended, last_ordering[0],
             last_ordering[1], last_ordering[2]))

    def _stamp_local_events(self, consent_by_seq=None):
        """Stamp every unstamped local runtime event into the sync log.

        Caller must hold the lock. Idempotent; also synthesises a
        snapshot event for any orphan record (created before sync was
        attached with no surviving create event), then re-resolves
        conflicts and refreshes record mirrors.
        """
        consent_by_seq = consent_by_seq or {}
        rows = self._db.execute(
            "SELECT * FROM events WHERE "
            "(idempotency_key IS NULL OR idempotency_key NOT LIKE 'sync:%') "
            "AND (operation IS NULL OR operation NOT LIKE '__sync%') "
            "AND seq NOT IN (SELECT origin_seq FROM sync_events "
            "                WHERE origin_node = ? AND origin_seq IS NOT NULL) "
            "ORDER BY seq", (self.node_id,)).fetchall()
        for row in rows:
            self._lamport += 1
            sync_seq = self._next_sync_seq
            self._next_sync_seq += 1
            event_id = f"{self.node_id}:{sync_seq}"
            ordering = (self._lamport, self.node_id, sync_seq)
            result = json.loads(row["result_json"])
            effect = self._effect_for(row["operation"], result, event_id,
                                      ordering)
            event_tenant = row["tenant_id"] \
                if "tenant_id" in row.keys() else None
            if event_tenant is None:
                event_tenant = result.get("tenant_id") or (
                    (effect.get("snapshot") or {}).get("tenant_id"))
            idem = row["idempotency_key"]
            prefix = f"tenant:{event_tenant or ''}:"
            if isinstance(idem, str) and idem.startswith(prefix):
                idem = idem[len(prefix):]
            event = {
                "event_id": event_id,
                "origin_node": self.node_id,
                "origin_seq": row["seq"],
                "sync_seq": sync_seq,
                "lamport": self._lamport,
                "ts": row["ts"],
                "actor": row["actor"],
                "operation": row["operation"],
                "inputs": json.loads(row["inputs_json"]),
                "ok": bool(result.get("ok")),
                "error": result.get("error"),
                "note": result.get("note"),
                "idempotency_key": idem,
                "consent": self._consent_snapshot(
                    row["actor"], consent_by_seq.get(row["seq"]),
                    tenant_id=event_tenant),
                "deps": self._vector_unlocked(),
                "effect": effect,
            }
            if event_tenant is not None:
                event["tenant_id"] = event_tenant
            event["hash"] = _hash(event)
            self._insert_sync_event(event)

        orphans = self._db.execute(
            "SELECT * FROM records WHERE id NOT IN "
            "(SELECT local_id FROM sync_records) ORDER BY id").fetchall()
        for row in orphans:
            self._lamport += 1
            sync_seq = self._next_sync_seq
            self._next_sync_seq += 1
            event_id = f"{self.node_id}:{sync_seq}"
            ordering = (self._lamport, self.node_id, sync_seq)
            data = {k: v for k, v in json.loads(row["data_json"]).items()
                    if k != "_sync"}
            self._upsert_mapping(event_id, row["id"], row["entity"],
                                 ordering, ordering, data.get("status"))
            event = {
                "event_id": event_id, "origin_node": self.node_id,
                "origin_seq": None, "sync_seq": sync_seq,
                "lamport": self._lamport, "ts": row["created_at"],
                "actor": "system:sync", "operation": "__sync_snapshot__",
                "inputs": {}, "ok": True, "error": None,
                "note": "snapshot of pre-sync record",
                "idempotency_key": None,
                "consent": {"ref": None, "grants": []},
                "deps": self._vector_unlocked(),
                "effect": {"kind": "create", "entity": row["entity"],
                           "record_uid": event_id, "snapshot": data,
                           "intended_status": data.get("status")},
            }
            if data.get("tenant_id") is not None:
                event["tenant_id"] = data["tenant_id"]
            event["hash"] = _hash(event)
            self._insert_sync_event(event)

        self._persist_clock()
        self._resolve_and_refresh()
        self._db.commit()

    def _vector_unlocked(self):
        rows = self._db.execute(
            "SELECT origin_node, sync_seq FROM sync_events "
            "ORDER BY origin_node, sync_seq").fetchall()
        vector = {}
        for origin, seq in rows:
            if seq == vector.get(origin, 0) + 1:
                vector[origin] = seq
        return vector

    def _insert_sync_event(self, event):
        self._db.execute(
            "INSERT INTO sync_events (event_id, origin_node, origin_seq, "
            "sync_seq, lamport, payload_json) VALUES (?, ?, ?, ?, ?, ?)",
            (event["event_id"], event["origin_node"],
             event.get("origin_seq"), event["sync_seq"], event["lamport"],
             _canonical(event)))

    # -- conflict resolution ------------------------------------------------

    def _loser_status(self, entity):
        lifecycle = [str(s) for s in _as_list(
            self._entities.get(entity, {}).get("fields", {})
            .get("lifecycle"))]
        for candidate in ("cancelled", "archived", "conflict"):
            if candidate in lifecycle:
                return candidate
        return "conflict"

    def _resolve_and_refresh(self):
        """Recompute effective statuses + ``_sync`` mirrors. Lock held.

        Pure function of intended statuses and create ordering, so every
        node holding the same events computes the same winners, losers,
        and record data -- that is the convergence guarantee.
        """
        mappings = [dict(r) for r in self._db.execute(
            "SELECT * FROM sync_records").fetchall()]
        records = {}
        for mapping in mappings:
            row = self._db.execute(
                "SELECT * FROM records WHERE id = ?",
                (mapping["local_id"],)).fetchone()
            if row is not None:
                records[mapping["record_uid"]] = (
                    mapping, json.loads(row["data_json"]))

        winners = {}   # loser uid -> (winner uid, key dict, rule)
        groups = {}
        for uid, (mapping, data) in records.items():
            config = self._conflicts.get(mapping["entity"])
            if not config:
                continue
            if mapping["intended_status"] not in config["active_statuses"]:
                continue
            key = tuple(_canonical(data.get(f))
                        for f in config["key_fields"])
            groups.setdefault(
                (mapping["entity"], data.get("tenant_id"), key),
                []).append(uid)
        # Interval-overlap conflicts: same scope, overlapping TimeRanges
        # (10:00-11:00 vs 10:30-11:30 conflict even though slots differ).
        overlap_losers = set()
        by_entity = {}
        for uid, (mapping, data) in records.items():
            config = self._conflicts.get(mapping["entity"])
            if not config or not config.get("overlap"):
                continue
            if mapping["intended_status"] not in config["active_statuses"]:
                continue
            by_entity.setdefault(mapping["entity"], []).append(uid)
        for entity, uids in by_entity.items():
            config = self._conflicts[entity]
            spec = config["overlap"]
            from .typed import _record_interval, intervals_overlap
            ordered = sorted(
                uids,
                key=lambda u: (records[u][0]["create_lamport"],
                               records[u][0]["create_node"],
                               records[u][0]["create_seq"], u))
            kept = []
            for uid in ordered:
                data = records[uid][1]
                interval = _record_interval(config["entity_node"], data, spec)
                hit = None
                for other in kept:
                    odata = records[other][1]
                    if data.get("tenant_id") != odata.get("tenant_id"):
                        continue
                    if any(_canonical(data.get(f)) != _canonical(odata.get(f))
                           for f in spec.get("scope_fields", [])):
                        continue
                    oint = _record_interval(config["entity_node"], odata, spec)
                    if intervals_overlap(interval, oint):
                        hit = other
                        break
                if hit is None:
                    kept.append(uid)
                else:
                    overlap_losers.add(uid)
                    key_dict = {f: records[hit][1].get(f)
                                for f in config["key_fields"]}
                    winners[uid] = (hit, key_dict)
        for (entity, _tenant, key), uids in groups.items():
            if len(uids) < 2:
                continue
            ordered = sorted(
                uids,
                key=lambda u: (records[u][0]["create_lamport"],
                               records[u][0]["create_node"],
                               records[u][0]["create_seq"], u))
            winner = ordered[0]
            config = self._conflicts[entity]
            key_dict = {f: records[winner][1].get(f)
                        for f in config["key_fields"]}
            for loser in ordered[1:]:
                if loser not in winners:
                    winners[loser] = (winner, key_dict)

        for uid, (mapping, data) in records.items():
            entity = mapping["entity"]
            intended = mapping["intended_status"]
            previous_winner = mapping["conflict_winner"]
            if uid in winners:
                winner, key_dict = winners[uid]
                effective = self._loser_status(entity)
                conflict = {
                    "winner_record_uid": winner,
                    "loser_record_uid": uid,
                    "entity": entity,
                    "key": key_dict,
                    "rule": "earliest (lamport, origin_node, sync_seq) "
                            "create wins; loser cancelled, never deleted",
                    "intended_status": intended,
                }
                if previous_winner != winner:
                    self._append_conflict_audit(
                        "__sync_conflict__", uid, conflict,
                        f"sync:conflict:{uid}:{winner}")
            else:
                winner, conflict, effective = None, None, intended
                if previous_winner:
                    self._append_conflict_audit(
                        "__sync_conflict_resolved__", uid,
                        {"winner_record_uid": previous_winner,
                         "loser_record_uid": uid, "entity": entity,
                         "rule": "slot freed; earliest remaining "
                                 "booking confirmed again"},
                        f"sync:conflict-resolved:{uid}:{previous_winner}")
            if effective is not None:
                data["status"] = effective
            data["_sync"] = {
                "record_uid": uid,
                "origin_node": mapping["create_node"],
                "origin_event": uid,
                "lamport": mapping["create_lamport"],
                "intended_status": intended,
                "conflict": conflict,
            }
            self._db.execute(
                "UPDATE records SET data_json = ? WHERE id = ?",
                (json.dumps(data), mapping["local_id"]))
            self._db.execute(
                "UPDATE sync_records SET conflict_winner = ? "
                "WHERE record_uid = ?", (winner, uid))

    def _append_conflict_audit(self, operation, uid, conflict, key):
        result = {"ok": True, "operation": operation, "actor": "system:sync",
                  "note": f"{uid} conflict outcome recorded by sync",
                  "sync": conflict}
        self._db.execute(
            "INSERT OR IGNORE INTO events (ts, actor, operation, "
            "inputs_json, result_json, idempotency_key) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (_now(), "system:sync", operation, _canonical(conflict),
             _canonical(result), key))

    def conflicts(self):
        """Current conflict losers: auditable records that lost a slot."""
        with self._lock:
            self._stamp_local_events()
            rows = self._db.execute(
                "SELECT * FROM sync_records WHERE conflict_winner "
                "IS NOT NULL ORDER BY record_uid").fetchall()
            out = []
            for row in rows:
                record = self._record_by_local_id(row["local_id"])
                out.append({
                    "record_uid": row["record_uid"],
                    "winner_record_uid": row["conflict_winner"],
                    "entity": row["entity"],
                    "record": record,
                    "conflict": (record["data"].get("_sync", {})
                                 .get("conflict") if record else None),
                })
            return out

    # -- export / import ------------------------------------------------------

    def export_events(self, since=None, tenant_id=None):
        """Export the sync log as a JSON-serialisable envelope.

        ``since`` is either a peer vector (``{origin_node: sync_seq}``,
        from :meth:`vector`) for a delta export, an iterable of known
        ``event_id`` strings to exclude, or ``None`` for the full log.
        Includes events relayed from other nodes (gossip), so any node
        can bring any peer up to date.
        """
        with self._lock:
            self._stamp_local_events()
            rows = self._db.execute(
                "SELECT payload_json FROM sync_events").fetchall()
        events = [json.loads(r[0]) for r in rows]
        if isinstance(since, dict):
            events = [e for e in events
                      if e["sync_seq"] > since.get(e["origin_node"], 0)]
        elif since is not None:
            known = set(since)
            events = [e for e in events if e["event_id"] not in known]
        events.sort(key=_ordering)
        effective_tenant = tenant_id if tenant_id is not None \
            else self.tenant_id
        if effective_tenant is not None:
            events = [e for e in events
                      if e.get("tenant_id") == effective_tenant]
        if self._signing_key:
            from .security import sign_event
            events = [sign_event(e, self._signing_key) for e in events]
        envelope = {
            "format": FORMAT,
            "node_id": self.node_id,
            "graph_fingerprint": self.graph_fingerprint,
            "vector": self.vector(),
            "exported_at": _now(),
            "events": events,
        }
        if effective_tenant is not None:
            envelope["tenant_id"] = effective_tenant
        return envelope

    def import_events(self, payload, force=False, tenant_id=None):
        """Import an export envelope; idempotent, order-independent.

        Returns ``{applied, skipped_duplicates, rejected, conflicts}``.
        Malformed or hash-mismatched events are rejected individually
        (and not stored, so a corrected re-send can still apply); a
        graph-fingerprint mismatch raises ``ValueError`` unless
        ``force=True``.
        """
        if not isinstance(payload, dict) or \
                payload.get("format") != FORMAT:
            raise ValueError(f"not a {FORMAT} export envelope")
        if not force and payload.get("graph_fingerprint") not in (
                None, self.graph_fingerprint):
            raise ValueError(
                "export was made from a different graph "
                f"({payload.get('graph_fingerprint')!r} != "
                f"{self.graph_fingerprint!r}); pass force=True to "
                "import anyway")
        report = {"applied": 0, "skipped_duplicates": 0,
                  "rejected": [], "conflicts": []}
        effective_tenant = tenant_id if tenant_id is not None \
            else self.tenant_id
        if effective_tenant is not None:
            from .tenancy import filter_import_events
            filtered = filter_import_events(payload, effective_tenant)
            for rejected in filtered["rejected"]:
                report["rejected"].append({
                    "event_id": rejected["event_id"],
                    "reason": f"{rejected['code']}: "
                              f"{rejected['message']}"})
            payload = filtered["payload"]
        events = payload.get("events") or []
        events = sorted(events, key=lambda e: (
            e.get("lamport", 0), str(e.get("origin_node")),
            e.get("sync_seq", 0)))
        with self._lock:
            self._stamp_local_events()
            for event in events:
                problem = self._validate_event(event)
                if problem:
                    report["rejected"].append(
                        {"event_id": event.get("event_id")
                         if isinstance(event, dict) else None,
                         "reason": problem})
                    continue
                known = self._db.execute(
                    "SELECT 1 FROM sync_events WHERE event_id = ?",
                    (event["event_id"],)).fetchone()
                if known:
                    report["skipped_duplicates"] += 1
                    continue
                self._apply_remote_event(event)
                report["applied"] += 1
            self._persist_clock()
            self._resolve_and_refresh()
            self._db.commit()
        report["conflicts"] = [
            {"record_uid": c["record_uid"],
             "winner_record_uid": c["winner_record_uid"],
             "entity": c["entity"]} for c in self.conflicts()]
        return report

    def _validate_event(self, event):
        if not isinstance(event, dict):
            return "event is not an object"
        for field in ("event_id", "origin_node", "sync_seq", "lamport",
                      "operation", "effect", "hash"):
            if field not in event:
                return f"missing field {field!r}"
        # Type/range hardening (rc1 chaos lane): a forged or corrupt
        # event must never crash import or poison the persisted clock.
        for field in ("event_id", "origin_node", "operation", "hash"):
            if not isinstance(event[field], str) or not event[field] \
                    or len(event[field]) > 512:
                return f"field {field!r} must be a bounded string"
        for field in ("sync_seq", "lamport"):
            value = event[field]
            if isinstance(value, bool) or not isinstance(value, int) \
                    or value < 0 or value > 2**53:
                return f"field {field!r} must be a non-negative integer"
        if event["lamport"] > getattr(self, "_lamport", 0) + 1_000_000:
            return "lamport timestamp implausibly far ahead (clock poison refused)"
        if event["event_id"] != f"{event['origin_node']}:{event['sync_seq']}":
            return "event_id does not match origin_node:sync_seq"
        ts = event.get("ts")
        if ts is not None:
            if isinstance(ts, str):
                if len(ts) > 64:
                    return "field 'ts' must be a sane timestamp"
                try:
                    datetime.fromisoformat(ts.replace("Z", "+00:00"))
                except ValueError:
                    return "field 'ts' must be a sane timestamp"
            elif isinstance(ts, bool) or not isinstance(ts, (int, float)) \
                    or not (0 <= ts <= 4102444800):
                return "field 'ts' must be a sane epoch timestamp"
        if not isinstance(event["effect"], dict):
            return "field 'effect' must be an object"
        if self._signing_key:
            from .security import verify_event
            if not verify_event(event, self._signing_key):
                return ("signature missing or invalid (forged or "
                        "unsigned sync event rejected)")
        unsigned = {k: v for k, v in event.items()
                    if k not in ("hash", "signature")}
        if _hash(unsigned) != event["hash"]:
            return "hash mismatch (corrupt or tampered payload)"
        effect = event.get("effect") or {}
        if effect.get("kind") in ("create", "update"):
            if effect.get("entity") not in self._entities:
                return f"unknown entity {effect.get('entity')!r}"
            if not effect.get("record_uid") or \
                    not isinstance(effect.get("snapshot"), dict):
                return "create/update effect missing record snapshot"
        return None

    def _apply_remote_event(self, event):
        """Apply one validated remote event. Lock held."""
        ordering = _ordering(event)
        self._lamport = max(self._lamport, event["lamport"])
        effect = event["effect"]
        local_id = None
        if effect.get("kind") in ("create", "update"):
            uid = effect["record_uid"]
            snapshot = {k: v for k, v in effect["snapshot"].items()
                        if k != "_sync"}
            intended = effect.get("intended_status")
            mapping = self._mapping_by_uid(uid)
            if mapping is None:
                if intended is not None:
                    snapshot["status"] = intended
                cur = self._db.execute(
                    "INSERT INTO records (entity, data_json, created_at) "
                    "VALUES (?, ?, ?)",
                    (effect["entity"], json.dumps(snapshot),
                     event.get("ts") or _now()))
                local_id = cur.lastrowid
                self._upsert_mapping(uid, local_id, effect["entity"],
                                     ordering, ordering,
                                     intended if intended is not None
                                     else snapshot.get("status"))
            else:
                local_id = mapping["local_id"]
                last = (mapping["last_lamport"], mapping["last_node"],
                        mapping["last_seq"])
                if effect["kind"] == "create":
                    # Create identity/ordering is authoritative even if
                    # an update upserted the record first; never let
                    # the create snapshot downgrade newer state.
                    self._db.execute(
                        "UPDATE sync_records SET create_lamport = ?, "
                        "create_node = ?, create_seq = ? "
                        "WHERE record_uid = ?",
                        (ordering[0], ordering[1], ordering[2], uid))
                    if ordering >= last:
                        self._write_snapshot(local_id, snapshot, intended,
                                             ordering, uid)
                elif ordering > last:
                    self._write_snapshot(local_id, snapshot, intended,
                                         ordering, uid)
                # else: stale update, state already newer -- audit only.

        result = {
            "ok": bool(event.get("ok")),
            "operation": event["operation"],
            "actor": event.get("actor"),
            "note": event.get("note"),
            "replayed": False,
            "sync": {
                "event_id": event["event_id"],
                "origin_node": event["origin_node"],
                "lamport": event["lamport"],
                "record_uid": effect.get("record_uid"),
                "consent": event.get("consent"),
                "original_idempotency_key": event.get("idempotency_key"),
                "imported": True,
            },
        }
        if event.get("error"):
            result["error"] = event["error"]
        if local_id is not None:
            result["record_id"] = local_id
            record = self._record_by_local_id(local_id)
            if record is not None:
                result["record"] = record
        event_cols = {r[1] for r in self._db.execute(
            "PRAGMA table_info(events)")}
        if "tenant_id" in event_cols:
            self._db.execute(
                "INSERT OR IGNORE INTO events (ts, actor, operation, "
                "inputs_json, result_json, idempotency_key, tenant_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (event.get("ts") or _now(), event.get("actor"),
                 event["operation"],
                 _canonical(event.get("inputs") or {}),
                 _canonical(result), f"sync:{event['event_id']}",
                 event.get("tenant_id")))
        else:
            self._db.execute(
                "INSERT OR IGNORE INTO events (ts, actor, operation, "
                "inputs_json, result_json, idempotency_key) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (event.get("ts") or _now(), event.get("actor"),
                 event["operation"],
                 _canonical(event.get("inputs") or {}),
                 _canonical(result), f"sync:{event['event_id']}"))
        self._insert_sync_event(event)

    def _write_snapshot(self, local_id, snapshot, intended, ordering, uid):
        data = dict(snapshot)
        if intended is not None:
            data["status"] = intended
        self._db.execute(
            "UPDATE records SET data_json = ? WHERE id = ?",
            (json.dumps(data), local_id))
        self._db.execute(
            "UPDATE sync_records SET intended_status = ?, "
            "last_lamport = ?, last_node = ?, last_seq = ? "
            "WHERE record_uid = ?",
            (intended, ordering[0], ordering[1], ordering[2], uid))

    # -- file transport -------------------------------------------------------

    def export_to_file(self, path, since=None):
        """Write an export envelope to ``path`` as JSON; returns it."""
        payload = self.export_events(since=since)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, sort_keys=True)
        return payload

    def import_from_file(self, path, force=False):
        """Import an export envelope previously written to ``path``."""
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        return self.import_events(payload, force=force)

    # -- state / convergence ---------------------------------------------------

    def canonical_state(self, tenant_id=None):
        """Replicated state, canonicalised for comparison.

        Records sorted by ``record_uid`` with their full data
        (including deterministic ``_sync`` metadata). Local ids and
        timestamps are excluded -- they legitimately differ per node.
        """
        with self._lock:
            self._stamp_local_events()
            rows = self._db.execute(
                "SELECT sr.record_uid, sr.entity, r.data_json "
                "FROM sync_records sr JOIN records r "
                "ON r.id = sr.local_id ORDER BY sr.record_uid").fetchall()
        effective_tenant = tenant_id if tenant_id is not None \
            else self.tenant_id
        records = [{"record_uid": uid, "entity": entity,
                    "data": json.loads(data_json)}
                   for uid, entity, data_json in rows]
        if effective_tenant is not None:
            records = [r for r in records
                       if r["data"].get("tenant_id")
                       == effective_tenant]
        return {"records": records}

    def state_hash(self):
        """SHA-256 of :meth:`canonical_state`; equal hashes = converged."""
        return _hash(self.canonical_state())

    def records(self, entity=None, tenant_id=None):
        """Runtime records after stamping/resolution (effective status)."""
        with self._lock:
            self._stamp_local_events()
        return self.runtime.list_records(
            entity, tenant_id=tenant_id if tenant_id is not None
            else self.tenant_id)

    def sync_with(self, other):
        """Bidirectional sync with ``other``; see :func:`sync_nodes`."""
        return sync_nodes(self, other)

    def close(self):
        self.runtime.close()


def export_events(node, since=None, tenant_id=None):
    """Export ``node``'s sync log envelope (see SyncNode.export_events)."""
    return node.export_events(since=since, tenant_id=tenant_id)


def import_events(node, payload, force=False, tenant_id=None):
    """Import an export envelope into ``node`` (see SyncNode.import_events)."""
    return node.import_events(payload, force=force,
                              tenant_id=tenant_id)


def state_hash(node):
    """Convergence hash of ``node`` (see SyncNode.state_hash)."""
    return node.state_hash()


def sync_nodes(a, b):
    """Push/pull between two nodes until both hold the union of events.

    Both exports are taken *before* either import (a simultaneous
    exchange, exactly what reconnecting after a partition does), then
    each imports the other's log and re-resolves conflicts. Because
    resolution is a pure function of the event set, one exchange
    converges both nodes; calling again is a no-op.

    Returns ``{a_to_b, b_to_a, converged, state_hash_a, state_hash_b,
    conflicts}`` where the directional values are import reports.
    """
    if a.node_id == b.node_id:
        raise ValueError(
            f"both nodes claim id {a.node_id!r}; sync needs two "
            "distinct node identities")
    export_a = a.export_events(since=b.vector())
    export_b = b.export_events(since=a.vector())
    report_b = b.import_events(export_a)
    report_a = a.import_events(export_b)
    hash_a, hash_b = a.state_hash(), b.state_hash()
    return {
        "a_to_b": report_b,
        "b_to_a": report_a,
        "converged": hash_a == hash_b,
        "state_hash_a": hash_a,
        "state_hash_b": hash_b,
        "conflicts": a.conflicts(),
    }


def open_node(graph, db_path, node_id=None, conflict_keys=None,
              require_auth=False, signing_key=None, tenant_id=None,
              multi_tenant=False, require_tenant=False):
    """Convenience for CLI wiring: runtime + SyncNode in one call."""
    from .runtime import WholeRuntime
    runtime = WholeRuntime(graph, db_path=db_path,
                           require_auth=require_auth,
                           multi_tenant=multi_tenant
                           or tenant_id is not None,
                           require_tenant=require_tenant)
    return SyncNode(runtime, node_id=node_id,
                    conflict_keys=conflict_keys,
                    signing_key=signing_key, tenant_id=tenant_id)
