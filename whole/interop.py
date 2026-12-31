"""Import / eject: Whole's two doors to the conventional world.

Whole is not a lock-in. This module is the proof, in both directions:

- :func:`import_openapi` turns an OpenAPI 3 / JSON API description into
  ``.whole`` source. Paths and operations become ``operation`` blocks,
  component schemas become ``entity`` blocks, ``info.title`` becomes the
  ``product``. Anything the spec cannot decide -- who the real actors
  are and how they sign in, which payment provider moves the money,
  what lifecycle/privacy/design defaults should really be -- is stated
  as an explicit ``unknown`` with a question, never silently invented.
  The defaults that are filled in (actor placeholder, failure/offline
  branches, lifecycle, privacy, design tokens) are labelled "imported
  default" in the source so a human reviews them, and they are chosen
  so the imported program checks with 0 errors.

- :func:`eject` turns a Whole graph into conventional, readable code a
  human team can own outright: a Python standard-library server
  (``server.py``) whose operations are HTTP endpoints, a ``domain.py``
  with one named function per operation and per entity (validation,
  permission and audit written out, not minified), a static web
  front-end (``static/index.html`` + ``styles.css`` + ``app.js``), the
  source graph (``whole-graph.json``) and a ``README.md`` explaining
  ownership. The ejected code has **no dependency on Whole** -- delete
  Whole and it still runs: ``python3 server.py --port 8765``.
  ``TODO(owner)`` markers appear only where a human decision remains
  (real identity/auth, durable persistence, a payment provider, and
  the graph's own open ``unknown`` questions).

Zero dependencies: Python standard library only, like the rest of
Whole. This module deliberately reads the graph dict directly instead
of importing the generator/runtime, so ejected semantics stay stable
even as those modules evolve. Effect interpretation mirrors the
documented lowering grammar: ``create <Entity> [with status <state>]``,
``move <Entity> to <state>``, ``mark <Entity> <state-or-flag>``;
``read``/``update <Entity>`` (as produced by the importer) read or
patch records; any other effect is an audited event.
"""
import html
import json
import keyword as _keyword
import os
import pprint
import re
import textwrap

__all__ = ["eject", "import_openapi", "OpenAPIImportError"]


class OpenAPIImportError(ValueError):
    """The OpenAPI document cannot be imported; message says why."""


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------

_MONEY_RE = re.compile(
    r"\b(pay|pays|paid|payment|payments|charge|charges|charged|refund|"
    r"refunds|payout|payouts|debit|billing|checkout)\b", re.I)
_TERMINAL_STATES = ("cancelled", "canceled", "void", "deleted", "archived",
                    "no_show", "discharged", "completed", "fulfilled")


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(value):
    if value is None:
        return ""
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return str(value)


def _clean_text(value, limit=300):
    """One-line prose safe inside a quoted .whole string."""
    text = re.sub(r"\s+", " ", _text(value)).strip()
    text = text.replace('"', "'").replace("\\", "/")
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + "…"
    return text


def _snake(name):
    """BookHaircut / petId / starts-at -> book_haircut / pet_id / starts_at."""
    text = re.sub(r"[^A-Za-z0-9]+", "_", _text(name)).strip("_")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return re.sub(r"_+", "_", text).lower() or "value"


def _pascal(name):
    """pet clinic API / create_pet -> PetClinicApi / CreatePet."""
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", _text(name)) if p]
    # split camelCase humps inside each part: createPet -> Create Pet
    words = []
    for part in parts:
        words.extend(re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+",
                                part) or [part])
    out = "".join(w[:1].upper() + w[1:] for w in words)
    if not out or out[0].isdigit():
        out = "Imported" + out
    return out


def _token(value, fallback="value"):
    """A bare .whole list item: [a-z0-9_] only."""
    token = _snake(value)
    return token if re.fullmatch(r"[a-z_][a-z0-9_]*", token) else fallback


def _humanize(name):
    spaced = _snake(name).replace("_", " ")
    return spaced[:1].upper() + spaced[1:] if spaced else spaced


def _unique(name, taken):
    candidate, n = name, 2
    while candidate in taken:
        candidate = f"{name}{n}"
        n += 1
    taken.add(candidate)
    return candidate


def _is_money(*texts):
    joined = " ".join(_text(t) for t in texts)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", joined)
    return bool(_MONEY_RE.search(spaced))


# ---------------------------------------------------------------------------
# Import: OpenAPI 3 -> .whole source
# ---------------------------------------------------------------------------

_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head",
                 "options", "trace")
_METHOD_VERB = {"get": "Get", "post": "Create", "put": "Update",
                "patch": "Update", "delete": "Delete", "head": "Check",
                "options": "Describe", "trace": "Trace"}


def _load_spec(spec):
    """Accept a dict, a path to a JSON file, or a JSON string."""
    if isinstance(spec, dict):
        return spec
    if isinstance(spec, (str, os.PathLike)):
        text = str(spec)
        if isinstance(spec, str) and text.lstrip().startswith("{"):
            try:
                return json.loads(text)
            except json.JSONDecodeError as exc:
                raise OpenAPIImportError(
                    f"OpenAPI JSON string does not parse: {exc}") from exc
        try:
            with open(spec, encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError) as exc:
            raise OpenAPIImportError(
                f"cannot read OpenAPI file {spec!r}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise OpenAPIImportError(
                f"OpenAPI file {spec!r} is not valid JSON: {exc} "
                "(YAML specs must be converted to JSON first)") from exc
    raise OpenAPIImportError(
        f"expected an OpenAPI dict or a path to a JSON file, "
        f"got {type(spec).__name__}")


def _resolve_ref(spec, node, seen=()):
    """Resolve a local ``$ref`` (``#/components/...``); pass others through."""
    if not isinstance(node, dict) or "$ref" not in node:
        return node
    ref = node["$ref"]
    if not isinstance(ref, str) or not ref.startswith("#/"):
        raise OpenAPIImportError(
            f"unsupported $ref {ref!r}: only local refs like "
            "'#/components/schemas/Pet' can be imported")
    if ref in seen:
        raise OpenAPIImportError(f"circular $ref {ref!r} in OpenAPI spec")
    target = spec
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(target, dict) or part not in target:
            raise OpenAPIImportError(
                f"$ref {ref!r} does not resolve inside the spec")
        target = target[part]
    merged = dict(_resolve_ref(spec, target, seen + (ref,)))
    for key, value in node.items():        # sibling keys win (OpenAPI 3.1)
        if key != "$ref":
            merged[key] = value
    return merged


def _schema_properties(spec, schema, _seen=(), _depth=0):
    """(properties dict, required list) for an object schema, allOf-aware."""
    if _depth > 50:
        raise OpenAPIImportError(
            "OpenAPI schema allOf nesting deeper than 50 levels")
    schema = _resolve_ref(spec, schema or {})
    if not isinstance(schema, dict):
        return {}, []
    if id(schema) in _seen:
        raise OpenAPIImportError(
            "circular allOf composition in OpenAPI schema")
    _seen = _seen + (id(schema),)
    properties, required = {}, []
    for part in _as_list(schema.get("allOf")):
        sub_props, sub_required = _schema_properties(
            spec, part, _seen, _depth + 1)
        properties.update(sub_props)
        required.extend(r for r in sub_required if r not in required)
    for name, prop in (schema.get("properties") or {}).items():
        properties[name] = prop
    for name in schema.get("required") or []:
        if name not in required:
            required.append(name)
    return properties, required


def _ref_entity_name(node):
    """'#/components/schemas/Pet' -> 'Pet', else None."""
    if isinstance(node, dict):
        ref = node.get("$ref", "")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            return _pascal(ref.rsplit("/", 1)[-1])
    return None


def _entity_from_schema(spec, raw_name, schema):
    """One component schema -> entity facts, or None if not an object."""
    schema = _resolve_ref(spec, schema)
    if not isinstance(schema, dict):
        return None
    properties, required = _schema_properties(spec, schema)
    if not properties and schema.get("type") not in (None, "object"):
        return None                      # enum / primitive / array alias
    fields, renamed = [], {}
    for prop in properties:
        field = _token(prop)
        if field != prop:
            renamed[prop] = field
        if field not in fields:
            fields.append(field)
    # lifecycle: a status/state enum is real data; anything else is an
    # imported default the human must review (see the unknowns emitted).
    lifecycle, lifecycle_from_spec = None, False
    for prop in ("status", "state"):
        prop_schema = _resolve_ref(spec, properties.get(prop) or {})
        enum = prop_schema.get("enum") if isinstance(prop_schema, dict) else None
        if enum:
            lifecycle = [_token(v) for v in enum]
            lifecycle_from_spec = True
            break
    if not lifecycle:
        lifecycle = ["active", "archived"]
    if "status" not in fields:
        fields.append("status")
    if not fields:
        fields = ["id", "status"]
    invariants = []
    required_fields = [_token(r) for r in required]
    if required_fields:
        invariants.append(
            "required fields (" + ", ".join(required_fields) +
            ") are always present (imported from the OpenAPI schema)")
    if "id" in fields:
        invariants.append("id is unique and never reused "
                          "(imported default, review)")
    if not invariants:
        invariants.append("records are never silently overwritten "
                          "(imported default, review)")
    return {
        "name": _pascal(raw_name), "raw_name": raw_name, "fields": fields,
        "renamed": renamed, "lifecycle": lifecycle,
        "lifecycle_from_spec": lifecycle_from_spec,
        "invariants": invariants, "required": required_fields,
        "description": _clean_text(schema.get("description", "")),
    }


def _singular(word):
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _operation_name(method, path, operation, taken):
    if operation.get("operationId"):
        return _unique(_pascal(operation["operationId"]), taken)
    segments = [s for s in path.split("/") if s and not s.startswith("{")]
    has_id = any(s.startswith("{") for s in path.split("/"))
    if method == "get" and not has_id:
        resource = _pascal(segments[-1]) if segments else "Resources"
        return _unique("List" + resource, taken)
    resource = _pascal(_singular(segments[-1])) if segments else "Resource"
    verb = _METHOD_VERB.get(method, "Call")
    return _unique(verb + resource, taken)


