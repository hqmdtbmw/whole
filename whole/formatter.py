"""Canonical formatter for .whole source (``whole fmt``).

One way to write each thing, enforced mechanically so agents and humans
stop diffing over whitespace:

- block headers ``kind Name [extends Parent] {`` with single spaces;
- fields indented two spaces, one per line, ``key: value``;
- fields in canonical key order per construct (the order AGENTS.md
  teaches: required fields first, then known optional fields, then any
  other keys alphabetically). Repeated keys (e.g. several ``invariant:``
  lines) stay together in their original relative order;
- list values ``[a, b, c]``; typed items ``name: Type modifier``;
- bare values with spaces are quoted (``rule: "every payment audited"``);
  quoted strings keep their exact contents;
- one blank line between blocks, except consecutive brace-less blocks
  (``actor Customer`` / ``actor Barber``) which stay grouped;
- an empty braced block collapses to the brace-less form;
- LF line endings, no trailing whitespace, exactly one trailing newline.

Comments (``#`` / ``//`` full-line comments, the only kind the parser
accepts) are preserved: a comment group stays attached to the block or
field that follows it, comments inside a block stay inside it (indented),
and trailing comments at end of file are kept. Whether a blank line
separated a comment group from the block below it is preserved (at most
one blank line), so file-header comments keep their breathing room.
Inline comments do not exist in .whole -- ``key: value # note`` parses
the ``# note`` as part of the value, and the formatter quotes it as such
rather than silently dropping text.

``use <capability>`` lines (registry expansion, handled before parsing
by the CLI) are preserved verbatim in place and never expanded here:
formatting must not change what a file means.

The formatter refuses source the parser refuses (ParseError, W000):
formatting a fragment you cannot parse would be guessing. Formatting
never changes the graph -- ``parse(format_source(s))`` equals
``parse(s)`` node for node, field for field (line numbers aside) --
and it is idempotent: ``format_source(format_source(s))`` is
``format_source(s)``.
"""
import argparse
import re
import sys

from .parser import BLOCK_RE, FIELD_RE, ParseError, parse

# Canonical field order per construct: required fields first (checker
# order), then the optional fields the toolchain actually reads.
# Keys not listed sort after these, alphabetically.
FIELD_ORDER = {
    "product": ["outcome", "non_goals", "targets"],
    "actor": [],
    "entity": ["fields", "lifecycle", "invariant", "privacy", "computed"],
    "operation": ["actor", "input", "inputs", "requires", "effect",
                  "failure", "offline"],
    "journey": ["steps", "empty", "error", "offline"],
    "surface": ["journeys", "design", "actors", "actor"],
    "design": ["palette", "type", "voice", "motion",
               "background", "ink", "accent", "font", "skin",
               "components", "native_override", "time_step",
               "component_budget"],
    "policy": ["rule"],
    "workflow": ["trigger", "on", "when", "cadence", "schedule",
                 "steps", "flow",
                 "failure", "on_failure", "retry", "retries",
                 "compensation", "compensate", "rollback"],
    "integration": ["provider", "system", "service",
                    "operations", "operation", "purpose",
                    "failure", "on_failure", "fallback"],
    "consent": ["actor", "actors", "granted_by", "by",
                "operations", "operation", "scope",
                "limits", "limit", "rule", "rules", "revocable"],
    "budget": ["metric", "measure", "limit", "max", "maximum", "value",
               "currency"],
    "unknown": ["blocks", "question", "safe_default"],
    "logic": ["input", "inputs", "output", "outputs", "result", "rule"],
    "view": ["entity", "filter", "group_by", "aggregate", "sort", "limit", "actor", "empty"],
    "algorithm": ["input", "inputs", "output", "outputs", "contract", "complexity", "implementation"],
}

_USE_RE = re.compile(r"^use\s+([A-Za-z_][\w-]*(?:@[\w.\-]+)?)\s*$")
# A bare (unquoted) value stays bare only if it is one plain token.
_BARE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_][\w.\-/@+]*$")
# Typed list item: name[?] [: Type[?] [modifiers...]]
# Type may be parameterised: List<Text> or Enum[win, draw, loss].
_TYPED_ITEM_RE = re.compile(
    r"^([A-Za-z_][\w]*\??)\s*:\s*"
    r"([A-Za-z_][\w]*(?:<[^>]+>|\[[^\]]*\])?\??)"
    r"((?:\s+[A-Za-z_][\w]*)*)$")


