"""Multi-tenancy isolation for Whole (v0.8 lane 2).

Stdlib only, local only. A *tenant* is an isolation boundary inside one
product deployment: records, identity roles and sync events belonging
to tenant A must never be readable, writable, listable or importable
as tenant B, even when the same person, entity name and record id
exist on both sides. Everything here fails closed: an untagged record
or sync event belongs to *no* tenant and is refused/filtered out,
never treated as shared.

Pieces
------
- :class:`TenantStore` -- SQLite-backed (``":memory:"`` by default, or
  a file path / an existing ``sqlite3.Connection`` the coordinator
  owns) tenants, tenant-scoped person->actor roles, and a
  tenant-scoped record table demonstrating/enforcing the scoping the
  runtime must apply. JSON ``export_state`` / ``import_state``.
- Pure scoping helpers -- :func:`scoped_key` / :func:`parse_scoped_key`,
  :func:`stamp_record`, :func:`record_tenant`, :func:`filter_records`,
  :func:`assert_same_tenant`, :func:`assert_record_tenant`.
- Tenant-scoped identity -- roles live in the store keyed by
  ``(tenant_id, person_id, product, actor_role)``, plus wrappers that
  scope an existing ``whole.identity.IdentityStore`` by encoding the
  tenant into its product dimension (:func:`scoped_product`), so a
  role granted in tenant A confers nothing in tenant B even before
  the runtime grows a native tenant column.
- Tenant-scoped sync -- :func:`tag_sync_event` /
  :func:`tag_sync_envelope` stamp the ``whole-sync/1`` envelope shape
  from ``whole/sync.py``; :func:`filter_import_events` rejects
  foreign-tenant, untagged and snapshot-smuggled events before the
  coordinator hands the filtered envelope to ``SyncNode.import_events``.

Coordinator integration points (runtime/identity/sync/CLI are wired
by the coordinator, not here)
------------------------------------------------------------------
1. Runtime: resolve the tenant once per request (host/subdomain or an
   authenticated claim -- never a client-supplied body field alone),
   build a :class:`TenantContext` via ``store.context(...)``, stamp
   every created record with :func:`stamp_record`, filter every read
   with :func:`filter_records` (or a ``tenant_id`` column + the
   :func:`scoped_key` uniqueness), and call
   :func:`assert_record_tenant` before any move/mark/mutation of an
   identified record. Map :class:`TenancyError` codes to HTTP:
   ``cross_tenant_access`` -> 404 externally (do not confirm the
   record exists in another tenant), ``tenant_suspended`` -> 403,
   ``tenant_unknown`` -> 404, ``tenant_role_denied`` -> 403.
2. Identity: assign/check roles through ``store.assign_role`` /
   ``store.require_role``, or through
   :func:`assign_identity_role` / :func:`require_identity_role` when
   reusing ``IdentityStore`` (its product key becomes
   ``"<product>@<tenant_id>"``). Capability grants should use the
   same scoped product string so grants cannot bleed either.
3. Sync: tag on export (``tag_sync_envelope(payload, tenant_id)``),
   filter on import (``filter_import_events(payload, tenant_id)``)
   and import only ``result["payload"]``; log ``result["rejected"]``.
   Tagging is not authentication -- keep sync HMAC signing
   (``whole/security.py``) on; the tenant tag decides *where* a
   verified event may land, the signature decides *whether* it is
   genuine.
4. CLI: ``whole tenants list|create|suspend`` can be thin wrappers
   over :class:`TenantStore` on the runtime database file.

Honest limits
-------------
- This is an isolation layer, not a hosted control plane: no tenant
  provisioning workflow, billing, per-tenant encryption keys or
  row-level security in SQLite itself. Enforcement is in this code
  and in the coordinator call sites above; a coordinator path that
  skips the helpers skips the isolation.
- ``get_record``/``update_record``/``delete_record`` distinguish
  "exists in another tenant" (``cross_tenant_access``) from "does
  not exist" (``record_unknown``) for local diagnostics. That is an
  existence oracle if surfaced verbatim over HTTP -- map both to the
  same external 404 (see integration point 1).
- One process owns a store connection, mirroring the runtime.
"""
import copy
import json
import re
import sqlite3
import threading
import time
import uuid
from urllib.parse import quote, unquote

__all__ = [
    "TenancyError", "TenantStore", "TenantContext", "FORMAT",
    "validate_tenant_id", "scoped_key", "parse_scoped_key",
    "record_tenant", "stamp_record", "filter_records",
    "assert_same_tenant", "assert_record_tenant",
    "scoped_product", "assign_identity_role", "identity_roles_for",
    "require_identity_role", "tag_sync_event", "tag_sync_envelope",
    "assert_sync_event_tenant", "filter_import_events",
]

FORMAT = "whole-tenancy/1"
_TENANT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
_STATUSES = ("active", "suspended")
_HTTP = {
    "tenant_unknown": 404, "record_unknown": 404,
    "cross_tenant_access": 403, "foreign_tenant_event": 403,
    "tenant_role_denied": 403, "tenant_suspended": 403,
    "tenant_exists": 409, "invalid_tenant": 422,
    "tenant_tag_missing": 422, "invalid_tenancy_state": 422,
}


