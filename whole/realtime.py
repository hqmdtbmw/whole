"""Whole v0.8 realtime primitive: declared subscriptions, an in-memory
broker, SSE formatting, and clock/timer declarations with pure ticks.
Stdlib only, no network, no threads, no sleeping -- the coordinator's
runtime owns sockets and scheduling; this module owns the semantics.

Canonical declarations proposed for v0.8::

    subscription StandingsLive {
      channel: standings
      entity: Match
      events: [created, confirmed, disputed]
      actor: Spectator
      empty: "no confirmed results yet: pairings publish first"
    }

    clock RoundClock {
      duration: "10m"
      increment: "5s"
      expiry: FlagFall
      warning_at: "60s"
    }

A subscription names a channel (slug), optionally one entity, the
events it cares about (lifecycle/CRUD verbs -- created, updated,
deleted, moved, transitioned -- any declared lifecycle state such as
``confirmed``, a declared operation name such as ``ConfirmResult``, or
``*`` for all), and the actor allowed to listen. Publishing an event
``{channel, type, entity, operation, payload}`` delivers it to every
subscriber whose channel matches (exact, or ``*``), whose entity
filter matches (if declared), and whose event filter matches the
event type *or* operation name (if declared).

Each subscriber has a bounded queue (default 100). Overflow policy is
drop-oldest with a visible ``dropped`` counter -- a slow consumer
never blocks a publisher and never silently loses events uncounted.

SSE: :func:`format_sse_event` renders one event exactly as a
``text/event-stream`` frame (``id:`` / ``event:`` / ``data:`` lines,
JSON payload, blank-line terminator); :func:`format_sse_heartbeat`
renders the comment keep-alive frame.

Clocks are pure: :func:`parse_clock_declaration` normalises a
declaration, :func:`tick_clock` computes the next state from
``(spec, state, elapsed_seconds, moves)`` with no wall-clock reads.
Increment is added per completed move *after* elapsed time is
deducted; remaining time is not capped at the initial duration unless
the declaration says ``cap_at_duration: true``. Expiry is reported
once (``just_expired``) with the declared expiry operation name so the
runtime can execute it as a normal audited operation.

Diagnostics (suggested, coordinator to register in checker.py)
--------------------------------------------------------------
W037 subscription / clock declaration invalid: bad channel slug,
     undeclared entity/actor/operation reference, unknown event,
     non-positive duration, negative increment, missing expiry
     operation. Shape mirrors the checker:
     {code, severity, node, line, message, impact, repair}.

Integration points for the coordinator (exact)
----------------------------------------------
- parser.py: add ``subscription`` and ``clock`` to KINDS (until then
  declarations arrive as logic/surface fields or plain dicts; every
  function here accepts a node dict, a fields dict, a plain spec dict,
  or the compact string forms documented in parse_subscription /
  parse_clock_declaration).
- checker.py ``check()``: register W037; per subscription/clock node
  call ``validate_subscription(node, known_entities=..., known_actors=
  ..., known_operations=..., lifecycle_states=...)`` /
  ``validate_clock_declaration(node, known_operations=...)``; a
  subscription whose actor cannot read the entity (privacy) is a
  coordinator-side cross-check this module cannot see.
- runtime.py: own one Broker per product; after every successful
  operation publish ``{channel, type: <verb/state>, entity, operation,
  payload: <record>}`` for each declared subscription channel;
  ``GET /api/events?channel=<slug>`` is the SSE endpoint: subscribe
  the connection, stream ``format_sse_event(event)`` per queued event,
  ``format_sse_heartbeat()`` on idle, unsubscribe on disconnect, and
  enforce the subscription's actor permission before subscribing.
  Clock expiry executes the declared operation through the normal
  operation path (actor, guards, audit) -- never as a side effect here.
- generator.py: a surface with a subscription emits an EventSource
  client for ``/api/events`` with reconnect + last-event-id resume
  from the SSE ``id:``; clock declarations render the countdown from
  tick_clock-shaped state pushed over the same channel.
- simulator.py: scenarios publish synthetic operation events and
  assert subscriber queues; clock scenarios tick deterministically.

Honest limits: in-memory only (no cross-process fan-out, no replay
log beyond each subscriber's bounded queue, no persistence); delivery
is at-most-once per subscriber queue; payloads are not schema-checked
against the entity; tick_clock trusts the caller's elapsed seconds.
"""
import json
import re

