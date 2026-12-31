"""Static docs site generator: guides (docs/*.md) + README/AGENTS/
CHANGELOG/BENCHMARK + examples -> HTML, no external assets, stdlib only.

The markdown renderer is a deliberately small, safe subset: everything
is HTML-escaped first, then headings, code fences, inline code, bold,
links, lists, tables and paragraphs are recognised. It is a docs
viewer, not a CommonMark implementation.

Anti-drift machinery (v0.7 docs lane):

- ``extract_w_codes`` parses the diagnostic table out of
  ``whole/checker.py``'s module docstring, and
  ``generate_w_code_table`` renders it as the REFERENCE.md table
  (meaning from the checker, repair from ``W_REPAIRS`` below). A code
  with no repair entry raises, so a new checker code cannot ship
  undocumented. ``build_docs`` regenerates that table into the
  REFERENCE page between the GENERATED markers, so the site cannot
  drift from the checker even if the .md copy is stale;
  ``tests/test_v07_docs.py`` asserts the .md copy itself is current.
- ``extract_whole_samples`` pulls every ```whole / ```whole-fragment
  fenced block out of a markdown document so tests can parse/check
  every code sample the docs show a reader.
"""
import html
import os
import re

_DOCS = ["README.md", "AGENTS.md", "CHANGELOG.md", "BENCHMARK.md"]

# Guide pages, in reading order: (path under root, slug).
_GUIDES = [
    ("docs/QUICKSTART.md", "quickstart"),
    ("docs/TUTORIAL.md", "tutorial"),
    ("docs/REFERENCE.md", "reference"),
    ("docs/MIGRATION.md", "migration"),
    ("docs/FAQ.md", "faq"),
    ("docs/COOKBOOK.md", "cookbook"),
    ("docs/ARCHITECTURE.md", "architecture"),
    ("docs/SECURITY-MODEL.md", "security-model"),
    ("docs/SYSTEMS.md", "systems"),
    ("docs/INTERCHANGE.md", "interchange"),
    ("docs/NATIVE.md", "native"),
    ("docs/INTEROP-RC4.md", "interop-rc4"),
    ("docs/ATTESTATION.md", "attestation"),
    ("docs/REGISTRY-THREAT-MODEL.md", "registry-threat-model"),
    ("docs/COMPATIBILITY.md", "compatibility"),
    ("docs/RFC-TEMPLATE.md", "rfc-template"),
    ("docs/rfcs/0001-schema-1.0.md", "rfc-0001-schema-1-0"),
    ("docs/MONEY.md", "money"),
    ("docs/PAYMENTS.md", "payments"),
    ("docs/HOSTED.md", "hosted"),
    ("docs/IBOG.md", "ibog"),
]

# Markdown link targets that become sibling .html pages in the site.
_MD_LINK_SLUGS = {
    "readme": "readme", "agents": "agents", "changelog": "changelog",
    "benchmark": "benchmark", "tutorial": "tutorial",
    "reference": "reference", "migration": "migration", "faq": "faq",
    "cookbook": "cookbook", "architecture": "architecture",
    "security-model": "security-model", "rfc-template": "rfc-template",
    "systems": "systems", "interchange": "interchange",
    "native": "native", "registry-threat-model": "registry-threat-model",
    "compatibility": "compatibility", "quickstart": "quickstart",
    "interop-rc4": "interop-rc4", "attestation": "attestation",
    "money": "money", "payments": "payments", "hosted": "hosted",
    "ibog": "ibog",
}

