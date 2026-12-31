"""Lane 2 (v0.7): identity sync, generated-UI identity wiring,
field-level privacy.

Attack/edge cases are first-class: forged and unsigned envelopes,
revocation racing a stale grant and a fresh delegation, expired
grants that must not resurrect, XSS payloads in every interpolated
UI value, and search used as an oracle for private field values.
"""
import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from whole.identity import (IdentityError, IdentityStore,
                            PersistentIdentityStore, field_privacy,
                            filter_record_fields, search_visible_records)
from whole.identity_sync import (FORMAT, IdentitySyncNode,
                                 export_identity, import_identity,
                                 sign_envelope, sync_identity_nodes,
                                 verify_envelope)
from whole.identity_ui import (DEMO_NOTICE, capability_matrix,
                               identity_fragment,
                               render_identity_fragment)

KEY = b"v07-test-sync-key-not-a-real-secret"
WRONG_KEY = b"v07-wrong-key"


def make_store(clock=None):
    clock = clock if clock is not None else [1000.0]
    store = IdentityStore(clock=lambda: clock[0])
    return store, clock


def code_of(fn):
    try:
        fn()
    except IdentityError as exc:
        return exc.code
    raise AssertionError("expected IdentityError")


def seeded_pair():
    """Two nodes sharing a base identity state, then partitioned."""
    a_store, clock = make_store()
    a_store.create_person("Ada Owner", person_id="ada")
    a_store.create_person("Bola Barber", person_id="bola")
    a_store.assign_role("bola", "barbershop", "Barber")
    grant = a_store.grant_capability(
        person_id="bola", operation="BookHaircut", entity="Booking",
        product="barbershop", delegable=True)
    a = IdentitySyncNode(a_store, "node-a", key=KEY)
    b_store, _ = make_store(clock)
    b = IdentitySyncNode(b_store, "node-b", key=KEY)
    report = sync_identity_nodes(a, b)
    assert report["converged"], report
    return a, b, grant, clock


