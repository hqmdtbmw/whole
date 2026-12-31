"""Lane 1 (v0.5): per-person identity, delegation, passkey-shaped
challenges, per-record privacy. Attack cases are first-class here:
privilege escalation via delegation, revoked/expired grant use,
cross-person record access, challenge replay."""
import json
import unittest

from whole.identity import (TEST_ALGORITHM, IdentityError, IdentityStore,
                            TestAuthenticator, can_read_record,
                            can_write_record, check_event_identity,
                            explain_record_access, record_owner,
                            stamp_identity)


def make_store():
    clock = [1000.0]
    store = IdentityStore(clock=lambda: clock[0])
    store.create_person("Ada Owner", person_id="ada")
    store.create_person("Bola Barber", person_id="bola")
    store.create_person("Chidi Customer", person_id="chidi")
    return store, clock


def code_of(fn):
    try:
        fn()
    except IdentityError as exc:
        return exc.code
    raise AssertionError("expected IdentityError")


class PersonAndRoleTest(unittest.TestCase):
    def test_person_lifecycle_and_duplicates(self):
        store, _ = make_store()
        self.assertEqual(store.get_person("ada")["display_name"],
                         "Ada Owner")
        self.assertEqual(
            code_of(lambda: store.create_person("Again", person_id="ada")),
            "person_exists")
        self.assertEqual(code_of(lambda: store.create_person("  ")),
                         "invalid_identity")
        self.assertIsNone(store.get_person("ghost"))
        store.disable_person("bola")
        self.assertEqual(
            code_of(lambda: store.assign_role("bola", "shop", "Barber")),
            "person_disabled")
        store.enable_person("bola")
        store.assign_role("bola", "shop", "Barber")
        self.assertTrue(store.has_role("bola", "shop", "Barber"))

    def test_roles_are_per_product_and_revocable(self):
        store, clock = make_store()
        store.assign_role("bola", "barbershop", "Barber")
        store.assign_role("bola", "clinic", "Receptionist")
        self.assertEqual(store.roles_for("bola", "barbershop"), ["Barber"])
        self.assertFalse(store.has_role("bola", "barbershop",
                                        "Receptionist"))
        self.assertEqual(store.persons_with_role("barbershop", "Barber"),
                         ["bola"])
        # Idempotent re-assign returns the same assignment.
        again = store.assign_role("bola", "barbershop", "Barber")
        self.assertEqual(
            store.revoke_role(person_id="bola", product="barbershop",
                              actor_role="Barber"), 1)
        self.assertEqual(store.roles_for("bola", "barbershop"), [])
        self.assertEqual(store.revoke_role(again["id"]), 0)

    def test_role_expiry(self):
        store, clock = make_store()
        store.assign_role("chidi", "shop", "Customer", ttl_seconds=60)
        self.assertTrue(store.has_role("chidi", "shop", "Customer"))
        clock[0] += 61
        self.assertFalse(store.has_role("chidi", "shop", "Customer"))


