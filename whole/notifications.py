"""Whole v0.8 notifications primitive: channels, templates, consent,
sandbox delivery ledger. No network, ever, in this module.

Canonical declaration proposed for v0.8::

    notification EntryConfirmed {
      channel: email
      actor: Player
      template: "Hi {full_name}, your entry for {tournament} is confirmed."
      subject: "Entry confirmed: {tournament}"
      consent: "Player opted in to email at registration; revocable"
      failure: "keep the entry, show the confirmation in app, retry email"
    }

    workflow EntryFlow {
      trigger: "entry created"
      steps: [EnterTournament, EntryConfirmed]
      ...
    }

Channels are exactly ``in_app``, ``email``, ``sms``, ``push``.
Templates use ``{var}`` / ``{nested.var}`` placeholders (``{{`` and
``}}`` are literal braces; a simple ``{amount:.2f}`` format spec is
honoured). A missing variable is an error naming every missing name --
a half-rendered notification is never queued.

Consent is per recipient *and* per channel, default-deny: a delivery
to a recipient who has not granted that channel is recorded as failed
with reason ``consent_denied`` and an audit entry; it is never sent.
Consent is checked at delivery time, so revoking between enqueue and
deliver blocks the send. ``allow_all=True`` exists for local sandbox
demos only and is labelled as such in every audit entry it permits.

Delivery lifecycle: ``queued -> sent`` or ``queued -> failed``;
a failed delivery may be retried while ``retry_count < max_retries``
(retry_count counts retries after the first attempt; attempts counts
all tries). The sandbox sender is a callable
``sender(delivery) -> truthy`` that may raise to simulate provider
failure; the default sender always succeeds locally. Idempotency keys
deduplicate enqueue: the same key returns the existing delivery.

Every state change appends to an audit log
``{seq, delivery_id, event, at, detail}``; ``at`` comes from an
injectable clock (default: a deterministic sequence stamp, so tests
and simulations are reproducible -- pass a real clock in production
wiring).

Diagnostics (suggested, coordinator to register in checker.py)
--------------------------------------------------------------
W036 notification declaration invalid: unknown channel, missing
     template/consent/failure, undeclared actor/operation reference,
     template variable with no declared source, or a delivery blocked
     by missing consent / missing template variable at runtime.
Shape mirrors the checker: {code, severity, node, line, message,
impact, repair}.

Integration points for the coordinator (exact)
----------------------------------------------
- parser.py: add ``notification`` to KINDS (until then declarations
  arrive as logic/workflow fields or plain dicts; every function here
  accepts a node dict, a fields dict, or a plain spec dict).
- checker.py ``check()``: register W036; per notification node call
  ``validate_notification_declaration(node, known_actors=...,
  known_operations=...)``; warn when a money/safeguarding workflow
  notifies on email/sms/push with no consent field.
- runtime.py: own one NotificationCenter per product; operation /
  workflow completion enqueues declared notifications with record
  fields as template variables; expose ``GET /api/notifications``
  (ledger + audit) and ``POST /api/notifications/<id>/retry``;
  consent grants/revocations persist alongside identity consent and
  feed ``ConsentBook``. Real providers plug in as the ``sender``
  callable behind consent -- this module must never grow network code.
- generator.py: in_app deliveries render in the generated inbox/toast
  component; email/sms/push render as declared channel badges on the
  workflow view; template variables render read-only.
- simulator.py: scenarios assert queued->sent and consent-denied
  paths using the sandbox sender; no real message is ever sent.

Honest limits: sandbox only -- no provider, no deliverability, no
bounce/webhook handling, no scheduling/quiet-hours, no localisation;
recipient address checks are shape-only (email regex, phone digits),
not verification that the address belongs to the recipient.
"""
import re

__all__ = [
    "DIAGNOSTIC_CODES", "CHANNELS", "NotificationError",
    "render_template", "template_variables",
    "ConsentBook", "NotificationCenter", "SandboxNotificationService",
    "parse_notification_declaration",
    "validate_notification_declaration", "check_notifications",
]

