"""Lane 2 (v0.8): multi-tenancy isolation + cross-product federation.

Attack cases are first-class: cross-tenant read/write/list/delete,
identity-role bleed, sync-event smuggling (foreign tag, untagged,
snapshot mismatch), contract spoofing (unknown fields, mistyped
values, hash mismatch), consent bypass (no mandate, wrong actor,
over-cap, revoked, expired, hook failure) and callee-internals
leakage through errors, outputs and audit entries.
"""
import json
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from whole.federation import (
    AuditLog, ContractRegistry, FederationCaller, FederationEndpoint,
    FederationError, HttpTransport, InProcessTransport,
    check_consent_mandate, contract_hash, contracts_from_graph,
    contracts_from_registry_manifest, make_federation_server,
    parse_contract, runtime_endpoint, validate_inputs,
    validate_outputs)
from whole.identity import IdentityStore
from whole.tenancy import (
    TenantStore, TenancyError, assert_record_tenant,
    assign_identity_role, filter_import_events, filter_records,
    identity_roles_for, parse_scoped_key, record_tenant,
    require_identity_role, scoped_key, scoped_product, stamp_record,
    tag_sync_envelope, tag_sync_event)


def code_of(fn, error=TenancyError):
    try:
        fn()
    except error as exc:
        return exc.code
    raise AssertionError(f"expected {error.__name__}")


def two_tenants():
    store = TenantStore()
    store.create_tenant("Acme Barbers", tenant_id="acme",
                        product="Barbershop")
    store.create_tenant("Beta Cuts", tenant_id="beta",
                        product="Barbershop")
    return store


CHARGE = {
    "product": "Payments", "operation": "ChargeCard",
    "version": "1.0.0",
    "inputs": {"amount": "Money", "customer": "Text",
               "note": "Text optional"},
    "outputs": {"receipt": "Text", "charged": "Money"},
    "consent_required": True, "consent_scope": "payments",
    "actor": "Cashier",
}
BOOK = {
    "product": "Barbershop", "operation": "BookHaircut",
    "inputs": ["barber: Text", "slot: TimeRange",
               "party_size: Quantity optional"],
    "outputs": {"booking_id": "Id"},
    "consent_required": False,
}
MANDATE = {"actor": "ada", "product": "Payments",
           "operations": ["ChargeCard"], "max_amount_minor": 50000,
           "currency": "NGN", "scope": "payments"}


class Payments:
    """Duck-typed callee: execute_operation(name, inputs, actor)."""

    def __init__(self):
        self.calls = []

    def execute_operation(self, name, inputs, actor):
        self.calls.append((name, dict(inputs), actor))
        if name == "ChargeCard":
            return {"receipt": "rcpt-1", "charged": inputs["amount"]}
        raise RuntimeError("secret db path /srv/payments.db exploded")


def payments_pair(caller_contract=CHARGE, callee_contract=CHARGE,
                  consent_hook=None, handler=None):
    handler = handler or Payments()
    endpoint = FederationEndpoint("Payments", [callee_contract],
                                  handler,
                                  consent_hook=consent_hook)
    caller = FederationCaller("Barbershop", [caller_contract, BOOK],
                              InProcessTransport(endpoint))
    return caller, endpoint, handler


# ----------------------------------------------------------------------
# Tenancy: model, store, export/import
# ----------------------------------------------------------------------