class CapabilityGrantTest(unittest.TestCase):
    def test_scoped_grant_operation_entity_amount_expiry(self):
        store, clock = make_store()
        grant = store.grant_capability(
            person_id="bola", operation="Refund", entity="Order",
            product="shop", max_amount_minor=500_00, currency="NGN",
            ttl_seconds=3600)
        ok = store.check_capability(
            "bola", "Refund", entity="Order", product="shop",
            amount_minor=500_00, currency="NGN")
        self.assertEqual(ok["id"], grant["id"])
        self.assertEqual(code_of(lambda: store.check_capability(
            "bola", "Refund", entity="Order", amount_minor=500_01)),
            "capability_amount_exceeded")
        self.assertEqual(code_of(lambda: store.check_capability(
            "bola", "Refund", entity="Invoice", amount_minor=1)),
            "capability_denied")
        self.assertEqual(code_of(lambda: store.check_capability(
            "bola", "Payout", entity="Order", amount_minor=1)),
            "capability_denied")
        self.assertFalse(store.can("chidi", "Refund", entity="Order"))
        clock[0] += 3601
        self.assertEqual(code_of(lambda: store.check_capability(
            "bola", "Refund", entity="Order", amount_minor=1)),
            "grant_expired")

    def test_revoked_grant_use_rejected(self):
        store, _ = make_store()
        grant = store.grant_capability(person_id="bola",
                                       operation="BookHaircut")
        self.assertTrue(store.can("bola", "BookHaircut"))
        self.assertEqual(store.revoke_grant(grant["id"]), [grant["id"]])
        self.assertEqual(code_of(lambda: store.check_capability(
            "bola", "BookHaircut")), "grant_revoked")
        self.assertEqual(code_of(lambda: store.revoke_grant("grant-nope")),
                         "grant_unknown")

    def test_invalid_amounts_rejected(self):
        store, _ = make_store()
        self.assertEqual(code_of(lambda: store.grant_capability(
            person_id="bola", operation="Pay", max_amount_minor=-1)),
            "invalid_amount")
        self.assertEqual(code_of(lambda: store.grant_capability(
            person_id="bola", operation="Pay", max_amount_minor=10.5)),
            "invalid_amount")
        store.grant_capability(person_id="bola", operation="Pay")
        self.assertEqual(code_of(lambda: store.check_capability(
            "bola", "Pay", amount_minor=True)), "invalid_amount")

    def test_disabled_person_loses_capability(self):
        store, _ = make_store()
        store.grant_capability(person_id="bola", operation="BookHaircut")
        store.disable_person("bola")
        self.assertEqual(code_of(lambda: store.check_capability(
            "bola", "BookHaircut")), "person_disabled")


class DelegationTest(unittest.TestCase):
    def setUp(self):
        self.store, self.clock = make_store()
        self.root = self.store.grant_capability(
            person_id="ada", operation="Refund", entity="Order",
            product="shop", max_amount_minor=1000_00, currency="NGN",
            ttl_seconds=7200, delegable=True)

    def test_delegate_subset_works_and_inherits_caps(self):
        child = self.store.delegate(
            grantor_id="ada", grantee_id="bola", operation="Refund",
            entity="Order", product="shop", max_amount_minor=200_00)
        self.assertEqual(child["parent_grant_id"], self.root["id"])
        # Unspecified currency/expiry inherit the parent's, never widen.
        self.assertEqual(child["currency"], "NGN")
        self.assertEqual(child["expires_at"], self.root["expires_at"])
        self.assertTrue(self.store.can(
            "bola", "Refund", entity="Order", amount_minor=200_00))
        self.assertFalse(self.store.can(
            "bola", "Refund", entity="Order", amount_minor=200_01))

    def test_privilege_escalation_via_delegation_rejected(self):
        s = self.store
        attacks = [
            # Bigger amount than the grantor holds.
            dict(operation="Refund", entity="Order",
                 max_amount_minor=1000_01),
            # Different operation entirely.
            dict(operation="Payout", entity="Order",
                 max_amount_minor=1),
            # Different entity.
            dict(operation="Refund", entity="Invoice",
                 max_amount_minor=1),
            # Wildcard operation from a narrow grant.
            dict(operation="*", max_amount_minor=1),
            # Longer expiry than the parent.
            dict(operation="Refund", entity="Order",
                 max_amount_minor=1, ttl_seconds=7201),
            # Different currency.
            dict(operation="Refund", entity="Order",
                 max_amount_minor=1, currency="USD"),
            # Different product.
            dict(operation="Refund", entity="Order", product="clinic",
                 max_amount_minor=1),
        ]
        for attack in attacks:
            self.assertEqual(
                code_of(lambda a=attack: s.delegate(
                    grantor_id="ada", grantee_id="bola", **a)),
                "delegation_exceeds_scope", attack)
        self.assertEqual(s.grants_for("bola"), [])

    def test_combining_grants_cannot_escalate(self):
        s = self.store
        s.grant_capability(person_id="ada", operation="Refund",
                           entity="Invoice", max_amount_minor=9000_00,
                           delegable=True)
        # Order cap is 1000_00, Invoice cap is 9000_00; no single
        # grant covers Refund/Order/5000_00.
        self.assertEqual(code_of(lambda: s.delegate(
            grantor_id="ada", grantee_id="bola", operation="Refund",
            entity="Order", max_amount_minor=5000_00)),
            "delegation_exceeds_scope")

    def test_non_delegable_and_self_and_unknown_rejected(self):
        s = self.store
        s.grant_capability(person_id="bola", operation="BookHaircut")
        self.assertEqual(code_of(lambda: s.delegate(
            grantor_id="bola", grantee_id="chidi",
            operation="BookHaircut")), "delegation_exceeds_scope")
        self.assertEqual(code_of(lambda: s.delegate(
            grantor_id="ada", grantee_id="ada", operation="Refund")),
            "delegation_self")
        self.assertEqual(code_of(lambda: s.delegate(
            grantor_id="ada", grantee_id="ghost", operation="Refund")),
            "person_unknown")

    def test_person_granted_by_is_subset_checked_not_root(self):
        # grant_capability with a person grantor cannot mint authority.
        self.assertEqual(code_of(lambda: self.store.grant_capability(
            person_id="bola", operation="Payout", granted_by="ada")),
            "delegation_exceeds_scope")
        child = self.store.grant_capability(
            person_id="bola", operation="Refund", entity="Order",
            max_amount_minor=100_00, granted_by="ada")
        self.assertEqual(child["parent_grant_id"], self.root["id"])

    def test_revoking_delegator_cascades_to_descendants(self):
        s = self.store
        child = s.delegate(grantor_id="ada", grantee_id="bola",
                           operation="Refund", entity="Order",
                           max_amount_minor=500_00, delegable=True)
        grandchild = s.delegate(grantor_id="bola", grantee_id="chidi",
                                operation="Refund", entity="Order",
                                max_amount_minor=100_00)
        self.assertTrue(s.can("chidi", "Refund", entity="Order",
                              amount_minor=100_00))
        revoked = s.revoke_grant(self.root["id"], revoked_by="ada")
        self.assertEqual(set(revoked),
                         {self.root["id"], child["id"], grandchild["id"]})
        for person in ("ada", "bola", "chidi"):
            self.assertEqual(code_of(lambda p=person: s.check_capability(
                p, "Refund", entity="Order", amount_minor=1)),
                "grant_revoked")
        # Cascade is recorded, not silent.
        self.assertTrue(s.get_grant(grandchild["id"])["revoked_reason"]
                        .startswith("cascade:"))

    def test_expired_parent_kills_child(self):
        s, clock = self.store, self.clock
        child = s.delegate(grantor_id="ada", grantee_id="bola",
                           operation="Refund", entity="Order",
                           max_amount_minor=10_00)
        clock[0] += 7201   # parent (and inherited child) expiry passes
        self.assertEqual(code_of(lambda: s.check_capability(
            "bola", "Refund", entity="Order", amount_minor=1)),
            "grant_expired")
        self.assertFalse(s.get_grant(child["id"])["revoked"])


