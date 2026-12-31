"""Whole v0.8 lane 1: primitives, notifications, realtime.

Run: python3 -m unittest tests.test_v08_language
"""
import hashlib
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from whole.primitives import (
    LocalFileStore, PrimitiveError, add_duration, age_on,
    check_enum_exhaustive, check_guards, compare_datetime, days_between,
    enum_exhaustiveness, evaluate_conditional_effects, evaluate_expression,
    expand_recurrence, expand_recurrence_result, format_datetime,
    parse_conditional_effects, parse_datetime, parse_duration,
    parse_enum_spec, parse_guards, parse_recurrence,
    parse_typed_field_spec, retrieve_file_metadata, safe_filename,
    select_applicable_clauses, store_file, subtract_duration,
    validate_conditional_effects, validate_datetime, validate_enum,
    validate_enum_value, validate_expression, validate_file_metadata,
    validate_guards, validate_recurrence,
)
from whole.notifications import (
    ConsentBook, NotificationCenter, NotificationError,
    check_notifications, parse_notification_declaration, render_template,
    template_variables, validate_notification_declaration,
)
from whole.realtime import (
    Broker, RealtimeError, check_subscriptions, format_sse_event,
    format_sse_heartbeat, initial_clock_state, parse_clock_declaration,
    parse_subscription, tick_clock, validate_clock_declaration,
    validate_subscription,
)


class ExpressionTests(unittest.TestCase):
    def test_comparisons_and_logic(self):
        ctx = {"fee_paid": 5000, "fee_due": 5000, "status": "active"}
        self.assertTrue(evaluate_expression(
            "fee_paid >= fee_due and status = active", ctx))
        self.assertFalse(evaluate_expression(
            "fee_paid > fee_due or status != active", ctx))
        self.assertTrue(evaluate_expression(
            "not (fee_paid < fee_due)", ctx))

    def test_arithmetic_precedence_and_parens(self):
        self.assertEqual(evaluate_expression("2 + 3 * 4", {}), 14)
        self.assertEqual(evaluate_expression("(2 + 3) * 4", {}), 20)
        self.assertEqual(evaluate_expression("entered / capacity < 1",
                                             {"entered": 3, "capacity": 4}),
                         True)
        self.assertEqual(evaluate_expression("-x + 10", {"x": 3}), 7)
        self.assertEqual(evaluate_expression("10 % 3", {}), 1)

    def test_dotted_and_nested_context_refs(self):
        ctx = {"input": {"quantity": 2}, "member": {"status": "active"},
               "record": {"stock": 5}}
        self.assertTrue(evaluate_expression(
            "input.quantity <= stock and member.status = 'active'", ctx))

    def test_in_list_and_not_in(self):
        self.assertTrue(evaluate_expression(
            "status in [entered, checked_in]", {"status": "entered"}))
        self.assertTrue(evaluate_expression(
            "status not in [withdrawn, cancelled]", {"status": "entered"}))
        self.assertFalse(evaluate_expression(
            "round in [1, 2, 3]", {"round": 4}))

    def test_numeric_string_coercion_and_bool_distinct(self):
        self.assertTrue(evaluate_expression("amount = 5000",
                                            {"amount": "5000"}))
        self.assertFalse(evaluate_expression("flag = 1", {"flag": True}))
        self.assertTrue(evaluate_expression("flag = true", {"flag": True}))

    def test_iso_string_ordering(self):
        self.assertTrue(evaluate_expression(
            "starts_on >= '2026-12-31'", {"starts_on": "2027-01-01"}))

    def test_unknown_reference_is_structured_error(self):
        with self.assertRaises(PrimitiveError) as caught:
            evaluate_expression("mystery > 1", {})
        self.assertEqual(caught.exception.diagnostic["code"], "W031")
        # literal position is exempt unless strict
        self.assertTrue(evaluate_expression("status = active",
                                            {"status": "active"}))
        with self.assertRaises(PrimitiveError):
            evaluate_expression("status = active", {"status": "active"},
                                strict=True)

    def test_division_by_zero_and_garbage(self):
        with self.assertRaises(PrimitiveError):
            evaluate_expression("1 / capacity > 0", {"capacity": 0})
        with self.assertRaises(PrimitiveError):
            evaluate_expression("fee_paid >>=", {})
        with self.assertRaises(PrimitiveError):
            evaluate_expression("", {})
        with self.assertRaises(PrimitiveError):
            evaluate_expression("__import__('os')", {})

    def test_validate_expression_known_names(self):
        self.assertEqual(validate_expression(
            "fee_paid >= fee_due and status = active",
            known_names=["fee_paid", "fee_due", "status"]), [])
        diags = validate_expression("fee_paid >= mystery",
                                    known_names=["fee_paid"])
        # mystery is in literal position: exempt, matching evaluation
        self.assertEqual(diags, [])
        diags = validate_expression("mystery >= fee_paid",
                                    known_names=["fee_paid"])
        self.assertEqual([d["code"] for d in diags], ["W031"])
        self.assertIn("repair", diags[0])


