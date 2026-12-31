"""Per-person identity, delegation and record privacy (v0.5 lane 1).

Stdlib only, local only. This module is the identity layer the v0.4
runtime lacked: runtime tokens were scoped to actor *roles*, not
people, and per-record privacy was declared but only partially
enforced. Here a :class:`Person` is a real individual who holds
actor-role assignments per product, capability grants scoped by
operation / entity / max amount / expiry, and record shares.

Pieces
------
- ``IdentityStore`` -- persons, per-product role assignments,
  capability grants, delegation (a grantor may delegate only a
  subset of a live, delegable grant of their own; combining several
  grants to exceed any single one is refused), revocation that
  cascades to every descendant grant, audit-identity stamping, and
  JSON-serialisable ``export_state`` / ``import_state``.
- Passkey/WebAuthn-*shaped* challenge flow -- credential
  registration (public material only; a registration carrying a
  private key / secret field is refused), single-use expiring
  challenges, signature verification, sign-count clone detection,
  replay / expiry / wrong-key rejection.
- Per-record privacy -- pure helpers (``can_read_record``,
  ``can_write_record``, ``explain_record_access``) plus store
  methods combining owner, role-override and scoped sharing grants.
  Ownerless records fail closed.

Honest limits (read before integrating)
---------------------------------------
- The authenticator is HMAC-based and labelled
  ``HMAC-SHA256-TEST-ONLY`` everywhere. It is **NOT production
  WebAuthn**: no attestation, no CTAP, no origin binding beyond an
  ``rp_id`` string check, and -- because HMAC is symmetric -- the
  stored verification material is signing-equivalent. A database
  leak lets an attacker forge assertions, which real WebAuthn
  public keys do not. The private master secret never leaves the
  authenticator object and is never stored, but do not ship this
  as passkey auth; swap in a real WebAuthn verifier behind the same
  challenge/assertion shapes.
- Root capability grants (``granted_by=None`` or ``"system"``) are
  authority the *coordinator* must gate (e.g. only an owner role may
  call it). If ``granted_by`` names a person, the call is treated as
  delegation and subset-checked, so a person cannot mint authority
  they do not hold through this API.
- The base store is in-memory. ``export_state`` gives a JSON snapshot
  a coordinator can persist, and ``PersistentIdentityStore`` (v0.6)
  write-through persists persons, role assignments, capability
  grants (delegations included, via ``parent_grant_id``), sharing
  grants, credentials and hashed person-session tokens to SQLite
  tables alongside the runtime database, so they survive restart.
  Challenges are deliberately excluded (short-lived, single-use).
  Audit stamps are plain metadata unless the store is given an
  ``audit_key``, in which case stamps carry an HMAC and tampering is
  detected by ``verify_event_identity``.
- Amounts are integer minor units (kobo/cents), matching
  ``whole.payments``. ``max_amount_minor=None`` means unlimited and
  is only ever granted explicitly at the root; delegation inherits
  a finite parent cap instead of widening it.
"""
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid

__all__ = [
    "IdentityError", "IdentityStore", "PersistentIdentityStore",
    "TestAuthenticator",
    "TEST_ALGORITHM", "record_owner", "can_read_record",
    "can_write_record", "explain_record_access", "check_record_access",
    "stamp_identity", "check_event_identity",
    # v0.7 field-level privacy
    "PRIVACY_LEVELS", "PRIVACY_MODIFIERS", "field_privacy",
    "explain_field_access", "can_read_field", "can_write_field",
    "field_access_map", "filter_record_fields", "filter_records_fields",
    "check_field_write", "assert_field_writes", "search_visible_records",
]

TEST_ALGORITHM = "HMAC-SHA256-TEST-ONLY"
_SYSTEM = (None, "system")
_PRIVATE_FIELDS = ("private_key", "private", "secret", "master_secret",
                   "signing_key")


class IdentityError(Exception):
    """Structured identity refusal: stable ``code`` + human message."""

    def __init__(self, code, message, **details):
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")

    def to_dict(self):
        return {"code": self.code, "message": str(self),
                **self.details}


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str).encode("utf-8")


def _new_id(prefix):
    return f"{prefix}-" + uuid.uuid4().hex[:16]


def _require_str(value, field):
    if not isinstance(value, str) or not value.strip():
        raise IdentityError("invalid_identity",
                            f"{field} must be a non-empty string")
    return value.strip()


def _check_amount(value, field, *, allow_none=True):
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise IdentityError(
            "invalid_amount",
            f"{field} must be a non-negative integer of minor units"
            + (" or None" if allow_none else ""))
    return value


def _scope_matches(granted, requested):
    """True if a granted scope value covers the requested one.

    ``None`` / ``"*"`` on the granted side means "any". A requested
    ``None`` (unspecified) is covered by anything.
    """
    if granted is None or granted == "*":
        return True
    if requested is None:
        return True
    return granted == requested


# ----------------------------------------------------------------------
# Per-record privacy: pure helpers
# ----------------------------------------------------------------------

def record_owner(record, owner_field="owner_id"):
    """Owner person-id of a record, or None.

    Accepts both flat records (``{"owner_id": ..., ...}``) and the
    runtime shape (``{"id":.., "entity":.., "data": {"owner_id":..}}``).
    """
    if not isinstance(record, dict):
        return None
    if record.get(owner_field) is not None:
        return record[owner_field]
    data = record.get("data")
    if isinstance(data, dict):
        return data.get(owner_field)
    return None


def _record_id(record):
    if isinstance(record, dict):
        if record.get("id") is not None:
            return record["id"]
        data = record.get("data")
        if isinstance(data, dict):
            return data.get("id")
    return None


def _share_allows(share, person_id, record, entity, access, now):
    if share.get("revoked"):
        return False
    if share.get("grantee_id") != person_id:
        return False
    if entity is not None and share.get("entity") not in (None, entity):
        return False
    if str(share.get("record_id")) != str(_record_id(record)):
        return False
    granted = share.get("access", "read")
    if access == "write" and granted != "write":
        return False
    expires = share.get("expires_at")
    if expires is not None and now is not None and now >= expires:
        return False
    return True


def explain_record_access(person_id, record, *, access="read", roles=(),
                          override_roles=(), shares=(), entity=None,
                          owner_field="owner_id", now=None):
    """Why ``person_id`` may (or may not) access ``record``.

    Returns ``{"allowed": bool, "reason": ...}`` where reason is one
    of ``owner``, ``role_override``, ``share``, ``denied``,
    ``ownerless``. Fail-closed: an ownerless record is accessible
    only via an explicit role override, never by default, and a
    share never widens beyond its record / entity / access / expiry.
    ``roles`` are the person's live actor roles for the product;
    ``override_roles`` is the caller-declared set allowed to override
    ownership for this access kind (read and write are declared
    separately by the caller -- see ``IdentityStore.can_write``).
    """
    if access not in ("read", "write"):
        raise IdentityError("invalid_access",
                            "access must be 'read' or 'write'")
    owner = record_owner(record, owner_field)
    if person_id is not None and owner is not None \
            and str(owner) == str(person_id):
        return {"allowed": True, "reason": "owner", "owner_id": owner}
    if set(roles or ()) & set(override_roles or ()):
        return {"allowed": True, "reason": "role_override",
                "owner_id": owner}
    for share in shares or ():
        if _share_allows(share, person_id, record, entity, access, now):
            return {"allowed": True, "reason": "share",
                    "owner_id": owner, "share_id": share.get("id")}
    return {"allowed": False,
            "reason": "ownerless" if owner is None else "denied",
            "owner_id": owner}


def can_read_record(person_id, record, **kw):
    kw["access"] = "read"
    return explain_record_access(person_id, record, **kw)["allowed"]


def can_write_record(person_id, record, **kw):
    kw["access"] = "write"
    return explain_record_access(person_id, record, **kw)["allowed"]


def check_record_access(person_id, record, **kw):
    """Like ``explain_record_access`` but raises on denial."""
    verdict = explain_record_access(person_id, record, **kw)
    if not verdict["allowed"]:
        raise IdentityError(
            "record_access_denied",
            f"person {person_id!r} may not {kw.get('access', 'read')} "
            f"this record ({verdict['reason']})",
            person_id=person_id, reason=verdict["reason"])
    return verdict


# ----------------------------------------------------------------------
# Audit identity: pure helpers
# ----------------------------------------------------------------------

def stamp_identity(event, *, person_id, product=None, actor_role=None,
                   grant_id=None, auth_method=None, stamped_at=None):
    """Return a copy of ``event`` carrying an ``identity`` block.

    The stamp is metadata, not a signature (the store adds an HMAC
    when configured with an audit key). It answers "which person, in
    which role, under which grant" for every audited event.
    """
    if not isinstance(event, dict):
        raise IdentityError("invalid_event", "event must be a dict")
    _require_str(person_id, "person_id")
    stamped = dict(event)
    stamped["identity"] = {
        "person_id": person_id, "product": product,
        "actor_role": actor_role, "grant_id": grant_id,
        "auth_method": auth_method,
        "stamped_at": time.time() if stamped_at is None else stamped_at,
    }
    return stamped


