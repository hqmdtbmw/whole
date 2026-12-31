"""Whole v0.9 lane 5: Crownry second real-product proof + ecosystem.

examples/crownry.whole is a fresh barber-training operations graph
authored only as Whole scope. Two verified registry modules are
extracted from it (curriculum, mentorship), and registry/demo3.whole
composes them with booking + payments. This test pins the full
contract: check (0 errors, only the three declared open-unknown
warnings), simulate (all pass), CLI build into a temp dir, visual
anti-slop 0, canonical formatting, module provenance/evidence, and
the four-module composition. Honest numbers and language gaps live
in benchmark/CROWNRY-GAPS.md.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import registry
from whole.checker import check, errors
from whole.formatter import format_source, is_formatted
from whole.generator import manifests, web_app
from whole.native import generate_native
from whole.parser import by_kind, parse
from whole.registry import (RegistryError, expand_file, expand_use,
                            list_modules, load_module, verify_module)
from whole.simulator import simulate
from whole.visual import verify_visual

ROOT = os.path.join(os.path.dirname(__file__), "..")
REGISTRY = os.path.join(ROOT, "registry")
PATH = os.path.join(ROOT, "examples", "crownry.whole")
with open(PATH, encoding="utf-8") as _f:
    SOURCE = _f.read()
GRAPH = parse(SOURCE)

EXPECTED_WARNINGS = [
    ("W007", "unknown:PaymentProvider"),
    ("W007", "unknown:CertificateAccreditation"),
    ("W007", "unknown:PlacementStipend"),
]

EXPECTED_MODULES = {
    "curriculum": {
        "provides": {
            "budgets": ["RegisterLatency"],
            "entities": ["AttendanceRecord", "CurriculumModule",
                         "ModuleProgress", "TrainingSession"],
            "logics": ["ReadinessRule"],
            "operations": ["CancelSession", "CompleteSession",
                           "CreateCurriculumModule", "MarkAttendance",
                           "PublishCurriculumModule",
                           "RecordLessonProgress", "ScheduleSession",
                           "StartModuleProgress"],
            "policies": ["ProgressIntegrity"],
            "workflows": ["RegisterClose"],
        },
        "requires": {"actors": ["Instructor", "Trainee"]},
        "simulator": {"passed": 41, "total": 41},
    },
    "mentorship": {
        "provides": {
            "consents": ["EvidencePhotoConsent",
                         "PlacementSharingConsent"],
            "entities": ["MentorPairing", "Placement",
                         "PracticalAssessment"],
            "logics": ["PlacementMatchingRule"],
            "operations": ["AcceptPlacement", "AppealAssessment",
                           "CompletePlacement", "EndMentorship",
                           "LogPlacementHours", "OfferPlacement",
                           "PairMentor", "PassAssessment",
                           "RecordMentorSession", "RequireRetry",
                           "ResolveAppeal", "ScheduleAssessment",
                           "StartPlacement"],
            "policies": ["AssessmentIntegrity", "PlacementConduct"],
            "workflows": ["AssessmentAppeal", "PlacementMatching"],
        },
        "requires": {"actors": ["Admin", "Instructor", "Mentor",
                                "Trainee"]},
        "simulator": {"passed": 52, "total": 52},
    },
}


def scenario(results, name):
    matches = [r for r in results if r["scenario"] == name]
    assert len(matches) == 1, (name, [r["scenario"] for r in results])
    return matches[0]


class TestCrownryGraph(unittest.TestCase):
    def test_shape_is_a_whole_product(self):
        kinds = Counter(n["kind"] for n in GRAPH["nodes"])
        self.assertEqual(len(GRAPH["nodes"]), 106)
        self.assertEqual(kinds["actor"], 8)
        self.assertEqual(kinds["entity"], 16)
        self.assertEqual(kinds["operation"], 39)
        self.assertEqual(kinds["journey"], 7)
        self.assertEqual(kinds["surface"], 5)
        self.assertEqual(kinds["policy"], 5)
        self.assertEqual(kinds["consent"], 4)
        self.assertEqual(kinds["workflow"], 4)
        self.assertEqual(kinds["unknown"], 3)
        actors = {a["name"] for a in by_kind(GRAPH, "actor")}
        self.assertEqual(
            actors,
            {"Trainee", "Instructor", "LeadInstructor", "Mentor",
             "Sponsor", "AcademyOwner", "Admin", "Visitor"})
        entities = {e["name"] for e in by_kind(GRAPH, "entity")}
        self.assertTrue(
            {"TraineeProfile", "Cohort", "CurriculumModule",
             "TrainingSession", "AttendanceRecord", "ModuleProgress",
             "PracticalAssessment", "Enrollment", "FeePayment",
             "SponsorMandate", "Certificate", "ShopPartner",
             "Placement", "MentorPairing"} <= entities)

    def test_every_unknown_has_a_safe_default(self):
        for node in by_kind(GRAPH, "unknown"):
            self.assertTrue(node["fields"].get("question"), node["name"])
            self.assertTrue(node["fields"].get("blocks"), node["name"])
            self.assertTrue(
                node["fields"].get("safe_default"), node["name"])


class TestCrownryCompilerContract(unittest.TestCase):
    def test_check_zero_errors_only_declared_unknown_warnings(self):
        diags = check(GRAPH)
        self.assertEqual(errors(diags), [])
        self.assertEqual(
            [(d["code"], d["node"]) for d in diags], EXPECTED_WARNINGS,
            "only the three declared open unknowns may warn")

    def test_simulate_all_pass(self):
        results = simulate(GRAPH)
        self.assertEqual(len(results), 185)
        self.assertEqual([r for r in results if not r["passed"]], [])
        # The extracted behaviours are exercised, not just declared:
        # conditional attendance increment, verdict set-effects,
        # fee/placement counters.
        for name in (
                "MarkAttendance increments "
                "TraineeProfile.lessons_attended",
                "PassAssessment sets PracticalAssessment.verdict",
                "RequireRetry sets PracticalAssessment.verdict",
                "PayTrainingFee increments Enrollment.fee_paid",
                "EnrollTrainee increments Cohort.enrolled_count",
                "LogPlacementHours increments Placement.hours_logged"):
            self.assertTrue(scenario(results, name)["passed"], name)

    def test_cli_build_into_temp_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "crownry")
            proc = subprocess.run(
                [sys.executable, "-m", "whole", "build", PATH,
                 "--out", out],
                cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            for rel in ("index.html", "manifests.json", "graph.json"):
                self.assertTrue(os.path.isfile(os.path.join(out, rel)),
                                rel)
            with open(os.path.join(out, "index.html"),
                      encoding="utf-8") as f:
                self.assertIn("Crownry", f.read())
            with open(os.path.join(out, "manifests.json"),
                      encoding="utf-8") as f:
                text = f.read()
            for op in ("EnrollTrainee", "PayTrainingFee",
                       "PassAssessment", "OfferPlacement",
                       "IssueCertificate"):
                self.assertIn(op, text)

    def test_web_build_and_manifests(self):
        html = web_app(GRAPH)
        self.assertIn("Crownry", html)
        self.assertGreater(len(html.splitlines()), 1000)
        json.dumps(manifests(GRAPH))

    def test_native_package_builds(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "native")
            result = generate_native(GRAPH, out)
            self.assertGreaterEqual(len(result["files"]), 14)
            for rel in result["files"]:
                self.assertTrue(os.path.isfile(os.path.join(out, rel)),
                                rel)

    def test_visual_passes_with_zero_slop(self):
        result = verify_visual(GRAPH, web_app(GRAPH), use_headless=False)
        self.assertTrue(result["passed"], result["diagnostics"])
        self.assertEqual(result["slop_score"], 0)
        self.assertEqual(result["error_count"], 0)
        self.assertEqual(result["warning_count"], 0)
        self.assertGreaterEqual(
            result["metrics"]["ink_background_contrast"], 4.5)
        self.assertGreaterEqual(
            result["metrics"]["accent_background_contrast"], 4.5)

    def test_fmt_clean_and_idempotent(self):
        self.assertTrue(is_formatted(SOURCE))
        self.assertEqual(format_source(SOURCE), SOURCE)


class TestExtractedModules(unittest.TestCase):
    def test_registry_lists_eight_verified_modules(self):
        entries = list_modules(REGISTRY)
        self.assertEqual(
            [e["name"] for e in entries],
            ["booking", "curriculum", "fees", "inventory", "mentorship",
             "payments", "swiss", "tracking"])
        for entry in entries:
            self.assertTrue(entry["verified"], entry)
            self.assertEqual(entry["version"], "1.0.0")
            self.assertEqual(entry["evidence"]["checker"],
                             {"errors": 0, "warnings": 0, "codes": []})
            sim = entry["evidence"]["simulator"]
            self.assertGreater(sim["total"], 0)
            self.assertEqual(sim["passed"], sim["total"])

    def test_contracts_evidence_and_provenance(self):
        for name, expected in EXPECTED_MODULES.items():
            with self.subTest(module=name):
                module = load_module(os.path.join(REGISTRY, name))
                manifest = module.manifest
                self.assertEqual(manifest["schema"],
                                 "whole-capability/1")
                self.assertEqual(manifest["author"],
                                 "Whole contributors")
                self.assertEqual(manifest["license"], "Apache-2.0")
                self.assertEqual(manifest["dependencies"], [])
                self.assertIn("examples/crownry.whole",
                              manifest["description"])
                self.assertEqual(module.provides, expected["provides"])
                self.assertEqual(module.requires, expected["requires"])
                graph = parse(module.fragment)
                self.assertNotIn("product",
                                 {n["kind"] for n in graph["nodes"]})
                self.assertEqual({f["path"] for f in manifest["files"]},
                                 {"README.md", "fragment.whole"})
                for entry in manifest["files"]:
                    self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
                    self.assertEqual(entry["bytes"],
                                     len(module.files[entry["path"]]))
                self.assertEqual(
                    manifest["provenance"]["content_hash"],
                    registry.content_hash(module.fragment.encode(),
                                          manifest))
                self.assertEqual(manifest["evidence"]["checker"],
                                 {"errors": 0, "warnings": 0,
                                  "codes": []})
                self.assertEqual(manifest["evidence"]["simulator"],
                                 expected["simulator"])
                self.assertEqual(manifest["evidence"]["host"],
                                 "registry-host/1")
                report = verify_module(name, registry_dir=REGISTRY)
                self.assertTrue(report["ok"], report)
                self.assertEqual(report["diagnostics"], [])
                self.assertEqual(report["evidence"]["simulator"],
                                 expected["simulator"])

    def test_cli_registry_verify_both_modules(self):
        for name in EXPECTED_MODULES:
            proc = subprocess.run(
                [sys.executable, "-m", "whole", "registry-verify", name,
                 "--registry", "registry"],
                cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["name"], name)

    def test_tampered_module_fails_verification(self):
        tmp = tempfile.mkdtemp(prefix="whole-v09-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        copied = os.path.join(tmp, "curriculum")
        shutil.copytree(os.path.join(REGISTRY, "curriculum"), copied)
        with open(os.path.join(copied, "fragment.whole"), "a") as f:
            f.write("\n# silently changed after publishing\n")
        report = verify_module(copied, registry_dir=tmp)
        self.assertFalse(report["ok"])
        self.assertIn("R004",
                      {d["code"] for d in report["diagnostics"]})

    def test_unsatisfied_requirements_are_r003(self):
        # mentorship without a Mentor actor: requirement surfaces.
        source = (
            "product Host {\n"
            '  outcome: "Host using mentorship."\n'
            "  targets: [web, agent_mcp]\n"
            "}\n"
            "actor Admin\nactor Instructor\nactor Trainee\n"
            "use mentorship\n"
            "journey Main {\n"
            "  steps: [PairMentor]\n"
            '  empty: "nothing yet: pair a mentor"\n'
            '  error: "failed: keep the work, offer a retry"\n'
            '  offline: "queue and reconcile on reconnect"\n'
            "}\n"
            "design HostDesign {\n"
            '  palette: "white ground, ink text, one green accent; '
            'bright"\n'
            '  type: "one grotesque for headlines, one sans for body"\n'
            '  voice: "direct and exact"\n'
            '  motion: "fast and physical"\n'
            '  background: "#FFFFFF"\n'
            '  ink: "#111111"\n'
            '  accent: "#1F7A44"\n'
            '  font: "Inter, system-ui, sans-serif"\n'
            "}\n"
            "surface HostApp {\n"
            "  journeys: [Main]\n"
            "  design: HostDesign\n"
            "}\n")
        with self.assertRaises(RegistryError) as cm:
            expand_use(source, REGISTRY)
        self.assertEqual(cm.exception.diagnostic["code"], "R003")
        self.assertIn("actor Mentor",
                      cm.exception.diagnostic["message"])


class TestDemo3Composition(unittest.TestCase):
    def test_demo3_composes_four_modules_clean(self):
        source = expand_file(os.path.join(REGISTRY, "demo3.whole"),
                             REGISTRY)
        self.assertNotIn("\nuse ", "\n" + source)
        for name in ("curriculum", "mentorship", "booking",
                     "payments"):
            self.assertIn(f"# --- use {name}@1.0.0", source)
        graph = parse(source)
        self.assertEqual(len(graph["nodes"]), 58)
        names = {n["id"] for n in graph["nodes"]}
        self.assertTrue(
            {"entity:CurriculumModule", "entity:ModuleProgress",
             "operation:MarkAttendance", "entity:MentorPairing",
             "entity:PracticalAssessment", "entity:Placement",
             "operation:PassAssessment", "entity:Booking",
             "operation:BookHaircut", "entity:Payment",
             "operation:Pay", "policy:Money"} <= names)
        diags = check(graph)
        self.assertEqual(errors(diags), [], diags)
        self.assertEqual(diags, [], diags)  # no warnings either
        results = simulate(graph)
        self.assertEqual(len(results), 110)
        self.assertEqual([r for r in results if not r["passed"]], [])
        for name in (
                "RecordLessonProgress increments "
                "ModuleProgress.lessons_attended",
                "PassAssessment sets PracticalAssessment.verdict",
                "LogPlacementHours increments Placement.hours_logged",
                "BookHaircut creates Booking",
                "Pay creates Payment"):
            self.assertTrue(scenario(results, name)["passed"], name)


class TestGapsDocument(unittest.TestCase):
    def test_gaps_doc_records_numbers_and_limits(self):
        path = os.path.join(ROOT, "benchmark", "CROWNRY-GAPS.md")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        for needle in ("710", "106", "185/185", "9.98",
                       "curriculum@1.0.0", "mentorship@1.0.0",
                       "demo3", "bounded enrolled_count <= capacity"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