class IdentitySyncTest(unittest.TestCase):
    def test_convergence_both_directions_from_divergent_state(self):
        a, b, grant, _ = seeded_pair()
        # Partitioned edits on both sides.
        a.store.create_person("Chidi Customer", person_id="chidi")
        a.store.assign_role("chidi", "barbershop", "Customer")
        b.store.create_person("Dara Reception", person_id="dara")
        b.store.grant_capability(person_id="dara",
                                 operation="CancelBooking",
                                 product="barbershop")
        b.store.share_record(
            {"id": 7, "owner_id": "bola", "note": "vip"},
            entity="Booking", owner_id="bola", grantee_id="ada")
        envelope_a = a.export_envelope()
        envelope_b = b.export_envelope()

        # Direction 1: A->B then B->A. Direction 2 (fresh copies of
        # the same divergent envelopes): B->A then A->B, via two
        # fresh nodes importing in opposite orders.
        b.import_envelope(copy.deepcopy(envelope_a))
        a.import_envelope(b.export_envelope())
        b.import_envelope(a.export_envelope())
        self.assertEqual(a.state_hash(), b.state_hash())

        def normalised(store):
            state = store.export_state()
            for items in state.values():
                items.sort(key=lambda d: json.dumps(d, sort_keys=True))
            return json.dumps(state, sort_keys=True)
        self.assertEqual(normalised(a.store), normalised(b.store))

        fresh = []
        for order in ((envelope_a, envelope_b),
                      (envelope_b, envelope_a)):
            store, _ = make_store()
            node = IdentitySyncNode(store, "node-fresh", key=KEY)
            for envelope in order:
                node.import_envelope(copy.deepcopy(envelope))
            fresh.append(node)
        # Order-independent: same envelopes, opposite import order,
        # identical state hash -- and identical to the synced pair.
        self.assertEqual(fresh[0].state_hash(), fresh[1].state_hash())
        self.assertEqual(fresh[0].state_hash(), a.state_hash())

    def test_sync_is_idempotent(self):
        a, b, grant, _ = seeded_pair()
        envelope = a.export_envelope()
        first = b.import_envelope(envelope)
        hash_after_first = b.state_hash()
        second = b.import_envelope(copy.deepcopy(envelope))
        self.assertEqual(second["applied"], 0)
        self.assertEqual(second["updated"], 0)
        self.assertEqual(b.state_hash(), hash_after_first)
        report = sync_identity_nodes(a, b)
        self.assertTrue(report["converged"])
        self.assertEqual(report["rounds"], 1)

    def test_revocation_wins_over_stale_grant(self):
        a, b, grant, _ = seeded_pair()
        stale = b.export_envelope()          # grant still live here
        a.store.revoke_grant(grant["id"], reason="left the shop")
        # Stale envelope into the revoking node: no resurrection.
        a.import_envelope(stale)
        self.assertFalse(a.store.can("bola", "BookHaircut",
                                     entity="Booking",
                                     product="barbershop"))
        # Revocation propagates to the stale node.
        b.import_envelope(a.export_envelope())
        self.assertFalse(b.store.can("bola", "BookHaircut",
                                     entity="Booking",
                                     product="barbershop"))
        self.assertEqual(
            code_of(lambda: b.store.check_capability(
                "bola", "BookHaircut", entity="Booking",
                product="barbershop")),
            "grant_revoked")
        self.assertEqual(a.state_hash(), b.state_hash())

    def test_revocation_cascades_to_delegation_made_on_stale_node(self):
        a, b, grant, _ = seeded_pair()
        # B, partitioned and unaware, delegates to a new person.
        b.store.create_person("Efe Assistant", person_id="efe")
        child = b.store.delegate(grantor_id="bola", grantee_id="efe",
                                 operation="BookHaircut",
                                 entity="Booking",
                                 product="barbershop")
        # A revokes the parent meanwhile.
        a.store.revoke_grant(grant["id"])
        report = sync_identity_nodes(a, b)
        self.assertTrue(report["converged"], report)
        for node in (a, b):
            self.assertTrue(node.store.get_grant(child["id"])["revoked"])
            self.assertFalse(node.store.can("efe", "BookHaircut",
                                            entity="Booking",
                                            product="barbershop"))

    def test_tombstone_born_revoked_and_role_share_revocation(self):
        a, b, grant, _ = seeded_pair()
        role = b.store.export_state()["role_assignments"][0]
        share = a.store.share_record(
            {"id": 3, "owner_id": "ada"}, entity="Booking",
            owner_id="ada", grantee_id="bola")
        sync_identity_nodes(a, b)
        a.store.revoke_role(role["id"])
        a.store.revoke_share(share["id"])
        # Fresh node C first receives the *revoking* state, then a
        # stale envelope where role/share are still live.
        stale = b.export_envelope()
        c_store, _ = make_store()
        c = IdentitySyncNode(c_store, "node-c", key=KEY)
        c.import_envelope(a.export_envelope())
        c.import_envelope(stale)
        self.assertEqual(c.store.roles_for("bola", "barbershop"), [])
        self.assertTrue(c.store.get_share(share["id"])["revoked"])
        # Deleted-item tombstone: remove a person dict directly
        # (simulating an admin purge) and sync; peer disables them.
        del a.store._persons["bola"]
        sync_identity_nodes(a, b)
        self.assertEqual(b.store.get_person("bola")["status"],
                         "disabled")

    def test_forged_unsigned_and_wrong_key_rejected(self):
        a, b, grant, _ = seeded_pair()
        envelope = a.export_envelope()
        self.assertTrue(verify_envelope(envelope, KEY))
        # Tampered payload, original signature.
        forged = copy.deepcopy(envelope)
        forged["items"]["grants"][0]["data"]["max_amount_minor"] = None
        forged["items"]["grants"][0]["data"]["operation"] = "*"
        self.assertFalse(verify_envelope(forged, KEY))
        before = b.state_hash()
        self.assertEqual(code_of(lambda: b.import_envelope(forged)),
                         "identity_sync_forged")
        self.assertEqual(b.state_hash(), before)  # nothing applied
        # Unsigned.
        unsigned = copy.deepcopy(envelope)
        del unsigned["signature"]
        self.assertEqual(code_of(lambda: b.import_envelope(unsigned)),
                         "identity_sync_forged")
        # Wrong key, and no key at all.
        self.assertEqual(
            code_of(lambda: b.import_envelope(envelope, key=WRONG_KEY)),
            "identity_sync_forged")
        keyless = IdentitySyncNode(IdentityStore(), "node-x")
        self.assertEqual(code_of(lambda: keyless.export_envelope()),
                         "identity_sync_key_required")
        self.assertEqual(
            code_of(lambda: keyless.import_envelope(envelope)),
            "identity_sync_key_required")
        # Key never appears in the envelope or persisted sync state.
        blob = json.dumps(envelope) + json.dumps(a.state_dict())
        self.assertNotIn(KEY.decode(), blob)

    def test_expired_grant_does_not_resurrect_or_widen(self):
        a_store, clock = make_store()
        a_store.create_person("Ada", person_id="ada")
        grant = a_store.grant_capability(
            person_id="ada", operation="Pay", max_amount_minor=500,
            expires_at=1500.0)
        a = IdentitySyncNode(a_store, "node-a", key=KEY)
        envelope = a.export_envelope()
        clock[0] = 2000.0  # grant now expired everywhere
        b_store, _ = make_store(clock)
        b = IdentitySyncNode(b_store, "node-b", key=KEY)
        b.import_envelope(envelope)
        self.assertEqual(
            code_of(lambda: b.store.check_capability(
                "ada", "Pay", amount_minor=100)),
            "grant_expired")
        # Even a (key-holding) envelope claiming a later expiry and
        # a bigger cap for the same grant id only narrows on merge.
        widened = copy.deepcopy(envelope)
        entry = widened["items"]["grants"][0]
        entry["data"]["expires_at"] = 99999.0
        entry["data"]["max_amount_minor"] = 999999
        entry["version"] = [999, "node-a"]
        widened["lamport"] = 999
        b.import_envelope(sign_envelope(widened, KEY))
        merged = b.store.get_grant(grant["id"])
        self.assertEqual(merged["expires_at"], 1500.0)
        self.assertEqual(merged["max_amount_minor"], 500)
        self.assertFalse(b.store.can("ada", "Pay", amount_minor=100))

    def test_person_disable_and_reenable_propagate_by_version(self):
        a, b, grant, _ = seeded_pair()
        a.store.disable_person("bola")
        sync_identity_nodes(a, b)
        self.assertEqual(b.store.get_person("bola")["status"],
                         "disabled")
        self.assertFalse(b.store.can("bola", "BookHaircut"))
        b.store.enable_person("bola")
        report = sync_identity_nodes(a, b)
        self.assertTrue(report["converged"])
        self.assertEqual(a.store.get_person("bola")["status"], "active")

    def test_state_dict_restore_and_persistent_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "identity.db")
            store = PersistentIdentityStore(db)
            store.create_person("Ada", person_id="ada")
            store.grant_capability(person_id="ada", operation="Pay")
            node = IdentitySyncNode(store, "node-a", key=KEY)
            envelope = node.export_envelope()
            state = node.state_dict()
            store.close()
            # Restart: restored node keeps stamps/tombstones.
            store2 = PersistentIdentityStore(db)
            restored = IdentitySyncNode.restore(store2, state, key=KEY)
            self.assertEqual(restored.state_hash(), node.state_hash())
            # Import into a persistent store survives its restart.
            db2 = str(Path(tmp) / "identity2.db")
            store3 = PersistentIdentityStore(db2)
            node3 = IdentitySyncNode(store3, "node-b", key=KEY)
            node3.import_envelope(envelope)
            store3.close()
            reopened = PersistentIdentityStore(db2)
            self.assertIsNotNone(reopened.get_person("ada"))
            self.assertTrue(reopened.can("ada", "Pay"))
            reopened.close()
            store2.close()

    def test_sessions_and_credentials_never_sync(self):
        a, b, grant, _ = seeded_pair()
        envelope = a.export_envelope()
        self.assertEqual(set(envelope["items"]),
                         {"persons", "role_assignments", "grants",
                          "shares"})
        blob = json.dumps(envelope)
        self.assertNotIn("whole_person_", blob)
        self.assertNotIn("public_key", blob)
        self.assertEqual(envelope["format"], FORMAT)

    def test_one_shot_helpers(self):
        a, b, grant, _ = seeded_pair()
        envelope = export_identity(a.store, "node-a", KEY)
        fresh, _ = make_store()
        report = import_identity(fresh, envelope, KEY)
        self.assertGreater(report["applied"], 0)
        self.assertTrue(fresh.can("bola", "BookHaircut"))