class TenantStoreTests(unittest.TestCase):
    def test_create_get_list_suspend(self):
        store = two_tenants()
        self.assertEqual(store.get_tenant("acme")["name"],
                         "Acme Barbers")
        self.assertEqual([t["tenant_id"] for t in store.list_tenants()],
                         ["acme", "beta"])
        self.assertEqual(
            code_of(lambda: store.create_tenant("Again",
                                                tenant_id="acme")),
            "tenant_exists")
        self.assertEqual(
            code_of(lambda: store.create_tenant("Bad",
                                                tenant_id="Bad Id!")),
            "invalid_tenant")
        self.assertEqual(
            code_of(lambda: store.require_tenant("ghost")),
            "tenant_unknown")
        store.suspend_tenant("acme")
        self.assertEqual(
            code_of(lambda: store.require_tenant("acme")),
            "tenant_suspended")
        # Admin reads still work; access paths refuse (tested below).
        self.assertEqual(store.get_tenant("acme")["status"],
                         "suspended")
        store.reactivate_tenant("acme")
        self.assertEqual(store.require_tenant("acme")["status"],
                         "active")

    def test_export_import_round_trip_and_smuggle_refusal(self):
        store = two_tenants()
        store.assign_role("acme", "ada", "Owner")
        store.put_record("acme", "Booking", 1, {"barber": "Ada"})
        state = json.loads(json.dumps(store.export_state()))
        fresh = TenantStore()
        report = fresh.import_state(state)
        self.assertEqual(report, {"tenants": 2, "roles": 1,
                                  "records": 1})
        self.assertEqual(fresh.roles_for("acme", "ada"), ["Owner"])
        self.assertEqual(
            fresh.get_record("acme", "Booking", 1)["data"]["barber"],
            "Ada")
        # Smuggled snapshot: record claimed for beta, stamped acme.
        evil = json.loads(json.dumps(state))
        evil["records"][0]["tenant_id"] = "beta"
        victim = TenantStore()
        self.assertEqual(
            code_of(lambda: victim.import_state(evil)),
            "cross_tenant_access")
        self.assertEqual(victim.list_tenants(), [])  # all-or-nothing
        # Role for a tenant outside the snapshot: refused whole.
        evil2 = json.loads(json.dumps(state))
        evil2["roles"][0]["tenant_id"] = "ghost"
        self.assertEqual(
            code_of(lambda: TenantStore().import_state(evil2)),
            "invalid_tenancy_state")


# ----------------------------------------------------------------------
# Tenancy: isolation attacks (read/write/list/delete/identity/sync)
# ----------------------------------------------------------------------