__all__ = [
    "DIAGNOSTIC_CODES", "RealtimeError", "KNOWN_EVENTS",
    "parse_subscription", "validate_subscription", "check_subscriptions",
    "Broker", "InMemoryBroker", "format_sse_event", "format_sse_heartbeat",
    "parse_clock_declaration", "validate_clock_declaration",
    "initial_clock_state", "tick_clock", "compute_clock",
]

DIAGNOSTIC_CODES = {
    "W037": "realtime subscription / clock declaration invalid",
}
KNOWN_EVENTS = ("created", "updated", "deleted", "moved", "transitioned",
                "cancelled", "confirmed", "completed", "failed", "*")
_CHANNEL_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_PASCAL_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")
_EVENT_RE = re.compile(r"^(\*|[a-z][a-z0-9_]*|[A-Z][A-Za-z0-9]*)$")


def _diag(message, impact, repair, node=None, severity="error"):
    if isinstance(node, dict):
        node_id, line = node.get("id"), node.get("line")
    else:
        node_id, line = node, None
    return {"code": "W037", "severity": severity, "node": node_id,
            "line": line, "message": message,
            "impact": list(impact), "repair": repair}


class RealtimeError(ValueError):
    """Structured failure carrying a W037 diagnostic."""

    def __init__(self, diagnostic):
        self.diagnostic = diagnostic
        super().__init__(diagnostic["message"])


def _err(message, impact, repair, node=None):
    return RealtimeError(_diag(message, impact, repair, node))


def _fields_of(node_or_spec):
    if isinstance(node_or_spec, dict) and "fields" in node_or_spec:
        return node_or_spec.get("name"), node_or_spec["fields"]
    if isinstance(node_or_spec, dict):
        return node_or_spec.get("name"), node_or_spec
    return None, {}


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip().strip("[]") for v in value if str(v).strip()]
    text = str(value).strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return [p.strip() for p in text.split(",") if p.strip()]


# ============================================================ subscriptions

def parse_subscription(spec):
    """Normalise a subscription declaration::

        {name, channel, entity, events, actor, empty, raw_fields}

    Accepts a node dict, a fields/spec dict, or compact strings:
    ``"standings"``, ``"standings: Match.confirmed, Match.disputed"``,
    ``"channel: standings entity: Match events: [created, confirmed]
    actor: Spectator"``. Malformed input raises RealtimeError (W037);
    semantic checks (declared entity/actor) live in
    validate_subscription."""
    name, fields = _fields_of(spec)
    if isinstance(spec, str):
        text = spec.strip()
        if ":" in text and re.search(r"\b(channel|entity|events?|actor)\s*:",
                                     text):
            fields = {}
            for key, value in re.findall(
                    r"(channel|entity|events?|actor)\s*:\s*"
                    r"(\[[^\]]*\]|[^\s]+(?:\s*,\s*[^\s]+)*)", text):
                fields[key] = value.strip()
        elif ":" in text:
            channel, _, rest = text.partition(":")
            fields = {"channel": channel.strip(),
                      "events": [p.strip() for p in rest.split(",")
                                 if p.strip()]}
        else:
            fields = {"channel": text}
    channel = fields.get("channel", fields.get("topic"))
    entity = fields.get("entity", fields.get("source"))
    events = _as_list(fields.get("events", fields.get("event",
                                                      fields.get("on"))))
    # 'Match.confirmed' event tokens also pin the entity.
    cleaned = []
    for event in events:
        if "." in event:
            ent, _, ev = event.partition(".")
            if entity is None:
                entity = ent
            cleaned.append(ev)
        else:
            cleaned.append(event)
    operations = _as_list(fields.get("operations",
                                     fields.get("operation")))
    for operation in operations:
        if operation not in cleaned:
            cleaned.append(operation)
    return {
        "name": name,
        "channel": str(channel).strip() if channel else None,
        "entity": str(entity).strip() if entity else None,
        "events": cleaned,
        "actor": fields.get("actor", fields.get("actors")),
        "empty": fields.get("empty", fields.get("empty_state")),
        "raw_fields": fields,
    }


