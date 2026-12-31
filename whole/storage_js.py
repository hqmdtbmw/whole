"""Encrypted browser storage for Whole Web apps (v0.9 Lane 3).

The browser half lives in :data:`STORAGE_JS`: an async WebCrypto
layer (PBKDF2-HMAC-SHA256 + AES-256-GCM) whose stored values are
exactly the v1 envelopes of :mod:`whole.app_crypto`
(``encrypt_json``/``decrypt_json``), so ciphertext written by the
browser decrypts in Python and vice versa. Embed it INSTEAD of
``app_crypto.WEBCRYPTO_JS`` when ``encrypt_storage`` is on -- it
includes the envelope primitives plus the storage state machine
(unlock/lock, plaintext migration, passphrase rotation with staging,
optional recovery key, quota/corruption handling).

Why a cache: WebCrypto is async, the generated app's ``load``/``save``
are sync. The layer therefore decrypts every part into an in-memory
cache at unlock; ``load`` reads the cache synchronously and ``save``
updates the cache synchronously, then persists asynchronously
(returning a promise the caller must watch for quota failures).
Before unlock, ``load``/``save`` throw -- fail closed, never a
plaintext or empty-state fallback that could overwrite ciphertext.

Key handling: one random salt per passphrase generation (stored in
the plaintext meta record alongside a verifier envelope); every part
envelope carries that salt and a fresh random IV, so each envelope
still stands alone for ``decrypt_json``. The derived ``CryptoKey``
(non-extractable) and the plaintext cache live in memory only; the
passphrase itself is never retained after derivation. ``lock()``
drops key + cache (JS cannot guarantee memory wiping -- strings and
GC copies may linger; see honest limits in the coordinator notes).

Recovery honesty: there is no recovery without the passphrase unless
the user opted into a recovery key. That key (generated client-side,
shown once, never stored) opens a wrapped copy of the passphrase.
Losing both passphrase and recovery key is data loss, by design.

The Python helpers below mirror the browser operations at parts
level (build/parse meta, encrypt/decrypt/migrate/rotate parts) for
tests and server-side interop. They are reference helpers built on
the pure-Python envelope -- same honesty limits as app_crypto.
"""
import json
import re
import secrets

from .app_crypto import (
    DEFAULT_PBKDF2_ITERATIONS, MAX_PBKDF2_ITERATIONS,
    check_verifier_envelope, decrypt_json, encrypt_json,
    envelope_from_json, envelope_to_json, generate_recovery_key,
    is_envelope, make_verifier_envelope, normalize_recovery_key,
    passphrase_strength, unwrap_passphrase_with_recovery,
    wrap_passphrase_for_recovery,
)

__all__ = [
    "STORAGE_JS", "storage_js_snippet", "META_PART", "STAGING_PREFIX",
    "classify_raw", "build_meta", "parse_meta", "encrypt_parts",
    "decrypt_parts", "migrate_plaintext", "rotate_parts",
    # re-exported primitives (single import point for coordinators)
    "is_envelope", "generate_recovery_key", "normalize_recovery_key",
    "wrap_passphrase_for_recovery", "unwrap_passphrase_with_recovery",
    "passphrase_strength", "DEFAULT_PBKDF2_ITERATIONS",
]

META_PART = "__crypto__"
STAGING_PREFIX = "__staging__:"
_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _validate_part(part):
    if not isinstance(part, str) or not _PART_RE.match(part) \
            or part.startswith("__"):
        raise ValueError(f"invalid storage part name {part!r}")
    return part


def classify_raw(raw):
    """Classify one stored raw string.

    Returns ``"missing"`` (None), ``"envelope"``, ``"plaintext"``
    (valid JSON that is not envelope-shaped) or ``"corrupt"``
    (unparseable). Envelope-shaped plaintext is classified as
    envelope: fail closed, never guess.
    """
    if raw is None:
        return "missing"
    if not isinstance(raw, str):
        return "corrupt"
    try:
        value = json.loads(raw)
    except ValueError:
        return "corrupt"
    return "envelope" if is_envelope(value) else "plaintext"


def _check_iterations(iterations):
    if isinstance(iterations, bool) \
            or not isinstance(iterations, int) \
            or not (100_000 <= iterations <= MAX_PBKDF2_ITERATIONS):
        raise ValueError(
            "iterations must be 100000.."
            f"{MAX_PBKDF2_ITERATIONS} (encrypt-side floor/cap)")
    return iterations


def encrypt_parts(passphrase, values, *,
                  iterations=DEFAULT_PBKDF2_ITERATIONS, salt=None):
    """Encrypt ``{part: JSON value}`` to ``{part: envelope}``.

    All envelopes share one salt (fresh unless injected for tests)
    and each gets a fresh IV -- the same layout the browser writes,
    so one PBKDF2 derivation unlocks every part.
    """
    _check_iterations(iterations)
    salt = secrets.token_bytes(16) if salt is None else bytes(salt)
    if len(salt) != 16:
        raise ValueError("salt must be 16 bytes")
    return {_validate_part(part): encrypt_json(
                passphrase, value, iterations=iterations, salt=salt)
            for part, value in values.items()}


def decrypt_parts(passphrase, envelopes):
    """Decrypt ``{part: envelope}`` -> ``(values, corrupt_parts)``.

    Per-part fail-closed: a part that does not authenticate (wrong
    passphrase, tampering, malformed envelope) lands in
    ``corrupt_parts`` and is absent from ``values``; it is never
    returned as empty/plaintext. Callers must not overwrite corrupt
    parts without an explicit discard decision.
    """
    values, corrupt = {}, []
    for part, envelope in envelopes.items():
        try:
            values[part] = decrypt_json(passphrase, envelope)
        except (ValueError, TypeError):
            corrupt.append(part)
    return values, sorted(corrupt)


def migrate_plaintext(passphrase, raw_parts, *,
                      iterations=DEFAULT_PBKDF2_ITERATIONS, salt=None):
    """Encrypt plaintext raw JSON strings -> ``(envelopes, corrupt)``.

    ``raw_parts`` maps part -> raw stored string. Envelope-shaped
    values are refused into ``corrupt`` (they are ciphertext, not
    plaintext to migrate); unparseable values likewise. Nothing is
    silently dropped: every input part is in exactly one output.
    """
    values, corrupt = {}, []
    for part, raw in raw_parts.items():
        if classify_raw(raw) != "plaintext":
            corrupt.append(part)
            continue
        values[part] = json.loads(raw)
    envelopes = encrypt_parts(passphrase, values,
                              iterations=iterations, salt=salt)
    return envelopes, sorted(corrupt)