class TenancyError(Exception):
    """Structured tenancy refusal: stable ``code`` + human message.

    ``to_dict()`` mirrors the runtime error shape
    ``{code, message, ...details}``; ``http_status`` is a suggested
    mapping (see the module docstring on mapping
    ``cross_tenant_access`` to an external 404).
    """

    def __init__(self, code, message, **details):
        self.code = code
        self.details = details
        self.http_status = _HTTP.get(code, 400)
        super().__init__(f"{code}: {message}")

    def to_dict(self):
        return {"code": self.code, "message": str(self), **self.details}


def _require_str(value, field):
    if not isinstance(value, str) or not value.strip():
        raise TenancyError("invalid_tenant",
                           f"{field} must be a non-empty string")
    return value.strip()


def validate_tenant_id(tenant_id):
    """Return the canonical tenant id or raise ``invalid_tenant``.

    Ids are lowercase slugs (``acme-barbers``): safe in hostnames,
    scoped keys, product strings and URLs without escaping surprises.
    """
    if not isinstance(tenant_id, str) \
            or not _TENANT_ID_RE.match(tenant_id):
        raise TenancyError(
            "invalid_tenant",
            f"tenant_id {tenant_id!r} must match [a-z][a-z0-9-]{{0,63}}",
            tenant_id=tenant_id if isinstance(tenant_id, str) else None)
    return tenant_id


# ----------------------------------------------------------------------
# Pure scoping helpers
# ----------------------------------------------------------------------

def scoped_key(tenant_id, entity, record_id):
    """Globally unique, tenant-prefixed record key.

    ``scoped_key("acme", "Booking", 7)`` ->
    ``"tenant:acme:entity:Booking:id:7"``. Parts are URL-quoted so a
    crafted entity/id containing ``:`` cannot forge another tenant's
    prefix. Use as a uniqueness key / cache key / sync record uid
    prefix wherever bare ``(entity, id)`` was used before.
    """
    validate_tenant_id(tenant_id)
    entity = _require_str(entity, "entity")
    if record_id is None or str(record_id) == "":
        raise TenancyError("invalid_tenant", "record_id is required")
    return "tenant:{}:entity:{}:id:{}".format(
        quote(tenant_id, safe=""), quote(entity, safe=""),
        quote(str(record_id), safe=""))


def parse_scoped_key(key):
    """Inverse of :func:`scoped_key`; ``None`` for foreign shapes."""
    if not isinstance(key, str):
        return None
    parts = key.split(":")
    if len(parts) != 6 or parts[0] != "tenant" or parts[2] != "entity" \
            or parts[4] != "id":
        return None
    tenant_id, entity, record_id = (unquote(parts[1]), unquote(parts[3]),
                                    unquote(parts[5]))
    try:
        validate_tenant_id(tenant_id)
    except TenancyError:
        return None
    if not entity or not record_id:
        return None
    return {"tenant_id": tenant_id, "entity": entity,
            "record_id": record_id}


def record_tenant(record):
    """Tenant id stamped on a record, or ``None`` (untagged).

    Accepts the runtime shape ``{id, entity, data: {tenant_id}}`` and
    flat records ``{tenant_id: ...}`` (also ``_tenant_id``). If both
    levels carry a tag and they disagree, the record is treated as
    untagged-forged and ``None`` is returned -- callers fail closed.
    """
    if not isinstance(record, dict):
        return None
    tags = set()
    for holder in (record, record.get("data")):
        if isinstance(holder, dict):
            for field in ("tenant_id", "_tenant_id"):
                if holder.get(field) is not None:
                    tags.add(str(holder[field]))
    if len(tags) != 1:
        return None
    tag = tags.pop()
    return tag if _TENANT_ID_RE.match(tag) else None


def stamp_record(record, tenant_id):
    """Copy of ``record`` stamped for ``tenant_id`` (both levels).

    Refuses to re-stamp a record already tagged for another tenant:
    that is exactly the cross-tenant write attack, so it raises
    ``cross_tenant_access`` instead of quietly moving the record.
    """
    validate_tenant_id(tenant_id)
    if not isinstance(record, dict):
        raise TenancyError("invalid_tenant", "record must be a dict")
    existing = record_tenant(record)
    # A forged/conflicting tag reads as None; check raw tags too so a
    # conflict cannot be laundered into a fresh stamp.
    raw = {str(h[f]) for h in (record, record.get("data"))
           if isinstance(h, dict) for f in ("tenant_id", "_tenant_id")
           if h.get(f) is not None}
    if raw and raw != {tenant_id}:
        raise TenancyError(
            "cross_tenant_access",
            "record is already tagged for a different tenant; "
            "refusing to re-stamp it",
            tenant_id=tenant_id)
    stamped = copy.deepcopy(record)
    stamped["tenant_id"] = tenant_id
    if isinstance(stamped.get("data"), dict):
        stamped["data"]["tenant_id"] = tenant_id
    return stamped