_CSS = """
body{margin:0;font-family:Inter,system-ui,sans-serif;background:#EEE2B2;color:#111212}
.skip-link{position:absolute;left:16px;top:-64px;z-index:10;background:#F5C518;
color:#111212;font-weight:800;padding:10px 16px;border:2px solid #111212;
border-radius:0 0 10px 10px}
.skip-link:focus{top:0}
a:focus-visible,button:focus-visible,[tabindex]:focus-visible{
outline:3px solid #111212;outline-offset:2px;box-shadow:0 0 0 6px #F5C518}
header.site{border-bottom:3px solid #111212;padding:20px 24px 14px;
max-width:880px;margin:auto}
header.site .brand{font-weight:900;font-size:22px;margin:0}
header.site .brand span{background:#F5C518;padding:0 8px}
main{max-width:880px;margin:auto;padding:24px;line-height:1.55}
footer.site{border-top:3px solid #111212;padding:18px 24px 28px;
max-width:880px;margin:auto;color:#33301f}
a{color:#111212;font-weight:700}code{background:#fff8;padding:1px 5px;border-radius:5px}
pre{background:#111212;color:#EEE2B2;padding:16px;border-radius:12px;overflow:auto}
pre code{background:none;color:inherit;padding:0}
table{border-collapse:collapse;background:#fff8}td,th{border:1.5px solid #111212;padding:6px 10px}
h1 span,mark{background:#F5C518;padding:0 6px}
nav{margin-top:10px;display:flex;flex-wrap:wrap;gap:8px 18px}
nav a{margin-right:14px}
@media(prefers-reduced-motion:reduce){
*{animation:none!important;transition:none!important}}
"""

# ---------------------------------------------------------------------
# Diagnostic-code extraction (the REFERENCE.md W table is generated)
# ---------------------------------------------------------------------