class ConditionalEffectTests(unittest.TestCase):
    EFFECT = ("create Entry with status entered; "
              "increment Tournament.entered_count by 1 "
              "where tournament_code = tournament_code "
              "when entered_count < capacity; "
              "append member to Tournament.waitlist "
              "unless entered_count < capacity")

    def test_parse_when_unless_and_where(self):
        clauses = parse_conditional_effects(self.EFFECT,
                                            ["Entry", "Tournament"])
        self.assertEqual([c["verb"] for c in clauses],
                         ["create", "increment", "append"])
        self.assertEqual(clauses[0]["initial_status"], "entered")
        self.assertIsNone(clauses[0]["condition_kind"])
        self.assertEqual(clauses[1]["condition_kind"], "when")
        self.assertEqual(clauses[1]["condition"],
                         "entered_count < capacity")
        self.assertEqual(clauses[1]["where_conditions"],
                         [["tournament_code", "tournament_code"]])
        self.assertEqual(clauses[1]["base_clause"],
                         "increment Tournament.entered_count by 1")
        self.assertEqual(clauses[2]["condition_kind"], "unless")

    def test_select_applicable_both_ways(self):
        room = select_applicable_clauses(
            self.EFFECT, {"entered_count": 3, "capacity": 10},
            ["Entry", "Tournament"])
        self.assertEqual([c["verb"] for c in room], ["create", "increment"])
        full = select_applicable_clauses(
            self.EFFECT, {"entered_count": 10, "capacity": 10},
            ["Entry", "Tournament"])
        self.assertEqual([c["verb"] for c in full], ["create", "append"])

    def test_unevaluable_condition_skips_with_diagnostic(self):
        result = evaluate_conditional_effects(
            "create Entry when mystery > 1; create Rating", {})
        self.assertEqual([c["entity"] for c in result["applicable"]],
                         ["Rating"])
        self.assertEqual(len(result["skipped"]), 1)
        self.assertEqual(result["diagnostics"][0]["code"], "W031")

    def test_reversed_when_where_order(self):
        clauses = parse_conditional_effects(
            "decrement Item.stock by quantity when quantity > 0 "
            "where sku = sku", ["Item"])
        self.assertEqual(clauses[0]["condition"], "quantity > 0")
        self.assertEqual(clauses[0]["where_conditions"], [["sku", "sku"]])
        self.assertEqual(clauses[0]["verb"], "decrement")

    def test_malformed_condition_never_dropped(self):
        with self.assertRaises(PrimitiveError):
            parse_conditional_effects("create Entry when >>", ["Entry"])
        diags = validate_conditional_effects(
            "create Entry when mystery > 1", known_names=["quantity"])
        self.assertEqual([d["code"] for d in diags], ["W031"])

    def test_unconditional_legacy_effect_unchanged(self):
        clauses = parse_conditional_effects(
            "create Order with status placed; "
            "decrement Product.stock by quantity", ["Order", "Product"])
        self.assertTrue(all(c["condition"] is None for c in clauses))
        self.assertEqual(len(select_applicable_clauses(
            "create Order; decrement Product.stock by quantity", {})),
            2)


class GuardTests(unittest.TestCase):
    OP = {"id": "operation:EnterTournament", "kind": "operation",
          "name": "EnterTournament", "line": 1,
          "fields": {"guard": ["fee_paid >= fee_due",
                               "member_status = active"],
                     "failure": "FeeOutstanding: pay the balance first"}}

    def test_parse_guards_from_operation_node(self):
        guards = parse_guards(self.OP)
        self.assertEqual([g["expression"] for g in guards],
                         ["fee_paid >= fee_due", "member_status = active"])
        self.assertEqual(parse_guards({"fields": {}}), [])

    def test_guard_pass(self):
        result = check_guards(self.OP, {"fee_paid": 100, "fee_due": 100,
                                        "member_status": "active"})
        self.assertTrue(result["ok"])
        self.assertIsNone(result["refusal"])
        self.assertEqual([g["holds"] for g in result["guards"]],
                         [True, True])

    def test_guard_failure_is_structured_refusal(self):
        result = check_guards(self.OP, {"fee_paid": 50, "fee_due": 100,
                                        "member_status": "active"})
        self.assertFalse(result["ok"])
        refusal = result["refusal"]
        self.assertEqual(refusal["kind"], "guard_refusal")
        self.assertEqual(refusal["code"], "W031")
        self.assertEqual(refusal["guard"], "fee_paid >= fee_due")
        self.assertEqual(refusal["failure"],
                         "FeeOutstanding: pay the balance first")

    def test_guard_error_also_refuses(self):
        result = check_guards("mystery > 1", {})
        self.assertFalse(result["ok"])
        self.assertEqual(result["refusal"]["kind"], "guard_error")

    def test_validate_guards(self):
        self.assertEqual(validate_guards(
            self.OP, known_names=["fee_paid", "fee_due", "member_status"]),
            [])
        diags = validate_guards("mystery > 1", known_names=["quantity"])
        self.assertEqual([d["code"] for d in diags], ["W031"])