def assert_same_tenant(expected_tenant_id, actual_tenant_id, *,
                       what="record"):
    """Raise ``cross_tenant_access`` unless both tags match exactly.

    ``None`` on either side fails closed (untagged is not shared).
    """
    validate_tenant_id(expected_tenant_id)
    if actual_tenant_id != expected_tenant_id:
        raise TenancyError(
            "cross_tenant_access",
            f"{what} does not belong to tenant "
            f"{expected_tenant_id!r}; access refused",
            tenant_id=expected_tenant_id)
    return True


def assert_record_tenant(record, tenant_id, *, what="record"):
    """Raise unless ``record`` is stamped for ``tenant_id``."""
    return assert_same_tenant(tenant_id, record_tenant(record),
                              what=what)


def filter_records(records, tenant_id):
    """Only the records stamped for ``tenant_id`` (untagged excluded).

    The list-path isolation primitive: a coordinator list endpoint
    that forgets a WHERE clause still cannot leak if it passes its
    rows through here.
    """
    validate_tenant_id(tenant_id)
    return [r for r in (records or []) if record_tenant(r) == tenant_id]


# ----------------------------------------------------------------------
# Tenant-scoped identity over whole.identity (duck-typed)
# ----------------------------------------------------------------------

def scoped_product(product, tenant_id):
    """Product key encoding the tenant: ``"Barbershop@acme"``.

    ``IdentityStore`` scopes roles/grants by product string, so this
    one encoding makes every existing identity check tenant-scoped
    with no identity-module change.
    """
    validate_tenant_id(tenant_id)
    return f"{_require_str(product, 'product')}@{tenant_id}"


def assign_identity_role(identity_store, tenant_id, person_id, product,
                         actor_role, **kw):
    """Assign an actor role in one tenant only (via scoped product)."""
    return identity_store.assign_role(
        person_id, scoped_product(product, tenant_id), actor_role, **kw)


def identity_roles_for(identity_store, tenant_id, person_id, product):
    """Live roles ``person_id`` holds in this tenant (and no other)."""
    return identity_store.roles_for(
        person_id, scoped_product(product, tenant_id))


def require_identity_role(identity_store, tenant_id, person_id, product,
                          actor_role):
    """Raise ``tenant_role_denied`` unless the role is held *here*."""
    if actor_role not in identity_roles_for(
            identity_store, tenant_id, person_id, product):
        raise TenancyError(
            "tenant_role_denied",
            f"person {person_id!r} holds no {actor_role!r} role in "
            f"tenant {tenant_id!r}; roles do not carry across tenants",
            tenant_id=tenant_id, person_id=person_id,
            actor_role=actor_role)
    return True


# ----------------------------------------------------------------------
# Tenant-scoped sync events (whole-sync/1 envelope shape)
# ----------------------------------------------------------------------

def _event_snapshot_tenant(event):
    effect = event.get("effect") if isinstance(event, dict) else None
    snapshot = effect.get("snapshot") if isinstance(effect, dict) else None
    if isinstance(snapshot, dict) and snapshot.get("tenant_id") is not None:
        return str(snapshot["tenant_id"])
    return None


def tag_sync_event(event, tenant_id):
    """Copy of one sync event tagged for ``tenant_id``.

    Tags the event and its record snapshot. Refuses (rather than
    re-tags) an event/snapshot already carrying another tenant.
    Note: tagging changes the event body, so tag *before* the sync
    layer hashes/signs it, or re-sign after tagging -- see the
    coordinator note in the module docstring.
    """
    validate_tenant_id(tenant_id)
    if not isinstance(event, dict):
        raise TenancyError("invalid_tenant", "sync event must be a dict")
    for tag in (event.get("tenant_id"), _event_snapshot_tenant(event)):
        if tag is not None and str(tag) != tenant_id:
            raise TenancyError(
                "foreign_tenant_event",
                "sync event is already tagged for a different "
                "tenant; refusing to re-tag it",
                tenant_id=tenant_id,
                event_id=event.get("event_id"))
    tagged = copy.deepcopy(event)
    tagged["tenant_id"] = tenant_id
    effect = tagged.get("effect")
    if isinstance(effect, dict) and isinstance(
            effect.get("snapshot"), dict):
        effect["snapshot"]["tenant_id"] = tenant_id
    return tagged


def tag_sync_envelope(payload, tenant_id):
    """Copy of a ``whole-sync/1`` envelope with every event tagged."""
    validate_tenant_id(tenant_id)
    if not isinstance(payload, dict) \
            or not isinstance(payload.get("events"), list):
        raise TenancyError("invalid_tenant",
                           "sync payload must be an envelope dict "
                           "with an events list")
    if payload.get("tenant_id") not in (None, tenant_id):
        raise TenancyError(
            "foreign_tenant_event",
            "sync envelope is tagged for a different tenant",
            tenant_id=tenant_id)
    tagged = copy.deepcopy(payload)
    tagged["tenant_id"] = tenant_id
    tagged["events"] = [tag_sync_event(e, tenant_id)
                        for e in payload["events"]]
    return tagged