def check_event_identity(event, *, expected_person_id=None):
    """Validate an event's identity stamp shape (no store lookup).

    Raises ``audit_identity_missing`` / ``audit_identity_mismatch``.
    Use ``IdentityStore.verify_event_identity`` to also check the
    person/role/grant are still live and (with an audit key) that
    the stamp was not tampered with.
    """
    identity = event.get("identity") if isinstance(event, dict) else None
    if not isinstance(identity, dict) or not identity.get("person_id"):
        raise IdentityError(
            "audit_identity_missing",
            "event carries no identity stamp; stamp it with "
            "stamp_identity() / IdentityStore.stamp_event()")
    if expected_person_id is not None \
            and identity["person_id"] != expected_person_id:
        raise IdentityError(
            "audit_identity_mismatch",
            f"event identity is {identity['person_id']!r}, "
            f"expected {expected_person_id!r}",
            person_id=identity["person_id"])
    return dict(identity)


# ----------------------------------------------------------------------
# Test authenticator (NOT production WebAuthn)
# ----------------------------------------------------------------------

class TestAuthenticator:
    """HMAC-based test authenticator. **NOT production WebAuthn.**

    Simulates the passkey shape locally: the authenticator holds a
    master secret (the "private key") that never leaves this object;
    registration exports derived verification material (the "public
    key"); assertions sign a server challenge. Because HMAC is
    symmetric, the stored material is signing-equivalent -- a store
    leak forges assertions. No attestation, no CTAP, no real origin
    binding. For local tests and flow development only.
    """

    algorithm = TEST_ALGORITHM

    def __init__(self, secret=None, rp_id="whole.local"):
        self._secret = secret if secret is not None \
            else secrets.token_bytes(32)
        if isinstance(self._secret, str):
            self._secret = self._secret.encode("utf-8")
        self.rp_id = rp_id
        self._credentials = {}   # credential_id -> {person_id, sign_count}

    def _verification_key(self, credential_id) -> bytes:
        return hmac.new(self._secret,
                        f"whole-test-verify:{credential_id}".encode(),
                        hashlib.sha256).digest()

    def create_credential(self, person_id, credential_id=None):
        """Register-shaped credential; contains no private material."""
        _require_str(person_id, "person_id")
        credential_id = credential_id or _new_id("cred")
        self._credentials[credential_id] = {
            "person_id": person_id, "sign_count": 0}
        return {
            "credential_id": credential_id, "person_id": person_id,
            "rp_id": self.rp_id, "algorithm": self.algorithm,
            "public_key": self._verification_key(credential_id).hex(),
            "transports": ["internal-test"],
        }

    def sign(self, challenge):
        """Assertion over a server-issued challenge dict."""
        credential_id = challenge.get("credential_id")
        if credential_id not in self._credentials:
            # Discoverable-credential shape: sign with the credential
            # registered for the challenged person, if exactly one.
            matches = [cid for cid, c in self._credentials.items()
                       if c["person_id"] == challenge.get("person_id")]
            if len(matches) != 1:
                raise IdentityError(
                    "credential_unknown",
                    "authenticator holds no credential for this challenge")
            credential_id = matches[0]
        cred = self._credentials[credential_id]
        cred["sign_count"] += 1
        payload = _assertion_payload(challenge, credential_id,
                                     cred["sign_count"], self.rp_id)
        signature = hmac.new(self._verification_key(credential_id),
                             _canonical(payload),
                             hashlib.sha256).hexdigest()
        return {"credential_id": credential_id,
                "challenge_id": challenge.get("challenge_id"),
                "person_id": cred["person_id"], "rp_id": self.rp_id,
                "sign_count": cred["sign_count"],
                "signature": signature, "algorithm": self.algorithm}


def _assertion_payload(challenge, credential_id, sign_count, rp_id):
    return {"challenge_id": challenge.get("challenge_id"),
            "challenge": challenge.get("challenge"),
            "credential_id": credential_id,
            "person_id": challenge.get("person_id"),
            "purpose": challenge.get("purpose"),
            "rp_id": rp_id, "sign_count": sign_count}


# ----------------------------------------------------------------------
# Identity store
# ----------------------------------------------------------------------