class AuditIdentityTest(unittest.TestCase):
    def test_stamp_and_verify_round_trip(self):
        store, _ = make_store()
        store.assign_role("bola", "barbershop", "Barber")
        grant = store.grant_capability(person_id="bola",
                                       operation="BookHaircut")
        event = store.stamp_event(
            {"operation": "BookHaircut", "actor": "Barber"},
            person_id="bola", product="barbershop", actor_role="Barber",
            grant_id=grant["id"], auth_method="passkey-test-hmac")
        identity = store.verify_event_identity(
            event, expected_person_id="bola")
        self.assertEqual(identity["actor_role"], "Barber")
        self.assertEqual(code_of(lambda: store.verify_event_identity(
            event, expected_person_id="ada")),
            "audit_identity_mismatch")
        self.assertEqual(code_of(lambda: check_event_identity(
            {"operation": "BookHaircut"})), "audit_identity_missing")

    def test_stamp_refuses_role_or_grant_not_held(self):
        store, _ = make_store()
        self.assertEqual(code_of(lambda: store.stamp_event(
            {}, person_id="bola", product="barbershop",
            actor_role="Owner")), "audit_identity_mismatch")
        grant = store.grant_capability(person_id="ada",
                                       operation="Refund")
        self.assertEqual(code_of(lambda: store.stamp_event(
            {}, person_id="bola", grant_id=grant["id"])),
            "audit_identity_mismatch")

    def test_revoked_role_fails_verification(self):
        store, _ = make_store()
        store.assign_role("bola", "barbershop", "Barber")
        event = store.stamp_event({}, person_id="bola",
                                  product="barbershop",
                                  actor_role="Barber")
        store.revoke_role(person_id="bola", product="barbershop",
                          actor_role="Barber")
        self.assertEqual(code_of(lambda: store.verify_event_identity(event)),
                         "audit_identity_mismatch")

    def test_audit_key_detects_tampering(self):
        clock = [1000.0]
        store = IdentityStore(clock=lambda: clock[0],
                              audit_key=b"local-test-audit-key")
        store.create_person("Ada", person_id="ada")
        store.create_person("Bola", person_id="bola")
        event = store.stamp_event({"operation": "Refund"},
                                  person_id="ada")
        self.assertEqual(store.verify_event_identity(event)["person_id"],
                         "ada")
        forged = json.loads(json.dumps(event))
        forged["identity"]["person_id"] = "bola"   # blame someone else
        self.assertEqual(code_of(lambda: store.verify_event_identity(forged)),
                         "audit_identity_forged")
        stripped = dict(event)
        del stripped["identity_mac"]
        self.assertEqual(
            code_of(lambda: store.verify_event_identity(stripped)),
            "audit_identity_forged")

    def test_pure_stamp_helper(self):
        event = stamp_identity({"operation": "Pay"}, person_id="ada",
                               stamped_at=1.0)
        self.assertEqual(check_event_identity(event)["person_id"], "ada")
        self.assertNotIn("identity", {"operation": "Pay"})