def assert_sync_event_tenant(event, tenant_id):
    """Raise unless the event *and* its snapshot belong to the tenant.

    Checking the snapshot too stops the smuggle where the envelope
    tag matches but the record inside belongs to another tenant.
    """
    validate_tenant_id(tenant_id)
    if not isinstance(event, dict) or event.get("tenant_id") is None:
        raise TenancyError(
            "tenant_tag_missing",
            "sync event carries no tenant tag; untagged events are "
            "refused, never treated as shared",
            tenant_id=tenant_id,
            event_id=event.get("event_id") if isinstance(event, dict)
            else None)
    assert_same_tenant(tenant_id, str(event["tenant_id"]),
                       what="sync event")
    snapshot_tag = _event_snapshot_tenant(event)
    if snapshot_tag is not None:
        assert_same_tenant(tenant_id, snapshot_tag,
                           what="sync event record snapshot")
    return True


def filter_import_events(payload, tenant_id):
    """Split a sync envelope into importable vs rejected events.

    Returns ``{"payload": filtered_envelope, "accepted": [event_id],
    "rejected": [{"event_id", "code", "message"}]}``. Foreign-tenant,
    untagged and snapshot-smuggled events are rejected individually
    (one bad event does not poison the batch, and rejected events are
    never silently dropped -- the coordinator logs them). The
    filtered envelope keeps the original envelope fields so
    ``SyncNode.import_events`` accepts it unchanged.
    """
    validate_tenant_id(tenant_id)
    if not isinstance(payload, dict) \
            or not isinstance(payload.get("events"), list):
        raise TenancyError("invalid_tenant",
                           "sync payload must be an envelope dict "
                           "with an events list")
    accepted, rejected, kept = [], [], []
    envelope_tag = payload.get("tenant_id")
    for event in payload["events"]:
        event_id = event.get("event_id") if isinstance(event, dict) \
            else None
        try:
            if envelope_tag is not None \
                    and str(envelope_tag) != tenant_id:
                raise TenancyError(
                    "foreign_tenant_event",
                    "sync envelope is tagged for a different tenant",
                    tenant_id=tenant_id, event_id=event_id)
            assert_sync_event_tenant(event, tenant_id)
        except TenancyError as exc:
            code = exc.code
            if code == "cross_tenant_access":
                code = "foreign_tenant_event"
            rejected.append({"event_id": event_id, "code": code,
                             "message": str(exc)})
            continue
        accepted.append(event_id)
        kept.append(copy.deepcopy(event))
    filtered = {k: copy.deepcopy(v) for k, v in payload.items()
                if k != "events"}
    filtered["tenant_id"] = tenant_id
    filtered["events"] = kept
    return {"payload": filtered, "accepted": accepted,
            "rejected": rejected}


# ----------------------------------------------------------------------
# Tenant context + store
# ----------------------------------------------------------------------