class IdentityStore:
    """Persons, roles, capability grants, credentials, shares.

    ``clock`` is injectable for tests. ``audit_key`` (bytes) makes
    audit stamps tamper-evident. All returned dicts are copies.
    """

    def __init__(self, clock=time.time, audit_key=None):
        self._clock = clock
        self._audit_key = audit_key.encode() \
            if isinstance(audit_key, str) else audit_key
        self._lock = threading.RLock()
        self._persons = {}
        self._role_assignments = {}
        self._grants = {}
        self._credentials = {}
        self._challenges = {}
        self._shares = {}

    # -- persons --------------------------------------------------------

    def create_person(self, display_name, person_id=None, email=None,
                      attributes=None):
        _require_str(display_name, "display_name")
        person_id = person_id or _new_id("person")
        _require_str(person_id, "person_id")
        with self._lock:
            if person_id in self._persons:
                raise IdentityError("person_exists",
                                    f"person {person_id!r} already exists",
                                    person_id=person_id)
            person = {"person_id": person_id,
                      "display_name": display_name, "email": email,
                      "attributes": dict(attributes or {}),
                      "status": "active", "created_at": self._clock()}
            self._persons[person_id] = person
            return dict(person)

    def get_person(self, person_id):
        with self._lock:
            person = self._persons.get(person_id)
            return dict(person) if person else None

    def list_persons(self):
        with self._lock:
            return [dict(p) for p in self._persons.values()]

    def _require_person(self, person_id, *, active=True):
        person = self._persons.get(person_id)
        if person is None:
            raise IdentityError("person_unknown",
                                f"no person {person_id!r}",
                                person_id=person_id)
        if active and person["status"] != "active":
            raise IdentityError("person_disabled",
                                f"person {person_id!r} is disabled",
                                person_id=person_id)
        return person

    def disable_person(self, person_id):
        """Disable a person: roles, grants, challenges, shares and
        audit verification all fail for them until re-enabled.
        Grants are not deleted, so re-enabling restores exactly the
        prior authority (revoke explicitly for permanent removal)."""
        with self._lock:
            person = self._require_person(person_id, active=False)
            person["status"] = "disabled"
            return dict(person)

    def enable_person(self, person_id):
        with self._lock:
            person = self._require_person(person_id, active=False)
            person["status"] = "active"
            return dict(person)

    # -- role assignments (person -> actor, per product) ----------------

    def assign_role(self, person_id, product, actor_role,
                    assigned_by=None, ttl_seconds=None, expires_at=None):
        _require_str(product, "product")
        _require_str(actor_role, "actor_role")
        with self._lock:
            self._require_person(person_id)
            expiry = self._expiry(ttl_seconds, expires_at)
            for existing in self._role_assignments.values():
                if (existing["person_id"] == person_id
                        and existing["product"] == product
                        and existing["actor_role"] == actor_role
                        and not existing["revoked"]
                        and not self._expired(existing["expires_at"])):
                    return dict(existing)   # idempotent re-assign
            assignment = {
                "id": _new_id("role"), "person_id": person_id,
                "product": product, "actor_role": actor_role,
                "assigned_by": assigned_by, "revoked": False,
                "created_at": self._clock(), "expires_at": expiry}
            self._role_assignments[assignment["id"]] = assignment
            return dict(assignment)

    def revoke_role(self, assignment_id=None, *, person_id=None,
                    product=None, actor_role=None):
        """Revoke by assignment id, or by (person, product, role)."""
        with self._lock:
            count = 0
            for a in self._role_assignments.values():
                if a["revoked"]:
                    continue
                if assignment_id is not None:
                    match = a["id"] == assignment_id
                else:
                    match = (a["person_id"] == person_id
                             and a["product"] == product
                             and a["actor_role"] == actor_role)
                if match:
                    a["revoked"] = True
                    count += 1
            return count

    def roles_for(self, person_id, product):
        """Live actor roles this person holds in one product."""
        with self._lock:
            person = self._persons.get(person_id)
            if person is None or person["status"] != "active":
                return []
            return sorted({a["actor_role"]
                           for a in self._role_assignments.values()
                           if a["person_id"] == person_id
                           and a["product"] == product
                           and not a["revoked"]
                           and not self._expired(a["expires_at"])})

    def has_role(self, person_id, product, actor_role):
        return actor_role in self.roles_for(person_id, product)

    def persons_with_role(self, product, actor_role):
        with self._lock:
            return sorted({a["person_id"]
                           for a in self._role_assignments.values()
                           if a["product"] == product
                           and a["actor_role"] == actor_role
                           and not a["revoked"]
                           and not self._expired(a["expires_at"])
                           and self._persons.get(a["person_id"], {})
                           .get("status") == "active"})

    # -- capability grants + delegation ---------------------------------

    def _expiry(self, ttl_seconds, expires_at):
        if ttl_seconds is not None and expires_at is not None:
            raise IdentityError("invalid_expiry",
                                "pass ttl_seconds or expires_at, not both")
        if ttl_seconds is not None:
            if ttl_seconds <= 0:
                raise IdentityError("invalid_expiry",
                                    "ttl_seconds must be positive")
            return self._clock() + ttl_seconds
        return expires_at

    def _expired(self, expires_at):
        return expires_at is not None and self._clock() >= expires_at

    def grant_capability(self, *, person_id, operation, entity=None,
                         product=None, max_amount_minor=None,
                         currency=None, ttl_seconds=None, expires_at=None,
                         granted_by=None, delegable=False):
        """Issue a capability grant scoped by operation/entity/amount/
        expiry (and optionally product/currency).

        Root issuance (``granted_by`` None/``"system"``) is the
        coordinator's authority to gate. A person ``granted_by`` is
        treated as delegation and subset-checked against that
        person's own live delegable grants -- nobody mints authority
        they do not hold through this API.
        """
        if granted_by not in _SYSTEM:
            return self.delegate(
                grantor_id=granted_by, grantee_id=person_id,
                operation=operation, entity=entity, product=product,
                max_amount_minor=max_amount_minor, currency=currency,
                ttl_seconds=ttl_seconds, expires_at=expires_at,
                delegable=delegable)
        _require_str(operation, "operation")
        _check_amount(max_amount_minor, "max_amount_minor")
        with self._lock:
            self._require_person(person_id)
            grant = self._new_grant(
                person_id=person_id, operation=operation, entity=entity,
                product=product, max_amount_minor=max_amount_minor,
                currency=currency,
                expires_at=self._expiry(ttl_seconds, expires_at),
                granted_by="system", parent_grant_id=None,
                delegable=bool(delegable))
            return dict(grant)

    def _new_grant(self, **fields):
        grant = {"id": _new_id("grant"), "revoked": False,
                 "revoked_reason": None, "created_at": self._clock(),
                 **fields}
        self._grants[grant["id"]] = grant
        return grant

    def delegate(self, *, grantor_id, grantee_id, operation, entity=None,
                 product=None, max_amount_minor=None, currency=None,
                 ttl_seconds=None, expires_at=None, delegable=False,
                 parent_grant_id=None):
        """Delegate a subset of the grantor's own capability.

        A single live, delegable parent grant must cover the whole
        request: operation, entity, product, amount cap, currency
        and expiry. Combining grants, widening any dimension, or
        extending expiry past the parent is refused with
        ``delegation_exceeds_scope``. Unspecified dimensions inherit
        the parent's (never widen). The child records its parent, so
        revoking the parent cascades.
        """
        _require_str(operation, "operation")
        _check_amount(max_amount_minor, "max_amount_minor")
        if grantor_id == grantee_id:
            raise IdentityError("delegation_self",
                                "a person cannot delegate to themselves")
        requested_expiry = self._expiry(ttl_seconds, expires_at)
        with self._lock:
            self._require_person(grantor_id)
            self._require_person(grantee_id)
            parents = [g for g in self._grants.values()
                       if g["person_id"] == grantor_id
                       and (parent_grant_id is None
                            or g["id"] == parent_grant_id)]
            for parent in parents:
                child = self._subset_child(
                    parent, operation=operation, entity=entity,
                    product=product, max_amount_minor=max_amount_minor,
                    currency=currency, requested_expiry=requested_expiry,
                    delegable=delegable)
                if child is not None:
                    grant = self._new_grant(
                        person_id=grantee_id, granted_by=grantor_id,
                        parent_grant_id=parent["id"], **child)
                    return dict(grant)
            raise IdentityError(
                "delegation_exceeds_scope",
                f"{grantor_id!r} holds no single live delegable grant "
                f"covering operation={operation!r} entity={entity!r} "
                f"product={product!r} max_amount_minor="
                f"{max_amount_minor!r}; delegation cannot exceed the "
                "grantor's own scope",
                grantor_id=grantor_id, grantee_id=grantee_id,
                operation=operation)

    def _subset_child(self, parent, *, operation, entity, product,
                      max_amount_minor, currency, requested_expiry,
                      delegable):
        """Child scope dict if `parent` fully covers the request."""
        if not parent["delegable"] or not self._grant_live(parent):
            return None
        if not _scope_matches(parent["operation"], operation):
            return None
        if entity is not None \
                and not _scope_matches(parent["entity"], entity):
            return None
        if product is not None \
                and not _scope_matches(parent["product"], product):
            return None
        if parent["max_amount_minor"] is not None:
            if max_amount_minor is not None \
                    and max_amount_minor > parent["max_amount_minor"]:
                return None
            child_amount = parent["max_amount_minor"] \
                if max_amount_minor is None else max_amount_minor
        else:
            child_amount = max_amount_minor
        if parent["currency"] is not None:
            if currency is not None and currency != parent["currency"]:
                return None
            child_currency = parent["currency"]
        else:
            child_currency = currency
        if parent["expires_at"] is not None:
            if requested_expiry is not None \
                    and requested_expiry > parent["expires_at"]:
                return None
            child_expiry = parent["expires_at"] \
                if requested_expiry is None else requested_expiry
        else:
            child_expiry = requested_expiry
        return {"operation": operation,
                "entity": parent["entity"] if entity is None else entity,
                "product": parent["product"] if product is None else product,
                "max_amount_minor": child_amount,
                "currency": child_currency, "expires_at": child_expiry,
                "delegable": bool(delegable)}

    def _grant_live(self, grant):
        """Live = not revoked, not expired, person active, and every
        ancestor grant live (defence in depth behind cascade revoke)."""
        seen = set()
        current = grant
        while current is not None:
            if current["id"] in seen:
                return False
            seen.add(current["id"])
            if current["revoked"] or self._expired(current["expires_at"]):
                return False
            person = self._persons.get(current["person_id"])
            if person is None or person["status"] != "active":
                return False
            parent_id = current.get("parent_grant_id")
            current = self._grants.get(parent_id) if parent_id else None
            if parent_id and current is None:
                return False
        return True

    def get_grant(self, grant_id):
        with self._lock:
            grant = self._grants.get(grant_id)
            return dict(grant) if grant else None

    def grants_for(self, person_id, *, live_only=False):
        with self._lock:
            return [dict(g) for g in self._grants.values()
                    if g["person_id"] == person_id
                    and (not live_only or self._grant_live(g))]

    def revoke_grant(self, grant_id, revoked_by=None, reason=None):
        """Revoke a grant and cascade to every descendant delegation.

        Returns the list of revoked grant ids (the grant itself
        first). Already-revoked descendants are not re-counted.
        """
        with self._lock:
            if grant_id not in self._grants:
                raise IdentityError("grant_unknown",
                                    f"no grant {grant_id!r}",
                                    grant_id=grant_id)
            revoked = []
            queue = [grant_id]
            while queue:
                current_id = queue.pop(0)
                grant = self._grants[current_id]
                if not grant["revoked"]:
                    grant["revoked"] = True
                    grant["revoked_reason"] = reason or (
                        "revoked" if current_id == grant_id
                        else f"cascade:{grant_id}")
                    grant["revoked_by"] = revoked_by
                    revoked.append(current_id)
                queue.extend(g["id"] for g in self._grants.values()
                             if g.get("parent_grant_id") == current_id)
            return revoked

    def revoke_person_grants(self, person_id, revoked_by=None):
        with self._lock:
            revoked = []
            for grant in list(self._grants.values()):
                if grant["person_id"] == person_id and not grant["revoked"]:
                    revoked.extend(self.revoke_grant(
                        grant["id"], revoked_by=revoked_by,
                        reason="person_grants_revoked"))
            return revoked

    def check_capability(self, person_id, operation, *, entity=None,
                         product=None, amount_minor=None, currency=None):
        """Return the live grant covering this use, or raise.

        Error codes distinguish the attack/failure shape:
        ``grant_revoked``, ``grant_expired``,
        ``capability_amount_exceeded``, ``capability_denied``,
        ``person_disabled`` / ``person_unknown``.
        """
        _check_amount(amount_minor, "amount_minor")
        with self._lock:
            self._require_person(person_id)
            mine = [g for g in self._grants.values()
                    if g["person_id"] == person_id]

            def scope_ok(g, *, ignore_amount=False):
                if not _scope_matches(g["operation"], operation):
                    return False
                if not _scope_matches(g["entity"], entity):
                    return False
                if not _scope_matches(g["product"], product):
                    return False
                if currency is not None and g["currency"] is not None \
                        and g["currency"] != currency:
                    return False
                if not ignore_amount and amount_minor is not None \
                        and g["max_amount_minor"] is not None \
                        and amount_minor > g["max_amount_minor"]:
                    return False
                return True

            for grant in mine:
                if scope_ok(grant) and self._grant_live(grant):
                    return dict(grant)
            matching = [g for g in mine if scope_ok(g)]
            if any(self._chain_revoked(g) for g in matching):
                raise IdentityError(
                    "grant_revoked",
                    f"capability grant for {operation!r} was revoked",
                    person_id=person_id, operation=operation)
            if any(self._chain_expired(g) for g in matching):
                raise IdentityError(
                    "grant_expired",
                    f"capability grant for {operation!r} has expired",
                    person_id=person_id, operation=operation)
            if amount_minor is not None and any(
                    scope_ok(g, ignore_amount=True)
                    and self._grant_live(g) for g in mine):
                raise IdentityError(
                    "capability_amount_exceeded",
                    f"amount {amount_minor} exceeds the grant cap for "
                    f"{operation!r}",
                    person_id=person_id, operation=operation,
                    amount_minor=amount_minor)
            raise IdentityError(
                "capability_denied",
                f"person {person_id!r} holds no live grant for "
                f"operation={operation!r} entity={entity!r} "
                f"product={product!r}",
                person_id=person_id, operation=operation)

    def _chain(self, grant):
        seen, current = set(), grant
        while current is not None and current["id"] not in seen:
            seen.add(current["id"])
            yield current
            parent_id = current.get("parent_grant_id")
            current = self._grants.get(parent_id) if parent_id else None

    def _chain_revoked(self, grant):
        return any(g["revoked"] for g in self._chain(grant))

    def _chain_expired(self, grant):
        return any(self._expired(g["expires_at"])
                   for g in self._chain(grant))

    def can(self, person_id, operation, **kw):
        """Boolean form of ``check_capability``."""
        try:
            self.check_capability(person_id, operation, **kw)
            return True
        except IdentityError:
            return False

    # -- audit identity ---------------------------------------------------

    def stamp_event(self, event, *, person_id, product=None,
                    actor_role=None, grant_id=None, auth_method=None):
        """Stamp an audit event with a validated identity.

        The person must exist and be active; a named role must be a
        live assignment for the product; a named grant must be live
        and belong to the person. With an ``audit_key`` the stamp
        carries an HMAC over event+identity.
        """
        with self._lock:
            self._require_person(person_id)
            if actor_role is not None and product is not None \
                    and not self.has_role(person_id, product, actor_role):
                raise IdentityError(
                    "audit_identity_mismatch",
                    f"{person_id!r} does not hold role {actor_role!r} "
                    f"in product {product!r}", person_id=person_id)
            if grant_id is not None:
                grant = self._grants.get(grant_id)
                if grant is None or grant["person_id"] != person_id \
                        or not self._grant_live(grant):
                    raise IdentityError(
                        "audit_identity_mismatch",
                        f"grant {grant_id!r} is not a live grant of "
                        f"{person_id!r}", person_id=person_id)
            stamped = stamp_identity(
                event, person_id=person_id, product=product,
                actor_role=actor_role, grant_id=grant_id,
                auth_method=auth_method, stamped_at=self._clock())
            if self._audit_key:
                unsigned = {k: v for k, v in stamped.items()
                            if k != "identity_mac"}
                stamped["identity_mac"] = hmac.new(
                    self._audit_key, _canonical(unsigned),
                    hashlib.sha256).hexdigest()
            return stamped

    def verify_event_identity(self, event, *, expected_person_id=None):
        """Check a stamped event against the live store.

        Verifies stamp shape, HMAC (when the store has an audit key;
        a missing/forged MAC is ``audit_identity_forged``), person
        still active, and any named role/grant still live.
        """
        identity = check_event_identity(
            event, expected_person_id=expected_person_id)
        with self._lock:
            if self._audit_key:
                mac = event.get("identity_mac")
                unsigned = {k: v for k, v in event.items()
                            if k != "identity_mac"}
                expected = hmac.new(self._audit_key, _canonical(unsigned),
                                    hashlib.sha256).hexdigest()
                if not mac or not hmac.compare_digest(str(mac), expected):
                    raise IdentityError(
                        "audit_identity_forged",
                        "event identity stamp does not verify; the "
                        "event or its identity was tampered with")
            self._require_person(identity["person_id"])
            if identity.get("actor_role") and identity.get("product") \
                    and not self.has_role(identity["person_id"],
                                          identity["product"],
                                          identity["actor_role"]):
                raise IdentityError(
                    "audit_identity_mismatch",
                    "stamped role is no longer held by the person",
                    person_id=identity["person_id"])
            if identity.get("grant_id"):
                grant = self._grants.get(identity["grant_id"])
                if grant is None \
                        or grant["person_id"] != identity["person_id"] \
                        or not self._grant_live(grant):
                    raise IdentityError(
                        "audit_identity_mismatch",
                        "stamped grant is not live for the person",
                        person_id=identity["person_id"])
            return identity

    # -- passkey-shaped credentials + challenges -------------------------

    def register_credential(self, credential):
        """Store public credential material for a person.

        Refuses any payload carrying private material
        (``private_key``/``secret``/...): private keys never reach
        the server, even in the test flow.
        """
        if not isinstance(credential, dict):
            raise IdentityError("credential_invalid",
                                "credential must be a dict")
        leaked = [f for f in _PRIVATE_FIELDS if credential.get(f)]
        if leaked:
            raise IdentityError(
                "credential_private_material",
                f"registration carried private material {leaked}; "
                "private keys never leave the authenticator")
        credential_id = _require_str(credential.get("credential_id"),
                                     "credential_id")
        person_id = _require_str(credential.get("person_id"), "person_id")
        public_key = credential.get("public_key")
        try:
            raw = bytes.fromhex(public_key) \
                if isinstance(public_key, str) else b""
        except ValueError:
            raw = b""
        if len(raw) < 16:
            raise IdentityError(
                "credential_invalid",
                "public_key must be hex of at least 16 bytes")
        algorithm = credential.get("algorithm")
        if algorithm not in (TEST_ALGORITHM, "ES256", "EdDSA", "RS256"):
            raise IdentityError(
                "credential_invalid",
                f"algorithm must be ES256/EdDSA/RS256 (WebAuthn, "
                f"whole.webauthn) or {TEST_ALGORITHM!r} (legacy test "
                "authenticator, explicit flag only)")
        with self._lock:
            self._require_person(person_id)
            if credential_id in self._credentials:
                raise IdentityError(
                    "credential_exists",
                    f"credential {credential_id!r} already registered",
                    credential_id=credential_id)
            sign_count = credential.get("sign_count", 0)
            if isinstance(sign_count, bool) or \
                    not isinstance(sign_count, int) or sign_count < 0:
                raise IdentityError(
                    "credential_invalid",
                    "sign_count must be a non-negative integer")
            stored = {"credential_id": credential_id,
                      "person_id": person_id,
                      "rp_id": credential.get("rp_id", "whole.local"),
                      "algorithm": algorithm,
                      "public_key": public_key.lower(),
                      "sign_count": sign_count, "revoked": False,
                      "created_at": self._clock()}
            for extra in ("cose_alg", "kty", "aaguid",
                          "attestation_fmt", "backup_eligible",
                          "backup_state"):
                if credential.get(extra) is not None:
                    stored[extra] = credential[extra]
            self._credentials[credential_id] = stored
            return dict(stored)

    def list_credentials(self, person_id):
        with self._lock:
            return [dict(c) for c in self._credentials.values()
                    if c["person_id"] == person_id]

    def revoke_credential(self, credential_id):
        with self._lock:
            cred = self._credentials.get(credential_id)
            if cred is None or cred["revoked"]:
                return False
            cred["revoked"] = True
            return True

    def verify_webauthn_assertion(self, credential_id, *,
                                  authenticator_data, client_data_json,
                                  signature, expected_challenge,
                                  allowed_origins,
                                  require_user_verification=False):
        """Verify a real WebAuthn assertion (whole.webauthn) against
        a stored ES256/EdDSA/RS256 credential; persist the new
        sign_count only on success. Legacy HMAC credentials are
        refused here -- they belong to the test flow only."""
        from .webauthn import verify_assertion as _verify
        with self._lock:
            cred = self._credentials.get(credential_id)
            if cred is None:
                raise IdentityError("credential_unknown",
                                    "credential not registered",
                                    credential_id=credential_id)
            if cred["revoked"]:
                raise IdentityError("credential_revoked",
                                    "credential was revoked",
                                    credential_id=credential_id)
            self._require_person(cred["person_id"])
            verdict = _verify(
                authenticator_data, client_data_json, signature,
                dict(cred), expected_challenge=expected_challenge,
                allowed_origins=allowed_origins,
                require_user_verification=require_user_verification)
            cred["sign_count"] = verdict["sign_count"]
            return {"person_id": cred["person_id"],
                    "credential_id": credential_id,
                    "algorithm": cred["algorithm"],
                    "sign_count": verdict["sign_count"],
                    "user_verified": verdict.get("user_verified"),
                    "authenticated_at": self._clock()}

    def issue_challenge(self, person_id, *, credential_id=None,
                        purpose="login", ttl_seconds=120,
                        rp_id="whole.local"):
        """Single-use, expiring challenge for one person/credential."""
        if ttl_seconds <= 0:
            raise IdentityError("invalid_expiry",
                                "challenge ttl_seconds must be positive")
        with self._lock:
            self._require_person(person_id)
            if credential_id is not None:
                cred = self._credentials.get(credential_id)
                if cred is None or cred["person_id"] != person_id:
                    raise IdentityError(
                        "credential_unknown",
                        "credential does not belong to this person",
                        credential_id=credential_id)
                if cred["revoked"]:
                    raise IdentityError("credential_revoked",
                                        "credential was revoked",
                                        credential_id=credential_id)
            challenge = {
                "challenge_id": _new_id("challenge"),
                "challenge": secrets.token_urlsafe(32),
                "person_id": person_id, "credential_id": credential_id,
                "purpose": purpose, "rp_id": rp_id,
                "issued_at": self._clock(),
                "expires_at": self._clock() + ttl_seconds,
                "used": False, "algorithm": TEST_ALGORITHM}
            self._challenges[challenge["challenge_id"]] = challenge
            return dict(challenge)

    def verify_assertion(self, assertion):
        """Verify a signed challenge; consume it on first presentation.

        Replay, expiry, wrong key, wrong person/credential, revoked
        credential, rp mismatch and non-increasing sign count are
        all refused with distinct codes. Consuming on *any*
        presentation (even a failed one) prevents guessing against
        one challenge. Returns the authenticated identity dict.
        """
        if not isinstance(assertion, dict):
            raise IdentityError("assertion_invalid",
                                "assertion must be a dict")
        with self._lock:
            challenge = self._challenges.get(assertion.get("challenge_id"))
            if challenge is None:
                raise IdentityError("challenge_unknown",
                                    "no such challenge (never issued "
                                    "or already pruned)")
            if challenge["used"]:
                raise IdentityError(
                    "challenge_replayed",
                    "challenge was already presented; challenges are "
                    "single-use", challenge_id=challenge["challenge_id"])
            challenge["used"] = True   # consume before any other check
            if self._expired(challenge["expires_at"]):
                raise IdentityError("challenge_expired",
                                    "challenge has expired",
                                    challenge_id=challenge["challenge_id"])
            self._require_person(challenge["person_id"])
            credential_id = assertion.get("credential_id")
            if challenge["credential_id"] is not None \
                    and credential_id != challenge["credential_id"]:
                raise IdentityError(
                    "credential_mismatch",
                    "assertion credential is not the challenged one")
            cred = self._credentials.get(credential_id)
            if cred is None or cred["person_id"] != challenge["person_id"]:
                raise IdentityError(
                    "credential_unknown",
                    "credential does not belong to the challenged person")
            if cred["revoked"]:
                raise IdentityError("credential_revoked",
                                    "credential was revoked")
            if assertion.get("rp_id", challenge["rp_id"]) \
                    != challenge["rp_id"] \
                    or cred["rp_id"] != challenge["rp_id"]:
                raise IdentityError(
                    "rp_mismatch",
                    "assertion/credential rp_id does not match the "
                    "challenge rp_id")
            sign_count = assertion.get("sign_count")
            if not isinstance(sign_count, int) \
                    or isinstance(sign_count, bool) \
                    or sign_count <= cred["sign_count"]:
                raise IdentityError(
                    "sign_count_regressed",
                    "sign count did not increase; possible cloned "
                    "authenticator", credential_id=credential_id)
            payload = _assertion_payload(challenge, credential_id,
                                         sign_count, challenge["rp_id"])
            expected = hmac.new(bytes.fromhex(cred["public_key"]),
                                _canonical(payload),
                                hashlib.sha256).hexdigest()
            signature = assertion.get("signature")
            if not signature or not isinstance(signature, str) \
                    or not hmac.compare_digest(signature, expected):
                raise IdentityError(
                    "signature_invalid",
                    "assertion signature does not verify (wrong key "
                    "or tampered challenge)")
            cred["sign_count"] = sign_count
            return {"ok": True, "person_id": challenge["person_id"],
                    "credential_id": credential_id,
                    "purpose": challenge["purpose"],
                    "auth_method": "passkey-test-hmac",
                    "algorithm": TEST_ALGORITHM,
                    "verified_at": self._clock()}

    # -- record shares + privacy (store level) ---------------------------

    def share_record(self, record, *, entity, owner_id, grantee_id,
                     access="read", ttl_seconds=None, expires_at=None,
                     owner_field="owner_id"):
        """Scoped sharing grant: one record, one grantee, read/write,
        optional expiry. Only the record's owner may share it."""
        if access not in ("read", "write"):
            raise IdentityError("invalid_access",
                                "access must be 'read' or 'write'")
        owner = record_owner(record, owner_field)
        if owner is None or str(owner) != str(owner_id):
            raise IdentityError(
                "share_not_owner",
                "only the record owner may share it",
                owner_id=owner)
        if _record_id(record) is None:
            raise IdentityError("share_invalid",
                                "record has no id to scope the share to")
        with self._lock:
            self._require_person(owner_id)
            self._require_person(grantee_id)
            share = {"id": _new_id("share"), "entity": entity,
                     "record_id": _record_id(record), "owner_id": owner_id,
                     "grantee_id": grantee_id, "access": access,
                     "revoked": False, "created_at": self._clock(),
                     "expires_at": self._expiry(ttl_seconds, expires_at)}
            self._shares[share["id"]] = share
            return dict(share)

    def revoke_share(self, share_id):
        with self._lock:
            share = self._shares.get(share_id)
            if share is None or share["revoked"]:
                return False
            share["revoked"] = True
            return True

    def shares_for(self, grantee_id):
        with self._lock:
            return [dict(s) for s in self._shares.values()
                    if s["grantee_id"] == grantee_id]

    def get_share(self, share_id):
        with self._lock:
            share = self._shares.get(share_id)
            return dict(share) if share else None

    def shares_by_owner(self, owner_id):
        with self._lock:
            return [dict(s) for s in self._shares.values()
                    if s["owner_id"] == owner_id]

    def _explain(self, person_id, record, *, access, entity, product,
                 override_roles, owner_field):
        person = self._persons.get(person_id)
        if person is None or person["status"] != "active":
            return {"allowed": False, "reason": "person_inactive",
                    "owner_id": record_owner(record, owner_field)}
        roles = self.roles_for(person_id, product) if product else []
        return explain_record_access(
            person_id, record, access=access, roles=roles,
            override_roles=override_roles,
            shares=list(self._shares.values()), entity=entity,
            owner_field=owner_field, now=self._clock())

    def can_read(self, person_id, record, *, entity=None, product=None,
                 override_roles=(), owner_field="owner_id"):
        """Owner, live share, or a declared read-override role."""
        with self._lock:
            return self._explain(
                person_id, record, access="read", entity=entity,
                product=product, override_roles=override_roles,
                owner_field=owner_field)["allowed"]

    def can_write(self, person_id, record, *, entity=None, product=None,
                  write_override_roles=(), owner_field="owner_id"):
        """Owner, live write share, or a declared *write*-override
        role. Read-override roles do not imply write override."""
        with self._lock:
            return self._explain(
                person_id, record, access="write", entity=entity,
                product=product, override_roles=write_override_roles,
                owner_field=owner_field)["allowed"]

    def assert_can_read(self, person_id, record, **kw):
        with self._lock:
            verdict = self._explain(person_id, record, access="read",
                                    entity=kw.get("entity"),
                                    product=kw.get("product"),
                                    override_roles=kw.get(
                                        "override_roles", ()),
                                    owner_field=kw.get("owner_field",
                                                       "owner_id"))
            if not verdict["allowed"]:
                raise IdentityError(
                    "record_access_denied",
                    f"person {person_id!r} may not read this record "
                    f"({verdict['reason']})", person_id=person_id,
                    reason=verdict["reason"])
            return verdict

    def assert_can_write(self, person_id, record, **kw):
        with self._lock:
            verdict = self._explain(person_id, record, access="write",
                                    entity=kw.get("entity"),
                                    product=kw.get("product"),
                                    override_roles=kw.get(
                                        "write_override_roles", ()),
                                    owner_field=kw.get("owner_field",
                                                       "owner_id"))
            if not verdict["allowed"]:
                raise IdentityError(
                    "record_access_denied",
                    f"person {person_id!r} may not write this record "
                    f"({verdict['reason']})", person_id=person_id,
                    reason=verdict["reason"])
            return verdict

    def filter_readable(self, person_id, records, *, entity=None,
                        product=None, override_roles=(),
                        owner_field="owner_id"):
        """The subset of ``records`` this person may read -- the
        list-endpoint enforcement of per-record privacy."""
        return [r for r in records
                if self.can_read(person_id, r, entity=entity,
                                 product=product,
                                 override_roles=override_roles,
                                 owner_field=owner_field)]

    # -- field-level privacy (v0.7) ---------------------------------------
    # Read-only enforcement over the module-level helpers below, wired
    # to this store's live shares/roles. ``privacy`` is an entity node,
    # a {field: level} dict, or a list of field specs (see
    # ``field_privacy``). No persistence needed: nothing mutates.

    def _field_kwargs(self, person_id, *, entity, product,
                      override_roles, write_override_roles, owner_field):
        person = self._persons.get(person_id) if person_id else None
        inactive = person_id is not None and (
            person is None or person["status"] != "active")
        return {
            "roles": self.roles_for(person_id, product)
                     if person_id and product and not inactive else [],
            "override_roles": override_roles,
            "write_override_roles": write_override_roles,
            "shares": list(self._shares.values()),
            "entity": entity, "owner_field": owner_field,
            "now": self._clock(), "_viewer_inactive": inactive,
        }

    def explain_field(self, person_id, record, field, privacy, *,
                      access="read", entity=None, product=None,
                      override_roles=(), write_override_roles=(),
                      owner_field="owner_id"):
        with self._lock:
            kw = self._field_kwargs(
                person_id, entity=entity, product=product,
                override_roles=override_roles,
                write_override_roles=write_override_roles,
                owner_field=owner_field)
            return explain_field_access(person_id, record, field,
                                        privacy, access=access, **kw)

    def filter_fields_for(self, person_id, record, privacy, *,
                          entity=None, product=None, override_roles=(),
                          owner_field="owner_id"):
        """Copy of ``record`` with every field this person may not
        read removed. Apply on every read/list/search response."""
        with self._lock:
            kw = self._field_kwargs(
                person_id, entity=entity, product=product,
                override_roles=override_roles, write_override_roles=(),
                owner_field=owner_field)
            return filter_record_fields(person_id, record, privacy, **kw)

    def assert_can_write_fields(self, person_id, record, changes,
                                privacy, *, entity=None, product=None,
                                write_override_roles=(),
                                owner_field="owner_id"):
        """Raise ``field_write_denied`` if any field in ``changes``
        (dict of field -> new value; values never echoed) is a
        private/owner_only field of someone else's record."""
        with self._lock:
            kw = self._field_kwargs(
                person_id, entity=entity, product=product,
                override_roles=(),
                write_override_roles=write_override_roles,
                owner_field=owner_field)
            return assert_field_writes(person_id, record, changes,
                                       privacy, **kw)

    def search_visible(self, person_id, records, query, privacy, *,
                       entity=None, product=None, override_roles=(),
                       owner_field="owner_id"):
        """Records matching ``query`` on fields this person may read
        only, returned field-filtered. Private values never match,
        so search cannot be used as an oracle for them."""
        with self._lock:
            kw = self._field_kwargs(
                person_id, entity=entity, product=product,
                override_roles=override_roles, write_override_roles=(),
                owner_field=owner_field)
            return search_visible_records(person_id, records, query,
                                          privacy, **kw)

    # -- persistence snapshot ---------------------------------------------

    def export_state(self):
        """JSON-serialisable snapshot (no challenges, no private
        material -- none is ever stored)."""
        with self._lock:
            return {
                "persons": [dict(p) for p in self._persons.values()],
                "role_assignments": [dict(a) for a in
                                     self._role_assignments.values()],
                "grants": [dict(g) for g in self._grants.values()],
                "credentials": [dict(c) for c in
                                self._credentials.values()],
                "shares": [dict(s) for s in self._shares.values()],
            }

    @classmethod
    def import_state(cls, state, clock=time.time, audit_key=None):
        store = cls(clock=clock, audit_key=audit_key)
        for person in state.get("persons", []):
            store._persons[person["person_id"]] = dict(person)
        for assignment in state.get("role_assignments", []):
            store._role_assignments[assignment["id"]] = dict(assignment)
        for grant in state.get("grants", []):
            store._grants[grant["id"]] = dict(grant)
        for cred in state.get("credentials", []):
            store._credentials[cred["credential_id"]] = dict(cred)
        for share in state.get("shares", []):
            store._shares[share["id"]] = dict(share)
        return store