def rotate_parts(old_passphrase, new_passphrase, envelopes, *,
                 iterations=DEFAULT_PBKDF2_ITERATIONS, salt=None):
    """Re-encrypt every envelope under a new passphrase.

    All-or-nothing in memory: if any part fails to decrypt under the
    old passphrase, raises ValueError naming the part and returns
    nothing -- the caller keeps the old ciphertext untouched. (The
    browser layer adds staging keys so a crash/quota failure during
    the write phase is likewise recoverable.)
    """
    values, corrupt = decrypt_parts(old_passphrase, envelopes)
    if corrupt:
        raise ValueError(
            "cannot rotate: part(s) do not decrypt under the old "
            f"passphrase: {', '.join(corrupt)}")
    return encrypt_parts(new_passphrase, values,
                         iterations=iterations, salt=salt)


def build_meta(passphrase, values, *,
               iterations=DEFAULT_PBKDF2_ITERATIONS, salt=None,
               recovery_key=None, product=None):
    """Build ``(meta, envelopes)`` exactly as browser setup writes.

    ``meta`` is the plaintext JSON record stored at
    ``whole:<Product>:__crypto__``: salt/iterations, a verifier
    envelope, an optional recovery wrap, and the part list. It
    contains no secret beyond what any envelope reveals to an
    offline guesser, but it does reveal part names -- as do the
    storage keys themselves. Metadata is not hidden; values are.
    """
    _check_iterations(iterations)
    salt = secrets.token_bytes(16) if salt is None else bytes(salt)
    envelopes = encrypt_parts(passphrase, values,
                              iterations=iterations, salt=salt)
    import base64
    meta = {
        "v": 1,
        "kind": "whole-encrypted-storage",
        "product": product,
        "salt": base64.b64encode(salt).decode("ascii"),
        "iter": iterations,
        "verifier": make_verifier_envelope(
            passphrase, iterations=iterations, salt=salt),
        "recovery": (wrap_passphrase_for_recovery(
            recovery_key, passphrase, iterations=iterations)
            if recovery_key else None),
        "parts": sorted(values),
    }
    return meta, envelopes