def _operation_inputs(spec, path_item, operation):
    """Parameter + request-body property names, snake_cased, de-duplicated.

    Returns (inputs, renamed, body_schema, optional) where `optional`
    names the inputs the spec marks optional -- Whole inputs are
    required, so the importer labels them for human review instead of
    silently dropping or silently requiring them.
    """
    inputs, renamed, optional = [], {}, []
    parameters = list(path_item.get("parameters") or []) + \
        list(operation.get("parameters") or [])
    for raw in parameters:
        param = _resolve_ref(spec, raw)
        if not isinstance(param, dict) or not param.get("name"):
            continue
        if param.get("in") == "header" and \
                _snake(param["name"]) in ("authorization", "api_key", "x_api_key"):
            continue                     # auth is the AuthModel unknown
        field = _token(param["name"])
        if field != param["name"]:
            renamed[param["name"]] = field
        if field not in inputs:
            inputs.append(field)
        if not param.get("required") and param.get("in") != "path" \
                and field not in optional:
            optional.append(field)
    body = _resolve_ref(spec, operation.get("requestBody") or {})
    content = (body.get("content") or {}) if isinstance(body, dict) else {}
    media = content.get("application/json") or next(iter(content.values()), {})
    schema = media.get("schema") if isinstance(media, dict) else None
    if schema is not None:
        properties, required_props = _schema_properties(spec, schema)
        if properties:
            if _ref_entity_name(schema):
                # A whole-entity request body: id/status are assigned by
                # the server on create, not supplied by the caller.
                properties = {k: v for k, v in properties.items()
                              if _token(k) not in ("id", "status")}
            for prop in properties:
                field = _token(prop)
                if field != prop:
                    renamed[prop] = field
                if field not in inputs:
                    inputs.append(field)
                if required_props and prop not in required_props \
                        and field not in optional:
                    optional.append(field)
        elif "body" not in inputs:
            inputs.append("body")
    return inputs, renamed, schema, optional


def _path_entity(path, entities_by_name):
    """The entity a path talks about: /pets/{petId} -> Pet, if declared."""
    segments = [s for s in path.split("/") if s and not s.startswith("{")]
    for segment in reversed(segments):
        for candidate in (_pascal(segment), _pascal(_singular(segment))):
            if candidate in entities_by_name:
                return entities_by_name[candidate]
    return None


def _effect_for(method, path, operation, body_schema, entity):
    """Executable effect text; only declared entities are named."""
    body_entity = _ref_entity_name(body_schema)
    target = None
    if body_entity and entity is not None and body_entity == entity["name"]:
        target = entity
    elif entity is not None:
        target = entity
    has_id = any(s.startswith("{") for s in path.split("/"))
    if target is None:
        summary = _clean_text(operation.get("summary", ""))
        return summary or f"record the {method.upper()} {path} request " \
                          "and return the API response"
    name = target["name"]
    if method == "post":
        initial = target["lifecycle"][0]
        return f"create {name} with status {initial}"
    if method == "delete":
        for state in ("archived", "deleted", "cancelled"):
            if state in target["lifecycle"]:
                return f"move {name} to {state}"
        return f"mark {name} deleted"
    if method in ("put", "patch"):
        return f"update {name} fields from the request"
    if method == "get" and has_id:
        return f"read one {name} record by id and return it"
    if method == "get":
        return f"read {name} records and return them"
    return f"record the {method.upper()} {path} request against {name}"


def _failure_for(operation):
    responses = operation.get("responses") or {}
    for code in sorted(responses, key=str):
        if str(code)[:1] in ("4", "5") or str(code) == "default":
            response = responses[code] or {}
            description = _clean_text(response.get("description", ""))
            if description:
                return (f"ApiError{code}: {description}; show the error, "
                        "keep the entered data, offer retry")
    return ("RequestFailed: show the API error and offer retry, "
            "never lose the entered data (imported default)")


def _offline_for(method, money):
    if money:
        return ("do not move money offline; queue the request and confirm "
                "on reconnect (imported default)")
    if method == "get":
        return ("show the last synced data and say it may be stale "
                "(imported default)")
    if method == "delete":
        return ("queue the deletion and apply it on reconnect, showing "
                "the pending state honestly (imported default)")
    return ("queue the request on device and reconcile on reconnect, "
            "earliest confirmation wins (imported default)")