class IsolationAttackTests(unittest.TestCase):
    def setUp(self):
        self.store = two_tenants()
        self.store.put_record("acme", "Booking", 1,
                              {"barber": "Ada", "status": "confirmed"})
        self.store.put_record("beta", "Booking", 2,
                              {"barber": "Bola", "status": "confirmed"})

    def test_cross_tenant_read_refused_and_leaks_nothing(self):
        with self.assertRaises(TenancyError) as ctx:
            self.store.get_record("beta", "Booking", 1)
        self.assertEqual(ctx.exception.code, "cross_tenant_access")
        self.assertNotIn("Ada", str(ctx.exception))
        self.assertEqual(
            code_of(lambda: self.store.get_record("beta", "Booking",
                                                  99)),
            "record_unknown")

    def test_same_id_in_two_tenants_are_unrelated(self):
        self.store.put_record("beta", "Booking", 1,
                              {"barber": "Bola"})
        self.assertEqual(
            self.store.get_record("acme", "Booking", 1)
            ["data"]["barber"], "Ada")
        self.assertEqual(
            self.store.get_record("beta", "Booking", 1)
            ["data"]["barber"], "Bola")
        self.assertNotEqual(scoped_key("acme", "Booking", 1),
                            scoped_key("beta", "Booking", 1))

    def test_cross_tenant_write_update_delete_refused(self):
        # Write carrying the other tenant's stamp.
        self.assertEqual(
            code_of(lambda: self.store.put_record(
                "beta", "Booking", 3,
                {"barber": "Eve", "tenant_id": "acme"})),
            "cross_tenant_access")
        # Update/delete of acme's record as beta.
        self.assertEqual(
            code_of(lambda: self.store.update_record(
                "beta", "Booking", 1, {"barber": "Eve"})),
            "cross_tenant_access")
        self.assertEqual(
            code_of(lambda: self.store.delete_record(
                "beta", "Booking", 1)),
            "cross_tenant_access")
        # Tenant-id change through update is refused too.
        self.assertEqual(
            code_of(lambda: self.store.update_record(
                "acme", "Booking", 1, {"tenant_id": "beta"})),
            "cross_tenant_access")
        # Nothing moved.
        record = self.store.get_record("acme", "Booking", 1)
        self.assertEqual(record["data"]["barber"], "Ada")
        self.assertEqual(record["tenant_id"], "acme")

    def test_list_never_crosses_tenant(self):
        acme = self.store.list_records("acme")
        beta = self.store.list_records("beta", "Booking")
        self.assertEqual([r["id"] for r in acme], ["1"])
        self.assertEqual([r["id"] for r in beta], ["2"])
        self.assertTrue(all(r["tenant_id"] == "beta" for r in beta))
        # Pure filter: untagged and forged records fail closed.
        mixed = acme + beta + [{"id": 9, "entity": "Booking",
                                "data": {"barber": "Ghost"}},
                               {"id": 10, "tenant_id": "acme",
                                "data": {"tenant_id": "beta"}}]
        kept = filter_records(mixed, "acme")
        self.assertEqual([r["id"] for r in kept], ["1"])

    def test_scoped_key_round_trip_and_forgery(self):
        key = scoped_key("acme", "Booking", "a:b/c")
        self.assertEqual(parse_scoped_key(key),
                         {"tenant_id": "acme", "entity": "Booking",
                          "record_id": "a:b/c"})
        self.assertIsNone(parse_scoped_key("tenant:beta:Booking:1"))
        self.assertIsNone(parse_scoped_key("Booking:1"))
        self.assertIsNone(parse_scoped_key(None))

    def test_stamp_and_assert_helpers(self):
        record = stamp_record({"id": 1, "entity": "Booking",
                               "data": {"barber": "Ada"}}, "acme")
        self.assertEqual(record_tenant(record), "acme")
        self.assertTrue(assert_record_tenant(record, "acme"))
        self.assertEqual(
            code_of(lambda: assert_record_tenant(record, "beta")),
            "cross_tenant_access")
        self.assertEqual(
            code_of(lambda: stamp_record(record, "beta")),
            "cross_tenant_access")
        # Untagged fails closed.
        self.assertEqual(
            code_of(lambda: assert_record_tenant({"id": 2}, "acme")),
            "cross_tenant_access")

    def test_identity_roles_do_not_bleed(self):
        store = self.store
        store.assign_role("acme", "ada", "Owner")
        self.assertTrue(store.has_role("acme", "ada", "Owner"))
        self.assertFalse(store.has_role("beta", "ada", "Owner"))
        self.assertEqual(store.roles_for("beta", "ada"), [])
        self.assertEqual(store.persons_with_role("beta", "Owner"), [])
        self.assertEqual(
            code_of(lambda: store.require_role("beta", "ada",
                                               "Owner")),
            "tenant_role_denied")
        ctx = store.context("acme", person_id="ada")
        self.assertEqual(ctx.roles, ("Owner",))
        self.assertEqual(
            code_of(lambda: store.context("beta", person_id="ada")
                    .require_role("Owner")),
            "tenant_role_denied")
        # Revocation in acme does not touch a beta grant, and expiry
        # ends authority.
        store.assign_role("beta", "ada", "Barber")
        store.revoke_role("acme", "ada", "Owner")
        self.assertFalse(store.has_role("acme", "ada", "Owner"))
        self.assertTrue(store.has_role("beta", "ada", "Barber"))
        # Suspended tenant: roles and records refuse.
        store.suspend_tenant("beta")
        self.assertEqual(store.roles_for("beta", "ada"), [])
        self.assertEqual(
            code_of(lambda: store.list_records("beta")),
            "tenant_suspended")
        self.assertEqual(
            code_of(lambda: store.put_record("beta", "Booking", 5,
                                             {})),
            "tenant_suspended")

    def test_identity_store_scoped_by_tenant_product(self):
        identity = IdentityStore()
        identity.create_person("Ada", person_id="ada")
        assign_identity_role(identity, "acme", "ada", "Barbershop",
                             "Owner")
        self.assertEqual(
            identity_roles_for(identity, "acme", "ada", "Barbershop"),
            ["Owner"])
        self.assertEqual(
            identity_roles_for(identity, "beta", "ada", "Barbershop"),
            [])
        self.assertEqual(
            code_of(lambda: require_identity_role(
                identity, "beta", "ada", "Barbershop", "Owner")),
            "tenant_role_denied")
        self.assertEqual(scoped_product("Barbershop", "acme"),
                         "Barbershop@acme")
        # The unscoped product has no role either: no bleed path.
        self.assertEqual(identity.roles_for("ada", "Barbershop"), [])

    def test_sync_tagging_and_import_filter(self):
        event = {"event_id": "node-a:1", "origin_node": "node-a",
                 "sync_seq": 1, "lamport": 1,
                 "operation": "BookHaircut",
                 "effect": {"kind": "create", "entity": "Booking",
                            "record_uid": "node-a:1",
                            "snapshot": {"barber": "Ada",
                                         "status": "confirmed"}}}
        tagged = tag_sync_event(event, "acme")
        self.assertEqual(tagged["tenant_id"], "acme")
        self.assertEqual(tagged["effect"]["snapshot"]["tenant_id"],
                         "acme")
        self.assertNotIn("tenant_id", event)  # original untouched
        envelope = tag_sync_envelope(
            {"format": "whole-sync/1", "node_id": "node-a",
             "events": [event]}, "acme")
        # Importing acme's envelope as beta: everything rejected.
        result = filter_import_events(envelope, "beta")
        self.assertEqual(result["accepted"], [])
        self.assertEqual(result["payload"]["events"], [])
        self.assertEqual(result["rejected"][0]["code"],
                         "foreign_tenant_event")
        # As acme: accepted, envelope shape preserved for SyncNode.
        ok = filter_import_events(envelope, "acme")
        self.assertEqual(ok["accepted"], ["node-a:1"])
        self.assertEqual(ok["payload"]["format"], "whole-sync/1")
        # Untagged event: refused, never treated as shared.
        untagged = {"format": "whole-sync/1", "events": [event]}
        result = filter_import_events(untagged, "acme")
        self.assertEqual(result["rejected"][0]["code"],
                         "tenant_tag_missing")
        # Smuggle: envelope/event tagged acme, snapshot beta.
        smuggled = json.loads(json.dumps(envelope))
        smuggled["events"][0]["effect"]["snapshot"]["tenant_id"] = \
            "beta"
        result = filter_import_events(smuggled, "acme")
        self.assertEqual(result["accepted"], [])
        self.assertEqual(result["rejected"][0]["code"],
                         "foreign_tenant_event")
        # Re-tagging a foreign event is refused outright.
        self.assertEqual(
            code_of(lambda: tag_sync_event(tagged, "beta")),
            "foreign_tenant_event")