DIAGNOSTIC_CODES = {
    "W036": "notification declaration / template / consent invalid",
}
CHANNELS = ("in_app", "email", "sms", "push")
_CHANNEL_ALIASES = {"in-app": "in_app", "inapp": "in_app", "app": "in_app",
                    "mail": "email", "text": "sms", "push_notification": "push"}
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^\+?[\d][\d\s\-()]{5,}$")
_PLACEHOLDER_RE = re.compile(
    r"\{\{|\}\}|\{([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*)"
    r"(?::([^{}]+))?\}")


def _diag(message, impact, repair, node=None, severity="error"):
    if isinstance(node, dict):
        node_id, line = node.get("id"), node.get("line")
    else:
        node_id, line = node, None
    return {"code": "W036", "severity": severity, "node": node_id,
            "line": line, "message": message,
            "impact": list(impact), "repair": repair}


class NotificationError(ValueError):
    """Structured failure carrying a W036 diagnostic."""

    def __init__(self, diagnostic):
        self.diagnostic = diagnostic
        super().__init__(diagnostic["message"])


def _err(message, impact, repair, node=None):
    return NotificationError(_diag(message, impact, repair, node))


def normalise_channel(channel):
    """Canonical channel name or None."""
    text = str(channel or "").strip().lower()
    text = _CHANNEL_ALIASES.get(text, text)
    return text if text in CHANNELS else None


# ================================================================ templates

def template_variables(template):
    """Placeholder names in first-use order ({{ }} escapes excluded)."""
    names = []
    for m in _PLACEHOLDER_RE.finditer(str(template or "")):
        if m.group(1) and m.group(1) not in names:
            names.append(m.group(1))
    return names


def _lookup_var(name, variables):
    value = variables
    for part in name.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        else:
            return None, False
    return value, value is not None


def render_template(template, variables=None):
    """Render {vars}; missing/None variables raise NotificationError
    naming every missing name. Extra variables are ignored."""
    variables = dict(variables or {})
    missing = [name for name in template_variables(template)
               if not _lookup_var(name, variables)[1]]
    if missing:
        raise _err(
            f"template {str(template)[:60]!r} is missing variable(s) "
            f"{missing}",
            ["a half-rendered notification would reach the recipient"],
            f"Pass {missing} from the record/input, or fix the "
            "template placeholder names.")

    def replace(m):
        if m.group(0) == "{{":
            return "{"
        if m.group(0) == "}}":
            return "}"
        value, _ = _lookup_var(m.group(1), variables)
        if m.group(2):
            try:
                return format(value, m.group(2))
            except (ValueError, TypeError):
                raise _err(
                    f"template variable {m.group(1)!r} value {value!r} "
                    f"does not fit format {m.group(2)!r}",
                    ["the notification cannot be rendered"],
                    "Pass a value of the formatted type, or drop the "
                    "format spec.")
        return str(value)

    return _PLACEHOLDER_RE.sub(replace, str(template or ""))


# ================================================================== consent

def recipient_id(recipient):
    """Stable id for a recipient dict/str: id, then email/phone/name."""
    if isinstance(recipient, dict):
        for key in ("id", "_id", "email", "phone", "name", "recipient"):
            if recipient.get(key) not in (None, ""):
                return str(recipient[key])
        return ""
    return str(recipient or "")


class ConsentBook:
    """Per-recipient, per-channel consent. Default deny.

    Seed forms: {recipient_id: {channel: bool}} or
    {recipient_id: [channel, ...]}. A recipient dict carrying its own
    ``consent: {email: true}`` or ``channels: [...]`` is honoured by
    has_consent without seeding."""

    def __init__(self, seed=None, allow_all=False):
        self.allow_all = bool(allow_all)
        self._grants = {}
        for rid, value in dict(seed or {}).items():
            if isinstance(value, dict):
                for channel, granted in value.items():
                    self.set_consent(rid, channel, bool(granted))
            else:
                for channel in value or []:
                    self.set_consent(rid, channel, True)

    def set_consent(self, recipient, channel, granted=True):
        canon = normalise_channel(channel)
        if canon is None:
            raise _err(f"unknown notification channel {channel!r}",
                       ["consent cannot be recorded for a channel that "
                        "does not exist"],
                       f"Use one of {list(CHANNELS)}.")
        self._grants.setdefault(recipient_id(recipient), {})[canon] = \
            bool(granted)
        return self

    def grant(self, recipient, channels):
        for channel in channels if isinstance(channels, (list, tuple)) \
                else [channels]:
            self.set_consent(recipient, channel, True)
        return self

    def revoke(self, recipient, channels=None):
        rid = recipient_id(recipient)
        if channels is None:
            self._grants[rid] = {c: False for c in CHANNELS}
        else:
            for channel in channels if isinstance(channels, (list, tuple)) \
                    else [channels]:
                self.set_consent(recipient, channel, False)
        return self

    def has_consent(self, recipient, channel):
        canon = normalise_channel(channel)
        if canon is None:
            return False
        rid = recipient_id(recipient)
        if rid in self._grants and canon in self._grants[rid]:
            return self._grants[rid][canon]
        if isinstance(recipient, dict):
            consent = recipient.get("consent")
            if isinstance(consent, dict) and canon in consent:
                return bool(consent[canon])
            channels = recipient.get("channels") or \
                recipient.get("notification_channels")
            if channels:
                return canon in [normalise_channel(c) for c in channels]
        return self.allow_all

    def snapshot(self):
        return {rid: dict(grants) for rid, grants in self._grants.items()}