class PasskeyShapedFlowTest(unittest.TestCase):
    def setUp(self):
        self.store, self.clock = make_store()
        self.auth = TestAuthenticator(secret=b"ada-device-secret")
        self.credential = self.auth.create_credential("ada")
        self.store.register_credential(self.credential)

    def test_happy_path_and_labelled_not_production(self):
        self.assertEqual(self.credential["algorithm"], TEST_ALGORITHM)
        self.assertIn("TEST-ONLY", TEST_ALGORITHM)
        challenge = self.store.issue_challenge(
            "ada", credential_id=self.credential["credential_id"])
        result = self.store.verify_assertion(self.auth.sign(challenge))
        self.assertTrue(result["ok"])
        self.assertEqual(result["person_id"], "ada")
        self.assertEqual(result["auth_method"], "passkey-test-hmac")

    def test_private_material_never_registered_or_stored(self):
        evil = dict(self.credential, credential_id="cred-evil",
                    private_key="deadbeef")
        self.assertEqual(code_of(lambda: self.store.register_credential(evil)),
                         "credential_private_material")
        state = json.dumps(self.store.export_state())
        self.assertNotIn("ada-device-secret", state)
        self.assertNotIn("private", state)

    def test_challenge_replay_rejected(self):
        challenge = self.store.issue_challenge("ada")
        assertion = self.auth.sign(challenge)
        self.assertTrue(self.store.verify_assertion(assertion)["ok"])
        self.assertEqual(code_of(lambda: self.store.verify_assertion(assertion)),
                         "challenge_replayed")

    def test_expired_challenge_rejected(self):
        challenge = self.store.issue_challenge("ada", ttl_seconds=30)
        assertion = self.auth.sign(challenge)
        self.clock[0] += 31
        self.assertEqual(code_of(lambda: self.store.verify_assertion(assertion)),
                         "challenge_expired")

    def test_wrong_key_rejected_and_challenge_consumed(self):
        attacker = TestAuthenticator(secret=b"attacker-secret")
        attacker.create_credential(
            "ada", credential_id=self.credential["credential_id"])
        challenge = self.store.issue_challenge("ada")
        forged = attacker.sign(challenge)
        self.assertEqual(code_of(lambda: self.store.verify_assertion(forged)),
                         "signature_invalid")
        # The genuine assertion cannot reuse the burned challenge.
        genuine = self.auth.sign(challenge)
        self.assertEqual(code_of(lambda: self.store.verify_assertion(genuine)),
                         "challenge_replayed")

    def test_tampered_challenge_rejected(self):
        challenge = self.store.issue_challenge("ada", purpose="login")
        assertion = self.auth.sign(challenge)
        # Attacker swaps in a step-up purpose after signing: the
        # stored challenge purpose is what gets verified, so a
        # signature over a different purpose must fail. Simulate by
        # signing a doctored copy.
        doctored = dict(challenge, purpose="payout")
        bad = self.auth.sign(doctored)
        self.assertEqual(code_of(lambda: self.store.verify_assertion(bad)),
                         "signature_invalid")
        self.assertEqual(code_of(lambda: self.store.verify_assertion(assertion)),
                         "challenge_replayed")

    def test_other_persons_credential_rejected(self):
        bola_auth = TestAuthenticator(secret=b"bola-secret")
        bola_cred = bola_auth.create_credential("bola")
        self.store.register_credential(bola_cred)
        challenge = self.store.issue_challenge("ada")
        assertion = bola_auth.sign(
            dict(challenge, credential_id=bola_cred["credential_id"]))
        self.assertEqual(code_of(lambda: self.store.verify_assertion(assertion)),
                         "credential_unknown")
        self.assertEqual(code_of(lambda: self.store.issue_challenge(
            "ada", credential_id=bola_cred["credential_id"])),
            "credential_unknown")

    def test_revoked_credential_and_rp_mismatch(self):
        challenge = self.store.issue_challenge("ada", rp_id="evil.example")
        assertion = self.auth.sign(challenge)
        self.assertEqual(code_of(lambda: self.store.verify_assertion(assertion)),
                         "rp_mismatch")
        self.store.revoke_credential(self.credential["credential_id"])
        self.assertEqual(code_of(lambda: self.store.issue_challenge(
            "ada", credential_id=self.credential["credential_id"])),
            "credential_revoked")
        challenge2 = self.store.issue_challenge("ada")
        self.assertEqual(code_of(lambda: self.store.verify_assertion(
            self.auth.sign(challenge2))), "credential_revoked")

    def test_sign_count_regression_detects_clone(self):
        first = self.store.issue_challenge("ada")
        assertion = self.auth.sign(first)
        self.assertTrue(self.store.verify_assertion(assertion)["ok"])
        clone = TestAuthenticator(secret=b"ada-device-secret")
        clone.create_credential(
            "ada", credential_id=self.credential["credential_id"])
        second = self.store.issue_challenge("ada")
        cloned_assertion = clone.sign(second)   # sign_count back to 1
        self.assertEqual(code_of(lambda: self.store.verify_assertion(
            cloned_assertion)), "sign_count_regressed")

    def test_unknown_challenge_and_duplicate_credential(self):
        self.assertEqual(code_of(lambda: self.store.verify_assertion(
            {"challenge_id": "challenge-nope"})), "challenge_unknown")
        self.assertEqual(code_of(lambda: self.store.register_credential(
            self.credential)), "credential_exists")
        # v0.9: ES256/EdDSA/RS256 are real WebAuthn credentials now;
        # unknown algorithms still refused.
        bad_algo = dict(self.credential, credential_id="cred-2",
                        algorithm="ROT13")
        self.assertEqual(code_of(lambda: self.store.register_credential(
            bad_algo)), "credential_invalid")