def validate_subscription(spec, known_entities=None, known_actors=None,
                          known_operations=None, lifecycle_states=None):
    """W037 diagnostics for one subscription; [] means valid.
    ``lifecycle_states`` (iterable of declared states across entities)
    legitimises state-named events like ``confirmed``."""
    parsed = parse_subscription(spec)
    node = spec if isinstance(spec, dict) and "fields" in spec else \
        (f"subscription:{parsed['name']}" if parsed["name"] else None)
    diags = []
    channel = parsed["channel"]
    if not channel:
        diags.append(_diag(
            f"subscription {parsed['name']} declares no channel",
            ["subscribers cannot address the stream"],
            "Add channel: <slug>, e.g. channel: standings.", node=node))
    elif channel != "*" and not _CHANNEL_RE.match(channel):
        diags.append(_diag(
            f"subscription {parsed['name']} channel {channel!r} is not "
            "a slug",
            ["channel names appear in URLs and SSE routing; spaces and "
             "capitals break both"],
            "Use a lowercase slug: letters, digits, '-' and '_', "
            "starting with a letter.", node=node))
    if known_entities is not None and parsed["entity"] and \
            parsed["entity"] not in known_entities:
        diags.append(_diag(
            f"subscription {parsed['name']} entity "
            f"{parsed['entity']!r} is not declared",
            ["the stream would carry records that do not exist"],
            f"Add entity {parsed['entity']}, or fix the name.",
            node=node))
    if parsed["entity"] and not _PASCAL_RE.match(parsed["entity"]):
        diags.append(_diag(
            f"subscription {parsed['name']} entity "
            f"{parsed['entity']!r} is not an entity name",
            ["entity references are PascalCase names"],
            "Name a declared entity, e.g. entity: Match.", node=node))
    if known_actors is not None and parsed["actor"]:
        for actor in _as_list(parsed["actor"]):
            if actor not in known_actors:
                diags.append(_diag(
                    f"subscription {parsed['name']} actor {actor!r} is "
                    "not declared",
                    ["permission to listen cannot be generated"],
                    f"Add 'actor {actor}', or name a declared actor.",
                    node=node))
    states = set(lifecycle_states or ())
    for event in parsed["events"]:
        if not _EVENT_RE.match(event):
            diags.append(_diag(
                f"subscription {parsed['name']} event {event!r} is "
                "malformed",
                ["the event can never match a published event"],
                "Use a verb/state token (created, confirmed), an "
                "operation name, or *.", node=node))
        elif event in KNOWN_EVENTS or event in states:
            continue
        elif known_operations is not None and event in known_operations:
            continue
        elif _PASCAL_RE.match(event) and known_operations is not None:
            diags.append(_diag(
                f"subscription {parsed['name']} event {event!r} is not "
                "a declared operation",
                ["the stream waits for an operation that does not exist"],
                f"Add operation {event}, or fix the event name.",
                node=node))
        elif known_operations is not None or lifecycle_states is not None:
            diags.append(_diag(
                f"subscription {parsed['name']} event {event!r} is not "
                "a known verb, declared state, or operation",
                ["the event can never fire; the surface looks live "
                 "but never updates"],
                f"Use one of {list(KNOWN_EVENTS)}, a declared "
                "lifecycle state, or an operation name.", node=node))
    return diags


def check_subscriptions(graph_or_specs, known_entities=None,
                        known_actors=None, known_operations=None,
                        lifecycle_states=None):
    """W037 diagnostics for every subscription in a graph (kind
    ``subscription`` nodes; name sets and lifecycle states derived
    when not supplied) or a list of specs."""
    if isinstance(graph_or_specs, dict) and "nodes" in graph_or_specs:
        nodes = graph_or_specs["nodes"]
        if known_entities is None:
            known_entities = {n["name"] for n in nodes
                              if n.get("kind") == "entity"}
        if known_actors is None:
            known_actors = {n["name"] for n in nodes
                            if n.get("kind") == "actor"}
        if known_operations is None:
            known_operations = {n["name"] for n in nodes
                                if n.get("kind") == "operation"}
        if lifecycle_states is None:
            states = set()
            for n in nodes:
                if n.get("kind") == "entity":
                    states.update(_as_list(
                        n.get("fields", {}).get("lifecycle")))
            lifecycle_states = states
        targets = [n for n in nodes if n.get("kind") == "subscription"]
    else:
        targets = list(graph_or_specs or [])
    diags = []
    for target in targets:
        diags.extend(validate_subscription(
            target, known_entities, known_actors, known_operations,
            lifecycle_states))
    return diags