class EnumTests(unittest.TestCase):
    def test_parse_enum_spec(self):
        spec = parse_enum_spec("Enum[junior, senior, open]")
        self.assertEqual(spec["values"], ["junior", "senior", "open"])
        self.assertIsNone(parse_enum_spec("Text"))
        for bad in ("Enum[]", "Enum[a, a]", "Enum[not a token]", "Enum"):
            with self.assertRaises(PrimitiveError, msg=bad):
                parse_enum_spec(bad)

    def test_parse_typed_field_spec(self):
        spec = parse_typed_field_spec("section: Enum[junior, senior] required")
        self.assertEqual(spec["name"], "section")
        self.assertEqual(spec["enum_values"], ["junior", "senior"])
        self.assertEqual(spec["modifiers"], ["required"])
        self.assertFalse(spec["optional"])
        spec = parse_typed_field_spec("result: Enum[win,draw,loss] optional")
        self.assertTrue(spec["optional"])
        spec = parse_typed_field_spec("scoresheet: File optional")
        self.assertEqual(spec["type"], "File")
        self.assertIsNone(spec["enum_values"])
        spec = parse_typed_field_spec("sku: Text unique")
        self.assertEqual((spec["type"], spec["modifiers"]),
                         ("Text", ["unique"]))
        spec = parse_typed_field_spec("tags: List<Enum[a, b]>")
        self.assertEqual(spec["enum_values"], ["a", "b"])

    def test_validate_enum_value(self):
        self.assertEqual(validate_enum_value("Enum[win, draw]", "win"),
                         (True, "win", ""))
        ok, _, message = validate_enum_value(["win", "draw"], "loss")
        self.assertFalse(ok)
        self.assertIn("win", message)
        result = validate_enum(["win", "draw"], "loss", field="result")
        self.assertFalse(result["ok"])
        self.assertEqual(result["diagnostics"][0]["code"], "W032")

    def test_exhaustive_handling(self):
        values = ["win", "draw", "loss"]
        self.assertEqual(check_enum_exhaustive(
            values, ["win", "draw", "loss"]), [])
        self.assertEqual(check_enum_exhaustive(
            values, {"win": 1, "draw": 0.5, "loss": 0}), [])
        result = enum_exhaustiveness(values, ["win: publish", "won"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["missing"], ["draw", "loss"])
        self.assertEqual(result["unknown"], ["won"])
        self.assertEqual({d["code"] for d in result["diagnostics"]},
                         {"W032"})
        dup = enum_exhaustiveness(values, ["win", "win", "draw", "loss"])
        self.assertEqual(dup["duplicates"], ["win"])


class DateTimeTests(unittest.TestCase):
    def test_parse_and_format(self):
        self.assertEqual(format_datetime("2026-12-31T09:00:00Z"),
                         "2026-12-31T09:00:00Z")
        self.assertEqual(format_datetime("2026-12-31T10:00:00+01:00"),
                         "2026-12-31T09:00:00Z")
        self.assertEqual(format_datetime("2026-12-31"),
                         "2026-12-31T00:00:00Z")
        self.assertEqual(parse_datetime("2026-12-31 09:30").hour, 9)
        self.assertEqual(parse_datetime(date(2026, 1, 2)).tzinfo,
                         timezone.utc)

    def test_validate_datetime_structured(self):
        self.assertTrue(validate_datetime("2026-12-31T09:00:00Z")["ok"])
        bad = validate_datetime("next Tuesday", field="starts_at")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["diagnostics"][0]["code"], "W033")
        self.assertIn("starts_at", bad["diagnostics"][0]["message"])
        with self.assertRaises(PrimitiveError):
            parse_datetime("2026-13-40T99:00:00Z")

    def test_duration_forms(self):
        self.assertEqual(parse_duration("14d"), timedelta(days=14))
        self.assertEqual(parse_duration("2d 3h 30m"),
                         timedelta(days=2, hours=3, minutes=30))
        self.assertEqual(parse_duration("14 days"), timedelta(days=14))
        self.assertEqual(parse_duration("P14D"), timedelta(days=14))
        self.assertEqual(parse_duration("PT2H30M"),
                         timedelta(hours=2, minutes=30))
        self.assertEqual(parse_duration("-3 hours"), timedelta(hours=-3))
        self.assertEqual(parse_duration({"days": 1, "minutes": 5}),
                         timedelta(days=1, minutes=5))
        self.assertEqual(parse_duration(days=1, hours=2),
                         timedelta(days=1, hours=2))
        with self.assertRaises(PrimitiveError):
            parse_duration("a while")

    def test_add_subtract_days_hours_minutes(self):
        start = "2026-12-31T09:00:00Z"
        self.assertEqual(format_datetime(add_duration(start, "14d")),
                         "2027-01-14T09:00:00Z")
        self.assertEqual(format_datetime(add_duration(start, hours=2,
                                                      minutes=30)),
                         "2026-12-31T11:30:00Z")
        self.assertEqual(format_datetime(subtract_duration(start, "1d")),
                         "2026-12-30T09:00:00Z")

    def test_days_between_and_compare(self):
        self.assertEqual(days_between("2026-12-25", "2027-01-01"), 7)
        self.assertEqual(days_between("2027-01-01", "2026-12-25"), -7)
        self.assertEqual(days_between("2026-12-31T09:00:00Z",
                                      "2027-01-02T08:00:00Z"), 1)
        self.assertEqual(compare_datetime("2026-12-31T10:00:00+01:00",
                                          "2026-12-31T09:00:00Z"), 0)
        self.assertEqual(compare_datetime("2026-01-01", "2027-01-01"), -1)
        self.assertEqual(compare_datetime("2027-01-01", "2026-01-01"), 1)

    def test_age_on(self):
        self.assertEqual(age_on("2010-06-15", "2026-06-14"), 15)
        self.assertEqual(age_on("2010-06-15", "2026-06-15"), 16)
        self.assertEqual(age_on("2000-02-29", "2027-02-28"), 26)
        self.assertEqual(age_on("2000-02-29", "2027-03-01"), 27)
        with self.assertRaises(PrimitiveError):
            age_on("2027-01-01", "2026-01-01")


