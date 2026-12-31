"""Identity sync between Whole runtimes (v0.7 lane 2).

Replicates identity state -- persons, per-product role assignments,
capability grants (delegations included, via ``parent_grant_id``),
revocations and record sharing grants -- between two
:class:`whole.identity.IdentityStore` instances (in-memory or
persistent) as signed envelopes, the same transport shape as
``whole/sync.py`` event replication: export a JSON envelope here,
move it however you like (file, HTTP, in-process), import it there.
No transport is baked in.

Merge rules (deterministic, idempotent, order-independent)
-----------------------------------------------------------
Every item carries a version stamp ``(lamport, node_id)``. A node
detects local changes by fingerprinting store items, so direct
``IdentityStore`` mutations (grant/revoke/disable/share...) are
picked up at the next export without the store knowing about sync.
Merging two copies of one item:

- General fields: last-writer-wins by version stamp, canonical-JSON
  tiebreak. The winning stamp is retained, so re-export propagates
  it and both sides converge to identical state *and* stamps.
- Revocation is monotonic and wins over stale grants: ``revoked``
  merges by OR for grants, roles and shares. Once revoked anywhere,
  no stale envelope can un-revoke it; re-granting mints a new id.
  Revoking a grant also cascades to descendant delegations on the
  importing side, with the same ``cascade:<id>`` reason the store
  itself uses.
- Tombstones: an item that disappears from a store, or is revoked
  before a peer ever saw it, travels as a tombstone
  ``{kind, id, version, reason}``. Tombstones merge by union and are
  applied to items whenever they arrive, so a grant created offline
  on a stale node is *born revoked* on a node that already holds its
  tombstone. Person tombstones disable the person.
- Grant scope only ever narrows on merge: earliest ``expires_at``,
  smallest ``max_amount_minor`` (``None`` = unlimited loses to any
  cap), ``delegable`` by AND. An expired grant therefore cannot
  resurrect: its expiry is immutable per id and merge takes the
  earliest copy. Scope identity fields (person/operation/entity/
  product/currency/parent) that disagree resolve to the more
  restrictive value (a concrete value beats ``None``/``"*"``), then
  canonical order -- never to a wider scope.
- Person ``status`` is ordinary LWW (disable, then a later
  re-enable, both propagate); a person tombstone forces disabled.

Signing: envelopes are HMAC-SHA256 signed with a key passed in by
the caller (``whole.security`` patterns; load it with
``security.load_key`` from env/0600 file). The key is never stored
in the envelope, the sync state, or logs. Unsigned, forged or
wrong-key envelopes are rejected whole -- nothing is applied.
Export/import without a key raise ``identity_sync_key_required``;
there is deliberately no trusted-peer mode for identity state.

Never synced: person sessions, challenges, credentials. Sessions
and challenges are local secrets/short-lived by design; credential
verification material in the test authenticator is signing-
equivalent (see ``whole/identity.py`` honest limits), so it must
not travel in an envelope either. A person synced to a new runtime
re-registers a credential / gets a fresh session there.

Honest limits
-------------
- HMAC is a shared secret: any holder can forge envelopes. This
  authenticates *peers who share the key*, not individual nodes;
  per-node public-key identity is future work.
- Sync metadata (versions, tombstones, Lamport clock) lives in the
  ``IdentitySyncNode``; persist ``node.state_dict()`` alongside the
  database and ``restore`` it on restart, or a restarted node
  re-stamps items from scratch (merge stays safe -- revocation and
  narrowing are monotonic -- but LWW history is lost).
- Wall-clock expiry still depends on each node's clock; a node with
  a fast clock expires grants early, a slow clock honours them
  longer. Lamport stamps order *changes*, not expiry.
- Importing into a ``PersistentIdentityStore`` persists the merged
  state through its own ``_persist`` (duck-typed); the coordinator
  should hold the runtime lock if it shares the connection.
"""
import hashlib
import json
import time

from .identity import IdentityError
from .security import sign_event, verify_event

__all__ = [
    "FORMAT", "IdentitySyncNode", "sync_identity_nodes",
    "export_identity", "import_identity", "sign_envelope",
    "verify_envelope",
]

FORMAT = "whole-identity-sync/1"