# ============================================================ declarations

def _fields_of(node_or_spec):
    if isinstance(node_or_spec, dict) and "fields" in node_or_spec:
        return node_or_spec.get("name"), node_or_spec["fields"]
    if isinstance(node_or_spec, dict):
        return node_or_spec.get("name"), node_or_spec
    return None, {}


def parse_notification_declaration(node_or_spec):
    """Normalise a notification node/spec dict::

        {name, channel, channels, actor, template, subject,
         variables, consent, failure, operation, raw_fields}"""
    name, fields = _fields_of(node_or_spec)
    raw_channels = fields.get("channels", fields.get("channel"))
    if raw_channels is None:
        channels = []
    elif isinstance(raw_channels, list):
        channels = [str(c) for c in raw_channels]
    else:
        channels = [c.strip() for c in str(raw_channels).split(",")
                    if c.strip()]
    template = fields.get("template", fields.get("body",
                                                  fields.get("message")))
    return {
        "name": name,
        "channel": normalise_channel(channels[0]) if channels else None,
        "channels": [normalise_channel(c) or c for c in channels],
        "actor": fields.get("actor", fields.get("recipient")),
        "template": template,
        "subject": fields.get("subject"),
        "variables": template_variables(template or "") +
        [v for v in template_variables(fields.get("subject") or "")
         if v not in template_variables(template or "")],
        "consent": fields.get("consent"),
        "failure": fields.get("failure", fields.get("on_failure")),
        "operation": fields.get("operation", fields.get("trigger")),
        "raw_fields": fields,
    }


def validate_notification_declaration(node_or_spec, known_actors=None,
                                      known_operations=None,
                                      known_variables=None):
    """W036 diagnostics for one declaration; [] means valid."""
    spec = parse_notification_declaration(node_or_spec)
    node = node_or_spec if isinstance(node_or_spec, dict) and \
        "fields" in node_or_spec else \
        (f"notification:{spec['name']}" if spec["name"] else None)
    diags = []
    if not spec["channels"]:
        diags.append(_diag(
            f"notification {spec['name']} declares no channel",
            ["nothing can be delivered; the channel decides consent, "
             "address shape and provider"],
            f"Add channel: one of {list(CHANNELS)}.", node=node))
    for channel in spec["channels"]:
        if channel not in CHANNELS:
            diags.append(_diag(
                f"notification {spec['name']} channel {channel!r} is "
                "unknown",
                ["no delivery route or consent rule exists for it"],
                f"Use one of {list(CHANNELS)}.", node=node))
    if not spec["template"]:
        diags.append(_diag(
            f"notification {spec['name']} declares no template",
            ["the message text would be invented at send time"],
            "Add template: \"... {variable} ...\" with the exact copy.",
            node=node))
    if "email" in spec["channels"] and not spec["subject"]:
        diags.append(_diag(
            f"notification {spec['name']} is email with no subject",
            ["recipients cannot tell what the message is before opening"],
            "Add subject: \"...\" (variables allowed).",
            node=node, severity="warning"))
    if set(spec["channels"]) & {"email", "sms", "push"} and \
            not spec["consent"]:
        diags.append(_diag(
            f"notification {spec['name']} reaches outside the app "
            f"({sorted(set(spec['channels']) & {'email', 'sms', 'push'})}) "
            "with no consent declaration",
            ["messages could be sent to people who never opted in"],
            "Add consent: who opted in, where, and how they revoke.",
            node=node))
    if known_actors is not None and spec["actor"] and \
            str(spec["actor"]) not in known_actors:
        diags.append(_diag(
            f"notification {spec['name']} actor {spec['actor']!r} is "
            "not declared",
            ["the recipient set is undefined"],
            f"Add 'actor {spec['actor']}', or name a declared actor.",
            node=node))
    # Only an explicit operation: field is a reference; trigger: prose
    # ("entry created") is descriptive and never checked as a name.
    operation_ref = spec["raw_fields"].get("operation")
    if known_operations is not None and operation_ref and \
            str(operation_ref) not in known_operations:
        diags.append(_diag(
            f"notification {spec['name']} operation "
            f"{operation_ref!r} is not declared",
            ["the notification fires from an operation that does not exist"],
            f"Add operation {operation_ref}, or fix the reference.",
            node=node))
    if known_variables is not None:
        unknown = [v for v in spec["variables"]
                   if v.split(".")[0] not in known_variables]
        if unknown:
            diags.append(_diag(
                f"notification {spec['name']} template variable(s) "
                f"{unknown} have no declared source",
                ["rendering would fail or invent values at send time"],
                f"Pass {unknown} from the record/input, or fix the "
                "placeholder names.", node=node))
    return diags