# =================================================================== broker

class Broker:
    """In-memory publish/subscribe with per-subscriber bounded queues.

    ``clock`` stamps published_at; default is a deterministic
    ``seq-<n>`` stamp. Event ids are broker-wide sequence numbers, so
    SSE ``id:`` resume ordering is total within the process."""

    def __init__(self, clock=None, default_max_queue=100):
        self._clock = clock
        self._default_max_queue = max(1, int(default_max_queue))
        self._subscribers = {}
        self._seq = 0

    def subscribe(self, subscription_or_channel, subscriber_id=None,
                  entity=None, events=None, max_queue=None):
        """Register a subscriber; returns its subscription dict
        {id, channel, entity, events, queue_size, dropped}.
        Re-subscribing the same id replaces the old subscription."""
        if isinstance(subscription_or_channel, (dict,)) or \
                (isinstance(subscription_or_channel, str) and
                 (":" in subscription_or_channel or
                  "." in subscription_or_channel)):
            parsed = parse_subscription(subscription_or_channel)
            channel = parsed["channel"]
            entity = entity if entity is not None else parsed["entity"]
            events = events if events is not None else parsed["events"]
            name = parsed["name"]
        else:
            channel, name = str(subscription_or_channel), None
        if not channel or (channel != "*" and
                           not _CHANNEL_RE.match(channel)):
            raise _err(f"cannot subscribe to channel {channel!r}",
                       ["the stream cannot be addressed"],
                       "Use a lowercase slug channel, or * for all.")
        sid = str(subscriber_id or name or
                  f"sub-{len(self._subscribers) + 1}")
        record = {
            "id": sid, "channel": channel, "entity": entity,
            "events": list(events or []),
            "max_queue": max(1, int(max_queue)) if max_queue
            else self._default_max_queue,
            "queue": [], "dropped": 0,
        }
        self._subscribers[sid] = record
        return self._public(record)

    @staticmethod
    def _public(record):
        return {"id": record["id"], "channel": record["channel"],
                "entity": record["entity"], "events": list(record["events"]),
                "queue_size": len(record["queue"]),
                "dropped": record["dropped"]}

    def unsubscribe(self, subscriber_id):
        return self._subscribers.pop(str(subscriber_id), None) is not None

    def subscribers(self, channel=None):
        return [self._public(r) for r in self._subscribers.values()
                if channel is None or r["channel"] == channel]

    def subscriber_count(self, channel=None):
        return len(self.subscribers(channel))

    @staticmethod
    def _matches(record, event):
        if record["channel"] != "*" and \
                record["channel"] != event["channel"]:
            return False
        if record["entity"] and event.get("entity") and \
                record["entity"] != event["entity"]:
            return False
        if record["entity"] and not event.get("entity"):
            return False
        if record["events"] and "*" not in record["events"]:
            if event["type"] not in record["events"] and \
                    event.get("operation") not in record["events"]:
                return False
        return True

    def publish(self, channel, event_type, payload=None, entity=None,
                operation=None):
        """Publish one event; returns {event, delivered_to, dropped}
        where dropped lists subscriber ids that lost their oldest
        queued event to overflow on this publish."""
        if not channel or (channel != "*" and
                           not _CHANNEL_RE.match(str(channel))):
            raise _err(f"cannot publish to channel {channel!r}",
                       ["the stream cannot be addressed"],
                       "Use a lowercase slug channel.")
        if not event_type or not _EVENT_RE.match(str(event_type)):
            raise _err(f"cannot publish event type {event_type!r}",
                       ["subscribers filter on event tokens"],
                       "Use a verb/state token or an operation name.")
        self._seq += 1
        event = {"id": self._seq, "channel": str(channel),
                 "type": str(event_type), "entity": entity,
                 "operation": operation, "payload": payload,
                 "published_at": self._clock() if self._clock
                 else f"seq-{self._seq}"}
        delivered, dropped = [], []
        for record in self._subscribers.values():
            if not self._matches(record, event):
                continue
            if len(record["queue"]) >= record["max_queue"]:
                record["queue"].pop(0)
                record["dropped"] += 1
                dropped.append(record["id"])
            record["queue"].append(dict(event))
            delivered.append(record["id"])
        return {"event": dict(event), "delivered_to": delivered,
                "dropped": dropped}

    def poll(self, subscriber_id, limit=None):
        """Drain up to ``limit`` queued events (all by default)."""
        record = self._subscribers.get(str(subscriber_id))
        if record is None:
            raise _err(f"unknown subscriber {subscriber_id!r}",
                       ["there is no queue to drain"],
                       "Subscribe first, or check the subscriber id.")
        count = len(record["queue"]) if limit is None \
            else max(0, int(limit))
        events, record["queue"] = record["queue"][:count], \
            record["queue"][count:]
        return events

    def peek(self, subscriber_id, limit=None):
        record = self._subscribers.get(str(subscriber_id))
        if record is None:
            raise _err(f"unknown subscriber {subscriber_id!r}",
                       ["there is no queue to inspect"],
                       "Subscribe first, or check the subscriber id.")
        return list(record["queue"] if limit is None
                    else record["queue"][:max(0, int(limit))])