def _split_list_items(inner):
    """Split a list body on top-level commas only.

    Commas inside Enum[...] / List<...> or a quoted string belong to
    the item; splitting on them corrupted typed fields (rc4 fix).
    """
    items, depth, quote, current = [], 0, None, []
    for ch in inner:
        if quote:
            current.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[<":
            depth += 1
        elif ch in "]>":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            items.append("".join(current))
            current = []
            continue
        current.append(ch)
    items.append("".join(current))
    return items


def _format_list_item(item):
    item = item.strip().strip('"')
    m = _TYPED_ITEM_RE.match(item)
    if m:
        name, type_name, modifiers = m.groups()
        # Canonical comma spacing inside Enum[...] / List<...>.
        type_name = re.sub(r"\s*,\s*", ", ", type_name)
        mods = " ".join(modifiers.split())
        return f"{name}: {type_name}" + (f" {mods}" if mods else "")
    item = " ".join(item.split())
    if _BARE_TOKEN_RE.match(item):
        return item
    return f'"{item}"'


def format_value(raw):
    """Normalise one field value's text (the part after ``key:``).

    Mirrors parser._value: a [...] list, a "..." string, or a bare word.
    The parsed value is unchanged; only spacing/quoting is canonicalised.
    """
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return "[]"
        items = [_format_list_item(i)
                 for i in _split_list_items(inner) if i.strip()]
        return "[" + ", ".join(items) + "]"
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        return raw  # string contents are semantics; keep them exact
    collapsed = " ".join(raw.split())
    if _BARE_TOKEN_RE.match(collapsed):
        return collapsed
    return f'"{collapsed}"'


class _Field:
    __slots__ = ("key", "value", "comments")

    def __init__(self, key, value, comments):
        self.key = key
        self.value = value
        self.comments = comments


class _Block:
    __slots__ = ("kind", "name", "extends", "fields", "comments",
                 "blank_after_comments", "trailing_comments", "use")

    def __init__(self, kind, name, extends, comments, blank_after_comments):
        self.kind = kind
        self.name = name
        self.extends = extends
        self.fields = []
        self.comments = comments
        self.blank_after_comments = blank_after_comments
        self.trailing_comments = []  # comments before the closing brace
        self.use = None  # set instead of kind/name for `use x` lines


def _scan(source):
    """Split source into blocks with their comments attached.

    Assumes parse() already accepted the source (with `use` lines
    neutralised), so this only has to classify lines, not validate.
    Returns (blocks, trailing_comments, trailing_blank_after_comments).
    """
    blocks = []
    pending_comments = []
    pending_blank = False  # blank line seen after pending comments
    current = None
    for raw_line in source.splitlines():
        line = raw_line.strip()
        if not line:
            if pending_comments:
                pending_blank = True
            continue
        if line.startswith("#") or line.startswith("//"):
            # Normalise comment marker spacing: "#text" -> "# text",
            # "//text" -> "// text"; a bare "#" stays "#".
            marker = "#" if line.startswith("#") else "//"
            text = line[len(marker):].strip()
            comment = f"{marker} {text}" if text else marker
            pending_comments.append(comment)
            pending_blank = False
            continue
        if current is not None:
            if line == "}":
                current.trailing_comments = pending_comments
                blocks.append(current)
                current = None
            else:
                m = FIELD_RE.match(line)
                current.fields.append(
                    _Field(m.group(1), format_value(m.group(2)),
                           pending_comments))
            pending_comments, pending_blank = [], False
            continue
        use = _USE_RE.match(line)
        if use:
            block = _Block(None, None, None, pending_comments, pending_blank)
            block.use = use.group(1)
            blocks.append(block)
            pending_comments, pending_blank = [], False
            continue
        m = BLOCK_RE.match(line)
        kind, name, extends, brace = m.groups()
        block = _Block(kind, name, extends, pending_comments, pending_blank)
        pending_comments, pending_blank = [], False
        if brace:
            current = block
        else:
            blocks.append(block)
    return blocks, pending_comments, pending_blank


def _ordered_fields(block):
    order = FIELD_ORDER.get(block.kind, [])
    rank = {key: i for i, key in enumerate(order)}

    def sort_key(indexed):
        index, field = indexed
        if field.key in rank:
            return (0, rank[field.key], index)
        return (1, field.key, index)

    return [f for _, f in sorted(enumerate(block.fields), key=sort_key)]


def _render_block(block):
    lines = list(block.comments)
    if block.comments and block.blank_after_comments:
        lines.append("")
    if block.use is not None:
        lines.append(f"use {block.use}")
        return lines, False
    header = f"{block.kind} {block.name}"
    if block.extends:
        header += f" extends {block.extends}"
    fields = _ordered_fields(block)
    if not fields and not block.trailing_comments:
        lines.append(header)
        return lines, False
    lines.append(header + " {")
    for field in fields:
        lines.extend(f"  {c}" for c in field.comments)
        lines.append(f"  {field.key}: {field.value}")
    lines.extend(f"  {c}" for c in block.trailing_comments)
    lines.append("}")
    return lines, True


def format_source(source):
    """Return the canonical formatting of .whole ``source``.

    Raises ParseError (W000) if the source does not parse; `use` lines
    are preserved and do not need the registry to format.
    """
    # Validate with the real parser; `use` lines are registry syntax the
    # parser never sees (the CLI expands them first), so neutralise them
    # for validation only.
    validation = "\n".join(
        "# use" if _USE_RE.match(line.strip()) else line
        for line in source.splitlines())
    parse(validation)

    blocks, trailing_comments, _ = _scan(source)
    out = []
    prev_braced = False
    prev_use = False
    for block in blocks:
        lines, braced = _render_block(block)
        # Blank line between blocks, except consecutive brace-less
        # blocks and consecutive `use` lines, which stay grouped.
        if out and (prev_braced or braced or block.comments
                    or (block.use is not None) != prev_use):
            out.append("")
        out.extend(lines)
        prev_braced = braced
        prev_use = block.use is not None
    if trailing_comments:
        if out and prev_braced:
            out.append("")
        out.extend(trailing_comments)
    if not out:
        return ""
    return "\n".join(out) + "\n"


def is_formatted(source):
    """True if ``source`` is already in canonical form."""
    return format_source(source) == source


def main(argv=None, stdin=None, stdout=None, stderr=None):
    """Entry point for `whole fmt [file] [--check] [--write]`.

    No file (or ``-``) reads stdin and writes stdout. ``--check``
    writes nothing and exits 1 if the input is not canonical.
    ``--write`` rewrites the file in place. Parse errors exit 2.
    """
    ap = argparse.ArgumentParser(
        prog="whole fmt",
        description="Format .whole source canonically.")
    ap.add_argument("file", nargs="?", default=None,
                    help=".whole file to format (default: stdin)")
    ap.add_argument("--check", action="store_true",
                    help="exit 1 without writing if not already formatted")
    ap.add_argument("--write", "-w", action="store_true",
                    help="rewrite the file in place")
    args = ap.parse_args(argv)
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr

    if args.write and (not args.file or args.file == "-"):
        print("whole fmt: --write needs a file path", file=stderr)
        return 2
    try:
        if args.file and args.file != "-":
            with open(args.file, encoding="utf-8") as f:
                source = f.read()
        else:
            source = stdin.read()
    except OSError as e:
        print(f"whole fmt: cannot read {args.file!r}: {e.strerror or e}",
              file=stderr)
        return 2
    try:
        formatted = format_source(source)
    except ParseError as e:
        diag = e.diagnostic()
        print(f"whole fmt: {diag['code']} line {diag['line']}: "
              f"{diag['message']}", file=stderr)
        return 2
    if args.check:
        if formatted != source:
            print(f"{args.file or '<stdin>'}: not formatted", file=stderr)
            return 1
        return 0
    if args.write:
        if formatted != source:
            try:
                with open(args.file, "w", encoding="utf-8") as f:
                    f.write(formatted)
            except OSError as e:
                print(f"whole fmt: cannot write {args.file!r}: "
                      f"{e.strerror or e}", file=stderr)
                return 2
        return 0
    stdout.write(formatted)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
