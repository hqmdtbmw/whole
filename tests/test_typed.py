"""Typed semantics (Lane 1, v0.3): parser types, checker W016-W019,
effect grammar (increment/decrement/set/append, multi-effect),
invariant enforcement (unique / overlap / never-negative) across
runtime, simulator and generated JS."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse, by_kind
from whole.checker import check, errors
from whole.generator import web_app, manifests, parse_effect
from whole.simulator import simulate
from whole.runtime import WholeRuntime
from whole import typed

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


BASE = """
product Shop {
  outcome: "sell things"
  targets: [web, server]
}
actor Owner
actor Cashier
entity Product {
  fields: [sku: Text unique, name: Text, price: Money, stock: Quantity, notes: List<Text>, status: Status]
  lifecycle: [active, archived]
  invariant: "sku is unique across the catalogue"
  invariant: "stock never goes below zero"
  privacy: "owner and cashier"
}
entity Order {
  fields: [customer: Text, product: Product, quantity: Quantity, status: Status]
  lifecycle: [placed, paid, cancelled]
  invariant: "total is locked when placed"
  privacy: "customer and cashier"
}
operation AddProduct {
  actor: Owner
  input: [sku: Text, name: Text, price: Money, stock: Quantity]
  effect: "create Product with status active"
  failure: "DuplicateSku: edit it instead"
  offline: "queue"
}
operation SellItem {
  actor: Cashier
  input: [product: Product, quantity: Quantity, customer: Text]
  effect: "create Order with status placed; decrement Product.stock by quantity"
  failure: "OutOfStock: never sell air"
  offline: "sell now, reconcile"
}
operation Restock {
  actor: Owner
  input: [product, quantity: Quantity]
  effect: "increment Product.stock by quantity"
  failure: "NoProduct: add it first"
  offline: "queue"
}
operation Reprice {
  actor: Owner
  input: [product, price: Money]
  effect: "set Product.price to price"
  failure: "NoProduct: add it first"
  offline: "queue"
}
operation AddNote {
  actor: Owner
  input: [product, note: Text]
  effect: "append note to Product.notes"
  failure: "NoProduct: add it first"
  offline: "queue"
}
journey Sell {
  steps: [AddProduct, SellItem]
  empty: "shelf empty"
  error: "retry"
  offline: "queue"
}
design D {
  palette: "warm paper, green ink"
  type: "grotesque headlines, sans body"
  voice: "plain"
  motion: "fast"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#0055CC"
}
surface App {
  journeys: [Sell]
  design: D
}
policy Money {
  rule: "every payment audited; idempotent charges"
}
"""


def codes(graph, code=None):
    diags = check(graph)
    return [d for d in diags if code is None or d["code"] == code]


class TestParserTypes(unittest.TestCase):
    def test_typed_fields_keep_plain_names(self):
        graph = parse(BASE)
        product = by_kind(graph, "entity")[0]
        self.assertEqual(product["fields"]["fields"],
                         ["sku", "name", "price", "stock", "notes", "status"])
        self.assertEqual(product["field_types"]["stock"], "Quantity")
        self.assertEqual(product["field_types"]["notes"], "List<Text>")
        self.assertEqual(product["field_modifiers"]["sku"], ["unique"])
        sell = next(o for o in by_kind(graph, "operation")
                    if o["name"] == "SellItem")
        self.assertEqual(sell["fields"]["input"],
                         ["product", "quantity", "customer"])
        self.assertEqual(sell["input_types"]["quantity"], "Quantity")

    def test_untyped_fields_unchanged(self):
        graph = parse("entity Thing {\n  fields: [name, status]\n"
                      "  lifecycle: [open]\n  invariant: \"x\"\n"
                      "  privacy: \"y\"\n}\n")
        thing = graph["nodes"][0]
        self.assertEqual(thing["fields"]["fields"], ["name", "status"])
        self.assertNotIn("field_types", thing)

    def test_all_required_types_known(self):
        for name in ("Text", "Money", "Quantity", "Integer", "Decimal",
                     "Boolean", "Date", "Time", "TimeRange", "Email",
                     "Phone", "Url", "Id", "Status"):
            self.assertEqual(typed.canonical_type(name), name)
        self.assertEqual(typed.canonical_type("Int"), "Integer")
        self.assertEqual(typed.canonical_type("URL"), "Url")
        self.assertIsNone(typed.canonical_type("Banana"))

    def test_value_validation_and_coercion(self):
        self.assertEqual(typed.validate_value("Quantity", "3")[:2], (True, 3))
        self.assertFalse(typed.validate_value("Quantity", -1)[0])
        self.assertFalse(typed.validate_value("Integer", 1.5)[0])
        self.assertEqual(typed.validate_value("Money", "5,000")[:2],
                         (True, 5000))
        self.assertEqual(typed.validate_value("Boolean", "true")[:2],
                         (True, True))
        self.assertFalse(typed.validate_value("Email", "nope")[0])
        self.assertTrue(typed.validate_value("Email", "a@b.co")[0])
        self.assertFalse(typed.validate_value("Phone", "abc")[0])
        self.assertFalse(typed.validate_value("Url", "example.com")[0])
        self.assertFalse(typed.validate_value("Date", "2026-13-01")[0])
        self.assertFalse(typed.validate_value("TimeRange", "whenever")[0])
        self.assertTrue(typed.validate_value("TimeRange", "10:00")[0])

    def test_time_range_intervals(self):
        a = typed.parse_time_range("10:00-11:00")
        self.assertTrue(typed.intervals_overlap(
            a, typed.parse_time_range("10:30-11:30")))
        self.assertFalse(typed.intervals_overlap(
            a, typed.parse_time_range("11:00-12:00")))  # adjacent
        # lone start + duration field
        self.assertTrue(typed.intervals_overlap(
            a, typed.parse_time_range("10:30", duration_minutes=30)))
        self.assertFalse(typed.intervals_overlap(
            a, typed.parse_time_range("11:00", duration_minutes=30)))
        # day anchors bare times
        self.assertFalse(typed.intervals_overlap(
            typed.parse_time_range("10:00-11:00", day="2026-01-01"),
            typed.parse_time_range("10:30-11:30", day="2026-01-02")))
        # ISO interval + dict form
        self.assertIsNotNone(typed.parse_time_range(
            "2026-01-01T10:00/2026-01-01T11:00"))
        self.assertIsNotNone(typed.parse_time_range(
            {"start": "10:00", "end": "11:00"}))


class TestCheckerTyped(unittest.TestCase):
    def test_base_and_examples_clean(self):
        self.assertEqual(errors(check(parse(BASE))), [])
        for name in ("barbershop.whole", "inventory.whole", "clinic.whole"):
            self.assertEqual(errors(check(load(name))), [], name)

    def test_unknown_type_w016(self):
        graph = parse(BASE.replace("stock: Quantity", "stock: Banana"))
        found = codes(graph, "W016")
        self.assertTrue(found and found[0]["severity"] == "error")
        self.assertIn("Banana", found[0]["message"])

    def test_duplicate_field_and_bad_modifier_w016(self):
        graph = parse(BASE.replace("name: Text", "sku: Text sparkly"))
        messages = " ".join(d["message"] for d in codes(graph, "W016"))
        self.assertIn("twice", messages)
        self.assertIn("sparkly", messages)

    def test_decrement_non_numeric_w017(self):
        graph = parse(BASE.replace("decrement Product.stock",
                                   "decrement Product.name"))
        self.assertTrue(codes(graph, "W017"))

    def test_mutation_unknown_field_and_entity_w017(self):
        graph = parse(BASE.replace("decrement Product.stock",
                                   "decrement Product.weight"))
        self.assertTrue(any("weight" in d["message"]
                            for d in codes(graph, "W017")))
        graph = parse(BASE.replace("decrement Product.stock",
                                   "decrement Spaceship.stock"))
        self.assertTrue(any("Spaceship" in d["message"]
                            for d in codes(graph, "W017")))

    def test_amount_not_an_input_w017(self):
        graph = parse(BASE.replace("by quantity", "by amount"))
        self.assertTrue(any("amount" in d["message"]
                            for d in codes(graph, "W017")))

    def test_input_type_conflict_w017(self):
        graph = parse(BASE.replace("input: [sku: Text, name: Text, "
                                   "price: Money, stock: Quantity]",
                                   "input: [sku: Text, name: Text, "
                                   "price: Text, stock: Quantity]"))
        self.assertTrue(codes(graph, "W017"))

    def test_uniqueness_naming_no_field_w018(self):
        graph = parse(BASE.replace('"sku is unique across the catalogue"',
                                   '"everything is unique"')
                      .replace("sku: Text unique", "sku: Text"))
        self.assertTrue(codes(graph, "W018"))

    def test_overlap_without_time_field_w018(self):
        graph = parse(BASE.replace('"sku is unique across the catalogue"',
                                   '"no two products overlap"'))
        self.assertTrue(any(d["code"] == "W018" and d["severity"] == "error"
                            for d in check(graph)))

    def test_never_negative_non_numeric_w019(self):
        graph = parse(BASE.replace('"stock never goes below zero"',
                                   '"name never goes below zero"'))
        self.assertTrue(codes(graph, "W019"))


class TestEffectsGrammar(unittest.TestCase):
    def test_multi_effect_parse(self):
        effect = parse_effect(
            "create Order with status placed; "
            "decrement Product.stock by quantity", ["Order", "Product"])
        self.assertEqual(effect["creates"], "Order")
        self.assertEqual(effect["initial_status"], "placed")
        self.assertEqual(effect["mutations"][0]["verb"], "decrement")
        self.assertEqual(effect["mutations"][0]["field"], "stock")

    def test_legacy_effects_still_parse(self):
        self.assertEqual(parse_effect("move Booking to cancelled and "
                                      "free the slot", ["Booking"])["target"],
                         "Booking")
        effect = parse_effect("charge the locked price and mark Booking paid",
                              ["Booking"])
        self.assertEqual((effect["target"], effect["to_state"]),
                         ("Booking", "paid"))

    def test_set_append_increment_parse(self):
        clauses = typed.parse_effects(
            "increment Product.stock by 5; set Product.price to price; "
            "append note to Product.notes", ["Product"])
        self.assertEqual([c["verb"] for c in clauses],
                         ["increment", "set", "append"])


class RuntimeTypedBase(unittest.TestCase):
    def setUp(self):
        self.rt = WholeRuntime(parse(BASE))
        result = self.rt.execute(
            "AddProduct", actor="Owner",
            inputs={"sku": "A1", "name": "Rice", "price": "500",
                    "stock": "10"})
        self.assertTrue(result["ok"], result)
        self.pid = result["record_id"]

    def tearDown(self):
        self.rt.close()

    def stock(self):
        return self.rt.list_records("Product")[0]["data"]["stock"]


class TestRuntimeTyped(RuntimeTypedBase):
    def test_sell_decrements_stock_atomically(self):
        result = self.rt.execute(
            "SellItem", actor="Cashier",
            inputs={"product": self.pid, "quantity": 3, "customer": "Ada"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["record"]["entity"], "Order")
        self.assertEqual(self.stock(), 7)
        self.assertEqual(len(self.rt.list_records("Order")), 1)

    def test_oversell_rejected_nothing_changes(self):
        result = self.rt.execute(
            "SellItem", actor="Cashier",
            inputs={"product": self.pid, "quantity": 99, "customer": "Ada"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["http_status"], 409)
        self.assertEqual(result["error"]["code"], "invariant_violation")
        self.assertEqual(self.stock(), 10)          # never negative
        self.assertEqual(self.rt.list_records("Order"), [])  # no order

    def test_unique_sku_rejected(self):
        result = self.rt.execute(
            "AddProduct", actor="Owner",
            inputs={"sku": "A1", "name": "Other", "price": 1, "stock": 1})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["invariant"]["kind"], "unique")
        self.assertEqual(len(self.rt.list_records("Product")), 1)

    def test_typed_input_validation(self):
        for quantity in (-1, "abc"):
            result = self.rt.execute(
                "SellItem", actor="Cashier",
                inputs={"product": self.pid, "quantity": quantity,
                        "customer": "Ada"})
            self.assertFalse(result["ok"])
            self.assertEqual(result["http_status"], 422)
            self.assertEqual(result["error"]["invalid"][0]["input"],
                             "quantity")
        self.assertEqual(self.stock(), 10)

    def test_increment_set_append(self):
        self.assertTrue(self.rt.execute(
            "Restock", actor="Owner",
            inputs={"product": self.pid, "quantity": 5})["ok"])
        self.assertEqual(self.stock(), 15)
        self.assertTrue(self.rt.execute(
            "Reprice", actor="Owner",
            inputs={"product": self.pid, "price": 750})["ok"])
        self.assertTrue(self.rt.execute(
            "AddNote", actor="Owner",
            inputs={"product": self.pid, "note": "fragile"})["ok"])
        self.assertTrue(self.rt.execute(
            "AddNote", actor="Owner",
            inputs={"product": self.pid, "note": "keep dry"})["ok"])
        data = self.rt.list_records("Product")[0]["data"]
        self.assertEqual(data["price"], 750)
        self.assertEqual(data["notes"], ["fragile", "keep dry"])

    def test_mutation_target_not_found(self):
        result = self.rt.execute(
            "Restock", actor="Owner",
            inputs={"product": 9999, "quantity": 5})
        self.assertFalse(result["ok"])
        self.assertEqual(result["http_status"], 422)


class TestRuntimeOverlap(unittest.TestCase):
    def test_barbershop_true_interval_overlap(self):
        rt = WholeRuntime(load("barbershop.whole"))
        try:
            def book(slot, barber="Ada"):
                return rt.execute("BookHaircut", actor="Customer", inputs={
                    "barber": barber, "service": "Cut", "slot": slot})
            self.assertTrue(book("10:00-11:00")["ok"])
            overlap = book("10:30-11:30")          # not identical, overlaps
            self.assertFalse(overlap["ok"])
            self.assertEqual(overlap["error"]["invariant"]["kind"], "overlap")
            self.assertTrue(book("11:00-12:00")["ok"])   # adjacent is fine
            self.assertTrue(book("10:30-11:30", "Ben")["ok"])  # other barber
            self.assertFalse(book("10:30")["ok"])  # lone start, 60m default
            self.assertFalse(book("whenever")["ok"])  # typed validation
        finally:
            rt.close()

    def test_clinic_overlap_scoped_by_doctor_and_day(self):
        rt = WholeRuntime(load("clinic.whole"))
        try:
            rt.grant_consent("Receptionist", "BookAppointment")
            patient = rt.execute("RegisterPatient", actor="Receptionist",
                                 inputs={"name": "Ada",
                                         "phone": "+2348000000001",
                                         "condition": "checkup"})
            self.assertTrue(patient["ok"], patient)
            duplicate = rt.execute("RegisterPatient", actor="Receptionist",
                                   inputs={"name": "Ada Again",
                                           "phone": "+2348000000001",
                                           "condition": "checkup"})
            self.assertFalse(duplicate["ok"])  # phone unique

            def book(day, slot, doctor="Dr A"):
                return rt.execute("BookAppointment", actor="Receptionist",
                                  inputs={"patient": patient["record_id"],
                                          "doctor": doctor, "day": day,
                                          "slot": slot})
            self.assertTrue(book("2026-01-01", "10:00-11:00")["ok"])
            self.assertFalse(book("2026-01-01", "10:30-11:30")["ok"])
            self.assertTrue(book("2026-01-02", "10:30-11:30")["ok"])
            self.assertTrue(book("2026-01-01", "10:30-11:30", "Dr B")["ok"])
        finally:
            rt.close()

    def test_inventory_example_end_to_end(self):
        rt = WholeRuntime(load("inventory.whole"))
        try:
            rt.grant_consent("Owner", "AddProduct")
            added = rt.execute("AddProduct", actor="Owner", inputs={
                "sku": "A1", "name": "Rice", "price": 500, "stock": 4})
            self.assertTrue(added["ok"], added)
            sold = rt.execute("SellItem", actor="Cashier", inputs={
                "product": added["record_id"], "quantity": 4,
                "customer": "Ada"})
            self.assertTrue(sold["ok"], sold)
            self.assertEqual(
                rt.list_records("Product")[0]["data"]["stock"], 0)
            oversell = rt.execute("SellItem", actor="Cashier", inputs={
                "product": added["record_id"], "quantity": 1,
                "customer": "Ada"})
            self.assertFalse(oversell["ok"])
            self.assertEqual(
                rt.list_records("Product")[0]["data"]["stock"], 0)
        finally:
            rt.close()


class TestSimulatorTyped(unittest.TestCase):
    def test_examples_pass_with_typed_scenarios(self):
        for name in ("barbershop.whole", "inventory.whole", "clinic.whole"):
            results = simulate(load(name))
            self.assertTrue(all(r["passed"] for r in results),
                            (name, [r for r in results if not r["passed"]]))
        scenarios = [r["scenario"] for r in simulate(load("inventory.whole"))]
        self.assertTrue(any("decrements Product.stock" in s
                            for s in scenarios))
        self.assertTrue(any("oversell rejected" in s for s in scenarios))
        scenarios = [r["scenario"] for r in simulate(load("barbershop.whole"))]
        self.assertTrue(any("overlapping slot rejected" in s
                            for s in scenarios))
        self.assertTrue(any("adjacent slot allowed" in s for s in scenarios))

    def test_mutation_only_operations_simulate(self):
        results = simulate(parse(BASE))
        self.assertTrue(all(r["passed"] for r in results),
                        [r for r in results if not r["passed"]])
        scenarios = [r["scenario"] for r in results]
        for needle in ("Restock increments Product.stock",
                       "Reprice sets Product.price",
                       "AddNote appends Product.notes"):
            self.assertIn(needle, scenarios)


class TestGeneratorTyped(unittest.TestCase):
    def test_config_carries_typed_enforcement(self):
        page = web_app(load("inventory.whole"))
        for needle in ("uniqueFields", "nonnegFields", "fieldTypes",
                       "invariantViolation", "rangesOverlap", "parseRange",
                       "validateTyped", "oversell refused",
                       '"verb": "decrement"', "TimeRange"):
            self.assertIn(needle, page)
        page = web_app(load("barbershop.whole"))
        self.assertIn('"overlap"', page)
        self.assertIn('"scopeFields": ["barber"]', page)

    def test_typed_form_controls(self):
        page = web_app(load("inventory.whole"))
        self.assertIn('data-input="stock"', page)
        self.assertIn('data-type="Quantity"', page)
        self.assertIn('min="0"', page)
        page = web_app(load("clinic.whole"))
        self.assertIn('data-type="Phone"', page)
        self.assertIn('type="tel"', page)
        # v0.6: clinic declares a skin, so TimeRange is a Whole time-picker
        # pair, never a native/text time input.
        self.assertIn('data-w-pair="timerange"', page)
        self.assertNotIn('type="time"', page)

    def test_manifests_typed_schema_and_effects(self):
        tools = {t["name"]: t
                 for t in manifests(load("inventory.whole"))["mcp_tools"]}
        sell = tools["SellItem"]
        self.assertEqual(sell["input_types"]["quantity"], "Quantity")
        self.assertEqual(
            sell["input_schema"]["properties"]["quantity"]["type"], "number")
        self.assertEqual([e["verb"] for e in sell["effects"]],
                         ["create", "decrement"])

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_generated_js_actually_enforces(self):
        """Run the generated app JS in node with DOM stubs: SellItem
        decrements, oversell and duplicate sku change nothing."""
        page = web_app(load("inventory.whole"))
        script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
        harness = r"""