OPS = [
    {"name": "BookHaircut", "actor": "Barber", "entity": "Booking"},
    {"name": "CancelBooking", "actor": "Barber", "entity": "Booking"},
    {"name": "PayOut", "actor": "Owner", "entity": "Payout"},
]


class IdentityUiTest(unittest.TestCase):
    def fragment(self, **overrides):
        kwargs = dict(
            product="barbershop", operations=OPS,
            person={"person_id": "bola", "display_name": "Bola Barber",
                    "status": "active"},
            roles=["Barber"],
            grants=[{"id": "grant-1", "operation": "BookHaircut",
                     "entity": "Booking", "product": "barbershop",
                     "revoked": False, "expires_at": None},
                    {"id": "grant-2", "operation": "CancelBooking",
                     "entity": "Booking", "product": "barbershop",
                     "revoked": True, "expires_at": None}],
            session={"session_id": "session-1",
                     "auth_method": "passkey-test-hmac"},
            audit_identity={"person_id": "bola", "actor_role": "Barber",
                            "grant_id": "grant-1",
                            "product": "barbershop"},
            skin="editorial", now=1000.0)
        kwargs.update(overrides)
        return identity_fragment(**kwargs)

    def test_capability_matrix_reasons(self):
        matrix = {m["name"]: m for m in self.fragment()["matrix"]}
        self.assertTrue(matrix["BookHaircut"]["allowed"])
        self.assertFalse(matrix["CancelBooking"]["allowed"])
        self.assertIn("revoked", matrix["CancelBooking"]["reason"])
        self.assertFalse(matrix["PayOut"]["allowed"])
        self.assertIn("Owner", matrix["PayOut"]["reason"])
        signed_out = capability_matrix(None, OPS, now=1000.0)
        self.assertTrue(all(not m["allowed"] and "Sign in" in m["reason"]
                            for m in signed_out))
        expired = capability_matrix(
            {"person_id": "bola", "status": "active"}, OPS,
            grants=[{"operation": "BookHaircut", "revoked": False,
                     "expires_at": 500.0}], now=1000.0)
        self.assertIn("expired", expired[0]["reason"])

    def test_fragment_states_demo_label_and_skin_tokens(self):
        frag = self.fragment()
        html = frag["html"]
        self.assertIn(DEMO_NOTICE, html)
        self.assertIn("NOT production WebAuthn", html)
        self.assertIn("Bola Barber", html)
        self.assertIn("Sign out", html)
        self.assertIn("Audit identity: person bola", html)
        self.assertIn('data-skin="editorial"', html)
        # Allowed op enabled; denied ops disabled with visible reason.
        self.assertIn('data-wi-operation="BookHaircut" '
                      'aria-disabled="false">', html)
        self.assertIn('data-wi-operation="PayOut" '
                      'aria-disabled="true" disabled>', html)
        self.assertIn("revoked", html)
        # Skin-token aware CSS, generator variables with fallbacks.
        for token in ("var(--bg", "var(--ink", "var(--accent",
                      "var(--on-accent", "var(--w-radius"):
            self.assertIn(token, frag["css"])
        # JS carries the capability logic + endpoints, textContent only.
        for needle in ("function evaluate", "applyCapabilities",
                       "signOut", "/challenge", "/person-sessions",
                       "textContent"):
            self.assertIn(needle, frag["js"])
        self.assertNotIn("innerHTML", frag["js"])
        combined = render_identity_fragment(
            product="barbershop", operations=OPS, now=1000.0)
        self.assertIn("<style>", combined)
        self.assertIn("<script>", combined)
        self.assertIn("Sign in (demo/test authenticator)", combined)

    def test_hide_mode_and_signed_out(self):
        frag = self.fragment(denied_mode="hide")
        self.assertIn('data-wi-operation="PayOut" '
                      'aria-disabled="true" disabled hidden>',
                      frag["html"])
        out = self.fragment(person=None, roles=[], grants=[],
                            session=None, audit_identity=None)
        self.assertIn("data-wi-signed-out>", out["html"])
        self.assertIn("Sign in to use this operation.", out["html"])

    def test_escaping_xss_payloads_everywhere(self):
        payload = '<script>alert("x")</script>'
        frag = self.fragment(
            product=f"shop{payload}",
            person={"person_id": f'bola"><img src=x onerror=alert(1)>',
                    "display_name": payload, "status": "active"},
            roles=[payload],
            operations=[{"name": "BookHaircut", "label": payload,
                         "actor": payload}],
            audit_identity={"person_id": payload,
                            "actor_role": payload,
                            "grant_id": payload, "product": payload})
        self.assertNotIn(payload, frag["html"])
        self.assertNotIn("<img src=x", frag["html"])
        self.assertIn("&lt;script&gt;", frag["html"])
        # Config JSON inside JS cannot break out of the script tag.
        self.assertNotIn("</script>", frag["js"])
        self.assertNotIn("<script>alert", frag["js"])
        self.assertIn("\\u003cscript>", frag["js"])

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_js_syntax_and_evaluate_in_node(self):
        frag = self.fragment()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "identity.js"
            path.write_text(frag["js"], encoding="utf-8")
            check = subprocess.run(["node", "--check", str(path)],
                                   capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)
            runner = (
                "const wi = require(process.argv[1]);"
                "const verdicts = wi.evaluate(wi.config, 1000);"
                "console.log(JSON.stringify(verdicts));")
            run = subprocess.run(["node", "-e", runner, str(path)],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            verdicts = {v["name"]: v for v in json.loads(run.stdout)}
            self.assertTrue(verdicts["BookHaircut"]["allowed"])
            self.assertFalse(verdicts["CancelBooking"]["allowed"])
            self.assertIn("revoked", verdicts["CancelBooking"]["reason"])
            self.assertFalse(verdicts["PayOut"]["allowed"])


PRIVACY = {"email": "private", "phone": "owner_only", "note": "shared"}
RECORD = {"id": 7, "owner_id": "ada", "name": "Ada",
          "email": "ada@secret.example", "phone": "+234-secret",
          "note": "shared-note"}


def share(grantee="bola", access="read", revoked=False,
          expires_at=None):
    return {"id": "share-1", "entity": "Profile", "record_id": 7,
            "owner_id": "ada", "grantee_id": grantee, "access": access,
            "revoked": revoked, "expires_at": expires_at}


class FieldPrivacyTest(unittest.TestCase):
    def test_syntax_parsing_entity_specs_and_dict(self):
        from whole.parser import parse
        graph = parse(
            'product Shop {\n  outcome: "x"\n  targets: [web]\n}\n'
            "actor Customer\n"
            "entity Profile {\n"
            "  fields: [name: Text, email: Email private, "
            "phone: Phone owner_only, note: Text shared]\n"
            "  lifecycle: [active]\n"
            '  invariant: "x"\n  privacy: "y"\n}\n')
        entity = next(n for n in graph["nodes"]
                      if n["kind"] == "entity")
        self.assertEqual(field_privacy(entity), PRIVACY)
        self.assertEqual(
            field_privacy(["email: Email private",
                           "phone: Phone owner_only",
                           "note: Text shared", "name: Text"]),
            PRIVACY)
        # Stacked modifiers: most restrictive wins; typo fails loud.
        self.assertEqual(field_privacy(["email: Email shared private"]),
                         {"email": "private"})
        self.assertEqual(
            code_of(lambda: field_privacy({"email": "secret"})),
            "invalid_privacy")

    def test_read_matrix(self):
        def visible(viewer, **kw):
            return set(filter_record_fields(viewer, RECORD, PRIVACY,
                                            entity="Profile",
                                            now=1000.0, **kw))
        public = {"id", "owner_id", "name"}
        self.assertEqual(visible(None), public)                 # anon
        self.assertEqual(visible("chidi"), public)              # other
        self.assertEqual(visible("bola", shares=[share()]),
                         public | {"note"})                     # share
        self.assertEqual(
            visible("bola", shares=[share(revoked=True)]), public)
        self.assertEqual(
            visible("bola", shares=[share(expires_at=500.0)]), public)
        self.assertEqual(                                       # role
            visible("bola", roles=["Owner"],
                    override_roles=["Owner"]),
            public | {"note", "email"})  # private yes, owner_only no
        self.assertEqual(visible("ada"), set(RECORD))           # owner

    def test_write_protection_private_fields(self):
        store, _ = make_store()
        store.create_person("Ada", person_id="ada")
        store.create_person("Bola", person_id="bola")
        store.assign_role("bola", "shop", "Owner")
        store.share_record(RECORD, entity="Profile", owner_id="ada",
                           grantee_id="bola", access="write")
        # Write-share + admin role still cannot write private fields.
        for field in ("email", "phone"):
            self.assertEqual(
                code_of(lambda f=field: store.assert_can_write_fields(
                    "bola", RECORD, {f: "tampered"}, PRIVACY,
                    entity="Profile", product="shop",
                    write_override_roles=["Owner"])),
                "field_write_denied")
        # Shared/public fields follow record write access.
        store.assert_can_write_fields(
            "bola", RECORD, {"note": "ok", "name": "ok"}, PRIVACY,
            entity="Profile", product="shop")
        # Owner writes everything; denial never echoes values.
        store.assert_can_write_fields(
            "ada", RECORD, {"email": "new@x.example"}, PRIVACY,
            entity="Profile")
        try:
            store.assert_can_write_fields(
                "bola", RECORD, {"email": "leak-me-not"}, PRIVACY,
                entity="Profile", product="shop")
            self.fail("expected denial")
        except IdentityError as exc:
            self.assertNotIn("leak-me-not", str(exc))
            self.assertEqual(exc.details["fields"], ["email"])
            self.assertEqual(exc.details["reasons"]["email"],
                             "private_field")

    def test_list_and_search_do_not_leak(self):
        records = [RECORD,
                   {"id": 8, "owner_id": "bola", "name": "Bola",
                    "email": "bola@secret.example",
                    "phone": "+234-bola", "note": "bola-note"}]
        store, _ = make_store()
        store.create_person("Ada", person_id="ada")
        store.create_person("Chidi", person_id="chidi")
        listed = [store.filter_fields_for("chidi", r, PRIVACY,
                                          entity="Profile")
                  for r in records]
        blob = json.dumps(listed)
        self.assertNotIn("secret.example", blob)
        self.assertNotIn("+234", blob)
        self.assertNotIn("shared-note", blob)
        # Search oracle: exact private value matches nothing for a
        # non-owner; public value matches, returned filtered.
        self.assertEqual(
            store.search_visible("chidi", records,
                                 "ada@secret.example", PRIVACY,
                                 entity="Profile"), [])
        self.assertEqual(
            search_visible_records(None, records, "+234-secret",
                                   PRIVACY, entity="Profile"), [])
        hits = store.search_visible("chidi", records, "Ada", PRIVACY,
                                    entity="Profile")
        self.assertEqual(len(hits), 1)
        self.assertNotIn("email", hits[0])
        # Owner search still finds their own private value.
        own = store.search_visible("ada", records,
                                   "ada@secret.example", PRIVACY,
                                   entity="Profile")
        self.assertEqual(len(own), 1)
        self.assertEqual(own[0]["email"], "ada@secret.example")

    def test_runtime_shape_and_original_untouched(self):
        record = {"id": 7, "entity": "Profile",
                  "data": dict(RECORD)}
        filtered = filter_record_fields("chidi", record, PRIVACY,
                                        entity="Profile")
        self.assertEqual(filtered["entity"], "Profile")
        self.assertNotIn("email", filtered["data"])
        self.assertIn("email", record["data"])  # original untouched
        self.assertEqual(RECORD["email"], "ada@secret.example")


if __name__ == "__main__":
    unittest.main()