# One repair per checker code, in the checker's own spirit: the exact
# edit that clears the diagnostic. generate_w_code_table() raises if
# checker.py grows a code with no entry here.
W_REPAIRS = {
    "W000": "Fix the syntax to the canonical form: one `kind Name {` block, one `key: value` per line, `}` alone on its line.",
    "W001": "Add `product Name { outcome: \"...\" targets: [web] }` and fill in both fields; scope first, always.",
    "W002": "Declare the missing `fields`/`lifecycle`/`invariant`/`privacy` on the entity; state the invariant testably, not as prose filler.",
    "W003": "Declare the missing `actor`/`input`/`effect`/`failure`, and make `actor:` name a declared `actor` (add `actor Name` or fix the spelling).",
    "W004": "Declare the missing `steps`/`empty`/`error`/`offline` branch: what the user sees and does next, never a dead end.",
    "W005": "Decide the missing design fields (`palette`/`type`/`voice`/`motion`) explicitly, or wire the surface with `journeys:` and `design:`; defaults do not compile.",
    "W006": "Add `policy Money { rule: \"every payment audited; idempotent charges\" }` (refunds and who may issue them belong in the rule too).",
    "W007": "Declare `blocks:` and the exact `question:` to ask the human; a complete unknown is a warning until answered, and `safe_default:` is what ships meanwhile.",
    "W008": "Rename or merge the duplicate node, or declare the referenced journey/design (check spelling first: a near-miss is a typo, not a new node).",
    "W009": "Declare `actor:`, `operations:` and `limits:` on the consent node with names that resolve; for the warning, add a consent node scoping the money operation.",
    "W010": "Declare `trigger:` and `steps:` naming declared operations, plus `failure:`, `retry:` and `compensation:` so a failed step has a defined outcome.",
    "W011": "Declare `metric:` and a numeric `limit:` (for example `\"200ms\"` or `\"50MB\"`); native targets need at least one budget node.",
    "W012": "Declare the referenced entity/operation/actor or fix the name; lowercase steps and inputs are plain UI steps/values, PascalCase must resolve.",
    "W013": "Give `background:`/`ink:`/`accent:` hex tokens reaching 4.5:1 ink-on-background (3.0:1 for accent), and replace slop-default palette/type phrasing with a specific decision.",
    "W014": "Declare the parent actor or fix the `extends` name; break any extends cycle so permission inheritance resolves.",
    "W015": "Declare the integration's `provider:`/`operations:` and its `failure:` handling; declare `input:`/`output:` on logic nodes.",
    "W016": "Use a known type (see the type table), remove the duplicate field, drop the unknown modifier, and type `status` fields as `Status`.",
    "W017": "Target a declared entity and field, increment/decrement only numeric fields, and make the amount an input or a literal of a matching type.",
    "W018": "Name the unique field (`sku: Text unique`) or give the overlap invariant a `TimeRange`/`Time` field plus its scope field (for example `for one barber`).",
    "W019": "Name the field in the invariant (`\"stock never goes below zero\"`) and type it `Quantity` (or another numeric type).",
    "W021": "Use a built-in skin/component name exactly as the diagnostic lists them, write `native_override: true` or `false`, declare the skin explicitly, and pick one skin per product.",
    "W022": "Add an operation whose effect writes the entity, or delete the entity; auditing is automatic, so never hand-model an `AuditEntry`.",
    "W020": "Raise the declared budget limit, reduce operation count/latency, or record why the blown budget is acceptable; telemetry never fakes enforcement.",
    "W023": "Fix the computed expression to depend only on declared fields/relations (count/sum/average/min/max/elo or arithmetic over own fields).",
    "W024": "Break the computed-field dependency cycle: derive from stored fields or another entity, not in a loop.",
    "W025": "Change the computed field's declared type to match its expression, or change the expression to produce the declared type.",
    "W026": "Declare the view's entity (resolving), actor, filter fields, group_by/aggregate/sort columns and empty branch honestly.",
    "W027": "Write composite clauses as distinct/disjoint/bounded/balanced over declared fields; every clause must be enforceable.",
    "W028": "Declare algorithm input/output/contract/complexity and a verified implementation name (for example swiss).",
    "W029": "The algorithm output broke its contract: fix the implementation or inputs; never ship a contract-violating result.",
    "W030": "Drop declared-but-unused components, or raise/declare component_budget on the design node if the weight is intended.",
    "W031": "Write conditional clauses as '<effect> [where ...] [when|unless <expr>]' and guards as safe comparisons over inputs/fields.",
    "W032": "Declare Enum[value, value] with unique snake_case values and handle every case.",
    "W033": "Use ISO DateTime values and durations like 14d, 2h 30m or P14D.",
    "W034": "Use daily/weekly:Mon,Wed/monthly:15/every:2w with optional '; except ...' exceptions.",
    "W035": "Declare a file policy the store can enforce: max_size and allowed types.",
    "W036": "Declare channel, template, actor and consent on the notification; template variables must resolve.",
    "W037": "Declare subscription channel/entity/events/actor that resolve, and clocks with duration/increment/expiry.",
    "W038": "Declare bracket as single_elimination/double_elimination/round_robin seeded or unseeded, tiebreaks from the known list, prize percentages summing to 100.",
    "W039": "Write the ledger rule canonically (money: \"ledger debit_account=... credit_account=... debit_amount=... credit_amount=...\") with two distinct account inputs and Money minor-unit amount inputs; unknown money kinds/keys are refused, never ignored.",
    "W040": "Declare the escrow hold entity and amount_field, and release_from naming only the delivered/arbitrated lifecycle states (never every state, or the hold could release immediately).",
    "W041": "Make split percentages sum to exactly 100 (2dp allowed) and give every part somewhere to land: an operation input (validated to the minor unit) or a field of the created entity (computed and injected).",
    "W042": "Declare exactly one rotation order source (order=[...] or members_entity with member_field/position_field) and paid-history fields on the paid entity for recipient and cycle.",
    "W043": "Declare exactly one required deposit (required=<input> or required_minor=<minor units>) and accepted states inside the deposit entity lifecycle.",
    "W044": "Bind the amount to stored terms canonically (money: \"equals amount=<Money input> entity=<Entity> ref=<input> field=<Money field>\") so it must equal the referenced record's field to the exact minor unit; declare the entity and field it reads.",
    "W045": "Gate the operation on a declared mandate record (money: \"mandate entity=<Mandate> ref=<input> actor=<input> amount=<Money input> ...\") with actor/operation/limit fields on that entity, active states inside its lifecycle, and expires_field= paired with today=<Date input> so expiry is judged against a declared date, never a hidden clock.",
    "W046": "Cover the money-moving operation with a consent node listing it in operations: (actor = who grants, limits = cap/expiry/revocation), or name that node on the operation with consent: <ConsentName>; declared money: movement always needs a consent node, and only inferred movement may instead carry a justified consent_exemption: \"cash_at_counter: <who is present, what amount is locked, no stored credential or deferred charge>\" (or payer_present:).",
    "W047": "Complete the adapt node (sense: what it observes, when: the trigger condition, propose: the exact change it proposes) and set consent: required. Adaptations are proposals until a human or authorised agent consents; there is no automatic self-modification mode. See docs/LIVING.md.",
}