InMemoryBroker = Broker


# ====================================================================== SSE

def format_sse_event(event, event_name=None, event_id=None, retry_ms=None):
    """One text/event-stream frame. ``event`` may be a broker event
    dict (id/type used automatically, whole event JSON-encoded as
    data) or any JSON-serialisable payload / plain string."""
    lines = []
    eid = event_id
    name = event_name
    if isinstance(event, dict) and "channel" in event and "type" in event:
        if eid is None:
            eid = event.get("id")
        if name is None:
            name = event.get("type")
    if eid is not None:
        lines.append(f"id: {eid}")
    if name:
        lines.append(f"event: {name}")
    if retry_ms is not None:
        lines.append(f"retry: {int(retry_ms)}")
    data = event if isinstance(event, str) else json.dumps(
        event, sort_keys=True, default=str)
    for line in str(data).splitlines() or [""]:
        lines.append(f"data: {line}")
    return "\n".join(lines) + "\n\n"


def format_sse_heartbeat(comment="heartbeat"):
    """SSE comment keep-alive frame (ignored by EventSource)."""
    safe = str(comment).replace("\n", " ").replace("\r", " ")
    return f": {safe}\n\n"


# ==================================================================== clocks

_DURATION_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*(ms|s|sec|secs|second|seconds|m|min|mins|"
    r"minute|minutes|h|hr|hrs|hour|hours)?$")
_CLOCK_MMSS_RE = re.compile(r"^(\d+):([0-5]\d)(?::([0-5]\d))?$")


def _duration_seconds(value, what):
    """Seconds (float) from a number (seconds), '10m'/'90s'/'1h',
    '10:00' (mm:ss) or '1:30:00' (hh:mm:ss). W037 on garbage."""
    if isinstance(value, bool):
        raise _err(f"clock {what} {value!r} is not a duration",
                   ["the clock cannot be computed"],
                   "Write e.g. duration: \"10m\", increment: \"5s\".")
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip().lower()
    sign = 1.0
    if text.startswith(("-", "+")):
        sign = -1.0 if text[0] == "-" else 1.0
        text = text[1:].strip()
    m = _CLOCK_MMSS_RE.match(text)
    if m:
        first, second, third = m.groups()
        if third is not None:
            return sign * (int(first) * 3600 + int(second) * 60 + int(third))
        return sign * (int(first) * 60 + int(second))
    # Compound '1h30m' / '2m 30s' via the primitives duration parser.
    if re.fullmatch(r"(\d+(?:\.\d+)?\s*[a-z]+\s*)+", text):
        try:
            from .primitives import parse_duration
            return sign * parse_duration(text).total_seconds()
        except Exception:
            pass
    m = _DURATION_RE.match(text)
    if m:
        amount, unit = float(m.group(1)), m.group(2) or "s"
        factor = {"ms": 0.001, "s": 1, "sec": 1, "secs": 1, "second": 1,
                  "seconds": 1, "m": 60, "min": 60, "mins": 60,
                  "minute": 60, "minutes": 60, "h": 3600, "hr": 3600,
                  "hrs": 3600, "hour": 3600, "hours": 3600}[unit]
        return sign * amount * factor
    raise _err(f"clock {what} {value!r} is not a duration",
               ["the clock cannot be computed"],
               "Write e.g. duration: \"10m\", increment: \"5s\", "
               "or \"10:00\".")