def check_notifications(graph_or_nodes, known_actors=None,
                        known_operations=None):
    """W036 diagnostics for every notification node in a graph (or a
    list of nodes/specs). Actor/operation name sets are derived from
    the graph when not supplied."""
    if isinstance(graph_or_nodes, dict) and "nodes" in graph_or_nodes:
        nodes = graph_or_nodes["nodes"]
        if known_actors is None:
            known_actors = {n["name"] for n in nodes
                            if n.get("kind") == "actor"}
        if known_operations is None:
            known_operations = {n["name"] for n in nodes
                                if n.get("kind") == "operation"}
        targets = [n for n in nodes if n.get("kind") == "notification"]
    else:
        targets = list(graph_or_nodes or [])
    diags = []
    for target in targets:
        diags.extend(validate_notification_declaration(
            target, known_actors, known_operations))
    return diags


# ================================================================ delivery

class NotificationCenter:
    """Sandbox delivery ledger. No network: ``sender`` is a local
    callable; the default always succeeds.

    ``consent``: a ConsentBook, a seed dict for one, or None
    (default-deny for everyone). ``allow_all=True`` is a labelled
    sandbox shortcut. ``templates``: {name: {channel, subject, body}}
    or {name: body-string}. ``clock``: callable returning a stamp;
    default is a deterministic ``seq-<n>`` stamp."""

    def __init__(self, consent=None, templates=None, max_retries=3,
                 sender=None, clock=None, allow_all=False):
        if isinstance(consent, ConsentBook):
            self.consent = consent
            if allow_all:
                self.consent.allow_all = True
        else:
            self.consent = ConsentBook(consent, allow_all=allow_all)
        self.max_retries = max(0, int(max_retries))
        self._sender = sender
        self._clock = clock
        self._seq = 0
        self._deliveries = {}
        self._order = []
        self._by_idempotency_key = {}
        self._audit = []
        self.templates = {}
        for name, spec in dict(templates or {}).items():
            if isinstance(spec, dict):
                self.declare_template(
                    name, spec.get("channel", "in_app"),
                    spec.get("body", spec.get("template", "")),
                    subject=spec.get("subject"))
            else:
                self.declare_template(name, "in_app", spec)

    # -- internals ----------------------------------------------------
    def _stamp(self):
        self._seq += 1
        return self._clock() if self._clock else f"seq-{self._seq}"

    def _log(self, delivery, event, detail=""):
        entry = {"seq": len(self._audit) + 1,
                 "delivery_id": delivery["id"] if delivery else None,
                 "event": event, "at": self._stamp(), "detail": detail}
        self._audit.append(entry)
        if delivery is not None:
            delivery["audit"].append(dict(entry))
            delivery["updated_at"] = entry["at"]
        return entry

    @staticmethod
    def _copy(delivery):
        copied = dict(delivery)
        copied["audit"] = [dict(a) for a in delivery["audit"]]
        copied["variables"] = dict(delivery["variables"])
        return copied

    def _address_problem(self, recipient, channel):
        if channel == "email":
            address = recipient.get("email") if isinstance(recipient, dict) \
                else recipient
            if not address or not _EMAIL_RE.match(str(address)):
                return f"recipient has no valid email address ({address!r})"
        if channel == "sms":
            phone = recipient.get("phone") if isinstance(recipient, dict) \
                else recipient
            if not phone or not _PHONE_RE.match(str(phone)):
                return f"recipient has no valid phone number ({phone!r})"
        if channel == "push":
            token = recipient.get("push_token", recipient.get("device")) \
                if isinstance(recipient, dict) else None
            if isinstance(recipient, dict) and not token:
                return "recipient has no push token/device registered"
        return None

    # -- templates ------------------------------------------------------
    def declare_template(self, name, channel, body, subject=None):
        canon = normalise_channel(channel)
        if canon is None:
            raise _err(f"template {name!r} channel {channel!r} is unknown",
                       ["no delivery route exists for it"],
                       f"Use one of {list(CHANNELS)}.")
        if not str(body or "").strip():
            raise _err(f"template {name!r} has no body",
                       ["an empty notification would be sent"],
                       "Write the exact message copy with {variables}.")
        self.templates[str(name)] = {
            "name": str(name), "channel": canon, "body": str(body),
            "subject": subject,
            "variables": template_variables(body) +
            [v for v in template_variables(subject or "")
             if v not in template_variables(body)]}
        return dict(self.templates[str(name)])

    # -- lifecycle ------------------------------------------------------
    def enqueue(self, recipient, channel=None, template=None,
                variables=None, body=None, subject=None,
                idempotency_key=None):
        """Queue a delivery (status queued). Template rendering and
        channel/address shape are validated now; consent is checked at
        deliver time. Missing template variable raises W036 and queues
        nothing."""
        if idempotency_key is not None and \
                idempotency_key in self._by_idempotency_key:
            return self._copy(self._deliveries[
                self._by_idempotency_key[idempotency_key]])
        template_name = None
        if template is not None and str(template) in self.templates:
            spec = self.templates[str(template)]
            template_name = spec["name"]
            channel = channel or spec["channel"]
            body = body if body is not None else spec["body"]
            subject = subject if subject is not None else spec["subject"]
        elif template is not None and body is None:
            body = str(template)  # inline template text
        canon = normalise_channel(channel)
        if canon is None:
            raise _err(f"unknown notification channel {channel!r}",
                       ["no delivery route or consent rule exists for it"],
                       f"Use one of {list(CHANNELS)}.")
        if not str(body or "").strip():
            raise _err("notification has no template/body",
                       ["an empty notification would be sent"],
                       "Declare a template or pass body text.")
        variables = dict(variables or {})
        rendered_body = render_template(body, variables)
        rendered_subject = render_template(subject, variables) \
            if subject else None
        rid = recipient_id(recipient)
        if not rid:
            raise _err("notification recipient has no id/email/phone/name",
                       ["the delivery cannot be addressed or audited"],
                       "Pass a recipient id or a dict with id/email/phone.")
        delivery_id = f"ntf-{len(self._order) + 1}"
        delivery = {
            "id": delivery_id, "recipient": recipient,
            "recipient_id": rid, "channel": canon,
            "template": template_name, "subject": rendered_subject,
            "body": rendered_body, "variables": variables,
            "status": "queued", "attempts": 0, "retry_count": 0,
            "max_retries": self.max_retries, "error": None,
            "reason": None, "idempotency_key": idempotency_key,
            "created_at": None, "updated_at": None, "audit": [],
        }
        self._deliveries[delivery_id] = delivery
        self._order.append(delivery_id)
        if idempotency_key is not None:
            self._by_idempotency_key[idempotency_key] = delivery_id
        entry = self._log(delivery, "queued",
                          f"{canon} to {rid}"
                          + (f" via {template_name}" if template_name else ""))
        delivery["created_at"] = entry["at"]
        return self._copy(delivery)

    def deliver(self, delivery_id):
        """Attempt delivery of a queued/failed delivery. Consent and
        address are re-checked now; failure is recorded, not raised.
        Delivering a sent delivery is an idempotent no-op."""
        delivery = self._deliveries.get(str(delivery_id))
        if delivery is None:
            raise _err(f"unknown delivery {delivery_id!r}",
                       ["there is nothing to deliver"],
                       "Use an id returned by enqueue/send.")
        if delivery["status"] == "sent":
            return self._copy(delivery)
        if delivery["status"] == "failed" and \
                delivery["retry_count"] >= delivery["max_retries"] and \
                delivery["attempts"] > 0:
            self._log(delivery, "retry_exhausted",
                      f"{delivery['attempts']} attempts, "
                      f"max_retries {delivery['max_retries']}")
            return self._copy(delivery)
        if delivery["attempts"] > 0:
            delivery["retry_count"] += 1
        delivery["attempts"] += 1
        if not self.consent.has_consent(delivery["recipient"],
                                        delivery["channel"]):
            delivery["status"] = "failed"
            delivery["reason"] = "consent_denied"
            delivery["error"] = (
                f"recipient {delivery['recipient_id']} has not granted "
                f"{delivery['channel']} consent")
            self._log(delivery, "consent_denied", delivery["error"])
            return self._copy(delivery)
        problem = self._address_problem(delivery["recipient"],
                                        delivery["channel"])
        if problem:
            delivery["status"] = "failed"
            delivery["reason"] = "bad_address"
            delivery["error"] = problem
            self._log(delivery, "failed", problem)
            return self._copy(delivery)
        try:
            result = self._sender(self._copy(delivery)) \
                if self._sender else True
            if result is False:
                raise RuntimeError("sandbox sender refused the delivery")
        except Exception as exc:  # provider failure is delivery data
            delivery["status"] = "failed"
            delivery["reason"] = "sender_error"
            delivery["error"] = f"{type(exc).__name__}: {exc}"
            self._log(delivery, "failed", delivery["error"])
            return self._copy(delivery)
        delivery["status"] = "sent"
        delivery["reason"] = None
        delivery["error"] = None
        detail = f"{delivery['channel']} to {delivery['recipient_id']}"
        if self.consent.allow_all:
            detail += " (sandbox allow_all consent)"
        self._log(delivery, "sent", detail)
        return self._copy(delivery)

    def send(self, recipient, channel=None, template=None, variables=None,
             body=None, subject=None, idempotency_key=None):
        """Enqueue + deliver in one call; returns the delivery."""
        queued = self.enqueue(recipient, channel, template, variables,
                              body, subject, idempotency_key)
        if queued["status"] == "sent":
            return queued
        return self.deliver(queued["id"])

    def retry(self, delivery_id):
        """Retry a failed delivery within its retry budget."""
        delivery = self._deliveries.get(str(delivery_id))
        if delivery is None:
            raise _err(f"unknown delivery {delivery_id!r}",
                       ["there is nothing to retry"],
                       "Use an id returned by enqueue/send.")
        if delivery["status"] != "failed":
            return self._copy(delivery)
        return self.deliver(delivery_id)

    # -- ledger ---------------------------------------------------------
    def get(self, delivery_id):
        delivery = self._deliveries.get(str(delivery_id))
        return self._copy(delivery) if delivery else None

    def ledger(self, status=None, channel=None, recipient=None):
        """Delivery copies, oldest first, optionally filtered."""
        out = []
        for delivery_id in self._order:
            delivery = self._deliveries[delivery_id]
            if status and delivery["status"] != status:
                continue
            if channel and delivery["channel"] != normalise_channel(channel):
                continue
            if recipient and delivery["recipient_id"] != \
                    recipient_id(recipient):
                continue
            out.append(self._copy(delivery))
        return out

    # Alias: deliveries() reads naturally at call sites.
    deliveries = ledger

    def audit_log(self):
        return [dict(entry) for entry in self._audit]

    def counts(self):
        result = {"queued": 0, "sent": 0, "failed": 0, "total": 0}
        for delivery in self._deliveries.values():
            result[delivery["status"]] += 1
            result["total"] += 1
        return result


# Descriptive alias for coordinator wiring.
SandboxNotificationService = NotificationCenter