# kind -> (store attribute, id field)
_KINDS = {
    "persons": ("_persons", "person_id"),
    "role_assignments": ("_role_assignments", "id"),
    "grants": ("_grants", "id"),
    "shares": ("_shares", "id"),
}


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)


def _fingerprint(item):
    return hashlib.sha256(_canonical(item).encode("utf-8")).hexdigest()


def _key_bytes(key):
    if key is None or key == b"" or key == "":
        raise IdentityError(
            "identity_sync_key_required",
            "identity sync requires an HMAC key passed in by the "
            "caller (see whole.security.load_key); unsigned identity "
            "state is never exported or imported")
    return key.encode("utf-8") if isinstance(key, str) else key


def sign_envelope(envelope, key):
    """Return a signed copy of an identity-sync envelope."""
    return sign_event(dict(envelope), _key_bytes(key))


def verify_envelope(envelope, key):
    """True only if the envelope signature verifies under ``key``."""
    if not isinstance(envelope, dict) \
            or envelope.get("format") != FORMAT:
        return False
    try:
        return verify_event(envelope, _key_bytes(key))
    except IdentityError:
        return False


def _restrictive(a, b):
    """More restrictive of two scope values (concrete beats wildcard)."""
    if a == b:
        return a
    if a is None or a == "*":
        return b
    if b is None or b == "*":
        return a
    return min(a, b, key=lambda v: _canonical(v))