# ----------------------------------------------------------------------
# Federation: contracts
# ----------------------------------------------------------------------

class ContractTests(unittest.TestCase):
    def test_parse_dict_text_and_list_forms(self):
        contract = parse_contract(CHARGE)
        self.assertEqual(contract.inputs["amount"].type, "Money")
        self.assertFalse(contract.inputs["note"].required)
        text = parse_contract(
            "product: Payments\noperation: ChargeCard\n"
            "inputs: [amount: Money, customer: Text]\n"
            "outputs: [receipt: Text]\nconsent: required\n")
        self.assertTrue(text.consent_required)
        self.assertEqual(text.outputs["receipt"].type, "Text")
        book = parse_contract(BOOK)
        self.assertEqual(book.inputs["slot"].type, "TimeRange")
        self.assertEqual(contract_hash(contract),
                         contract_hash(parse_contract(CHARGE)))

    def test_contract_declaration_refusals(self):
        bad = [
            {**CHARGE, "consent_requird": True},          # typo key
            {k: v for k, v in CHARGE.items()
             if k != "consent_required"},                  # no default
            {**CHARGE, "operation": "charge_card"},
            {**CHARGE, "version": "1.0"},
            {**CHARGE, "inputs": {"amount": "Doubloons"}},
            {**CHARGE, "inputs": ["amount"]},              # untyped
            {**CHARGE, "inputs": {"Amount": "Money"}},
            {**CHARGE, "consent_required": "yes"},
        ]
        for declaration in bad:
            self.assertEqual(
                code_of(lambda d=declaration: parse_contract(d),
                        FederationError),
                "contract_mismatch", declaration)

    def test_registry_manifest_binding(self):
        manifest = {"name": "payments", "product": "Payments",
                    "contracts": {
                        "provides": {"operations": ["ChargeCard"]},
                        "federation": [CHARGE]}}
        contracts = contracts_from_registry_manifest(manifest)
        self.assertEqual(len(contracts), 1)
        lying = json.loads(json.dumps(manifest))
        lying["contracts"]["provides"]["operations"] = ["Refund"]
        self.assertEqual(
            code_of(lambda: contracts_from_registry_manifest(lying),
                    FederationError),
            "contract_mismatch")
        registry = ContractRegistry(contracts)
        self.assertEqual(
            code_of(lambda: registry.register(
                {**CHARGE, "version": "2.0.0"}), FederationError),
            "contract_mismatch")  # conflicting re-register refused
        self.assertEqual(
            code_of(lambda: registry.require("Payments", "Refund"),
                    FederationError),
            "contract_unknown")

    def test_contracts_from_graph(self):
        graph = {"nodes": [
            {"kind": "product", "name": "Barbershop", "fields": {}},
            {"kind": "operation", "name": "BookHaircut", "fields": {
                "actor": "Customer",
                "input": ["barber: Text", "slot: TimeRange",
                          "note"],
                "effect": "create Booking"}},
            {"kind": "operation", "name": "PayDeposit", "fields": {
                "actor": "Customer", "input": ["amount: Money"],
                "consent": "PaymentsConsent",
                "effect": "create Payment"}},
        ]}
        contracts = {c.operation: c
                     for c in contracts_from_graph(graph)}
        self.assertEqual(
            contracts["BookHaircut"].inputs["note"].type, "Any")
        self.assertFalse(contracts["BookHaircut"].consent_required)
        self.assertTrue(contracts["PayDeposit"].consent_required)
        self.assertEqual(contracts["PayDeposit"].actor, "Customer")

    def test_typed_validation(self):
        contract = parse_contract(CHARGE)
        cleaned = validate_inputs(
            contract, {"amount": 1000, "customer": "Ada",
                       "note": None})
        self.assertEqual(cleaned, {"amount": 1000, "customer": "Ada"})
        cases = [
            ({"amount": 1000, "customer": "Ada", "evil": 1},
             "unknown_fields"),
            ({"customer": "Ada"}, "missing_fields"),
            ({"amount": "1000", "customer": "Ada"}, "invalid_fields"),
            ({"amount": 10.5, "customer": "Ada"}, "invalid_fields"),
            ({"amount": -1, "customer": "Ada"}, "invalid_fields"),
            ({"amount": True, "customer": "Ada"}, "invalid_fields"),
        ]
        for inputs, detail in cases:
            with self.assertRaises(FederationError) as ctx:
                validate_inputs(contract, inputs)
            self.assertEqual(ctx.exception.code, "validation_failed")
            self.assertIn(detail, ctx.exception.details)
            self.assertNotIn("Ada", str(ctx.exception))
        book = parse_contract(BOOK)
        self.assertEqual(
            code_of(lambda: validate_inputs(
                book, {"barber": "Ada", "slot": "11:00-10:00"}),
                FederationError),
            "validation_failed")
        validate_inputs(book, {"barber": "Ada",
                               "slot": "10:00-11:00",
                               "party_size": 2})
        # Outputs: undeclared fields refused (internals cannot leak).
        with self.assertRaises(FederationError) as ctx:
            validate_outputs(contract, {"receipt": "r", "charged": 1,
                                        "db_path": "/srv/x"})
        self.assertEqual(ctx.exception.details["unknown_fields"],
                         ["db_path"])