const store = {};
global.localStorage = {
  getItem: k => (k in store ? store[k] : null),
  setItem: (k, v) => { store[k] = String(v); },
};
const el = () => ({ style: {}, textContent: "", className: "", value: "",
  dataset: {}, addEventListener() {}, querySelectorAll: () => [],
  closest: () => ({ querySelector: () => el() }),
  appendChild() {}, reset() {} });
global.document = {
  getElementById: () => el(),
  querySelectorAll: () => [],
  createElement: () => el(),
  addEventListener() {},
};
global.navigator = { onLine: true };
global.addEventListener = () => {};
"""
        checks = r"""
save("Product", [{_id: "p1", sku: "A1", name: "Rice", price: "500",
                  stock: "10", status: "active"}]);
actor = "Cashier";
runOperation(opByName("SellItem"),
             {product: "p1", quantity: "3", customer: "Ada"});
let stock = records("Product")[0].stock;
if (Number(stock) !== 7) throw new Error("stock after sale: " + stock);
if (records("Order").length !== 1) throw new Error("order not created");
runOperation(opByName("SellItem"),
             {product: "p1", quantity: "99", customer: "Ada"});
stock = records("Product")[0].stock;
if (Number(stock) !== 7) throw new Error("oversell changed stock: " + stock);
if (records("Order").length !== 1) throw new Error("oversell made an order");
actor = "Owner";
runOperation(opByName("AddProduct"),
             {sku: "A1", name: "Other", price: "1", stock: "1"});