_W_ROW_RE = re.compile(r"^(W\d{3})\s{2,}(\S+)\s{2,}(\S.*)$")
_W_CODE_RE = re.compile(r"\bW\d{3}\b")

W_TABLE_BEGIN = "<!-- BEGIN GENERATED W-CODE TABLE (whole.docs_site) -->"
W_TABLE_END = "<!-- END GENERATED W-CODE TABLE -->"


def _checker_source(root="."):
    """checker.py text: prefer <root>/whole/checker.py, else the
    checker.py sitting beside this module."""
    candidates = [os.path.join(root, "whole", "checker.py"),
                  os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "checker.py")]
    for path in candidates:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                return f.read()
    raise FileNotFoundError("checker.py not found under %r" % (root,))


def extract_w_codes(checker_source=None, root="."):
    """Parse the diagnostic table from checker.py's module docstring.

    Returns [{code, severity, rule}] in code order. This is the single
    source the REFERENCE table is generated from; a code that appears
    in checker.py but not in its docstring table is caught by tests
    comparing this against every W-code literal in the file.
    """
    if checker_source is None:
        checker_source = _checker_source(root)
    rows, current = [], None
    for line in checker_source.splitlines():
        if line.startswith("Severity policy"):
            break
        match = _W_ROW_RE.match(line)
        if match:
            current = {"code": match.group(1),
                       "severity": match.group(2),
                       "rule": match.group(3).strip()}
            rows.append(current)
        elif current is not None and line.startswith(" " * 20) \
                and line.strip():
            current["rule"] += " " + line.strip()
        elif not line.strip():
            current = None
    return rows


def generate_w_code_table(checker_source=None, root="."):
    """The REFERENCE.md diagnostic table, generated from checker.py.

    Raises ValueError if checker.py declares a code with no repair in
    W_REPAIRS: new diagnostics must be documented to ship.
    """
    rows = extract_w_codes(checker_source, root=root)
    missing = [r["code"] for r in rows if r["code"] not in W_REPAIRS]
    if missing:
        raise ValueError(
            "checker codes with no documented repair in "
            "whole.docs_site.W_REPAIRS: %s" % ", ".join(missing))
    lines = ["| Code | Severity | Meaning (from checker.py) | Repair |",
             "|---|---|---|---|"]
    for row in rows:
        rule = row["rule"].replace("|", "/")
        repair = W_REPAIRS[row["code"]].replace("|", "/")
        lines.append("| `%s` | %s | %s | %s |"
                     % (row["code"], row["severity"], rule, repair))
    return "\n".join(lines)


def refresh_reference_w_table(markdown, checker_source=None, root="."):
    """Replace the GENERATED W-table section of REFERENCE markdown
    with a fresh table from checker.py. No markers: unchanged."""
    if W_TABLE_BEGIN not in markdown or W_TABLE_END not in markdown:
        return markdown
    head, rest = markdown.split(W_TABLE_BEGIN, 1)
    _, tail = rest.split(W_TABLE_END, 1)
    return (head + W_TABLE_BEGIN + "\n\n"
            + generate_w_code_table(checker_source, root=root)
            + "\n\n" + W_TABLE_END + tail)


# ---------------------------------------------------------------------
# Code-sample extraction (tests check every sample the docs show)
# ---------------------------------------------------------------------

_SAMPLE_FENCE_RE = re.compile(
    r"^```(whole|whole-fragment)(?:\s+expect=([A-Z0-9,]+))?\s*$")