class TenantContext:
    """Resolved per-request tenant (+ person/roles) for coordinators.

    Build via :meth:`TenantStore.context`; pass around instead of a
    bare tenant id so a handler cannot accidentally mix the tenant it
    authenticated with the tenant a record belongs to.
    """

    __slots__ = ("tenant_id", "person_id", "product", "roles")

    def __init__(self, tenant_id, person_id=None, product=None,
                 roles=()):
        self.tenant_id = validate_tenant_id(tenant_id)
        self.person_id = person_id
        self.product = product
        self.roles = tuple(roles or ())

    def assert_record(self, record, *, what="record"):
        return assert_record_tenant(record, self.tenant_id, what=what)

    def filter(self, records):
        return filter_records(records, self.tenant_id)

    def stamp(self, record):
        return stamp_record(record, self.tenant_id)

    def key(self, entity, record_id):
        return scoped_key(self.tenant_id, entity, record_id)

    def require_role(self, actor_role):
        if actor_role not in self.roles:
            raise TenancyError(
                "tenant_role_denied",
                f"person {self.person_id!r} holds no {actor_role!r} "
                f"role in tenant {self.tenant_id!r}",
                tenant_id=self.tenant_id, person_id=self.person_id,
                actor_role=actor_role)
        return True

    def to_dict(self):
        return {"tenant_id": self.tenant_id,
                "person_id": self.person_id, "product": self.product,
                "roles": list(self.roles)}

    def __repr__(self):
        return (f"TenantContext(tenant_id={self.tenant_id!r}, "
                f"person_id={self.person_id!r}, roles={self.roles!r})")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
    tenant_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    product TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tenant_roles (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    person_id TEXT NOT NULL,
    product TEXT,
    actor_role TEXT NOT NULL,
    assigned_by TEXT,
    revoked INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    expires_at REAL
);
CREATE TABLE IF NOT EXISTS tenant_records (
    scoped_key TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    entity TEXT NOT NULL,
    record_id TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (tenant_id, entity, record_id)
);
"""


class TenantStore:
    """Tenants, tenant-scoped roles and tenant-scoped records (SQLite).

    ``db_path`` is ``":memory:"`` (default), a file path, or an
    existing ``sqlite3.Connection`` (e.g. the runtime's, so tenant
    tables live beside ``records``/``events``; the store then does
    not close it). ``clock`` is injectable for tests. All returned
    dicts are copies.
    """

    def __init__(self, db_path=":memory:", clock=time.time):
        self._clock = clock
        self._lock = threading.RLock()
        self._owns_db = not isinstance(db_path, sqlite3.Connection)
        self._db = db_path if not self._owns_db else sqlite3.connect(
            db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(_SCHEMA)
            self._db.commit()

    def close(self):
        with self._lock:
            if self._owns_db:
                self._db.close()

    # -- tenants ---------------------------------------------------------

    def create_tenant(self, name, tenant_id=None, product=None,
                      metadata=None):
        """Create an active tenant; duplicate ids are refused."""
        name = _require_str(name, "name")
        tenant_id = validate_tenant_id(
            tenant_id or ("tenant-" + uuid.uuid4().hex[:12]))
        if metadata is not None and not isinstance(metadata, dict):
            raise TenancyError("invalid_tenant",
                               "metadata must be a dict or None")
        with self._lock:
            if self._tenant_row(tenant_id) is not None:
                raise TenancyError(
                    "tenant_exists",
                    f"tenant {tenant_id!r} already exists",
                    tenant_id=tenant_id)
            self._db.execute(
                "INSERT INTO tenants (tenant_id, name, product, status,"
                " metadata_json, created_at) VALUES (?, ?, ?, 'active',"
                " ?, ?)",
                (tenant_id, name, product,
                 json.dumps(metadata or {}), self._clock()))
            self._db.commit()
            return self.get_tenant(tenant_id)

    def _tenant_row(self, tenant_id):
        return self._db.execute(
            "SELECT * FROM tenants WHERE tenant_id = ?",
            (tenant_id,)).fetchone()

    @staticmethod
    def _tenant_dict(row):
        return {"tenant_id": row["tenant_id"], "name": row["name"],
                "product": row["product"], "status": row["status"],
                "metadata": json.loads(row["metadata_json"] or "{}"),
                "created_at": row["created_at"]}

    def get_tenant(self, tenant_id):
        validate_tenant_id(tenant_id)
        with self._lock:
            row = self._tenant_row(tenant_id)
            return self._tenant_dict(row) if row else None

    def list_tenants(self, status=None):
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM tenants ORDER BY tenant_id").fetchall()
            tenants = [self._tenant_dict(r) for r in rows]
        if status is not None:
            tenants = [t for t in tenants if t["status"] == status]
        return tenants

    def require_tenant(self, tenant_id, *, active=True):
        """Tenant dict or raise ``tenant_unknown``/``tenant_suspended``."""
        validate_tenant_id(tenant_id)
        tenant = self.get_tenant(tenant_id)
        if tenant is None:
            raise TenancyError("tenant_unknown",
                               f"no tenant {tenant_id!r}",
                               tenant_id=tenant_id)
        if active and tenant["status"] != "active":
            raise TenancyError(
                "tenant_suspended",
                f"tenant {tenant_id!r} is {tenant['status']}; "
                "access is refused until reactivated",
                tenant_id=tenant_id)
        return tenant

    def set_tenant_status(self, tenant_id, status):
        if status not in _STATUSES:
            raise TenancyError(
                "invalid_tenant",
                f"status must be one of {_STATUSES}, got {status!r}")
        with self._lock:
            self.require_tenant(tenant_id, active=False)
            self._db.execute(
                "UPDATE tenants SET status = ? WHERE tenant_id = ?",
                (status, tenant_id))
            self._db.commit()
            return self.get_tenant(tenant_id)

    def suspend_tenant(self, tenant_id):
        return self.set_tenant_status(tenant_id, "suspended")

    def reactivate_tenant(self, tenant_id):
        return self.set_tenant_status(tenant_id, "active")

    # -- tenant-scoped identity roles -------------------------------------

    def _expiry(self, ttl_seconds, expires_at):
        if ttl_seconds is not None and expires_at is not None:
            raise TenancyError("invalid_tenant",
                               "pass ttl_seconds or expires_at, "
                               "not both")
        if ttl_seconds is not None:
            if ttl_seconds <= 0:
                raise TenancyError("invalid_tenant",
                                   "ttl_seconds must be positive")
            return self._clock() + ttl_seconds
        return expires_at

    def assign_role(self, tenant_id, person_id, actor_role,
                    product=None, assigned_by=None, ttl_seconds=None,
                    expires_at=None):
        """Grant ``actor_role`` to a person *in this tenant only*.

        Idempotent for a live identical assignment. Suspended/unknown
        tenants refuse new authority.
        """
        person_id = _require_str(person_id, "person_id")
        actor_role = _require_str(actor_role, "actor_role")
        with self._lock:
            tenant = self.require_tenant(tenant_id)
            product = product if product is not None \
                else tenant.get("product")
            expiry = self._expiry(ttl_seconds, expires_at)
            for row in self._db.execute(
                    "SELECT * FROM tenant_roles WHERE tenant_id = ?"
                    " AND person_id = ? AND actor_role = ?"
                    " AND revoked = 0", (tenant_id, person_id,
                                          actor_role)):
                if (row["product"] or None) == (product or None) \
                        and not self._expired(row["expires_at"]):
                    return self._role_dict(row)
            role_id = "trole-" + uuid.uuid4().hex[:16]
            self._db.execute(
                "INSERT INTO tenant_roles (id, tenant_id, person_id,"
                " product, actor_role, assigned_by, revoked,"
                " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, 0,"
                " ?, ?)",
                (role_id, tenant_id, person_id, product, actor_role,
                 assigned_by, self._clock(), expiry))
            self._db.commit()
            row = self._db.execute(
                "SELECT * FROM tenant_roles WHERE id = ?",
                (role_id,)).fetchone()
            return self._role_dict(row)

    @staticmethod
    def _role_dict(row):
        return {"id": row["id"], "tenant_id": row["tenant_id"],
                "person_id": row["person_id"],
                "product": row["product"],
                "actor_role": row["actor_role"],
                "assigned_by": row["assigned_by"],
                "revoked": bool(row["revoked"]),
                "created_at": row["created_at"],
                "expires_at": row["expires_at"]}

    def _expired(self, expires_at):
        return expires_at is not None and self._clock() >= expires_at

    def revoke_role(self, tenant_id, person_id, actor_role,
                    product=None):
        """Revoke matching live assignments in this tenant; count."""
        validate_tenant_id(tenant_id)
        with self._lock:
            rows = [r for r in self._db.execute(
                "SELECT * FROM tenant_roles WHERE tenant_id = ?"
                " AND person_id = ? AND actor_role = ? AND revoked = 0",
                (tenant_id, person_id, actor_role))
                if product is None or r["product"] == product]
            for row in rows:
                self._db.execute(
                    "UPDATE tenant_roles SET revoked = 1 WHERE id = ?",
                    (row["id"],))
            self._db.commit()
            return len(rows)

    def roles_for(self, tenant_id, person_id, product=None):
        """Live roles in this tenant. Unknown/suspended tenant -> [].

        ``product=None`` matches assignments for any product within
        the tenant; pass a product to narrow. The tenant boundary is
        never optional: roles from other tenants are invisible here.
        """
        validate_tenant_id(tenant_id)
        with self._lock:
            tenant = self.get_tenant(tenant_id)
            if tenant is None or tenant["status"] != "active":
                return []
            roles = set()
            for row in self._db.execute(
                    "SELECT * FROM tenant_roles WHERE tenant_id = ?"
                    " AND person_id = ? AND revoked = 0",
                    (tenant_id, person_id)):
                if self._expired(row["expires_at"]):
                    continue
                if product is not None and row["product"] not in (
                        None, product):
                    continue
                roles.add(row["actor_role"])
            return sorted(roles)

    def has_role(self, tenant_id, person_id, actor_role, product=None):
        return actor_role in self.roles_for(
            tenant_id, person_id, product=product)

    def require_role(self, tenant_id, person_id, actor_role,
                     product=None):
        """Raise ``tenant_role_denied`` (or suspended/unknown) unless
        the person holds the role in *this* tenant."""
        self.require_tenant(tenant_id)   # unknown/suspended first
        if not self.has_role(tenant_id, person_id, actor_role,
                             product=product):
            raise TenancyError(
                "tenant_role_denied",
                f"person {person_id!r} holds no {actor_role!r} role "
                f"in tenant {tenant_id!r}; roles do not carry across "
                "tenants",
                tenant_id=tenant_id, person_id=person_id,
                actor_role=actor_role)
        return True

    def persons_with_role(self, tenant_id, actor_role, product=None):
        validate_tenant_id(tenant_id)
        with self._lock:
            tenant = self.get_tenant(tenant_id)
            if tenant is None or tenant["status"] != "active":
                return []
            persons = set()
            for row in self._db.execute(
                    "SELECT * FROM tenant_roles WHERE tenant_id = ?"
                    " AND actor_role = ? AND revoked = 0",
                    (tenant_id, actor_role)):
                if self._expired(row["expires_at"]):
                    continue
                if product is not None and row["product"] not in (
                        None, product):
                    continue
                persons.add(row["person_id"])
            return sorted(persons)

    def context(self, tenant_id, person_id=None, product=None):
        """Resolve a :class:`TenantContext` (tenant must be active)."""
        tenant = self.require_tenant(tenant_id)
        product = product if product is not None \
            else tenant.get("product")
        roles = self.roles_for(tenant_id, person_id, product=product) \
            if person_id else []
        return TenantContext(tenant_id, person_id=person_id,
                             product=product, roles=roles)

    # -- tenant-scoped records ---------------------------------------------
    # The enforcement shape the runtime adopts: every access carries
    # the tenant, the primary key is the scoped key, and the same
    # (entity, record_id) in two tenants are two unrelated records.

    def put_record(self, tenant_id, entity, record_id, data):
        """Create/replace a record inside one tenant.

        ``data`` carrying another tenant's tag is refused
        (``cross_tenant_access``) -- the write-side bleed attack.
        Returns the runtime-shaped record dict.
        """
        entity = _require_str(entity, "entity")
        if not isinstance(data, dict):
            raise TenancyError("invalid_tenant",
                               "record data must be a dict")
        with self._lock:
            self.require_tenant(tenant_id)
            stamped = stamp_record({"data": copy.deepcopy(data)},
                                   tenant_id)["data"]
            key = scoped_key(tenant_id, entity, record_id)
            now = self._clock()
            self._db.execute(
                "INSERT INTO tenant_records (scoped_key, tenant_id,"
                " entity, record_id, data_json, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(scoped_key) DO UPDATE SET"
                " data_json = excluded.data_json,"
                " updated_at = excluded.updated_at",
                (key, tenant_id, entity, str(record_id),
                 json.dumps(stamped), now, now))
            self._db.commit()
            return self._record_dict(
                self._db.execute(
                    "SELECT * FROM tenant_records WHERE scoped_key = ?",
                    (key,)).fetchone())

    @staticmethod
    def _record_dict(row):
        data = json.loads(row["data_json"])
        return {"id": row["record_id"], "entity": row["entity"],
                "tenant_id": row["tenant_id"],
                "scoped_key": row["scoped_key"],
                "status": data.get("status"), "data": data,
                "created_at": row["created_at"],
                "updated_at": row["updated_at"]}

    def _find_record_row(self, tenant_id, entity, record_id):
        return self._db.execute(
            "SELECT * FROM tenant_records WHERE tenant_id = ?"
            " AND entity = ? AND record_id = ?",
            (tenant_id, entity, str(record_id))).fetchone()

    def _refuse_or_missing(self, tenant_id, entity, record_id):
        """Raise the right refusal for a scoped miss (lock held)."""
        foreign = self._db.execute(
            "SELECT tenant_id FROM tenant_records WHERE entity = ?"
            " AND record_id = ? AND tenant_id != ? LIMIT 1",
            (entity, str(record_id), tenant_id)).fetchone()
        if foreign is not None:
            raise TenancyError(
                "cross_tenant_access",
                f"{entity} record does not belong to tenant "
                f"{tenant_id!r}; access refused",
                tenant_id=tenant_id, entity=entity)
        raise TenancyError(
            "record_unknown",
            f"no {entity} record {record_id!r} in tenant "
            f"{tenant_id!r}",
            tenant_id=tenant_id, entity=entity)

    def get_record(self, tenant_id, entity, record_id):
        """One record in this tenant, or a structured refusal.

        A record id that exists only under another tenant raises
        ``cross_tenant_access`` and returns nothing of it.
        """
        with self._lock:
            self.require_tenant(tenant_id)
            row = self._find_record_row(tenant_id, entity, record_id)
            if row is None:
                self._refuse_or_missing(tenant_id, entity, record_id)
            return self._record_dict(row)

    def list_records(self, tenant_id, entity=None):
        """Records in this tenant only -- never another tenant's."""
        with self._lock:
            self.require_tenant(tenant_id)
            if entity is None:
                rows = self._db.execute(
                    "SELECT * FROM tenant_records WHERE tenant_id = ?"
                    " ORDER BY entity, record_id",
                    (tenant_id,)).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT * FROM tenant_records WHERE tenant_id = ?"
                    " AND entity = ? ORDER BY record_id",
                    (tenant_id, entity)).fetchall()
            return [self._record_dict(r) for r in rows]

    def update_record(self, tenant_id, entity, record_id, changes):
        """Merge ``changes`` into a record in this tenant only."""
        if not isinstance(changes, dict):
            raise TenancyError("invalid_tenant",
                               "changes must be a dict")
        with self._lock:
            current = self.get_record(tenant_id, entity, record_id)
            merged = dict(current["data"])
            merged.update(copy.deepcopy(changes))
            # stamp check inside put_record refuses a tenant_id change
            return self.put_record(tenant_id, entity, record_id, merged)

    def delete_record(self, tenant_id, entity, record_id):
        """Delete a record in this tenant only; cross-tenant refused."""
        with self._lock:
            self.require_tenant(tenant_id)
            row = self._find_record_row(tenant_id, entity, record_id)
            if row is None:
                self._refuse_or_missing(tenant_id, entity, record_id)
            self._db.execute(
                "DELETE FROM tenant_records WHERE scoped_key = ?",
                (row["scoped_key"],))
            self._db.commit()
            return True

    # -- export / import ----------------------------------------------------

    def export_state(self):
        """JSON-serialisable snapshot (tenants, roles, records)."""
        with self._lock:
            return {
                "format": FORMAT,
                "tenants": self.list_tenants(),
                "roles": [self._role_dict(r) for r in self._db.execute(
                    "SELECT * FROM tenant_roles ORDER BY id")],
                "records": [self._record_dict(r) for r in
                            self._db.execute(
                                "SELECT * FROM tenant_records"
                                " ORDER BY scoped_key")],
            }

    def import_state(self, state, replace=False):
        """Import an :meth:`export_state` snapshot, all-or-nothing.

        Every role/record must reference a tenant in the snapshot
        (or, when merging, an existing tenant) and every record's
        stamp must match its tenant -- a snapshot smuggling a record
        across tenants is refused whole, nothing is written.
        ``replace=True`` clears current state first (inside the same
        validation: validation happens before any write).
        """
        if not isinstance(state, dict) \
                or state.get("format") != FORMAT:
            raise TenancyError(
                "invalid_tenancy_state",
                f"state must be a {FORMAT} snapshot")
        tenants = state.get("tenants") or []
        roles = state.get("roles") or []
        records = state.get("records") or []
        if not all(isinstance(x, list) for x in (tenants, roles,
                                                  records)):
            raise TenancyError("invalid_tenancy_state",
                               "tenants/roles/records must be lists")
        with self._lock:
            known = set() if replace else {
                t["tenant_id"] for t in self.list_tenants()}
            seen_tenants = set()
            for tenant in tenants:
                if not isinstance(tenant, dict):
                    raise TenancyError("invalid_tenancy_state",
                                       "tenant entries must be dicts")
                tenant_id = validate_tenant_id(tenant.get("tenant_id"))
                _require_str(tenant.get("name"), "name")
                if tenant.get("status", "active") not in _STATUSES:
                    raise TenancyError(
                        "invalid_tenancy_state",
                        f"tenant {tenant_id!r} has bad status "
                        f"{tenant.get('status')!r}")
                if tenant_id in seen_tenants or (
                        not replace and tenant_id in known):
                    raise TenancyError(
                        "tenant_exists",
                        f"tenant {tenant_id!r} already exists; pass "
                        "replace=True to overwrite state",
                        tenant_id=tenant_id)
                seen_tenants.add(tenant_id)
            allowed = seen_tenants | known
            for role in roles:
                if not isinstance(role, dict) \
                        or role.get("tenant_id") not in allowed:
                    raise TenancyError(
                        "invalid_tenancy_state",
                        "role references a tenant outside the "
                        "snapshot; refusing the whole import")
                _require_str(role.get("person_id"), "person_id")
                _require_str(role.get("actor_role"), "actor_role")
            seen_keys = set()
            for record in records:
                if not isinstance(record, dict) \
                        or record.get("tenant_id") not in allowed:
                    raise TenancyError(
                        "invalid_tenancy_state",
                        "record references a tenant outside the "
                        "snapshot; refusing the whole import")
                # Stamp must agree with the claimed tenant.
                assert_record_tenant(record, record["tenant_id"])
                key = scoped_key(record["tenant_id"],
                                 _require_str(record.get("entity"),
                                              "entity"),
                                 record.get("id"))
                if key in seen_keys:
                    raise TenancyError(
                        "invalid_tenancy_state",
                        f"duplicate scoped record key {key!r}")
                seen_keys.add(key)
            # Validation passed: now write, atomically.
            try:
                if replace:
                    self._db.execute("DELETE FROM tenant_records")
                    self._db.execute("DELETE FROM tenant_roles")
                    self._db.execute("DELETE FROM tenants")
                for tenant in tenants:
                    self._db.execute(
                        "INSERT INTO tenants (tenant_id, name, product,"
                        " status, metadata_json, created_at) VALUES"
                        " (?, ?, ?, ?, ?, ?)",
                        (tenant["tenant_id"], tenant["name"],
                         tenant.get("product"),
                         tenant.get("status", "active"),
                         json.dumps(tenant.get("metadata") or {}),
                         tenant.get("created_at") or self._clock()))
                for role in roles:
                    self._db.execute(
                        "INSERT INTO tenant_roles (id, tenant_id,"
                        " person_id, product, actor_role, assigned_by,"
                        " revoked, created_at, expires_at) VALUES"
                        " (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (role.get("id")
                         or "trole-" + uuid.uuid4().hex[:16],
                         role["tenant_id"], role["person_id"],
                         role.get("product"), role["actor_role"],
                         role.get("assigned_by"),
                         1 if role.get("revoked") else 0,
                         role.get("created_at") or self._clock(),
                         role.get("expires_at")))
                for record in records:
                    data = stamp_record(
                        {"data": copy.deepcopy(
                            record.get("data") or {})},
                        record["tenant_id"])["data"]
                    key = scoped_key(record["tenant_id"],
                                     record["entity"], record["id"])
                    self._db.execute(
                        "INSERT INTO tenant_records (scoped_key,"
                        " tenant_id, entity, record_id, data_json,"
                        " created_at, updated_at) VALUES"
                        " (?, ?, ?, ?, ?, ?, ?)"
                        " ON CONFLICT(scoped_key) DO UPDATE SET"
                        " data_json = excluded.data_json,"
                        " updated_at = excluded.updated_at",
                        (key, record["tenant_id"], record["entity"],
                         str(record["id"]), json.dumps(data),
                         record.get("created_at") or self._clock(),
                         record.get("updated_at") or self._clock()))
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
            return {"tenants": len(tenants), "roles": len(roles),
                    "records": len(records)}
