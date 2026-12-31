"""Security hardening primitives (v0.4, stdlib only).

Key handling rules (non-negotiable):
- Signing keys come from an environment variable or a key file with
  0600 permissions. Keys are NEVER committed to the repo, never logged,
  never embedded in generated output.
- Tokens are stored only as SHA-256 hashes; the plaintext is shown to
  the holder once at issue time.
- All signature/token comparisons are constant-time (hmac.compare_digest).

Pieces: TokenStore (expiry + revocation), HMAC event signing for sync,
registry manifest signing, path sandbox for agent file writes, rate
limiter, secure response headers.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlparse


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str).encode("utf-8")


# -- keys ------------------------------------------------------------------

MIN_KEY_BYTES = 16


def generate_key(nbytes=32) -> bytes:
    """Mint a fresh signing key. Store it in env/secret manager, not git."""
    if not isinstance(nbytes, int) or nbytes < MIN_KEY_BYTES:
        raise ValueError(f"signing keys must be at least {MIN_KEY_BYTES} bytes")
    return secrets.token_bytes(nbytes)


def load_key(env_var="WHOLE_SYNC_KEY", key_file=None):
    """Load a signing key from env (hex or raw) or a 0600 key file.

    Returns bytes, or None if neither source is configured. Raises
    PermissionError if a key file is group/world-readable.
    """
    raw = os.environ.get(env_var)
    if raw:
        raw = raw.strip()
        try:
            key = bytes.fromhex(raw)
        except ValueError:
            key = raw.encode("utf-8")
        if len(key) < MIN_KEY_BYTES:
            raise ValueError(
                f"{env_var} decodes to {len(key)} bytes; signing keys "
                f"must be at least {MIN_KEY_BYTES} bytes "
                "(generate_key() mints 32)")
        return key
    if key_file:
        path = Path(key_file)
        if path.is_file():
            mode = path.stat().st_mode & 0o777
            if mode & 0o077:
                raise PermissionError(
                    f"key file {path} is mode {oct(mode)}; chmod 600 it "
                    "before use")
            data = path.read_bytes().strip()
            try:
                key = bytes.fromhex(data.decode("ascii"))
            except (ValueError, UnicodeDecodeError):
                key = data
            if len(key) < MIN_KEY_BYTES:
                raise ValueError(
                    f"key file {path} holds {len(key)} bytes; signing "
                    f"keys must be at least {MIN_KEY_BYTES} bytes")
            return key
    return None


# -- tokens: expiry + revocation --------------------------------------------

class TokenStore:
    """Opaque actor tokens with TTL, scopes and revocation.

    Only SHA-256 hashes are kept. ``clock`` is injectable for tests.
    """

    def __init__(self, clock=time.time, max_tokens=100000):
        if max_tokens <= 0:
            raise ValueError("max_tokens must be > 0")
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens = {}  # hash -> {actor, scopes, expires_at, revoked}
        self.max_tokens = max_tokens

    def issue(self, actor, ttl_seconds=3600, scopes=None):
        if not isinstance(actor, str) or not actor:
            raise ValueError("actor must be a non-empty string")
        if scopes is not None and not all(
                isinstance(scope, str) for scope in scopes):
            raise ValueError("scopes must be strings")
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive or None")
        with self._lock:
            if len(self._tokens) >= self.max_tokens:
                now = self._clock()
                dead = [d for d, r in self._tokens.items()
                        if r["expires_at"] is not None
                        and now >= r["expires_at"]]
                for d in dead:
                    del self._tokens[d]
                if len(self._tokens) >= self.max_tokens:
                    raise RuntimeError(
                        "token store is full; revoke or prune before "
                        "issuing more tokens")
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        expires = None if ttl_seconds is None else self._clock() + ttl_seconds
        with self._lock:
            self._tokens[digest] = {
                "actor": actor, "scopes": list(scopes or []),
                "expires_at": expires, "revoked": False,
                "issued_at": self._clock(),
            }
        return token

    def validate(self, token, required_scope=None):
        """Return {actor, scopes, expires_at} or None if invalid.

        Invalid means unknown, revoked, expired, or missing the
        required scope. Callers must not distinguish these to clients.
        """
        if not token or not isinstance(token, str):
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            record = self._tokens.get(digest)
            if record is None or record["revoked"]:
                return None
            if (record["expires_at"] is not None
                    and self._clock() >= record["expires_at"]):
                return None
            if required_scope and required_scope not in record["scopes"]:
                return None
            return {"actor": record["actor"],
                    "scopes": list(record["scopes"]),
                    "expires_at": record["expires_at"]}

    def revoke(self, token):
        if not token or not isinstance(token, str):
            return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            record = self._tokens.get(digest)
            if record is None or record["revoked"]:
                return False
            record["revoked"] = True
            return True

    def revoke_actor(self, actor):
        count = 0
        with self._lock:
            for record in self._tokens.values():
                if record["actor"] == actor and not record["revoked"]:
                    record["revoked"] = True
                    count += 1
        return count

    def prune_expired(self):
        now = self._clock()
        with self._lock:
            dead = [d for d, r in self._tokens.items()
                    if r["expires_at"] is not None
                    and now >= r["expires_at"]]
            for d in dead:
                del self._tokens[d]
        return len(dead)


# -- HMAC signing: sync events + registry manifests --------------------------

def _sign(payload: dict, key: bytes, field="signature") -> dict:
    if not key:
        raise ValueError("signing key is required (see load_key)")
    unsigned = {k: v for k, v in payload.items() if k != field}
    mac = hmac.new(key, _canonical(unsigned), hashlib.sha256).hexdigest()
    signed = dict(payload)
    signed[field] = mac
    return signed


def _verify(payload, key, field="signature") -> bool:
    if not key or not isinstance(payload, dict):
        return False
    signature = payload.get(field)
    if not signature or not isinstance(signature, str):
        return False
    unsigned = {k: v for k, v in payload.items() if k != field}
    expected = hmac.new(key, _canonical(unsigned),
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


def sign_event(event: dict, key: bytes) -> dict:
    """Return a copy of a sync event with an HMAC ``signature`` field."""
    return _sign(event, key)


def verify_event(event, key: bytes) -> bool:
    """True only if the event signature is valid under ``key``.

    Forged events, tampered fields, wrong keys and missing signatures
    all return False.
    """
    return _verify(event, key)


def sign_manifest(manifest: dict, key: bytes) -> dict:
    """Return a copy of a registry manifest with a ``signature`` field."""
    return _sign(manifest, key)


def verify_manifest(manifest, key: bytes) -> bool:
    """True only if the manifest signature is valid under ``key``."""
    return _verify(manifest, key)


# -- path sandbox -------------------------------------------------------------

def safe_join(root, *parts) -> Path:
    """Join ``parts`` under ``root``; raise ValueError on any escape.

    Rejects absolute parts, ``..`` traversal and symlinks that resolve
    outside the root. Use for every agent-driven file write (MCP
    apply_patch, playground builds, registry installs).
    """
    root_path = Path(root).resolve()
    candidate = root_path
    for part in parts:
        if isinstance(part, bytes) or "\x00" in str(part):
            raise ValueError(f"invalid path part: {part!r}")
        text = str(part)
        # Windows-shaped escapes must not slip through on POSIX and
        # explode later on Windows: drive letters, UNC prefixes and
        # backslash ".." segments are refused on every platform.
        if re.match(r"^[A-Za-z]:", text) or text.startswith("\\\\"):
            raise ValueError(f"absolute path not allowed: {part!r}")
        if ".." in text.split("\\"):
            raise ValueError(f"path escapes sandbox root: {part!r}")
        part_path = Path(part)
        if part_path.is_absolute():
            raise ValueError(f"absolute path not allowed: {part!r}")
        candidate = candidate / part_path
    resolved = candidate.resolve()
    if resolved != root_path and root_path not in resolved.parents:
        raise ValueError(
            f"path escapes sandbox root {root_path}: {parts!r}")
    return resolved


# -- rate limiting --------------------------------------------------------------

class RateLimiter:
    """Fixed-window limiter: allow(key) -> (allowed, retry_after_s)."""

    def __init__(self, max_requests=120, window_seconds=60, clock=time.time,
                 max_keys=10000):
        if max_requests <= 0 or window_seconds <= 0 or max_keys <= 0:
            raise ValueError(
                "max_requests, window_seconds and max_keys must be > 0")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets = {}  # key -> [window_start, count]

    def allow(self, key="default"):
        now = self._clock()
        with self._lock:
            # Bound memory: an attacker minting fresh keys (spoofed
            # IPs, random ids) must not grow this dict without limit.
            # Expired buckets are pruned; if every bucket is live and
            # the table is full, new keys fail closed.
            if key not in self._buckets and len(self._buckets) >= self.max_keys:
                expired = [k for k, (start, _c) in self._buckets.items()
                           if now - start >= self.window_seconds]
                for k in expired:
                    del self._buckets[k]
                if len(self._buckets) >= self.max_keys:
                    return False, float(self.window_seconds)
            start, count = self._buckets.get(key, (now, 0))
            if now - start >= self.window_seconds:
                start, count = now, 0
            if count >= self.max_requests:
                retry = self.window_seconds - (now - start)
                self._buckets[key] = (start, count)
                return False, max(0.0, retry)
            self._buckets[key] = (start, count + 1)
            return True, 0.0


# -- secure headers ---------------------------------------------------------------

# CSP note: generated Whole web apps use inline <script>/<style>, so a
# strict default-src 'self' would break them. API/JSON responses should
# use SECURE_HEADERS as-is; HTML app responses need the inline allowance
# in APP_HEADERS until generated apps move JS/CSS to separate files.
SECURE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
}

APP_HEADERS = dict(SECURE_HEADERS, **{
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "frame-ancestors 'none'"),
})


_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def validate_header(name, value):
    """Reject header-injection shapes (CRLF / controls) before sending.

    Returns (name, value) as strings; raises ValueError otherwise.
    Apply to every header whose name or value is not a literal.
    """
    name, value = str(name), str(value)
    if not _HEADER_NAME_RE.match(name):
        raise ValueError(f"invalid header name: {name!r}")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"invalid header value for {name!r}")
    return name, value


def apply_secure_headers(handler, headers=None):
    """Send secure headers on a BaseHTTPRequestHandler mid-response.

    Call after send_response() and before end_headers().
    """
    for name, value in (headers or SECURE_HEADERS).items():
        handler.send_header(*validate_header(name, value))


# -- HTTP request guards (shared by hosted / playground / runtime) -----------

def parse_content_length(headers, max_bytes):
    """Strict Content-Length: returns int, raises ValueError(message).

    Rejects duplicates, non-digits, signs and negatives (a negative
    length makes rfile.read(-1) block until EOF: a trivial DoS), any
    Transfer-Encoding (BaseHTTPRequestHandler does not decode chunked
    bodies, so accepting one desynchronises keep-alive framing), and
    lengths over ``max_bytes`` (message starts with "too large").
    """
    if headers.get("Transfer-Encoding"):
        raise ValueError("Transfer-Encoding is not supported")
    values = headers.get_all("Content-Length") \
        if hasattr(headers, "get_all") else None
    if values is None:
        raw = headers.get("Content-Length")
        values = [] if raw is None else [raw]
    if len(values) > 1:
        raise ValueError("duplicate Content-Length")
    if not values:
        return 0
    raw = values[0].strip()
    if not raw.isdigit():
        raise ValueError("invalid Content-Length")
    length = int(raw)
    if length > max_bytes:
        raise ValueError(f"too large: body exceeds {max_bytes} bytes")
    return length


def is_loopback_host(hostname) -> bool:
    if not hostname:
        return False
    hostname = hostname.strip().strip("[]").lower()
    if hostname in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def request_origin_allowed(headers, bind_host) -> bool:
    """DNS-rebinding / CSRF guard for local HTTP servers.

    - A cross-origin ``Origin`` header is refused (same-origin browser
      fetches and non-browser clients without Origin pass).
    - When bound to loopback, the ``Host`` header must also name a
      loopback host, so a rebound public hostname cannot reach a
      server that believes it is local-only.
    """
    host_header = headers.get("Host", "")
    origin = headers.get("Origin")
    if origin:
        origin_host = urlparse(origin).netloc
        if not origin_host or origin_host.lower() != host_header.lower():
            return False
    if is_loopback_host(bind_host):
        hostname = host_header.rsplit("@", 1)[-1]
        hostname = hostname.rsplit(":", 1)[0] if hostname.count(":") == 1 \
            else hostname
        if not is_loopback_host(hostname):
            return False
    return True


def constant_time_equals(presented, expected) -> bool:
    """compare_digest for str/bytes/None without leaking via type errors."""
    if presented is None or expected is None:
        return False
    if isinstance(presented, str):
        presented = presented.encode("utf-8")
    if isinstance(expected, str):
        expected = expected.encode("utf-8")
    if not isinstance(presented, (bytes, bytearray)) or not isinstance(
            expected, (bytes, bytearray)):
        return False
    return hmac.compare_digest(bytes(presented), bytes(expected))