if (records("Product").length !== 1)
  throw new Error("duplicate sku was created");
console.log("JS-ENFORCEMENT-OK");
"""
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False) as f:
            f.write(harness + script + checks)
            path = f.name
        try:
            proc = subprocess.run(["node", path], capture_output=True,
                                  text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("JS-ENFORCEMENT-OK", proc.stdout)
        finally:
            os.unlink(path)

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_generated_js_overlap_enforcement(self):
        page = web_app(load("barbershop.whole"))
        script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
        harness = r"""
const store = {};
global.localStorage = {
  getItem: k => (k in store ? store[k] : null),
  setItem: (k, v) => { store[k] = String(v); },
};
const el = () => ({ style: {}, textContent: "", className: "", value: "",
  dataset: {}, addEventListener() {}, querySelectorAll: () => [],
  closest: () => ({ querySelector: () => el() }),
  appendChild() {}, reset() {} });
global.document = {
  getElementById: () => el(),
  querySelectorAll: () => [],
  createElement: () => el(),
  addEventListener() {},
};
global.navigator = { onLine: true };
global.addEventListener = () => {};
"""
        checks = r"""
actor = "Customer";
const book = (slot, barber) => runOperation(opByName("BookHaircut"),
  {barber: barber || "Ada", service: "Cut", slot: slot});
book("10:00-11:00");
book("10:30-11:30");           // overlaps: refused
if (records("Booking").length !== 1)
  throw new Error("overlap double-booked");
book("11:00-12:00");           // adjacent: allowed
book("10:30-11:30", "Ben");    // other barber: allowed
if (records("Booking").length !== 3)
  throw new Error("adjacent/other-barber refused: " +
                  records("Booking").length);
console.log("JS-OVERLAP-OK");
"""
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False) as f:
            f.write(harness + script + checks)
            path = f.name
        try:
            proc = subprocess.run(["node", path], capture_output=True,
                                  text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("JS-OVERLAP-OK", proc.stdout)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