def parse_meta(raw):
    """Validate a stored meta record (raw string or dict).

    Raises ValueError on anything malformed -- callers fail closed
    and must not overwrite a meta they cannot parse.
    """
    meta = envelope_from_json(raw) if isinstance(raw, str) else raw
    if not isinstance(meta, dict) \
            or meta.get("v") != 1 \
            or meta.get("kind") != "whole-encrypted-storage" \
            or not is_envelope(meta.get("verifier")) \
            or not (meta.get("recovery") is None
                    or is_envelope(meta.get("recovery"))):
        raise ValueError("not a Whole encrypted-storage meta record")
    iterations = meta.get("iter")
    if isinstance(iterations, bool) \
            or not isinstance(iterations, int) \
            or not (1 <= iterations <= MAX_PBKDF2_ITERATIONS):
        raise ValueError("meta iter out of accepted range")
    import base64
    import binascii
    try:
        salt = base64.b64decode(meta.get("salt", ""), validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise ValueError("meta salt is not valid base64") from None
    if len(salt) != 16:
        raise ValueError("meta salt must decode to 16 bytes")
    parts = meta.get("parts", [])
    if not isinstance(parts, list) \
            or not all(isinstance(p, str) for p in parts):
        raise ValueError("meta parts must be a list of strings")
    return meta


def check_meta_passphrase(passphrase, meta):
    """True iff ``passphrase`` opens ``meta``'s verifier."""
    return check_verifier_envelope(passphrase, parse_meta(meta)["verifier"])


__all__ += ["check_meta_passphrase", "envelope_to_json"]


# ---------------------------------------------------------------------------
# Browser snippet. Envelope/AAD identical to whole.app_crypto.
# ---------------------------------------------------------------------------

STORAGE_JS = r"""
// Whole encrypted storage (v0.9): PBKDF2-HMAC-SHA256 + AES-256-GCM
// envelopes in localStorage, plaintext cache + derived key in memory
// only, passphrase never retained or stored. Honest limits: protects
// records at rest on a shared/lost device; XSS in this origin while
// unlocked can read cache and key use; passphrase loss without a
// recovery key is data loss; storage keys, part names, sizes and
// timing are NOT hidden. Requires a secure context (https/localhost).
(function () {
  "use strict";
  var DEFAULT_ITERATIONS = 600000;
  var MIN_ITERATIONS = 100000, MAX_ITERATIONS = 2000000;
  var RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ023456789";
  var COMMON = ["password","password1","password123","12345678",
    "123456789","qwerty123","letmein123","changeme","whole123",
    "admin123","iloveyou","football","sunshine","princess","welcome1"];

  function WholeStorageError(code, message, details) {
    var err = new Error(message);
    err.name = "WholeStorageError"; err.code = code;
    if (details) { for (var k in details) err[k] = details[k]; }
    return err;
  }
  function fail(code, message, details) {
    throw WholeStorageError(code, message, details);
  }
  function clone(value) {
    if (value === undefined)
      fail("invalid_value", "value is not JSON-serialisable");
    var text = JSON.stringify(value);
    if (text === undefined)
      fail("invalid_value", "value is not JSON-serialisable");
    return JSON.parse(text);
  }
  function b64(bytes) {
    var s = "", b = new Uint8Array(bytes);
    for (var i = 0; i < b.length; i += 0x8000)
      s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
    return btoa(s);
  }
  function unb64(text) {
    var s = atob(text), b = new Uint8Array(s.length);
    for (var i = 0; i < s.length; i++) b[i] = s.charCodeAt(i);
    return b;
  }
  function isEnvelope(v) {
    if (!v || typeof v !== "object" || Array.isArray(v)) return false;
    var keys = Object.keys(v).sort().join(",");
    if (keys !== "alg,ct,iter,iv,kdf,salt,v") return false;
    if (v.v !== 1 || v.alg !== "AES-256-GCM" ||
        v.kdf !== "PBKDF2-HMAC-SHA256") return false;
    if (!Number.isInteger(v.iter) || v.iter < 1 ||
        v.iter > MAX_ITERATIONS) return false;
    try {
      return unb64(v.salt).length === 16 && unb64(v.iv).length === 12 &&
             unb64(v.ct).length >= 16;
    } catch (e) { return false; }
  }
  function aad(iter, saltB64, ivB64) {
    return new TextEncoder().encode(
      "whole-app-crypto:v1:AES-256-GCM:PBKDF2-HMAC-SHA256:" +
      iter + ":" + saltB64 + ":" + ivB64);
  }
  function subtle() {
    if (!globalThis.crypto || !crypto.subtle)
      fail("webcrypto_unavailable",
           "WebCrypto unavailable: serve over https or localhost");
    return crypto.subtle;
  }
  function checkPassphrase(passphrase) {
    if (typeof passphrase !== "string" ||
        new TextEncoder().encode(passphrase).length < 8)
      fail("weak_passphrase",
           "passphrase must be at least 8 bytes; a short sentence " +
           "you can remember beats a short complex password");
  }
  function strength(passphrase) {
    var text = typeof passphrase === "string" ? passphrase : "";
    var hints = [];
    if (new TextEncoder().encode(text).length < 8)
      return { score: 0, label: "too short", hints: [
        "Use at least 8 characters; a short sentence you can " +
        "remember is stronger than a short complex password."] };
    var score = 1;
    if (text.length >= 12) score += 1;
    if (text.length >= 20) score += 1;
    var classes = 0;
    [/[a-z]/, /[A-Z]/, /[0-9]/, /[^A-Za-z0-9]/].forEach(function (re) {
      if (re.test(text)) classes += 1;
    });
    if (classes >= 3 && text.length >= 12) score += 1;
    var distinct = {};
    for (var i = 0; i < text.length; i++) distinct[text[i]] = true;
    if (COMMON.indexOf(text.toLowerCase()) !== -1 ||
        Object.keys(distinct).length <= 3) {
      score = Math.min(score, 1);
      hints.push("This is a commonly guessed passphrase; choose " +
                 "something only you would say.");
    }
    if (text.length < 12)
      hints.push("Longer is stronger: 12+ characters, ideally a " +
                 "phrase, beats symbols in a short password.");
    score = Math.max(1, Math.min(4, score));
    return { score: score,
             label: ["", "weak", "fair", "good", "strong"][score],
             hints: hints };
  }
  function normalizeRecoveryKey(key) {
    if (typeof key !== "string")
      fail("invalid_recovery_key", "recovery key must be text");
    var text = key.trim();
    if (text.toLowerCase().indexOf("whole-recovery-v1.") === 0)
      text = text.slice("whole-recovery-v1.".length);
    var body = text.replace(/[\s-]+/g, "").toUpperCase();
    if (body.length !== 52) fail("invalid_recovery_key",
                                 "not a valid Whole recovery key");
    for (var i = 0; i < body.length; i++)
      if (RECOVERY_ALPHABET.indexOf(body[i]) === -1)
        fail("invalid_recovery_key", "not a valid Whole recovery key");
    var grouped = [];
    for (var j = 0; j < body.length; j += 4) grouped.push(body.slice(j, j + 4));
    return "whole-recovery-v1." + grouped.join("-");
  }
  function generateRecoveryKey() {
    var raw = crypto.getRandomValues(new Uint8Array(32));
    var bits = 0n;
    raw.forEach(function (byte) { bits = (bits << 8n) | BigInt(byte); });
    var symbols = [];
    for (var i = 0; i < 52; i++) {
      symbols.push(RECOVERY_ALPHABET[Number(bits & 31n)]);
      bits >>= 5n;
    }
    var body = symbols.reverse().join(""), grouped = [];
    for (var j = 0; j < body.length; j += 4) grouped.push(body.slice(j, j + 4));
    return "whole-recovery-v1." + grouped.join("-");
  }

  function createWholeEncryptedStorage(options) {
    options = options || {};
    var product = options.product;
    if (typeof product !== "string" || !product)
      fail("invalid_config", "product is required");
    var storage = options.storage ||
      (typeof localStorage !== "undefined" ? localStorage : null);
    if (!storage) fail("storage_unavailable", "localStorage unavailable");
    var iterations = options.iterations || DEFAULT_ITERATIONS;
    if (!Number.isInteger(iterations) || iterations < MIN_ITERATIONS ||
        iterations > MAX_ITERATIONS)
      fail("invalid_config", "iterations must be " + MIN_ITERATIONS +
           ".." + MAX_ITERATIONS);
    var onStatus = typeof options.onStatus === "function"
      ? options.onStatus : null;
    var prefix = "whole:" + product + ":";
    var metaKey = prefix + "__crypto__";
    var stagingPrefix = prefix + "__staging__:";
    var knownParts = new Set();
    (options.parts || []).forEach(function (part) {
      validatePart(part); knownParts.add(part);
    });

    var unlocked = false, cache = new Map(), corrupt = new Set(),
        dirty = new Set(), saveSeq = new Map(), keys = new Map(),
        current = null, meta = null, generation = 0,
        chain = Promise.resolve();

    function validatePart(part) {
      if (typeof part !== "string" ||
          !/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(part) ||
          part.indexOf("__") === 0)
        fail("invalid_part", "invalid storage part name: " + part);
      return part;
    }
    function enqueue(fn) {
      var run = chain.then(fn, fn);
      chain = run.then(function () {}, function () {});
      return run;
    }
    function notify(event) {
      if (onStatus) { try { onStatus(status(), event); } catch (e) {} }
    }
    function setRaw(key, raw) {
      try { storage.setItem(key, raw); }
      catch (e) {
        if (e && (e.name === "QuotaExceededError" || e.code === 22 ||
                  e.code === 1014))
          fail("quota_exceeded",
               "storage quota exceeded; the previous saved version " +
               "is intact and this change is held in memory -- free " +
               "space, then flush() to retry");
        fail("storage_unavailable",
             "could not write to localStorage: " +
             (e && e.message ? e.message : e));
      }
    }
    function getRaw(key) {
      try { return storage.getItem(key); }
      catch (e) {
        fail("storage_unavailable",
             "could not read localStorage: " +
             (e && e.message ? e.message : e));
      }
    }
    function removeRaw(key) {
      try { storage.removeItem(key); } catch (e) { /* best effort */ }
    }
    function classify(raw) {
      if (raw === null || raw === undefined) return "missing";
      try {
        return isEnvelope(JSON.parse(raw)) ? "envelope" : "plaintext";
      } catch (e) { return "corrupt"; }
    }
    function parseMeta(raw) {
      if (raw === null || raw === undefined) return null;
      var parsed;
      try { parsed = JSON.parse(raw); } catch (e) { return "corrupt"; }
      if (!parsed || parsed.v !== 1 ||
          parsed.kind !== "whole-encrypted-storage" ||
          !isEnvelope(parsed.verifier) ||
          !(parsed.recovery === null || parsed.recovery === undefined ||
            isEnvelope(parsed.recovery)) ||
          !Number.isInteger(parsed.iter) || parsed.iter < 1 ||
          parsed.iter > MAX_ITERATIONS)
        return "corrupt";
      try { if (unb64(parsed.salt).length !== 16) return "corrupt"; }
      catch (e) { return "corrupt"; }
      if (!Array.isArray(parsed.parts)) parsed.parts = [];
      return parsed;
    }
    function scan() {
      var parts = new Map(), staging = new Map(), foreign = [];
      var names = new Set(knownParts);
      var metaRaw = getRaw(metaKey);
      var parsedMeta = parseMeta(metaRaw);
      if (parsedMeta && parsedMeta !== "corrupt")
        parsedMeta.parts.forEach(function (p) {
          try { names.add(validatePart(p)); } catch (e) { foreign.push(p); }
        });
      try {
        if (typeof storage.length === "number" &&
            typeof storage.key === "function") {
          for (var i = 0; i < storage.length; i++) {
            var key = storage.key(i);
            if (!key || key.indexOf(prefix) !== 0) continue;
            var rest = key.slice(prefix.length);
            if (rest === "__crypto__") continue;
            if (rest.indexOf("__staging__:") === 0) {
              var sp = rest.slice("__staging__:".length);
              try { staging.set(validatePart(sp), getRaw(key)); }
              catch (e) { foreign.push(key); }
            } else {
              try { names.add(validatePart(rest)); }
              catch (e) { foreign.push(key); }
            }
          }
        }
      } catch (e) { /* enumeration unavailable: known+meta parts only */ }
      names.forEach(function (part) {
        var raw = getRaw(prefix + part);
        if (raw !== null && raw !== undefined) parts.set(part, raw);
        if (!staging.has(part)) {
          var sraw = getRaw(stagingPrefix + part);
          if (sraw !== null && sraw !== undefined) staging.set(part, sraw);
        }
      });
      return { meta: parsedMeta, metaRaw: metaRaw, parts: parts,
               staging: staging, foreign: foreign };
    }
    function status() {
      var base = { product: product, clientConfigured: true,
                   unlocked: unlocked,
                   hasKeyInMemory: !!current,
                   corruptParts: Array.from(corrupt).sort(),
                   dirtyParts: Array.from(dirty).sort(),
                   knownParts: Array.from(knownParts).sort() };
      var found;
      try { found = scan(); }
      catch (e) {
        base.state = "storage-unavailable"; base.configured = false;
        base.recoveryEnabled = false; return base;
      }
      var kinds = { envelope: [], plaintext: [], corrupt: [] };
      found.parts.forEach(function (raw, part) {
        kinds[classify(raw)].push(part);
      });
      base.ciphertextParts = kinds.envelope.sort();
      base.plaintextParts = kinds.plaintext.sort();
      base.storedCorruptParts = kinds.corrupt.sort();
      base.foreignKeys = found.foreign;
      base.recoveryEnabled = !!(found.meta &&
        found.meta !== "corrupt" && found.meta.recovery);
      base.configured = !!(found.meta && found.meta !== "corrupt") ||
        kinds.envelope.length > 0;
      if (unlocked) base.state = "unlocked";
      else if (found.meta === "corrupt") base.state = "corrupt-meta";
      else if (base.configured) base.state = "locked";
      else base.state = "unconfigured";
      return base;
    }
    async function deriveKey(passphrase, saltBytes, iter, bypassCache) {
      // Cache is keyed by salt+iter only, so it must NEVER serve a
      // proof-of-passphrase check: a wrong passphrase entered while
      // unlocked would otherwise reuse the session's correct key.
      // Verifier/recovery decrypts pass bypassCache=true and derive
      // fresh from the entered secret.
      var cacheKey = b64(saltBytes) + "|" + iter;
      if (!bypassCache && keys.has(cacheKey)) return keys.get(cacheKey);
      var material = await subtle().importKey(
        "raw", new TextEncoder().encode(passphrase), "PBKDF2", false,
        ["deriveKey"]);
      var key = await subtle().deriveKey(
        { name: "PBKDF2", hash: "SHA-256", salt: saltBytes,
          iterations: iter },
        material, { name: "AES-GCM", length: 256 }, false,
        ["encrypt", "decrypt"]);
      if (!bypassCache) keys.set(cacheKey, key);
      return key;
    }
    async function encryptValue(value, key, saltB64, iter) {
      var iv = crypto.getRandomValues(new Uint8Array(12));
      var ivB64 = b64(iv);
      var ct = await subtle().encrypt(
        { name: "AES-GCM", iv: iv, tagLength: 128,
          additionalData: aad(iter, saltB64, ivB64) },
        key, new TextEncoder().encode(JSON.stringify(value)));
      return { v: 1, alg: "AES-256-GCM", kdf: "PBKDF2-HMAC-SHA256",
               iter: iter, salt: saltB64, iv: ivB64, ct: b64(ct) };
    }
    async function decryptEnvelope(envelope, passphrase, bypassCache) {
      if (!isEnvelope(envelope))
        fail("corrupt_envelope", "stored value is not a valid envelope");
      var salt = unb64(envelope.salt), iv = unb64(envelope.iv);
      var key = await deriveKey(passphrase, salt, envelope.iter,
                                bypassCache);
      var pt;
      try {
        pt = await subtle().decrypt(
          { name: "AES-GCM", iv: iv, tagLength: 128,
            additionalData: aad(envelope.iter, b64(salt), b64(iv)) },
          key, unb64(envelope.ct));
      } catch (e) {
        fail("decrypt_failed",
             "cannot decrypt (wrong passphrase or damaged data)");
      }
      return JSON.parse(new TextDecoder().decode(pt));
    }
    async function verifierOk(passphrase, metaRecord) {
      try {
        var value = await decryptEnvelope(metaRecord.verifier,
                                          passphrase, true);
        return !!value && value.whole === "unlock-check" && value.v === 1;
      } catch (e) { return false; }
    }
    async function wrapPassphrase(recoveryKey, passphrase, iter) {
      var salt = crypto.getRandomValues(new Uint8Array(16));
      var key = await deriveKey(normalizeRecoveryKey(recoveryKey),
                                salt, iter);
      return encryptValue(
        { whole: "recovery-wrap", v: 1, passphrase: passphrase },
        key, b64(salt), iter);
    }
    function writeMeta() {
      meta.updatedAt = new Date().toISOString();
      setRaw(metaKey, JSON.stringify(meta));
    }
    function syncMetaParts() {
      var names = new Set(meta.parts || []);
      cache.forEach(function (_, part) { names.add(part); });
      corrupt.forEach(function (part) { names.add(part); });
      meta.parts = Array.from(names).sort();
    }
    async function persistPart(part, value, seq, gen) {
      if (gen !== generation || !unlocked || !current) return;
      var envelope = await encryptValue(value, current.key,
                                        current.saltB64, current.iter);
      if (gen !== generation || !unlocked) return;
      setRaw(prefix + part, JSON.stringify(envelope));
      var before = (meta.parts || []).join(",");
      syncMetaParts();
      if ((meta.parts || []).join(",") !== before) writeMeta();
      if (saveSeq.get(part) === seq) dirty.delete(part);
    }
    async function persistDirty() {
      var gen = generation, firstError = null;
      for (var part of Array.from(dirty)) {
        if (!cache.has(part)) { dirty.delete(part); continue; }
        try {
          await persistPart(part, clone(cache.get(part)),
                            saveSeq.get(part) || 0, gen);
        } catch (e) { if (!firstError) firstError = e; }
      }
      if (firstError) throw firstError;
    }
    function clearSession() {
      unlocked = false; cache = new Map(); corrupt = new Set();
      dirty = new Set(); saveSeq = new Map(); keys = new Map();
      current = null; meta = null; generation += 1;
    }

    async function setupInternal(passphrase, opts) {
      checkPassphrase(passphrase); subtle();
      var found = scan();
      if (found.meta === "corrupt")
        fail("corrupt_meta",
             "encrypted-storage metadata is damaged; nothing was " +
             "overwritten. Restore from backup or clear site data " +
             "(which deletes the stored records).");
      var hasCipher = false;
      found.parts.forEach(function (raw) {
        if (classify(raw) === "envelope") hasCipher = true;
      });
      if (found.meta || hasCipher || found.staging.size)
        fail("already_configured",
             "encrypted storage is already set up; unlock instead");
      var values = new Map(), bad = new Set();
      found.parts.forEach(function (raw, part) {
        if (classify(raw) === "plaintext") values.set(part, JSON.parse(raw));
        else bad.add(part);
      });
      var salt = crypto.getRandomValues(new Uint8Array(16));
      var saltB64 = b64(salt);
      var key = await deriveKey(passphrase, salt, iterations);
      var recoveryKey = null, recoveryWrap = null;
      if (opts && opts.recovery) {
        recoveryKey = generateRecoveryKey();
        recoveryWrap = await wrapPassphrase(recoveryKey, passphrase,
                                            iterations);
      }
      meta = { v: 1, kind: "whole-encrypted-storage", product: product,
               salt: saltB64, iter: iterations,
               verifier: await encryptValue(
                 { whole: "unlock-check", v: 1 }, key, saltB64,
                 iterations),
               recovery: recoveryWrap,
               parts: Array.from(found.parts.keys()).sort(),
               createdAt: new Date().toISOString() };
      cache = values; corrupt = bad; dirty = new Set(values.keys());
      current = { key: key, saltB64: saltB64, iter: iterations };
      unlocked = true; generation += 1;
      values.forEach(function (_, part) {
        knownParts.add(part); saveSeq.set(part, 1);
      });
      try {
        writeMeta();  // first: a crash leaves unlock able to migrate
        await persistDirty();
      } catch (e) {
        notify("setup-incomplete");
        e.unlocked = true; e.migratedParts = [];
        throw e;
      }
      notify("setup");
      var result = { state: "unlocked",
                     migratedParts: Array.from(values.keys()).sort(),
                     corruptParts: Array.from(bad).sort(),
                     recoveryEnabled: !!recoveryWrap };
      if (recoveryKey) result.recoveryKey = recoveryKey;
      return result;
    }

    async function unlockInternal(passphrase) {
      checkPassphrase(passphrase); subtle();
      var found = scan();
      if (found.meta === "corrupt")
        fail("corrupt_meta",
             "encrypted-storage metadata is damaged; nothing was " +
             "overwritten and no record was touched.");
      var hasCipher = false;
      found.parts.forEach(function (raw) {
        if (classify(raw) === "envelope") hasCipher = true;
      });
      if (!found.meta && !hasCipher && !found.staging.size)
        fail("not_configured",
             "encrypted storage is not set up yet; set a passphrase " +
             "first (existing plaintext records will be migrated)",
             { plaintextParts: status().plaintextParts });
      if (found.meta && !(await verifierOk(passphrase, found.meta))) {
        keys = new Map();
        fail("wrong_passphrase",
             "wrong passphrase (or a damaged verifier); stored " +
             "records were not touched");
      }
      var values = new Map(), bad = new Set(), migrate = [],
          completed = [], stagingSalt = null, mainFailures = 0;
      var partNames = new Set(found.parts.keys());
      found.staging.forEach(function (_, part) { partNames.add(part); });
      for (var part of partNames) {
        var raw = found.parts.get(part);
        var kind = classify(raw);
        if (kind === "plaintext") {
          values.set(part, JSON.parse(raw)); migrate.push(part);
          continue;
        }
        if (kind === "corrupt") { bad.add(part); mainFailures += 1; continue; }
        var done = false;
        if (kind === "envelope") {
          try {
            values.set(part, await decryptEnvelope(JSON.parse(raw),
                                                   passphrase));
            done = true;
          } catch (e) { mainFailures += 1; }
        }
        if (!done && found.staging.has(part)) {
          var sraw = found.staging.get(part);
          if (classify(sraw) === "envelope") {
            try {
              var senv = JSON.parse(sraw);
              values.set(part, await decryptEnvelope(senv, passphrase));
              completed.push(part); stagingSalt = senv;
              done = true;
            } catch (e) { /* staging for another passphrase: keep */ }
          }
        }
        if (!done) bad.add(part);
      }
      if (!found.meta && values.size === 0 && bad.size > 0) {
        keys = new Map();
        fail("wrong_passphrase",
             "wrong passphrase (or damaged records); stored records " +
             "were not touched");
      }
      // Establish current key/meta.
      var warnings = [];
      if (completed.length && stagingSalt) {
        var saltBytes = unb64(stagingSalt.salt);
        var key = await deriveKey(passphrase, saltBytes,
                                  stagingSalt.iter);
        meta = found.meta || { v: 1, kind: "whole-encrypted-storage",
                               product: product, parts: [] };
        meta.salt = stagingSalt.salt; meta.iter = stagingSalt.iter;
        meta.verifier = await encryptValue(
          { whole: "unlock-check", v: 1 }, key, stagingSalt.salt,
          stagingSalt.iter);
        if (meta.recovery) {
          meta.recovery = null;
          warnings.push("recovery_invalidated_by_rotation");
        }
        current = { key: key, saltB64: stagingSalt.salt,
                    iter: stagingSalt.iter };
      } else if (found.meta) {
        meta = found.meta;
        current = { key: await deriveKey(passphrase,
                                         unb64(meta.salt), meta.iter),
                    saltB64: meta.salt, iter: meta.iter };
      } else {
        var freshSalt = crypto.getRandomValues(new Uint8Array(16));
        var freshKey = await deriveKey(passphrase, freshSalt, iterations);
        meta = { v: 1, kind: "whole-encrypted-storage",
                 product: product, salt: b64(freshSalt),
                 iter: iterations,
                 verifier: await encryptValue(
                   { whole: "unlock-check", v: 1 }, freshKey,
                   b64(freshSalt), iterations),
                 recovery: null, parts: [],
                 createdAt: new Date().toISOString() };
        current = { key: freshKey, saltB64: b64(freshSalt),
                    iter: iterations };
        warnings.push("meta_rebuilt");
      }
      cache = values; corrupt = bad; unlocked = true; generation += 1;
      dirty = new Set(migrate);
      values.forEach(function (_, part) {
        knownParts.add(part);
        if (!saveSeq.has(part)) saveSeq.set(part, 1);
      });
      // Finish interrupted rotation / migration; failures keep the
      // in-memory unlock, mark dirty, and warn -- never destroy.
      try {
        for (var donePart of completed)
          setRaw(prefix + donePart, found.staging.get(donePart));
        syncMetaParts(); writeMeta();
        if (mainFailures === 0 || completed.length) {
          // Entered passphrase is current: staging is stale/finished.
          // (If some mains failed and none completed, staging may
          // belong to the new passphrase -- preserve it.)
          if (bad.size === 0)
            found.staging.forEach(function (_, p) {
              removeRaw(stagingPrefix + p);
            });
        }
        if (migrate.length) await persistDirty();
      } catch (e) {
        warnings.push(e.code || "write_failed");
        completed.forEach(function (p) { dirty.add(p); });
      }
      notify("unlocked");
      return { state: "unlocked", migratedParts: migrate.sort(),
               corruptParts: Array.from(bad).sort(),
               completedRotationParts: completed.sort(),
               recoveryEnabled: !!meta.recovery, warnings: warnings };
    }

    async function unlockWithRecoveryInternal(recoveryKey) {
      subtle();
      var found = scan();
      if (found.meta === "corrupt")
        fail("corrupt_meta", "encrypted-storage metadata is damaged; " +
             "nothing was overwritten.");
      if (!found.meta || !found.meta.recovery)
        fail("no_recovery",
             "no recovery key is set up for this storage; without " +
             "the passphrase the records cannot be recovered");
      var wrap;
      try {
        wrap = await decryptEnvelope(found.meta.recovery,
                                     normalizeRecoveryKey(recoveryKey),
                                     true);
      } catch (e) {
        keys = new Map();
        if (e.code === "invalid_recovery_key") throw e;
        fail("invalid_recovery_key",
             "that recovery key does not open this storage; stored " +
             "records were not touched");
      }
      if (!wrap || wrap.whole !== "recovery-wrap" || wrap.v !== 1 ||
          typeof wrap.passphrase !== "string") {
        keys = new Map();
        fail("invalid_recovery_key",
             "that recovery key does not open this storage");
      }
      var result = await unlockInternal(wrap.passphrase);
      result.viaRecovery = true;
      return result;
    }

    async function changeInternal(oldPass, newPass, opts) {
      checkPassphrase(newPass); subtle();
      var found = scan();
      if (found.meta === "corrupt")
        fail("corrupt_meta", "encrypted-storage metadata is damaged; " +
             "nothing was overwritten.");
      if (!found.meta)
        fail("not_configured", "encrypted storage is not set up yet");
      if (!(await verifierOk(oldPass, found.meta))) {
        if (!unlocked) keys = new Map();
        fail("wrong_passphrase",
             "current passphrase is wrong; nothing was changed");
      }
      var values = new Map(), bad = [];
      for (var entry of found.parts) {
        var part = entry[0], raw = entry[1], kind = classify(raw);
        if (kind === "plaintext") values.set(part, JSON.parse(raw));
        else if (kind === "envelope") {
          try {
            values.set(part, await decryptEnvelope(JSON.parse(raw),
                                                   oldPass));
          } catch (e) { bad.push(part); }
        } else bad.push(part);
      }
      // Unflushed in-memory edits are part of the data being rotated.
      if (unlocked) cache.forEach(function (value, part) {
        if (!corrupt.has(part)) values.set(part, clone(value));
      });
      if (bad.length)
        fail("corrupt_parts",
             "cannot change passphrase while part(s) are damaged: " +
             bad.sort().join(", ") + ". Discard them explicitly or " +
             "keep the current passphrase; nothing was changed.",
             { corruptParts: bad.sort() });
      var recoveryWrap = null, recoveryInvalidated = false,
          recoveryRewrapped = false;
      if (found.meta.recovery && opts && opts.recoveryKey) {
        var wrap;
        try {
          wrap = await decryptEnvelope(
            found.meta.recovery, normalizeRecoveryKey(opts.recoveryKey),
            true);
        } catch (e) {
          fail("invalid_recovery_key",
               "recovery key does not match; nothing was changed");
        }
        if (!wrap || wrap.passphrase !== oldPass)
          fail("invalid_recovery_key",
               "recovery key does not match; nothing was changed");
        recoveryWrap = await wrapPassphrase(opts.recoveryKey, newPass,
                                            iterations);
        recoveryRewrapped = true;
      } else if (found.meta.recovery) {
        recoveryInvalidated = true;
      }
      var salt = crypto.getRandomValues(new Uint8Array(16));
      var saltB64 = b64(salt);
      var newKey = await deriveKey(newPass, salt, iterations);
      var staged = [];
      try {
        for (var item of values) {
          var envelope = await encryptValue(item[1], newKey, saltB64,
                                            iterations);
          setRaw(stagingPrefix + item[0], JSON.stringify(envelope));
          staged.push(item[0]);
        }
      } catch (e) {
        staged.forEach(function (p) { removeRaw(stagingPrefix + p); });
        throw e;  // originals + old meta untouched
      }
      var wasUnlocked = unlocked;
      try {
        staged.forEach(function (p) {
          setRaw(prefix + p, getRaw(stagingPrefix + p));
        });
        meta = { v: 1, kind: "whole-encrypted-storage",
                 product: product, salt: saltB64, iter: iterations,
                 verifier: await encryptValue(
                   { whole: "unlock-check", v: 1 }, newKey, saltB64,
                   iterations),
                 recovery: recoveryWrap,
                 parts: Array.from(values.keys()).sort(),
                 createdAt: found.meta.createdAt ||
                   new Date().toISOString() };
        writeMeta();
      } catch (e) {
        // Mixed old/new mains; staging retained so unlocking with
        // the new passphrase completes the rotation. Force locked.
        clearSession(); notify("rotation-incomplete");
        fail("rotation_incomplete",
             "passphrase change was interrupted while writing; " +
             "unlock with the NEW passphrase to finish it. Do not " +
             "clear site data.", { cause: e.code || "write_failed" });
      }
      staged.forEach(function (p) { removeRaw(stagingPrefix + p); });
      keys = new Map();
      keys.set(saltB64 + "|" + iterations, newKey);
      if (wasUnlocked) {
        cache = values; corrupt = new Set(); dirty = new Set();
        current = { key: newKey, saltB64: saltB64, iter: iterations };
        unlocked = true; generation += 1;
      } else {
        clearSession();
      }
      notify("passphrase-changed");
      return { state: wasUnlocked ? "unlocked" : "locked",
               rotatedParts: staged.sort(),
               recoveryInvalidated: recoveryInvalidated,
               recoveryRewrapped: recoveryRewrapped };
    }

    async function createRecoveryInternal(passphrase) {
      subtle();
      var found = scan();
      if (found.meta === "corrupt")
        fail("corrupt_meta", "encrypted-storage metadata is damaged; " +
             "nothing was overwritten.");
      if (!found.meta)
        fail("not_configured", "encrypted storage is not set up yet");
      if (!(await verifierOk(passphrase, found.meta))) {
        if (!unlocked) keys = new Map();
        fail("wrong_passphrase",
             "passphrase is wrong; no recovery key was created");
      }
      var recoveryKey = generateRecoveryKey();
      var replacedExisting = !!found.meta.recovery;
      found.meta.recovery = await wrapPassphrase(
        recoveryKey, passphrase, iterations);
      meta = found.meta; writeMeta();
      notify("recovery-created");
      return { recoveryKey: recoveryKey,
               replacedExisting: replacedExisting };
    }

    return {
      product: product,
      status: status,
      isUnlocked: function () { return unlocked; },
      parts: function () { return Array.from(cache.keys()).sort(); },
      strength: strength,
      setup: function (passphrase, opts) {
        return enqueue(function () {
          return setupInternal(passphrase, opts || {});
        });
      },
      unlock: function (passphrase) {
        return enqueue(function () { return unlockInternal(passphrase); });
      },
      unlockWithRecoveryKey: function (recoveryKey) {
        return enqueue(function () {
          return unlockWithRecoveryInternal(recoveryKey);
        });
      },
      changePassphrase: function (oldPass, newPass, opts) {
        return enqueue(function () {
          return changeInternal(oldPass, newPass, opts || {});
        });
      },
      createRecoveryKey: function (passphrase) {
        return enqueue(function () {
          return createRecoveryInternal(passphrase);
        });
      },
      disableRecovery: function (passphrase) {
        return enqueue(async function () {
          var found = scan();
          if (!found.meta || found.meta === "corrupt")
            fail("not_configured", "encrypted storage is not set up");
          if (!(await verifierOk(passphrase, found.meta)))
            fail("wrong_passphrase",
                 "passphrase is wrong; recovery was left as-is");
          found.meta.recovery = null; meta = found.meta; writeMeta();
          notify("recovery-disabled");
          return { recoveryEnabled: false };
        });
      },
      lock: function (opts) {
        return enqueue(async function () {
          if (!unlocked) return { state: status().state };
          if (dirty.size && !(opts && opts.force)) {
            await persistDirty();  // throws quota; stays unlocked
          }
          var discarded = (opts && opts.force)
            ? Array.from(dirty).sort() : [];
          clearSession(); notify("locked");
          return { state: "locked", discardedDirtyParts: discarded };
        });
      },
      flush: function () {
        return enqueue(async function () {
          if (!unlocked) fail("locked", "storage is locked");
          await persistDirty();
          return { state: "unlocked", dirtyParts: [] };
        });
      },
      load: function (part, fallback) {
        validatePart(part);
        if (!unlocked)
          fail(status().state === "unconfigured"
                 ? "not_configured" : "locked",
               "encrypted storage is locked; unlock before reading " +
               "records");
        if (corrupt.has(part))
          fail("corrupt_part",
               "stored part '" + part + "' is damaged and was " +
               "preserved untouched; discard it explicitly to " +
               "start that part again", { part: part });
        return cache.has(part) ? clone(cache.get(part)) : clone(fallback);
      },
      save: function (part, value) {
        validatePart(part);
        if (!unlocked)
          fail(status().state === "unconfigured"
                 ? "not_configured" : "locked",
               "encrypted storage is locked; unlock before saving " +
               "records");
        if (corrupt.has(part))
          fail("corrupt_part",
               "stored part '" + part + "' is damaged and preserved; " +
               "discard it explicitly before saving over it",
               { part: part });
        var snapshot = clone(value);
        cache.set(part, clone(snapshot));
        knownParts.add(part); dirty.add(part);
        var seq = (saveSeq.get(part) || 0) + 1;
        saveSeq.set(part, seq);
        var gen = generation;
        return enqueue(function () {
          return persistPart(part, snapshot, seq, gen);
        });
      },
      remove: function (part) {
        validatePart(part);
        if (!unlocked) fail("locked", "encrypted storage is locked");
        if (corrupt.has(part))
          fail("corrupt_part",
               "use discardCorruptPart for damaged part '" + part + "'");
        cache.delete(part); dirty.delete(part);
        saveSeq.set(part, (saveSeq.get(part) || 0) + 1);
        return enqueue(async function () {
          removeRaw(prefix + part); removeRaw(stagingPrefix + part);
          if (meta) {
            meta.parts = (meta.parts || []).filter(function (p) {
              return p !== part;
            });
            writeMeta();
          }
        });
      },
      discardCorruptPart: function (part, opts) {
        validatePart(part);
        if (!unlocked) fail("locked", "encrypted storage is locked");
        if (!opts || opts.confirm !== true)
          fail("confirmation_required",
               "discarding a damaged part deletes its ciphertext " +
               "permanently; pass {confirm: true}");
        if (!corrupt.has(part))
          fail("not_corrupt", "part '" + part + "' is not damaged");
        corrupt.delete(part);
        return enqueue(async function () {
          removeRaw(prefix + part); removeRaw(stagingPrefix + part);
          if (meta) { syncMetaParts(); writeMeta(); }
          notify("corrupt-discarded");
          return { discarded: part };
        });
      }
    };
  }

  var singleton = null;
  function needSingleton() {
    if (!singleton)
      fail("not_configured_client",
           "WholeStorage.configure({product, parts}) was not called");
    return singleton;
  }
  var WholeStorage = {
    configure: function (options) {
      singleton = createWholeEncryptedStorage(options);
      return singleton;
    },
    instance: function () { return singleton; },
    status: function () {
      return singleton ? singleton.status()
        : { state: "not-configured", clientConfigured: false,
            unlocked: false, hasKeyInMemory: false,
            recoveryEnabled: false, corruptParts: [],
            dirtyParts: [], knownParts: [] };
    },
    isUnlocked: function () {
      return !!singleton && singleton.isUnlocked();
    },
    parts: function () { return needSingleton().parts(); },
    strength: strength,
    setup: function () {
      var s = needSingleton(); return s.setup.apply(s, arguments);
    },
    unlock: function () {
      var s = needSingleton(); return s.unlock.apply(s, arguments);
    },
    unlockWithRecoveryKey: function () {
      var s = needSingleton();
      return s.unlockWithRecoveryKey.apply(s, arguments);
    },
    changePassphrase: function () {
      var s = needSingleton();
      return s.changePassphrase.apply(s, arguments);
    },
    createRecoveryKey: function () {
      var s = needSingleton();
      return s.createRecoveryKey.apply(s, arguments);
    },
    disableRecovery: function () {
      var s = needSingleton();
      return s.disableRecovery.apply(s, arguments);
    },
    lock: function () {
      var s = needSingleton(); return s.lock.apply(s, arguments);
    },
    flush: function () {
      var s = needSingleton(); return s.flush.apply(s, arguments);
    },
    load: function () {
      var s = needSingleton(); return s.load.apply(s, arguments);
    },
    save: function () {
      var s = needSingleton(); return s.save.apply(s, arguments);
    },
    remove: function () {
      var s = needSingleton(); return s.remove.apply(s, arguments);
    },
    discardCorruptPart: function () {
      var s = needSingleton();
      return s.discardCorruptPart.apply(s, arguments);
    }
  };

  var api = {
    createWholeEncryptedStorage: createWholeEncryptedStorage,
    WholeStorage: WholeStorage,
    WholeStorageError: WholeStorageError,
    wholePassphraseStrength: strength,
    wholeNormalizeRecoveryKey: normalizeRecoveryKey,
    WHOLE_STORAGE_DEFAULT_ITERATIONS: DEFAULT_ITERATIONS
  };
  if (typeof module !== "undefined" && module.exports)
    module.exports = api;
  if (typeof globalThis !== "undefined") {
    globalThis.createWholeEncryptedStorage =
      createWholeEncryptedStorage;
    globalThis.WholeStorage = WholeStorage;
    globalThis.WholeStorageError = WholeStorageError;
    globalThis.wholePassphraseStrength = strength;
  }
})();
""".strip() + "\n"


def storage_js_snippet(product=None, parts=(), iterations=None):
    """Browser snippet, optionally pre-configured for one product.

    With ``product`` given, appends
    ``WholeStorage.configure({product, parts[, iterations]})`` so the
    identity passphrase UI and the app runtime share the singleton.
    ``parts`` should list every part the app persists (entity names
    plus ``"audit"``/``"queue"``) so discovery works even where
    ``localStorage`` enumeration is unavailable. Config JSON has
    ``<`` neutralised exactly like the generator's.
    """
    if product is None:
        return STORAGE_JS
    if not isinstance(product, str) or not product:
        raise ValueError("product must be a non-empty string")
    config = {"product": product,
              "parts": [_validate_part(p) for p in parts]}
    if iterations is not None:
        config["iterations"] = _check_iterations(iterations)
    config_json = (json.dumps(config, ensure_ascii=False)
                   .replace("<", "\\u003c")
                   .replace("\u2028", "\\u2028")
                   .replace("\u2029", "\\u2029"))
    return STORAGE_JS + f"WholeStorage.configure({config_json});\n"