# ----------------------------------------------------------------------
# Federation: calls, consent, audit, leakage
# ----------------------------------------------------------------------

class FederationCallTests(unittest.TestCase):
    def test_in_process_call_and_both_side_audit(self):
        caller, endpoint, handler = payments_pair()
        result = caller.call(
            "Payments", "ChargeCard",
            {"amount": 2500, "customer": "Ada"}, actor="ada",
            consent_mandate=dict(MANDATE), tenant_id="acme",
            idempotency_key="req-1")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["outputs"],
                         {"receipt": "rcpt-1", "charged": 2500})
        self.assertEqual(handler.calls[0][2], "ada")
        caller_audit = caller.audit.entries()
        callee_audit = endpoint.audit.entries()
        self.assertEqual(len(caller_audit), 1)
        self.assertEqual(len(callee_audit), 1)
        self.assertEqual(caller_audit[0]["call_id"],
                         callee_audit[0]["call_id"])
        self.assertEqual(callee_audit[0]["tenant_id"], "acme")
        self.assertEqual(callee_audit[0]["input_fields"],
                         ["amount", "customer"])
        # Audit carries names, never values.
        self.assertNotIn("Ada", json.dumps(caller_audit))
        self.assertNotIn("2500", json.dumps(callee_audit))

    def test_callable_and_execute_operation_callees(self):
        seen = []

        def fn(name, inputs, actor):
            seen.append((name, actor))
            return {"booking_id": 7}

        caller = FederationCaller("Clinic", [BOOK],
                                  InProcessTransport(fn))
        result = caller.call("Barbershop", "BookHaircut",
                             {"barber": "Ada",
                              "slot": "10:00-11:00"}, actor="ada")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["outputs"], {"booking_id": 7})
        self.assertEqual(seen, [("BookHaircut", "ada")])

    def test_unknown_contract_and_validation_never_reach_callee(self):
        caller, endpoint, handler = payments_pair()
        result = caller.call("Payments", "RefundCard", {},
                             actor="ada")
        self.assertEqual(result["error"]["code"], "contract_unknown")
        result = caller.call(
            "Payments", "ChargeCard",
            {"amount": 100, "customer": "Ada", "admin": True},
            actor="ada", consent_mandate=dict(MANDATE))
        self.assertEqual(result["error"]["code"], "validation_failed")
        self.assertEqual(result["error"]["unknown_fields"], ["admin"])
        self.assertEqual(handler.calls, [])
        self.assertEqual(len(endpoint.audit), 0)
        self.assertEqual(len(caller.audit), 2)  # refusals audited

    def test_consent_bypass_attempts_all_denied(self):
        caller, endpoint, handler = payments_pair()
        inputs = {"amount": 2500, "customer": "Ada"}
        attempts = [
            None,                                        # no mandate
            {**MANDATE, "actor": "eve"},                 # wrong actor
            {**MANDATE, "max_amount_minor": 100},        # over cap
            {**MANDATE, "revoked": True},
            {**MANDATE, "expires_at": 1},                # expired
            {**MANDATE, "operations": ["RefundCard"]},
            {**MANDATE, "product": "OtherProduct"},
            {**MANDATE, "scope": "marketing"},
        ]
        for mandate in attempts:
            result = caller.call("Payments", "ChargeCard", inputs,
                                 actor="ada", consent_mandate=mandate)
            self.assertFalse(result["ok"], mandate)
            self.assertEqual(result["error"]["code"],
                             "consent_denied", mandate)
        self.assertEqual(handler.calls, [])
        # Endpoint re-checks: a forged request skipping the caller
        # gate still cannot execute without a mandate.
        forged = endpoint.handle({
            "format": "whole-federation/1", "call_id": "call-x",
            "caller_product": "Evil", "product": "Payments",
            "operation": "ChargeCard", "actor": "ada",
            "inputs": inputs, "consent_mandate": None})
        self.assertEqual(forged["error"]["code"], "consent_denied")
        self.assertEqual(handler.calls, [])

    def test_consent_hook(self):
        verdicts = [True, False, {"ok": True}, {"ok": False}]

        def hook(context):
            self.assertEqual(context["amount_minor"], 2500)
            return verdicts.pop(0)

        caller, endpoint, handler = payments_pair(
            consent_hook=lambda ctx: True)
        caller.consent_hook = hook
        inputs = {"amount": 2500, "customer": "Ada"}
        self.assertTrue(caller.call("Payments", "ChargeCard", inputs,
                                    actor="ada")["ok"])
        denied = caller.call("Payments", "ChargeCard", inputs,
                             actor="ada")
        self.assertEqual(denied["error"]["code"], "consent_denied")
        self.assertTrue(caller.call("Payments", "ChargeCard", inputs,
                                    actor="ada")["ok"])
        self.assertEqual(
            caller.call("Payments", "ChargeCard", inputs,
                        actor="ada")["error"]["code"],
            "consent_denied")
        # A crashing hook fails closed and leaks nothing.
        def boom(context):
            raise RuntimeError("mandate db /srv/secret.db gone")
        caller.consent_hook = boom
        result = caller.call("Payments", "ChargeCard", inputs,
                             actor="ada")
        self.assertEqual(result["error"]["code"], "consent_denied")
        self.assertNotIn("secret", json.dumps(result))
        # Built-in mandate check is directly usable too.
        self.assertTrue(check_consent_mandate(
            MANDATE, CHARGE, actor="ada", inputs=inputs))

    def test_contract_mismatch_between_caller_and_callee(self):
        drifted = {**CHARGE, "version": "1.1.0",
                   "inputs": {"amount": "Money", "customer": "Text",
                              "currency": "Text"}}
        caller, endpoint, handler = payments_pair(
            callee_contract=drifted)
        result = caller.call(
            "Payments", "ChargeCard",
            {"amount": 100, "customer": "Ada"}, actor="ada",
            consent_mandate=dict(MANDATE))
        self.assertEqual(result["error"]["code"],
                         "contract_mismatch")
        self.assertEqual(handler.calls, [])
        self.assertEqual(endpoint.audit.entries()[0]["error_code"],
                         "contract_mismatch")

    def test_callee_failure_and_bad_outputs_do_not_leak(self):
        class Exploding:
            def execute_operation(self, name, inputs, actor):
                raise RuntimeError("db /srv/payments.db password=hunter2")

        caller, endpoint, _ = payments_pair(handler=Exploding())
        result = caller.call(
            "Payments", "ChargeCard",
            {"amount": 100, "customer": "Ada"}, actor="ada",
            consent_mandate=dict(MANDATE))
        self.assertEqual(result["error"]["code"], "callee_failure")
        self.assertNotIn("hunter2", json.dumps(result))
        self.assertNotIn("/srv", json.dumps(result))

        class Leaky:
            def execute_operation(self, name, inputs, actor):
                return {"receipt": "r", "charged": 100,
                        "internal_note": "password=hunter2"}

        caller, endpoint, _ = payments_pair(handler=Leaky())
        result = caller.call(
            "Payments", "ChargeCard",
            {"amount": 100, "customer": "Ada"}, actor="ada",
            consent_mandate=dict(MANDATE))
        self.assertEqual(result["error"]["code"],
                         "contract_mismatch")
        self.assertNotIn("hunter2", json.dumps(result))

        class DomainFailure:
            def execute_operation(self, name, inputs, actor):
                return {"ok": False, "error": {
                    "code": "card_declined",
                    "message": "issuer said no, account 12345"}}

        caller, endpoint, _ = payments_pair(handler=DomainFailure())
        result = caller.call(
            "Payments", "ChargeCard",
            {"amount": 100, "customer": "Ada"}, actor="ada",
            consent_mandate=dict(MANDATE))
        self.assertEqual(result["error"]["code"], "callee_failure")
        self.assertEqual(result["error"]["callee_code"],
                         "card_declined")
        self.assertNotIn("12345", json.dumps(result))

    def test_runtime_endpoint_actor_mapping(self):
        class FakeRuntime:
            _product = "Payments"

            def execute(self, name, actor=None, inputs=None):
                if actor != "Cashier":
                    return {"ok": False,
                            "error": {"code": "permission_denied",
                                      "message": "internal detail"}}
                return {"ok": True, "record_id": 3,
                        "record": {"secret": "x"}}

        contract = {**CHARGE,
                    "outputs": {"ok": "Boolean",
                                "record_id": "Id optional"}}
        endpoint = runtime_endpoint(FakeRuntime(), [contract],
                                    actor_map={"ada": "Cashier"})
        caller = FederationCaller("Barbershop", [contract],
                                  InProcessTransport(endpoint))
        ok = caller.call("Payments", "ChargeCard",
                         {"amount": 100, "customer": "Ada"},
                         actor="ada", consent_mandate=dict(MANDATE))
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["outputs"], {"ok": True, "record_id": 3})
        # Unmapped federation actor is refused, never trusted as role.
        denied = caller.call(
            "Payments", "ChargeCard",
            {"amount": 100, "customer": "Ada"}, actor="Cashier",
            consent_mandate={**MANDATE, "actor": "Cashier"})
        self.assertEqual(denied["error"]["code"], "callee_failure")
        self.assertNotIn("internal", json.dumps(denied))