def import_openapi(spec_dict_or_path):
    """Import an OpenAPI 3 description as ``.whole`` source text.

    Args:
        spec_dict_or_path: the parsed OpenAPI document (dict), a path to
            a JSON OpenAPI file, or a JSON string. YAML must be converted
            to JSON first.

    Returns:
        ``.whole`` source (str) that parses and checks with 0 errors
        (open ``unknown`` blocks still warn, by design). Mapping:
        ``info.title``/``description`` -> ``product`` (targets
        ``[web, server, agent_mcp]``); ``components.schemas`` objects ->
        ``entity`` blocks (properties -> fields, a ``status``/``state``
        enum -> lifecycle, required properties -> invariant, privacy an
        explicitly labelled imported default); each path operation ->
        an ``operation`` (``operationId`` -> name, parameters + request
        body properties -> inputs, method + resource -> effect such as
        ``create Pet with status registered``, first 4xx/5xx response ->
        failure branch, method-appropriate offline branch, original
        route kept in a ``source:`` field). A placeholder ``actor
        ApiUser`` stands in for real actors; money-moving operations
        also emit ``policy Money`` and a ``consent`` node. One imported
        journey/design/surface wires the product together with labelled
        placeholder design decisions.

    Raises:
        OpenAPIImportError: the document is not OpenAPI 3, has no
            ``info.title``, no ``paths``/operations, an unresolvable or
            external ``$ref``, or is not readable JSON. The message
            names the exact problem.
    """
    spec = _load_spec(spec_dict_or_path)
    if not isinstance(spec, dict):
        raise OpenAPIImportError(
            f"OpenAPI document must be a JSON object, got "
            f"{type(spec).__name__}")
    version = str(spec.get("openapi", ""))
    if not version.startswith("3."):
        hint = (" Swagger/OpenAPI 2.0 documents must be converted to "
                "OpenAPI 3 first." if spec.get("swagger") else "")
        raise OpenAPIImportError(
            f"expected an OpenAPI 3 document (openapi: 3.x), got "
            f"openapi={spec.get('openapi')!r}.{hint}")
    info = spec.get("info")
    if not isinstance(info, dict) or not str(info.get("title", "")).strip():
        raise OpenAPIImportError(
            "OpenAPI document is missing info.title; the product name "
            "and outcome cannot be imported without it")
    paths = spec.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise OpenAPIImportError(
            "OpenAPI document has no paths; there are no operations "
            "to import")

    title = str(info["title"]).strip()
    product_name = _pascal(title)
    outcome = _clean_text(info.get("description", "")) or (
        f"{title}: every operation in the imported API is available "
        "from one place, online or offline (imported outcome, review)")

    # -- entities -------------------------------------------------------
    schemas = ((spec.get("components") or {}).get("schemas") or {})
    entities, taken_entities, skipped_schemas = [], set(), []
    for raw_name, schema in schemas.items():
        if _pascal(raw_name) in ("Error", "Errors", "Problem",
                                 "ProblemDetails"):
            skipped_schemas.append(raw_name)   # error envelope, not data
            continue
        entity = _entity_from_schema(spec, raw_name, schema)
        if entity is None:
            skipped_schemas.append(raw_name)
            continue
        entity["name"] = _unique(entity["name"], taken_entities)
        entities.append(entity)
    entities_by_name = {e["name"]: e for e in entities}

    # -- operations -----------------------------------------------------
    operations, taken_ops = [], set()
    for path, raw_item in paths.items():
        path_item = _resolve_ref(spec, raw_item)
        if not isinstance(path_item, dict):
            raise OpenAPIImportError(
                f"path {path!r} is not an object of HTTP operations")
        for method in _HTTP_METHODS:
            operation = path_item.get(method)
            if operation is None:
                continue
            if not isinstance(operation, dict):
                raise OpenAPIImportError(
                    f"{method.upper()} {path} is not an operation object")
            name = _operation_name(method, path, operation, taken_ops)
            inputs, renamed, body_schema, optional = _operation_inputs(
                spec, path_item, operation)
            entity = _path_entity(path, entities_by_name)
            body_entity = _ref_entity_name(body_schema)
            if entity is None and body_entity in entities_by_name:
                entity = entities_by_name[body_entity]
            effect = _effect_for(method, path, operation, body_schema, entity)
            money = _is_money(name, path, operation.get("summary", ""), effect)
            operations.append({
                "name": name, "method": method, "path": path,
                "summary": _clean_text(operation.get("summary", "")),
                "inputs": inputs or ["request_id"],
                "inputs_placeholder": not inputs, "optional": optional,
                "renamed": renamed, "effect": effect, "money": money,
                "failure": _failure_for(operation),
                "offline": _offline_for(method, money),
            })
    if not operations:
        raise OpenAPIImportError(
            "OpenAPI paths contain no HTTP operations to import")
    money_ops = [op["name"] for op in operations if op["money"]]
    security = ((spec.get("components") or {}).get("securitySchemes")
                or {})
    schemes = ", ".join(sorted(security)) or "none declared"

    # -- render .whole source -------------------------------------------
    lines = [
        f"# Imported from OpenAPI 3: {title} "
        f"(version {info.get('version', 'unspecified')}).",
        "# Operations, entities and fields below come from the spec.",
        "# Anything marked 'imported default' is a placeholder a human",
        "# must review; undecidable scope is an explicit unknown block,",
        "# never a silent guess. Run: python3 -m whole check <this file>",
    ]
    if skipped_schemas:
        lines.append("# Schemas not imported as entities (error envelopes "
                     "or non-objects): " + ", ".join(skipped_schemas))
    lines += [
        "",
        f"product {product_name} {{",
        f'  outcome: "{outcome}"',
        "  non_goals: [inventing_scope_beyond_the_imported_api]",
        "  targets: [web, server, agent_mcp]",
        "}",
        "",
        "# Placeholder actor: the spec declares security schemes "
        f"({schemes}) but not",
        "# who the real people/roles are. See unknown AuthModel below.",
        "actor ApiUser",
        "",
    ]
    for entity in entities:
        if entity["description"]:
            lines.append(f"# {entity['description']}")
        if entity["renamed"]:
            pairs = ", ".join(f"{old} -> {new}"
                              for old, new in entity["renamed"].items())
            lines.append(f"# imported from schema {entity['raw_name']}; "
                         f"renamed fields: {pairs}")
        if not entity["lifecycle_from_spec"]:
            lines.append("# lifecycle is an imported default: the schema "
                         "declares no status enum")
        lines += [
            f"entity {entity['name']} {{",
            f"  fields: [{', '.join(entity['fields'])}]",
            f"  lifecycle: [{', '.join(entity['lifecycle'])}]",
        ]
        for invariant in entity["invariants"]:
            lines.append(f'  invariant: "{invariant}"')
        lines += [
            '  privacy: "visible only to authenticated ApiUser actors '
            '(imported default, review before launch)"',
            "}",
            "",
        ]
    for op in operations:
        if op["summary"]:
            lines.append(f"# {op['summary']}")
        if op["renamed"]:
            pairs = ", ".join(f"{old} -> {new}"
                              for old, new in op["renamed"].items())
            lines.append(f"# renamed inputs: {pairs}")
        if op["inputs_placeholder"]:
            lines.append("# no parameters or request body in the spec; "
                         "request_id is a placeholder input")
        if op["optional"]:
            lines.append("# optional in the spec (Whole inputs are "
                         "required; review): "
                         + ", ".join(op["optional"]))
        lines += [
            f"operation {op['name']} {{",
            "  actor: ApiUser",
            f"  input: [{', '.join(op['inputs'])}]",
            f'  effect: "{op["effect"]}"',
            f'  failure: "{op["failure"]}"',
            f'  offline: "{op["offline"]}"',
            f'  source: "{op["method"].upper()} {op["path"]}"',
            "}",
            "",
        ]
    steps = ", ".join(op["name"] for op in operations)
    lines += [
        "# Imported wiring so the product is whole, not fragments.",
        "# Split this journey and replace the design decisions with real",
        "# ones; see unknown ReviewImportedDefaults below.",
        "journey ImportedFlow {",
        f"  steps: [{steps}]",
        '  empty: "nothing here yet: explain what will appear and offer '
        'the first action, never a dead end (imported default)"',
        '  error: "the API refused: show its message, keep entered data, '
        'offer retry (imported default)"',
        '  offline: "show last synced data honestly and queue writes '
        'for reconnect (imported default)"',
        "}",
        "",
        "design ImportedDesign {",
        '  palette: "plain white ground, near-black ink, one blue accent '
        '(imported placeholder, decide for real)"',
        '  type: "one readable sans for headlines and body; five sizes '
        'maximum (imported placeholder)"',
        '  voice: "direct and plain; every label says what happens next '
        '(imported placeholder)"',
        '  motion: "fast and physical; confirmation lands with weight '
        '(imported placeholder)"',
        '  background: "#FFFFFF"',
        '  ink: "#111111"',
        '  accent: "#0057B8"',
        '  font: "system-ui, sans-serif"',
        "}",
        "",
        "surface WebApp {",
        "  journeys: [ImportedFlow]",
        "  design: ImportedDesign",
        "  actors: [ApiUser]",
        "}",
        "",
        "policy Access {",
        '  rule: "authenticated ApiUser actors only until real actors '
        'and permissions are decided (imported default)"',
        "}",
        "",
    ]
    if money_ops:
        lines += [
            "policy Money {",
            '  rule: "every payment audited; idempotent charges; refunds '
            'need a named human approver (imported default)"',
            "}",
            "",
            "consent PaymentConsent {",
            "  actor: ApiUser",
            f"  operations: [{', '.join(money_ops)}]",
            '  limits: "only the amount the user confirmed, revocable '
            'anytime (imported default)"',
            "}",
            "",
        ]
    all_ops = ", ".join(op["name"] for op in operations)
    lines += [
        "unknown AuthModel {",
        f"  blocks: [{all_ops}]",
        f'  question: "Who are the real actors and how do they sign in? '
        f"The spec declares security schemes ({schemes}) but no people "
        'or roles; ApiUser is only a placeholder."',
        "  safe_default: authenticated_api_user_only",
        "}",
        "",
        "unknown ReviewImportedDefaults {",
        "  blocks: [WebApp]",
        '  question: "Which imported defaults are wrong for this product: '
        "entity lifecycles without a status enum, privacy, the single "
        'ImportedFlow journey, and the placeholder design decisions?"',
        "  safe_default: keep_imported_defaults_until_reviewed",
        "}",
        "",
    ]
    if money_ops:
        lines += [
            "unknown PaymentProvider {",
            f"  blocks: [{', '.join(money_ops)}]",
            '  question: "Which payment provider actually moves the '
            "money, in which currency, and who approves refunds? The "
            'API shape alone cannot decide this."',
            "  safe_default: record_only_no_real_charge",
            "}",
            "",
        ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Eject: Whole graph -> conventional code a human team owns
# ---------------------------------------------------------------------------

_BUILTINS = {"list", "dict", "set", "type", "id", "input", "format",
             "filter", "map", "sum", "min", "max", "open", "print",
             "range", "str", "int", "float", "bool", "object", "hash",
             "next", "iter", "len", "all", "any", "vars", "dir"}


def _func_stem(name, taken, suffix):
    stem = _snake(name)
    if _keyword.iskeyword(stem) or stem in _BUILTINS:
        stem = f"{stem}_{suffix}"
    return _unique(stem, taken)


def _nodes(graph, kind):
    return [n for n in graph.get("nodes", []) if n.get("kind") == kind]


def _parse_effect(effect, entity_names):
    """Executable intent of a declared effect (mirrors the documented
    lowering grammar; only declared entities are recognised)."""
    text = _text(effect)
    by_lower = {n.lower(): n for n in entity_names}
    out = {"kind": "event", "entity": None, "to_state": None,
           "initial_status": None, "single": False}
    match = re.search(r"\bcreate\s+(?:a\s+|an\s+|the\s+|new\s+)?(\w+)",
                      text, re.I)
    if match and match.group(1).lower() in by_lower:
        out.update(kind="create", entity=by_lower[match.group(1).lower()])
        status = re.search(r"\b(?:with\s+)?status\s+(\w+)", text, re.I)
        if status:
            out["initial_status"] = status.group(1)
        return out
    match = re.search(r"\bmove\s+(?:a\s+|an\s+|the\s+)?(\w+)\s+to\s+(\w+)",
                      text, re.I)
    if match and match.group(1).lower() in by_lower:
        out.update(kind="move", entity=by_lower[match.group(1).lower()],
                   to_state=match.group(2))
        return out
    match = re.search(r"\bmark\s+(?:a\s+|an\s+|the\s+)?(\w+)\s+(\w+)",
                      text, re.I)
    if match and match.group(1).lower() in by_lower:
        out.update(kind="mark", entity=by_lower[match.group(1).lower()],
                   to_state=match.group(2))
        return out
    # read/update: the entity may be any later word in the effect
    verb = re.search(r"\b(read|list|get|fetch|update|edit|patch)\b",
                     text, re.I)
    if verb:
        for word in re.findall(r"[A-Za-z_]\w*", text[verb.end():]):
            if word.lower() in by_lower:
                kind = "update" if verb.group(1).lower() in (
                    "update", "edit", "patch") else "read"
                out.update(kind=kind,
                           entity=by_lower[word.lower()],
                           single=bool(re.search(r"\bone\b", text, re.I)))
                return out
    return out


def _guard_keys(inputs, entity):
    """Duplicate-guard keys derived from the entity invariant, or None.

    "unique/duplicate" invariants guard on the fields they name (when
    those fields are operation inputs); "no two/overlap" invariants
    guard on the full input combination. Anything else allows repeats.
    """
    if entity is None:
        return None
    invariants = [_text(i).lower() for i in entity["invariants"]]
    for invariant in invariants:
        if "unique" in invariant or "duplicate" in invariant:
            named = [f for f in entity["fields"]
                     if f in inputs
                     and re.search(r"\b" + re.escape(f.lower()) + r"\b",
                                   invariant)]
            return named or None
    if any("no two" in i or "overlap" in i for i in invariants):
        return list(inputs)
    return None


def _graph_context(graph):
    """Normalise a graph dict into the facts the ejector renders."""
    if not isinstance(graph, dict) or not isinstance(
            graph.get("nodes"), list):
        raise ValueError(
            "eject() needs a Whole graph dict with a 'nodes' list, as "
            "produced by whole.parser.parse()")
    products = _nodes(graph, "product")
    product = products[0] if products else {"name": "Product", "fields": {}}
    pfields = product.get("fields") or {}

    actors = [{"name": a["name"], "extends": a.get("extends")}
              for a in _nodes(graph, "actor")]

    entities, taken_stems = [], set()
    for node in _nodes(graph, "entity"):
        fields = node.get("fields") or {}
        entities.append({
            "name": node["name"],
            "stem": _func_stem(node["name"], taken_stems, "entity"),
            "fields": [str(f) for f in _as_list(fields.get("fields"))],
            "lifecycle": [str(s) for s in _as_list(fields.get("lifecycle"))],
            "invariants": [_text(i) for i in _as_list(fields.get("invariant"))],
            "privacy": _text(fields.get("privacy")),
        })
    entities_by_name = {e["name"]: e for e in entities}

    consents = []
    for node in _nodes(graph, "consent"):
        fields = node.get("fields") or {}
        consents.append({
            "name": node["name"],
            "actor": _text(fields.get("actor") or fields.get("actors")),
            "operations": [str(o) for o in _as_list(
                fields.get("operations") or fields.get("operation")
                or fields.get("scope"))],
            "limits": _text(fields.get("limits") or fields.get("limit")
                            or fields.get("rule")),
        })
    consent_ops = {op for c in consents for op in c["operations"]}

    operations, taken_funcs = [], set()
    for node in _nodes(graph, "operation"):
        fields = node.get("fields") or {}
        inputs = [str(i) for i in _as_list(fields.get("input"))]
        effect = _parse_effect(fields.get("effect"),
                               list(entities_by_name))
        entity = entities_by_name.get(effect["entity"])
        if effect["kind"] == "create" and not effect["initial_status"] \
                and entity and entity["lifecycle"]:
            effect["initial_status"] = entity["lifecycle"][0]
        operations.append({
            "name": node["name"],
            "func": _func_stem(node["name"], taken_funcs, "operation"),
            "actor": _text(fields.get("actor")),
            "inputs": inputs,
            "effect_text": _text(fields.get("effect")),
            "effect": effect, "entity": entity,
            "failure": _text(fields.get("failure")),
            "offline": _text(fields.get("offline")),
            "requires": _text(fields.get("requires")),
            "source": _text(fields.get("source")),
            "money": _is_money(node["name"], fields.get("effect")),
            "consent": node["name"] in consent_ops
                       or bool(fields.get("consent")),
            "guard_keys": _guard_keys(inputs, entity)
                          if effect["kind"] == "create" else None,
        })

    def _simple(kind):
        return [{"name": n["name"], "fields": n.get("fields") or {}}
                for n in _nodes(graph, kind)]

    designs = _simple("design")
    return {
        "product": {
            "name": product["name"],
            "outcome": _text(pfields.get("outcome")),
            "targets": [str(t) for t in _as_list(pfields.get("targets"))],
            "non_goals": [str(t) for t in _as_list(pfields.get("non_goals"))],
        },
        "actors": actors, "entities": entities,
        "entities_by_name": entities_by_name, "operations": operations,
        "journeys": _simple("journey"), "designs": designs,
        "design": designs[0] if designs else None,
        "surfaces": _simple("surface"), "policies": _simple("policy"),
        "consents": consents, "unknowns": _simple("unknown"),
        "workflows": _simple("workflow"), "budgets": _simple("budget"),
        "integrations": _simple("integration"), "logic": _simple("logic"),
    }


def _pformat(value):
    return pprint.pformat(value, width=88, sort_dicts=False)


_DOMAIN_PREAMBLE = '''"""{product} domain logic -- ejected from Whole, owned by your team.

This file is conventional Python (standard library only) with no
dependency on Whole. One named function per operation and per entity:
read it, change it, test it, ship it. The declared scope it was
ejected from is preserved in whole-graph.json and summarised in
README.md; the constants below carry the same decisions in code.

Outcome: {outcome}

TODO(owner) markers appear only where a human decision remains:
real identity/auth, durable persistence, a payment provider, and the
open questions listed under UNKNOWNS. Everything else already runs.
"""
import copy
import threading
from datetime import datetime, timezone

PRODUCT = {product_spec}

# Actor roles and inheritance: an actor may do anything its parent may.
ACTORS = {actors}
ACTOR_PARENTS = {actor_parents}

ENTITY_SPECS = {entity_specs}

OPERATION_SPECS = {operation_specs}

POLICIES = {policies}

CONSENTS = {consents}

# Open questions from the Whole graph. Each one blocks the operations
# named in "blocks"; "safe_default" is what this code does until a
# human answers the question.
UNKNOWNS = {unknowns}

# Records in these states are finished: transitions out of them are
# refused with the operation's declared failure message.
TERMINAL_STATES = {terminal_states}


class DomainError(Exception):
    """A refused operation: HTTP status, stable code, human message."""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def payload(self):
        return {{"ok": False,
                 "error": {{"code": self.code, "message": self.message}}}}


class Store:
    """All state, in memory: records per entity, audit log, consents.

    TODO(owner): replace this with durable persistence (SQLite or your
    database of choice) before real users depend on it. Keep the same
    method surface and nothing else in this file needs to change.
    """

    def __init__(self):
        self.records = {{entity: [] for entity in ENTITY_SPECS}}
        self.audit = []
        self.consents = []
        self._next_id = 1
        self.lock = threading.RLock()

    def next_id(self):
        with self.lock:
            record_id = self._next_id
            self._next_id += 1
            return record_id


def _now():
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Permission, validation, consent, audit -- the shared guard rails.
# Every operation function below calls these explicitly, in this order.
# ---------------------------------------------------------------------------

def actor_can(actor, required):
    """True when `actor` is `required` or inherits from it (extends)."""
    current, seen = actor, set()
    while current and current not in seen:
        if current == required:
            return True
        seen.add(current)
        current = ACTOR_PARENTS.get(current)
    return False


def require_actor(actor, required, operation):
    """Permission stub: role check only, identity is not verified.

    TODO(owner): verify who the caller really is (session, token,
    your identity provider) and derive `actor` from that, instead of
    trusting the value the client sends. The role rules below are the
    declared Whole actors; keep them, replace the trust.
    """
    if not actor:
        raise DomainError(401, "unauthenticated",
                          f"{{operation}} needs an actor; sign in first")
    if required and not actor_can(actor, required):
        raise DomainError(
            403, "permission_denied",
            f"{{actor}} may not perform {{operation}}; "
            f"it belongs to {{required}}")


def require_inputs(operation, inputs, required):
    """Every declared input must be present and non-empty."""
    missing = [name for name in required
               if inputs.get(name) is None or inputs.get(name) == ""]
    if missing:
        raise DomainError(
            422, "validation_failed",
            f"{{operation}} is missing required input(s): "
            + ", ".join(missing))


def grant_consent(store, actor, scope):
    """Record that `actor` consented to `scope` (an operation name)."""
    grant = {{"actor": actor, "scope": scope, "granted_at": _now()}}
    with store.lock:
        store.consents.append(grant)
    return grant


def require_consent(store, actor, operation):
    """Operations covered by a consent node need a recorded grant.

    TODO(owner): capture this consent in the UI with the declared
    limits (see CONSENTS) and support revocation; the check itself
    is already enforced here.
    """
    covered = any(operation in consent["operations"]
                  for consent in CONSENTS.values())
    if not covered:
        return
    granted = any(g["actor"] == actor and g["scope"] == operation
                  for g in store.consents)
    if not granted:
        raise DomainError(
            403, "consent_required",
            f"{{operation}} needs {{actor}}'s recorded consent first")


def record_audit(store, operation, actor, inputs, outcome, detail=None):
    """Append one audit entry. Successes and refusals are both kept."""
    entry = {{"at": _now(), "operation": operation, "actor": actor,
              "inputs": copy.deepcopy(inputs), "outcome": outcome,
              "detail": detail}}
    with store.lock:
        store.audit.append(entry)
    return entry

'''


def _entity_functions(entity):
    name, stem = entity["name"], entity["stem"]
    lifecycle = entity["lifecycle"]
    invariants = "\n".join(f"    - {i}" for i in entity["invariants"]) \
        or "    - (none declared)"
    lines = [
        "",
        "# ---------------------------------------------------------------------------",
        f"# {name} entity -- fields {entity['fields']}",
        f"# Lifecycle: {' -> '.join(lifecycle) or '(none declared)'}",
        f"# Privacy: {entity['privacy'] or '(not declared)'}",
        "# ---------------------------------------------------------------------------",
        "",
        f"def validate_{stem}(values):",
        f'    """Check a {name} record before it is stored.',
        "",
        "    Declared invariants:",
        invariants,
        "    Duplicate guards derived from these invariants are enforced",
        "    by the create operations; TODO(owner): enforce any invariant",
        "    the guard cannot express, here, with a test per invariant.",
        '    """',
        "    for field, value in values.items():",
        "        if value is None or value == \"\":",
        "            raise DomainError(422, \"validation_failed\",",
        f"                              f\"{name}.{{field}} must not be empty\")",
    ]
    if lifecycle:
        lines += [
            "    status = values.get(\"status\")",
            f"    if status is not None and status not in "
            f"ENTITY_SPECS[{name!r}][\"lifecycle\"]:",
            "        raise DomainError(",
            "            422, \"validation_failed\",",
            f"            f\"{name}.status {{status!r}} is not in the \"",
            f"            \"lifecycle {' -> '.join(lifecycle)}\")",
        ]
    lines += [
        "    return values",
        "",
        "",
        f"def create_{stem}_record(store, values):",
        f'    """Validate and store a new {name}; returns the record."""',
        f"    record = validate_{stem}(dict(values))",
        "    with store.lock:",
        "        record[\"id\"] = store.next_id()",
        "        record.setdefault(\"created_at\", _now())",
        f"        store.records[{name!r}].append(record)",
        "    return copy.deepcopy(record)",
        "",
        "",
        f"def list_{stem}_records(store):",
        f'    """Every stored {name}, oldest first (copies)."""',
        "    with store.lock:",
        f"        return copy.deepcopy(store.records[{name!r}])",
        "",
        "",
        f"def get_{stem}_record(store, record_id):",
        f'    """One {name} by id, or None."""',
        f"    for record in list_{stem}_records(store):",
        "        if str(record.get(\"id\")) == str(record_id):",
        "            return record",
        "    return None",
        "",
        "",
        f"def find_{stem}_record(store, inputs):",
        f'    """Find the {name} an operation refers to.',
        "",
        f"    Accepts inputs[{stem!r}], inputs[{stem + '_id'!r}] or",
        "    inputs['id'] holding a record id (or a record dict), and",
        "    falls back to matching any stored field value. Latest",
        "    match wins; None when nothing matches.",
        '    """',
        f"    for key in ({stem!r}, {stem + '_id'!r}, \"id\"):",
        "        if key in inputs and inputs[key] not in (None, \"\"):",
        "            value = inputs[key]",
        "            if isinstance(value, dict):",
        "                value = value.get(\"id\")",
        f"            record = get_{stem}_record(store, value)",
        "            if record is not None:",
        "                return record",
        f"    for record in reversed(list_{stem}_records(store)):",
        "        for value in inputs.values():",
        "            if value not in (None, \"\") and value in record.values():",
        "                return record",
        "    return None",
        "",
        "",
        f"def update_{stem}_record(store, record, changes):",
        f'    """Apply `changes` to a stored {name}; returns the record."""',
        "    with store.lock:",
        f"        for stored in store.records[{name!r}]:",
        "            if stored.get(\"id\") == record.get(\"id\"):",
        "                merged = dict(stored, **changes)",
        f"                validate_{stem}(merged)",
        "                stored.update(changes)",
        "                stored[\"updated_at\"] = _now()",
        "                return copy.deepcopy(stored)",
        "    raise DomainError(404, \"not_found\",",
        f"                      f\"{name} {{record.get('id')}} no longer exists\")",
        "",
        "",
        f"def ensure_no_duplicate_{stem}(store, values, guard_keys, message):",
        f'    """Refuse a second active {name} with the same guard values.',
        "",
        "    Guard keys are derived from the declared invariant (see",
        "    ENTITY_SPECS). Finished records (TERMINAL_STATES) free",
        "    their guard values, so a cancelled booking's slot can be",
        "    booked again.",
        '    """',
        "    if not guard_keys:",
        "        return",
        f"    for existing in list_{stem}_records(store):",
        "        if existing.get(\"status\") in TERMINAL_STATES:",
        "            continue",
        "        if all(values.get(key) is not None",
        "               and existing.get(key) == values.get(key)",
        "               for key in guard_keys):",
        "            raise DomainError(409, \"conflict\", message)",
    ]
    return lines


def _money_stub(op, ctx):
    money_policy = next((p for p in ctx["policies"]
                         if p["name"].lower() == "money"), None)
    unknown = next((u for u in ctx["unknowns"]
                    if op["name"] in _as_list(
                        (u["fields"] or {}).get("blocks"))), None)
    lines = [
        "",
        f"def _{op['func']}_payment_stub(inputs):",
        '    """Payment stub: no money moves until a provider is wired in.',
        "",
        "    TODO(owner): connect a real payment provider here, with",
        "    idempotency keys so a retry never double-charges, and",
        "    record the provider receipt on the record.",
    ]
    if money_policy:
        lines.append(f"    Declared Money policy: "
                     f"{_text((money_policy['fields'] or {}).get('rule'))}")
    if unknown:
        fields = unknown["fields"] or {}
        lines.append(f"    Open question ({unknown['name']}): "
                     f"{_text(fields.get('question'))}")
        lines.append(f"    Safe default until answered: "
                     f"{_text(fields.get('safe_default')) or 'not declared'}")
    lines += [
        "    Until then this returns an explicit not-charged receipt,",
        "    so callers and tests can see that nothing was charged.",
        '    """',
        "    amount = inputs.get(\"amount\", inputs.get(\"price\", "
        "inputs.get(\"total\")))",
        "    return {\"provider\": None, \"status\": \"not_charged_stub\",",
        "            \"amount\": amount}",
    ]
    return lines


def _operation_function(op, ctx):
    name, func, entity = op["name"], op["func"], op["entity"]
    effect = op["effect"]
    failure = op["failure"] or f"{name} failed; offer a next step"
    doc = [f'    """{name} -- performed by {op["actor"] or "any actor"}.',
           "",
           f"    Effect: {op['effect_text'] or '(not declared)'}",
           f"    Failure: {failure}"]
    if op["requires"]:
        doc.append(f"    Requires: {op['requires']}")
    if op["offline"]:
        doc.append(f"    Offline: {op['offline']}")
    if op["source"]:
        doc.append(f"    Imported from: {op['source']}")
    doc.append('    """')
    lines = ["", ""] + ([f"def {func}(store, actor, inputs):"] + doc)
    lines += [
        "    inputs = dict(inputs or {})",
        "    try:",
        f"        require_actor(actor, {op['actor']!r}, {name!r})",
        f"        require_inputs({name!r}, inputs, {op['inputs']!r})",
    ]
    if op["consent"]:
        lines.append(f"        require_consent(store, actor, {name!r})")
    body = []
    if entity is not None and effect["kind"] == "create":
        stem = entity["stem"]
        if op["guard_keys"]:
            body += [
                "        # Invariant guard: refuse a duplicate active",
                f"        # {entity['name']} instead of double-creating it.",
                f"        ensure_no_duplicate_{stem}(",
                f"            store, inputs, {op['guard_keys']!r},",
                f"            {failure!r})",
            ]
        body.append("        values = dict(inputs)")
        if effect["initial_status"]:
            body.append(f"        values.setdefault(\"status\", "
                        f"{effect['initial_status']!r})")
        body += [
            f"        record = create_{stem}_record(store, values)",
            f"        result = {{\"ok\": True, \"operation\": {name!r},",
            "                  \"record\": record}",
        ]
    elif entity is not None and effect["kind"] in ("move", "mark"):
        stem, to_state = entity["stem"], effect["to_state"]
        body += [
            f"        record = find_{stem}_record(store, inputs)",
            "        if record is None:",
            f"            raise DomainError(404, \"not_found\",",
            f"                              {failure!r})",
        ]
        if effect["kind"] == "move" or to_state in entity["lifecycle"]:
            body += [
                "        if record.get(\"status\") in TERMINAL_STATES \\",
                f"                and record.get(\"status\") != {to_state!r}:",
                f"            raise DomainError(409, \"conflict\",",
                f"                              {failure!r})",
                f"        record = update_{stem}_record(",
                f"            store, record, {{\"status\": {to_state!r}}})",
            ]
        else:
            body += [
                f"        # {to_state!r} is a flag on {entity['name']}, "
                "not a lifecycle",
                "        # state, so the status itself does not change.",
                f"        record = update_{stem}_record(",
                f"            store, record, {{{to_state!r}: True}})",
            ]
        body += [
            f"        result = {{\"ok\": True, \"operation\": {name!r},",
            "                  \"record\": record}",
        ]
    elif entity is not None and effect["kind"] == "read" and effect["single"]:
        stem = entity["stem"]
        body += [
            f"        record = find_{stem}_record(store, inputs)",
            "        if record is None:",
            f"            raise DomainError(404, \"not_found\",",
            f"                              {failure!r})",
            f"        result = {{\"ok\": True, \"operation\": {name!r},",
            "                  \"record\": record}",
        ]
    elif entity is not None and effect["kind"] == "read":
        stem = entity["stem"]
        body += [
            f"        records = list_{stem}_records(store)",
            "        # Inputs naming entity fields act as filters.",
            f"        for field in {entity['fields']!r}:",
            "            if inputs.get(field) not in (None, \"\"):",
            "                records = [r for r in records",
            "                           if str(r.get(field)) ==",
            "                           str(inputs[field])]",
            f"        result = {{\"ok\": True, \"operation\": {name!r},",
            "                  \"records\": records}",
        ]
    elif entity is not None and effect["kind"] == "update":
        stem = entity["stem"]
        id_keys = [stem, stem + "_id", "id"]
        body += [
            f"        record = find_{stem}_record(store, inputs)",
            "        if record is None:",
            f"            raise DomainError(404, \"not_found\",",
            f"                              {failure!r})",
            "        changes = {key: value for key, value in inputs.items()",
            f"                   if key not in {id_keys!r}}}",
            f"        record = update_{stem}_record(store, record, changes)",
            f"        result = {{\"ok\": True, \"operation\": {name!r},",
            "                  \"record\": record}",
        ]
    else:
        body += [
            "        # The declared effect is prose with no create / move /",
            "        # mark / read / update of a declared entity, so there is",
            "        # no record change to execute yet. The attempt is still",
            "        # permission-checked, validated and audited.",
            "        # TODO(owner): implement the real effect here:",
            f"        #   {op['effect_text']}",
            f"        result = {{\"ok\": True, \"operation\": {name!r},",
            f"                  \"effect\": {op['effect_text']!r},",
            "                  \"inputs\": inputs}",
        ]
    if op["money"]:
        body.append(f"        result[\"payment\"] = "
                    f"_{func}_payment_stub(inputs)")
    lines += body
    lines += [
        "    except DomainError as exc:",
        f"        record_audit(store, {name!r}, actor, inputs,",
        "                     \"failed\", exc.code)",
        "        raise",
        f"    record_audit(store, {name!r}, actor, inputs, \"ok\")",
        "    return result",
    ]
    return lines


def _domain_source(ctx):
    product = ctx["product"]
    entity_specs = {
        e["name"]: {"fields": e["fields"], "lifecycle": e["lifecycle"],
                    "invariants": e["invariants"], "privacy": e["privacy"]}
        for e in ctx["entities"]}
    operation_specs = {
        op["name"]: {"actor": op["actor"], "inputs": op["inputs"],
                     "effect": op["effect_text"], "failure": op["failure"],
                     "offline": op["offline"], "source": op["source"]}
        for op in ctx["operations"]}
    preamble = _DOMAIN_PREAMBLE.format(
        product=product["name"],
        outcome=textwrap.fill(product["outcome"] or "(not declared)",
                              width=72),
        product_spec=_pformat(product),
        actors=_pformat([a["name"] for a in ctx["actors"]]),
        actor_parents=_pformat({a["name"]: a["extends"]
                                for a in ctx["actors"]}),
        entity_specs=_pformat(entity_specs),
        operation_specs=_pformat(operation_specs),
        policies=_pformat({p["name"]: _text((p["fields"] or {}).get("rule"))
                           for p in ctx["policies"]}),
        consents=_pformat({c["name"]: c for c in ctx["consents"]}),
        unknowns=_pformat([{"name": u["name"], **(u["fields"] or {})}
                           for u in ctx["unknowns"]]),
        terminal_states=_pformat(sorted(_TERMINAL_STATES)),
    )
    if not ctx["consents"]:
        # No consent declared: no consent TODO either -- TODO markers
        # only where a human decision actually remains.
        preamble = preamble.replace(
            "    TODO(owner): capture this consent in the UI with the declared\n"
            "    limits (see CONSENTS) and support revocation; the check itself\n"
            "    is already enforced here.\n", "")
    lines = [preamble.rstrip("\n")]
    for entity in ctx["entities"]:
        lines += _entity_functions(entity)
    lines += [
        "",
        "",
        "# ---------------------------------------------------------------------------",
        "# Operations -- one function per declared operation. Each one:",
        "# permission, then validation, then consent (where declared),",
        "# then the effect, with every outcome written to the audit log.",
        "# ---------------------------------------------------------------------------",
    ]
    for op in ctx["operations"]:
        if op["money"]:
            lines += _money_stub(op, ctx)
        lines += _operation_function(op, ctx)
    lines += [
        "",
        "",
        "# Every operation by its Whole name: the server routes to these,",
        "# and dispatch_operation is the single entry point for callers",
        "# that prefer names over functions.",
        "OPERATIONS = {",
    ]
    for op in ctx["operations"]:
        lines.append(f"    {op['name']!r}: {op['func']},")
    lines += [
        "}",
        "",
        "",
        "def dispatch_operation(store, name, actor, inputs):",
        '    """Run an operation by name; raises DomainError on refusal."""',
        "    operation = OPERATIONS.get(name)",
        "    if operation is None:",
        "        raise DomainError(404, \"unknown_operation\",",
        "                          f\"no operation named {name!r}; known: \"",
        "                          + \", \".join(sorted(OPERATIONS)))",
        "    return operation(store, actor, inputs)",
        "",
    ]
    return "\n".join(lines)


_SERVER_TEMPLATE = '''"""{product} server -- ejected from Whole, owned by your team.

Python standard library only; no dependency on Whole. Run it:

    python3 server.py --port 8765
    # then open http://127.0.0.1:8765/

Routes:
    GET  /                              the web front-end (static/)
    GET  /static/<file>                 front-end assets
    GET  /api/health                    {{"ok": true}}
    GET  /api/operations                operation specs from domain.py
    GET  /api/records/<Entity>          stored records for an entity
    GET  /api/audit                     the audit log, oldest first
    POST /api/operations/<Name>         run one operation (JSON body:
                                        {{"actor": ..., "inputs": {{...}}}};
                                        actor may also be the X-Actor
                                        header)
    POST /api/consents                  record a consent grant
                                        {{"actor": ..., "scope": ...}}

TODO(owner): put real authentication in front of this before exposing
it beyond your own machine -- see require_actor in domain.py. The
actor value is currently trusted, which is fine for local use only.
"""
import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

import domain

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "static")

# One route per declared operation, named exactly as in the Whole graph.
OPERATION_ROUTES = {{
{operation_routes}
}}

# Create operations answer 201; everything else 200.
OPERATION_STATUS = {operation_status}

ENTITY_ROUTES = {{
{entity_routes}
}}

_CONTENT_TYPES = {{".html": "text/html; charset=utf-8",
                  ".css": "text/css; charset=utf-8",
                  ".js": "text/javascript; charset=utf-8",
                  ".json": "application/json",
                  ".svg": "image/svg+xml"}}


class Handler(BaseHTTPRequestHandler):
    """HTTP routing only; all behaviour lives in domain.py."""

    server_version = "{product}/ejected"

    # -- helpers ------------------------------------------------------
    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path):
        extension = os.path.splitext(path)[1].lower()
        with open(path, "rb") as handle:
            body = handle.read()
        self.send_response(200)
        self.send_header("Content-Type",
                         _CONTENT_TYPES.get(extension,
                                            "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        raw_length = self.headers.get("Content-Length") or "0"
        if not raw_length.isdigit() or int(raw_length) > 1048576:
            self.close_connection = True
            raise domain.DomainError(400, "invalid_request",
                                     "invalid or oversized body")
        length = int(raw_length)
        raw = self.rfile.read(length) if length else b"{{}}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise domain.DomainError(400, "invalid_json",
                                     "request body must be JSON")
        if not isinstance(data, dict):
            raise domain.DomainError(400, "invalid_json",
                                     "request body must be a JSON object")
        return data

    def _actor(self, data):
        # TODO(owner): derive the actor from verified identity, not
        # from the request. See require_actor in domain.py.
        return data.get("actor") or self.headers.get("X-Actor") or ""

    # -- routes -------------------------------------------------------
    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        try:
            if path in ("/", "/index.html"):
                return self._send_file(os.path.join(STATIC_DIR,
                                                    "index.html"))
            if path.startswith("/static/"):
                candidate = os.path.normpath(
                    os.path.join(STATIC_DIR, path[len("/static/"):]))
                if not candidate.startswith(STATIC_DIR + os.sep) or \\
                        not os.path.isfile(candidate):
                    raise domain.DomainError(404, "not_found",
                                             f"no static file {{path}}")
                return self._send_file(candidate)
            if path == "/api/health":
                return self._send_json(200, {{"ok": True}})
            if path == "/api/operations":
                return self._send_json(
                    200, {{"ok": True,
                           "operations": domain.OPERATION_SPECS}})
            if path == "/api/audit":
                return self._send_json(
                    200, {{"ok": True, "audit": self.server.store.audit}})
            list_records = ENTITY_ROUTES.get(path)
            if list_records is not None:
                entity = path.rsplit("/", 1)[-1]
                return self._send_json(
                    200, {{"ok": True, "entity": entity,
                           "records": list_records(self.server.store)}})
            raise domain.DomainError(404, "not_found", f"no route {{path}}")
        except domain.DomainError as exc:
            return self._send_json(exc.status, exc.payload())

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        try:
            data = self._read_json()
            if path == "/api/consents":
                grant = domain.grant_consent(
                    self.server.store, self._actor(data),
                    data.get("scope", ""))
                return self._send_json(201, {{"ok": True, "consent": grant}})
            operation = OPERATION_ROUTES.get(("POST", path))
            if operation is None:
                raise domain.DomainError(404, "not_found",
                                         f"no route POST {{path}}")
            name = path.rsplit("/", 1)[-1]
            result = operation(self.server.store, self._actor(data),
                               data.get("inputs") or {{}})
            return self._send_json(OPERATION_STATUS.get(name, 200), result)
        except domain.DomainError as exc:
            return self._send_json(exc.status, exc.payload())

    def log_message(self, format, *args):
        pass  # keep the console clean; the audit log is the record


def make_server(host="127.0.0.1", port=8765, store=None):
    """Build (but do not start) the HTTP server; port 0 picks a free one."""
    server = ThreadingHTTPServer((host, port), Handler)
    server.store = store if store is not None else domain.Store()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="{product} server (ejected from Whole)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    server = make_server(args.host, args.port)
    print(f"{product} listening on http://{{args.host}}:{{args.port}}/ "
          "(Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _server_source(ctx):
    operation_routes = "\n".join(
        f'    ("POST", "/api/operations/{op["name"]}"): domain.{op["func"]},'
        for op in ctx["operations"]) or "    # (no operations declared)"
    entity_routes = "\n".join(
        f'    "/api/records/{e["name"]}": domain.list_{e["stem"]}_records,'
        for e in ctx["entities"]) or "    # (no entities declared)"
    status = {op["name"]: 201 for op in ctx["operations"]
              if op["effect"]["kind"] == "create"}
    return _SERVER_TEMPLATE.format(
        product=ctx["product"]["name"],
        operation_routes=operation_routes,
        entity_routes=entity_routes,
        operation_status=_pformat(status),
    )


# ---------------------------------------------------------------------------
# Ejected front-end: static/index.html + styles.css + app.js
# ---------------------------------------------------------------------------

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")
_FONT_RE = re.compile(r"^[\w\s,'\"-]+$")
_NUMBER_FIELDS = {"price", "amount", "total", "quantity", "stock", "cost",
                  "count", "age", "duration"}


def _design_tokens(ctx):
    fields = (ctx["design"] or {}).get("fields") or {}
    def _hex(key, fallback):
        value = _text(fields.get(key)).strip()
        return value if _HEX_RE.match(value) else fallback
    font = _text(fields.get("font")).strip()
    return {
        "background": _hex("background", "#FFFFFF"),
        "ink": _hex("ink", "#111111"),
        "accent": _hex("accent", "#0057B8"),
        "font": font if _FONT_RE.match(font) else "system-ui, sans-serif",
        "declared": bool(ctx["design"]),
        "fields": fields,
    }


def _plural(name):
    word = _snake(name).replace("_", " ")
    if re.search(r"[^aeiou]y$", word):
        return word[:-1] + "ies"
    if re.search(r"(s|x|ch|sh)$", word):
        return word + "es"
    return word + "s"


def _index_html(ctx):
    esc = html.escape
    product = ctx["product"]
    actors = [a["name"] for a in ctx["actors"]] or ["ApiUser"]
    lines = [
        "<!DOCTYPE html>",
        "<!-- Ejected from Whole. This front-end is yours: plain HTML,",
        "     CSS and JS, no build step, no framework, no Whole. -->",
        '<html lang="en">',
        "<head>",
        '  <meta charset="utf-8">',
        '  <meta name="viewport" content="width=device-width, '
        'initial-scale=1">',
        f"  <title>{esc(product['name'])}</title>",
        '  <link rel="stylesheet" href="/static/styles.css">',
        '  <script src="/static/app.js" defer></script>',
        "</head>",
        "<body>",
        "  <header>",
        f"    <h1>{esc(product['name'])}</h1>",
    ]
    if product["outcome"]:
        lines.append(f"    <p class=\"outcome\">{esc(product['outcome'])}</p>")
    lines += [
        '    <p id="offline-banner" class="banner" hidden>',
        "      You are offline. Writes will queue on this device and",
        "      send when the connection returns.",
        "    </p>",
        '    <label>Acting as',
        '      <select id="actor">',
    ]
    for actor in actors:
        lines.append(f'        <option value="{esc(actor)}">'
                     f"{esc(actor)}</option>")
    lines += [
        "      </select>",
        "    </label>",
        '    <p id="queue-status" class="muted"></p>',
        "  </header>",
        "  <main>",
    ]
    for op in ctx["operations"]:
        lines += [
            f'    <section class="operation" id="op-{esc(op["name"])}">',
            f"      <h2>{esc(_humanize(op['name']))}</h2>",
            f'      <p class="muted">Actor: {esc(op["actor"] or "any")}'
            f" · Effect: {esc(op['effect_text'])}</p>",
            f'      <form data-operation="{esc(op["name"])}">',
        ]
        for field in op["inputs"]:
            input_type = "number" if _snake(field) in _NUMBER_FIELDS \
                else "text"
            lines += [
                "        <label>" + esc(_humanize(field)),
                f'          <input name="{esc(field)}" '
                f'type="{input_type}" required>',
                "        </label>",
            ]
        lines += [
            f'        <button type="submit">{esc(_humanize(op["name"]))}'
            "</button>",
            '        <output class="result" aria-live="polite"></output>',
            "      </form>",
        ]
        if op["failure"]:
            lines.append(f'      <p class="muted">If it fails: '
                         f"{esc(op['failure'])}</p>")
        lines.append("    </section>")
    for entity in ctx["entities"]:
        lines += [
            f'    <section class="entity" id="entity-{esc(entity["name"])}">',
            f"      <h2>{esc(_humanize(_plural(entity['name'])))}</h2>",
            f'      <p class="muted">Lifecycle: '
            f"{esc(' -> '.join(entity['lifecycle']))} · "
            f"Privacy: {esc(entity['privacy'])}</p>",
            f'      <div data-records="{esc(entity["name"])}">',
            f'        <p class="muted">No '
            f"{esc(_plural(entity['name']))} yet.</p>",
            "      </div>",
            "    </section>",
        ]
    if ctx["journeys"] or ctx["policies"] or ctx["unknowns"]:
        lines += ['    <section class="scope">',
                  "      <h2>Declared scope</h2>"]
        for journey in ctx["journeys"]:
            fields = journey["fields"] or {}
            steps = ", ".join(str(s) for s in _as_list(fields.get("steps")))
            lines.append(f"      <p><strong>Journey "
                         f"{esc(journey['name'])}:</strong> {esc(steps)}</p>")
            for branch in ("empty", "error", "offline"):
                if fields.get(branch):
                    lines.append(f'      <p class="muted">{branch}: '
                                 f"{esc(_text(fields[branch]))}</p>")
        for policy in ctx["policies"]:
            lines.append(f"      <p><strong>Policy {esc(policy['name'])}:"
                         f"</strong> "
                         f"{esc(_text((policy['fields'] or {}).get('rule')))}"
                         "</p>")
        for unknown in ctx["unknowns"]:
            fields = unknown["fields"] or {}
            lines.append(f"      <p><strong>Open question "
                         f"{esc(unknown['name'])}:</strong> "
                         f"{esc(_text(fields.get('question')))}</p>")
        lines.append("    </section>")
    lines += [
        '    <section class="audit">',
        "      <h2>Audit log</h2>",
        '      <div id="audit-log"><p class="muted">Nothing yet.</p></div>',
        "    </section>",
        "  </main>",
        "</body>",
        "</html>",
        "",
    ]
    return "\n".join(lines)


def _styles_css(ctx):
    tokens = _design_tokens(ctx)
    note = ("Design tokens ejected from the declared Whole design node."
            if tokens["declared"] else
            "TODO(owner): no design node was declared; these neutral "
            "tokens are a starting point, decide the real design.")
    return f"""/* {ctx['product']['name']} styles -- ejected from Whole, yours to edit.
   {note} */
:root {{
  --background: {tokens['background']};
  --ink: {tokens['ink']};
  --accent: {tokens['accent']};
  --font: {tokens['font']};
}}

* {{ box-sizing: border-box; }}

body {{
  margin: 0 auto;
  max-width: 56rem;
  padding: 1.5rem 1rem 4rem;
  background: var(--background);
  color: var(--ink);
  font-family: var(--font);
  line-height: 1.5;
}}

header {{ border-bottom: 3px solid var(--accent); padding-bottom: 1rem; }}
h1 {{ margin: 0 0 0.25rem; font-size: 2rem; }}
h2 {{ margin-top: 0; font-size: 1.25rem; }}
.outcome {{ font-size: 1.05rem; }}
.muted {{ opacity: 0.75; font-size: 0.92rem; }}
.banner {{
  background: var(--accent);
  color: var(--background);
  padding: 0.6rem 0.9rem;
  border-radius: 0.4rem;
  font-weight: 600;
}}

section {{
  border: 1px solid color-mix(in srgb, var(--ink) 25%, transparent);
  border-radius: 0.6rem;
  padding: 1rem 1.25rem;
  margin-top: 1.25rem;
}}

form label {{ display: block; margin: 0.6rem 0; font-weight: 600; }}
input, select {{
  display: block;
  width: 100%;
  margin-top: 0.25rem;
  padding: 0.55rem 0.7rem;
  border: 1px solid color-mix(in srgb, var(--ink) 40%, transparent);
  border-radius: 0.4rem;
  background: var(--background);
  color: var(--ink);
  font: inherit;
  font-weight: 400;
}}

button {{
  margin-top: 0.6rem;
  padding: 0.6rem 1.2rem;
  border: 0;
  border-radius: 0.4rem;
  background: var(--accent);
  color: var(--background);
  font: inherit;
  font-weight: 700;
  cursor: pointer;
}}

output.result {{ display: block; margin-top: 0.7rem; white-space: pre-wrap; }}
output.result.error {{ font-weight: 700; }}

table {{ border-collapse: collapse; width: 100%; overflow-x: auto; }}
th, td {{
  border-bottom: 1px solid color-mix(in srgb, var(--ink) 20%, transparent);
  padding: 0.4rem 0.6rem;
  text-align: left;
  vertical-align: top;
}}
"""


_APP_JS = """// __PRODUCT__ front-end -- ejected from Whole, yours to edit.
// Plain JS, no build step. Operations POST to /api/operations/<Name>;
// records and the audit log are read back after every change. Writes
// made offline queue in localStorage and flush on reconnect.
"use strict";

const actorSelect = document.getElementById("actor");
const banner = document.getElementById("offline-banner");
const queueStatus = document.getElementById("queue-status");
const QUEUE_KEY = "ejected:__PRODUCT__:queue";

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function loadQueue() {
  try { return JSON.parse(localStorage.getItem(QUEUE_KEY)) || []; }
  catch { return []; }
}

function saveQueue(queue) {
  localStorage.setItem(QUEUE_KEY, JSON.stringify(queue));
  queueStatus.textContent = queue.length
    ? queue.length + " write(s) queued offline; they will send " +
      "when the connection returns."
    : "";
}

async function runOperation(operation, actor, inputs) {
  const response = await fetch("/api/operations/" + operation, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Actor": actor },
    body: JSON.stringify({ actor, inputs }),
  });
  const payload = await response.json();
  if (!response.ok || payload.ok === false) {
    const message = (payload.error && payload.error.message) ||
      "Request failed (" + response.status + ")";
    throw new Error(message);
  }
  return payload;
}

async function flushQueue() {
  const queue = loadQueue();
  const remaining = [];
  for (const item of queue) {
    try {
      await runOperation(item.operation, item.actor, item.inputs);
    } catch {
      remaining.push(item);  // still failing: keep it, say so honestly
    }
  }
  saveQueue(remaining);
  if (queue.length && !remaining.length) refresh();
}

function renderRecords(container, records) {
  if (!records.length) {
    container.innerHTML = '<p class="muted">Nothing here yet.</p>';
    return;
  }
  const columns = [...new Set(records.flatMap((r) => Object.keys(r)))];
  const head = columns.map((c) => "<th>" + escapeHtml(c) + "</th>").join("");
  const rows = records.map((record) => "<tr>" + columns.map((c) =>
    "<td>" + escapeHtml(record[c] ?? "") + "</td>").join("") + "</tr>");
  container.innerHTML = "<table><thead><tr>" + head +
    "</tr></thead><tbody>" + rows.join("") + "</tbody></table>";
}

async function refresh() {
  for (const container of document.querySelectorAll("[data-records]")) {
    const entity = container.dataset.records;
    try {
      const payload = await (await fetch("/api/records/" + entity)).json();
      renderRecords(container, payload.records || []);
    } catch {
      container.innerHTML =
        '<p class="muted">Could not load; showing last known state.</p>';
    }
  }
  try {
    const payload = await (await fetch("/api/audit")).json();
    const log = document.getElementById("audit-log");
    log.innerHTML = payload.audit.length
      ? "<ul>" + payload.audit.map((entry) => "<li>" +
          escapeHtml(entry.at) + " · " + escapeHtml(entry.actor) +
          " · " + escapeHtml(entry.operation) + " · " +
          escapeHtml(entry.outcome) + "</li>").join("") + "</ul>"
      : '<p class="muted">Nothing yet.</p>';
  } catch { /* offline: keep the last rendered audit log */ }
}

for (const form of document.querySelectorAll("form[data-operation]")) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const operation = form.dataset.operation;
    const output = form.querySelector("output.result");
    const inputs = {};
    for (const input of form.querySelectorAll("input[name]")) {
      if (input.value !== "") {
        inputs[input.name] = input.type === "number"
          ? Number(input.value) : input.value;
      }
    }
    const actor = actorSelect.value;
    output.classList.remove("error");
    if (!navigator.onLine) {
      const queue = loadQueue();
      queue.push({ operation, actor, inputs });
      saveQueue(queue);
      output.textContent = "Offline: queued on this device.";
      return;
    }
    try {
      const result = await runOperation(operation, actor, inputs);
      output.textContent = "Done: " + JSON.stringify(result.record ||
        result.records || result.effect || result, null, 2);
      form.reset();
      refresh();
    } catch (error) {
      output.classList.add("error");
      output.textContent = error.message;  // declared failure, verbatim
    }
  });
}

function updateConnectivity() {
  banner.hidden = navigator.onLine;
  if (navigator.onLine) flushQueue();
}
window.addEventListener("online", updateConnectivity);
window.addEventListener("offline", updateConnectivity);
saveQueue(loadQueue());
updateConnectivity();
refresh();
"""


def _app_js(ctx):
    return _APP_JS.replace("__PRODUCT__", ctx["product"]["name"])


# ---------------------------------------------------------------------------
# Ejected README + eject() itself
# ---------------------------------------------------------------------------

def _todo_list(ctx):
    todos = [
        "Real identity/auth: `require_actor` in `domain.py` checks the "
        "declared actor roles, but the actor value itself is trusted. "
        "Derive it from a verified session/token before exposing the "
        "server beyond your own machine.",
        "Durable persistence: `Store` in `domain.py` is in memory. "
        "Swap in SQLite or your database behind the same surface.",
    ]
    money_ops = [op["name"] for op in ctx["operations"] if op["money"]]
    if money_ops:
        todos.append(
            "Payment provider: " + ", ".join(money_ops) +
            " currently call a clearly marked stub that charges "
            "nothing (`not_charged_stub`). Wire a real provider with "
            "idempotency keys where the stub sits in `domain.py`.")
    prose_ops = [op["name"] for op in ctx["operations"]
                 if op["effect"]["kind"] == "event"]
    if prose_ops:
        todos.append(
            "Prose effects: " + ", ".join(prose_ops) +
            " declare effects with no create/move/mark/read/update of "
            "a declared entity, so they are permission-checked, "
            "validated and audited but change no record yet. Implement "
            "the real effect in each named function in `domain.py`.")
    for unknown in ctx["unknowns"]:
        fields = unknown["fields"] or {}
        todos.append(
            f"Open question {unknown['name']} (blocks "
            f"{', '.join(str(b) for b in _as_list(fields.get('blocks')))}): "
            f"{_text(fields.get('question'))} Safe default in this code: "
            f"{_text(fields.get('safe_default')) or 'not declared'}.")
    if not ctx["design"]:
        todos.append(
            "Design: no design node was declared, so `static/styles.css` "
            "uses neutral placeholder tokens. Decide the real design.")
    elif ctx["design"]["name"] == "ImportedDesign":
        todos.append(
            "Design: `ImportedDesign` is a placeholder from the OpenAPI "
            "import. Replace the tokens in `static/styles.css` and the "
            "layout in `static/index.html` with real decisions.")
    if ctx["consents"]:
        todos.append(
            "Consent capture: consent-covered operations require a "
            "recorded grant (`POST /api/consents`); capture it in the "
            "UI with the declared limits and support revocation.")
    return todos


def _readme(ctx):
    product = ctx["product"]
    esc = lambda value: _text(value).replace("|", "\\|")
    lines = [
        f"# {product['name']}",
        "",
        f"> {product['outcome']}" if product["outcome"] else "",
        "",
        "Ejected from a Whole graph into conventional code. **This code "
        "is yours**: Python standard library and plain HTML/CSS/JS, no "
        "build step, no framework, and no dependency on Whole. Read it, "
        "change it, test it, ship it, delete Whole if you like.",
        "",
        "## Run it",
        "",
        "```bash",
        "python3 server.py --port 8765",
        "# open http://127.0.0.1:8765/",
        "```",
        "",
        "## Layout",
        "",
        "| File | What it is |",
        "|---|---|",
        "| `domain.py` | All behaviour: one named function per operation "
        "and per entity, with permission, validation, consent and audit "
        "written out. Start here. |",
        "| `server.py` | HTTP routing only (stdlib `http.server`): "
        "operation endpoints, record/audit reads, static files. |",
        "| `static/index.html` | Front-end page: one form per operation, "
        "one section per entity, audit log. |",
        "| `static/styles.css` | Design tokens from the declared design "
        "node, as CSS variables. |",
        "| `static/app.js` | Form submission, record/audit rendering, "
        "offline write queue (localStorage). |",
        "| `whole-graph.json` | The Whole graph this was ejected from: "
        "the declared scope, preserved for reference. |",
        "",
        "## API",
        "",
        "| Endpoint | Actor | Inputs | Effect |",
        "|---|---|---|---|",
    ]
    for op in ctx["operations"]:
        lines.append(
            f"| `POST /api/operations/{op['name']}` | {esc(op['actor'])} "
            f"| {esc(', '.join(op['inputs']))} "
            f"| {esc(op['effect_text'])} |")
    lines += [
        "",
        "Body: `{\"actor\": \"...\", \"inputs\": {...}}` (actor may also "
        "be the `X-Actor` header). Refusals return "
        "`{\"ok\": false, \"error\": {\"code\", \"message\"}}` with the "
        "declared failure message; every attempt, success or refusal, "
        "lands in the audit log (`GET /api/audit`).",
        "",
    ]
    for entity in ctx["entities"]:
        lines.append(
            f"- `GET /api/records/{entity['name']}` -- "
            f"{esc(', '.join(entity['fields']))}; lifecycle "
            f"{esc(' -> '.join(entity['lifecycle']))}; "
            f"privacy: {esc(entity['privacy'])}")
    lines += ["", "## Declared scope carried over", ""]
    if ctx["actors"]:
        lines.append("Actors: " + ", ".join(
            a["name"] + (f" (extends {a['extends']})" if a["extends"]
                         else "") for a in ctx["actors"]) + ".")
        lines.append("")
    for journey in ctx["journeys"]:
        fields = journey["fields"] or {}
        lines.append(f"- Journey **{journey['name']}**: "
                     f"{esc(', '.join(str(s) for s in _as_list(fields.get('steps'))))}")
        for branch in ("empty", "error", "offline"):
            if fields.get(branch):
                lines.append(f"  - {branch}: {esc(_text(fields[branch]))}")
    for policy in ctx["policies"]:
        lines.append(f"- Policy **{policy['name']}**: "
                     f"{esc(_text((policy['fields'] or {}).get('rule')))}")
    for consent in ctx["consents"]:
        lines.append(f"- Consent **{consent['name']}**: "
                     f"{esc(consent['actor'])} consents to "
                     f"{esc(', '.join(consent['operations']))}; "
                     f"limits: {esc(consent['limits'])}")
    for kind in ("workflows", "budgets", "integrations", "logic",
                 "surfaces"):
        for node in ctx[kind]:
            fields = node["fields"] or {}
            summary = "; ".join(f"{k}: {_text(v)}"
                                for k, v in fields.items())
            lines.append(f"- {kind[:-1].capitalize()} **{node['name']}**: "
                         f"{esc(summary)}")
    if product["non_goals"]:
        lines.append(f"- Non-goals: {esc(', '.join(product['non_goals']))}")
    lines += [
        "",
        "## TODO(owner): decisions only a human can make",
        "",
        "These are the only `TODO(owner)` markers in the code. "
        "Everything else already runs.",
        "",
    ]
    for todo in _todo_list(ctx):
        lines.append(f"- [ ] {todo}")
    lines += [
        "",
        "## Owning this code",
        "",
        "- Behaviour changes belong in the named operation/entity "
        "functions in `domain.py`; add a test per operation (the "
        "functions take a `Store`, an actor and an inputs dict, so "
        "they test without HTTP).",
        "- Ejecting again overwrites these generated files. Keep this "
        "directory in version control, eject into a fresh directory, "
        "and diff -- or simply stop ejecting and own the code "
        "directly. That is the point of ejecting.",
        "- `whole-graph.json` stays as the record of the scope this "
        "code was ejected from; update it or delete it as the product "
        "evolves.",
        "",
    ]
    return "\n".join(lines)


def eject(graph, out_dir):
    """Eject a Whole graph into conventional code a human team owns.

    Args:
        graph: a Whole graph dict as produced by
            ``whole.parser.parse()`` (``{"version", "nodes"}``). The
            caller should run the checker first and refuse on errors,
            exactly like ``build``; eject itself renders whatever
            scope is declared, including open ``unknown`` blocks
            (they become ``TODO(owner)`` items, not failures).
        out_dir: directory to write into (created if needed).
            Generated files are overwritten; other files are left
            alone.

    Returns:
        ``{"product": name, "out_dir": str, "files": [relative paths]}``
        with files ``README.md``, ``domain.py``, ``server.py``,
        ``static/index.html``, ``static/styles.css``, ``static/app.js``
        and ``whole-graph.json``.

    The ejected server is Python standard library only and actually
    runs (``python3 server.py --port 8765``): operations are
    ``POST /api/operations/<Name>`` endpoints backed by one named
    function per operation in ``domain.py`` (permission, validation,
    consent, duplicate guards from declared invariants, audit of
    every attempt), entities have named validate/create/list/get/
    find/update helpers, money operations call an explicit
    not-charged payment stub, and the front-end is plain
    HTML/CSS/JS with an offline write queue. ``TODO(owner)`` markers
    appear only where a human decision remains (identity/auth,
    persistence, payment provider, prose effects, open unknowns).
    """
    ctx = _graph_context(graph)
    out_dir = os.fspath(out_dir)
    files = {
        "README.md": _readme(ctx),
        "domain.py": _domain_source(ctx),
        "server.py": _server_source(ctx),
        os.path.join("static", "index.html"): _index_html(ctx),
        os.path.join("static", "styles.css"): _styles_css(ctx),
        os.path.join("static", "app.js"): _app_js(ctx),
        "whole-graph.json": json.dumps(graph, indent=2) + "\n",
    }
    for relative, content in files.items():
        path = os.path.join(out_dir, relative)
        os.makedirs(os.path.dirname(path) or out_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
    return {"product": ctx["product"]["name"], "out_dir": out_dir,
            "files": sorted(files)}