def extract_whole_samples(markdown):
    """Every ```whole / ```whole-fragment block in a markdown text.

    Returns [{kind, expect, code, line}] where kind is "whole"
    (a complete program: must parse and check with 0 errors) or
    "whole-fragment" (must parse; `expect=W002,W004` in the fence
    additionally asserts those diagnostic codes are produced).
    `line` is the 1-based line of the opening fence.
    """
    samples, lines, i = [], markdown.splitlines(), 0
    while i < len(lines):
        match = _SAMPLE_FENCE_RE.match(lines[i].strip())
        if not match:
            i += 1
            continue
        start, block = i + 1, []
        i += 1
        while i < len(lines) and not lines[i].strip().startswith("```"):
            block.append(lines[i])
            i += 1
        i += 1  # closing fence (or EOF)
        expect = match.group(2).split(",") if match.group(2) else []
        samples.append({"kind": match.group(1), "expect": expect,
                        "code": "\n".join(block) + "\n", "line": start})
    return samples


# ---------------------------------------------------------------------
# Markdown subset renderer
# ---------------------------------------------------------------------

def _rewrite_link(href):
    """docs/TUTORIAL.md / ../README.md -> tutorial.html / readme.html,
    preserving any #anchor. External and anchor links pass through."""
    match = re.match(r"^(?:\./|\.\./|docs/)*([A-Za-z-]+)\.md(#.*)?$",
                     href)
    if match and match.group(1).lower() in _MD_LINK_SLUGS:
        return (_MD_LINK_SLUGS[match.group(1).lower()] + ".html"
                + (match.group(2) or ""))
    return href


def _inline(text):
    text = html.escape(text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)",
                  lambda m: '<a href="%s">%s</a>'
                            % (_rewrite_link(m.group(2)), m.group(1)),
                  text)
    return text


def _heading_id(text):
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "section"


def markdown_to_html(markdown):
    # Accessibility of the rendered outline: exactly one <h1> (later
    # top-level headings demote to <h2>), heading levels never skip
    # (clamped to previous + 1), and heading ids are unique per page
    # (repeats get a -2/-3 suffix) so anchors/labels resolve.
    out, lines, i = [], markdown.splitlines(), 0
    list_tag = None  # "ul" | "ol" | None
    seen_h1 = False
    prev_level = 0
    used_ids = set()

    def close_list():
        nonlocal list_tag
        if list_tag:
            out.append("</%s>" % list_tag)
            list_tag = None

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            close_list()
            block = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                block.append(lines[i]); i += 1
            i += 1
            out.append("<pre><code>" + html.escape("\n".join(block))
                       + "</code></pre>")
            continue
        if line.startswith("|") and i + 1 < len(lines) \
                and re.match(r"^\|[\s:|-]+\|$", lines[i + 1]):
            close_list()
            header = [c.strip() for c in line.strip("|").split("|")]
            out.append("<table><tr>" + "".join(
                f'<th scope="col">{_inline(c)}</th>'
                for c in header) + "</tr>")
            i += 2
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip("|").split("|")]
                out.append("<tr>" + "".join(
                    f"<td>{_inline(c)}</td>" for c in cells) + "</tr>")
                i += 1
            out.append("</table>")
            continue
        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        if heading:
            close_list()
            level = len(heading.group(1))
            text = heading.group(2)
            if level == 1 and seen_h1:
                level = 2
            if prev_level and level > prev_level + 1:
                level = prev_level + 1
            seen_h1 = seen_h1 or level == 1
            prev_level = level
            base_id = _heading_id(text)
            heading_id, suffix = base_id, 2
            while heading_id in used_ids:
                heading_id = f"{base_id}-{suffix}"
                suffix += 1
            used_ids.add(heading_id)
            out.append(f'<h{level} id="{heading_id}">'
                       f"{_inline(text)}</h{level}>")
            i += 1
            continue
        item = re.match(r"^\s*[-*]\s+(.*)$", line)
        ordered = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if item or ordered:
            tag = "ul" if item else "ol"
            if list_tag != tag:
                close_list()
                out.append("<%s>" % tag)
                list_tag = tag
            out.append(f"<li>{_inline((item or ordered).group(1))}</li>")
            i += 1
            continue
        if re.match(r"^\s*(-{3,}|\*{3,})\s*$", line):
            close_list()
            out.append("<hr>")
            i += 1
            continue
        if line.lstrip().startswith("> "):
            close_list()
            out.append(f"<blockquote>{_inline(line.lstrip()[2:])}"
                       "</blockquote>")
            i += 1
            continue
        close_list()
        if line.strip() and not line.strip().startswith("<!--"):
            out.append(f"<p>{_inline(line)}</p>")
        i += 1
    close_list()
    return "\n".join(out)


