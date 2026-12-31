"""Publish-readiness checks for the public repository surface.

Guards the Lane 1 publish blockers: no placeholder contacts in the
community/security docs, the real clone/reporting URLs present,
README badges pointing at github.com/hqmdtbmw/whole, and the CI /
release workflows structurally sane.

Stdlib only. There is no YAML dependency in this project, so the
workflow check below is a deliberately small structural sanity
parser: it verifies indentation discipline, ``key:`` mapping lines,
list items, block scalars, and balanced flow brackets/quotes, and
extracts the top-level keys. It is not a full YAML parser and does
not claim to be one; GitHub remains the authority when the
workflows first run.
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ADVISORY_URL = "https://github.com/hqmdtbmw/whole/security/advisories/new"
CLONE_URL = "https://github.com/hqmdtbmw/whole.git"
REPO_URL = "https://github.com/hqmdtbmw/whole"

# Placeholder-contact markers that must never ship in public docs.
PLACEHOLDER_MARKERS = (
    "TBD",
    "example.invalid",
    "<repository-url>",
    "TBD-BY-DANIEL",
)

DOCS = ("SECURITY.md", "CODE_OF_CONDUCT.md", "CONTRIBUTING.md", "README.md")


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def yaml_sanity(text, rel):
    """Return (top_level_keys, errors) for a small YAML subset.

    Handles mapping lines, ``- `` list items, flow values, quoted
    strings, comments, and ``|``/``>`` block scalars (whose indented
    body lines are skipped). Anything outside that subset is an
    error, so a workflow needing richer YAML must extend this check
    deliberately rather than silently bypass it.
    """
    errors = []
    top_keys = []
    block_indent = None  # indent of the key that opened a block scalar
    prev_indent = 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw:
            errors.append("%s:%d: tab character" % (rel, lineno))
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if block_indent is not None:
            if indent > block_indent:
                continue  # block-scalar body line
            block_indent = None
        if indent % 2:
            errors.append("%s:%d: odd indentation %d" % (rel, lineno, indent))
        if indent > prev_indent + 2:
            # A list item's mapping keys sit at item indent + 2, so a
            # jump of more than one level means broken structure.
            errors.append(
                "%s:%d: indentation jumps %d -> %d"
                % (rel, lineno, prev_indent, indent))
        prev_indent = indent
        content = stripped
        if content.startswith("- "):
            content = content[2:].strip()
            if not content:
                errors.append("%s:%d: empty list item" % (rel, lineno))
                continue
        if ":" not in content:
            # A bare scalar is only valid as a list item.
            if not stripped.startswith("- "):
                errors.append(
                    "%s:%d: not a mapping or list line: %r"
                    % (rel, lineno, stripped))
            continue
        key, _, value = content.partition(":")
        key = key.strip().strip("\"'")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*", key):
            errors.append("%s:%d: suspicious key %r" % (rel, lineno, key))
        if indent == 0 and not stripped.startswith("- "):
            top_keys.append(key)
        value = value.strip()
        if value in ("|", ">", "|-", ">-", "|+", ">+"):
            block_indent = indent
            continue
        # Balanced flow brackets and quotes in the value.
        for open_c, close_c in (("[", "]"), ("{", "}"), ("(", ")")):
            if value.count(open_c) != value.count(close_c):
                errors.append(
                    "%s:%d: unbalanced %s%s in %r"
                    % (rel, lineno, open_c, close_c, value))
        if value.count('"') % 2:
            errors.append("%s:%d: unbalanced double quotes" % (rel, lineno))
    return top_keys, errors


class TestNoPlaceholderContacts(unittest.TestCase):
    def test_docs_have_no_placeholder_markers(self):
        for rel in DOCS:
            text = read(rel)
            for marker in PLACEHOLDER_MARKERS:
                self.assertNotIn(
                    marker, text,
                    "%s still contains placeholder marker %r" % (rel, marker))

    def test_workflows_have_no_placeholder_markers(self):
        for rel in (".github/workflows/ci.yml",
                    ".github/workflows/release.yml"):
            text = read(rel)
            for marker in PLACEHOLDER_MARKERS:
                self.assertNotIn(marker, text, rel)


class TestReportingRoutes(unittest.TestCase):
    def test_security_uses_github_private_reporting(self):
        text = read("SECURITY.md")
        self.assertIn(ADVISORY_URL, text)
        self.assertIn("Supported versions", text)
        # Honest expectations, no fake contact address.
        self.assertIn("best", text.lower())
        self.assertNotRegex(text, r"[\w.+-]+@[\w-]+\.[\w.]+")

    def test_code_of_conduct_github_reporting_and_ladder(self):
        text = read("CODE_OF_CONDUCT.md")
        self.assertIn("@hqmdtbmw", text)
        self.assertIn(ADVISORY_URL, text)
        for rung in ("1. Correction", "2. Warning",
                     "3. Temporary ban", "4. Permanent ban"):
            self.assertIn(rung, text)
        self.assertNotRegex(text, r"[\w.+-]+@[\w-]+\.[\w.]+")


class TestContributing(unittest.TestCase):
    def test_clone_url_and_test_command(self):
        text = read("CONTRIBUTING.md")
        self.assertIn("git clone " + CLONE_URL, text)
        self.assertIn("python3 -m unittest discover -s tests", text)

    def test_dco_note_consistent_with_licensing(self):
        text = read("CONTRIBUTING.md")
        licensing = read("LICENSING.md")
        self.assertIn("Developer Certificate of Origin", text)
        self.assertIn("git commit -s", text)
        self.assertIn("Signed-off-by:", text)
        self.assertIn("no CLA", text)
        # LICENSING.md is the source of truth for the DCO stance.
        self.assertIn("Developer Certificate of Origin", licensing)
        self.assertIn("Apache", text)


class TestReadmeBadges(unittest.TestCase):
    def test_badges_link_to_repo(self):
        text = read("README.md")
        self.assertIn(
            REPO_URL + "/actions/workflows/ci.yml/badge.svg", text)
        self.assertIn('href="' + REPO_URL
                      + '/actions/workflows/ci.yml"', text)
        self.assertIn("license-Apache--2.0", text)
        self.assertIn(REPO_URL + "/blob/HEAD/LICENSE", text)
        self.assertIn("python-3.11", text)
        self.assertIn("3.12", text)
        self.assertIn("3.13", text)
        # Title line is load-bearing for the docs-drift version check.
        self.assertRegex(text, r"(?m)^# Whole v\d+\.\d+")


class TestWorkflows(unittest.TestCase):
    def assert_workflow_sane(self, rel):
        text = read(rel)
        top_keys, errors = yaml_sanity(text, rel)
        self.assertEqual([], errors)
        for key in ("name", "on", "jobs"):
            self.assertIn(key, top_keys, "%s missing top-level %r" % (rel, key))
        self.assertIn("runs-on: ubuntu-latest", text)
        self.assertIn("actions/checkout@v4", text)
        self.assertIn("actions/setup-python@v5", text)
        return text

    def test_ci_workflow(self):
        text = self.assert_workflow_sane(".github/workflows/ci.yml")
        for version in ('"3.11"', '"3.12"', '"3.13"'):
            self.assertIn(version, text)
        self.assertIn("python-version:", text)
        self.assertIn("python3 -m unittest discover -s tests", text)
        self.assertIn("python3 -m whole scan-secrets .", text)
        self.assertIn("python3 -m whole quality --strict", text)
        self.assertIn("pull_request:", text)

    def test_release_workflow_is_draft_artifact_only(self):
        text = self.assert_workflow_sane(".github/workflows/release.yml")
        self.assertIn("workflow_dispatch:", text)
        self.assertIn('tags: ["v*"]', text)
        self.assertIn("python3 -m whole release", text)
        self.assertIn("python3 -m whole release-verify", text)
        self.assertIn("actions/upload-artifact@v4", text)
        # Draft means artifact only: no publishing step, read-only token.
        self.assertIn("contents: read", text)
        self.assertNotIn("contents: write", text)
        self.assertNotIn("gh release", text)
        self.assertNotIn("softprops/action-gh-release", text)


if __name__ == "__main__":
    unittest.main()