class RecordPrivacyTest(unittest.TestCase):
    def setUp(self):
        self.store, self.clock = make_store()
        self.store.assign_role("ada", "clinic", "Doctor")
        self.store.assign_role("bola", "clinic", "Receptionist")
        self.record = {"id": 7, "entity": "PatientNote",
                       "data": {"owner_id": "chidi", "note": "private"}}

    def test_owner_only_by_default_cross_person_denied(self):
        s, r = self.store, self.record
        self.assertTrue(s.can_read("chidi", r, entity="PatientNote",
                                   product="clinic"))
        self.assertTrue(s.can_write("chidi", r, entity="PatientNote",
                                    product="clinic"))
        self.assertFalse(s.can_read("bola", r, entity="PatientNote",
                                    product="clinic"))
        self.assertEqual(code_of(lambda: s.assert_can_read(
            "bola", r, entity="PatientNote", product="clinic")),
            "record_access_denied")

    def test_role_override_read_does_not_imply_write(self):
        s, r = self.store, self.record
        self.assertTrue(s.can_read("ada", r, entity="PatientNote",
                                   product="clinic",
                                   override_roles=["Doctor"]))
        self.assertFalse(s.can_write("ada", r, entity="PatientNote",
                                     product="clinic"))
        self.assertTrue(s.can_write(
            "ada", r, entity="PatientNote", product="clinic",
            write_override_roles=["Doctor"]))
        # Override role held in another product does not count.
        self.assertFalse(s.can_read("ada", r, entity="PatientNote",
                                    product="barbershop",
                                    override_roles=["Doctor"]))

    def test_scoped_sharing_grant_lifecycle(self):
        s, r = self.store, self.record
        share = s.share_record(r, entity="PatientNote", owner_id="chidi",
                               grantee_id="bola", access="read",
                               ttl_seconds=600)
        self.assertTrue(s.can_read("bola", r, entity="PatientNote",
                                   product="clinic"))
        self.assertFalse(s.can_write("bola", r, entity="PatientNote",
                                     product="clinic"))
        # Share is scoped to this record only.
        other = {"id": 8, "entity": "PatientNote",
                 "data": {"owner_id": "chidi"}}
        self.assertFalse(s.can_read("bola", other, entity="PatientNote",
                                    product="clinic"))
        self.clock[0] += 601
        self.assertFalse(s.can_read("bola", r, entity="PatientNote",
                                    product="clinic"))
        share2 = s.share_record(r, entity="PatientNote", owner_id="chidi",
                                grantee_id="bola", access="write")
        self.assertTrue(s.can_write("bola", r, entity="PatientNote",
                                    product="clinic"))
        s.revoke_share(share2["id"])
        self.assertFalse(s.can_write("bola", r, entity="PatientNote",
                                     product="clinic"))
        self.assertTrue(share["id"] != share2["id"])

    def test_only_owner_can_share(self):
        self.assertEqual(code_of(lambda: self.store.share_record(
            self.record, entity="PatientNote", owner_id="bola",
            grantee_id="ada")), "share_not_owner")

    def test_ownerless_record_fails_closed(self):
        s = self.store
        orphan = {"id": 9, "entity": "PatientNote", "data": {"note": "?"}}
        self.assertFalse(s.can_read("chidi", orphan,
                                    entity="PatientNote",
                                    product="clinic"))
        self.assertEqual(explain_record_access("chidi", orphan)["reason"],
                         "ownerless")
        self.assertTrue(s.can_read("ada", orphan, entity="PatientNote",
                                   product="clinic",
                                   override_roles=["Doctor"]))

    def test_filter_readable_and_disabled_person(self):
        s = self.store
        records = [self.record,
                   {"id": 8, "entity": "PatientNote",
                    "data": {"owner_id": "bola"}},
                   {"id": 9, "entity": "PatientNote", "data": {}}]
        visible = s.filter_readable("bola", records,
                                    entity="PatientNote",
                                    product="clinic")
        self.assertEqual([r["id"] for r in visible], [8])
        s.disable_person("bola")
        self.assertFalse(s.can_read("bola", records[1],
                                    entity="PatientNote",
                                    product="clinic"))

    def test_pure_helpers_flat_and_runtime_shapes(self):
        flat = {"id": 1, "owner_id": "ada"}
        self.assertEqual(record_owner(flat), "ada")
        self.assertEqual(record_owner(self.record), "chidi")
        self.assertTrue(can_read_record("ada", flat))
        self.assertFalse(can_write_record("bola", flat))
        self.assertTrue(can_read_record(
            "bola", flat, roles=["Owner"], override_roles=["Owner"]))


class PersistenceTest(unittest.TestCase):
    def test_export_import_round_trip(self):
        store, clock = make_store()
        store.assign_role("bola", "shop", "Barber")
        root = store.grant_capability(
            person_id="ada", operation="Refund", entity="Order",
            max_amount_minor=100_00, delegable=True)
        store.delegate(grantor_id="ada", grantee_id="bola",
                       operation="Refund", entity="Order",
                       max_amount_minor=50_00)
        auth = TestAuthenticator(secret=b"s")
        store.register_credential(auth.create_credential("ada"))
        state = json.loads(json.dumps(store.export_state()))
        restored = IdentityStore.import_state(
            state, clock=lambda: clock[0])
        self.assertTrue(restored.has_role("bola", "shop", "Barber"))
        self.assertTrue(restored.can("bola", "Refund", entity="Order",
                                     amount_minor=50_00))
        # Cascade still works after restore (parent links survived).
        restored.revoke_grant(root["id"])
        self.assertFalse(restored.can("bola", "Refund", entity="Order",
                                      amount_minor=1))
        challenge = restored.issue_challenge("ada")
        self.assertTrue(restored.verify_assertion(auth.sign(challenge))["ok"])


if __name__ == "__main__":
    unittest.main()