def _earliest(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def _merge_item(kind, local, incoming, local_version, incoming_version):
    """Deterministic merge of two copies of one item.

    Returns (merged_dict, winning_version). Pure function of the two
    (data, version) pairs, so arrival order cannot change the result.
    """
    local_key = (local_version, _canonical(local))
    incoming_key = (incoming_version, _canonical(incoming))
    if incoming_key > local_key:
        merged, version = dict(incoming), incoming_version
        other = local
    else:
        merged, version = dict(local), local_version
        other = incoming
    version = max(local_version, incoming_version)

    if kind in ("grants", "role_assignments", "shares"):
        # Revocation is monotonic: it wins over any stale live copy.
        if local.get("revoked") or incoming.get("revoked"):
            revoked_side = local if local.get("revoked") else incoming
            if local.get("revoked") and incoming.get("revoked"):
                # Deterministic pick of revocation metadata.
                revoked_side = min(
                    (local, incoming),
                    key=lambda d: _canonical(
                        {k: d.get(k) for k in
                         ("revoked_reason", "revoked_by")}))
            merged["revoked"] = True
            for field in ("revoked_reason", "revoked_by"):
                if field in revoked_side:
                    merged[field] = revoked_side[field]
        merged["expires_at"] = _earliest(local.get("expires_at"),
                                         incoming.get("expires_at"))
    if kind == "grants":
        # Scope only narrows; expiry/cap can never widen on merge,
        # so an expired or capped grant cannot resurrect wider.
        for field in ("person_id", "operation", "entity", "product",
                      "currency", "parent_grant_id", "granted_by"):
            merged[field] = _restrictive(local.get(field),
                                         incoming.get(field))
        caps = [c for c in (local.get("max_amount_minor"),
                            incoming.get("max_amount_minor"))
                if c is not None]
        merged["max_amount_minor"] = min(caps) if caps else None
        merged["delegable"] = bool(local.get("delegable")) \
            and bool(incoming.get("delegable"))
    if kind == "shares":
        for field in ("entity", "record_id", "owner_id", "grantee_id"):
            merged[field] = _restrictive(local.get(field),
                                         incoming.get(field))
        # read is more restrictive than write.
        if "read" in (local.get("access"), incoming.get("access")):
            merged["access"] = "read"
    if kind == "role_assignments":
        for field in ("person_id", "product", "actor_role"):
            merged[field] = _restrictive(local.get(field),
                                         incoming.get(field))
    # created_at: earliest claim wins (identity fields are immutable
    # in practice; this keeps the merge order-independent).
    created = [c for c in (local.get("created_at"),
                           incoming.get("created_at")) if c is not None]
    if created:
        merged["created_at"] = min(created)
    return merged, version


class IdentitySyncNode:
    """One runtime's identity-sync endpoint.

    ``store`` is an ``IdentityStore`` (or persistent subclass),
    ``node_id`` a stable unique id for this runtime, ``key`` the
    shared HMAC key (bytes/str; may instead be passed per call).
    The key is held only in memory for signing and never persisted
    or logged.
    """

    def __init__(self, store, node_id, key=None):
        if not isinstance(node_id, str) or not node_id.strip():
            raise IdentityError("identity_sync_invalid",
                                "node_id must be a non-empty string")
        self.store = store
        self.node_id = node_id.strip()
        self._key = _key_bytes(key) if key is not None else None
        self._lamport = 0
        self._versions = {}      # (kind, id) -> (lamport, node_id)
        self._fingerprints = {}  # (kind, id) -> sha256 of last seen
        self._tombstones = {}    # (kind, id) -> {version, reason}
        self._observe(initial=True)

    # -- change detection -------------------------------------------------

    def _items(self, kind):
        attr, _ = _KINDS[kind]
        return getattr(self.store, attr)

    def _observe(self, initial=False):
        """Stamp locally-changed items; tombstone vanished ones.

        Runs before every export/import/hash so direct store
        mutations are captured. Idempotent when nothing changed.
        """
        seen = set()
        for kind, (_, id_field) in _KINDS.items():
            for item_id, item in list(self._items(kind).items()):
                key = (kind, str(item_id))
                seen.add(key)
                fingerprint = _fingerprint(item)
                if self._fingerprints.get(key) == fingerprint:
                    continue
                if initial and key not in self._versions:
                    version = (0, self.node_id)
                else:
                    self._lamport += 1
                    version = (self._lamport, self.node_id)
                # A local change always outranks the stamp it replaces.
                if key in self._versions \
                        and self._versions[key] >= version:
                    self._lamport = self._versions[key][0] + 1
                    version = (self._lamport, self.node_id)
                self._versions[key] = version
                self._fingerprints[key] = fingerprint
                if item.get("revoked"):
                    self._tombstones.setdefault(key, {
                        "version": version,
                        "reason": item.get("revoked_reason")
                        or "revoked"})
        for key in list(self._fingerprints):
            if key not in seen:
                # Item deleted locally: keep a tombstone so stale
                # copies arriving later are born revoked/disabled.
                self._lamport += 1
                version = (self._lamport, self.node_id)
                self._tombstones[key] = {"version": version,
                                         "reason": "deleted"}
                self._versions[key] = version
                del self._fingerprints[key]

    # -- export / import ----------------------------------------------------

    def export_envelope(self, key=None):
        """Signed envelope of the full identity state + tombstones."""
        signing_key = _key_bytes(key) if key is not None else self._key
        if signing_key is None:
            _key_bytes(None)  # raises with the documented code
        with self.store._lock:
            self._observe()
            items = {}
            for kind, (_, id_field) in _KINDS.items():
                entries = []
                for item_id, item in sorted(
                        self._items(kind).items(), key=lambda kv: str(kv[0])):
                    version = self._versions[(kind, str(item_id))]
                    entries.append({"data": dict(item),
                                    "version": list(version)})
                items[kind] = entries
            tombstones = [
                {"kind": kind, "id": item_id,
                 "version": list(t["version"]), "reason": t["reason"]}
                for (kind, item_id), t in sorted(self._tombstones.items())]
            envelope = {
                "format": FORMAT,
                "node_id": self.node_id,
                "lamport": self._lamport,
                "exported_at": time.time(),
                "items": items,
                "tombstones": tombstones,
            }
        return sign_envelope(envelope, signing_key)

    def import_envelope(self, envelope, key=None):
        """Verify and merge a signed envelope. Forged/unsigned/
        wrong-key envelopes raise and apply nothing.

        Returns {applied, updated, unchanged, tombstones, lamport}.
        Importing the same envelope twice is a no-op the second time.
        """
        verify_key = _key_bytes(key) if key is not None else self._key
        if verify_key is None:
            _key_bytes(None)
        if not isinstance(envelope, dict) \
                or envelope.get("format") != FORMAT:
            raise IdentityError(
                "identity_sync_invalid",
                f"not a {FORMAT} envelope")
        if not verify_envelope(envelope, verify_key):
            raise IdentityError(
                "identity_sync_forged",
                "identity envelope signature missing or invalid "
                "(forged, unsigned, or wrong key); nothing applied")
        report = {"applied": 0, "updated": 0, "unchanged": 0,
                  "tombstones": 0}
        with self.store._lock:
            self._observe()
            self._lamport = max(self._lamport,
                                int(envelope.get("lamport") or 0))
            for tomb in envelope.get("tombstones") or ():
                kind, item_id = tomb.get("kind"), str(tomb.get("id"))
                if kind not in _KINDS:
                    continue
                version = tuple(tomb.get("version") or (0, ""))
                self._lamport = max(self._lamport, version[0])
                key2 = (kind, item_id)
                existing = self._tombstones.get(key2)
                if existing is None or version > existing["version"]:
                    self._tombstones[key2] = {
                        "version": version,
                        "reason": tomb.get("reason") or "revoked"}
                    report["tombstones"] += 1
                if key2 not in self._versions \
                        or version > self._versions[key2]:
                    self._versions[key2] = version
            for kind, (_, id_field) in _KINDS.items():
                store_items = self._items(kind)
                for entry in envelope.get("items", {}).get(kind, ()):
                    data = dict(entry.get("data") or {})
                    item_id = str(data.get(id_field))
                    if data.get(id_field) is None:
                        continue
                    version = tuple(entry.get("version") or (0, ""))
                    self._lamport = max(self._lamport, version[0])
                    key2 = (kind, item_id)
                    local = store_items.get(data[id_field]) \
                        or store_items.get(item_id)
                    if local is None:
                        merged, merged_version = data, version
                        store_items[data[id_field]] = merged
                        report["applied"] += 1
                    else:
                        merged, merged_version = _merge_item(
                            kind, local, data,
                            self._versions.get(key2, (0, self.node_id)),
                            version)
                        if _canonical(merged) == _canonical(local):
                            report["unchanged"] += 1
                        else:
                            report["updated"] += 1
                        store_items[data[id_field]] = merged
                    if key2 not in self._versions \
                            or merged_version > self._versions[key2]:
                        self._versions[key2] = merged_version
                    self._fingerprints[key2] = _fingerprint(
                        store_items[data[id_field]])
            self._apply_tombstones_and_cascade()
            # Refresh fingerprints after tombstone/cascade edits so
            # they are not mistaken for fresh local changes.
            for kind in _KINDS:
                for item_id, item in self._items(kind).items():
                    self._fingerprints[(kind, str(item_id))] = \
                        _fingerprint(item)
            report["lamport"] = self._lamport
        self._persist_store()
        return report

    def _apply_tombstones_and_cascade(self):
        """Tombstoned items are revoked/disabled; grant revocation
        cascades to descendant delegations. Lock held by caller."""
        for (kind, item_id), tomb in self._tombstones.items():
            item = self._items(kind).get(item_id)
            if item is None:
                # ids may be stored under their original type
                for stored_id, candidate in self._items(kind).items():
                    if str(stored_id) == item_id:
                        item = candidate
                        break
            if item is None:
                continue
            if kind == "persons":
                if item.get("status") != "disabled":
                    item["status"] = "disabled"
            elif not item.get("revoked"):
                item["revoked"] = True
                item.setdefault("revoked_reason", tomb["reason"])
        # Cascade: descendants of a revoked grant are revoked too,
        # even if this node created them after the parent was
        # revoked elsewhere. Iterate to a fixed point (deep chains).
        grants = self._items("grants")
        changed = True
        while changed:
            changed = False
            for grant in grants.values():
                parent_id = grant.get("parent_grant_id")
                if parent_id and not grant.get("revoked"):
                    parent = grants.get(parent_id)
                    if parent is not None and parent.get("revoked"):
                        grant["revoked"] = True
                        grant["revoked_reason"] = f"cascade:{parent_id}"
                        self._tombstones.setdefault(
                            ("grants", str(grant["id"])),
                            {"version": self._versions.get(
                                ("grants", str(grant["id"])),
                                (self._lamport, self.node_id)),
                             "reason": grant["revoked_reason"]})
                        changed = True

    def _persist_store(self):
        persist = getattr(self.store, "_persist", None)
        if callable(persist):
            external = getattr(self.store, "_external_lock", None)
            if external is not None:
                with external:
                    persist()
            else:
                persist()

    # -- convergence / persistence of sync metadata -------------------------

    def canonical_state(self):
        """Replicated state for comparison: items + versions +
        tombstones, sorted. Node id / export time excluded."""
        with self.store._lock:
            self._observe()
            state = {"items": {}, "tombstones": []}
            for kind in _KINDS:
                entries = []
                for item_id, item in sorted(
                        self._items(kind).items(), key=lambda kv: str(kv[0])):
                    entries.append({
                        "data": dict(item),
                        "version": list(self._versions[
                            (kind, str(item_id))])})
                state["items"][kind] = entries
            state["tombstones"] = [
                {"kind": kind, "id": item_id,
                 "version": list(t["version"]), "reason": t["reason"]}
                for (kind, item_id), t in sorted(self._tombstones.items())]
            return state

    def state_hash(self):
        return hashlib.sha256(
            _canonical(self.canonical_state()).encode("utf-8")).hexdigest()

    def state_dict(self):
        """JSON-serialisable sync metadata (never contains the key).
        Persist alongside the database; ``restore`` on restart."""
        with self.store._lock:
            self._observe()
            return {
                "format": FORMAT + "/state",
                "node_id": self.node_id,
                "lamport": self._lamport,
                "versions": [[kind, item_id, list(version)]
                             for (kind, item_id), version
                             in sorted(self._versions.items())],
                "tombstones": [
                    {"kind": kind, "id": item_id,
                     "version": list(t["version"]), "reason": t["reason"]}
                    for (kind, item_id), t
                    in sorted(self._tombstones.items())],
            }

    @classmethod
    def restore(cls, store, state, key=None):
        node = cls.__new__(cls)
        node.store = store
        node.node_id = state["node_id"]
        node._key = _key_bytes(key) if key is not None else None
        node._lamport = int(state.get("lamport") or 0)
        node._versions = {(kind, str(item_id)): tuple(version)
                          for kind, item_id, version
                          in state.get("versions", [])}
        node._tombstones = {
            (t["kind"], str(t["id"])): {"version": tuple(t["version"]),
                                         "reason": t["reason"]}
            for t in state.get("tombstones", [])}
        node._fingerprints = {}
        # Fingerprint current store contents against restored
        # versions without bumping: unchanged items keep stamps.
        for kind in _KINDS:
            for item_id, item in node._items(kind).items():
                key2 = (kind, str(item_id))
                if key2 in node._versions:
                    node._fingerprints[key2] = _fingerprint(item)
        node._observe()
        return node


def sync_identity_nodes(a, b, key=None):
    """Exchange envelopes both ways until state hashes converge.

    Both exports are taken before either import (simultaneous
    exchange after a partition), then repeated if cascade/tombstone
    application produced new state, at most 3 rounds. Returns
    {a_to_b, b_to_a, converged, rounds, state_hash_a, state_hash_b}.
    """
    if a.node_id == b.node_id:
        raise IdentityError(
            "identity_sync_invalid",
            f"both nodes claim id {a.node_id!r}; identity sync needs "
            "two distinct node identities")
    report_ab = report_ba = None
    rounds = 0
    for rounds in range(1, 4):
        envelope_a = a.export_envelope(key=key)
        envelope_b = b.export_envelope(key=key)
        report_ab = b.import_envelope(envelope_a, key=key)
        report_ba = a.import_envelope(envelope_b, key=key)
        if a.state_hash() == b.state_hash():
            break
    hash_a, hash_b = a.state_hash(), b.state_hash()
    return {"a_to_b": report_ab, "b_to_a": report_ba,
            "converged": hash_a == hash_b, "rounds": rounds,
            "state_hash_a": hash_a, "state_hash_b": hash_b}


def export_identity(store, node_id, key):
    """One-shot signed export without keeping a node (see module
    docstring: prefer a long-lived ``IdentitySyncNode`` so version
    history and tombstones survive)."""
    return IdentitySyncNode(store, node_id, key=key).export_envelope()


def import_identity(store, envelope, key, node_id="importer"):
    """One-shot verified import. Monotonic rules (revocation,
    narrowing, tombstones in the envelope) still protect the store,
    but local LWW history starts fresh -- prefer a node."""
    return IdentitySyncNode(store, node_id, key=key) \
        .import_envelope(envelope)