class RecurrenceTests(unittest.TestCase):
    def test_parse_forms(self):
        self.assertEqual(parse_recurrence("daily")["kind"], "daily")
        weekly = parse_recurrence("weekly:Mon,Wed")
        self.assertEqual(weekly["weekdays"], [0, 2])
        self.assertEqual(parse_recurrence("weekly:2:Mon")["interval"], 2)
        self.assertEqual(parse_recurrence("monthly:15")["month_day"], 15)
        self.assertEqual(parse_recurrence("monthly:last")["month_day"],
                         "last")
        every = parse_recurrence("every:2w")
        self.assertEqual((every["kind"], every["interval"], every["unit"]),
                         ("every", 2, "w"))
        with self.assertRaises(PrimitiveError):
            parse_recurrence("fortnightly-ish")
        with self.assertRaises(PrimitiveError):
            parse_recurrence("weekly:Funday")
        self.assertFalse(validate_recurrence("weekly:Funday")["ok"])
        self.assertEqual(validate_recurrence("weekly:Funday")
                         ["diagnostics"][0]["code"], "W034")

    def test_daily_and_every_n_days(self):
        self.assertEqual(
            expand_recurrence("daily", "2026-12-30", "2027-01-02"),
            [date(2026, 12, 30), date(2026, 12, 31),
             date(2027, 1, 1), date(2027, 1, 2)])
        self.assertEqual(
            expand_recurrence("every:3d", "2027-01-01", "2027-01-10"),
            [date(2027, 1, 1), date(2027, 1, 4),
             date(2027, 1, 7), date(2027, 1, 10)])

    def test_weekly_with_exceptions(self):
        # 2026-12-28 is a Monday; 2026-12-30 (Wed) is excepted.
        days = expand_recurrence("weekly:Mon,Wed", "2026-12-28",
                                 "2027-01-13", exceptions=["2026-12-30"])
        self.assertEqual(days, [date(2026, 12, 28), date(2027, 1, 4),
                                date(2027, 1, 6), date(2027, 1, 11),
                                date(2027, 1, 13)])
        days = expand_recurrence(
            "weekly:Mon; except 2027-01-04", "2026-12-28", "2027-01-11")
        self.assertEqual(days, [date(2026, 12, 28), date(2027, 1, 11)])

    def test_biweekly_and_every_two_weeks(self):
        self.assertEqual(
            expand_recurrence("every:2w", "2026-12-30", "2027-02-10"),
            [date(2026, 12, 30), date(2027, 1, 13),
             date(2027, 1, 27), date(2027, 2, 10)])

    def test_monthly_clamp_and_last(self):
        self.assertEqual(
            expand_recurrence("monthly:31", "2027-01-01", "2027-04-30"),
            [date(2027, 1, 31), date(2027, 2, 28),
             date(2027, 3, 31), date(2027, 4, 30)])
        self.assertEqual(
            expand_recurrence("monthly:last", "2027-01-15", "2027-03-31"),
            [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31)])
        self.assertEqual(
            expand_recurrence("monthly:15", "2027-01-20", "2027-03-20"),
            [date(2027, 2, 15), date(2027, 3, 15)])

    def test_datetime_start_preserves_time_and_cap(self):
        start = datetime(2027, 1, 1, 18, 30, tzinfo=timezone.utc)
        days = expand_recurrence("weekly:Fri", start, "2027-01-31")
        self.assertTrue(all(isinstance(d, datetime) and d.hour == 18
                            for d in days))
        with self.assertRaises(PrimitiveError) as caught:
            expand_recurrence("daily", "2027-01-01", "2027-12-31", cap=10)
        self.assertEqual(caught.exception.diagnostic["code"], "W034")
        result = expand_recurrence_result("daily", "2027-01-01",
                                          "2027-12-31", cap=10)
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["occurrences"]), 10)

    def test_reversed_window(self):
        with self.assertRaises(PrimitiveError):
            expand_recurrence("daily", "2027-02-01", "2027-01-01")