def parse_clock_declaration(spec):
    """Normalise a clock/timer declaration::

        {name, duration_seconds, increment_seconds, expiry_operation,
         warning_at_seconds, cap_at_duration, raw_fields}

    Accepts a node/spec dict with duration, increment (aliases
    increment_per_move/per_move), expiry/expiry_operation/on_expire/
    on_expiry, warning_at, cap_at_duration; or a compact string
    ``"duration: 10m increment: 5s expiry: FlagFall"``. Malformed
    durations raise RealtimeError (W037); semantic checks live in
    validate_clock_declaration."""
    name, fields = _fields_of(spec)
    if isinstance(spec, str):
        fields = {}
        for key, value in re.findall(
                r"(duration|increment|expiry|expiry_operation|on_expire|"
                r"warning_at|cap_at_duration)\s*:\s*([^\s]+)", spec):
            fields[key] = value
        if not fields:
            raise _err(f"cannot parse clock declaration {spec!r}",
                       ["the clock cannot be computed"],
                       "Write \"duration: 10m increment: 5s "
                       "expiry: FlagFall\".")
    duration_raw = fields.get("duration", fields.get("time",
                                                     fields.get("limit")))
    increment_raw = fields.get("increment",
                               fields.get("increment_per_move",
                                          fields.get("per_move", 0)))
    expiry = fields.get("expiry_operation", fields.get(
        "expiry", fields.get("on_expire", fields.get("on_expiry"))))
    warning_raw = fields.get("warning_at", fields.get("warning"))
    cap = fields.get("cap_at_duration", fields.get("cap", False))
    return {
        "name": name,
        "duration_seconds": _duration_seconds(duration_raw, "duration")
        if duration_raw is not None else None,
        "increment_seconds": _duration_seconds(increment_raw, "increment")
        if increment_raw is not None else 0.0,
        "expiry_operation": str(expiry).strip() if expiry else None,
        "warning_at_seconds": _duration_seconds(warning_raw, "warning_at")
        if warning_raw is not None else None,
        "cap_at_duration": cap is True or
        str(cap).strip().lower() in ("true", "yes", "1"),
        "raw_fields": fields,
    }