# ----------------------------------------------------------------------
# Persistent identity store (v0.6): SQLite alongside the runtime DB
# ----------------------------------------------------------------------

IDENTITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS identity_persons (
    person_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    email TEXT,
    status TEXT NOT NULL,
    created_at REAL,
    data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identity_role_assignments (
    id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL,
    product TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    expires_at REAL,
    data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identity_grants (
    id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    entity TEXT,
    product TEXT,
    max_amount_minor INTEGER,
    currency TEXT,
    granted_by TEXT,
    parent_grant_id TEXT,
    delegable INTEGER NOT NULL DEFAULT 0,
    revoked INTEGER NOT NULL DEFAULT 0,
    expires_at REAL,
    data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identity_shares (
    id TEXT PRIMARY KEY,
    entity TEXT,
    record_id TEXT,
    owner_id TEXT NOT NULL,
    grantee_id TEXT NOT NULL,
    access TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    expires_at REAL,
    data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identity_credentials (
    credential_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    sign_count INTEGER NOT NULL DEFAULT 0,
    data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identity_person_sessions (
    session_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    auth_method TEXT,
    created_at REAL NOT NULL,
    expires_at REAL,
    revoked INTEGER NOT NULL DEFAULT 0
);
"""

_PERSON_TOKEN_PREFIX = "whole_person_"


class PersistentIdentityStore(IdentityStore):
    """IdentityStore write-through persisted to SQLite (v0.6).

    ``db`` is a ``sqlite3.Connection`` (the runtime passes its own, so
    identity lives alongside records/events in one database file) or a
    filesystem path / ``":memory:"`` for a standalone store. Persons,
    role assignments, capability grants -- delegations are grants with
    ``parent_grant_id`` set, so the cascade tree survives restart --
    sharing grants, credentials and person sessions are loaded on
    construction and re-persisted after every successful mutation, in
    one transaction. Key columns are real/queryable; ``data_json``
    carries the full dict for exact round-tripping.

    Person sessions are bearer tokens distinct from actor-role tokens:
    ``whole_person_...`` prefix, only the SHA-256 hash is stored, with
    expiry and live revocation. Disabling a person revokes all their
    sessions permanently (re-enabling does not resurrect old tokens).

    Honest limits: persistence is a full-snapshot rewrite per mutation
    (fine at local scale, not a multi-writer store -- one process owns
    the database; a second process writing the same file can be
    overwritten). ``external_lock`` lets the runtime serialise identity
    writes with its own connection use. Challenges stay in-memory.
    """

    def __init__(self, db=":memory:", clock=time.time, audit_key=None,
                 external_lock=None):
        super().__init__(clock=clock, audit_key=audit_key)
        self._external_lock = external_lock or threading.RLock()
        self._owns_connection = not isinstance(db, sqlite3.Connection)
        if self._owns_connection:
            self._conn = sqlite3.connect(db, check_same_thread=False)
        else:
            self._conn = db
        self._sessions = {}   # session_id -> session dict (hash only)
        with self._external_lock:
            self._conn.executescript(IDENTITY_SCHEMA)
            self._conn.commit()
            self._load()

    # -- load / persist ---------------------------------------------------

    def _load(self):
        def rows(table):
            return [json.loads(r[0]) for r in self._conn.execute(
                f"SELECT data_json FROM {table}")]
        with self._lock:
            for person in rows("identity_persons"):
                self._persons[person["person_id"]] = person
            for a in rows("identity_role_assignments"):
                self._role_assignments[a["id"]] = a
            for grant in rows("identity_grants"):
                self._grants[grant["id"]] = grant
            for cred in rows("identity_credentials"):
                self._credentials[cred["credential_id"]] = cred
            for share in rows("identity_shares"):
                self._shares[share["id"]] = share
            for row in self._conn.execute(
                    "SELECT session_id, person_id, token_hash,"
                    " auth_method, created_at, expires_at, revoked"
                    " FROM identity_person_sessions"):
                self._sessions[row[0]] = {
                    "session_id": row[0], "person_id": row[1],
                    "token_hash": row[2], "auth_method": row[3],
                    "created_at": row[4], "expires_at": row[5],
                    "revoked": bool(row[6])}

    def _persist(self):
        """Rewrite identity tables from memory, one transaction.
        Caller holds the external lock."""
        state = self.export_state()
        with self._lock:
            sessions = [dict(s) for s in self._sessions.values()]
        with self._conn:
            for table in ("identity_persons",
                          "identity_role_assignments", "identity_grants",
                          "identity_shares", "identity_credentials",
                          "identity_person_sessions"):
                self._conn.execute(f"DELETE FROM {table}")
            for p in state["persons"]:
                self._conn.execute(
                    "INSERT INTO identity_persons VALUES (?,?,?,?,?,?)",
                    (p["person_id"], p["display_name"], p.get("email"),
                     p["status"], p.get("created_at"),
                     json.dumps(p, default=str)))
            for a in state["role_assignments"]:
                self._conn.execute(
                    "INSERT INTO identity_role_assignments"
                    " VALUES (?,?,?,?,?,?,?)",
                    (a["id"], a["person_id"], a["product"],
                     a["actor_role"], int(bool(a["revoked"])),
                     a.get("expires_at"), json.dumps(a, default=str)))
            for g in state["grants"]:
                self._conn.execute(
                    "INSERT INTO identity_grants"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (g["id"], g["person_id"], g["operation"],
                     g.get("entity"), g.get("product"),
                     g.get("max_amount_minor"), g.get("currency"),
                     g.get("granted_by"), g.get("parent_grant_id"),
                     int(bool(g.get("delegable"))),
                     int(bool(g["revoked"])), g.get("expires_at"),
                     json.dumps(g, default=str)))
            for s in state["shares"]:
                self._conn.execute(
                    "INSERT INTO identity_shares VALUES (?,?,?,?,?,?,?,?,?)",
                    (s["id"], s.get("entity"),
                     None if s.get("record_id") is None
                     else str(s["record_id"]),
                     s["owner_id"], s["grantee_id"], s["access"],
                     int(bool(s["revoked"])), s.get("expires_at"),
                     json.dumps(s, default=str)))
            for c in state["credentials"]:
                self._conn.execute(
                    "INSERT INTO identity_credentials VALUES (?,?,?,?,?)",
                    (c["credential_id"], c["person_id"],
                     int(bool(c["revoked"])), c.get("sign_count", 0),
                     json.dumps(c, default=str)))
            for s in sessions:
                self._conn.execute(
                    "INSERT INTO identity_person_sessions"
                    " VALUES (?,?,?,?,?,?,?)",
                    (s["session_id"], s["person_id"], s["token_hash"],
                     s.get("auth_method"), s["created_at"],
                     s.get("expires_at"), int(bool(s["revoked"]))))

    def _mutate(self, fn, *args, **kwargs):
        with self._external_lock:
            result = fn(*args, **kwargs)
            self._persist()
            return result

    def close(self):
        if self._owns_connection:
            with self._external_lock:
                self._conn.close()

    # -- mutating IdentityStore methods, persisted ------------------------
    # (Reads stay in-memory; every write below survives restart.)

    def create_person(self, *a, **kw):
        return self._mutate(super().create_person, *a, **kw)

    def disable_person(self, person_id):
        with self._external_lock:
            result = super().disable_person(person_id)
            # Disabling kills live sessions for good; re-enabling the
            # person must not resurrect a token issued before.
            with self._lock:
                for session in self._sessions.values():
                    if session["person_id"] == person_id:
                        session["revoked"] = True
            self._persist()
            return result

    def enable_person(self, *a, **kw):
        return self._mutate(super().enable_person, *a, **kw)

    def assign_role(self, *a, **kw):
        return self._mutate(super().assign_role, *a, **kw)

    def revoke_role(self, *a, **kw):
        return self._mutate(super().revoke_role, *a, **kw)

    def grant_capability(self, *a, **kw):
        return self._mutate(super().grant_capability, *a, **kw)

    def delegate(self, *a, **kw):
        return self._mutate(super().delegate, *a, **kw)

    def revoke_grant(self, *a, **kw):
        return self._mutate(super().revoke_grant, *a, **kw)

    def revoke_person_grants(self, *a, **kw):
        return self._mutate(super().revoke_person_grants, *a, **kw)

    def register_credential(self, *a, **kw):
        return self._mutate(super().register_credential, *a, **kw)

    def revoke_credential(self, *a, **kw):
        return self._mutate(super().revoke_credential, *a, **kw)

    def verify_assertion(self, *a, **kw):
        # Persists the advanced sign_count (clone detection survives
        # restart). The challenge itself is never persisted.
        return self._mutate(super().verify_assertion, *a, **kw)

    def verify_webauthn_assertion(self, *a, **kw):
        return self._mutate(super().verify_webauthn_assertion, *a, **kw)

    def share_record(self, *a, **kw):
        return self._mutate(super().share_record, *a, **kw)

    def revoke_share(self, *a, **kw):
        return self._mutate(super().revoke_share, *a, **kw)

    # -- person sessions (tokens distinct from actor-role tokens) ---------

    def issue_person_session(self, person_id, ttl_seconds=86400,
                             auth_method="person_token"):
        """Mint a person session token; only its hash is stored.

        Coordinator-gated, like root grants: whoever calls this is
        asserting the person's identity was verified out of band (or
        via ``verify_assertion``). ``ttl_seconds=None`` never expires.
        Returns ``{token, session_id, person_id, expires_at, ...}`` --
        the token itself is shown exactly once, here.
        """
        with self._external_lock:
            with self._lock:
                self._require_person(person_id)
                token = _PERSON_TOKEN_PREFIX + secrets.token_urlsafe(32)
                session = {
                    "session_id": _new_id("session"),
                    "person_id": person_id,
                    "token_hash": hashlib.sha256(
                        token.encode()).hexdigest(),
                    "auth_method": auth_method,
                    "created_at": self._clock(),
                    "expires_at": None if ttl_seconds is None
                    else self._clock() + ttl_seconds,
                    "revoked": False}
                self._sessions[session["session_id"]] = session
            self._persist()
            return {"token": token, "session_id": session["session_id"],
                    "person_id": person_id, "auth_method": auth_method,
                    "created_at": session["created_at"],
                    "expires_at": session["expires_at"]}

    def authenticate_person_session(self, token):
        """Resolve a person token to its session, or raise with a
        distinct code: ``person_token_invalid`` (forged/unknown,
        including an actor-role token presented here),
        ``person_token_revoked``, ``person_token_expired``,
        ``person_disabled`` / ``person_unknown``."""
        if not token or not isinstance(token, str) \
                or not token.startswith(_PERSON_TOKEN_PREFIX):
            raise IdentityError(
                "person_token_invalid",
                "person token is missing or malformed (actor-role "
                "tokens are not person tokens)")
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            session = next((s for s in self._sessions.values()
                            if hmac.compare_digest(s["token_hash"],
                                                   digest)), None)
            if session is None:
                raise IdentityError("person_token_invalid",
                                    "person token is not recognised")
            if session["revoked"]:
                raise IdentityError("person_token_revoked",
                                    "person session was revoked",
                                    person_id=session["person_id"])
            if self._expired(session["expires_at"]):
                raise IdentityError("person_token_expired",
                                    "person session has expired",
                                    person_id=session["person_id"])
            self._require_person(session["person_id"])
            return {k: session[k] for k in
                    ("session_id", "person_id", "auth_method",
                     "created_at", "expires_at")}

    def revoke_person_session(self, token=None, session_id=None):
        """Revoke one session by token or id; True if it was live."""
        with self._external_lock:
            with self._lock:
                target = None
                if session_id is not None:
                    target = self._sessions.get(session_id)
                elif token:
                    digest = hashlib.sha256(
                        str(token).encode()).hexdigest()
                    target = next(
                        (s for s in self._sessions.values()
                         if hmac.compare_digest(s["token_hash"], digest)),
                        None)
                if target is None or target["revoked"]:
                    return False
                target["revoked"] = True
            self._persist()
            return True

    def revoke_person_sessions(self, person_id):
        """Revoke every live session of a person; returns the count."""
        with self._external_lock:
            count = 0
            with self._lock:
                for session in self._sessions.values():
                    if session["person_id"] == person_id \
                            and not session["revoked"]:
                        session["revoked"] = True
                        count += 1
            if count:
                self._persist()
            return count

    def list_person_sessions(self, person_id):
        """Session metadata for a person (never token hashes)."""
        with self._lock:
            return [{k: s[k] for k in
                     ("session_id", "person_id", "auth_method",
                      "created_at", "expires_at", "revoked")}
                    for s in self._sessions.values()
                    if s["person_id"] == person_id]


# ----------------------------------------------------------------------
# Field-level privacy (v0.7)
# ----------------------------------------------------------------------
# Syntax (parser-compatible today): privacy is a field modifier, in
# the same position as `unique`/`required`:
#
#     entity Profile {
#       fields: [name: Text, email: Email private,
#                phone: Phone owner_only, note: Text shared]
#       ...
#     }
#
# The parser already carries these through as `field_modifiers`
# (verified against whole.parser); the only wiring still needed is
# adding PRIVACY_MODIFIERS to whole.typed.MODIFIERS so checker rule
# W016 stops rejecting them (coordinator-owned file, not done here).
# Undeclared fields default to `public`. If several privacy modifiers
# are stacked on one field the most restrictive wins (fail closed).
#
# Read matrix (viewer -> field level):
#   level       anonymous  other person  share(read)  role-override  owner
#   public        yes         yes           yes           yes        yes
#   shared         no          no           yes           yes        yes
#   private        no          no            no           yes        yes
#   owner_only     no          no            no            no        yes
# Write matrix: `public`/`shared` follow record-level write access
# (owner, write share, or declared write-override role -- this layer
# never widens record write access; anonymous never writes).
# `private`/`owner_only` are owner-write-only: no share and no role
# override may write them, so a shared record cannot have its private
# fields tampered with by the grantee or an admin role.
#
# Denials are structured: {allowed: False, reason, field, privacy,
# owner_id} with reason one of `anonymous`, `person_inactive`,
# `shared_field`, `private_field`, `owner_only_field`,
# `record_write_denied`. Values are never included in a denial.

PRIVACY_LEVELS = ("public", "shared", "private", "owner_only")
PRIVACY_MODIFIERS = frozenset(PRIVACY_LEVELS)
_PRIVACY_RANK = {level: i for i, level in enumerate(PRIVACY_LEVELS)}


def field_privacy(entity_or_spec):
    """{field: level} from an entity node, {field: level} dict, or a
    list of field-spec strings (``"email: Email private"``).

    Only non-public fields are returned; absence means ``public``.
    Unknown levels raise ``invalid_privacy`` -- a typo must fail
    loudly, never silently become public.
    """
    result = {}

    def put(field, level):
        if level not in _PRIVACY_RANK:
            raise IdentityError(
                "invalid_privacy",
                f"unknown privacy level {level!r} for field {field!r}; "
                f"use one of {list(PRIVACY_LEVELS)}",
                field=field, privacy=level)
        current = result.get(field, "public")
        if _PRIVACY_RANK[level] > _PRIVACY_RANK[current]:
            result[field] = level

    if entity_or_spec is None:
        return {}
    if isinstance(entity_or_spec, dict) and "fields" not in entity_or_spec \
            and "field_modifiers" not in entity_or_spec:
        for field, level in entity_or_spec.items():
            put(str(field), str(level).lower())
    elif isinstance(entity_or_spec, (list, tuple)):
        for item in entity_or_spec:
            text = str(item).strip()
            name = text.split(":")[0].strip().rstrip("?")
            for word in text.replace(":", " ").split()[1:]:
                if word.lower() in PRIVACY_MODIFIERS:
                    put(name, word.lower())
    elif isinstance(entity_or_spec, dict):
        modifiers = {}
        raw = entity_or_spec.get("field_modifiers")
        if isinstance(raw, dict):
            modifiers = {k: list(v) for k, v in raw.items()}
        fields = entity_or_spec.get("fields", {})
        specs = fields.get("fields") if isinstance(fields, dict) else None
        for item in specs or ():
            text = str(item).strip()
            name = text.split(":")[0].strip().rstrip("?")
            for word in text.replace(":", " ").split()[1:]:
                if word.lower() in PRIVACY_MODIFIERS:
                    modifiers.setdefault(name, []).append(word.lower())
        for field, mods in modifiers.items():
            for mod in mods:
                if str(mod).lower() in PRIVACY_MODIFIERS:
                    put(str(field), str(mod).lower())
    else:
        raise IdentityError(
            "invalid_privacy",
            "privacy must be an entity node, {field: level} dict, or "
            "list of field specs")
    return {f: lvl for f, lvl in result.items() if lvl != "public"}


def _record_data(record):
    """(container, data_dict) for flat or runtime-shaped records."""
    if isinstance(record, dict) and isinstance(record.get("data"), dict):
        return record, record["data"]
    return record, record if isinstance(record, dict) else {}


def explain_field_access(viewer_id, record, field, privacy, *,
                         access="read", roles=(), override_roles=(),
                         write_override_roles=(), shares=(), entity=None,
                         owner_field="owner_id", now=None,
                         _viewer_inactive=False):
    """Why ``viewer_id`` may (or may not) read/write one field.

    ``privacy`` is anything :func:`field_privacy` accepts. This layer
    composes with record-level access: it can only narrow it. A
    ``public`` field on a record the viewer cannot read at all is
    still the caller's record-level decision -- but ``shared`` and
    above additionally require owner/share/role as per the matrix
    above, and private writes are owner-only regardless.
    """
    if access not in ("read", "write"):
        raise IdentityError("invalid_access",
                            "access must be 'read' or 'write'")
    levels = field_privacy(privacy)
    level = levels.get(field, "public")
    owner = record_owner(record, owner_field)
    verdict = {"allowed": False, "field": field, "privacy": level,
               "owner_id": owner, "access": access}
    is_owner = viewer_id is not None and owner is not None \
        and str(owner) == str(viewer_id)
    if _viewer_inactive and not (level == "public"
                                  and access == "read"):
        # A disabled/unknown person keeps only anonymous public read.
        return {**verdict, "reason": "person_inactive"}
    if is_owner:
        return {**verdict, "allowed": True, "reason": "owner"}
    if access == "write" and level in ("private", "owner_only"):
        return {**verdict, "reason": f"{level}_field"}
    if level == "public" and access == "read":
        return {**verdict, "allowed": True, "reason": "public"}
    if viewer_id is None:
        return {**verdict, "reason": "anonymous"}
    if level == "owner_only":
        return {**verdict, "reason": "owner_only_field"}
    # shared / private (read) and public / shared (write): share or
    # declared role override, with write needing write-grade access.
    override = write_override_roles if access == "write" \
        else override_roles
    if level != "private" or access == "read":
        for share in shares or ():
            if _share_allows(share, viewer_id, record, entity,
                             access, now):
                if level == "private":
                    break  # a share never unlocks a private field
                return {**verdict, "allowed": True, "reason": "share",
                        "share_id": share.get("id")}
        if set(roles or ()) & set(override or ()):
            return {**verdict, "allowed": True,
                    "reason": "role_override"}
    if access == "write":
        return {**verdict, "reason": "record_write_denied"}
    return {**verdict, "reason": f"{level}_field"}


def can_read_field(viewer_id, record, field, privacy, **kw):
    kw["access"] = "read"
    return explain_field_access(viewer_id, record, field, privacy,
                                **kw)["allowed"]


def can_write_field(viewer_id, record, field, privacy, **kw):
    kw["access"] = "write"
    return explain_field_access(viewer_id, record, field, privacy,
                                **kw)["allowed"]


def field_access_map(viewer_id, record, privacy, *, access="read", **kw):
    """{field: verdict} for every field present on the record."""
    _, data = _record_data(record)
    return {field: explain_field_access(viewer_id, record, field,
                                        privacy, access=access, **kw)
            for field in data}


def filter_record_fields(viewer_id, record, privacy, **kw):
    """Deep copy of ``record`` with unreadable fields removed.

    Preserves the runtime shape (``{"id", "entity", "data": {...}}``):
    filtering happens inside ``data``; top-level metadata stays.
    The owner field itself is kept when present so clients can still
    tell whose record it is (declare it private to hide it).
    """
    import copy
    if not isinstance(record, dict):
        return record
    filtered = copy.deepcopy(record)
    _, data = _record_data(filtered)
    for field in list(data):
        if not can_read_field(viewer_id, record, field, privacy, **kw):
            del data[field]
    return filtered


def filter_records_fields(viewer_id, records, privacy, **kw):
    return [filter_record_fields(viewer_id, r, privacy, **kw)
            for r in records]


def check_field_write(viewer_id, record, field, privacy, **kw):
    """Verdict for one field write; raises ``field_write_denied``."""
    kw["access"] = "write"
    verdict = explain_field_access(viewer_id, record, field, privacy,
                                   **kw)
    if not verdict["allowed"]:
        raise IdentityError(
            "field_write_denied",
            f"person {viewer_id!r} may not write field {field!r} "
            f"({verdict['privacy']}: {verdict['reason']})",
            field=field, privacy=verdict["privacy"],
            reason=verdict["reason"], person_id=viewer_id)
    return verdict


def assert_field_writes(viewer_id, record, changes, privacy, **kw):
    """All-or-nothing write check for a {field: value} change set.

    Raises one ``field_write_denied`` naming every denied field
    (never their values). Returns {field: verdict} when all pass,
    so the caller applies the whole change set or none of it.
    """
    if not isinstance(changes, dict):
        raise IdentityError("invalid_change",
                            "changes must be a {field: value} dict")
    verdicts = {}
    denied = []
    for field in changes:
        verdict = explain_field_access(viewer_id, record, field,
                                       privacy, access="write", **kw)
        verdicts[field] = verdict
        if not verdict["allowed"]:
            denied.append(field)
    if denied:
        raise IdentityError(
            "field_write_denied",
            f"person {viewer_id!r} may not write field(s) "
            f"{sorted(denied)} on this record",
            fields=sorted(denied),
            reasons={f: verdicts[f]["reason"] for f in denied},
            person_id=viewer_id)
    return verdicts


def search_visible_records(viewer_id, records, query, privacy, **kw):
    """Substring search that cannot leak private field values.

    A record matches only if ``query`` appears in a field the viewer
    may read; matching records are returned field-filtered. Searching
    for an exact private value therefore returns nothing for a
    non-owner -- no oracle, no count leak beyond the returned list.
    """
    needle = str(query or "").strip().lower()
    if not needle:
        return filter_records_fields(viewer_id, records, privacy, **kw)
    hits = []
    for record in records:
        _, data = _record_data(record)
        for field, value in data.items():
            if value is None or isinstance(value, (dict, list)):
                continue
            if needle in str(value).lower() and can_read_field(
                    viewer_id, record, field, privacy, **kw):
                hits.append(filter_record_fields(viewer_id, record,
                                                 privacy, **kw))
                break
    return hits