class FileTests(unittest.TestCase):
    POLICY = {"max_size_bytes": 1024,
              "allowed_mime_types": ["application/pdf", "image/*"],
              "allowed_extensions": ["pdf", "png", "jpg"]}

    def test_validate_metadata_ok_and_normalised(self):
        result = validate_file_metadata(
            {"name": "scoresheet.pdf", "size": 512,
             "mime_type": "application/pdf"}, self.POLICY)
        self.assertTrue(result["ok"])
        self.assertEqual(result["metadata"]["extension"], "pdf")
        result = validate_file_metadata(
            {"name": "board.png", "size": 10, "mime_type": "image/png"},
            self.POLICY)
        self.assertTrue(result["ok"])

    def test_validate_metadata_violations(self):
        cases = [
            {"name": "../etc/passwd", "size": 10,
             "mime_type": "application/pdf"},
            {"name": "big.pdf", "size": 99999,
             "mime_type": "application/pdf"},
            {"name": "evil.exe", "size": 10,
             "mime_type": "application/x-msdownload"},
            {"name": "no-size.pdf", "mime_type": "application/pdf"},
            {"name": "bad.pdf", "size": 10, "mime_type": "not a mime"},
            {"name": "", "size": 10, "mime_type": "application/pdf"},
        ]
        for meta in cases:
            result = validate_file_metadata(meta, self.POLICY)
            self.assertFalse(result["ok"], meta)
            self.assertEqual(result["diagnostics"][0]["code"], "W035")

    def test_safe_filename(self):
        self.assertEqual(safe_filename("a/b/../c d.pdf"), "c_d.pdf")
        self.assertEqual(safe_filename("..\\..\\evil.exe"), "evil.exe")
        self.assertEqual(safe_filename(""), "file")
        self.assertEqual(safe_filename("..."), "file")

    def test_content_addressed_store_round_trip_and_dedup(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalFileStore(root, policy=self.POLICY)
            data = b"%PDF-fake-scoresheet"
            record = store.put(data, "scoresheet.pdf",
                               mime_type="application/pdf")
            self.assertEqual(record["sha256"],
                             hashlib.sha256(data).hexdigest())
            self.assertEqual(record["size"], len(data))
            self.assertFalse(record["deduplicated"])
            self.assertTrue(os.path.exists(
                os.path.join(root, record["path"])))
            self.assertEqual(store.read_bytes(record["id"]), data)
            meta = store.retrieve_metadata(record["id"])
            self.assertEqual(meta["name"], "scoresheet.pdf")
            self.assertEqual(meta["mime_type"], "application/pdf")
            again = store.put(data, "copy.pdf",
                              mime_type="application/pdf")
            self.assertTrue(again["deduplicated"])
            self.assertEqual(again["id"], record["id"])
            self.assertIsNone(store.retrieve_metadata("0" * 64))
            self.assertIsNone(store.read_bytes("0" * 64))

    def test_store_refuses_policy_violation_and_traversal_id(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalFileStore(root, policy=self.POLICY)
            with self.assertRaises(PrimitiveError):
                store.put(b"x" * 2048, "big.pdf",
                          mime_type="application/pdf")
            with self.assertRaises(PrimitiveError):
                store.put(b"data", "../evil.pdf",
                          mime_type="application/pdf")
            with self.assertRaises(PrimitiveError):
                store.retrieve_metadata("../../etc/passwd")
            self.assertEqual(os.listdir(root), [])

    def test_functional_wrappers(self):
        with tempfile.TemporaryDirectory() as root:
            record = store_file(root, "hello", "note.txt")
            meta = retrieve_file_metadata(root, record["id"])
            self.assertEqual(meta["name"], "note.txt")
            self.assertEqual(meta["size"], 5)


class NotificationTemplateTests(unittest.TestCase):
    def test_render_and_variables(self):
        self.assertEqual(
            render_template("Hi {full_name}, fee {amount:.2f} for "
                            "{tournament.name} {{ok}}",
                            {"full_name": "Ada", "amount": 5000,
                             "tournament": {"name": "Club Night"}}),
            "Hi Ada, fee 5000.00 for Club Night {ok}")
        self.assertEqual(template_variables("Hi {a} {b.c} {a} {{x}}"),
                         ["a", "b.c"])

    def test_missing_variable_is_error_naming_all(self):
        with self.assertRaises(NotificationError) as caught:
            render_template("Hi {name}, see {venue}", {"name": "Ada"})
        self.assertEqual(caught.exception.diagnostic["code"], "W036")
        self.assertIn("venue", str(caught.exception))


class ConsentTests(unittest.TestCase):
    def test_default_deny_and_per_channel_grants(self):
        book = ConsentBook({"p1": {"email": True, "sms": False}})
        self.assertTrue(book.has_consent("p1", "email"))
        self.assertFalse(book.has_consent("p1", "sms"))
        self.assertFalse(book.has_consent("p1", "push"))
        self.assertFalse(book.has_consent("nobody", "in_app"))
        book.grant("p1", ["sms", "in_app"])
        self.assertTrue(book.has_consent("p1", "sms"))
        book.revoke("p1", "email")
        self.assertFalse(book.has_consent("p1", "email"))
        book.revoke("p1")
        self.assertFalse(book.has_consent("p1", "sms"))

    def test_recipient_carried_consent(self):
        book = ConsentBook()
        self.assertTrue(book.has_consent(
            {"id": "p1", "consent": {"email": True}}, "email"))
        self.assertTrue(book.has_consent(
            {"id": "p1", "channels": ["in_app"]}, "in_app"))
        self.assertFalse(book.has_consent(
            {"id": "p1", "channels": ["in_app"]}, "email"))

    def test_unknown_channel_rejected(self):
        with self.assertRaises(NotificationError):
            ConsentBook().grant("p1", "carrier_pigeon")


class NotificationDeliveryTests(unittest.TestCase):
    def centre(self, **kwargs):
        kwargs.setdefault("consent", {"p1": {"email": True,
                                             "in_app": True}})
        return NotificationCenter(**kwargs)

    def test_send_happy_path_ledger_and_audit(self):
        centre = self.centre()
        delivery = centre.send(
            {"id": "p1", "email": "ada@example.com"}, "email",
            template="Hi {name}, entry confirmed.",
            variables={"name": "Ada"}, subject="Entry confirmed")
        self.assertEqual(delivery["status"], "sent")
        self.assertEqual(delivery["body"], "Hi Ada, entry confirmed.")
        self.assertEqual(delivery["attempts"], 1)
        self.assertEqual(delivery["retry_count"], 0)
        self.assertEqual([a["event"] for a in delivery["audit"]],
                         ["queued", "sent"])
        self.assertEqual(centre.counts(),
                         {"queued": 0, "sent": 1, "failed": 0, "total": 1})
        self.assertEqual(len(centre.ledger(status="sent")), 1)
        self.assertEqual(len(centre.audit_log()), 2)

    def test_enqueue_then_deliver_and_idempotent_resend(self):
        centre = self.centre()
        queued = centre.enqueue("p1", "in_app", body="Pairings are up")
        self.assertEqual(queued["status"], "queued")
        sent = centre.deliver(queued["id"])
        self.assertEqual(sent["status"], "sent")
        again = centre.deliver(queued["id"])
        self.assertEqual(again["attempts"], 1)

    def test_consent_denied_never_sent(self):
        centre = self.centre()
        delivery = centre.send({"id": "p2", "email": "bo@example.com"},
                               "email", body="Hi")
        self.assertEqual(delivery["status"], "failed")
        self.assertEqual(delivery["reason"], "consent_denied")
        self.assertEqual([a["event"] for a in delivery["audit"]],
                         ["queued", "consent_denied"])

    def test_revocation_between_enqueue_and_deliver_blocks(self):
        centre = self.centre()
        queued = centre.enqueue({"id": "p1", "email": "ada@example.com"},
                                "email", body="Hi")
        centre.consent.revoke("p1", "email")
        delivery = centre.deliver(queued["id"])
        self.assertEqual(delivery["reason"], "consent_denied")

    def test_missing_variable_queues_nothing(self):
        centre = self.centre()
        with self.assertRaises(NotificationError):
            centre.send("p1", "in_app", template="Hi {name}")
        self.assertEqual(centre.counts()["total"], 0)

    def test_bad_address_and_unknown_channel(self):
        centre = NotificationCenter(consent={"p1": {"email": True}})
        delivery = centre.send({"id": "p1", "email": "not-an-email"},
                               "email", body="Hi")
        self.assertEqual(delivery["reason"], "bad_address")
        with self.assertRaises(NotificationError):
            centre.send("p1", "carrier_pigeon", body="Hi")

    def test_retry_lifecycle_and_exhaustion(self):
        attempts = {"n": 0}

        def flaky(_delivery):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise RuntimeError("provider down")
            return True

        centre = self.centre(sender=flaky, max_retries=3)
        delivery = centre.send("p1", "in_app", body="Hi")
        self.assertEqual(delivery["status"], "failed")
        self.assertEqual(delivery["reason"], "sender_error")
        delivery = centre.retry(delivery["id"])
        self.assertEqual((delivery["status"], delivery["retry_count"]),
                         ("failed", 1))
        delivery = centre.retry(delivery["id"])
        self.assertEqual((delivery["status"], delivery["attempts"],
                          delivery["retry_count"]), ("sent", 3, 2))

        centre = self.centre(sender=lambda d: False, max_retries=1)
        delivery = centre.send("p1", "in_app", body="Hi")
        delivery = centre.retry(delivery["id"])
        self.assertEqual(delivery["attempts"], 2)
        delivery = centre.retry(delivery["id"])
        self.assertEqual(delivery["attempts"], 2)  # budget exhausted
        self.assertEqual(delivery["status"], "failed")
        self.assertEqual(delivery["audit"][-1]["event"], "retry_exhausted")

    def test_declared_templates_and_idempotency(self):
        centre = self.centre(templates={
            "EntryConfirmed": {"channel": "email",
                               "subject": "Entry: {tournament}",
                               "body": "Hi {name}"}})
        first = centre.send({"id": "p1", "email": "ada@example.com"},
                            template="EntryConfirmed",
                            variables={"name": "Ada", "tournament": "Club"},
                            idempotency_key="entry-1")
        second = centre.send({"id": "p1", "email": "ada@example.com"},
                             template="EntryConfirmed",
                             variables={"name": "Ada", "tournament": "Club"},
                             idempotency_key="entry-1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["subject"], "Entry: Club")
        self.assertEqual(centre.counts()["total"], 1)


class NotificationDeclarationTests(unittest.TestCase):
    NODE = {"id": "notification:EntryConfirmed", "kind": "notification",
            "name": "EntryConfirmed", "line": 3,
            "fields": {"channel": "email", "actor": "Player",
                       "template": "Hi {full_name}",
                       "subject": "Entry confirmed",
                       "consent": "opted in at registration",
                       "operation": "EnterTournament"}}

    def test_parse_and_validate_clean(self):
        spec = parse_notification_declaration(self.NODE)
        self.assertEqual(spec["channel"], "email")
        self.assertEqual(spec["variables"], ["full_name"])
        self.assertEqual(validate_notification_declaration(
            self.NODE, known_actors={"Player"},
            known_operations={"EnterTournament"},
            known_variables={"full_name"}), [])

    def test_validate_problems(self):
        bad = {"name": "Bad", "fields": {"channel": "pigeon",
                                         "actor": "Ghost"}}
        diags = validate_notification_declaration(
            bad, known_actors={"Player"})
        self.assertTrue(diags)
        self.assertEqual({d["code"] for d in diags}, {"W036"})
        no_consent = {"name": "Promo", "fields": {
            "channel": "sms", "template": "Sale!"}}
        messages = " ".join(d["message"] for d in
                            validate_notification_declaration(no_consent))
        self.assertIn("consent", messages)

    def test_check_notifications_from_graph(self):
        graph = {"nodes": [
            {"id": "actor:Player", "kind": "actor", "name": "Player",
             "fields": {}},
            {"id": "operation:EnterTournament", "kind": "operation",
             "name": "EnterTournament", "fields": {}},
            self.NODE]}
        self.assertEqual(check_notifications(graph), [])


class SubscriptionTests(unittest.TestCase):
    NODE = {"id": "subscription:StandingsLive", "kind": "subscription",
            "name": "StandingsLive", "line": 5,
            "fields": {"channel": "standings", "entity": "Match",
                       "events": ["created", "confirmed"],
                       "actor": "Spectator",
                       "empty": "no confirmed results yet"}}

    def test_parse_forms(self):
        spec = parse_subscription(self.NODE)
        self.assertEqual((spec["channel"], spec["entity"], spec["events"]),
                         ("standings", "Match", ["created", "confirmed"]))
        spec = parse_subscription("standings: Match.confirmed, Match.disputed")
        self.assertEqual((spec["channel"], spec["entity"], spec["events"]),
                         ("standings", "Match", ["confirmed", "disputed"]))
        spec = parse_subscription(
            "channel: standings entity: Match events: [created, confirmed] "
            "actor: Spectator")
        self.assertEqual(spec["actor"], "Spectator")
        self.assertEqual(spec["events"], ["created", "confirmed"])

    def test_validate_clean_and_problems(self):
        self.assertEqual(validate_subscription(
            self.NODE, known_entities={"Match"},
            known_actors={"Spectator"},
            lifecycle_states={"confirmed", "disputed"}), [])
        bad = {"name": "Bad", "fields": {"channel": "Not A Slug",
                                         "entity": "Ghost",
                                         "events": ["exploded"],
                                         "actor": "Nobody"}}
        diags = validate_subscription(
            bad, known_entities={"Match"}, known_actors={"Spectator"},
            known_operations={"ConfirmResult"},
            lifecycle_states={"confirmed"})
        self.assertGreaterEqual(len(diags), 4)
        self.assertEqual({d["code"] for d in diags}, {"W037"})

    def test_check_subscriptions_from_graph(self):
        graph = {"nodes": [
            {"id": "actor:Spectator", "kind": "actor", "name": "Spectator",
             "fields": {}},
            {"id": "entity:Match", "kind": "entity", "name": "Match",
             "fields": {"lifecycle": ["paired", "confirmed"]}},
            self.NODE]}
        self.assertEqual(check_subscriptions(graph), [])


class BrokerTests(unittest.TestCase):
    def test_publish_subscribe_filtering(self):
        broker = Broker()
        broker.subscribe("standings", subscriber_id="all")
        broker.subscribe("standings", subscriber_id="confirmed-only",
                         entity="Match", events=["confirmed"])
        broker.subscribe("lessons", subscriber_id="lessons")
        result = broker.publish("standings", "confirmed", {"board": 1},
                                entity="Match", operation="ConfirmResult")
        self.assertEqual(sorted(result["delivered_to"]),
                         ["all", "confirmed-only"])
        broker.publish("standings", "created", {"board": 2}, entity="Match")
        self.assertEqual(len(broker.poll("all")), 2)
        events = broker.poll("confirmed-only")
        self.assertEqual([e["type"] for e in events], ["confirmed"])
        self.assertEqual(events[0]["payload"], {"board": 1})
        self.assertEqual(broker.poll("lessons"), [])
        self.assertEqual(broker.poll("all"), [])  # drained

    def test_operation_name_event_filter_and_wildcard(self):
        broker = Broker()
        broker.subscribe("*", subscriber_id="firehose")
        broker.subscribe("standings", subscriber_id="by-op",
                         events=["ConfirmResult"])
        broker.publish("standings", "confirmed", {}, entity="Match",
                       operation="ConfirmResult")
        broker.publish("other", "created", {})
        self.assertEqual(len(broker.peek("firehose")), 2)
        self.assertEqual(len(broker.peek("by-op")), 1)

    def test_bounded_queue_drop_oldest_counted(self):
        broker = Broker()
        broker.subscribe("standings", subscriber_id="slow", max_queue=2)
        for i in range(4):
            result = broker.publish("standings", "updated", {"n": i})
        self.assertEqual(result["dropped"], ["slow"])
        events = broker.poll("slow")
        self.assertEqual([e["payload"]["n"] for e in events], [2, 3])
        self.assertEqual(broker.subscribers()[0]["dropped"], 2)

    def test_unsubscribe_and_errors(self):
        broker = Broker()
        broker.subscribe("standings", subscriber_id="s1")
        self.assertTrue(broker.unsubscribe("s1"))
        self.assertFalse(broker.unsubscribe("s1"))
        with self.assertRaises(RealtimeError):
            broker.poll("s1")
        with self.assertRaises(RealtimeError):
            broker.publish("Not A Slug", "created", {})
        with self.assertRaises(RealtimeError):
            broker.subscribe("Not A Slug")


class SseTests(unittest.TestCase):
    def test_format_broker_event(self):
        frame = format_sse_event(
            {"id": 7, "channel": "standings", "type": "confirmed",
             "entity": "Match", "operation": "ConfirmResult",
             "payload": {"board": 1}, "published_at": "seq-7"})
        self.assertTrue(frame.startswith("id: 7\nevent: confirmed\n"))
        self.assertTrue(frame.endswith("\n\n"))
        self.assertIn('"board": 1', frame)

    def test_format_plain_and_multiline_and_retry(self):
        frame = format_sse_event("line one\nline two",
                                 event_name="note", retry_ms=3000)
        self.assertEqual(frame, "event: note\nretry: 3000\n"
                                "data: line one\ndata: line two\n\n")
        self.assertEqual(format_sse_heartbeat(), ": heartbeat\n\n")


class ClockTests(unittest.TestCase):
    SPEC = {"name": "RoundClock", "fields": {
        "duration": "10m", "increment": "5s", "expiry": "FlagFall",
        "warning_at": "60s"}}

    def test_parse_forms(self):
        spec = parse_clock_declaration(self.SPEC)
        self.assertEqual(spec["duration_seconds"], 600)
        self.assertEqual(spec["increment_seconds"], 5)
        self.assertEqual(spec["expiry_operation"], "FlagFall")
        spec = parse_clock_declaration(
            "duration: 10:00 increment: 5s expiry: FlagFall")
        self.assertEqual(spec["duration_seconds"], 600)
        spec = parse_clock_declaration({"duration": 90, "expiry": "Timeout"})
        self.assertEqual(spec["duration_seconds"], 90)
        self.assertEqual(spec["increment_seconds"], 0)

    def test_validate_clean_and_problems(self):
        self.assertEqual(validate_clock_declaration(
            self.SPEC, known_operations={"FlagFall"}), [])
        diags = validate_clock_declaration(
            {"name": "Bad", "fields": {"duration": "0s",
                                       "increment": "-5s"}})
        self.assertEqual({d["code"] for d in diags}, {"W037"})
        self.assertGreaterEqual(len(diags), 2)
        diags = validate_clock_declaration(
            self.SPEC, known_operations={"SomethingElse"})
        self.assertEqual(len(diags), 1)
        self.assertIn("FlagFall", diags[0]["message"])

    def test_tick_deducts_and_adds_increment(self):
        state = initial_clock_state(self.SPEC)
        self.assertEqual(state["remaining_seconds"], 600)
        state = tick_clock(self.SPEC, state, elapsed_seconds=30, moves=1)
        self.assertEqual(state["remaining_seconds"], 575)
        self.assertEqual((state["elapsed_seconds"], state["moves"]),
                         (30, 1))
        self.assertFalse(state["expired"])
        # input state untouched (pure)
        fresh = initial_clock_state(self.SPEC)
        tick_clock(self.SPEC, fresh, elapsed_seconds=30, moves=1)
        self.assertEqual(fresh["remaining_seconds"], 600)

    def test_expiry_fires_once_with_operation(self):
        state = tick_clock(self.SPEC, None, elapsed_seconds=700, moves=0)
        self.assertTrue(state["expired"])
        self.assertTrue(state["just_expired"])
        self.assertEqual(state["expiry_operation"], "FlagFall")
        self.assertEqual(state["remaining_seconds"], 0)
        state = tick_clock(self.SPEC, state, elapsed_seconds=10, moves=1)
        self.assertTrue(state["expired"])
        self.assertFalse(state["just_expired"])
        self.assertIsNone(state["expiry_operation"])

    def test_warning_and_cap_and_negative_tick(self):
        state = tick_clock(self.SPEC, None, elapsed_seconds=545, moves=0)
        self.assertEqual(state["remaining_seconds"], 55)
        self.assertTrue(state["warning"])
        capped = {"duration": "60s", "increment": "30s",
                  "expiry": "Timeout", "cap_at_duration": True}
        state = tick_clock(capped, None, elapsed_seconds=0, moves=2)
        self.assertEqual(state["remaining_seconds"], 60)
        uncapped = tick_clock({"duration": "60s", "increment": "30s",
                               "expiry": "Timeout"},
                              None, elapsed_seconds=0, moves=2)
        self.assertEqual(uncapped["remaining_seconds"], 120)
        with self.assertRaises(RealtimeError):
            tick_clock(self.SPEC, None, elapsed_seconds=-1)


if __name__ == "__main__":
    unittest.main()