def validate_clock_declaration(spec, known_operations=None):
    """W037 diagnostics for one clock declaration; [] means valid."""
    node = spec if isinstance(spec, dict) and "fields" in spec else None
    try:
        parsed = parse_clock_declaration(spec)
    except RealtimeError as exc:
        diag = dict(exc.diagnostic)
        if node is not None:
            diag["node"] = node.get("id")
            diag["line"] = node.get("line")
        return [diag]
    if node is None and parsed["name"]:
        node = f"clock:{parsed['name']}"
    diags = []
    if parsed["duration_seconds"] is None:
        diags.append(_diag(
            f"clock {parsed['name']} declares no duration",
            ["there is nothing to count down"],
            "Add duration: \"10m\" (or seconds / \"10:00\").", node=node))
    elif parsed["duration_seconds"] <= 0:
        diags.append(_diag(
            f"clock {parsed['name']} duration "
            f"{parsed['duration_seconds']:g}s is not positive",
            ["the clock expires before it starts"],
            "Declare a positive duration.", node=node))
    if parsed["increment_seconds"] < 0:
        diags.append(_diag(
            f"clock {parsed['name']} increment is negative",
            ["moves would steal time instead of adding it"],
            "Declare increment: \"5s\" or omit it for no increment.",
            node=node))
    expiry = parsed["expiry_operation"]
    if not expiry:
        diags.append(_diag(
            f"clock {parsed['name']} declares no expiry operation",
            ["time running out changes nothing in the product"],
            "Add expiry: <Operation> naming what happens at zero.",
            node=node))
    elif not _PASCAL_RE.match(expiry):
        diags.append(_diag(
            f"clock {parsed['name']} expiry {expiry!r} is not an "
            "operation name",
            ["expiry must run as a declared, audited operation"],
            "Name a PascalCase operation, e.g. expiry: FlagFall.",
            node=node))
    elif known_operations is not None and expiry not in known_operations:
        diags.append(_diag(
            f"clock {parsed['name']} expiry operation {expiry!r} is "
            "not declared",
            ["the clock would expire into a missing operation"],
            f"Add operation {expiry}, or fix the name.", node=node))
    warning = parsed["warning_at_seconds"]
    if warning is not None and parsed["duration_seconds"] is not None \
            and not 0 < warning < parsed["duration_seconds"]:
        diags.append(_diag(
            f"clock {parsed['name']} warning_at {warning:g}s is not "
            "inside the duration",
            ["the low-time warning fires immediately or never"],
            "Set warning_at below the duration, e.g. \"60s\".",
            node=node, severity="warning"))
    return diags


def initial_clock_state(spec):
    """Fresh tick state for a clock declaration."""
    parsed = spec if isinstance(spec, dict) and \
        "duration_seconds" in spec else parse_clock_declaration(spec)
    if parsed["duration_seconds"] is None:
        raise _err("clock declares no duration",
                   ["there is nothing to count down"],
                   "Add duration: \"10m\".")
    return {"remaining_seconds": parsed["duration_seconds"],
            "elapsed_seconds": 0.0, "moves": 0, "expired": False,
            "just_expired": False, "expiry_operation": None,
            "warning": False}


def tick_clock(spec, state=None, elapsed_seconds=0, moves=0):
    """Pure tick: deduct elapsed, add increment per completed move.

    Returns a NEW state dict {remaining_seconds, elapsed_seconds,
    moves, expired, just_expired, expiry_operation, warning}; the
    input state is not mutated. ``just_expired`` is true only on the
    tick that crosses zero, and only then is ``expiry_operation``
    populated (run it once, through the normal operation path).
    Negative elapsed/moves raise RealtimeError (W037). Ticking an
    already-expired clock stays expired and never re-fires expiry."""
    parsed = spec if isinstance(spec, dict) and \
        "duration_seconds" in spec else parse_clock_declaration(spec)
    if parsed["duration_seconds"] is None:
        raise _err("clock declares no duration",
                   ["there is nothing to count down"],
                   "Add duration: \"10m\".")
    if float(elapsed_seconds) < 0 or int(moves) < 0:
        raise _err("clock tick elapsed/moves cannot be negative",
                   ["time would run backwards"],
                   "Pass the real elapsed seconds and completed moves.")
    current = dict(state) if state else initial_clock_state(parsed)
    remaining = float(current.get("remaining_seconds",
                                  parsed["duration_seconds"]))
    was_expired = bool(current.get("expired")) or remaining <= 0
    remaining = remaining - float(elapsed_seconds) + \
        parsed["increment_seconds"] * int(moves)
    if parsed["cap_at_duration"]:
        remaining = min(remaining, parsed["duration_seconds"])
    expired = was_expired or remaining <= 0
    just_expired = expired and not was_expired
    remaining = max(0.0, remaining)
    warning_at = parsed["warning_at_seconds"]
    return {
        "remaining_seconds": remaining,
        "elapsed_seconds": float(current.get("elapsed_seconds", 0))
        + float(elapsed_seconds),
        "moves": int(current.get("moves", 0)) + int(moves),
        "expired": expired,
        "just_expired": just_expired,
        "expiry_operation": parsed["expiry_operation"]
        if just_expired else None,
        "warning": bool(warning_at is not None and not expired
                        and remaining <= warning_at),
    }


# Alias: computation-flavoured name for the same pure function.
compute_clock = tick_clock