# ----------------------------------------------------------------------
# Federation: HTTP transport against localhost stdlib servers
# ----------------------------------------------------------------------

class HttpTransportTests(unittest.TestCase):
    def _serve(self, server):
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_http_round_trip_with_auth_and_audit(self):
        endpoint = FederationEndpoint("Payments", [CHARGE], Payments())
        server = self._serve(make_federation_server(
            endpoint, auth_token="peer-token"))
        caller = FederationCaller(
            "Barbershop", [CHARGE],
            HttpTransport(server.url, auth_token="peer-token"))
        result = caller.call(
            "Payments", "ChargeCard",
            {"amount": 2500, "customer": "Ada"}, actor="ada",
            consent_mandate=dict(MANDATE), tenant_id="acme")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["outputs"]["receipt"], "rcpt-1")
        self.assertEqual(len(endpoint.audit), 1)
        self.assertEqual(len(caller.audit), 1)
        # Wrong token: transport failure, no callee execution.
        bad = FederationCaller(
            "Barbershop", [CHARGE],
            HttpTransport(server.url, auth_token="wrong"))
        result = bad.call("Payments", "ChargeCard",
                          {"amount": 1, "customer": "Ada"},
                          actor="ada", consent_mandate=dict(MANDATE))
        self.assertEqual(result["error"]["code"],
                         "transport_failure")
        self.assertEqual(len(endpoint.audit), 1)
        # Consent denial over HTTP keeps its structured code.
        result = caller.call("Payments", "ChargeCard",
                             {"amount": 1, "customer": "Ada"},
                             actor="ada", consent_mandate=None)
        self.assertEqual(result["error"]["code"], "consent_denied")

    def test_http_against_raw_stdlib_server(self):
        """Transport works against any localhost server speaking the
        envelope -- here a hand-rolled stdlib handler in the test."""
        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                request = json.loads(self.rfile.read(length))
                received.append(request)
                body = json.dumps({
                    "ok": True, "call_id": request["call_id"],
                    "outputs": {"booking_id": "bk-9"}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = self._serve(ThreadingHTTPServer(("127.0.0.1", 0),
                                                 Handler))
        url = f"http://127.0.0.1:{server.server_address[1]}"
        caller = FederationCaller("Clinic", [BOOK],
                                  HttpTransport(url))
        result = caller.call("Barbershop", "BookHaircut",
                             {"barber": "Ada",
                              "slot": "10:00-11:00"}, actor="ada",
                             tenant_id="acme")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["outputs"], {"booking_id": "bk-9"})
        self.assertEqual(received[0]["format"],
                         "whole-federation/1")
        self.assertEqual(received[0]["tenant_id"], "acme")
        self.assertIn("contract_hash", received[0])

    def test_http_transport_refuses_bad_urls_and_dead_peers(self):
        for url in ("file:///etc/passwd",
                    "http://user:pass@127.0.0.1:9",
                    "http://127.0.0.1:9/#frag", "not-a-url"):
            self.assertEqual(
                code_of(lambda u=url: HttpTransport(u),
                        FederationError),
                "transport_failure", url)
        caller = FederationCaller(
            "Clinic", [BOOK],
            HttpTransport("http://127.0.0.1:1", timeout=2))
        result = caller.call("Barbershop", "BookHaircut",
                             {"barber": "Ada",
                              "slot": "10:00-11:00"}, actor="ada")
        self.assertEqual(result["error"]["code"],
                         "transport_failure")

    def test_audit_log_shape(self):
        log = AuditLog("caller")
        entry = log.record(call_id="c1", caller_product="A",
                           product="B", operation="DoThing",
                           actor="ada", tenant_id="acme",
                           outcome="ok", input_fields=["amount"])
        self.assertEqual(entry["seq"], 1)
        self.assertEqual(log.entries()[0]["side"], "caller")


if __name__ == "__main__":
    unittest.main()