def _page(title, body_html, nav):
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} — Whole docs</title>
<style>{_CSS}</style></head><body>
<a class="skip-link" href="#main">Skip to main content</a>
<header class="site">
<p class="brand">Whole <span>docs</span></p>
<nav aria-label="Documentation">{nav}</nav>
</header>
<main id="main" tabindex="-1">
{body_html}
</main>
<footer class="site">
<p>Whole documentation, generated locally from the guides in this
repository. Start with the tutorial, keep the reference open, and
read the FAQ before believing any claim, including ours.</p>
</footer>
</body></html>"""


def _first_heading(markdown, fallback):
    for line in markdown.splitlines():
        match = re.match(r"^#\s+(.*)$", line)
        if match:
            return match.group(1).strip()
    return fallback


def build_docs(out_dir, root="."):
    """Render guides + docs + examples into out_dir.

    Returns written paths (index first). No external assets: one
    inline stylesheet, no scripts, images, fonts or remote links are
    emitted by the generator itself.
    """
    os.makedirs(out_dir, exist_ok=True)
    guides, project, examples = [], [], []
    for rel_path, slug in _GUIDES:
        path = os.path.join(root, rel_path)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            markdown = f.read()
        if slug == "reference":
            # The site's W table is regenerated from checker.py so it
            # cannot drift; the .md copy is asserted current by tests.
            markdown = refresh_reference_w_table(markdown, root=root)
        title = _first_heading(markdown, slug)
        guides.append((slug, title, markdown_to_html(markdown)))
    for doc in _DOCS:
        path = os.path.join(root, doc)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            body = markdown_to_html(f.read())
        project.append((doc[:-3].lower(), doc, body))
    examples_dir = os.path.join(root, "examples")
    if os.path.isdir(examples_dir):
        for name in sorted(os.listdir(examples_dir)):
            if not name.endswith(".whole"):
                continue
            with open(os.path.join(examples_dir, name),
                      encoding="utf-8") as f:
                source = f.read()
            body = (f"<h1>Example: {html.escape(name)}</h1>"
                    f"<pre><code>{html.escape(source)}</code></pre>")
            examples.append((f"example-{name[:-6]}", name, body))
    pages = guides + project + examples
    nav = '<a href="index.html">Index</a>' + "".join(
        f'<a href="{slug}.html">{html.escape(title)}</a>'
        for slug, title, _ in guides + project)

    def section(heading, group):
        if not group:
            return ""
        return f"<h2>{heading}</h2><ul>" + "".join(
            f'<li><a href="{slug}.html">{html.escape(title)}</a></li>'
            for slug, title, _ in group) + "</ul>"

    index_body = ("<h1>Whole <span>docs</span></h1>"
                  "<p>One graph declares the whole product; the compiler "
                  "refuses fragments. Start with the tutorial, keep the "
                  "reference open, and read the FAQ before believing any "
                  "claim, including ours.</p>"
                  + section("Guides", guides)
                  + section("Project", project)
                  + section("Examples", examples))
    written = []
    index_path = os.path.join(out_dir, "index.html")
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(_page("Index", index_body, nav))
    written.append(index_path)
    for slug, title, body in pages:
        path = os.path.join(out_dir, f"{slug}.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(_page(title, body, nav))
        written.append(path)
    return written
